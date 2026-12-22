"""Command-line adapters; optional subsystems are imported only for their commands."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys


def parser():
    root = argparse.ArgumentParser(
        prog="seal", description="Compile selected Python modules and observe explicit usage."
    )
    root.add_argument("--version", action="version", version="seal-toolkit 0.1.0")
    commands = root.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Integrate an existing declarative src-layout project")
    init.add_argument("path")
    init.add_argument("--package", required=True)
    init.add_argument("--stack")
    doctor = commands.add_parser(
        "doctor", help="Validate project configuration and build environment"
    )
    doctor.add_argument("path", nargs="?", default=".")
    build = commands.add_parser(
        "build", help="Build a protected wheel for this interpreter/platform"
    )
    build.add_argument("path", nargs="?", default=".")
    build.add_argument("--outdir")
    build.add_argument("--no-isolation", action="store_true")
    inspect = commands.add_parser("inspect", help="Audit a wheel's protected modules and metadata")
    inspect.add_argument("wheel")
    ci = (
        commands.add_parser("ci")
        .add_subparsers(dest="ci_command", required=True)
        .add_parser("init")
    )
    ci.add_argument("path", nargs="?", default=".")
    ci.add_argument("--provider", default="github", choices=["github"])
    telemetry = commands.add_parser("telemetry").add_subparsers(
        dest="telemetry_command", required=True
    )
    status = telemetry.add_parser("status")
    status.add_argument("--state-dir")
    flush = telemetry.add_parser("flush")
    flush.add_argument("--state-dir")
    flush.add_argument("--timeout", type=float, default=3.0)
    release_init = commands.add_parser(
        "release-init",
        help="Generate a declarative seal.toml without modifying library source files",
    )
    release_init.add_argument("path", nargs="?", default=".")
    release_init.add_argument("--package", required=True)
    release_init.add_argument("--name")
    release_init.add_argument("--stack", default="default")
    release_init.add_argument("--target", action="append", dest="targets", default=[])
    release_init.add_argument("--endpoint", default="http://127.0.0.1:4318/v1/records")
    release_init.add_argument("--config")
    release = commands.add_parser(
        "release",
        help="Zero-touch instrument, compile selected subpackages, and package wheel/release-tree",
    )
    release.add_argument("path", nargs="?", default=".")
    release.add_argument("--config")
    release.add_argument("--outdir")
    serve = commands.add_parser("serve", help="Run the reference receiver and analytics Web")
    serve.add_argument("--database", default="seal-server.sqlite3")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=4318)
    serve.add_argument("--ingest-token-env", default="SEAL_INGEST_TOKEN")
    serve.add_argument("--query-token-env", default="SEAL_QUERY_TOKEN")
    serve.add_argument(
        "--allow-public-ingest",
        action="store_true",
        help="Allow unauthenticated ingest on non-loopback hosts while keeping query token required",
    )
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "init":
            from seal.building.project import init_project

            result = init_project(args.path, args.package, stack=args.stack)
        elif args.command == "doctor":
            from seal.building.project import doctor

            result = doctor(args.path)
        elif args.command == "build":
            from seal.building.runner import build_project

            result = {
                "wheel": str(build_project(args.path, args.outdir, no_isolation=args.no_isolation))
            }
        elif args.command == "inspect":
            from seal.building.audit import inspect_wheel

            result = inspect_wheel(args.wheel)
        elif args.command == "ci":
            from seal.building.ci import init_ci

            result = {"workflow": str(init_ci(args.path, args.provider))}
        elif args.command == "release-init":
            from seal.release import init_release_config

            cfg_path = init_release_config(
                args.path,
                package=args.package,
                name=args.name,
                stack=args.stack,
                targets=args.targets,
                endpoint=args.endpoint,
                output_path=args.config,
            )
            result = {"config": str(cfg_path)}
        elif args.command == "release":
            from seal.release import release_project

            result = release_project(
                args.path, config_path=args.config, out_dir=args.outdir
            ).to_dict()
        elif args.command == "telemetry":
            from seal.runtime.maintenance import flush_pending, queue_status

            if args.telemetry_command == "status":
                result = queue_status(args.state_dir)
            else:
                from seal.records import finite_number

                if not finite_number(args.timeout) or args.timeout < 0:
                    raise ValueError("timeout must be finite and nonnegative")
                ok = flush_pending(args.state_dir, args.timeout)
                print(json.dumps({"confirmed": ok}))
                return 0 if ok else 1
        else:
            import uvicorn

            from seal.server import create_app

            ingest = os.environ.get(args.ingest_token_env)
            query = os.environ.get(args.query_token_env)
            try:
                local = ipaddress.ip_address(args.host).is_loopback
            except ValueError:
                local = args.host == "localhost"
            if not local:
                if args.allow_public_ingest:
                    if not query:
                        raise ValueError(
                            "non-loopback serving with --allow-public-ingest still requires a query token environment variable"
                        )
                    ingest = None
                elif not (ingest and query):
                    raise ValueError(
                        "non-loopback serving requires separate ingest and query token environment variables"
                    )
            if ingest and query and ingest == query:
                raise ValueError("ingest and query tokens must be different")
            uvicorn.run(
                create_app(args.database, ingest_token=ingest, query_token=query),
                host=args.host,
                port=args.port,
                log_level="warning",
            )
            return 0
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except KeyboardInterrupt:
        return 130
    except ImportError as exc:
        print(
            f"seal: missing optional dependency; install seal-toolkit[build] or [server] for this command ({exc.name})",
            file=sys.stderr,
        )
        return 2
    except Exception as exc:  # noqa: BLE001 - command boundary reports a nonzero exit
        print(f"seal: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
