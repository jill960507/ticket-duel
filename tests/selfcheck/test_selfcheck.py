"""Checks that tests/api passes for a correct server and fails for a broken or missing one.

    pytest tests/selfcheck
"""
import re
import subprocess
import sys
from pathlib import Path
from threading import Thread

import pytest
from fake_server import FakeServer

API_TESTS = Path(__file__).parents[1] / "api"
CROWD = "test_crowd_buys_exactly_the_tickets_left"
SAME_PERSON = "test_same_person_many_times_at_once_gets_one_ticket"
CAUGHT_BY = {"no_lock": {CROWD, SAME_PERSON}, "sold_out_first": {CROWD}}


def run_api_tests(url):
    """Returns (names of tests that did not pass, last line of the report)."""
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(API_TESTS), "--base-url", url, "-q", "--tb=no", "-rfE"],
        capture_output=True, text=True, timeout=120)
    failed = re.findall(r"^(?:FAILED|ERROR) \S+?::(\w+)", result.stdout, re.M)
    assert result.returncode == (1 if failed else 0), result.stdout + result.stderr
    return failed, result.stdout.strip().splitlines()[-1]


@pytest.fixture
def serve():
    servers = []

    def start(bug=None):
        server = FakeServer(bug)
        servers.append(server)
        Thread(target=server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_correct_server_passes(serve):
    failed, summary = run_api_tests(serve())
    assert failed == [], summary


def test_redirect_is_not_followed(serve):
    """A server that sends GET paths on to a trailing slash answers correctly there, but not on the spec's path."""
    failed, summary = run_api_tests(serve("redirect"))
    assert "test_event" in failed and "test_orders_of_someone_without_any" in failed, summary


@pytest.mark.parametrize("bug", CAUGHT_BY)
def test_bug_is_caught(serve, bug):
    failed, summary = run_api_tests(serve(bug))
    assert set(failed) == CAUGHT_BY[bug], summary


def test_without_a_server_nothing_passes_or_is_skipped():
    server = FakeServer()  # takes a free port, then gives it back
    server.server_close()
    failed, summary = run_api_tests(f"http://127.0.0.1:{server.server_port}")
    assert failed
    assert "passed" not in summary and "skipped" not in summary, summary
