"""Versioned wire contract shared by the client, daemon and runner."""

import json
import os
import re
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

VERSION = 1
MAX_FRAME = 4 << 20
MAX_SOURCE = 512 << 10
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
PROFILES = ("colab_only", "economy", "urgent")


def home_dir() -> Path:
    return Path(os.environ.get("GPUSCHED_HOME", "~/.gpusched")).expanduser().resolve()


def micros(value: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?", value):
        raise ValueError("expected a non-negative decimal with up to six fractional digits")
    return int(Decimal(value) * 1_000_000)


def units(amount: int) -> str:
    return format(Decimal(amount) / 1_000_000, "f")


def vram_bytes(value: str) -> int:
    match = re.fullmatch(r"([0-9]{1,5})(GiB|MiB|GB|MB)", value)
    if not match:
        raise ValueError("min-vram must include a unit, e.g. 20GiB")
    return int(match[1]) * {"GiB": 2**30, "MiB": 2**20, "GB": 10**9, "MB": 10**6}[match[2]]


@dataclass(frozen=True)
class Submission:
    source: str
    name: str
    args: tuple[str, ...] = ()
    artifacts: tuple[str, ...] = ()
    profile: str = "colab_only"
    max_level: int = 3
    max_cost_usd: str = "0"
    max_cu: str = "10"
    max_queue_time: int | None = None
    max_runtime: int = 3600
    estimated_seconds: int = 600
    gpu_count: int = 1
    min_vram: str = "0GiB"

    def __post_init__(self):
        if not isinstance(self.source, str) or len(self.source.encode()) > MAX_SOURCE:
            raise ValueError("expected a UTF-8 script up to 512 KiB")
        if not isinstance(self.name, str) or not 1 <= len(self.name) <= 128:
            raise ValueError("invalid job name")
        if self.profile not in PROFILES:
            raise ValueError("invalid profile")
        for val, lo, hi in [
            (self.max_level, 0, 3),
            (self.max_runtime, 1, 604800),
            (self.estimated_seconds, 1, 604800),
            (self.gpu_count, 1, 1),
        ]:
            if type(val) is not int or not lo <= val <= hi:
                raise ValueError(f"expected an integer in [{lo}, {hi}]")
        if self.max_queue_time is not None and (
            type(self.max_queue_time) is not int or not 1 <= self.max_queue_time <= 31_536_000
        ):
            raise ValueError("max_queue_time must be between 1 and 31536000 seconds")
        micros(self.max_cost_usd)
        micros(self.max_cu)
        if not isinstance(self.min_vram, str):
            raise ValueError("invalid VRAM")
        vram_bytes(self.min_vram)
        for seq in (self.args, self.artifacts):
            if (
                not isinstance(seq, (tuple, list))
                or len(seq) > 128
                or not all(
                    isinstance(x, str) and "\0" not in x and len(x.encode()) <= 4096 for x in seq
                )
            ):
                raise ValueError("invalid argument list")
        object.__setattr__(self, "args", tuple(self.args))
        object.__setattr__(self, "artifacts", tuple(self.artifacts))
        for name in self.artifacts:
            if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", name) or name == "job.py":
                raise ValueError("artifacts must be simple file names, e.g. weights.bin")
        if len(set(self.artifacts)) != len(self.artifacts):
            raise ValueError("duplicate artifact")

    def encode(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, ensure_ascii=False)
