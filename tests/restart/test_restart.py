"""What tests/api cannot check over HTTP alone: restarting, failed database writes, clients that hang up, and TEST_MODE
being off.

Starts and stops its own server, so no other server may be running on PORT. Deletes all orders in DATABASE_URL.

    python -m pytest tests/restart --backend <django|rust>
"""

import http.client
import json
import os
import signal
import subprocess
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
import redis

ROOT = Path(__file__).resolve().parents[2]
BASE_URL = f"http://127.0.0.1:{os.environ['PORT']}"
QUEUE = "/events/3/queue"
KEYS = ["event:1:remaining", "event:1:buyers"]


def call(method, path, body=None):
    """Returns (status, JSON body)."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(BASE_URL + path, data, {"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def buy(user_id):
    return call("POST", "/events/1/buy", {"user_id": user_id})


def remaining():
    return call("GET", "/events/1")[1]["remaining"]


@pytest.fixture
def serve(request):
    @contextmanager
    def run(test_mode="1"):
        command = ["bash", "scripts/serve.sh", request.config.getoption("backend")]
        # Its own process group, so that stopping it leaves nothing behind.
        server = subprocess.Popen(
            command, cwd=ROOT, env={**os.environ, "TEST_MODE": test_mode}, start_new_session=True
        )
        try:
            deadline = time.monotonic() + 60
            while True:
                assert server.poll() is None, "the server stopped while starting"
                assert time.monotonic() < deadline, "the server did not start in time"
                try:
                    call("GET", "/events/1")
                    break
                except (urllib.error.URLError, ConnectionError):
                    time.sleep(0.2)
            yield
        finally:
            server.terminate()
            try:
                server.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(server.pid, signal.SIGKILL)
                server.wait()

    return run


@pytest.fixture
def db():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as connection:
        yield connection


@pytest.fixture
def cache():
    with redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True) as client:
        yield client


def test_restart_rebuilds_stock_and_buyers_from_the_database(serve, db, cache):
    with serve():
        call("POST", "/test/reset")
    db.cursor().executemany(
        "INSERT INTO orders (event_id, user_id) VALUES (1, %s)", [[f"early-{n}"] for n in range(99)]
    )
    cache.delete(*KEYS)

    with serve():
        assert remaining() == 1
        assert buy("early-0") == (409, {"error": "already_bought"})
        assert buy("last")[0] == 201
        assert buy("too-late") == (409, {"error": "sold_out"})
        assert buy("early-0") == (409, {"error": "already_bought"})
        assert remaining() == 0


def test_restart_overwrites_stale_redis_data(serve, cache):
    with serve():
        call("POST", "/test/reset")
        assert buy("real")[0] == 201
    cache.set(KEYS[0], 5)
    cache.sadd(KEYS[1], "ghost")

    with serve():
        assert remaining() == 99
        assert buy("ghost")[0] == 201
        assert buy("real") == (409, {"error": "already_bought"})


def test_failed_write_gives_the_ticket_back(serve, db):
    with serve():
        call("POST", "/test/reset")
        # NOT VALID: existing rows are left alone, every new one is refused.
        db.execute("ALTER TABLE orders ADD CONSTRAINT refuse_writes CHECK (false) NOT VALID")
        try:
            assert buy("unlucky") == (500, {"error": "internal_error"})
        finally:
            db.execute("ALTER TABLE orders DROP CONSTRAINT refuse_writes")
        assert remaining() == 100
        assert buy("unlucky")[0] == 201
        assert remaining() == 99


def test_failed_write_of_an_admitted_person_means_queueing_again(serve, db):
    with serve():
        call("POST", "/test/reset")
        for n in range(11):
            call("POST", QUEUE, {"user_id": f"u{n}"})
        db.execute("ALTER TABLE orders ADD CONSTRAINT refuse_writes CHECK (false) NOT VALID")
        try:
            assert call("POST", "/events/3/buy", {"user_id": "u0"}) == (500, {"error": "internal_error"})
        finally:
            db.execute("ALTER TABLE orders DROP CONSTRAINT refuse_writes")
        assert call("GET", "/events/3")[1]["remaining"] == 100
        assert call("GET", f"{QUEUE}/u0") == (404, {"error": "not_in_queue"})
        assert call("GET", f"{QUEUE}/u10")[1]["status"] == "admitted"
        assert call("POST", QUEUE, {"user_id": "u0"}) == (200, {"status": "waiting", "position": 1})


def test_restart_empties_the_waiting_room(serve):
    with serve():
        call("POST", "/test/reset")
        for n in range(11):
            call("POST", QUEUE, {"user_id": f"u{n}"})

    with serve():
        for n in (0, 10):
            assert call("GET", f"{QUEUE}/u{n}") == (404, {"error": "not_in_queue"})
        assert call("POST", QUEUE, {"user_id": "u10"})[1]["status"] == "admitted"


def test_client_that_hangs_up_does_not_lose_a_ticket(serve, db):
    """The ticket is taken in Redis, then the client leaves before the order is written: the order must still come."""

    def wait_until(condition):
        deadline = time.monotonic() + 10
        while not condition():
            assert time.monotonic() < deadline, "waited too long"
            time.sleep(0.05)

    with serve():
        call("POST", "/test/reset")
        with db.transaction():
            db.execute("LOCK TABLE orders IN SHARE MODE")  # Until the end of this block, writing an order has to wait.
            client = http.client.HTTPConnection("127.0.0.1", int(os.environ["PORT"]), timeout=10)
            client.request("POST", "/events/1/buy", json.dumps({"user_id": "impatient"}))
            wait_until(lambda: remaining() == 99)
            client.close()
            time.sleep(0.5)  # Time for the server to notice.
        wait_until(lambda: db.execute("SELECT count(*) FROM orders").fetchone() == (1,))
        assert remaining() == 99
        assert buy("impatient") == (409, {"error": "already_bought"})


def test_unique_index_is_the_last_line_of_defence(serve, db, cache):
    with serve():
        call("POST", "/test/reset")
        assert buy("twice")[0] == 201
        cache.srem(KEYS[1], "twice")

        assert buy("twice") == (409, {"error": "already_bought"})
        assert remaining() == 99
        assert cache.sismember(KEYS[1], "twice")
        assert db.execute("SELECT count(*) FROM orders").fetchone() == (1,)


def test_reset_does_not_exist_without_test_mode(serve):
    with serve(test_mode="0"):
        assert call("POST", "/test/reset") == (404, {"error": "not_found"})
