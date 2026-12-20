"""Use real Unix sockets, daemon restarts and out-of-process user scripts."""

import hashlib
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

import pytest
from gpusched_client import Client


class Daemon:
    def __init__(self, path):
        self.client = Client(path)
        self.start()

    def start(self):
        self.proc = subprocess.Popen(["gpuschedd"])
        for _ in range(200):
            assert self.proc.poll() is None
            try:
                self.client.queue()
                return
            except OSError:
                time.sleep(0.02)
        pytest.fail("daemon failed to start")

    def stop(self):
        self.proc.terminate()
        self.proc.wait(timeout=5)


@pytest.fixture
def daemon(monkeypatch):
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        monkeypatch.setenv("GPUSCHED_HOME", directory)
        service = Daemon(Path(directory))
        yield service
        service.stop()


def cli(*args, expected=0):
    cp = subprocess.run(
        ["gpusched", *map(str, args), "--json"], capture_output=True, text=True, timeout=10
    )
    if cp.returncode != expected:
        for log in Path(os.environ["GPUSCHED_HOME"]).glob("attempts/*/runner.log"):
            print(log.read_text()[-2000:])
        pytest.fail(f"{cp.args}: exit {cp.returncode}, {cp.stdout}, {cp.stderr}")
    return json.loads(cp.stdout)


def test_submit_wait_and_snapshot(daemon, tmp_path):
    script = tmp_path / "test.py"
    script.write_text(
        "import sys\nfrom pathlib import Path\nprint(sys.argv[1])\nPath('out').write_bytes(b'abc')"
    )
    args = ["submit", script, "--artifact", "out", "--idempotency-key", "k", "--json", "--", "$ARG"]

    # Pass the argument after -- unchanged.
    def submit():
        return json.loads(subprocess.check_output(["gpusched", *args], timeout=5))

    job = submit()["job_id"]
    assert submit()["job_id"] == job
    script.write_text("raise SystemExit(4)")
    with pytest.raises(ValueError, match="IDEMPOTENCY_CONFLICT"):
        daemon.client.submit(script, idempotency_key="k", artifacts=["out"], args=["$ARG"])
    view = cli("wait", job)
    assert view["status"] == "SUCCEEDED"
    assert daemon.client.wait(job) == view
    assert cli("logs", job)["logs"] == "$ARG\n"
    assert cli("artifacts", job)[0]["sha256"] == hashlib.sha256(b"abc").hexdigest()
    assert cli("queue") == []
    assert cli("cancel", job)["status"] == "SUCCEEDED"
    assert cli("show", 999, expected=2)["error"] == "JOB_NOT_FOUND"


def test_crash_during_user_process(daemon, tmp_path):
    count = tmp_path / "count"
    gate = tmp_path / "gate"
    script = tmp_path / "long.py"
    script.write_text(f"""import time
from pathlib import Path
with open({str(count)!r},'a') as out:
    out.write("x")
while not Path({str(gate)!r}).exists():
    time.sleep(.02)
""")
    job = daemon.client.submit(script, max_runtime=10)["job_id"]
    for _ in range(200):
        if count.exists():
            break
        time.sleep(0.02)
    assert count.exists()
    daemon.proc.kill()
    daemon.proc.wait(timeout=5)
    daemon.start()
    gate.touch()
    view = cli("wait", job)
    assert view["incident"] and count.read_text() == "x"
    assert len([e for e in daemon.client.journal(job) if e["event"] == "ALLOCATED"]) == 1


def test_cancel_and_hold(daemon, tmp_path):
    script = tmp_path / "sleep.py"
    script.write_text("import time\ntime.sleep(10)")
    client = daemon.client
    first = client.submit(script)["job_id"]
    other = client.submit(script)["job_id"]
    assert client.hold(other)["status"] == "HELD"
    assert len(client.queue()) == 2
    for _ in range(200):
        if client.show(first)["status"] == "RUNNING":
            break
        time.sleep(0.02)
    assert client.cancel(first)["status"] == "CANCELLING"
    assert cli("wait", first, expected=1)["status"] == "CANCELLED"
    assert client.release(other)["status"] == "PENDING"
    client.cancel(other)
    assert cli("wait", other, expected=1)["cleanup_complete"]


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("raise SystemExit(3)", "APPLICATION_ERROR"),
        ("import time; time.sleep(10)", "TIME_LIMIT"),
        ("pass", "ARTIFACT_ERROR"),
        ("import os; os.symlink('/etc/hosts','out')", "ARTIFACT_ERROR"),
    ],
)
def test_failures(daemon, tmp_path, source, reason):
    script = tmp_path / "bad.py"
    script.write_text(source)
    job = daemon.client.submit(script, artifacts=["out"], max_runtime=1)["job_id"]
    view = cli("wait", job, expected=1)
    assert view["reason"] == reason and view["cleanup_complete"]
    assert view["artifacts"] == []


def test_daemon_lock(daemon):
    assert os.environ["GPUSCHED_HOME"]
    cp = subprocess.run(["gpuschedd"], capture_output=True, text=True, timeout=5)
    assert cp.returncode != 0 and "another daemon" in cp.stderr
