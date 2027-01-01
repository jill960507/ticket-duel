"""Normal and error responses of each API (docs/spec.md, API). Bodies are compared whole, so extra fields fail too."""
import json
from datetime import datetime

import pytest

NOT_FOUND = (404, {"error": "not_found"})
BAD_REQUEST = (400, {"error": "bad_request"})
ALREADY_BOUGHT = (409, {"error": "already_bought"})

# "abc" and a number too large for bigint are not events either: 404 is the only error the spec has for them.
UNKNOWN_EVENTS = ["0", "2", "abc", "99999999999999999999"]


def buy_ok(api, user_id):
    status, body = api.buy(user_id)
    assert status == 201, body
    assert list(body) == ["order_id"]
    assert type(body["order_id"]) is int
    return body["order_id"]


def test_event(api):
    status, body = api.event()
    assert status == 200
    name = body.pop("name")
    assert isinstance(name, str) and name
    assert body == {"id": 1, "total": 100, "remaining": 100}


@pytest.mark.parametrize("event_id", UNKNOWN_EVENTS)
def test_event_not_found(api, event_id):
    assert api.event(event_id) == NOT_FOUND


def test_buy_takes_one_ticket_and_records_the_order(api):
    first, second = buy_ok(api, "u1"), buy_ok(api, "u2")
    assert first != second
    assert api.remaining() == 98

    [order] = api.orders("u1")
    created_at = order.pop("created_at")
    assert order == {"order_id": first, "event_id": 1}
    assert datetime.fromisoformat(created_at).tzinfo, f"created_at has no time zone: {created_at}"


def test_buy_again_is_refused(api):
    order_id = buy_ok(api, "u1")
    assert api.buy("u1") == ALREADY_BOUGHT
    assert api.remaining() == 99
    assert [order["order_id"] for order in api.orders("u1")] == [order_id]


@pytest.mark.parametrize("event_id", UNKNOWN_EVENTS)
def test_buy_event_not_found(api, event_id):
    assert api.buy("u1", event_id) == NOT_FOUND
    assert api.orders("u1") == []


@pytest.mark.parametrize("path", ["/events/1/buy", "/events/3/buy", "/events/3/queue"])
@pytest.mark.parametrize("body", [
    pytest.param(json.dumps(value), id=name) for name, value in {
        "no user_id": {},
        "null": {"user_id": None},
        "number": {"user_id": 123},
        "list": {"user_id": ["u1"]},
        "empty string": {"user_id": ""},
        "65 characters": {"user_id": "a" * 65},
        "body is a list": ["user_id"],
        "body is null": None,
    }.items()
] + [
    pytest.param("", id="empty body"),
    pytest.param('{"user_id": "u1"', id="broken JSON"),
    pytest.param(b'{"user_id": "\xff"}', id="not UTF-8"),
    # Valid JSON escapes for text that PostgreSQL cannot store.
    pytest.param(r'{"user_id": "u\u0000"}', id="NUL"),
    pytest.param(r'{"user_id": "u\ud800"}', id="half a surrogate pair"),
])
def test_bad_request(api, path, body):
    assert api.post_raw(path, body) == BAD_REQUEST
    assert api.remaining() == 100


# The limit counts characters, not bytes: 64 Chinese characters are 192 bytes in UTF-8.
@pytest.mark.parametrize("user_id", ["a" * 64, "票" * 64], ids=["ascii", "chinese"])
def test_buy_accepts_64_characters(api, user_id):
    order_id = buy_ok(api, user_id)
    assert [order["order_id"] for order in api.orders(user_id)] == [order_id]


# These are part of the address when looking up the orders, so they arrive percent-encoded.
@pytest.mark.parametrize("user_id", ["a/b", "a\nb", "a b?c#d%2F"], ids=["slash", "line break", "other"])
def test_orders_of_unusual_user_ids(api, user_id):
    order_id = buy_ok(api, user_id)
    assert [order["order_id"] for order in api.orders(user_id)] == [order_id]


@pytest.mark.parametrize("method, path", [
    ("POST", "/events/1"), ("GET", "/events/1/buy"), ("POST", "/users/u1/orders"), ("GET", "/test/reset"),
    ("GET", "/events/3/queue"), ("POST", "/events/3/queue/u1"),
])
def test_wrong_method(api, method, path):
    assert api.request(method, path) == (405, {"error": "method_not_allowed"})


def test_orders_of_someone_without_any(api):
    buy_ok(api, "u1")
    assert api.orders("u2") == []


def test_reset_clears_orders_stock_and_buyers(api):
    buy_ok(api, "u1")
    assert api.reset() == (200, {"ok": True})
    assert api.remaining() == 100
    assert api.orders("u1") == []
    buy_ok(api, "u1")
