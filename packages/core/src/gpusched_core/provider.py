"""A separate SQLite file models provider state that survives a scheduler crash."""

import sqlite3
from pathlib import Path
from typing import Protocol

from .policy import Offering


class Provider(Protocol):
    def acquire(self, key: str, offering: Offering) -> str | None:
        """Return the resource ID, None for definitive unavailability, or raise TimeoutError."""
        ...

    def reconcile(self, key: str) -> str | None:
        """Return the same handle, None for definitive absence, or raise TimeoutError."""
        ...

    def release(self, key: str, handle: str) -> None:
        """Verify ownership and release idempotently. Raise TimeoutError if uncertain."""
        ...


class SimulatedProvider:
    def __init__(self, home: Path, unavailable: set[int]):
        self.unavailable = unavailable
        self.db = sqlite3.connect(home / "simulator.db")
        self.db.execute("""CREATE TABLE IF NOT EXISTS leases(
            operation TEXT PRIMARY KEY, handle TEXT UNIQUE NOT NULL,
            offering TEXT NOT NULL, released INTEGER NOT NULL DEFAULT 0) STRICT""")

    def acquire(self, key, offering):
        if offering.level in self.unavailable:
            return None
        handle = f"sim-{key}"
        with self.db:
            self.db.execute(
                "INSERT INTO leases(operation,handle,offering) VALUES(?,?,?)",
                (key, handle, offering.name),
            )
        return handle

    def reconcile(self, key):
        # Local synchronous commits have no delayed visibility after process death.
        row = self.db.execute(
            "SELECT handle FROM leases WHERE operation=? AND released=0", (key,)
        ).fetchone()
        return row[0] if row else None

    def release(self, key, handle):
        with self.db:
            result = self.db.execute(
                "UPDATE leases SET released=1 WHERE operation=? AND handle=?", (key, handle)
            )
            if result.rowcount != 1:
                raise TimeoutError("ownership not confirmed")
