"""End-to-end zero-touch release orchestrator."""

from __future__ import annotations

import hashlib
import shutil
import sys
import sysconfig
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .compilers import CompiledArtifact, compile_staging
from .config import ReleaseConfig, load_release_config
from .instrumenter import RUNTIME_MODULE, InstrumentationReport, instrument_staging
from .packager import get_packager
from .runtime_template import render_vendored_runtime

_IGNORE_PATTERNS = (
    ".git",
    ".venv",
    "venv",
    "dist",
    "build",
    "__pycache__",
    "*.pyc",
    "*.pyo",
    "*.egg-info",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
)


@dataclass(frozen=True)
class ReleaseResult:
    project: str
    package: str
    stack: str
    version: str
    build_id: str
    compiler: str
    instrumentation: InstrumentationReport
    compiled: tuple[CompiledArtifact, ...]
    outputs: dict[str, Path]

    def to_dict(self) -> dict:
        return {
            "project": self.project,
            "package": self.package,
            "stack": self.stack,
            "version": self.version,
            "build_id": self.build_id,
            "compiler": self.compiler,
            "import_hooked": self.instrumentation.import_hooked,
            "instrumented_modules": self.instrumentation.instrumented_modules,
            "compiled": [
                {"target": a.target, "binaries": list(a.binaries)} for a in self.compiled
            ],
            "outputs": {fmt: str(path) for fmt, path in self.outputs.items()},
        }


def _compute_build_id(config: ReleaseConfig) -> str:
    h = hashlib.sha256()
    h.update(f"{config.library.name}:{config.library.version}:{config.compile.backend}".encode())
    h.update(str(sys.implementation.cache_tag).encode())
    h.update(sysconfig.get_platform().encode())
    for p in sorted(config.library.package_dir.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        h.update(p.relative_to(config.library.package_dir).as_posix().encode() + b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()[:24]


def release_project(
    project_path: str | Path,
    *,
    config_path: str | Path | None = None,
    out_dir: str | Path | None = None,
) -> ReleaseResult:
    """Build protected + instrumented release artifacts without modifying the source project."""
    config = load_release_config(project_path, config_path)
    output_root = Path(out_dir).resolve() if out_dir else (config.project_root / "dist")
    output_root.mkdir(parents=True, exist_ok=True)
    build_id = _compute_build_id(config)

    with tempfile.TemporaryDirectory(prefix="seal-release-") as tmp:
        stage_root = Path(tmp) / "stage"
        shutil.copytree(
            config.project_root,
            stage_root,
            ignore=shutil.ignore_patterns(*_IGNORE_PATTERNS),
        )
        rel_source = config.library.source_root.relative_to(config.project_root)
        rel_pkg = config.library.package_dir.relative_to(config.project_root)
        stage_source_root = stage_root / rel_source
        stage_package_dir = stage_root / rel_pkg

        # 1. Vendor the zero-dependency telemetry runtime into staging
        if config.telemetry.enabled:
            rt_source = render_vendored_runtime(
                stack=config.library.stack,
                project=config.library.name,
                version=config.library.version,
                build_id=build_id,
                endpoint=config.telemetry.endpoint,
                enabled=config.telemetry.enabled,
                request_timeout=config.telemetry.request_timeout,
            )
            (stage_package_dir / f"{RUNTIME_MODULE}.py").write_text(rt_source, encoding="utf-8")

        # 2. Zero-touch AST instrumentation on the staging copy only
        report = instrument_staging(stage_package_dir, config)

        # 3. Compile target subpackages (e.g. b/, d/) using configured compiler backend
        compiled = tuple(
            compile_staging(
                stage_root=stage_root,
                stage_package_dir=stage_package_dir,
                config=config,
            )
        )

        # 4. Emit all requested output formats (wheel, release-tree)
        outputs: dict[str, Path] = {}
        for fmt in config.output.formats:
            packager = get_packager(fmt)
            outputs[fmt] = packager.package(
                stage_root=stage_root,
                stage_source_root=stage_source_root,
                config=config,
                out_dir=output_root,
            )

    return ReleaseResult(
        project=config.library.name,
        package=config.library.package,
        stack=config.library.stack,
        version=config.library.version,
        build_id=build_id,
        compiler=config.compile.backend,
        instrumentation=report,
        compiled=compiled,
        outputs=outputs,
    )
