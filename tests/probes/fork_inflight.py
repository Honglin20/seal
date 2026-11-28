"""Real fork probe, isolated from pytest and its own threads."""

from __future__ import annotations

import faulthandler
import json
import os
import platform
import signal
import sys
import threading
import traceback
from pathlib import Path

from seal import Client
from seal.identity import process_session


def main():
    endpoint, state, stack, mode = sys.argv[1:]
    parent_pid = os.getpid()
    parent_session = process_session()
    client = Client(
        project="fork-probe",
        stack=stack,
        version="1",
        build_id="fork-test",
        endpoint=endpoint,
        state_dir=state,
        checkpoint_interval=0.1,
        send_interval=0.1,
        request_timeout=0.5,
    )
    child_report = Path(state) / "child.json"
    output = {"score": 1}
    expected_error = ValueError("business failure")
    child_pid = None
    extractions = 0

    def extract(value):
        nonlocal extractions
        extractions += 1
        if mode == "invalid-result":
            raise RuntimeError("extractor failure")
        return value

    @client.track("fresh-child", results=("score",))
    def fresh():
        return {"score": 2}

    @client.track("inherited-call", results=("score",), extractor=extract)
    def fork_inside():
        nonlocal child_pid
        acquired, release = threading.Event(), threading.Event()

        def hold_parent_locks():
            # Both locks must be replaced in the child. In particular an invalid
            # result extractor must not acquire the inherited diagnostic lock.
            with client._lock, client._diagnostic_lock:
                acquired.set()
                assert release.wait(10)

        holder = threading.Thread(target=hold_parent_locks)
        holder.start()
        assert acquired.wait(3)
        child_pid = os.fork()
        if child_pid:
            release.set()
            holder.join(3)
            assert not holder.is_alive()
        else:
            faulthandler.register(signal.SIGALRM, all_threads=True, chain=True)
            signal.alarm(15)
            if mode == "nested":
                assert fresh() == {"score": 2}
        if mode == "exception":
            raise expected_error
        return output

    try:
        try:
            value = fork_inside()
        except ValueError as exc:
            assert mode == "exception"
            assert exc is expected_error
        else:
            assert mode != "exception"
            assert value is output
        if os.getpid() != parent_pid:
            assert extractions == 0
            if mode != "nested":
                assert fresh() == {"score": 2}
            confirmed = client.flush(5)
            if not confirmed:
                faulthandler.dump_traceback()
            assert confirmed, client.status()
            report = {
                "pid": os.getpid(),
                "session": process_session(),
                "status": client.status(),
            }
            assert client.close(3)
            child_report.write_text(json.dumps(report), encoding="utf-8")
            os._exit(0)
        assert client.flush(5), client.status()
        assert extractions == int(mode != "exception")
        _, status = os.waitpid(child_pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0, status
        assert client.close(3)
        report = json.loads(child_report.read_text(encoding="utf-8"))
        assert report["session"] != parent_session
        assert not report["status"]["diagnostics"], report
        print(
            json.dumps(
                {
                    "mode": mode,
                    "python": platform.python_version(),
                    "platform": platform.platform(),
                    "parent_pid": parent_pid,
                    "child_pid": child_pid,
                    "parent_session": parent_session,
                    "child_session": report["session"],
                }
            ),
            flush=True,
        )
    except BaseException:
        if os.getpid() != parent_pid:
            traceback.print_exc()
            os._exit(1)
        raise
    finally:
        client.close(2)


if __name__ == "__main__":
    main()
