from dataclasses import replace

import pytest
from gpusched_core.policy import plan
from gpusched_protocol import Submission, micros, vram_bytes

JOB = Submission("print(1)", "train.py", profile="economy", min_vram="20GiB", max_cost_usd="5")
BUDGET = (5_000_000, 10_000_000)
FOUR_HOURS = 14_400_000


def test_unlock_beats_cooldown():
    unavailable = {"colab-l4": FOUR_HOURS + 60_000, "colab-a100": FOUR_HOURS + 60_000}
    early = plan(JOB, 0, FOUR_HOURS - 1, unavailable, BUDGET)
    assert not early.selected and early.wake_at == FOUR_HOURS
    # A higher hourly rate still wins on total estimated cost.
    assert plan(JOB, 0, FOUR_HOURS, unavailable, BUDGET).selected.name == "gcp-spot-a100"
    for spec in (
        replace(JOB, profile="colab_only"),
        replace(JOB, max_level=0),
        replace(JOB, max_cost_usd="0"),
    ):
        assert not plan(spec, 0, FOUR_HOURS, unavailable, BUDGET).selected
    assert not plan(JOB, 0, FOUR_HOURS, unavailable, (0, 10_000_000)).selected


def test_minimum_vram_and_cost():
    assert vram_bytes("24GiB") == 24576 * 2**20
    assert vram_bytes("24GB") == 24_000_000_000
    choice = plan(replace(JOB, min_vram="24GiB"), 0, 0, {}, BUDGET)
    assert choice.selected.gpu == "A100"
    assert choice.reasons["colab-l4"] == "VRAM"
    assert choice.selected.cost(1) == (0, 2)
    assert micros("1.000001") == 1_000_001


@pytest.mark.parametrize(
    "bad",
    [
        {"gpu_count": 2},
        {"min_vram": "24"},
        {"max_cost_usd": "-1"},
        {"max_cu": "inf"},
        {"max_level": True},
        {"max_runtime": 0},
        {"artifacts": ["../secret"]},
        {"artifacts": ["/etc/hosts"]},
    ],
)
def test_invalid_submission(bad):
    with pytest.raises(ValueError):
        replace(JOB, **bad)
