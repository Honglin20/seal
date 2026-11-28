"""Temporary project assembly; source files are never edited in place."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import tomlkit

from .fingerprints import source_fingerprint
from .project import BuildError, Project, inside, metadata_files, runtime_config, source_digest


def assemble(project: Project, stage: Path) -> dict:
    # Reject escapes even in package data, before following any symlink.
    for item in (project.root / "src").rglob("*"):
        inside(project.root, item.relative_to(project.root).as_posix())
        if item.is_dir() and (item.is_symlink() or getattr(item.lstat(), "st_reparse_tag", 0)):
            raise BuildError("Directory links/junctions are not supported in src")
    shutil.copytree(
        project.root / "src",
        stage / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "*.egg-info"),
    )
    for source in metadata_files(project.root, project.data):
        destination = stage / source.relative_to(project.root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)

    doc = tomlkit.parse((project.root / "pyproject.toml").read_text(encoding="utf-8"))
    doc["build-system"] = {
        "requires": ["setuptools>=75", "wheel>=0.45", "Cython>=3,<4"],
        "build-backend": "setuptools.build_meta",
    }
    setuptools = doc.setdefault("tool", tomlkit.table()).setdefault("setuptools", tomlkit.table())
    setuptools.setdefault("package-dir", {"": "src"})
    setuptools.setdefault("packages", {"find": {"where": ["src"], "namespaces": False}})
    setuptools.setdefault("include-package-data", False)
    package_data = setuptools.setdefault("package-data", tomlkit.table())
    patterns = list(package_data.get(project.package, []))
    if "_seal_config.json" not in patterns:
        patterns.append("_seal_config.json")
    package_data[project.package] = patterns
    (stage / "pyproject.toml").write_text(tomlkit.dumps(doc), encoding="utf-8")

    digest = source_digest(project)
    config = runtime_config(project, release=True, build_id=digest[:24])
    binding_dir = stage / project.package_dir.relative_to(project.root)
    (binding_dir / "_seal_config.json").write_text(
        json.dumps(config, sort_keys=True) + "\n", encoding="utf-8"
    )
    modules = []
    for source in project.protected:
        relative = source.relative_to(project.root).as_posix()
        module = (
            source.relative_to(project.root / "src").with_suffix("").as_posix().replace("/", ".")
        )
        modules.append(
            {
                "module": module,
                "source": relative,
                "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "source_fingerprint": source_fingerprint(source.read_bytes()),
            }
        )
    if len({m["module"] for m in modules}) != len(modules):
        raise BuildError("Two source files map to the same compiled module")
    compiler = os.environ.get("SEAL_BUILD_COMPILER")
    if compiler not in (None, "mingw32", "msvc", "unix"):
        raise BuildError("SEAL_BUILD_COMPILER must be mingw32, msvc, or unix")
    if compiler:
        (stage / "setup.cfg").write_text(
            "[build_ext]\ncompiler = " + compiler + "\n", encoding="utf-8"
        )
    setup = f"""from pathlib import Path
import os
import sys
from setuptools import Extension, setup
from setuptools.command.build_py import build_py
from Cython.Build import cythonize

MODULES = {modules!r}
PROTECTED = {{entry["module"] for entry in MODULES}}

class PublicSources(build_py):
    def find_package_modules(self, package, package_dir):
        return [entry for entry in super().find_package_modules(package, package_dir)
                if entry[0] + "." + entry[1] not in PROTECTED]

macros = [("MS_WIN64", "1")] if os.name == "nt" and sys.maxsize > 2**32 and os.environ.get("SEAL_BUILD_COMPILER") == "mingw32" else []
extensions = [Extension(entry["module"], [entry["source"]], define_macros=macros)
              for entry in MODULES]
setup(ext_modules=cythonize(extensions, build_dir=".seal-generated",
      compiler_directives={{"language_level": 3, "binding": True, "embedsignature": True,
                            "annotation_typing": False}}),
      cmdclass={{"build_py": PublicSources}})
"""
    (stage / "setup.py").write_text(setup, encoding="utf-8")
    return {
        "schema_version": 1,
        "project": project.name,
        "version": project.version,
        "build_id": digest[:24],
        "config_sha256": hashlib.sha256(
            json.dumps(project.seal, sort_keys=True).encode()
        ).hexdigest(),
        "source_sha256": digest,
        "modules": modules,
    }
