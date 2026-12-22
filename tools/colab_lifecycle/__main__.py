"""Offline simulator. The supervised entry point is separate."""

import argparse
from pathlib import Path
from subprocess import TimeoutExpired

from .lifecycle import run


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create", "reconcile", "stop"])
    parser.add_argument("--lab", type=Path, required=True)
    parser.add_argument("--scope", required=True, choices=["sandbox-a", "sandbox-b"])
    parser.add_argument("--allow-mock", action="store_true")
    parser.add_argument("--cu", type=float)
    parser.add_argument("--deadline", type=int, help="UTC Unix seconds")
    parser.add_argument("--reserve", type=int, help="seconds reserved for shutdown")
    parser.add_argument(
        "--fault",
        choices=["auth", "empty", "unknown", "lost-before-save", "lost-after-save", "lost-stop"],
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    options = parse()
    try:
        outcome = run(options)
    except (OSError, ValueError, KeyError, TypeError, TimeoutExpired):
        outcome = "manual_review"
    print(outcome)
    raise SystemExit(0 if outcome in ("acknowledged", "matched") else 1)
