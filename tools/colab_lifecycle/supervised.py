"""Explicit, supervised Colab entry point. Never invoked by the simulator."""

import argparse
import hashlib
import json
import math
import os
import pwd
import re
import stat
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from tools.colab_probe import SUPPORTED, classify, known_diagnostics

from .lifecycle import RejectedBeforeSend, isolated, transact

# Only the standard T4 configuration is in scope for the first trial.
GPU = "T4"


def ledger(scope):
    # Independent of cwd, HOME, approval path and operation ID.
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    base = home / ".gpusched-colab"
    root = base / hashlib.sha256(scope.encode()).hexdigest()
    for directory in (base, root):
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError
    return root


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


@dataclass
class Approval:
    action: str
    path: Path
    data: dict
    scope: str
    gpu: str = GPU
    assignments: int = field(init=False)
    usage_at: float = field(init=False)
    deadline: float = field(init=False)
    reserve: float = field(init=False)
    cu: float = field(init=False)

    @classmethod
    def load(cls, action, path):
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError
        data = json.loads(path.read_text())
        account = data["account"]
        if not re.fullmatch(r"[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+", account):
            raise ValueError
        return cls(action, path, data, account.lower())

    def valid(self):
        d = self.data
        if (
            d.get("permit") != self.action
            or d.get("version") != SUPPORTED
            or d.get("gpu") != GPU
            or d.get("panel_account") != self.scope
            or d.get("operator_present") is not True
        ):
            return False
        if self.action == "reconcile":
            return True
        now = time.time()
        checked = d.get("checked_at")
        if not positive(checked) or not 0 <= now - checked <= 300:
            return False
        if self.action == "stop":
            return bool(d.get("operation") and d.get("panel_endpoint"))
        if self.action != "create":
            return False
        if not all(positive(d.get(k)) for k in ("cu", "rate", "deadline", "seconds", "reserve")):
            return False
        return (
            d.get("timer_started") is True
            and d.get("recovery_ready") is True
            and isinstance(d.get("rate_source"), str)
            and bool(d["rate_source"].strip())
            and d["rate"] * d["seconds"] / 3600 <= d["cu"]
            and d["reserve"] < d["seconds"]
            and now + d["reserve"] < d["deadline"]
        )

    def unchanged(self):
        current = Approval.load(self.action, self.path)
        return current.valid() and current.data == self.data

    def matches_panel(self, status, rows):
        panel = self.data.get("panel_endpoints")
        return (
            isinstance(panel, list)
            and all(isinstance(x, str) and x for x in panel)
            and len(set(panel)) == len(panel)
            and status == ("reported_nonempty" if panel else "reported_empty")
            and self.assignments == len(rows)
            and sorted(panel) == sorted(row.endpoint for row in rows)
        )

    def preflight(self, cli, root):
        if not cli.check_identity():
            return False
        usage = classify("usage", isolated(cli, root, "usage"))
        if usage.status != "ok" or usage.balance_cu < self.data["cu"]:
            return False
        self.assignments = usage.assignments
        self.usage_at = time.time()
        self.deadline = min(self.data["deadline"], self.usage_at + self.data["seconds"])
        self.reserve = self.data["reserve"]
        self.cu = self.data["cu"]
        return True

    def evidence(self):
        return dict(
            usage_at=self.usage_at,
            assignments=self.assignments,
            checked_at=self.data["checked_at"],
            rate=self.data["rate"],
            seconds=self.data["seconds"],
            version=SUPPORTED,
        )

    def confirm_stop(self, record):
        return (
            self.data["operation"] == record["id"]
            and self.data["panel_endpoint"] == record["endpoint"]
            and record["gpu"] == self.gpu
            and self.data["checked_at"] >= record["started"]
            and self.unchanged()
        )


class LiveCLI:
    def __init__(self, approval, root):
        self.approval = approval
        self.root = root

    def check_identity(self):
        root = self.root
        version = classify("version", isolated(self, root, "version"))
        if version.status != "ok":
            return False
        who = isolated(self, root, "whoami")
        emails = re.findall(r"^Email:[ \t]+(\S+)$", who.stdout, re.M)
        return (
            who.returncode == 0
            and not who.stderr
            and who.stdout.count("Email:") == 1
            and [email.lower() for email in emails] == [self.approval.scope]
        )

    def run(self, args, *, env):
        command = args[3]
        timeout = 20
        a = self.approval
        if command in ("new", "stop"):
            # Only this read-only phase can prove the mutation was never launched.
            try:
                allowed = self.check_identity() and a.unchanged()
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                OverflowError,
                subprocess.TimeoutExpired,
            ) as exc:
                raise RejectedBeforeSend from exc
            if not allowed:
                raise RejectedBeforeSend
            if command == "new":
                if (
                    a.action != "create"
                    or len(args) != 8
                    or not re.fullmatch(r"probe-[a-f0-9]{32}", args[5])
                    or args[4:] != ["--session", args[5], "--gpu", GPU]
                ):
                    raise RejectedBeforeSend
                timeout = min(timeout, a.deadline - a.reserve - time.time())
                if timeout <= 0:
                    raise RejectedBeforeSend
            elif a.action != "stop" or args[4:] != ["--session", a.data["panel_endpoint"]]:
                raise RejectedBeforeSend
        elif command not in ("version", "whoami", "usage", "sessions"):
            raise PermissionError
        result = subprocess.run(
            args,
            env={**os.environ, **env, "COLAB_CLI_ASSIGN_RETRIES": "0"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=timeout,
        )
        # Keep unknown diagnostics fatal, including on an otherwise successful new/stop.
        if known_diagnostics(result.stderr):
            result.stderr = ""
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("action", choices=("create", "reconcile", "stop"))
    parser.add_argument("--approval", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        approval = Approval.load(args.action, args.approval)
        if not approval.valid():
            return "denied"
        root = ledger(approval.scope)
        return transact(root, LiveCLI(approval, root), approval, supervised=True)
    except (ValueError, TypeError, KeyError, OverflowError, OSError, subprocess.TimeoutExpired):
        return "manual_review"


if __name__ == "__main__":
    outcome = main()
    print(outcome)
    raise SystemExit(0 if outcome in ("acknowledged", "matched") else 1)
