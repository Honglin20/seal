"""Build, install, execute and verify a private CAGE experiment through public interfaces."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import requests
from prepare_cage import prepare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path("D:/Projects/torch_xpu"))
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--server", default="http://127.0.0.1:4318")
    parser.add_argument("--toolkit-wheel", type=Path)
    parser.add_argument("--compiler-bin", type=Path)
    args = parser.parse_args()
    repository = Path(__file__).resolve().parents[1]
    evidence = prepare(args.source_root, args.destination, args.server.rstrip("/") + "/v1/traces")
    work = Path(evidence["workdir"])
    commands = []
    runtime_env = os.environ.copy()
    runtime_env.pop("PYTHONPATH", None)
    runtime_env.pop("SEAL_TELEMETRY", None)
    runtime_env["SEAL_STATE_DIR"] = str(work / "state")
    runtime_env["PYTHONIOENCODING"] = "utf-8"

    def run(command, *, cwd=work, env=runtime_env, log_name):
        result = subprocess.run(
            [str(part) for part in command],
            check=False,
            cwd=cwd,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
        )
        (work / (log_name + ".log")).write_text(result.stdout + result.stderr, encoding="utf-8")
        commands.append(
            {
                "command": [str(part) for part in command],
                "cwd": str(cwd),
                "exit_code": result.returncode,
                "log": log_name + ".log",
            }
        )
        (work / "commands.json").write_text(json.dumps(commands, indent=2) + "\n", encoding="utf-8")
        if result.returncode:
            raise RuntimeError(f"{log_name} failed; see {work / (log_name + '.log')}")
        return result

    build_env = runtime_env.copy()
    if args.compiler_bin:
        build_env["PATH"] = str(args.compiler_bin.resolve()) + os.pathsep + build_env["PATH"]
        build_env["SEAL_BUILD_COMPILER"] = "mingw32"
    run(
        [
            sys.executable,
            "-m",
            "seal",
            "build",
            evidence["project_path"],
            "--no-isolation",
            "--outdir",
            work / "dist",
        ],
        env=build_env,
        log_name="build-business",
    )
    wheels = list((work / "dist").glob("*.whl"))
    assert len(wheels) == 1
    wheel = wheels[0]
    run([sys.executable, "-m", "seal", "inspect", wheel], log_name="inspect-business")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        assert not any(
            name.endswith(("cage_core.py", "cage_core.pyx", ".c", ".cpp", ".pyc")) for name in names
        )
    toolkit = args.toolkit_wheel
    if toolkit is None:
        run(
            [
                sys.executable,
                "-m",
                "build",
                "--wheel",
                "--no-isolation",
                "--outdir",
                work / "tool-dist",
            ],
            cwd=repository,
            log_name="build-toolkit",
        )
        toolkit = next((work / "tool-dist").glob("*.whl"))
    toolkit = toolkit.resolve()
    run(
        [sys.executable, "-m", "venv", "--system-site-packages", work / "environment"],
        log_name="create-environment",
    )
    python = work / "environment" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    run(
        [python, "-m", "pip", "install", "--disable-pip-version-check", toolkit, wheel],
        log_name="install-wheels",
    )
    outside = work / "outside-source"
    outside.mkdir()
    disabled_env = runtime_env.copy()
    disabled_env["SEAL_TELEMETRY"] = "off"
    runner = work / "run_installed.py"
    run(
        [
            python,
            runner,
            "verify",
            "--reference",
            work / "source_snapshot/cage.py",
            "--output",
            work / "equivalence.json",
        ],
        cwd=outside,
        env=disabled_env,
        log_name="verify-native",
    )
    for worker in range(2):
        run(
            [python, runner, "run", "--samples", 2, "--output", work / f"worker-{worker}.json"],
            cwd=outside,
            log_name=f"run-process-{worker}",
        )
    params = {
        "stack": evidence["stack"],
        "project": evidence["project"],
        "version": evidence["version"],
    }
    session = requests.Session()
    if runtime_env.get("SEAL_QUERY_TOKEN"):
        session.headers["Authorization"] = "Bearer " + runtime_env["SEAL_QUERY_TOKEN"]
    for kind in ("usage", "results"):
        response = session.get(
            args.server.rstrip("/") + "/api/v1/" + kind, params=params, timeout=10
        )
        response.raise_for_status()
        evidence[kind] = response.json()
        (work / f"api-{kind}.json").write_text(
            json.dumps(evidence[kind], indent=2) + "\n", encoding="utf-8"
        )
    usage = evidence["usage"]
    by_feature = {item["feature_id"]: item for item in usage["features"]}
    assert usage["summary"]["processes"] == 2 and usage["summary"]["deployments"] == 1
    assert usage["summary"]["calls"] == 164
    assert by_feature["optimizer.cage.step"]["calls"] == 160
    assert by_feature["optimizer.cage.step"]["processes"] == 2
    assert by_feature["optimizer.evaluate"]["calls"] == 4
    assert evidence["results"]["total"] == 4 and all(
        item["payload"]["valid"] for item in evidence["results"]["items"]
    )
    csv_response = session.get(
        args.server.rstrip("/") + "/api/v1/export", params={**params, "kind": "results"}, timeout=10
    )
    csv_response.raise_for_status()
    assert len(list(csv.DictReader(io.StringIO(csv_response.text)))) == 4
    (work / "results.csv").write_text(csv_response.text, encoding="utf-8")
    workers = [
        json.loads((work / f"worker-{index}.json").read_text(encoding="utf-8"))
        for index in range(2)
    ]
    assert workers[0]["pid"] != workers[1]["pid"]
    assert all(not worker["compiler_on_path"] for worker in workers)
    evidence.update(
        wheel=str(wheel),
        wheel_sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),
        toolkit_wheel=str(toolkit),
        toolkit_sha256=hashlib.sha256(toolkit.read_bytes()).hexdigest(),
        workers=workers,
        equivalence=json.loads((work / "equivalence.json").read_text(encoding="utf-8")),
    )
    (work / "evidence.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "evidence": str(work / "evidence.json"),
                "version": evidence["version"],
                "processes": 2,
                "step_calls": 160,
                "evaluations": 4,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
