"""Inspect one Colab CLI observation. Never print raw streams or account values."""

import argparse
import json
import re
import subprocess
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

SUPPORTED = "0.8.1"
EMPTY = "[colab] No active sessions found on server."
SESSION = re.compile(
    r"\[([^\]\r\n]+)\] ([^\s|]+) \| Hardware: ([\w-]+) \| Shape: (Standard|High-RAM)"
    r" \| Variant: (DEFAULT|GPU|TPU)"
)
FIELDS = {
    "balance_cu": re.compile(r"Current balance: ([0-9]+\.[0-9]{2}) compute units"),
    "rate_cu_per_hour": re.compile(r"Usage rate: ([0-9]+\.[0-9]{2})/hr"),
    "assignments": re.compile(r"Active assignments: ([0-9]+)"),
}


@dataclass(frozen=True)
class Observation:
    status: str
    version: str | None = None
    balance_cu: Decimal | None = None
    rate_cu_per_hour: Decimal | None = None
    assignments: int | None = None


def usage(lines: list[str]) -> Observation:
    values = {}
    for line in lines:
        for key, pattern in FIELDS.items():
            if match := pattern.fullmatch(line):
                if key in values:
                    return Observation("unknown_format")
                values[key] = Decimal(match[1])
                break
        else:
            return Observation("unknown_format")
    if not values:
        return Observation("unknown_format")
    return Observation(
        "ok" if len(values) == len(FIELDS) else "partial",
        balance_cu=values.get("balance_cu"),
        rate_cu_per_hour=values.get("rate_cu_per_hour"),
        assignments=int(values["assignments"]) if "assignments" in values else None,
    )


def known_diagnostics(err: str) -> bool:
    # sessions may swallow SystemExit and still print the empty message.
    for line in err.splitlines():
        if not line.startswith(
            (
                "Warning: Could not read the OAuth token from the OS keyring (",
                "Warning: Could not save the OAuth token to the OS keyring (",
            )
        ):
            return False
    return True


def classify(command: str, result: subprocess.CompletedProcess) -> Observation:
    out, err = result.stdout, result.stderr
    lines = out.splitlines()
    diagnostics = out
    if command == "sessions":
        # Local names and endpoints can contain authentication keywords.
        diagnostics = "\n".join(line for line in lines if not SESSION.fullmatch(line))
    if re.search(
        r"to authorize colab-cli|enter the authorization code|unauthenticated|"
        r"not authenticated|invalid_grant|HTTP 401|authentication failed",
        err + "\n" + diagnostics,
        re.I,
    ):
        return Observation("unauthenticated")
    if result.returncode:
        return Observation("failed")
    if not known_diagnostics(err):
        return Observation("unexpected_stderr")
    if command == "version":
        if match := re.fullmatch(r"Version: ([0-9]+\.[0-9]+\.[0-9]+)\n?", out):
            version = match[1]
            return Observation("ok" if version == SUPPORTED else "unsupported", version)
    elif command == "usage":
        return usage(lines)
    elif command == "sessions":
        if lines == [EMPTY]:
            return Observation("reported_empty")
        if lines and all(SESSION.fullmatch(line) for line in lines):
            return Observation("reported_nonempty")
    return Observation("unknown_format")


def observe(command: str) -> Observation:
    if command not in ("version", "usage", "sessions"):
        raise ValueError("Unsupported command")
    try:
        with ExitStack() as stack:
            args = ["colab"]
            if command == "sessions":
                # CLI sync can prune or rewrite the user's local records.
                directory = stack.enter_context(TemporaryDirectory())
                args.extend(["--config", str(Path(directory) / "sessions.json")])
            args.append(command)
            result = subprocess.run(
                args,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                timeout=20,
                check=False,
            )
    except subprocess.TimeoutExpired:
        return Observation("timeout")
    except (OSError, UnicodeError):
        return Observation("failed")
    return classify(command, result)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("version", "usage", "sessions"))
    command = parser.parse_args().command
    result = observe("version")
    version = result.version
    if command != "version" and result.status == "ok":
        result = observe(command)
    else:
        command = "version"
    report = dict(
        command=command,
        version=version,
        observed_at=datetime.now(UTC).isoformat(),
        status=result.status,
    )
    if command == "usage":
        report.update(
            balance_present=result.balance_cu is not None,
            hourly_rate_present=result.rate_cu_per_hour is not None,
        )
    print(json.dumps(report))
    return 0 if result.status in ("ok", "reported_empty", "reported_nonempty") else 1


if __name__ == "__main__":
    raise SystemExit(main())
