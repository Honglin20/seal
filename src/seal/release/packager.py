"""Pluggable release packagers supporting both platform wheels and pip-install-e-compatible trees."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from abc import ABC, abstractmethod
from pathlib import Path

from .config import ReleaseConfig, ReleaseError


class ReleasePackager(ABC):
    """Interface for pluggable distribution output formats."""

    name: str

    @abstractmethod
    def package(
        self,
        *,
        stage_root: Path,
        stage_source_root: Path,
        config: ReleaseConfig,
        out_dir: Path,
    ) -> Path:
        """Produce a distributable artifact under out_dir and return its path."""


def _has_compiled_binaries(stage_source_root: Path) -> bool:
    return any(stage_source_root.rglob("*.so")) or any(stage_source_root.rglob("*.pyd"))


def _verify_no_leaks_in_tree(tree_package_dir: Path, config: ReleaseConfig) -> None:
    if config.compile.backend == "none":
        return
    for target in config.compile.targets:
        target_dir = tree_package_dir / Path(*target.split("/"))
        if config.compile.backend == "nuitka" and target_dir.exists():
            raise ReleaseError(f"Protected source directory still present: {target_dir}")
        if config.compile.backend == "cython":
            leaked = [p for p in target_dir.rglob("*.py") if p.name != "__init__.py"]
            if leaked:
                raise ReleaseError(f"Protected .py files leaked under {target}: {leaked}")


def _verify_no_leaks_in_wheel(wheel_path: Path, config: ReleaseConfig) -> None:
    if config.compile.backend == "none":
        return
    pkg = config.library.package
    with zipfile.ZipFile(wheel_path) as zf:
        names = zf.namelist()
    for target in config.compile.targets:
        prefix = f"{pkg}/{target}/"
        if config.compile.backend == "nuitka":
            leaked = [n for n in names if n.startswith(prefix)]
            if leaked:
                raise ReleaseError(f"Protected source leaked into wheel for {target}: {leaked}")
            parts = target.split("/")
            parent_prefix = f"{pkg}/" + ("/".join(parts[:-1]) + "/" if len(parts) > 1 else "")
            leaf = parts[-1]
            has_bin = any(
                n.startswith(f"{parent_prefix}{leaf}.") and n.endswith((".so", ".pyd"))
                for n in names
            )
            if not has_bin:
                raise ReleaseError(f"Compiled extension missing from wheel for target {target!r}")
        elif config.compile.backend == "cython":
            leaked = [
                n for n in names if n.startswith(prefix) and n.endswith(".py") and not n.endswith("/__init__.py")
            ]
            if leaked:
                raise ReleaseError(f"Protected .py source leaked into wheel for {target}: {leaked}")


def _ensure_editable_metadata(tree_root: Path, config: ReleaseConfig) -> None:
    """Ensure the release-tree has pyproject.toml or setup.py so `pip install -e .` always works."""
    if (tree_root / "pyproject.toml").is_file() or (tree_root / "setup.py").is_file():
        return
    is_src = config.library.source_root != config.project_root
    where = '["src"]' if is_src else '["."]'
    pkg = config.library.package
    (tree_root / "pyproject.toml").write_text(
        f"""[build-system]
requires = ["setuptools>=68", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "{config.library.name}"
version = "{config.library.version}"
requires-python = ">=3.10"

[tool.setuptools.packages.find]
where = {where}
include = ["{pkg}", "{pkg}.*"]

[tool.setuptools.package-data]
"*" = ["*.so", "*.pyd"]
""",
        encoding="utf-8",
    )


class ReleaseTreePackager(ReleasePackager):
    """Emit a clean source + .so directory that supports `pip install -e .` directly."""

    name = "release-tree"

    def package(
        self,
        *,
        stage_root: Path,
        stage_source_root: Path,
        config: ReleaseConfig,
        out_dir: Path,
    ) -> Path:
        dest = out_dir / f"{config.library.name}-{config.library.version}-release"
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(
            stage_root,
            dest,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "*.egg-info", "seal.toml"),
        )
        _ensure_editable_metadata(dest, config)
        rel_pkg = config.library.package_dir.relative_to(config.project_root)
        _verify_no_leaks_in_tree(dest / rel_pkg, config)
        return dest


class WheelPackager(ReleasePackager):
    """Emit a platform-tagged wheel containing open .py modules + compiled .so/.pyd extensions."""

    name = "wheel"

    def package(
        self,
        *,
        stage_root: Path,
        stage_source_root: Path,
        config: ReleaseConfig,
        out_dir: Path,
    ) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        is_src = config.library.source_root != config.project_root
        has_bins = _has_compiled_binaries(stage_source_root)
        pkg = config.library.package

        with tempfile.TemporaryDirectory(prefix="seal-wheel-") as tmp:
            build_stage = Path(tmp) / "src_stage"
            shutil.copytree(
                stage_root,
                build_stage,
                ignore=shutil.ignore_patterns(
                    "__pycache__", "*.pyc", "*.pyo", "*.egg-info", "seal.toml", "setup.py", "setup.cfg"
                ),
            )

            # Read optional dependencies / requires-python / description from original pyproject.toml
            orig_meta: dict = {}
            orig_pyproject = build_stage / "pyproject.toml"
            if orig_pyproject.is_file():
                try:
                    raw = tomllib.loads(orig_pyproject.read_text(encoding="utf-8"))
                    orig_meta = raw.get("project", {}) if isinstance(raw, dict) else {}
                except (ValueError, UnicodeError):
                    orig_meta = {}
                orig_pyproject.unlink()

            deps = orig_meta.get("dependencies", [])
            if not isinstance(deps, list):
                deps = []
            req_py = orig_meta.get("requires-python", ">=3.10")
            desc = orig_meta.get("description", "")
            where_dir = "src" if is_src else "."
            package_dir_arg = 'package_dir={"": "src"},' if is_src else ""

            (build_stage / "pyproject.toml").write_text(
                '[build-system]\nrequires = ["setuptools>=68", "wheel"]\nbuild-backend = "setuptools.build_meta"\n',
                encoding="utf-8",
            )
            (build_stage / "setup.py").write_text(
                f"""from setuptools import Distribution, find_packages, setup


class _Dist(Distribution):
    def has_ext_modules(self):
        return {has_bins!r}


setup(
    name={config.library.name!r},
    version={config.library.version!r},
    description={desc!r},
    python_requires={req_py!r},
    install_requires={deps!r},
    {package_dir_arg}
    packages=find_packages(where={where_dir!r}, include=[{pkg!r}, {pkg + ".*"!r}]),
    package_data={{"": ["*.so", "*.pyd"]}},
    include_package_data=False,
    distclass=_Dist,
)
""",
                encoding="utf-8",
            )

            wheel_tmp_out = Path(tmp) / "wheels"
            wheel_tmp_out.mkdir()
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "wheel",
                    "--no-build-isolation",
                    "--no-deps",
                    "--wheel-dir",
                    str(wheel_tmp_out),
                    str(build_stage),
                ],
                cwd=build_stage,
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip()[-1500:]
                raise ReleaseError(f"Wheel packaging failed (exit {result.returncode}):\n{detail}")

            wheels = list(wheel_tmp_out.glob("*.whl"))
            if len(wheels) != 1:
                raise ReleaseError(f"Expected 1 built wheel, got {wheels}")
            built = wheels[0]
            _verify_no_leaks_in_wheel(built, config)
            dest = out_dir / built.name
            shutil.copy2(built, dest)
            return dest


_PACKAGERS: dict[str, ReleasePackager] = {
    "wheel": WheelPackager(),
    "release-tree": ReleaseTreePackager(),
}


def register_packager(packager: ReleasePackager) -> None:
    """Register a custom ReleasePackager strategy by name."""
    if not isinstance(packager, ReleasePackager) or not packager.name:
        raise TypeError("packager must be a ReleasePackager instance with a nonempty name")
    _PACKAGERS[packager.name] = packager


def get_packager(name: str) -> ReleasePackager:
    if name not in _PACKAGERS:
        available = ", ".join(sorted(_PACKAGERS))
        raise ReleaseError(f"Unknown output format {name!r}; available: {available}")
    return _PACKAGERS[name]
