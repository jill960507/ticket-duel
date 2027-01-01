"""The waiting room of event 3 (docs/spec.md, 排隊室): 10 people at a time may buy, for 30 seconds each."""
import time
from collections import Counter

import pytest
from conftest import EVENT, QUEUE_EVENT, TOTAL
from test_endpoints import ALREADY_BOUGHT, NOT_FOUND, UNKNOWN_EVENTS

SLOTS, SECONDS = 10, 30
SOLD_OUT = (409, {"error": "sold_out"})
NOT_ADMITTED = (403, {"error": "not_admitted"})
NOT_IN_QUEUE = (404, {"error": "not_in_queue"})


def waiting(position):
    return 200, {"status": "waiting", "position": position}


def seconds_left(answer):
    """Checks that it is this person's turn, and returns how long it still lasts."""
    status, body = answer
    seconds = body.pop("seconds_left", None)
    assert (status, body) == (200, {"status": "admitted"})
    assert type(seconds) is int and 1 <= seconds <= SECONDS
    return seconds


def buy(api, user_id):
    return api.buy(user_id, QUEUE_EVENT)


def fill(api, count):
    """u0, u1, ... join one after the other. The first 10 are admitted, the others wait in that order."""
    for n in range(count):
        answer = api.join(f"u{n}")
        if n < SLOTS:
            assert seconds_left(answer) >= SECONDS - 1
        else:
            assert answer == waiting(n - SLOTS + 1)


def test_first_ten_are_admitted_and_the_others_wait_in_order(api):
    fill(api, SLOTS + 2)
    seconds_left(api.place("u0"))
    assert api.place("u10") == waiting(1)
    assert api.place("u11") == waiting(2)
    # Joining again changes nothing.
    assert api.join("u10") == waiting(1)
    assert api.join("u11") == waiting(2)


def test_only_admitted_people_can_buy(api):
    fill(api, SLOTS + 1)
    assert buy(api, "u10") == NOT_ADMITTED
    assert buy(api, "stranger") == NOT_ADMITTED
    assert api.remaining(QUEUE_EVENT) == TOTAL
    assert api.orders("u10") == []

    status, body = buy(api, "u0")
    assert status == 201 and list(body) == ["order_id"]
    assert api.remaining(QUEUE_EVENT) == TOTAL - 1
    assert api.remaining(EVENT) == TOTAL
    [order] = api.orders("u0")
    assert (order["order_id"], order["event_id"]) == (body["order_id"], QUEUE_EVENT)


def test_buying_lets_the_next_in_line_in(api):
    fill(api, SLOTS + 3)
    assert buy(api, "u4")[0] == 201
    # Asked first by someone further back: the free slot still goes to u10.
    assert api.place("u11") == waiting(1)
    seconds_left(api.place("u10"))
    assert api.place("u12") == waiting(2)

    for answer in (api.join("u4"), api.place("u4"), buy(api, "u4")):
        assert answer == ALREADY_BOUGHT


def test_a_turn_ends_after_30_seconds(api):
    fill(api, SLOTS + 15)
    started = time.monotonic()  # Every turn began before this moment.
    time.sleep(3)
    assert seconds_left(api.join("u0")) <= SECONDS - 2, "joining again must not extend the turn"
    time.sleep(started + SECONDS + 0.5 - time.monotonic())

    # Before anyone has asked for their place, so the slot has not been given away yet.
    assert buy(api, "u0") == NOT_ADMITTED
    assert api.place("u0") == NOT_IN_QUEUE
    for n in range(SLOTS, 2 * SLOTS):
        seconds_left(api.place(f"u{n}"))
    assert api.place("u20") == waiting(1)
    assert api.join("u0") == waiting(6), "whoever joins again goes to the back"
    assert buy(api, "u10")[0] == 201
    assert api.remaining(QUEUE_EVENT) == TOTAL - 1


def test_crowd_joining_at_once_gets_ten_slots_and_different_positions(api):
    crowd = [f"crowd-{n}" for n in range(60)]
    answers = api.together(api.join, crowd)
    assert Counter(body.get("status") for _, body in answers) == {"admitted": SLOTS, "waiting": 50}
    assert sorted(body["position"] for _, body in answers if body["status"] == "waiting") == list(range(1, 51))
    for user, (status, body) in zip(crowd, answers):
        if body["status"] == "waiting":
            assert api.place(user) == (status, body)


def test_crowd_gets_exactly_the_tickets_that_exist(api):
    def wait_and_buy(user_id):
        answer = api.join(user_id)
        while answer[1].get("status") == "waiting":
            time.sleep(0.1)
            answer = api.place(user_id)
        return buy(api, user_id) if answer[1].get("status") == "admitted" else answer

    crowd = [f"crowd-{n}" for n in range(TOTAL + 30)]
    results = api.together(wait_and_buy, crowd)
    assert Counter("sold" if status == 201 else (status, body["error"]) for status, body in results) == {
        "sold": TOTAL, (409, "sold_out"): 30}
    assert api.remaining(QUEUE_EVENT) == 0
    for user, (status, body) in zip(crowd, results):
        assert [order["order_id"] for order in api.orders(user)] == ([body["order_id"]] if status == 201 else []), user

    # Sold out comes before everything except already_bought, also for someone who never joined.
    for answer in (api.join("late"), api.place("late"), buy(api, "late")):
        assert answer == SOLD_OUT
    buyer = next(user for user, (status, _) in zip(crowd, results) if status == 201)
    for answer in (api.join(buyer), api.place(buyer), buy(api, buyer)):
        assert answer == ALREADY_BOUGHT


def test_place_of_someone_who_never_joined(api):
    fill(api, 1)
    assert api.place("stranger") == NOT_IN_QUEUE
    assert api.place("stranger") == NOT_IN_QUEUE, "asking must not add anyone"


@pytest.mark.parametrize("event_id", [*UNKNOWN_EVENTS, "1"])
def test_event_without_a_waiting_room(api, event_id):
    assert api.join("u1", event_id) == NOT_FOUND
    assert api.place("u1", event_id) == NOT_FOUND


@pytest.mark.parametrize("user_id", ["a/b", "a\nb", "a b?c#d%2F", "票" * 64],
                         ids=["slash", "line break", "other", "chinese"])
def test_place_of_unusual_user_ids(api, user_id):
    seconds_left(api.join(user_id))
    seconds_left(api.place(user_id))


def test_events_do_not_share_buyers(api):
    assert api.buy("u1", EVENT)[0] == 201
    seconds_left(api.join("u1"))
    assert buy(api, "u1")[0] == 201


def test_reset_empties_the_waiting_room(api):
    fill(api, SLOTS + 1)
    assert api.reset() == (200, {"ok": True})
    assert api.place("u0") == NOT_IN_QUEUE
    assert api.place("u10") == NOT_IN_QUEUE
    seconds_left(api.join("u10"))
