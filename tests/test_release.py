"""Tests for zero-touch release pipeline, JSON /v1/records ingest, and multi-library tracking."""

from __future__ import annotations

import hashlib
import importlib.util
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import requests
from fastapi.testclient import TestClient

from seal.cli import main as cli_main
from seal.records import utc_now
from seal.release import (
    ReleaseError,
    init_release_config,
    load_release_config,
    release_project,
)
from seal.server import create_app


def _tree_digest(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def _make_sample_flat_lib(
    root: Path,
    *,
    endpoint: str,
    stack: str = "test-stack",
    backend: str = "none",
    granularity: str = "module",
) -> Path:
    """Create a flat-layout library with subpackages a, b, c, d (no SEAL imports in source!)."""
    pkg = root / "mylib"
    for sub in ("a", "b", "c", "d"):
        (pkg / sub).mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        """[build-system]
requires = ["setuptools>=68", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "lib-alpha"
version = "0.2.0"
requires-python = ">=3.10"
""",
        encoding="utf-8",
    )
    (pkg / "__init__.py").write_text('"""Sample library."""\nfrom __future__ import annotations\n__version__ = "0.2.0"\n', encoding="utf-8")
    (pkg / "a" / "__init__.py").write_text("from .helper import double\n__all__ = ['double']\n", encoding="utf-8")
    (pkg / "a" / "helper.py").write_text("def double(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
    (pkg / "c" / "__init__.py").write_text("from .fmt import tag\n__all__ = ['tag']\n", encoding="utf-8")
    (pkg / "c" / "fmt.py").write_text("def tag(name: str, v: int) -> str:\n    return f'{name}:{v}'\n", encoding="utf-8")
    (pkg / "b" / "__init__.py").write_text("from .algo import run_b, SolverB\n__all__ = ['run_b', 'SolverB']\n", encoding="utf-8")
    (pkg / "b" / "algo.py").write_text(
        """from __future__ import annotations
from ..a import double

def _internal(x: int) -> int:
    return x + 1

def run_b(x: int) -> int:
    return double(_internal(x))

class SolverB:
    def __init__(self, bias: int = 0):
        self.bias = bias

    def solve(self, x: int) -> int:
        return run_b(x) + self.bias

class ChildSolverB(SolverB):
    def __init__(self, bias: int = 1):
        super().__init__(bias)
""",
        encoding="utf-8",
    )
    (pkg / "d" / "__init__.py").write_text("from .pipeline import run_d, async_d\n__all__ = ['run_d', 'async_d']\n", encoding="utf-8")
    (pkg / "d" / "pipeline.py").write_text(
        """from ..c import tag

def run_d(name: str, x: int) -> str:
    return tag(name, x + 10)

async def async_d(x: int) -> int:
    return x * 3
""",
        encoding="utf-8",
    )

    cfg = root / "seal.toml"
    cfg.write_text(
        f"""[library]
name = "lib-alpha"
package = "mylib"
stack = "{stack}"
version = "0.2.0"

[compile]
backend = "{backend}"
targets = ["b", "d"]
strip = true

[telemetry]
enabled = true
endpoint = "{endpoint}"
track_import = true
track_modules = ["b", "d"]
granularity = "{granularity}"
request_timeout = 1.5

[output]
formats = ["wheel", "release-tree"]
""",
        encoding="utf-8",
    )
    return cfg


def test_json_records_endpoint_auth_and_usage_integration(tmp_path):
    app = create_app(tmp_path / "srv.sqlite3", ingest_token="in-tok", query_token="q-tok")
    client = TestClient(app)
    now = utc_now()
    record = {
        "schema_version": 1,
        "record_id": str(uuid4()),
        "kind": "usage_snapshot",
        "occurred_at": now,
        "stack_id": "intranet",
        "project_id": "lib-one",
        "version": "1.0.0",
        "build_id": "b1",
        "install_id": str(uuid4()),
        "process_session_id": str(uuid4()),
        "feature_id": "mylib.__import__",
        "payload": {
            "day": now[:10],
            "sequence": 1,
            "started": 1,
            "succeeded": 1,
            "failed": 0,
            "duration_ms_sum": 0.0,
            "last_called_at": now,
        },
    }

    assert client.post("/v1/records", json={"records": [record]}).status_code == 401
    assert (
        client.post(
            "/v1/records",
            content=b"plain",
            headers={"Authorization": "Bearer in-tok", "Content-Type": "text/plain"},
        ).status_code
        == 415
    )
    assert (
        client.post(
            "/v1/records",
            json={"wrong": []},
            headers={"Authorization": "Bearer in-tok"},
        ).status_code
        == 400
    )

    ok = client.post(
        "/v1/records",
        json={"records": [record]},
        headers={"Authorization": "Bearer in-tok"},
    )
    assert ok.status_code == 200
    assert ok.json() == {"accepted": 1}

    usage = client.get(
        "/api/v1/usage",
        params={"stack": "intranet", "project": "lib-one"},
        headers={"Authorization": "Bearer q-tok"},
    )
    assert usage.status_code == 200
    body = usage.json()
    assert body["summary"]["calls"] == 1
    assert body["features"][0]["feature_id"] == "mylib.__import__"


def test_serve_allow_public_ingest_requires_query_token_on_non_loopback(tmp_path, monkeypatch):
    monkeypatch.delenv("SEAL_INGEST_TOKEN", raising=False)
    monkeypatch.delenv("SEAL_QUERY_TOKEN", raising=False)
    code = cli_main(
        [
            "serve",
            "--database",
            str(tmp_path / "srv.sqlite3"),
            "--host",
            "0.0.0.0",
            "--allow-public-ingest",
        ]
    )
    assert code == 1


def test_release_config_init_and_validation(tmp_path):
    (tmp_path / "src" / "pkgx" / "core").mkdir(parents=True)
    (tmp_path / "src" / "pkgx" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "pkgx" / "core" / "__init__.py").write_text("", encoding="utf-8")

    cfg_path = init_release_config(tmp_path, package="pkgx", targets=["core"])
    loaded = load_release_config(tmp_path, cfg_path)
    assert loaded.library.package == "pkgx"
    assert loaded.library.source_root == (tmp_path / "src").resolve()
    assert loaded.compile.targets == ("core",)
    assert loaded.telemetry.granularity == "module"

    with pytest.raises(ReleaseError):
        init_release_config(tmp_path, package="pkgx", targets=["core"])


def test_zero_touch_release_preserves_source_and_reports_imports_functions_and_classes(
    tmp_path, live_server
):
    stack = f"zero-touch-{uuid4().hex[:8]}"
    proj = tmp_path / "proj"
    _make_sample_flat_lib(
        proj, endpoint=live_server + "/v1/records", stack=stack, backend="none", granularity="module"
    )
    before = _tree_digest(proj)

    out_dir = tmp_path / "out"
    res = release_project(proj, out_dir=out_dir)

    # Original source repo must be 100% untouched.
    assert _tree_digest(proj) == before
    assert res.instrumentation.import_hooked is True
    assert "b.algo" in res.instrumentation.instrumented_modules
    assert "d.pipeline" in res.instrumentation.instrumented_modules
    assert res.outputs["wheel"].is_file()
    assert res.outputs["release-tree"].is_dir()

    # Execute from release-tree in a subprocess with zero seal-toolkit on sys.path.
    tree = res.outputs["release-tree"]
    script = """
import asyncio
from mylib.a import double
from mylib.b.algo import run_b, SolverB, ChildSolverB
from mylib.d.pipeline import run_d, async_d

assert double(4) == 8
assert run_b(3) == 8
s = SolverB(bias=2)
assert isinstance(s, SolverB)
assert s.solve(3) == 10
c = ChildSolverB(bias=5)
assert isinstance(c, SolverB) and isinstance(c, ChildSolverB)
assert run_d("k", 5) == "k:15"
assert asyncio.run(async_d(7)) == 21
"""
    env = {"PATH": "", "PYTHONPATH": str(tree)}
    proc = subprocess.run(
        [sys.executable, "-c", script], check=False, env=env, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr

    usage = requests.get(
        live_server + "/api/v1/usage",
        params={"stack": stack, "project": "lib-alpha"},
        timeout=3,
    ).json()
    by_feat = {row["feature_id"]: row["calls"] for row in usage["features"]}
    assert by_feat["mylib.__import__"] == 1
    # b.algo: run_b(3) + SolverB() + s.solve -> run_b(3) + ChildSolverB() = 4 calls (no super() double count!)
    assert by_feat["b.algo"] == 4
    # d.pipeline: run_d + async_d = 2 calls
    assert by_feat["d.pipeline"] == 2

    # Offline resilience: unreachable endpoint must never raise or break business logic.
    offline_env = {
        "PATH": "",
        "PYTHONPATH": str(tree),
        "SEAL_ENDPOINT": "http://127.0.0.1:19999/v1/records",
    }
    offline_proc = subprocess.run(
        [sys.executable, "-c", "from mylib.b.algo import run_b; assert run_b(4) == 10"],
        check=False,
        env=offline_env,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert offline_proc.returncode == 0, offline_proc.stderr


@pytest.mark.skipif(importlib.util.find_spec("nuitka") is None, reason="nuitka not installed")
def test_nuitka_release_wheel_and_editable_tree_two_libraries(tmp_path, live_server):
    stack = f"intranet-e2e-{uuid4().hex[:8]}"
    # Library 1: flat layout a/b/c/d -> compile b, d into single .so each -> wheel
    proj1 = tmp_path / "lib1"
    _make_sample_flat_lib(
        proj1, endpoint=live_server + "/v1/records", stack=stack, backend="nuitka", granularity="module"
    )
    before1 = _tree_digest(proj1)
    res1 = release_project(proj1, out_dir=tmp_path / "out1")
    assert _tree_digest(proj1) == before1

    # Library 2: src/ layout -> compile core into single .so -> release-tree (pip install -e .)
    proj2 = tmp_path / "lib2"
    (proj2 / "src" / "beta_pkg" / "open_mod").mkdir(parents=True)
    (proj2 / "src" / "beta_pkg" / "core").mkdir(parents=True)
    (proj2 / "src" / "beta_pkg" / "__init__.py").write_text("__version__ = '1.0.0'\n", encoding="utf-8")
    (proj2 / "src" / "beta_pkg" / "open_mod" / "__init__.py").write_text("def add1(x): return x + 1\n", encoding="utf-8")
    (proj2 / "src" / "beta_pkg" / "core" / "__init__.py").write_text("from .engine import Engine\n", encoding="utf-8")
    (proj2 / "src" / "beta_pkg" / "core" / "engine.py").write_text(
        "from ..open_mod import add1\nclass Engine:\n    def __init__(self, k=1):\n        self.k = k\n    def run(self, x):\n        return add1(x) * self.k\n",
        encoding="utf-8",
    )
    (proj2 / "seal.toml").write_text(
        f"""[library]
name = "lib-beta"
package = "beta_pkg"
stack = "{stack}"
version = "1.0.0"

[compile]
backend = "nuitka"
targets = ["core"]
strip = true

[telemetry]
enabled = true
endpoint = "{live_server}/v1/records"
track_import = true
track_modules = ["core"]
granularity = "symbol"

[output]
formats = ["release-tree"]
""",
        encoding="utf-8",
    )
    before2 = _tree_digest(proj2)
    res2 = release_project(proj2, out_dir=tmp_path / "out2")
    assert _tree_digest(proj2) == before2

    # Install BOTH into one completely clean venv: lib1 via wheel, lib2 via `pip install -e .`!
    venv = tmp_path / "clean-venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    pip = str(venv / "bin" / "pip")
    py = str(venv / "bin" / "python")
    subprocess.run([pip, "install", "--no-index", str(res1.outputs["wheel"])], check=True)
    subprocess.run(
        [pip, "install", "--no-deps", "-e", str(res2.outputs["release-tree"])],
        check=True,
    )

    # Verify both libraries run from /tmp with zero source leaks and send telemetry to one server
    check_code = """
import pathlib, mylib, mylib.b, mylib.d, beta_pkg, beta_pkg.core
from mylib.b.algo import run_b, SolverB
from mylib.d.pipeline import run_d
from beta_pkg.core.engine import Engine

p1 = pathlib.Path(mylib.__file__).parent
entries1 = {p.name for p in p1.iterdir()}
assert "b" not in entries1 and "d" not in entries1
assert any(n.startswith("b.") and n.endswith(".so") for n in entries1)
assert any(n.startswith("d.") and n.endswith(".so") for n in entries1)

p2 = pathlib.Path(beta_pkg.__file__).parent
entries2 = {p.name for p in p2.iterdir()}
assert "core" not in entries2
assert any(n.startswith("core.") and n.endswith(".so") for n in entries2)

assert run_b(4) == 10
assert SolverB(3).solve(2) == 9
assert run_d("ok", 5) == "ok:15"
assert Engine(4).run(2) == 12
"""
    proc = subprocess.run(
        [py, "-c", check_code], check=False, cwd="/tmp", capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr

    # Verify BOTH libraries are cleanly tracked separately under the same stack on the same SEAL server
    u1 = requests.get(
        live_server + "/api/v1/usage",
        params={"stack": stack, "project": "lib-alpha"},
        timeout=3,
    ).json()
    f1 = {r["feature_id"]: r["calls"] for r in u1["features"]}
    assert f1["mylib.__import__"] == 1
    assert f1["b.algo"] == 3  # run_b(4) + SolverB(3) + solve->run_b(2)
    assert f1["d.pipeline"] == 1

    u2 = requests.get(
        live_server + "/api/v1/usage",
        params={"stack": stack, "project": "lib-beta"},
        timeout=3,
    ).json()
    f2 = {r["feature_id"]: r["calls"] for r in u2["features"]}
    assert f2["beta_pkg.__import__"] == 1
    assert f2["core.engine.Engine"] == 1
