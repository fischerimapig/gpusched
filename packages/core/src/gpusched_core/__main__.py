"""Local, single-user gpuschedd service."""

import argparse
import asyncio
import fcntl
import json
import os
import signal
from importlib.util import find_spec
from pathlib import Path

from gpusched_protocol import MAX_FRAME, TERMINAL, VERSION, Submission, home_dir, micros

from .execution import LocalExecution
from .provider import SimulatedProvider
from .scheduler import Scheduler, now_ms
from .store import Store


class Service:
    def __init__(self, scheduler: Scheduler):
        self.scheduler = scheduler
        self.store = scheduler.store
        self.changed = asyncio.Event()

    def notify(self):
        self.changed.set()
        self.changed = asyncio.Event()

    async def request(self, msg, reader):
        if msg["version"] != VERSION:
            raise ValueError("PROTOCOL_MISMATCH")
        op = msg["op"]
        if op == "submit":
            job = self.store.submit(Submission(**msg["spec"]), msg["key"], now_ms())
            self.notify()
            return self.store.show(job)
        if op == "queue":
            rows = self.store.db.execute(
                "SELECT id FROM jobs WHERE ended_ms IS NULL ORDER BY id LIMIT 500"
            )
            return [self.store.show(r[0]) for r in rows.fetchall()]
        job = msg["job_id"]
        if type(job) is not int or not 0 < job < 2**63:
            raise ValueError("invalid job id")
        if op in ("hold", "release", "cancel"):
            self.store.request(
                job, {"hold": "HOLD", "release": "RUN", "cancel": "CANCEL"}[op], now_ms()
            )
            self.notify()
        elif op == "journal":
            return self.store.journal(job)
        elif op == "wait":
            disconnected = asyncio.create_task(reader.read(1))
            try:
                while True:
                    view = self.store.show(job)
                    if view["status"] in TERMINAL or view["requires_agent_action"]:
                        return view
                    # No await between reading the snapshot and capturing the wakeup.
                    wake = asyncio.create_task(self.changed.wait())
                    try:
                        await asyncio.wait(
                            [wake, disconnected], return_when=asyncio.FIRST_COMPLETED
                        )
                        if disconnected.done():
                            return None
                    finally:
                        wake.cancel()
            finally:
                disconnected.cancel()
        elif op not in ("show", "logs", "artifacts"):
            raise ValueError("UNKNOWN_OPERATION")
        view = self.store.show(job)
        if op == "logs":
            key = view["attempt_id"]
            return {"job_id": job, "logs": self.scheduler.execution.logs(key) if key else ""}
        if op == "artifacts":
            return view["artifacts"]
        return view

    async def handle(self, reader, writer):
        try:
            try:
                line = await asyncio.wait_for(reader.readline(), 10)
                payload = await self.request(json.loads(line), reader)
                response = {"result": payload}
            except (ValueError, TypeError, KeyError, TimeoutError) as err:
                response = {"error": str(err) if type(err) is ValueError else "INVALID_REQUEST"}
            data = json.dumps(response).encode()
            if len(data) >= MAX_FRAME:
                data = b'{"error":"RESPONSE_TOO_LARGE"}'
            writer.write(data + b"\n")
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()


async def serve(home: Path, budget, unavailable):
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    store = Store(home)
    provider = SimulatedProvider(home, unavailable)
    service = Service(Scheduler(store, provider, LocalExecution(home), budget))
    sock = home / "daemon.sock"
    sock.unlink(missing_ok=True)
    store.boot(now_ms())
    try:
        server = await asyncio.start_unix_server(service.handle, sock, limit=MAX_FRAME)
        print(f"gpuschedd: local simulation only, listening on {sock}", flush=True)
        next_gc = 0
        async with server:
            while not stop.is_set():
                before = store.db.total_changes
                service.scheduler.tick()
                if store.db.total_changes != before:
                    service.notify()
                if loop.time() >= next_gc:
                    store.prune(now_ms())
                    next_gc = loop.time() + 600
                await asyncio.sleep(0.1)
        store.clean_shutdown()
    finally:
        sock.unlink(missing_ok=True)
        provider.db.close()
        store.db.close()


def main():
    parser = argparse.ArgumentParser(
        description="Local GPU scheduler simulator (trusted scripts only)"
    )
    parser.add_argument("--budget-usd", type=micros, default="0")
    parser.add_argument("--budget-cu", type=micros, default="100")
    parser.add_argument(
        "--unavailable",
        type=int,
        choices=range(4),
        action="append",
        default=[],
        help="simulate a capacity miss for a level (repeatable)",
    )
    args = parser.parse_args()
    if find_spec("gpusched_runner") is None:
        parser.error("local simulation requires gpusched-runner in this environment")
    os.umask(0o077)
    home = home_dir()
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = home.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        parser.error("GPUSCHED_HOME must be private and owned by the current user (0700)")
    with (home / "daemon.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_NB | fcntl.LOCK_EX)
        except BlockingIOError:
            parser.error("another daemon owns this home")
        asyncio.run(serve(home, (args.budget_usd, args.budget_cu), set(args.unavailable)))


if __name__ == "__main__":
    main()
