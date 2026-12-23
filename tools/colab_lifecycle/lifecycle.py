"""Shared operation journal and single-dispatch lifecycle."""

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
from typing import NamedTuple

from tools.colab_probe import SESSION, classify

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


class Session(NamedTuple):
    name: str
    endpoint: str
    hardware: str
    shape: str
    variant: str


class RejectedBeforeSend(Exception):
    """Only raised by the final guard before launching new or stop."""


def reject(root, record, field):
    record[field] = "rejected_before_send"
    record.setdefault("rejections", []).append(
        dict(at=time.time(), operation=record["id"], field=field)
    )
    save(root, record)
    return record[field]


def listing(cli, root):
    result = isolated(cli, root, "sessions")
    status = classify("sessions", result).status
    rows = []
    if status == "reported_nonempty":
        for line in result.stdout.splitlines():
            rows.append(Session(*SESSION.fullmatch(line).groups()))
    return status, rows


def candidate(config, name, gpu=None):
    try:
        data = json.loads(config.read_text())
    except (FileNotFoundError, ValueError):
        return None
    if not isinstance(data, dict) or list(data) != [name]:
        return None
    entry = data[name]
    if not isinstance(entry, dict) or entry.get("name") != name:
        return None
    if gpu and (
        entry.get("accelerator") != gpu
        or entry.get("variant") != "GPU"
        or entry.get("machine_shape") != "STANDARD"
    ):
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


def create(root, cli, options, approval=None, rejections=None):
    if approval is None and not permitted(options, time.time()):
        return "denied"
    status, rows = listing(cli, root)
    # 0.8.1 can report an empty list after an authentication failure.
    listed_at = time.time()
    if approval is not None:
        if not approval.matches_panel(status, rows):
            return "preflight_failed"
    elif status != "reported_nonempty":
        return "preflight_failed"
    op = uuid.uuid4().hex
    name = "probe-" + op
    before = [(row.name, row.endpoint) for row in rows]
    if any(name in row for row in before):
        return "collision"
    record = dict(
        id=op,
        scope=options.scope,
        name=name,
        gpu=approval.gpu if approval else "T4",
        mode="supervised" if approval else "mock",
        listed_at=listed_at,
        started=time.time(),
        deadline=options.deadline,
        reserve=options.reserve,
        cu=options.cu,
        before=before,
        rejections=rejections or [],
        observations=[],
        creation="dispatched",
        endpoint=None,
        stop="not_sent",
        termination="unconfirmed",
        billing="unknown",
    )
    if approval:
        record.update(approval.evidence())
    config = root / op / "sessions.json"
    config.parent.mkdir(mode=0o700)
    save(root, record)
    if approval is None and not permitted(options, time.time()):
        record["creation"] = "expired_before_send"
        save(root, record)
        return "denied"
    try:
        result = invoke(cli, config, "new", "--session", name, "--gpu", record["gpu"])
        expected = f"[colab] Creating session '{name}'...\n[colab] Session READY.\n"
        endpoint = candidate(config, name, approval.gpu if approval else None)
        if (
            result.returncode == 0
            and not result.stderr
            and result.stdout == expected
            and endpoint
            and endpoint != name
            and all(endpoint not in row for row in before)
        ):
            record.update(creation="acknowledged", endpoint=endpoint)
        else:
            record["creation"] = "unknown"
    except RejectedBeforeSend:
        return reject(root, record, "creation")
    except (TimeoutExpired, OSError):
        record["creation"] = "unknown"
    save(root, record)
    return record["creation"]


UNSENT = {"not_sent", "rejected_before_send"}


def lost_continuity(record):
    # Replay persisted observations, including those from earlier probe versions.
    seen = False
    for observation in record["observations"]:
        if observation["stop"] not in UNSENT:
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


def recover(root, cli, record, request_stop, approval=None):
    name, endpoint = record["name"], record["endpoint"]
    config = root / record["id"] / "sessions.json"
    witness = candidate(config, name, approval.gpu if approval else None)
    try:
        status, rows = listing(cli, root)
    except (TimeoutExpired, OSError):
        status, rows = "failed", []
    record.update(
        last_listing=status,
        candidate=witness,
        observed=time.time(),
        candidate_matches=sum(row.endpoint == witness for row in rows)
        if witness and status == "reported_nonempty"
        else None,
    )
    matching = [row for row in rows if endpoint in row[:2] or name in row[:2]]
    expected = Session("?", endpoint, record["gpu"], "Standard", "GPU")
    consistent = matching == [expected]
    # Only for operator investigation. Never promote a list difference to ownership.
    unverified = None
    if endpoint is None and status == "reported_nonempty":
        before = {ep for _, ep in record["before"]}
        unverified = sorted({row.endpoint for row in rows} - before)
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
        witness != endpoint or (matching and not consistent) or lost_continuity(record)
    ):
        record["identity_conflict"] = True
    owned = (
        record["creation"] == "acknowledged"
        and not record.get("identity_conflict")
        and endpoint is not None
        and endpoint == witness
        and consistent
        and record["stop"] in UNSENT
    )
    save(root, record)
    if not owned:
        return "manual_review"
    if not request_stop:
        return "matched"
    if approval and (not approval.confirm_stop(record) or not fresh_approval(record, approval)):
        return "manual_review"
    record["stop"] = "dispatched"
    record["stop_started"] = time.time()
    if approval:
        record["stop_checked_at"] = approval.data["checked_at"]
    save(root, record)
    try:
        result = isolated(cli, root, "stop", "--session", endpoint)
        expected = f"[colab] Stopping session '{endpoint}'...\n[colab] Session terminated.\n"
        ok = result.returncode == 0 and not result.stderr and result.stdout == expected
        record["stop"] = "acknowledged" if ok else "unknown"
    except RejectedBeforeSend:
        return reject(root, record, "stop")
    except (TimeoutExpired, OSError):
        record["stop"] = "unknown"
    save(root, record)
    return "manual_review"


def fresh_approval(record, approval):
    history = record.get("rejections", [])
    return not history or approval.data["checked_at"] > history[-1]["at"]


def run(options):
    root = options.lab
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return transact(root, MockCLI(root, options.fault), options)


def transact(root, cli, options, *, supervised=False):
    approval = options if supervised else None
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = root / "operation.json"
        if not path.exists():
            if any(item.name not in ("lock", "mock-calls.jsonl") for item in root.iterdir()):
                return "manual_review"
            if options.action != "create":
                return "missing"
            if approval and not approval.preflight(cli, root):
                return "denied"
            return create(root, cli, options, approval)
        record = json.loads(path.read_text())
        if (
            not re.fullmatch("[0-9a-f]{32}", record["id"])
            or record["name"] != "probe-" + record["id"]
        ):
            return "manual_review"
        if record.get("mode", "mock") != ("supervised" if approval else "mock"):
            return "mode_mismatch"
        if options.scope != record["scope"]:
            return "scope_mismatch"
        if options.action == "create":
            if (
                not approval
                or record["creation"] != "rejected_before_send"
                or not fresh_approval(record, approval)
            ):
                return "blocked"
            if not approval.preflight(cli, root):
                return "denied"
            return create(root, cli, options, approval, record["rejections"])
        if approval and not cli.check_identity():
            return "denied"
        return recover(root, cli, record, options.action == "stop", approval)
