"""Local transport. Execution results and collected artifacts survive daemon restart."""

import fcntl
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from gpusched_protocol import VERSION, Submission
from gpusched_protocol.files import publish


class LocalExecution:
    def __init__(self, home: Path):
        self.base = home / "attempts"
        self.children: dict[str, subprocess.Popen] = {}

    def reap(self):
        for key, proc in list(self.children.items()):
            if proc.poll() is not None:
                del self.children[key]

    def observe(self, key: str, spec: Submission, cancel: bool) -> tuple[str, dict | None]:
        root = self.base / key
        root.mkdir(parents=True, exist_ok=True)
        if cancel and not (root / "cancel").exists():
            publish(root / "cancel", b"1")
        result = root / "result.json"
        with (root / "lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return ("RUNNING" if (root / "running").exists() else "PREPARING"), None
            if result.exists():
                return "FINALIZING", json.loads(result.read_bytes())
            if (root / "started").exists():
                return "UNKNOWN", None
            if key not in self.children:
                work = root / "work"
                work.mkdir(exist_ok=True)
                publish(work / "job.py", spec.source.encode())
                data = {
                    "version": VERSION,
                    "attempt_id": key,
                    "args": spec.args,
                    "max_runtime": spec.max_runtime,
                }
                publish(root / "execution.json", json.dumps(data).encode())
                with (root / "runner.log").open("ab") as errors:
                    self.children[key] = subprocess.Popen(
                        [sys.executable, "-I", "-m", "gpusched_runner", str(root)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=errors,
                        start_new_session=True,
                        cwd=root,
                    )
        return "PREPARING", None

    def collect(self, key: str, names: tuple[str, ...]) -> list[dict]:
        root = self.base / key
        output = root / "artifacts"
        output.mkdir(exist_ok=True)
        manifest = []
        for name in names:
            source = root / "work" / name
            target = output / name
            if source.is_symlink() or not source.is_file() or source.stat().st_size > 16 << 20:
                raise ValueError("missing or unsupported artifact")
            with os.fdopen(
                os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
            ) as file:
                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                    raise ValueError("expected regular file")
                data = file.read((16 << 20) + 1)
            if len(data) > 16 << 20:
                raise ValueError("artifact too large")
            publish(target, data)
            digest = hashlib.sha256(data).hexdigest()
            if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                raise OSError("artifact verification failed")
            manifest.append(
                {"name": name, "path": str(target), "bytes": len(data), "sha256": digest}
            )
        return manifest

    def logs(self, key: str) -> str:
        path = self.base / key / "run.log"
        if not path.is_file():
            return ""
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 65536))
            return stream.read(65536).decode(errors="replace")
