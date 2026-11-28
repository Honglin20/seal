"""PEP 517 backend for protected projects, shared by all build frontends."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from importlib.metadata import version
from pathlib import Path

from .building.audit import MANIFEST_NAME, inspect_wheel
from .building.project import BuildError, load_project
from .building.staging import assemble


def get_requires_for_build_wheel(config_settings=None):
    _settings(config_settings)
    return ["setuptools>=75", "wheel>=0.45", "Cython>=3,<4", "tomlkit>=0.13,<1"]


def _settings(settings):
    if settings:
        raise BuildError("Custom PEP 517 config-settings are not supported")


def _add_manifest(wheel: Path, manifest: dict) -> None:
    from packaging.utils import parse_wheel_filename
    from wheel.wheelfile import WheelFile

    with zipfile.ZipFile(wheel) as source:
        names = source.namelist()
        metadata = [name for name in names if name.endswith(".dist-info/WHEEL")]
        if len(metadata) != 1:
            raise BuildError("Expected one wheel metadata directory")
        dist_info = metadata[0].rsplit("/", 1)[0]
        for module in manifest["modules"]:
            stem = Path(module["source"]).relative_to("src").with_suffix("").as_posix()
            binaries = [
                name
                for name in names
                if name.startswith(stem + ".") and name.endswith((".so", ".pyd"))
            ]
            if len(binaries) != 1:
                raise BuildError(f"No unique compiled artifact for {module['module']}")
            module["artifact"] = binaries[0]
            module["artifact_sha256"] = hashlib.sha256(source.read(binaries[0])).hexdigest()
        manifest["wheel_tags"] = sorted(str(tag) for tag in parse_wheel_filename(wheel.name)[3])
        manifest["tools"] = {name: version(name) for name in ("Cython", "setuptools", "wheel")}
        # WheelFile recomputes RECORD for all members, including our manifest.
        temporary = wheel.with_name("repacked") / wheel.name
        temporary.parent.mkdir()
        with WheelFile(temporary, "w") as output:
            for item in source.infolist():
                if item.filename != dist_info + "/RECORD":
                    output.writestr(item, source.read(item.filename))
            output.writestr(
                dist_info + "/" + MANIFEST_NAME,
                json.dumps(manifest, sort_keys=True, indent=2).encode(),
            )
    os.replace(temporary, wheel)


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    _settings(config_settings)
    if metadata_directory is not None:
        raise BuildError("Pre-generated metadata is unsupported; build the wheel directly")
    project = load_project(Path.cwd())
    output = Path(wheel_directory).resolve()
    with tempfile.TemporaryDirectory(prefix="seal-build-") as directory:
        stage = Path(directory) / "project"
        stage.mkdir()
        manifest = assemble(project, stage)
        built = Path(directory) / "wheels"
        built.mkdir()
        # Public setuptools PEP 517 entrypoint runs in a subprocess so its global
        # setup state and cwd cannot leak into the embedding application.
        command = [
            sys.executable,
            "-c",
            "from setuptools.build_meta import build_wheel; build_wheel(" + repr(str(built)) + ")",
        ]
        subprocess.run(command, cwd=stage, check=True)
        wheels = list(built.glob("*.whl"))
        if len(wheels) != 1:
            raise BuildError("Backend must create one wheel")
        wheel = wheels[0]
        _add_manifest(wheel, manifest)
        inspect_wheel(wheel)
        output.mkdir(parents=True, exist_ok=True)
        destination = output / wheel.name
        pending = output / (wheel.name + ".tmp")
        try:
            pending.write_bytes(wheel.read_bytes())
            os.replace(pending, destination)
        finally:
            pending.unlink(missing_ok=True)
        return wheel.name


def build_sdist(sdist_directory, config_settings=None):
    raise BuildError("Protected projects cannot produce an sdist; use python -m build --wheel")


def get_requires_for_build_sdist(config_settings=None):
    raise BuildError("Protected projects cannot produce an sdist; use python -m build --wheel")


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    raise BuildError(
        "Protected editable builds are unsupported; develop from the disabled source binding"
    )


def get_requires_for_build_editable(config_settings=None):
    raise BuildError("Protected editable builds are unsupported")
