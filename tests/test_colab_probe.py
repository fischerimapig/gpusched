import subprocess
import sys
from decimal import Decimal
from unittest.mock import patch

import pytest

from tools import colab_probe as probe

BALANCE = "Current balance: 401.75 compute units"
RATE = "Usage rate: 3.50/hr"
USAGE = f"{BALANCE}\n{RATE}\nActive assignments: 1"
ROW = "[demo] fake-endpoint | Hardware: T4 | Shape: Standard | Variant: GPU"
EMPTY = "[colab] No active sessions found on server."


def response(out, err="", code=0):
    return subprocess.CompletedProcess([], code, out + "\n", err)


def test_values():
    observed = probe.classify("usage", response(USAGE))
    assert observed == probe.Observation(
        "ok", balance_cu=Decimal("401.75"), rate_cu_per_hour=Decimal("3.50")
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
    assert [c.args[0] for c in run.call_args_list] == [["colab", "version"], ["colab", command]]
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
