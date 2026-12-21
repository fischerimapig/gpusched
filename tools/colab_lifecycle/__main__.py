"""One offline Colab lifecycle experiment per simulator directory."""

import argparse
import fcntl
import json
import math
import os
import re
import time
import uuid
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from tools.colab_probe import classify

from .mock import MockCLI


def save(root, record):
    # Flush both the contents and the rename before dispatching a side effect.
    temp = root / "operation.tmp"
    with temp.open("w") as out:
        json.dump(record, out)
        out.flush()
        os.fsync(out.fileno())
    temp.replace(root / "operation.json")
    fd = os.open(root, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def invoke(cli, path, *args):
    return cli.run(["colab", "--config", str(path), *args], env={"COLAB_CLI_ASSIGN_RETRIES": "0"})


def isolated(cli, root, *args):
    with TemporaryDirectory(dir=root) as folder:
        return invoke(cli, Path(folder) / "sessions.json", *args)


def listing(cli, root):
    result = isolated(cli, root, "sessions")
    status = classify("sessions", result).status
    rows = []
    if status == "reported_nonempty":
        for line in result.stdout.splitlines():
            name, rest = line[1:].split("] ", 1)
            rows.append((name, rest.split(" | ", 1)[0]))
    return status, rows


def candidate(config, name):
    try:
        data = json.loads(config.read_text())
    except (FileNotFoundError, ValueError):
        return None
    if not isinstance(data, dict) or list(data) != [name]:
        return None
    entry = data[name]
    if not isinstance(entry, dict) or entry.get("name") != name:
        return None
    endpoint = entry.get("endpoint")
    if isinstance(endpoint, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", endpoint):
        return endpoint
    return None


def permitted(options, now):
    return (
        options.allow_mock
        and options.cu is not None
        and math.isfinite(options.cu)
        and options.cu > 0
        and options.reserve is not None
        and options.reserve > 0
        and options.deadline is not None
        and now + options.reserve < options.deadline
    )


def create(root, cli, options):
    if not permitted(options, time.time()):
        return "denied"
    status, rows = listing(cli, root)
    # 0.8.1 can report an empty list after an authentication failure.
    if status != "reported_nonempty":
        return "preflight_failed"
    op = uuid.uuid4().hex
    name = "probe-" + op
    if any(name in row for row in rows):
        return "collision"
    record = dict(
        id=op,
        scope=options.scope,
        name=name,
        gpu="T4",
        started=time.time(),
        deadline=options.deadline,
        reserve=options.reserve,
        cu=options.cu,
        before=rows,
        observations=[],
        creation="dispatched",
        endpoint=None,
        stop="not_sent",
        termination="unconfirmed",
        billing="unknown",
    )
    config = root / op / "sessions.json"
    config.parent.mkdir(mode=0o700)
    save(root, record)
    if not permitted(options, time.time()):
        record["creation"] = "expired_before_send"
        save(root, record)
        return "denied"
    try:
        result = invoke(cli, config, "new", "--session", name, "--gpu", "T4")
        expected = f"[colab] Creating session '{name}'...\n[colab] Session READY.\n"
        endpoint = candidate(config, name)
        if (
            result.returncode == 0
            and not result.stderr
            and result.stdout == expected
            and endpoint
            and endpoint != name
            and all(endpoint not in row for row in rows)
        ):
            record.update(creation="acknowledged", endpoint=endpoint)
        else:
            record["creation"] = "unknown"
    except (TimeoutExpired, OSError):
        record["creation"] = "unknown"
    save(root, record)
    return record["creation"]


def lost_continuity(record):
    # Replay persisted observations, including those from earlier probe versions.
    seen = False
    for observation in record["observations"]:
        if observation["stop"] != "not_sent":
            break
        if (
            observation["listing"] != "reported_nonempty"
            or observation["candidate"] != record["endpoint"]
        ):
            continue
        if observation["matches"] == 1:
            seen = True
        elif seen and observation["matches"] == 0:
            return True
    return False


def recover(root, cli, record, request_stop):
    name, endpoint = record["name"], record["endpoint"]
    config = root / record["id"] / "sessions.json"
    witness = candidate(config, name)
    try:
        status, rows = listing(cli, root)
    except (TimeoutExpired, OSError):
        status, rows = "failed", []
    record.update(
        last_listing=status,
        candidate=witness,
        observed=time.time(),
        candidate_matches=sum(ep == witness for _, ep in rows)
        if witness and status == "reported_nonempty"
        else None,
    )
    matching = [row for row in rows if endpoint in row or name in row]
    # Only for operator investigation. Never promote a list difference to ownership.
    unverified = None
    if endpoint is None and status == "reported_nonempty":
        before = {ep for _, ep in record["before"]}
        unverified = sorted({ep for _, ep in rows} - before)
    record["observations"].append(
        dict(
            at=record["observed"],
            listing=status,
            candidate=witness,
            matches=record["candidate_matches"],
            unverified_endpoints=unverified,
            stop=record["stop"],
        )
    )
    # A later clean display cannot resolve an earlier identity conflict.
    if endpoint and (
        witness != endpoint
        or (matching and matching != [("?", endpoint)])
        or lost_continuity(record)
    ):
        record["identity_conflict"] = True
    owned = (
        record["creation"] == "acknowledged"
        and not record.get("identity_conflict")
        and endpoint is not None
        and endpoint == witness
        and matching == [("?", endpoint)]
        and record["stop"] == "not_sent"
    )
    save(root, record)
    if not owned:
        return "manual_review"
    if not request_stop:
        return "matched"
    record["stop"] = "dispatched"
    record["stop_started"] = time.time()
    save(root, record)
    try:
        result = isolated(cli, root, "stop", "--session", endpoint)
        expected = f"[colab] Stopping session '{endpoint}'...\n[colab] Session terminated.\n"
        ok = result.returncode == 0 and not result.stderr and result.stdout == expected
        record["stop"] = "acknowledged" if ok else "unknown"
    except (TimeoutExpired, OSError):
        record["stop"] = "unknown"
    save(root, record)
    return "manual_review"


def run(options):
    root = options.lab
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = root / "operation.json"
        cli = MockCLI(root, options.fault)
        if not path.exists():
            if any(item.name not in ("lock", "mock-calls.jsonl") for item in root.iterdir()):
                return "manual_review"
            return create(root, cli, options) if options.action == "create" else "missing"
        record = json.loads(path.read_text())
        if (
            not re.fullmatch("[0-9a-f]{32}", record["id"])
            or record["name"] != "probe-" + record["id"]
        ):
            return "manual_review"
        if options.scope != record["scope"]:
            return "scope_mismatch"
        if options.action == "create":
            return "blocked"
        return recover(root, cli, record, options.action == "stop")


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
