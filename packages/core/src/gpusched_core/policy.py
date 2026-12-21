"""Pure placement decisions. All clocks use UTC epoch milliseconds."""

from dataclasses import dataclass
from importlib.resources import files

import yaml
from gpusched_protocol import Submission, micros, vram_bytes


@dataclass(frozen=True)
class Offering:
    name: str
    level: int
    gpu: str
    usable_mib: int
    speed: int
    usd_rate: int
    cu_rate: int

    def cost(self, elapsed_ms: int) -> tuple[int, int]:
        return cost_for(self.usd_rate, self.cu_rate, elapsed_ms)


def cost_for(usd_rate: int, cu_rate: int, elapsed_ms: int) -> tuple[int, int]:
    def charge(rate):
        return (elapsed_ms * rate + 3_599_999) // 3_600_000

    return charge(usd_rate), charge(cu_rate)


@dataclass(frozen=True)
class Decision:
    selected: Offering | None
    wake_at: int | None
    reasons: dict[str, str]


_catalog = yaml.safe_load(files(__package__).joinpath("catalog.yaml").read_text())
CATALOG = tuple(Offering(*row) for row in _catalog["offerings"])
PROFILES = _catalog["profiles"]


def plan(
    job: Submission,
    submitted: int,
    now: int,
    cooldown: dict[str, int],
    remaining: tuple[int, int],
    catalog=CATALOG,
) -> Decision:
    """Hard filters first. Prefer included compute then lowest expected total cost."""
    offsets = PROFILES[job.profile]
    blocked = {}
    due = []
    ranked = []
    for item in catalog:
        offset = offsets[item.level]
        if offset is None or item.level > job.max_level:
            blocked[item.name] = "POLICY"
        elif item.usable_mib * 2**20 < vram_bytes(job.min_vram):
            blocked[item.name] = "VRAM"
        elif (ready := max(submitted + offset * 1000, cooldown.get(item.name, 0))) > now:
            due.append(ready)
            blocked[item.name] = "LOCKED" if submitted + offset * 1000 > now else "COOLDOWN"
        else:
            usd, cu = item.cost(job.max_runtime * 1000)
            if usd > micros(job.max_cost_usd) or cu > micros(job.max_cu):
                blocked[item.name] = "JOB_BUDGET"
            elif usd > remaining[0] or cu > remaining[1]:
                blocked[item.name] = "GLOBAL_BUDGET"
            else:
                expected_ms = (job.estimated_seconds * 1000 + item.speed - 1) // item.speed
                ranked.append((item.cost(expected_ms), expected_ms, item.name, item))
    selected = min(ranked)[-1] if ranked else None
    return Decision(selected, min(due, default=None), blocked)
