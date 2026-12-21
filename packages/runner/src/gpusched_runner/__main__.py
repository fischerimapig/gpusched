"""Run one trusted local script independently of the scheduler daemon."""

import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

from gpusched_protocol import VERSION
from gpusched_protocol.files import publish


def terminate(proc: subprocess.Popen):
    # The script gets its own process group. Include ordinary child processes.
    with suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
        time.sleep(0.2)
        # Reap an exited leader before signalling remaining children. On macOS
        # signalling a group containing only a zombie can return EPERM.
        proc.poll()
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


def supervise(root: Path, args: list[str], limit: int) -> dict:
    if (root / "cancel").exists():
        return {"reason": "CANCELLED", "exit_code": None, "elapsed_ms": 0}
    env = {
        k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR") if k in os.environ
    }
    with (root / "run.log").open("wb") as log:
        start = time.monotonic()
        proc = subprocess.Popen(
            [sys.executable, "-u", "job.py", *args],
            cwd=root / "work",
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=env,
        )
        try:
            publish(root / "running", str(proc.pid).encode())
            while proc.poll() is None:
                if (root / "cancel").exists():
                    reason = "CANCELLED"
                    break
                if time.monotonic() - start >= limit:
                    reason = "TIME_LIMIT"
                    break
                time.sleep(0.05)
            else:
                reason = "SUCCESS" if proc.returncode == 0 else "APPLICATION_ERROR"
        finally:
            terminate(proc)
        elapsed = int((time.monotonic() - start) * 1000)
        return {"reason": reason, "exit_code": proc.returncode, "elapsed_ms": elapsed}


def run(root: Path):
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (root / "started").exists():
            return
        spec = json.loads((root / "execution.json").read_bytes())
        if spec["version"] != VERSION or spec["attempt_id"] != root.name:
            raise ValueError("invalid execution contract")
        # Crash after this write is ambiguous: no other runner may launch the script.
        publish(root / "started", b"1")
        result = supervise(root, spec["args"], spec["max_runtime"])
        publish(root / "result.json", json.dumps(result).encode())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    run(parser.parse_args().directory.resolve())


if __name__ == "__main__":
    main()
