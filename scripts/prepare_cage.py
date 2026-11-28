"""Prepare a private CAGE build project; never vendor upstream source in SEAL."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import tomlkit


def prepare(source_root: Path, destination: Path, endpoint: str) -> dict:
    source_root, destination = source_root.resolve(), destination.resolve()
    if destination.exists():
        raise ValueError(
            "destination must be new; existing experiment evidence is never overwritten"
        )
    source = source_root / "torch_xpu" / "optim" / "cage.py"
    contents = source.read_bytes()
    head = subprocess.check_output(
        [
            "git",
            "-c",
            f"safe.directory={source_root.as_posix()}",
            "-C",
            str(source_root),
            "rev-parse",
            "HEAD",
        ],
        text=True,
    ).strip()
    destination.mkdir(parents=True)
    package = destination / "project" / "src" / "seal_cage_experiment"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        '"""Private CAGE integration experiment."""\n', encoding="utf-8"
    )
    (package / "cage_core.py").write_bytes(contents)
    snapshot = destination / "source_snapshot"
    snapshot.mkdir()
    (snapshot / "cage.py").write_bytes(contents)
    harness = Path(__file__).resolve().parents[1] / "examples" / "cage_harness"
    shutil.copyfile(harness / "experiment.py", package / "experiment.py")
    shutil.copyfile(harness / "run_installed.py", destination / "run_installed.py")
    run = datetime.now(UTC).strftime("%Y%m%d%H%M%S") + "." + uuid4().hex[:8]
    version = "0.1.0+run" + run
    document = tomlkit.document()
    document["project"] = {
        "name": "seal-cage-experiment",
        "version": version,
        "requires-python": ">=3.11",
        "dependencies": ["torch>=2"],
    }
    document["build-system"] = {
        "requires": ["setuptools>=75"],
        "build-backend": "setuptools.build_meta",
    }
    pyproject = package.parents[1] / "pyproject.toml"
    pyproject.write_text(tomlkit.dumps(document), encoding="utf-8")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "seal",
            "init",
            str(package.parents[1]),
            "--package",
            "seal_cage_experiment",
            "--stack",
            "research-stack",
        ],
        check=True,
    )
    document = tomlkit.parse(pyproject.read_text(encoding="utf-8"))
    document["tool"]["seal"]["build"]["compile"] = [
        "src/seal_cage_experiment/cage_core.py",
        "src/seal_cage_experiment/_seal.py",
    ]
    document["tool"]["seal"]["telemetry"] = {"enabled": True, "endpoint": endpoint}
    pyproject.write_text(tomlkit.dumps(document), encoding="utf-8")
    provenance = {
        "source": str(source),
        "source_head": head,
        "source_sha256": hashlib.sha256(contents).hexdigest(),
        "source_relative_path": "torch_xpu/optim/cage.py",
        "project": "seal-cage-experiment",
        "version": version,
        "stack": "research-stack",
        "endpoint": endpoint,
        "workdir": str(destination),
        "project_path": str(package.parents[1]),
        "oracle": "per-tensor absmax/127, round/clamp[-127,127], FP32 weights+bias; FP32 activations",
    }
    (destination / "provenance.json").write_text(
        json.dumps(provenance, indent=2) + "\n", encoding="utf-8"
    )
    return provenance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path("D:/Projects/torch_xpu"))
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--endpoint", default="http://127.0.0.1:4318/v1/traces")
    args = parser.parse_args()
    print(json.dumps(prepare(args.source_root, args.destination, args.endpoint), indent=2))


if __name__ == "__main__":
    main()
