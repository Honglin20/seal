from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import tomlkit

from seal.build_backend import build_editable, build_sdist
from seal.building.audit import inspect_wheel
from seal.building.ci import init_ci
from seal.building.project import BuildError, doctor, init_project, load_project
from seal.building.runner import build_project


def create_project(root: Path) -> Path:
    package = root / "src/sample_algo"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "from .core import identity, fail, Example\n", encoding="utf-8"
    )
    (package / "core.py").write_text(
        "from ._seal import track\n\n"
        "@track('probe.identity', tags=('scale',))\n"
        "def identity(value, *, scale=2):\n    return value\n\n"
        "@track('probe.failure')\n"
        "def fail(error):\n    raise error\n\n"
        "class Example:\n    @track('probe.method', tags=('value',))\n"
        "    def method(self, value=3):\n        return value\n",
        encoding="utf-8",
    )
    (package / "core.pyi").write_text(
        "def identity(value, *, scale: int = 2): ...\n", encoding="utf-8"
    )
    (root / "pyproject.toml").write_text(
        '[project]\nname="sample-algo"\nversion="1.2.0"\n'
        '[build-system]\nrequires=["setuptools"]\nbuild-backend="setuptools.build_meta"\n',
        encoding="utf-8",
    )
    return root


def protect(root: Path) -> None:
    path = root / "pyproject.toml"
    doc = tomlkit.parse(path.read_text(encoding="utf-8"))
    doc["tool"]["seal"]["build"]["compile"] = ["src/sample_algo/*.py"]
    path.write_text(tomlkit.dumps(doc), encoding="utf-8")


@pytest.fixture
def native_environment(monkeypatch):
    compiler = Path(__file__).resolve().parents[1] / ".tools/mingw64/bin"
    if os.name == "nt" and compiler.is_dir():
        monkeypatch.setenv("PATH", str(compiler) + os.pathsep + os.environ["PATH"])
        monkeypatch.setenv("SEAL_BUILD_COMPILER", "mingw32")
    monkeypatch.setenv("SEAL_TELEMETRY", "off")


def test_initialize_idempotent_and_reject_conflicts(tmp_path):
    root = create_project(tmp_path)
    assert init_project(root, "sample_algo", stack="lab")["changed"] is True
    first = (root / "pyproject.toml").read_bytes()
    assert init_project(root, "sample_algo")["changed"] is False
    assert (root / "pyproject.toml").read_bytes() == first
    with pytest.raises(BuildError, match="conflicts"):
        init_project(root, "sample_algo", stack="another")
    config = json.loads((root / "src/sample_algo/_seal_config.json").read_text())
    assert config["enabled"] is False
    assert doctor(root)["project"] == "sample-algo"


def test_custom_binding_is_never_overwritten(tmp_path):
    root = create_project(tmp_path)
    original = (root / "pyproject.toml").read_bytes()
    (root / "src/sample_algo/_seal.py").write_text("important = True\n")
    with pytest.raises(BuildError, match="conflicts"):
        init_project(root, "sample_algo")
    assert (root / "pyproject.toml").read_bytes() == original


def test_package_data_cannot_read_outside_project(tmp_path):
    root = create_project(tmp_path)
    path = root / "pyproject.toml"
    doc = tomlkit.parse(path.read_text())
    doc["tool"] = {"setuptools": {"package-data": {"sample_algo": ["../../private.txt"]}}}
    path.write_text(tomlkit.dumps(doc))
    with pytest.raises(BuildError, match="relative"):
        init_project(root, "sample_algo")


@pytest.mark.parametrize(
    "pattern", ["src/sample_algo/missing.py", "../outside.py", "src/sample_algo"]
)
def test_invalid_protection_fails_before_build(tmp_path, pattern):
    root = create_project(tmp_path)
    init_project(root, "sample_algo")
    path = root / "pyproject.toml"
    doc = tomlkit.parse(path.read_text())
    doc["tool"]["seal"]["build"]["compile"] = [pattern]
    path.write_text(tomlkit.dumps(doc))
    with pytest.raises(BuildError):
        load_project(root)
    assert not (root / "dist").exists()


def test_unsupported_build_contracts(tmp_path):
    root = create_project(tmp_path)
    (root / "setup.py").write_text("raise RuntimeError('must never execute')\n")
    with pytest.raises(BuildError, match="Custom setup.py"):
        init_project(root, "sample_algo")
    with pytest.raises(BuildError, match="sdist"):
        build_sdist(tmp_path)
    with pytest.raises(BuildError, match="editable"):
        build_editable(tmp_path)


def test_ci_is_explicit_idempotent_and_does_not_publish(tmp_path):
    root = create_project(tmp_path)
    init_project(root, "sample_algo")
    path = init_ci(root)
    assert init_ci(root) == path
    assert "cibuildwheel" in path.read_text()
    assert "twine" not in path.read_text()
    path.write_text("custom\n")
    with pytest.raises(BuildError, match="refusing overwrite"):
        init_ci(root)


def test_native_wheel_real_install_binding_and_protection(tmp_path, native_environment):
    root = create_project(tmp_path / "project")
    init_project(root, "sample_algo", stack="lab")
    protect(root)
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    wheel = build_project(root, no_isolation=True)
    report = inspect_wheel(wheel)
    assert len(report["manifest"]["modules"]) == 3
    for relative, content in before.items():
        assert (root / relative).read_bytes() == content
    with zipfile.ZipFile(wheel) as archive:
        assert "sample_algo/core.py" not in archive.namelist()
        assert "sample_algo/__init__.py" not in archive.namelist()
        assert "sample_algo/core.pyi" in archive.namelist()
    installed = tmp_path / "installed"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--target",
            str(installed),
            str(wheel),
        ],
        check=True,
    )
    environment = {**os.environ, "PYTHONPATH": str(installed)}
    environment["PATH"] = os.pathsep.join(
        entry for entry in environment["PATH"].split(os.pathsep) if "mingw64" not in entry.lower()
    )
    evidence = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import inspect, json, sample_algo
from sample_algo import core
assert core.__file__.endswith(('.pyd', '.so')), core.__file__
assert sample_algo.__file__.endswith(('.pyd', '.so')), sample_algo.__file__
value = object()
assert core.identity(value) is value
assert inspect.signature(core.identity).parameters['scale'].default == 2
assert core.Example().method() == 3
failure = ValueError('business failure')
try: core.fail(failure)
except ValueError as received: assert received is failure
else: raise AssertionError('lost exception')
print(json.dumps({'native':core.__file__, 'identity':True, 'exception':True}))
""",
        ],
        cwd=tmp_path,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(evidence.stdout)["identity"]
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("sample_algo/core.py", before[Path("src/sample_algo/core.py")])
    with pytest.raises(BuildError, match="Protected source leaked"):
        inspect_wheel(wheel)


def test_compile_error_never_falls_back(tmp_path, native_environment):
    root = create_project(tmp_path / "bad")
    init_project(root, "sample_algo")
    protect(root)
    (root / "src/sample_algo/core.py").write_text("def invalid(:\n")
    with pytest.raises(subprocess.CalledProcessError):
        build_project(root, no_isolation=True)
    assert not list((root / "dist").glob("*.whl"))


def test_package_data_cannot_reintroduce_protected_source(tmp_path, native_environment):
    root = create_project(tmp_path / "leaking")
    init_project(root, "sample_algo")
    protect(root)
    path = root / "pyproject.toml"
    doc = tomlkit.parse(path.read_text())
    doc["tool"]["setuptools"]["package-data"] = {"sample_algo": ["*.py"]}
    path.write_text(tomlkit.dumps(doc))
    with pytest.raises(subprocess.CalledProcessError):
        build_project(root, no_isolation=True)
    assert not list((root / "dist").glob("*.whl"))


def test_missing_binding_has_actionable_error(tmp_path):
    root = create_project(tmp_path)
    init_project(root, "sample_algo")
    (root / "src/sample_algo/_seal.py").unlink()
    with pytest.raises(BuildError):
        doctor(root)


def test_symlink_outside_project_is_rejected(tmp_path):
    root = create_project(tmp_path / "project")
    outside = tmp_path / "external.py"
    outside.write_text("secret = True\n")
    link = root / "src/sample_algo/linked.py"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("Creating symlinks is not permitted on this platform")
    with pytest.raises(BuildError, match="escapes"):
        init_project(root, "sample_algo")


@pytest.mark.skipif(os.name != "nt", reason="Windows junction behavior")
def test_windows_junction_package_data_escape_is_rejected(tmp_path):
    root = create_project(tmp_path / "project")
    outside = tmp_path / "outside"
    outside.mkdir()
    original = outside / "private.txt"
    original.write_text("must not enter wheel")
    link = root / "src/sample_algo/data"
    quote = lambda path: "'" + str(path).replace("'", "''") + "'"
    command = f"New-Item -ItemType Junction -Path {quote(link)} -Target {quote(outside)} | Out-Null"
    subprocess.run(["powershell", "-NoProfile", "-Command", command], check=True)
    try:
        with pytest.raises(BuildError, match="escapes"):
            init_project(root, "sample_algo")
    finally:
        link.rmdir()
    assert original.read_text() == "must not enter wheel"


@pytest.mark.parametrize(
    "kind", ["readme", "license", "license-files", "inline-license", "inline-readme"]
)
@pytest.mark.parametrize("content", ["source-path", "alias", "prefixed-alias"])
def test_source_metadata_rejected_by_real_build_cli(tmp_path, kind, content):
    root = create_project(tmp_path / "attack")
    init_project(root, "sample_algo")
    protect(root)
    source = root / "src/sample_algo/core.py"
    text = source.read_text(encoding="utf-8")
    alias = root / "SOURCE-COPY.txt"
    alias.write_text(
        ("Documentation prefix: " if content == "prefixed-alias" else "") + text, encoding="utf-8"
    )
    reference = source.relative_to(root).as_posix() if content == "source-path" else alias.name
    config = root / "pyproject.toml"
    doc = tomlkit.parse(config.read_text())
    if kind == "license-files":
        doc["project"][kind] = [reference]
    elif kind.startswith("inline-"):
        doc["project"][kind.removeprefix("inline-")] = {"text": alias.read_text()}
    else:
        doc["project"][kind] = {"file": reference}
    config.write_text(tomlkit.dumps(doc))
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(BuildError, match="protected implementation"):
        doctor(root)
    result = subprocess.run(
        [sys.executable, "-m", "seal", "build", str(root), "--no-isolation"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "protected implementation" in result.stderr
    assert not (root / "dist").exists()
    assert before == {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("alias", [False, True])
def test_init_rejects_implementation_metadata_without_partial_writes(tmp_path, alias):
    root = create_project(tmp_path)
    source = root / "src/sample_algo/core.py"
    name = "README.txt" if alias else "src/sample_algo/core.py"
    if alias:
        (root / name).write_text(source.read_text())
    config = root / "pyproject.toml"
    doc = tomlkit.parse(config.read_text())
    doc["project"]["readme"] = {"file": name, "content-type": "text/plain"}
    config.write_text(tomlkit.dumps(doc))
    before = config.read_bytes()
    with pytest.raises(BuildError, match="protected implementation"):
        init_project(root, "sample_algo")
    assert config.read_bytes() == before
    assert not (root / "src/sample_algo/_seal.py").exists()
    assert not (root / "src/sample_algo/_seal_config.json").exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("stack", ""),
        ("stack", "   "),
        ("stack", "lab\nsecret"),
        ("stack", "s" * 129),
        ("name", "n" * 129),
        ("name", "\t"),
        ("version", "1.0\n"),
        ("version", "1." + "0." * 64 + "1"),
    ],
)
def test_invalid_runtime_identifiers_fail_before_init_writes(tmp_path, field, value):
    root = create_project(tmp_path)
    config = root / "pyproject.toml"
    if field != "stack":
        doc = tomlkit.parse(config.read_text())
        doc["project"][field] = value
        config.write_text(tomlkit.dumps(doc))
    before = config.read_bytes()
    with pytest.raises(BuildError):
        init_project(root, "sample_algo", **({"stack": value} if field == "stack" else {}))
    assert config.read_bytes() == before
    assert not (root / "src/sample_algo/_seal.py").exists()


@pytest.mark.parametrize(
    "field,value", [("stack", " \t"), ("name", "n" * 129), ("version", "1.0\n")]
)
def test_invalid_runtime_identifiers_fail_doctor_and_build(tmp_path, field, value):
    root = create_project(tmp_path)
    init_project(root, "sample_algo")
    config = root / "pyproject.toml"
    doc = tomlkit.parse(config.read_text())
    (doc["tool"]["seal"] if field == "stack" else doc["project"])[field] = value
    config.write_text(tomlkit.dumps(doc))
    with pytest.raises(BuildError):
        doctor(root)
    result = subprocess.run(
        [sys.executable, "-m", "seal", "build", str(root), "--no-isolation"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert not (root / "dist").exists()


def test_independent_wheel_audit_detects_embedded_source(tmp_path, native_environment):
    root = create_project(tmp_path / "project")
    init_project(root, "sample_algo")
    protect(root)
    config = root / "pyproject.toml"
    doc = tomlkit.parse(config.read_text())
    doc["project"]["readme"] = {"file": "README.txt", "content-type": "text/plain"}
    doc["project"]["license-files"] = ["LICENSE"]
    config.write_text(tomlkit.dumps(doc))
    # Shared API signatures/keywords are legitimate documentation, not a copy of
    # the complete implementation and must not trigger the source-copy detector.
    (root / "README.txt").write_text(
        "Usage: identity(value, scale=2).\nExample and failure handling.\n"
    )
    (root / "LICENSE").write_text("Copyright 2026. Permission to use this example.\n")
    source = (root / "src/sample_algo/core.py").read_text().encode()
    wheel = build_project(root, no_isolation=True)
    assert inspect_wheel(wheel)["valid"]
    with zipfile.ZipFile(wheel) as archive:
        original = {name: archive.read(name) for name in archive.namelist()}
    metadata = next(name for name in original if name.endswith(".dist-info/METADATA"))
    assert any(name.endswith("/LICENSE") for name in original)
    first, *remaining = source.rstrip(b"\n").split(b"\n")
    attacks = {
        "metadata": (metadata, original[metadata] + b"\nPrefix: " + source),
        "folded-license": (
            metadata,
            b"Metadata-Version: 2.4\nLicense: "
            + first
            + b"\n"
            + b"\n".join(b"        " + line for line in remaining)
            + b"\n\nDescription\n",
        ),
        "alias": ("sample_algo/data.txt", b"Prefixed content: " + source + b"\nSuffix"),
        "crlf": ("sample_algo/data.txt", b"Heading\r\n" + source.replace(b"\n", b"\r\n")),
        "license": (metadata.rsplit("/", 1)[0] + "/licenses/NOTICE", source),
    }
    for label, (member, content) in attacks.items():
        target = tmp_path / label / wheel.name
        target.parent.mkdir()
        with zipfile.ZipFile(target, "w") as changed:
            for name, blob in original.items():
                changed.writestr(name, content if name == member else blob)
            if member not in original:
                changed.writestr(member, content)
        result = subprocess.run(
            [sys.executable, "-m", "seal", "inspect", str(target)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0, label
        assert "Protected source embedded" in result.stderr, (label, result.stderr)
