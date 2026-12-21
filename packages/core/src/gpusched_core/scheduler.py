"""Single-writer reconciliation loop for the single-slot simulator."""

import json
import time
from uuid import uuid4

from gpusched_protocol import Submission

from .execution import LocalExecution
from .policy import CATALOG, cost_for, plan
from .provider import Provider
from .store import Store


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class Scheduler:
    def __init__(
        self,
        store: Store,
        provider: Provider,
        execution: LocalExecution,
        budget: tuple[int, int],
        clock=now_ms,
    ):
        self.store = store
        self.db = store.db
        self.provider = provider
        self.execution = execution
        self.budget = budget
        self.clock = clock

    def tick(self):
        """Advance at most one external action. Never hold a transaction over I/O."""
        self.execution.reap()
        now = self.clock()
        self.store.expire(now)
        acq = self.db.execute("SELECT * FROM acquisitions WHERE status!='CLOSED'").fetchone()
        if not acq:
            row = self.db.execute(
                """SELECT * FROM jobs WHERE state='QUEUED'
                AND desired='RUN' AND due_ms<=? ORDER BY due_ms,id LIMIT 1""",
                (now,),
            ).fetchone()
            if row:
                self._schedule(row, now)
            return
        row = self.store.get(acq["job"])
        if now < row["due_ms"]:
            return
        match acq["status"]:
            case "DISPATCHED" | "UNKNOWN":
                self._acquire(acq, now, recover=True)
            case "ALLOCATED":
                self._execute(row, acq, now)
            case "RELEASING":
                self._release(row, acq, now)

    def _schedule(self, row, now):
        job = row["id"]
        spec = Submission(**json.loads(row["spec"]))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            cooldown = dict(self.db.execute("SELECT offering,until_ms FROM cooldown"))
            decision = plan(
                spec, row["submitted_ms"], now, cooldown, self.store.balance(self.budget)
            )
            item = decision.selected
            if item is None:
                if decision.wake_at is None:
                    reason = (
                        "BUDGET_LIMIT"
                        if any("BUDGET" in r for r in decision.reasons.values())
                        else "NO_MATCH"
                    )
                    self.store.event(job, now, "REJECTED", excluded=decision.reasons)
                    self.store.finish(job, now, "FAILED", reason)
                else:
                    self.db.execute(
                        "UPDATE jobs SET due_ms=?,reason='WAITING' WHERE id=?",
                        (decision.wake_at, job),
                    )
                    self.store.event(
                        job, now, "WAITING", until=decision.wake_at, excluded=decision.reasons
                    )
                return
            key = uuid4().hex
            usd, cu = item.cost(spec.max_runtime * 1000)
            self.db.execute(
                """INSERT INTO acquisitions(id,job,offering,status,usd,cu,usd_rate,cu_rate)
                VALUES(?,?,?,'DISPATCHED',?,?,?,?)""",
                (key, job, item.name, usd, cu, item.usd_rate, item.cu_rate),
            )
            self.db.execute("UPDATE jobs SET reason='ACQUIRING' WHERE id=?", (job,))
            self.store.event(
                job, now, "DISPATCHED", operation=key, offering=item.name, excluded=decision.reasons
            )
        acq = self.db.execute("SELECT * FROM acquisitions WHERE id=?", (key,)).fetchone()
        self._acquire(acq, now, recover=False)

    def _uncertain(self, job, now, reason):
        if self.store.get(job)["reason"] != reason:
            self.store.event(job, now, reason, incident=True)
        self.db.execute(
            "UPDATE jobs SET intervention=1,due_ms=?,reason=? WHERE id=?", (now + 1000, reason, job)
        )

    def _acquire(self, acq, now, *, recover):
        job, key, name = acq["job"], acq["id"], acq["offering"]
        try:
            if recover:
                handle = self.provider.reconcile(key)
            else:
                item = next(o for o in CATALOG if o.name == name)
                handle = self.provider.acquire(key, item)
        except TimeoutError:
            with self.db:
                self.db.execute("UPDATE acquisitions SET status='UNKNOWN' WHERE id=?", (key,))
                self._uncertain(job, now, "ACQUISITION_UNKNOWN")
            return
        with self.db:
            row = self.store.get(job)
            desired = row["desired"]
            expired = (
                row["queue_deadline_ms"] is not None and row["queue_deadline_ms"] <= self.clock()
            )
            allocate = desired == "RUN" and not expired
            self.db.execute("UPDATE jobs SET intervention=0 WHERE id=?", (job,))
            if handle is None:
                self.db.execute("UPDATE acquisitions SET status='CLOSED' WHERE id=?", (key,))
                old = self.db.execute(
                    "SELECT failures FROM cooldown WHERE offering=?", (name,)
                ).fetchone()
                count = old[0] + 1 if old else 1
                until = now + min(120, 30 * 2 ** min(count - 1, 2)) * 1000
                self.db.execute(
                    "INSERT OR REPLACE INTO cooldown VALUES(?,?,?)", (name, until, count)
                )
                self.store.event(job, now, "UNAVAILABLE", offering=name, until=until)
                self.db.execute(
                    "UPDATE jobs SET due_ms=?,reason='UNAVAILABLE' WHERE id=?", (now, job)
                )
                if desired == "CANCEL":
                    self.store.finish(job, now, "CANCELLED", "CANCELLED")
                return
            self.db.execute("DELETE FROM cooldown WHERE offering=?", (name,))
            self.db.execute(
                "UPDATE acquisitions SET handle=?,status=? WHERE id=?",
                (handle, "ALLOCATED" if allocate else "RELEASING", key),
            )
            self.store.event(
                job, now, "ACQUIRED", handle=handle, recovered=recover, incident=recover
            )
            if not allocate:
                self.db.execute("UPDATE jobs SET reason='RELEASING' WHERE id=?", (job,))
                return
            attempt = uuid4().hex
            self.db.execute(
                "INSERT INTO attempts(id,job,acquisition,state) VALUES(?,?,?,'PREPARING')",
                (attempt, job, key),
            )
            self.db.execute("UPDATE jobs SET state='ACTIVE',reason='PREPARING' WHERE id=?", (job,))
            self.store.event(job, now, "ALLOCATED", attempt=attempt)

    def _execute(self, row, acq, now):
        job = row["id"]
        attempt = self.db.execute(
            "SELECT * FROM attempts WHERE acquisition=?", (acq["id"],)
        ).fetchone()
        spec = Submission(**json.loads(row["spec"]))
        key = attempt["id"]
        if attempt["state"] == "FINALIZING":
            self._collect(job, attempt, spec, now)
            return
        state, result = self.execution.observe(key, spec, row["desired"] == "CANCEL")
        if state == attempt["state"] and state != "UNKNOWN":
            return
        with self.db:
            self.db.execute(
                "UPDATE attempts SET state=?,result=? WHERE id=?",
                (state, json.dumps(result) if result else None, key),
            )
            if state == "UNKNOWN":
                self._uncertain(job, now, "EXECUTION_UNKNOWN")
                return
            self.db.execute(
                "UPDATE jobs SET state=?,reason=?,intervention=0 WHERE id=?",
                ("FINALIZING" if result else "ACTIVE", state, job),
            )
            self.store.event(job, now, state, attempt=key, result=result)

    def _collect(self, job, attempt, spec, now):
        result = json.loads(attempt["result"])
        reason = result["reason"]
        artifacts = []
        if reason == "SUCCESS":
            try:
                artifacts = self.execution.collect(attempt["id"], spec.artifacts)
            except ValueError:
                reason = "ARTIFACT_ERROR"
            except OSError:
                with self.db:
                    self.db.execute(
                        "UPDATE attempts SET collection_failures=collection_failures+1 WHERE id=?",
                        (attempt["id"],),
                    )
                    self.store.event(job, now, "COLLECTION_FAILED", incident=True)
                    if attempt["collection_failures"] < 2:
                        self.db.execute(
                            "UPDATE jobs SET due_ms=?,reason='COLLECTION_FAILED' WHERE id=?",
                            (now + 1000, job),
                        )
                        return
                reason = "ARTIFACT_ERROR"
        with self.db:
            self.db.execute(
                "UPDATE attempts SET artifacts=? WHERE id=?", (json.dumps(artifacts), attempt["id"])
            )
            self.db.execute(
                "UPDATE acquisitions SET status='RELEASING' WHERE id=?", (attempt["acquisition"],)
            )
            self.db.execute("UPDATE jobs SET reason=?,intervention=0 WHERE id=?", (reason, job))
            self.store.event(job, now, "RELEASING", outcome=reason)

    def _release(self, row, acq, now):
        job, key = row["id"], acq["id"]
        try:
            self.provider.release(key, acq["handle"])
        except TimeoutError:
            with self.db:
                self._uncertain(job, now, "RELEASE_UNKNOWN")
            return
        with self.db:
            self.db.execute("UPDATE acquisitions SET status='CLOSED' WHERE id=?", (key,))
            self.store.event(job, now, "RELEASED", operation=key)
            attempt = self.db.execute(
                "SELECT * FROM attempts WHERE acquisition=?", (key,)
            ).fetchone()
            if attempt is None:
                if row["desired"] == "CANCEL":
                    self.store.finish(job, now, "CANCELLED", "CANCELLED")
                else:
                    self.db.execute(
                        "UPDATE jobs SET reason='RELEASED',intervention=0 WHERE id=?", (job,)
                    )
                return
            spec = Submission(**json.loads(row["spec"]))
            result = json.loads(attempt["result"])
            # The simulator bills only script time, capped at the requested runtime.
            duration = min(spec.max_runtime * 1000, result["elapsed_ms"])
            usd, cu = cost_for(acq["usd_rate"], acq["cu_rate"], duration)
            self.db.execute("INSERT INTO usage VALUES(?,?,?)", (key, usd, cu))
            self.db.execute("UPDATE attempts SET state='FINISHED' WHERE id=?", (attempt["id"],))
            reason = result["reason"]
            if reason == "SUCCESS" and len(json.loads(attempt["artifacts"])) < len(spec.artifacts):
                reason = "ARTIFACT_ERROR"
            if row["desired"] == "CANCEL":
                self.store.finish(job, now, "CANCELLED", "CANCELLED")
            else:
                self.store.finish(
                    job, now, "SUCCEEDED" if reason == "SUCCESS" else "FAILED", reason
                )
