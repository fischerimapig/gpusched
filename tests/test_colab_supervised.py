"""Exercise the supervised boundary with no external executable or credentials."""

import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.colab_lifecycle import supervised as live
from tools.colab_lifecycle.mock import MockCLI

ACCOUNT = "tester@example.invalid"


@pytest.fixture
def trial(tmp_path, monkeypatch):
    home = tmp_path / "os-home"
    home.mkdir()
    monkeypatch.setattr(live.pwd, "getpwuid", lambda _: SimpleNamespace(pw_dir=str(home)))
    fake = MockCLI(tmp_path)
    calls = []
    data = dict(
        account=ACCOUNT,
        panel_account=ACCOUNT,
        operator_present=True,
        version="0.8.1",
        gpu="T4",
        permit="create",
        checked_at=time.time(),
        seconds=120,
        reserve=30,
        deadline=time.time() + 180,
        cu=1,
        rate=3,
        rate_source="simulation",
        timer_started=True,
        recovery_ready=True,
        panel_endpoints=["manual"],
    )
    trial = SimpleNamespace(
        fake=fake, calls=calls, data=data, who=ACCOUNT, version="0.8.1", hook=None, assignments=1
    )
    path = tmp_path / "approval.json"
    trial.path = path

    def write():
        path.write_text(json.dumps(data))
        path.chmod(0o600)

    def call(action="create", file=path):
        return live.main(["--live", action, "--approval", str(file)])

    def record():
        return json.loads((live.ledger(ACCOUNT) / "operation.json").read_text())

    def approve(action):
        op = record()
        data.update(
            permit=action, checked_at=time.time(), operation=op["id"], panel_endpoint=op["endpoint"]
        )
        write()

    def simulate(args, **kwargs):
        assert args[:2] == ["colab", "--config"]
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["capture_output"]
        assert kwargs["env"]["COLAB_CLI_ASSIGN_RETRIES"] == "0"
        assert 0 < kwargs["timeout"] <= 20
        assert Path(args[2]).is_relative_to(live.ledger(ACCOUNT))
        cmd = args[3]
        calls.append(cmd)
        if trial.hook:
            trial.hook(cmd)
        if cmd == "version":
            out = f"Version: {trial.version}"
        elif cmd == "whoami":
            out = f"Auth provider: oauth2\nEmail:         {trial.who}\nAudience: fake"
        elif cmd == "usage":
            out = f"Current balance: 20.00 compute units\nUsage rate: 0.00/hr\nActive assignments: {trial.assignments}"
        else:
            if cmd == "new":
                assert record()["creation"] == "dispatched"
            if cmd == "stop":
                assert args[4:] == ["--session", record()["endpoint"]]
                assert record()["stop"] == "dispatched"
                assert not Path(args[2]).exists()
            return fake.run(args, env=kwargs["env"])
        return subprocess.CompletedProcess(args, 0, out + "\n", "")

    monkeypatch.setattr(live.subprocess, "run", simulate)
    trial.write = write
    trial.call = call
    trial.approve = approve
    trial.record = record
    write()
    return trial


@pytest.mark.parametrize(
    "change",
    [
        {"permit": "stop"},
        {"version": "0.8.2"},
        {"gpu": "unknown"},
        {"cu": 0},
        {"cu": 0.01},
        {"cu": 21},
        {"seconds": None},
        {"reserve": 120},
        {"deadline": 1},
        {"rate": None},
        {"rate_source": ""},
        {"operator_present": False},
        {"checked_at": 1},
        {"timer_started": False},
        {"recovery_ready": False},
        {"panel_account": "other@example.invalid"},
        {"panel_endpoints": []},
    ],
)
def test_denied(trial, change):
    trial.data.update(change)
    trial.write()
    assert trial.call() in ("denied", "preflight_failed")
    assert "new" not in trial.calls


def test_explicit_mode_and_private_permission(trial):
    with pytest.raises(SystemExit):
        live.main(["create", "--approval", str(trial.path)])
    trial.path.chmod(0o644)
    assert trial.call() == "manual_review"
    assert not trial.calls


@pytest.mark.parametrize("change", ["who", "version", "revoked"])
def test_recheck_immediately_before_dispatch(trial, change):
    def change_after_preflight(cmd):
        if cmd == "sessions":
            if change == "revoked":
                trial.data["cu"] = 0
                trial.write()
            else:
                setattr(trial, change, "unavailable")

    trial.hook = change_after_preflight
    assert trial.call() == "rejected_before_send"
    assert "new" not in trial.calls


def test_empty_needs_independent_confirmation(trial):
    trial.fake.server.write_text("[]")
    trial.assignments = 0
    assert trial.call() == "preflight_failed"
    trial.data["panel_endpoints"] = []
    trial.write()
    assert trial.call() == "acknowledged"
    assert trial.record()["usage_at"] <= trial.record()["listed_at"]
    assert trial.calls.count("new") == 1


def test_two_directories_and_concurrent_approvals(trial, tmp_path, monkeypatch):
    second = tmp_path / "other"
    second.mkdir()
    alternate = second / "another.json"
    alternate.write_text(json.dumps(dict(trial.data, account=ACCOUNT.upper())))
    alternate.chmod(0o600)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda f: trial.call(file=f), [trial.path, alternate]))
    assert sorted(results) == ["acknowledged", "blocked"]
    monkeypatch.chdir(second)
    monkeypatch.setenv("HOME", str(second))
    assert trial.call(file=alternate) == "blocked"
    assert trial.calls.count("new") == 1


@pytest.mark.parametrize("fault", ["lost-before-save", "lost-after-save"])
def test_no_retry_or_unowned_stop(trial, fault):
    trial.fake.fault = fault
    assert trial.call() == "unknown"
    trial.data["checked_at"] = time.time()
    trial.write()
    assert trial.call() == "blocked"
    trial.approve("reconcile")
    trial.fake.fault = "empty"
    assert trial.call("reconcile") == "manual_review"
    trial.fake.fault = None
    assert trial.call("reconcile") == "manual_review"
    suspects = trial.record()["observations"][-1]["unverified_endpoints"]
    assert len(suspects) == 1
    trial.approve("stop")
    trial.data["panel_endpoint"] = suspects[0]
    trial.write()
    assert trial.call("stop") == "manual_review"
    assert trial.calls.count("new") == 1 and "stop" not in trial.calls


def test_delay_then_disappearance(trial):
    assert trial.call() == "acknowledged"
    server = trial.fake.server
    initial = server.read_text()
    trial.approve("reconcile")
    for state, expected in [
        ('["manual"]', "manual_review"),
        (initial, "matched"),
        ('["manual"]', "manual_review"),
    ]:
        server.write_text(state)
        assert trial.call("reconcile") == expected
    server.write_text(initial)
    trial.approve("stop")
    assert trial.call("stop") == "manual_review"
    assert "stop" not in trial.calls


@pytest.mark.parametrize("fault", [None, "lost-stop"])
def test_stop_after_create_expiry(trial, monkeypatch, fault):
    assert trial.call() == "acknowledged"
    after = trial.record()["deadline"] + 10
    monkeypatch.setattr(live.time, "time", lambda: after)
    trial.approve("stop")
    trial.fake.fault = fault
    assert trial.call("stop") == "manual_review"
    assert trial.call("stop") == "manual_review"
    assert trial.calls.count("stop") == 1
    assert trial.record()["stop"] == ("unknown" if fault else "acknowledged")
    assert json.loads(trial.fake.server.read_text()) == ["manual"]
    assert trial.record()["billing"] == "unknown"


@pytest.mark.parametrize("field", ["operation", "panel_endpoint", "panel_account"])
def test_mismatched_stop(trial, field):
    assert trial.call() == "acknowledged"
    trial.approve("stop")
    trial.data[field] = "manual"
    trial.write()
    assert trial.call("stop") in ("denied", "manual_review")
    assert "stop" not in trial.calls


@pytest.mark.parametrize(
    "warning,expected",
    [
        ("Warning: Could not read the OAuth token from the OS keyring (mock).", "acknowledged"),
        ("unexpected warning", "unknown"),
    ],
)
def test_creation_diagnostics(trial, monkeypatch, warning, expected):
    simulate = subprocess.run

    def with_diagnostic(args, **kwargs):
        result = simulate(args, **kwargs)
        if args[3] == "new":
            result.stderr = warning
        return result

    monkeypatch.setattr(subprocess, "run", with_diagnostic)
    assert trial.call() == expected
    assert trial.calls.count("new") == 1
    assert trial.call() == "blocked"


def test_account_change_blocks_stop(trial):
    assert trial.call() == "acknowledged"
    trial.approve("stop")

    def switch(cmd):
        if cmd == "sessions":
            trial.who = "another@example.invalid"

    trial.hook = switch
    assert trial.call("stop") == "rejected_before_send"
    assert trial.record()["stop"] == "rejected_before_send"
    trial.who = ACCOUNT
    trial.hook = None
    assert trial.call("stop") == "manual_review"
    assert "stop" not in trial.calls
    trial.approve("stop")
    assert trial.call("stop") == "manual_review"
    assert trial.record()["stop"] == "acknowledged"
    assert trial.record()["rejections"][-1]["field"] == "stop"
    assert trial.calls.count("stop") == 1


def test_local_config_conflict(trial):
    assert trial.call() == "acknowledged"
    config = live.ledger(ACCOUNT) / trial.record()["id"] / "sessions.json"
    config.write_text(config.read_text().replace("T4", "L4"))
    trial.approve("stop")
    assert trial.call("stop") == "manual_review"
    assert "stop" not in trial.calls


def test_auth_failure_is_not_zero_sessions(trial):
    trial.data["panel_endpoints"] = []
    trial.write()
    trial.fake.fault = "auth"
    assert trial.call() == "preflight_failed"
    assert "new" not in trial.calls


def test_stop_reserve_consumed_during_preflight(trial, monkeypatch):
    def elapsed(cmd):
        if cmd == "sessions":
            later = time.time() + trial.data["seconds"] - trial.data["reserve"] + 1
            monkeypatch.setattr(live.time, "time", lambda: later)

    trial.hook = elapsed
    assert trial.call() == "rejected_before_send"
    assert "new" not in trial.calls


def test_panel_lists_different_endpoint(trial):
    trial.data["panel_endpoints"] = ["other"]
    trial.write()
    assert trial.call() == "preflight_failed"
    assert "new" not in trial.calls


def test_no_email_cannot_authorize_empty_baseline(trial):
    trial.data["panel_endpoints"] = []
    trial.write()
    trial.fake.server.write_text("[]")
    trial.assignments = 0
    trial.who = "<unavailable: token has no userinfo.email scope>"
    assert trial.call() == "denied"
    assert "new" not in trial.calls


@pytest.mark.parametrize(
    "old,new",
    [
        ("Hardware: T4", "Hardware: L4"),
        ("Shape: Standard", "Shape: High-RAM"),
        ("Variant: GPU", "Variant: DEFAULT"),
        (
            "Hardware: T4 | Shape: Standard | Variant: GPU",
            "Hardware: CPU | Shape: Standard | Variant: DEFAULT",
        ),
    ],
)
def test_target_configuration_conflict_persists(trial, monkeypatch, old, new):
    assert trial.call() == "acknowledged"
    endpoint = trial.record()["endpoint"]
    simulate = subprocess.run

    def changed(args, **kwargs):
        result = simulate(args, **kwargs)
        if args[3] == "sessions":
            result.stdout = "".join(
                line.replace(old, new) if endpoint in line else line
                for line in result.stdout.splitlines(True)
            )
        return result

    trial.approve("reconcile")
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", changed)
        assert trial.call("reconcile") == "manual_review"
    assert trial.record()["identity_conflict"]
    trial.approve("stop")
    assert trial.call("stop") == "manual_review"
    assert "stop" not in trial.calls


def test_other_session_hardware_is_irrelevant(trial, monkeypatch):
    simulate = subprocess.run

    def changed(args, **kwargs):
        result = simulate(args, **kwargs)
        if args[3] == "sessions":
            result.stdout = result.stdout.replace("manual | Hardware: T4", "manual | Hardware: L4")
        return result

    monkeypatch.setattr(subprocess, "run", changed)
    assert trial.call() == "acknowledged"
    trial.approve("stop")
    trial.call("stop")
    assert trial.calls.count("stop") == 1
    assert json.loads(trial.fake.server.read_text()) == ["manual"]


def test_shape_mismatch_in_private_config(trial):
    assert trial.call() == "acknowledged"
    config = live.ledger(ACCOUNT) / trial.record()["id"] / "sessions.json"
    original = config.read_text()
    config.write_text(original.replace("STANDARD", "HIGH_RAM"))
    trial.approve("stop")
    trial.call("stop")
    config.write_text(original)
    trial.call("stop")
    assert trial.record()["identity_conflict"]
    assert "stop" not in trial.calls


def test_fresh_approval_after_rejected_creation(trial):
    def change(cmd):
        if cmd == "sessions":
            trial.who = "changed@example.invalid"

    trial.hook = change
    assert trial.call() == "rejected_before_send"
    previous = trial.record()["id"]
    trial.hook = None
    trial.who = ACCOUNT
    assert trial.call() == "blocked"
    assert "new" not in trial.calls
    trial.data["checked_at"] = time.time()
    trial.write()
    assert trial.call() == "acknowledged"
    assert trial.record()["rejections"][0]["operation"] == previous
    assert trial.record()["id"] != previous
    assert trial.call() == "blocked"
    assert trial.calls.count("new") == 1


@pytest.mark.parametrize("panel,count", [([], 1), (["manual"], 0), (["manual"], 2)])
def test_assignment_count_conflict(trial, panel, count):
    trial.fake.server.write_text(json.dumps(panel))
    trial.data["panel_endpoints"] = panel
    trial.assignments = count
    trial.write()
    assert trial.call() == "preflight_failed"
    assert "new" not in trial.calls


def test_lost_stop_cannot_be_reapproved_when_endpoint_returns(trial):
    assert trial.call() == "acknowledged"
    initial = trial.fake.server.read_text()
    trial.approve("stop")
    trial.fake.fault = "lost-stop"
    assert trial.call("stop") == "manual_review"
    trial.fake.fault = None
    trial.fake.server.write_text(initial)
    trial.approve("stop")
    assert trial.call("stop") == "manual_review"
    assert trial.record()["stop"] == "unknown"
    assert trial.calls.count("stop") == 1
