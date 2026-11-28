"""Public build frontend; both CLI and CI delegate to the PEP 517 backend."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .audit import inspect_wheel
from .project import BuildError, load_project


def build_project(
    path: str | Path, output_dir: str | Path | None = None, *, no_isolation: bool = False
) -> Path:
    project = load_project(path)
    destination = Path(output_dir).resolve() if output_dir else project.root / "dist"
    # A private output directory prevents accidentally accepting an older wheel.
    with tempfile.TemporaryDirectory(prefix="seal-frontend-") as temporary:
        command = [sys.executable, "-m", "build", "--wheel", "--outdir", temporary]
        if no_isolation:
            command.append("--no-isolation")
        subprocess.run(command, cwd=project.root, check=True)
        wheels = list(Path(temporary).glob("*.whl"))
        if len(wheels) != 1:
            raise BuildError("Build must produce exactly one new wheel")
        inspect_wheel(wheels[0])
        destination.mkdir(parents=True, exist_ok=True)
        final = destination / wheels[0].name
        staging = destination / (final.name + ".tmp")
        try:
            staging.write_bytes(wheels[0].read_bytes())
            os.replace(staging, final)
        finally:
            staging.unlink(missing_ok=True)
        return final
