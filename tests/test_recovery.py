import sqlite3
import time
from pathlib import Path

import pytest
from gpusched_core.execution import LocalExecution
from gpusched_core.provider import SimulatedProvider
from gpusched_core.scheduler import Scheduler
from gpusched_core.store import Store
from gpusched_protocol import Submission

BUDGET = (5_000_000, 10_000_000)


class Crash(Exception):
    pass


class BrokenProvider(SimulatedProvider):
    failure = None

    def acquire(self, key, offering):
        handle = super().acquire(key, offering)
        if handle and self.failure:
            raise self.failure
        return handle

    def release(self, key, handle):
        super().release(key, handle)
        if self.failure:
            raise self.failure


class Simulation:
    def __init__(self, path):
        self.path = path
        self.now = 0
        self.start()

    def start(self):
        self.store = Store(self.path)
        self.store.boot(self.now)
        self.provider = BrokenProvider(self.path, {0})
        self.execution = LocalExecution(self.path)
        self.scheduler = Scheduler(
            self.store, self.provider, self.execution, BUDGET, lambda: self.now
        )

    def close(self):
        self.store.db.close()
        self.provider.db.close()

    def tick(self, n=1):
        for _ in range(n):
            self.scheduler.tick()

    def submit(self, **kwargs):
        spec = Submission(
            "from pathlib import Path\nwith Path('count').open('a') as f: f.write('1')",
            "test",
            artifacts=("count",),
            **kwargs,
        )
        return self.store.submit(spec, "test", self.now)

    def until(self, job, state):
        for _ in range(300):
            if self.store.show(job)["status"] == state:
                return
            self.tick()
            time.sleep(0.01)
        pytest.fail(str(self.store.show(job)))


@pytest.fixture
def sim(tmp_path):
    s = Simulation(tmp_path)
    yield s
    s.close()


def test_four_hours_fallback_and_crash(sim):
    job = sim.submit(profile="economy", max_cost_usd="5", min_vram="20GiB")
    sim.tick(3)
    assert sim.store.show(job)["attempt_id"] is None
    sim.now = 14_399_000
    sim.tick(3)
    assert sim.store.get(job)["due_ms"] == 14_400_000
    sim.now = 14_400_000
    sim.provider.failure = Crash
    with pytest.raises(Crash):
        sim.tick()
    assert sim.store.show(job)["usage"]["reserved_usd"] == "0.9"
    sim.close()
    sim.start()
    sim.until(job, "SUCCEEDED")
    view = sim.store.show(job)
    assert view["incident"] and view["cleanup_complete"]
    assert view["offering"] == "gcp-spot-a100"
    assert Path(view["artifacts"][0]["path"]).read_text() == "1"
    assert sim.provider.db.execute("SELECT released FROM leases").fetchall() == [(1,)]
    assert sim.store.db.execute("SELECT count(*) FROM usage").fetchone()[0] == 1
    assert view["usage"]["reserved_usd"] == "0"
    sim.store.prune(100_000_000)
    assert "UNCLEAN_RESTART" in [e["event"] for e in sim.store.journal(job)]


def test_unknown_then_cancel_late_success(sim):
    sim.provider.unavailable.clear()
    sim.provider.failure = TimeoutError
    job = sim.submit()
    sim.tick()
    assert sim.store.show(job)["requires_agent_action"]
    assert sim.store.balance(BUDGET) == (5_000_000, 9_000_000)
    sim.store.request(job, "CANCEL", sim.now)
    sim.provider.failure = None
    sim.tick(3)
    view = sim.store.show(job)
    assert view["status"] == "CANCELLED" and not view["attempt_id"]
    assert sim.provider.db.execute("SELECT released FROM leases").fetchall() == [(1,)]
    assert sim.store.balance(BUDGET) == BUDGET


def test_no_second_create_after_hold_and_resume(sim):
    sim.provider.unavailable.clear()
    sim.provider.failure = TimeoutError
    job = sim.submit()
    sim.tick()
    sim.store.request(job, "HOLD", sim.now)
    sim.store.request(job, "RUN", sim.now)
    sim.provider.failure = None
    sim.until(job, "SUCCEEDED")
    assert sim.provider.db.execute("SELECT count(*) FROM leases").fetchone()[0] == 1


def test_release_response_lost_and_collect_retried(sim, monkeypatch):
    sim.provider.unavailable.clear()
    job = sim.submit()
    sim.until(job, "FINALIZING")
    with monkeypatch.context() as m:

        def fail(*args):
            raise OSError

        m.setattr(sim.execution, "collect", fail)
        sim.tick()
        assert sim.store.show(job)["reason"] == "COLLECTION_FAILED"
    sim.now += 1000
    sim.provider.failure = TimeoutError
    sim.tick(2)
    view = sim.store.show(job)
    assert view["reason"] == "RELEASE_UNKNOWN"
    assert not view["cleanup_complete"] and view["usage"]["reserved_cu"] == "1"
    assert Path(view["artifacts"][0]["path"]).read_text() == "1"
    sim.now += 1000
    sim.provider.failure = None
    sim.tick(3)
    assert sim.store.show(job)["status"] == "SUCCEEDED"
    assert sim.store.db.execute("SELECT count(*) FROM usage").fetchone()[0] == 1


def test_lost_execution_stays_unknown(sim):
    sim.provider.unavailable.clear()
    job = sim.submit()
    sim.tick()
    key = sim.store.show(job)["attempt_id"]
    root = sim.execution.base / key
    root.mkdir(parents=True)
    (root / "started").touch()
    sim.tick()
    sim.now += 1_000_000
    sim.tick()
    assert sim.store.show(job)["reason"] == "EXECUTION_UNKNOWN"
    assert not (root / "work").exists()
    assert sim.store.balance(BUDGET) == (5_000_000, 9_000_000)


def test_db_rejects_duplicate_open_acquisition(sim):
    sim.provider.unavailable.clear()
    sim.submit()
    sim.tick()
    with pytest.raises(sqlite3.IntegrityError, match="acquisitions.job"):
        sim.store.db.execute("""INSERT INTO acquisitions
            SELECT 'second',job,offering,'UNKNOWN',NULL,usd,cu,usd_rate,cu_rate FROM acquisitions""")


def test_budget_gate_and_clean_trace_gc(sim):
    job = sim.submit(max_cu="0")
    sim.tick()
    assert sim.store.show(job)["reason"] == "BUDGET_LIMIT"
    assert not sim.provider.db.execute("SELECT * FROM leases").fetchall()
    assert sim.store.journal(job)
    sim.store.prune(86_400_000)
    assert not sim.store.journal(job)
    assert sim.store.show(job)["status"] == "FAILED"


def test_queue_timeout_survives_restart_and_excludes_hold(sim):
    job = sim.submit(max_queue_time=50)
    sim.tick(4)
    sim.now = 10_000
    sim.store.request(job, "HOLD", sim.now)
    sim.now += 60_000
    sim.tick()
    assert sim.store.show(job)["status"] == "HELD"
    sim.store.request(job, "RUN", sim.now)
    sim.close()
    sim.start()
    sim.now = 109_999
    sim.tick()
    assert sim.store.show(job)["status"] == "PENDING"
    sim.now += 1
    sim.tick()
    assert sim.store.show(job)["reason"] == "QUEUE_TIMEOUT"


def test_expired_unknown_is_released_without_start(sim):
    sim.provider.unavailable.clear()
    sim.provider.failure = TimeoutError
    job = sim.submit(max_queue_time=5)
    sim.tick()
    sim.now += 5000
    sim.provider.failure = None
    sim.tick(3)
    view = sim.store.show(job)
    assert view["reason"] == "QUEUE_TIMEOUT" and not view["attempt_id"]
    assert sim.provider.db.execute("SELECT released FROM leases").fetchall() == [(1,)]


def test_cancel_when_result_committed(sim):
    sim.provider.unavailable.clear()
    job = sim.submit()
    sim.until(job, "FINALIZING")
    sim.store.request(job, "CANCEL", sim.now)
    sim.tick(2)
    view = sim.store.show(job)
    assert view["status"] == "CANCELLED"
    assert view["execution"]["exit_code"] == 0 and len(view["artifacts"]) == 1
