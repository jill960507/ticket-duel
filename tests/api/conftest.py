"""Shared API tests: the same files check either backend, only over HTTP.

    pytest tests/api --base-url http://localhost:8000

The server must run with TEST_MODE=1. Every test starts with POST /test/reset, which deletes all orders.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.parse import quote

import pytest
import requests

EVENT = 1
QUEUE_EVENT = 3  # Has a waiting room: 10 people at a time, 30 seconds each (shared/schema.sql).
TOTAL = 100


def pytest_addoption(parser):
    parser.addoption("--base-url", required=True, help="server to test, for example http://localhost:8000")


class Api:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")

    def request(self, method, path, expected_status=None, **kwargs):
        """Returns (status, parsed body). Every response must be JSON, errors included."""
        # A session per request, so threads share nothing. trust_env=False: never send local calls to a proxy.
        with requests.Session() as session:
            session.trust_env = False
            # A redirect is a wrong answer: the spec's path itself has to respond.
            response = session.request(method, self.base_url + path, timeout=30, allow_redirects=False, **kwargs)
        where = f"{method} {path} -> {response.status_code} {response.text[:200]!r}"
        assert response.headers.get("Content-Type", "").startswith("application/json"), f"not JSON: {where}"
        if expected_status is not None:
            assert response.status_code == expected_status, where
        return response.status_code, response.json()

    def reset(self):
        return self.request("POST", "/test/reset")

    def event(self, event_id=EVENT):
        return self.request("GET", f"/events/{event_id}")

    def remaining(self, event_id=EVENT):
        return self.request("GET", f"/events/{event_id}", 200)[1]["remaining"]

    def buy(self, user_id, event_id=EVENT):
        return self.request("POST", f"/events/{event_id}/buy", json={"user_id": user_id})

    def post_raw(self, path, body):
        """Sends the body bytes as they are, for input that is not valid."""
        return self.request("POST", path, data=body, headers={"Content-Type": "application/json"})

    def join(self, user_id, event_id=QUEUE_EVENT):
        return self.request("POST", f"/events/{event_id}/queue", json={"user_id": user_id})

    def place(self, user_id, event_id=QUEUE_EVENT):
        return self.request("GET", f"/events/{event_id}/queue/{quote(user_id, safe='')}")

    def orders(self, user_id):
        return self.request("GET", f"/users/{quote(user_id, safe='')}/orders", 200)[1]

    def buy_together(self, user_ids):
        return self.together(self.buy, user_ids)

    def together(self, action, user_ids):
        """One thread per entry; all wait for each other and then start at the same moment."""
        barrier = Barrier(len(user_ids))

        def one(user_id):
            barrier.wait()
            return action(user_id)

        with ThreadPoolExecutor(len(user_ids)) as pool:
            return list(pool.map(one, user_ids))


@pytest.fixture
def api(request):
    client = Api(request.config.getoption("--base-url"))
    assert client.reset() == (200, {"ok": True}), "POST /test/reset failed; is the server running with TEST_MODE=1?"
    return client
