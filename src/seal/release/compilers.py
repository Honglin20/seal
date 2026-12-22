"""Pluggable compiler backends (Strategy pattern) for compiling selected subpackages into .so/.pyd."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from .config import ReleaseConfig, ReleaseError
from .instrumenter import RUNTIME_MODULE


@dataclass(frozen=True)
class CompiledArtifact:
    target: str
    binaries: tuple[str, ...]  # relative POSIX paths under stage source_root


class CompilerBackend(ABC):
    """Interface for pluggable native compilation strategies."""

    name: str

    @abstractmethod
    def compile_target(
        self,
        *,
        stage_root: Path,
        stage_package_dir: Path,
        target: str,
        strip: bool,
    ) -> CompiledArtifact:
        """Compile a subpackage directory in staging and remove its original .py sources."""

    def compile_module_file(
        self,
        *,
        stage_root: Path,
        module_file: Path,
        strip: bool,
    ) -> Path:
        """Compile a single standalone .py module (e.g. _seal_rt.py) into a native extension."""
        raise ReleaseError(f"Compiler backend {self.name!r} does not support single-file compilation")


def _strip_binary(path: Path) -> None:
    if sys.platform.startswith("linux") and shutil.which("strip"):
        subprocess.run(["strip", "--strip-unneeded", str(path)], check=True)


class NoOpCompiler(CompilerBackend):
    """Leaves target directories as plain Python (useful for dry-runs or telemetry-only releases)."""

    name = "none"

    def compile_target(
        self,
        *,
        stage_root: Path,
        stage_package_dir: Path,
        target: str,
        strip: bool,
    ) -> CompiledArtifact:
        return CompiledArtifact(target=target, binaries=())

    def compile_module_file(
        self,
        *,
        stage_root: Path,
        module_file: Path,
        strip: bool,
    ) -> Path:
        return module_file


class NuitkaPackageCompiler(CompilerBackend):
    """Compile an entire subpackage folder into ONE single .so/.pyd via Nuitka --mode=package."""

    name = "nuitka"

    def _run_nuitka(self, args: list[str], cwd: Path) -> None:
        result = subprocess.run(
            [sys.executable, "-m", "nuitka", *args],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[-1500:]
            raise ReleaseError(f"Nuitka compilation failed (exit {result.returncode}):\n{detail}")

    def compile_target(
        self,
        *,
        stage_root: Path,
        stage_package_dir: Path,
        target: str,
        strip: bool,
    ) -> CompiledArtifact:
        sub_dir = stage_package_dir / Path(*target.split("/"))
        if not (sub_dir / "__init__.py").is_file():
            raise ReleaseError(f"Missing subpackage directory in staging: {sub_dir}")
        leaf_name = sub_dir.name
        with tempfile.TemporaryDirectory(prefix=f"seal-nuitka-{leaf_name}-") as tmp:
            out_dir = Path(tmp)
            self._run_nuitka(
                [
                    "--mode=package",
                    str(sub_dir),
                    "--no-pyi-file",
                    "--remove-output",
                    f"--output-dir={out_dir}",
                ],
                cwd=stage_root,
            )
            matches = sorted(out_dir.glob(f"{leaf_name}.*.so")) + sorted(
                out_dir.glob(f"{leaf_name}.*.pyd")
            )
            if len(matches) != 1:
                raise ReleaseError(f"Expected 1 compiled extension for {target!r}, found {matches}")
            binary = matches[0]
            if strip:
                _strip_binary(binary)
            destination = sub_dir.parent / binary.name
            shutil.rmtree(sub_dir)
            shutil.copy2(binary, destination)
        rel_bin = destination.relative_to(stage_root).as_posix()
        return CompiledArtifact(target=target, binaries=(rel_bin,))

    def compile_module_file(
        self,
        *,
        stage_root: Path,
        module_file: Path,
        strip: bool,
    ) -> Path:
        stem = module_file.stem
        with tempfile.TemporaryDirectory(prefix=f"seal-nuitka-{stem}-") as tmp:
            out_dir = Path(tmp)
            self._run_nuitka(
                [
                    "--mode=module",
                    str(module_file),
                    "--no-pyi-file",
                    "--remove-output",
                    f"--output-dir={out_dir}",
                ],
                cwd=stage_root,
            )
            matches = sorted(out_dir.glob(f"{stem}.*.so")) + sorted(out_dir.glob(f"{stem}.*.pyd"))
            if len(matches) != 1:
                raise ReleaseError(f"Expected 1 compiled extension for {stem!r}, found {matches}")
            binary = matches[0]
            if strip:
                _strip_binary(binary)
            destination = module_file.parent / binary.name
            module_file.unlink()
            shutil.copy2(binary, destination)
            return destination


class CythonModuleCompiler(CompilerBackend):
    """Compile every .py module under a target subpackage into native .so/.pyd extensions via Cython."""

    name = "cython"

    def _compile_files(
        self,
        *,
        stage_root: Path,
        source_root: Path,
        files: list[Path],
        strip: bool,
    ) -> list[Path]:
        if not files:
            return []
        entries = []
        for py_file in files:
            rel_mod = ".".join(py_file.relative_to(source_root).with_suffix("").parts)
            entries.append((rel_mod, py_file.relative_to(stage_root).as_posix()))

        with tempfile.TemporaryDirectory(prefix="seal-cython-") as tmp:
            build_dir = Path(tmp) / "build"
            setup_file = Path(tmp) / "setup_cython.py"
            setup_file.write_text(
                f"""from setuptools import Extension, setup
from Cython.Build import cythonize

ENTRIES = {entries!r}
extensions = [Extension(mod, [src]) for mod, src in ENTRIES]
setup(
    ext_modules=cythonize(
        extensions,
        build_dir={str(Path(tmp) / 'gen')!r},
        compiler_directives={{
            "language_level": 3,
            "binding": True,
            "annotation_typing": False,
        }},
    ),
)
""",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(setup_file),
                    "build_ext",
                    "--build-lib",
                    str(source_root),
                    "--build-temp",
                    str(build_dir),
                ],
                cwd=stage_root,
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip()[-1500:]
                raise ReleaseError(f"Cython compilation failed (exit {result.returncode}):\n{detail}")

        produced: list[Path] = []
        for py_file in files:
            stem = py_file.stem
            matches = sorted(py_file.parent.glob(f"{stem}.*.so")) + sorted(
                py_file.parent.glob(f"{stem}.*.pyd")
            )
            if not matches:
                raise ReleaseError(f"Missing compiled Cython extension for {py_file}")
            binary = matches[0]
            if strip:
                _strip_binary(binary)
            py_file.unlink()
            produced.append(binary)
        return produced

    def compile_target(
        self,
        *,
        stage_root: Path,
        stage_package_dir: Path,
        target: str,
        strip: bool,
    ) -> CompiledArtifact:
        sub_dir = stage_package_dir / Path(*target.split("/"))
        source_root = stage_package_dir.parent
        # Keep thin __init__.py if empty or compile all non-__init__ modules; compile __init__.py too if it defines code.
        py_files = sorted(p for p in sub_dir.rglob("*.py") if p.name != "__init__.py")
        produced = self._compile_files(
            stage_root=stage_root, source_root=source_root, files=py_files, strip=strip
        )
        return CompiledArtifact(
            target=target,
            binaries=tuple(p.relative_to(stage_root).as_posix() for p in produced),
        )

    def compile_module_file(
        self,
        *,
        stage_root: Path,
        module_file: Path,
        strip: bool,
    ) -> Path:
        produced = self._compile_files(
            stage_root=stage_root,
            source_root=module_file.parent.parent,
            files=[module_file],
            strip=strip,
        )
        return produced[0]


_COMPILERS: dict[str, CompilerBackend] = {
    "nuitka": NuitkaPackageCompiler(),
    "cython": CythonModuleCompiler(),
    "none": NoOpCompiler(),
}


def register_compiler(backend: CompilerBackend) -> None:
    """Register a custom CompilerBackend strategy by name."""
    if not isinstance(backend, CompilerBackend) or not backend.name:
        raise TypeError("backend must be a CompilerBackend instance with a nonempty name")
    _COMPILERS[backend.name] = backend


def get_compiler(name: str) -> CompilerBackend:
    if name not in _COMPILERS:
        available = ", ".join(sorted(_COMPILERS))
        raise ReleaseError(f"Unknown compiler backend {name!r}; available: {available}")
    return _COMPILERS[name]


def compile_staging(
    *,
    stage_root: Path,
    stage_package_dir: Path,
    config: ReleaseConfig,
) -> list[CompiledArtifact]:
    """Run the selected compiler backend over all configured targets (and optionally _seal_rt)."""
    compiler = get_compiler(config.compile.backend)
    artifacts: list[CompiledArtifact] = []
    for target in config.compile.targets:
        artifacts.append(
            compiler.compile_target(
                stage_root=stage_root,
                stage_package_dir=stage_package_dir,
                target=target,
                strip=config.compile.strip,
            )
        )
    if config.compile.compile_runtime and config.telemetry.enabled:
        rt_file = stage_package_dir / f"{RUNTIME_MODULE}.py"
        if rt_file.is_file():
            compiled_rt = compiler.compile_module_file(
                stage_root=stage_root,
                module_file=rt_file,
                strip=config.compile.strip,
            )
            artifacts.append(
                CompiledArtifact(
                    target=RUNTIME_MODULE,
                    binaries=(compiled_rt.relative_to(stage_root).as_posix(),),
                )
            )
    return artifacts
