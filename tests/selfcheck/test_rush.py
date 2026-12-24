"""Checks that scripts/rush.py reports a correct server as passed and an overselling one as failed."""
import os
import subprocess
import sys
from pathlib import Path
from threading import Thread

import pytest
from fake_server import FakeServer

RUSH = Path(__file__).parents[2] / "scripts" / "rush.py"


def rush(bug, people):
    server = FakeServer(bug)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        return subprocess.run(
            [sys.executable, str(RUSH), str(people)], capture_output=True, text=True, timeout=60,
            env={**os.environ, "PORT": str(server.server_port), "PYTHONIOENCODING": "utf-8"}, encoding="utf-8")
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("people, sold", [(300, 100), (30, 30)])
def test_correct_server_passes(people, sold):
    result = rush(None, people)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"搶到：{sold} 筆（資料庫訂單 {sold} 筆）" in result.stdout
    assert f"賣完：{2 * (people - sold)} 筆" in result.stdout
    assert f"剩餘張數：{100 - sold} 張" in result.stdout
    assert "買到兩張的人：沒有" in result.stdout


def test_server_without_a_lock_fails():
    result = rush("no_lock", 300)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "買到兩張的人：有" in result.stdout
    assert "不通過" in result.stderr


def test_refusal_with_the_wrong_status_fails():
    result = rush("wrong_status", 30)
    assert result.returncode == 1, result.stdout + result.stderr
    assert '其他（500 {"error": "already_bought"}）：30 筆' in result.stdout
