import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

from tools import colab_probe as probe

BALANCE = "Current balance: 401.75 compute units"
RATE = "Usage rate: 3.50/hr"
USAGE = f"{BALANCE}\n{RATE}\nActive assignments: 1"
ROW = "[demo] fake-endpoint | Hardware: T4 | Shape: Standard | Variant: GPU"
BANNER = "[colab] A new version of Colab CLI is available: 0.8.2 (current: 0.8.1)\n"
EMPTY = "[colab] No active sessions found on server."


def response(out, err="", code=0):
    return subprocess.CompletedProcess([], code, out + "\n", err)


def test_values():
    observed = probe.classify("usage", response(USAGE))
    assert observed == probe.Observation(
        "ok", balance_cu=Decimal("401.75"), rate_cu_per_hour=Decimal("3.50"), assignments=1
    )
    assert probe.classify(
        "usage", response("Current balance: 0.00 compute units")
    ) == probe.Observation("partial", balance_cu=Decimal(0))
    assert probe.classify("usage", response(RATE)) == probe.Observation(
        "partial", rate_cu_per_hour=Decimal("3.50")
    )


@pytest.mark.parametrize(
    ("command", "result", "status"),
    [
        ("sessions", response(ROW.replace("demo", "unauthenticated")), "reported_nonempty"),
        ("sessions", response(ROW + "\nEnter the authorization code: "), "unauthenticated"),
        ("sessions", response(BANNER + EMPTY), "unknown_format"),
        ("usage", response(BANNER + USAGE), "unknown_format"),
        ("sessions", response(EMPTY), "reported_empty"),
        (
            "sessions",
            response(ROW + "\n" + ROW.replace("demo", "?").replace("fake", "other")),
            "reported_nonempty",
        ),
        ("sessions", response(EMPTY, "Authentication failed"), "unauthenticated"),
        ("sessions", response(EMPTY, "unexpected diagnostic"), "unexpected_stderr"),
        ("sessions", response(EMPTY, code=1), "failed"),
        ("sessions", response(""), "unknown_format"),
        ("sessions", response(ROW + "\n???"), "unknown_format"),
        ("usage", response(USAGE, code=1), "failed"),
        ("usage", response(USAGE.replace("/hr", "/min")), "unknown_format"),
        ("usage", response(USAGE + "\n" + BALANCE), "unknown_format"),
        ("usage", response(USAGE, "To authorize colab-cli, visit this URL", 1), "unauthenticated"),
    ],
)
def test_classification(command, result, status):
    assert probe.classify(command, result) == probe.Observation(status)


@pytest.mark.parametrize(
    ("command", "result", "status"),
    [
        ("usage", subprocess.TimeoutExpired("colab", 20, output=b"secret"), "timeout"),
        ("sessions", response(ROW), "reported_nonempty"),
        (
            "usage",
            response(
                USAGE, "Warning: Could not read the OAuth token from the OS keyring (secret)."
            ),
            "ok",
        ),
        ("usage", response("secret", "Enter the authorization code: secret", 1), "unauthenticated"),
    ],
)
def test_only_requested_read(command, result, status, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["probe", command])
    with patch.object(subprocess, "run", side_effect=[response("Version: 0.8.1"), result]) as run:
        assert probe.main() == (0 if status in ("ok", "reported_nonempty") else 1)
    version, read = run.call_args_list
    assert version.args[0] == ["colab", "version"]
    if command == "sessions":
        assert read.args[0] == ["colab", "--config", read.args[0][2], "sessions"]
    else:
        assert read.args[0] == ["colab", "usage"]
    for call in run.call_args_list:
        assert call.kwargs["stdin"] == subprocess.DEVNULL
        assert call.kwargs["timeout"] == 20
    out, err = capsys.readouterr()
    assert status in out and not err
    assert all(s not in out for s in ("secret", "401.75", "3.50", "demo", "fake-endpoint"))


def test_version_gate(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["probe", "sessions"])
    with patch.object(subprocess, "run", return_value=response("Version: 9.9.9")) as run:
        assert probe.main() == 1
        assert run.call_count == 1


@pytest.mark.parametrize("status", ["reported_nonempty", "timeout"])
def test_sessions_isolate_state(tmp_path, monkeypatch, status):
    monkeypatch.setenv("HOME", str(tmp_path))
    default = tmp_path / ".config" / "colab-cli" / "sessions.json"
    default.parent.mkdir(parents=True)
    default.write_text('{"demo": "existing"}')

    def sync(args, **kwargs):
        config = Path(args[2]) if "--config" in args else default
        config.write_text("{}")
        if status == "timeout":
            raise subprocess.TimeoutExpired(args, 20)
        return response(ROW.replace("demo", "?"))

    with patch.object(subprocess, "run", side_effect=sync) as run:
        assert probe.observe("sessions").status == status
    assert default.read_text() == '{"demo": "existing"}'
    config = Path(run.call_args.args[0][2])
    assert config.name == "sessions.json"
    assert not config.parent.exists()
