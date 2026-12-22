"""Declarative seal.toml configuration for zero-touch library releases."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from packaging.utils import canonicalize_name
from packaging.version import Version

from seal.records import finite_number, identifier

DEFAULT_CONFIG_NAME = "seal.toml"
SUPPORTED_GRANULARITIES = ("module", "symbol")
SUPPORTED_FORMATS = ("wheel", "release-tree")


class ReleaseError(ValueError):
    """Raised when release configuration, instrumentation, compilation, or packaging fails."""


@dataclass(frozen=True)
class LibraryConfig:
    name: str
    package: str
    stack: str
    version: str
    source_root: Path  # Either project_root or project_root / "src"
    package_dir: Path


@dataclass(frozen=True)
class CompileConfig:
    backend: str
    targets: tuple[str, ...]
    strip: bool = True
    compile_runtime: bool = False


@dataclass(frozen=True)
class TelemetryConfig:
    enabled: bool
    endpoint: str
    track_import: bool
    track_modules: tuple[str, ...]
    granularity: str = "module"
    request_timeout: float = 1.5


@dataclass(frozen=True)
class OutputConfig:
    formats: tuple[str, ...] = ("wheel",)


@dataclass(frozen=True)
class ReleaseConfig:
    project_root: Path
    config_path: Path
    library: LibraryConfig
    compile: CompileConfig
    telemetry: TelemetryConfig
    output: OutputConfig


def _check_id(value: object, name: str) -> str:
    try:
        return identifier(value, name)
    except ValueError as exc:
        raise ReleaseError(str(exc)) from exc


def _resolve_package_layout(root: Path, package: str) -> tuple[Path, Path]:
    if not isinstance(package, str) or not package or not all(p.isidentifier() for p in package.split(".")):
        raise ReleaseError(f"library.package must be a valid Python package name: {package!r}")
    rel = Path(*package.split("."))
    candidates = [root / "src" / rel, root / rel]
    for candidate in candidates:
        if (candidate / "__init__.py").is_file():
            source_root = root / "src" if candidate == candidates[0] else root
            return source_root, candidate
    raise ReleaseError(
        f"Package {package!r} not found under {root / 'src'} or {root} (missing __init__.py)"
    )


def _read_pyproject_meta(root: Path) -> dict:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return {}
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        return data.get("project", {}) if isinstance(data, dict) else {}
    except (ValueError, UnicodeError):
        return {}


def _validate_target(package_dir: Path, target: str) -> str:
    if not isinstance(target, str) or not target.strip():
        raise ReleaseError(f"Invalid compile target: {target!r}")
    posix = PurePosixPath(target)
    if posix.is_absolute() or ".." in posix.parts or "\\" in target or ":" in target:
        raise ReleaseError(f"Compile target must be a relative path under the package: {target!r}")
    parts = target.strip("/").split("/")
    if not all(part.isidentifier() for part in parts):
        raise ReleaseError(
            f"Compile target segments must be valid Python identifiers (e.g. 'b' or 'sub/core'): {target!r}"
        )
    resolved = (package_dir / Path(*parts)).resolve()
    try:
        resolved.relative_to(package_dir.resolve())
    except ValueError as exc:
        raise ReleaseError(f"Compile target escapes package directory: {target!r}") from exc
    if not (resolved / "__init__.py").is_file():
        raise ReleaseError(
            f"Compile target must be a subpackage directory containing __init__.py: {target!r}"
        )
    return "/".join(parts)


def load_release_config(project_path: str | Path, config_path: str | Path | None = None) -> ReleaseConfig:
    """Load and validate seal.toml for a target library without requiring changes to its source."""
    root = Path(project_path).resolve()
    if not root.is_dir():
        raise ReleaseError(f"Project directory does not exist: {root}")
    cfg_file = Path(config_path).resolve() if config_path else (root / DEFAULT_CONFIG_NAME)
    if not cfg_file.is_file():
        raise ReleaseError(f"Release config file not found: {cfg_file}")
    try:
        raw = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise ReleaseError(f"Invalid TOML in {cfg_file}: {exc}") from exc

    allowed_sections = {"library", "compile", "telemetry", "output"}
    unknown = set(raw) - allowed_sections
    if unknown:
        raise ReleaseError(f"Unknown sections in {cfg_file.name}: {', '.join(sorted(unknown))}")

    pyproject_meta = _read_pyproject_meta(root)

    # [library]
    lib_raw = raw.get("library")
    if not isinstance(lib_raw, dict):
        raise ReleaseError("[library] section is required")
    package = lib_raw.get("package")
    source_root, package_dir = _resolve_package_layout(root, package)
    raw_name = lib_raw.get("name") or pyproject_meta.get("name") or package
    _check_id(raw_name, "library.name")
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", raw_name):
        raise ReleaseError(f"Invalid library.name: {raw_name!r}")
    name = canonicalize_name(raw_name)
    stack = _check_id(lib_raw.get("stack", "default"), "library.stack")
    raw_version = lib_raw.get("version") or pyproject_meta.get("version") or "0.1.0"
    try:
        version = _check_id(str(Version(str(raw_version))), "library.version")
    except ValueError as exc:
        raise ReleaseError(f"Invalid library.version: {raw_version!r}") from exc
    library = LibraryConfig(
        name=name,
        package=package,
        stack=stack,
        version=version,
        source_root=source_root,
        package_dir=package_dir,
    )

    # [compile]
    comp_raw = raw.get("compile", {})
    if not isinstance(comp_raw, dict):
        raise ReleaseError("[compile] must be a table")
    backend = comp_raw.get("backend", "nuitka")
    if not isinstance(backend, str) or not backend.strip():
        raise ReleaseError("compile.backend must be a nonempty string")
    raw_targets = comp_raw.get("targets", [])
    if not isinstance(raw_targets, list):
        raise ReleaseError("compile.targets must be a list of subpackage paths")
    targets = tuple(_validate_target(package_dir, t) for t in raw_targets)
    if len(set(targets)) != len(targets):
        raise ReleaseError("Duplicate entries in compile.targets")
    # Reject nested compile targets (e.g. both 'b' and 'b/sub')
    for target in targets:
        for other in targets:
            if other != target and other.startswith(target + "/"):
                raise ReleaseError(
                    f"Nested compile targets are redundant/unsupported: {target!r} and {other!r}"
                )
    strip = comp_raw.get("strip", True)
    compile_runtime = comp_raw.get("compile_runtime", False)
    if type(strip) is not bool or type(compile_runtime) is not bool:
        raise ReleaseError("compile.strip and compile.compile_runtime must be booleans")
    compile_cfg = CompileConfig(
        backend=backend,
        targets=targets,
        strip=strip,
        compile_runtime=compile_runtime,
    )

    # [telemetry]
    tel_raw = raw.get("telemetry", {})
    if not isinstance(tel_raw, dict):
        raise ReleaseError("[telemetry] must be a table")
    enabled = tel_raw.get("enabled", True)
    if type(enabled) is not bool:
        raise ReleaseError("telemetry.enabled must be a boolean")
    endpoint = tel_raw.get("endpoint", "http://127.0.0.1:4318/v1/records")
    if not isinstance(endpoint, str):
        raise ReleaseError("telemetry.endpoint must be a string")
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise ReleaseError("telemetry.endpoint must be an HTTP(S) URL without credentials or fragment")
    track_import = tel_raw.get("track_import", True)
    if type(track_import) is not bool:
        raise ReleaseError("telemetry.track_import must be a boolean")
    raw_track = tel_raw.get("track_modules", list(targets))
    if not isinstance(raw_track, list) or not all(isinstance(x, str) and x.strip() for x in raw_track):
        raise ReleaseError("telemetry.track_modules must be a list of nonempty strings")
    granularity = tel_raw.get("granularity", "module")
    if granularity not in SUPPORTED_GRANULARITIES:
        raise ReleaseError(f"telemetry.granularity must be one of {SUPPORTED_GRANULARITIES}")
    request_timeout = tel_raw.get("request_timeout", 1.5)
    if not finite_number(request_timeout) or request_timeout <= 0:
        raise ReleaseError("telemetry.request_timeout must be a positive finite number")
    telemetry = TelemetryConfig(
        enabled=enabled,
        endpoint=endpoint,
        track_import=track_import,
        track_modules=tuple(raw_track),
        granularity=granularity,
        request_timeout=float(request_timeout),
    )

    # [output]
    out_raw = raw.get("output", {})
    if not isinstance(out_raw, dict):
        raise ReleaseError("[output] must be a table")
    raw_formats = out_raw.get("formats", ["wheel"])
    if not isinstance(raw_formats, list) or not raw_formats:
        raise ReleaseError("output.formats must be a nonempty list")
    for fmt in raw_formats:
        if fmt not in SUPPORTED_FORMATS:
            raise ReleaseError(f"Unsupported output format {fmt!r}; expected one of {SUPPORTED_FORMATS}")
    output = OutputConfig(formats=tuple(dict.fromkeys(raw_formats)))

    return ReleaseConfig(
        project_root=root,
        config_path=cfg_file,
        library=library,
        compile=compile_cfg,
        telemetry=telemetry,
        output=output,
    )


def init_release_config(
    project_path: str | Path,
    *,
    package: str,
    name: str | None = None,
    stack: str = "default",
    targets: list[str] | None = None,
    endpoint: str = "http://127.0.0.1:4318/v1/records",
    output_path: str | Path | None = None,
) -> Path:
    """Generate a clean declarative seal.toml without modifying any source files."""
    root = Path(project_path).resolve()
    _resolve_package_layout(root, package)
    pyproject_meta = _read_pyproject_meta(root)
    resolved_name = name or pyproject_meta.get("name") or package
    resolved_version = pyproject_meta.get("version") or "0.1.0"
    target_list = targets or []
    dest = Path(output_path).resolve() if output_path else (root / DEFAULT_CONFIG_NAME)
    if dest.exists():
        raise ReleaseError(f"Config file already exists: {dest}")

    targets_toml = ", ".join(f'"{t}"' for t in target_list)
    content = f'''[library]
name = "{resolved_name}"
package = "{package}"
stack = "{stack}"
version = "{resolved_version}"

[compile]
backend = "nuitka"          # "nuitka" (1 .so per folder) | "cython" | "none"
targets = [{targets_toml}]
strip = true
compile_runtime = false

[telemetry]
enabled = true
endpoint = "{endpoint}"
track_import = true
track_modules = [{targets_toml}]
granularity = "module"      # "module" (file-level) | "symbol" (function/class-level)
request_timeout = 1.5

[output]
formats = ["wheel", "release-tree"]
'''
    dest.write_text(content, encoding="utf-8")
    # Validate the generated config right away.
    load_release_config(root, dest)
    return dest
