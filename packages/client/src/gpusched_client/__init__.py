"""Synchronous SDK. All scheduling and waiting happens on the server."""

import json
import socket
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from gpusched_protocol import MAX_FRAME, VERSION, Submission, home_dir


class Client:
    def __init__(self, home: Path | None = None):
        self.path = str((home or home_dir()) / "daemon.sock")

    def _call(self, op, **params):
        data = json.dumps({"version": VERSION, "op": op, **params}, ensure_ascii=False).encode()
        if len(data) >= MAX_FRAME:
            raise ValueError("request too large")
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(10)
            sock.connect(self.path)
            sock.sendall(data + b"\n")
            if op == "wait":
                sock.settimeout(None)
            with sock.makefile("rb") as stream:
                line = stream.readline(MAX_FRAME)
        if not line:
            raise ConnectionError("daemon disconnected, retry the request")
        reply = json.loads(line)
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply["result"]

    def submit(self, script: str | Path, *, idempotency_key: str | None = None, **kwargs):
        path = Path(script)
        spec = Submission(source=path.read_text(encoding="utf-8"), name=path.name, **kwargs)
        key = uuid4().hex if idempotency_key is None else idempotency_key
        return self._call("submit", key=key, spec=asdict(spec))

    def queue(self):
        return self._call("queue")

    def show(self, job_id):
        return self._call("show", job_id=job_id)

    def cancel(self, job_id):
        return self._call("cancel", job_id=job_id)

    def hold(self, job_id):
        return self._call("hold", job_id=job_id)

    def release(self, job_id):
        return self._call("release", job_id=job_id)

    def wait(self, job_id):
        return self._call("wait", job_id=job_id)

    def logs(self, job_id):
        return self._call("logs", job_id=job_id)["logs"]

    def artifacts(self, job_id):
        return self._call("artifacts", job_id=job_id)

    def journal(self, job_id):
        return self._call("journal", job_id=job_id)
