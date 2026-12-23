import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from subprocess import TimeoutExpired

import pytest

from tools.colab_lifecycle import lifecycle as lab
from tools.colab_lifecycle.__main__ import parse


def execute(root, action, fault=None, scope="sandbox-a", **changes):
    options = parse([action, "--lab", str(root), "--scope", scope])
    if action == "create":
        vars(options).update(allow_mock=True, cu=1, deadline=int(time.time()) + 120, reserve=20)
    vars(options).update(fault=fault, **changes)
    return lab.run(options)


def record(root):
    return json.loads((root / "operation.json").read_text())


def calls(root, action):
    log = root / "mock-calls.jsonl"
    if not log.exists():
        return []
    commands = [json.loads(line) for line in log.read_text().splitlines()]
    assert all(cmd[:2] == ["colab", "--config"] and "--all" not in cmd for cmd in commands)
    return [cmd for cmd in commands if cmd[3] == action]


def test_individual_stop(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    default = tmp_path / ".config/colab-cli/sessions.json"
    default.parent.mkdir(parents=True)
    default.write_text('{"manual":{}}')
    tmp_path = tmp_path / "lab"
    assert execute(tmp_path, "create") == "acknowledged"
    op = record(tmp_path)
    endpoint = op["endpoint"]
    assert execute(tmp_path, "reconcile") == "matched"
    assert execute(tmp_path, "stop") == "manual_review"
    (stop,) = calls(tmp_path, "stop")
    assert stop[4:] == ["--session", endpoint]
    assert not Path(stop[2]).exists()
    assert json.loads((tmp_path / "mock-server.json").read_text()) == ["manual"]
    assert default.read_text() == '{"manual":{}}'
    assert execute(tmp_path, "reconcile", "empty") == "manual_review"
    after = record(tmp_path)
    assert after["stop"] == "acknowledged"
    assert after["termination"] == "unconfirmed" and after["billing"] == "unknown"
    assert Path(calls(tmp_path, "new")[0][2]).exists()
    assert execute(tmp_path, "create") == "blocked"


@pytest.mark.parametrize("fault", ["lost-before-save", "lost-after-save"])
def test_lost_reply_and_delayed_visibility(tmp_path, fault):
    assert execute(tmp_path, "create", fault) == "unknown"
    original = record(tmp_path)
    assert execute(tmp_path, "reconcile", "empty") == "manual_review"
    assert execute(tmp_path, "create") == "blocked"
    assert execute(tmp_path, "create", scope="sandbox-b") == "scope_mismatch"
    assert execute(tmp_path, "stop") == "manual_review"
    recovered = record(tmp_path)
    assert recovered["id"] == original["id"] and recovered["endpoint"] is None
    assert recovered["candidate_matches"] == (1 if fault == "lost-after-save" else None)
    assert len(calls(tmp_path, "new")) == 1 and not calls(tmp_path, "stop")


@pytest.mark.parametrize("command", ["new", "stop"])
def test_crash_after_side_effect(tmp_path, monkeypatch, command):
    original = lab.MockCLI.run

    def crash(self, args, **kwargs):
        result = original(self, args, **kwargs)
        if args[3] == command:
            op = record(tmp_path)
            assert op["scope"] == "sandbox-a" and op["deadline"] > op["started"]
            assert op["name"] == "probe-" + op["id"]
            assert op["creation" if command == "new" else "stop"] == "dispatched"
            raise SystemExit
        return result

    if command == "stop":
        execute(tmp_path, "create")
    with monkeypatch.context() as patch:
        patch.setattr(lab.MockCLI, "run", crash)
        with pytest.raises(SystemExit):
            execute(tmp_path, "create" if command == "new" else "stop")
    assert execute(tmp_path, "create") == "blocked"
    assert execute(tmp_path, "stop") == "manual_review"
    assert len(calls(tmp_path, "new")) == 1
    assert len(calls(tmp_path, "stop")) == int(command == "stop")


@pytest.mark.parametrize(
    "fault",
    [
        "empty",
        "auth",
        "unknown",
        "timeout",
        "duplicate",
        "collision",
        "mismatch",
        "config",
        "alias",
    ],
)
def test_uncertain_ownership(tmp_path, monkeypatch, fault):
    execute(tmp_path, "create")
    op = record(tmp_path)
    endpoint = op["endpoint"]
    server = tmp_path / "mock-server.json"
    if fault == "duplicate":
        server.write_text(json.dumps([endpoint, endpoint]))
    if fault == "mismatch":
        server.write_text('["other"]')
    if fault == "alias":
        server.write_text(json.dumps([endpoint, op["name"]]))
    if fault == "config":
        config = Path(calls(tmp_path, "new")[0][2])
        config.write_text(config.read_text().replace(endpoint, "another"))
    if fault == "collision":
        monkeypatch.setattr(
            lab,
            "listing",
            lambda *_: (
                "reported_nonempty",
                [
                    lab.Session("?", endpoint, "T4", "Standard", "GPU"),
                    lab.Session(op["name"], "other", "T4", "Standard", "GPU"),
                ],
            ),
        )
    if fault == "timeout":

        def timeout(*args, **kwargs):
            raise TimeoutExpired("sessions", 1)

        monkeypatch.setattr(lab.MockCLI, "run", timeout)
    assert execute(tmp_path, "stop", fault) == "manual_review"
    assert record(tmp_path)["endpoint"] == endpoint
    assert not calls(tmp_path, "stop")


def test_lost_stop_response(tmp_path):
    execute(tmp_path, "create")
    assert execute(tmp_path, "stop", "lost-stop") == "manual_review"
    assert execute(tmp_path, "stop", "empty") == "manual_review"
    assert record(tmp_path)["stop"] == "unknown"
    assert record(tmp_path)["termination"] == "unconfirmed"
    assert record(tmp_path)["billing"] == "unknown"
    assert len(calls(tmp_path, "stop")) == 1


@pytest.mark.parametrize(
    "limits",
    [
        dict(allow_mock=False),
        dict(cu=None),
        dict(cu=float("nan")),
        dict(cu=0),
        dict(deadline=None),
        dict(reserve=None),
        dict(deadline=1),
        dict(reserve=999),
    ],
)
def test_permission(tmp_path, limits):
    assert execute(tmp_path, "create", **limits) == "denied"
    assert not calls(tmp_path, "new")


def test_recovery_after_expiry(tmp_path, monkeypatch):
    execute(tmp_path, "create")
    later = record(tmp_path)["deadline"] + 10
    monkeypatch.setattr(lab.time, "time", lambda: later)
    assert execute(tmp_path, "stop", scope="sandbox-b") == "scope_mismatch"
    assert not calls(tmp_path, "stop")
    execute(tmp_path, "stop")
    assert len(calls(tmp_path, "stop")) == 1


def test_concurrent_start(tmp_path):
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: execute(tmp_path, "create"), range(2)))
    assert sorted(results) == ["acknowledged", "blocked"]
    assert len(calls(tmp_path, "new")) == 1


@pytest.mark.parametrize("fault", ["auth", "empty", "unknown"])
def test_preflight_does_not_assume_capacity(tmp_path, fault):
    assert execute(tmp_path, "create", fault) == "preflight_failed"
    assert not calls(tmp_path, "new")


def test_missing_operation_cannot_bypass_guard(tmp_path):
    execute(tmp_path, "create", "lost-before-save")
    (tmp_path / "operation.json").unlink()
    assert execute(tmp_path, "create") == "manual_review"
    assert len(calls(tmp_path, "new")) == 1


def test_identity_conflict_requires_intervention(tmp_path):
    execute(tmp_path, "create")
    server = tmp_path / "mock-server.json"
    initial = server.read_text()
    server.write_text(json.dumps([record(tmp_path)["endpoint"]] * 2))
    assert execute(tmp_path, "reconcile") == "manual_review"
    server.write_text(initial)
    assert execute(tmp_path, "stop") == "manual_review"
    assert not calls(tmp_path, "stop")


def test_expiry_between_save_and_send(tmp_path, monkeypatch):
    original = lab.save

    def expire(root, op):
        original(root, op)
        monkeypatch.setattr(lab.time, "time", lambda: op["deadline"] - op["reserve"])

    monkeypatch.setattr(lab, "save", expire)
    assert execute(tmp_path, "create") == "denied"
    assert not calls(tmp_path, "new")


def run_process(root, action, *extra):
    args = [
        sys.executable,
        "-m",
        "tools.colab_lifecycle",
        action,
        "--lab",
        str(root),
        "--scope",
        "sandbox-a",
    ]
    if action == "create":
        args.extend(
            [
                "--allow-mock",
                "--cu",
                "1",
                "--deadline",
                str(int(time.time()) + 120),
                "--reserve",
                "20",
            ]
        )
    result = subprocess.run(
        [*args, *extra], capture_output=True, text=True, timeout=10, check=False
    )
    assert result.returncode in (0, 1) and not result.stderr
    return result.stdout.strip()


def test_disappeared_endpoint_cannot_be_stopped_after_restart(tmp_path):
    assert run_process(tmp_path, "create") == "acknowledged"
    assert run_process(tmp_path, "reconcile") == "matched"
    server = tmp_path / "mock-server.json"
    initial = server.read_text()
    server.write_text('["manual"]')
    assert run_process(tmp_path, "reconcile") == "manual_review"
    assert record(tmp_path)["identity_conflict"]
    server.write_text(initial)
    assert run_process(tmp_path, "stop") == "manual_review"
    assert record(tmp_path)["stop"] == "not_sent"
    assert not calls(tmp_path, "stop")


def test_first_visibility_delay_is_not_disappearance(tmp_path):
    execute(tmp_path, "create")
    server = tmp_path / "mock-server.json"
    initial = server.read_text()
    server.write_text('["manual"]')
    assert execute(tmp_path, "reconcile") == "manual_review"
    server.write_text(initial)
    assert execute(tmp_path, "reconcile") == "matched"
    for fault in ("empty", "auth", "unknown"):
        assert execute(tmp_path, "reconcile", fault) == "manual_review"
    assert execute(tmp_path, "reconcile") == "matched"


@pytest.mark.parametrize("extra", [[], ["unrelated"]])
def test_unverified_history_survives_restart(tmp_path, extra):
    assert run_process(tmp_path, "create", "--fault", "lost-before-save") == "unknown"
    assert run_process(tmp_path, "reconcile", "--fault", "empty") == "manual_review"
    server = tmp_path / "mock-server.json"
    manual, created = json.loads(server.read_text())
    server.write_text(json.dumps([manual, created, *extra]))
    assert run_process(tmp_path, "stop") == "manual_review"
    observed = record(tmp_path)["observations"][-1]
    assert observed["at"] >= record(tmp_path)["started"]
    assert observed["unverified_endpoints"] == sorted([created, *extra])
    assert observed["candidate"] is None
    server.write_text(json.dumps([manual]))
    assert run_process(tmp_path, "reconcile") == "manual_review"
    op = record(tmp_path)
    first, preserved, last = op["observations"]
    assert first["unverified_endpoints"] is None
    assert preserved == observed and last["unverified_endpoints"] == []
    assert op["endpoint"] is None and op["stop"] == "not_sent"
    assert run_process(tmp_path, "create") == "blocked"
    assert len(calls(tmp_path, "new")) == 1 and not calls(tmp_path, "stop")
