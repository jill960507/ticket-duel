"""Checks that bench/run.py refuses wrong rounds, takes the middle value, and measures child processes too."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "bench"))
import run  # noqa: E402

GOOD = {
    "requests_per_second": 5000.0, "p50_ms": 10.0, "p99_ms": 50.0, "peak_memory_mb": 200.0,
    "ok": 100, "sold_out": 9900, "other": 0, "redis_remaining": 0, "database_orders": 100, "duplicate_orders": 0,
}


def test_a_correct_round_has_no_problems():
    assert run.problems(GOOD) == []


@pytest.mark.parametrize("wrong", [
    {"ok": 101, "sold_out": 9899}, {"sold_out": 9899, "other": 1}, {"redis_remaining": 1}, {"redis_remaining": None},
    {"database_orders": 101}, {"duplicate_orders": 1},
])
def test_a_wrong_round_is_reported(wrong):
    round_ = {**GOOD, **wrong}
    assert len(run.problems(round_)) == len(wrong)
    text = run.table({"backend": "django", "rounds": [GOOD, round_], "median": None})
    assert "第 2 輪不正確" in text and "第 1 輪不正確" not in text and "中間值" not in text


def test_each_metric_has_its_own_middle_value():
    rounds = [{**GOOD, "p50_ms": p50, "p99_ms": p99} for p50, p99 in [(1.0, 90.0), (2.0, 70.0), (30.0, 80.0)]]
    middle = run.middle(rounds)
    assert (middle["p50_ms"], middle["p99_ms"]) == (2.0, 80.0)
    assert "| **中間值** | 5,000 | 2.0 | 80.0 | 200.0 |" in run.table(
        {"backend": "django", "rounds": rounds, "median": middle})


def test_memory_includes_child_processes():
    # Parent and child each hold 50 MB of their own.
    hold = "data = b'x' * 50_000_000; print('ready', flush=True); sys.stdin.read()"
    parent = f"import subprocess, sys; child = subprocess.Popen([sys.executable, '-c', \"import sys; {hold}\"]); {hold}"
    process = subprocess.Popen(
        [sys.executable, "-c", parent], stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
    try:
        for _ in range(2):
            assert process.stdout.readline() == b"ready\n"
        assert 95 < run.memory_mb(process.pid) < 150
    finally:
        process.communicate(timeout=10)  # Closing stdin ends both.
