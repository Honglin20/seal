"""Zero-touch AST instrumenter operating exclusively on staging copies."""

from __future__ import annotations

import ast
import fnmatch
from dataclasses import dataclass
from pathlib import Path

from .config import ReleaseConfig, ReleaseError

RUNTIME_MODULE = "_seal_rt"


@dataclass(frozen=True)
class InstrumentationReport:
    import_hooked: bool
    instrumented_modules: dict[str, list[str]]  # relative module name -> list of feature_ids


def _is_main_guard(node: ast.stmt) -> bool:
    """Detect `if __name__ == "__main__":` blocks so wrapping runs before main entry."""
    if not isinstance(node, ast.If):
        return False
    test = node.test
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
        return False
    if not isinstance(test.ops[0], ast.Eq):
        return False
    left, right = test.left, test.comparators[0]
    pair = (left, right)
    return any(isinstance(x, ast.Name) and x.id == "__name__" for x in pair) and any(
        isinstance(x, ast.Constant) and x.value == "__main__" for x in pair
    )


def _after_future_line(tree: ast.Module) -> int:
    """Return the 0-based line index immediately after docstring and __future__ imports."""
    insert_after = 0
    for idx, stmt in enumerate(tree.body):
        if (
            idx == 0
            and isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ):
            insert_after = stmt.end_lineno or stmt.lineno
            continue
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__":
            insert_after = stmt.end_lineno or stmt.lineno
            continue
        break
    return insert_after


def _match_module_patterns(
    rel_module: str, full_module: str, patterns: tuple[str, ...]
) -> tuple[bool, set[str] | None]:
    """Return (matched, explicit_symbols_or_None).

    Supported pattern forms:
    - "b" or "mylib.b": matches module "b" and all submodules "b.*"
    - "b.algo" or "mylib.b.algo": matches exact module "b.algo"
    - "b.*" or "mylib.b.*": glob match on relative or full module path
    - "b.algo:run_b" or "mylib.b.algo:MyClass": matches only specified symbol(s)
    """
    matched_all = False
    explicit_symbols: set[str] = set()
    for raw in patterns:
        if ":" in raw:
            mod_pat, sym = raw.split(":", 1)
            sym = sym.strip()
            if not sym.isidentifier():
                raise ReleaseError(f"Invalid symbol name in track_modules: {raw!r}")
        else:
            mod_pat, sym = raw, None
        mod_pat = mod_pat.strip().replace("/", ".")
        mod_match = (
            mod_pat in (rel_module, full_module)
            or rel_module.startswith(mod_pat + ".")
            or full_module.startswith(mod_pat + ".")
            or fnmatch.fnmatchcase(rel_module, mod_pat)
            or fnmatch.fnmatchcase(full_module, mod_pat)
        )
        if not mod_match:
            continue
        if sym is None:
            matched_all = True
        else:
            explicit_symbols.add(sym)
    if matched_all:
        return True, None
    if explicit_symbols:
        return True, explicit_symbols
    return False, None


def _inject_import_hook(init_file: Path, package: str) -> None:
    source = init_file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(init_file))
    lines = source.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    insert_at = _after_future_line(tree)
    hook_lines = [
        f"from {package}.{RUNTIME_MODULE} import record_import as _seal_record_import\n",
        f'_seal_record_import("{package}.__import__")\n',
    ]
    lines[insert_at:insert_at] = hook_lines
    init_file.write_text("".join(lines), encoding="utf-8")


def _inject_module_wrappers(
    file_path: Path,
    *,
    package: str,
    rel_module: str,
    explicit_symbols: set[str] | None,
    granularity: str,
) -> list[str]:
    source = file_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(file_path))

    functions: list[str] = []
    classes: list[str] = []
    main_line: int | None = None

    for stmt in tree.body:
        if main_line is None and _is_main_guard(stmt):
            main_line = stmt.lineno - 1
            continue
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if explicit_symbols is not None:
                if stmt.name in explicit_symbols:
                    functions.append(stmt.name)
            elif not stmt.name.startswith("_"):
                functions.append(stmt.name)
        elif isinstance(stmt, ast.ClassDef):
            if explicit_symbols is not None:
                if stmt.name in explicit_symbols:
                    classes.append(stmt.name)
            elif not stmt.name.startswith("_"):
                classes.append(stmt.name)

    if not functions and not classes:
        return []

    wrapper_lines = [
        "\n",
        f"from {package}.{RUNTIME_MODULE} import wrap_class as _seal_wrap_cls, wrap_function as _seal_wrap_fn\n",
    ]
    features: list[str] = []
    for name in functions:
        feature = rel_module if granularity == "module" else f"{rel_module}.{name}"
        wrapper_lines.append(f'{name} = _seal_wrap_fn({name}, "{feature}")\n')
        if feature not in features:
            features.append(feature)
    for name in classes:
        feature = rel_module if granularity == "module" else f"{rel_module}.{name}"
        wrapper_lines.append(f'_seal_wrap_cls({name}, "{feature}")\n')
        if feature not in features:
            features.append(feature)

    lines = source.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    if main_line is not None:
        lines[main_line:main_line] = wrapper_lines
    else:
        lines.extend(wrapper_lines)
    file_path.write_text("".join(lines), encoding="utf-8")
    return features


def instrument_staging(stage_package_dir: Path, config: ReleaseConfig) -> InstrumentationReport:
    """Instrument staged package files in place without touching the original project."""
    package = config.library.package
    import_hooked = False
    instrumented: dict[str, list[str]] = {}

    if config.telemetry.enabled and config.telemetry.track_import:
        init_file = stage_package_dir / "__init__.py"
        if init_file.is_file():
            _inject_import_hook(init_file, package)
            import_hooked = True

    if not config.telemetry.enabled or not config.telemetry.track_modules:
        return InstrumentationReport(import_hooked=import_hooked, instrumented_modules=instrumented)

    for py_file in sorted(stage_package_dir.rglob("*.py")):
        rel_parts = py_file.relative_to(stage_package_dir).with_suffix("").parts
        if rel_parts == (RUNTIME_MODULE,):
            continue
        if rel_parts[-1] == "__init__":
            # Skip package __init__.py re-export files unless explicitly named with :symbol
            rel_module = ".".join(rel_parts[:-1]) if len(rel_parts) > 1 else ""
            if not rel_module:
                continue
        else:
            rel_module = ".".join(rel_parts)
        full_module = f"{package}.{rel_module}"
        matched, explicit_symbols = _match_module_patterns(
            rel_module, full_module, config.telemetry.track_modules
        )
        if not matched:
            continue
        # Only instrument __init__.py if symbols were explicitly requested or if functions/classes are defined there
        features = _inject_module_wrappers(
            py_file,
            package=package,
            rel_module=rel_module,
            explicit_symbols=explicit_symbols,
            granularity=config.telemetry.granularity,
        )
        if features:
            instrumented[rel_module] = features

    return InstrumentationReport(import_hooked=import_hooked, instrumented_modules=instrumented)
