"""Durable client operations. The daemon serializes writes on one connection."""

import json
import sqlite3
from importlib.resources import files
from pathlib import Path

from gpusched_protocol import TERMINAL, Submission, units


class Store:
    def __init__(self, home: Path):
        self.db = sqlite3.connect(home / "scheduler.db")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self.db.executescript(files(__package__).joinpath("001.sql").read_text())
        elif version != 1:
            raise ValueError(f"unsupported DB version {version}")

    def boot(self, now):
        with self.db:
            if self.db.execute("SELECT dirty FROM daemon").fetchone()[0]:
                for row in self.db.execute("SELECT id FROM jobs WHERE ended_ms IS NULL").fetchall():
                    self.event(row["id"], now, "UNCLEAN_RESTART", incident=True)
            self.db.execute("UPDATE daemon SET dirty=1")

    def clean_shutdown(self):
        with self.db:
            self.db.execute("UPDATE daemon SET dirty=0")

    def event(self, job, now, event, *, incident=False, **detail):
        seq = self.db.execute(
            "INSERT INTO events(job,at_ms,event) VALUES(?,?,?)", (job, now, event)
        ).lastrowid
        self.db.execute("INSERT INTO journal VALUES(?,?)", (seq, json.dumps(detail)))
        if incident:
            self.db.execute("UPDATE jobs SET incident=1 WHERE id=?", (job,))

    def prune(self, now):
        with self.db:
            self.db.execute(
                """DELETE FROM journal WHERE sequence IN (
                SELECT sequence FROM events JOIN jobs ON jobs.id=events.job
                WHERE jobs.ended_ms<=? AND jobs.incident=0)""",
                (now - 86400000,),
            )

    def journal(self, job):
        self.get(job)
        entries = self.db.execute(
            """SELECT sequence,at_ms,event,detail FROM events
            JOIN journal USING(sequence) WHERE job=? ORDER BY sequence DESC LIMIT 100""",
            (job,),
        )
        return [dict(r, detail=json.loads(r["detail"])) for r in reversed(entries.fetchall())]

    def get(self, job):
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        if row is None:
            raise ValueError("JOB_NOT_FOUND")
        return row

    def submit(self, spec: Submission, key: str, now: int) -> int:
        if not isinstance(key, str) or not 1 <= len(key) <= 128:
            raise ValueError("invalid idempotency key")
        data = spec.encode()
        with self.db:
            row = self.db.execute("SELECT id,spec FROM jobs WHERE dedup_key=?", (key,)).fetchone()
            if row:
                if row["spec"] != data:
                    raise ValueError("IDEMPOTENCY_CONFLICT")
                return row["id"]
            deadline = now + spec.max_queue_time * 1000 if spec.max_queue_time else None
            job = self.db.execute(
                """INSERT INTO jobs(dedup_key,spec,submitted_ms,due_ms,queue_deadline_ms,state)
                VALUES(?,?,?,?,?,'QUEUED')""",
                (key, data, now, now, deadline),
            ).lastrowid
            self.event(job, now, "SUBMITTED")
            return job

    def request(self, job, desired, now):
        with self.db:
            row = self.get(job)
            if row["state"] in TERMINAL or row["desired"] == desired:
                return
            if desired != "CANCEL" and (row["state"] != "QUEUED" or row["desired"] == "CANCEL"):
                raise ValueError("JOB_NOT_HOLDABLE")
            held = now if desired == "HOLD" else None
            paused = max(0, now - row["held_at_ms"]) if row["held_at_ms"] is not None else 0
            self.db.execute(
                """UPDATE jobs SET desired=?,due_ms=?,held_at_ms=?,
                queue_deadline_ms=queue_deadline_ms+? WHERE id=?""",
                (desired, now, held, paused, job),
            )
            self.event(job, now, desired)
            if (
                desired == "CANCEL"
                and not self.db.execute(
                    "SELECT 1 FROM acquisitions WHERE job=? AND status!='CLOSED'", (job,)
                ).fetchone()
            ):
                self.finish(job, now, "CANCELLED", "CANCELLED")

    def expire(self, now):
        # Keep unresolved requests in reconciliation even when the waiting period ends.
        expired = self.db.execute(
            """SELECT id FROM jobs WHERE state='QUEUED' AND desired='RUN'
            AND queue_deadline_ms<=? AND NOT EXISTS
            (SELECT 1 FROM acquisitions WHERE job=jobs.id AND status!='CLOSED')""",
            (now,),
        ).fetchall()
        with self.db:
            for row in expired:
                self.finish(row["id"], now, "FAILED", "QUEUE_TIMEOUT")

    def finish(self, job, now, state, reason):
        self.db.execute(
            "UPDATE jobs SET state=?,reason=?,ended_ms=?,intervention=0 WHERE id=?",
            (state, reason, now, job),
        )
        self.event(job, now, state, reason=reason)

    def balance(self, budget):
        spent = self.db.execute(
            "SELECT coalesce(sum(usd),0),coalesce(sum(cu),0) FROM usage"
        ).fetchone()
        held = self.db.execute("""SELECT coalesce(sum(usd),0),coalesce(sum(cu),0)
            FROM acquisitions WHERE status!='CLOSED'""").fetchone()
        return tuple(budget[i] - spent[i] - held[i] for i in (0, 1))

    def show(self, job):
        row = self.get(job)
        spec = json.loads(row["spec"])
        acq = self.db.execute(
            """SELECT * FROM acquisitions WHERE job=? ORDER BY rowid DESC LIMIT 1""", (job,)
        ).fetchone()
        attempt = self.db.execute(
            "SELECT * FROM attempts WHERE job=? ORDER BY rowid DESC LIMIT 1", (job,)
        ).fetchone()
        seq = self.db.execute("SELECT max(sequence) FROM events WHERE job=?", (job,)).fetchone()[0]
        spent = self.db.execute(
            """SELECT coalesce(sum(u.usd),0), coalesce(sum(u.cu),0)
            FROM usage u JOIN acquisitions a ON u.acquisition=a.id WHERE a.job=?""",
            (job,),
        ).fetchone()
        status = row["state"]
        if status not in TERMINAL:
            if row["intervention"]:
                status = "ACTION_REQUIRED"
            elif row["desired"] == "CANCEL":
                status = "CANCELLING"
            elif row["desired"] == "HOLD":
                status = "HELD"
            elif status == "ACTIVE":
                status = attempt["state"]
            elif status == "QUEUED":
                status = "ACQUIRING" if acq and acq["status"] != "CLOSED" else "PENDING"
        held = acq and acq["status"] != "CLOSED"
        return dict(
            job_id=job,
            name=spec["name"],
            status=status,
            reason=row["reason"],
            simulated=True,
            profile=spec["profile"],
            event_sequence=seq,
            submitted_ms=row["submitted_ms"],
            queue_deadline_ms=row["queue_deadline_ms"] if row["desired"] != "HOLD" else None,
            next_evaluation_ms=row["due_ms"] if status == "PENDING" else None,
            ended_ms=row["ended_ms"],
            requires_agent_action=bool(row["intervention"]),
            incident=bool(row["incident"]),
            offering=acq["offering"] if acq else None,
            resource=acq["handle"] if acq else None,
            attempt_id=attempt["id"] if attempt else None,
            execution=json.loads(attempt["result"]) if attempt and attempt["result"] else None,
            artifacts=json.loads(attempt["artifacts"]) if attempt and attempt["artifacts"] else [],
            cleanup_complete=not held,
            usage={
                "spent_usd": units(spent[0]),
                "spent_cu": units(spent[1]),
                "reserved_usd": units(acq["usd"] if held else 0),
                "reserved_cu": units(acq["cu"] if held else 0),
            },
        )
