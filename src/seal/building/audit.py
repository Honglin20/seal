"""Fail-closed wheel protection inspection, independent of the build process."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path, PurePosixPath

from packaging.utils import parse_wheel_filename

from .fingerprints import contains_source, normalize_source, validate_fingerprint
from .project import BuildError

MANIFEST_NAME = "seal-build.json"
FORBIDDEN = {
    ".pyc",
    ".pyo",
    ".c",
    ".cpp",
    ".cxx",
    ".o",
    ".obj",
    ".pdb",
    ".zip",
    ".whl",
    ".tar",
    ".gz",
    ".7z",
}


def inspect_wheel(path: str | Path) -> dict:
    path = Path(path)
    try:
        _, _, _, tags = parse_wheel_filename(path.name)
        if any(tag.platform == "any" for tag in tags):
            raise BuildError("Protected wheels must have a native platform tag")
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise BuildError("Duplicate wheel members")
            for name in names:
                member = PurePosixPath(name)
                if member.is_absolute() or ".." in member.parts or "\\" in name:
                    raise BuildError("Unsafe wheel member")
                if member.suffix.lower() in FORBIDDEN or "__pycache__" in member.parts:
                    raise BuildError(f"Forbidden implementation/build artifact in wheel: {name}")
            manifests = [n for n in names if n.endswith(".dist-info/" + MANIFEST_NAME)]
            if len(manifests) != 1:
                raise BuildError("Expected exactly one SEAL build manifest")
            manifest = json.loads(archive.read(manifests[0]))
            if manifest.get("schema_version") != 1 or not manifest.get("modules"):
                raise BuildError("Missing or unsupported protection manifest")
            if set(manifest.get("wheel_tags", [])) != {str(tag) for tag in tags}:
                raise BuildError("Manifest wheel tags disagree with filename")
            source_fingerprints = []
            native_artifacts = set()
            for module in manifest["modules"]:
                source = PurePosixPath(module["source"])
                if source.parts[0] != "src" or ".." in source.parts or source.is_absolute():
                    raise BuildError("Unsafe source path in manifest")
                stem = source.relative_to("src").with_suffix("").as_posix()
                forbidden = {stem + suffix for suffix in (".py", ".pyx", ".html", ".c", ".cpp")}
                if forbidden.intersection(names):
                    raise BuildError(f"Protected source leaked: {module['module']}")
                artifact = module["artifact"]
                if (
                    artifact not in names
                    or not artifact.startswith(stem + ".")
                    or not artifact.endswith((".pyd", ".so"))
                ):
                    raise BuildError(f"Missing native artifact for {module['module']}")
                blob = archive.read(artifact)
                if not blob.startswith(
                    (b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf")
                ):
                    raise BuildError("Native artifact has an invalid executable header")
                if hashlib.sha256(blob).hexdigest() != module["artifact_sha256"]:
                    raise BuildError("Native artifact hash mismatch")
                source_fingerprints.append(validate_fingerprint(module.get("source_fingerprint")))
                native_artifacts.add(artifact)
            for name in names:
                if name not in native_artifacts and contains_source(
                    archive.read(name), source_fingerprints
                ):
                    raise BuildError(f"Protected source embedded in wheel: {name}")
                if name.endswith(".dist-info/METADATA"):
                    # setuptools indents multiline License headers by eight
                    # spaces. Check that representation as well as raw text.
                    headers = normalize_source(archive.read(name)).partition(b"\n\n")[0]
                    unfolded = headers.replace(b"\n        ", b"\n")
                    if contains_source(unfolded, source_fingerprints):
                        raise BuildError(f"Protected source embedded in wheel metadata: {name}")
    except (zipfile.BadZipFile, KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, BuildError):
            raise
        raise BuildError(f"Invalid wheel or manifest: {exc}") from exc
    return {
        "valid": True,
        "wheel": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "manifest": manifest,
    }
