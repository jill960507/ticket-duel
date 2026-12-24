"""No overselling when many requests arrive at the same moment (docs/spec.md, 成功標準)."""
from collections import Counter

from conftest import TOTAL

SOLD_OUT = (409, {"error": "sold_out"})
ALREADY_BOUGHT = (409, {"error": "already_bought"})


def outcomes(results):
    """Counts "sold" for each 201, and every other response as it is, so a failure shows what came back."""
    return Counter("sold" if status == 201 else (status, body["error"]) for status, body in results)


def test_crowd_buys_exactly_the_tickets_left(api):
    early = [f"early-{n}" for n in range(TOTAL - 20)]
    crowd = [f"crowd-{n}" for n in range(60)]
    assert outcomes(api.buy_together(early)) == {"sold": 80}
    assert api.remaining() == 20

    results = api.buy_together(crowd)
    assert outcomes(results) == {"sold": 20, (409, "sold_out"): 40}
    assert api.remaining() == 0

    # What each person was told matches what is on record, and the records add up to the tickets that existed.
    recorded = {user: [order["order_id"] for order in api.orders(user)] for user in early + crowd}
    for user, (status, body) in zip(crowd, results):
        assert recorded[user] == ([body["order_id"]] if status == 201 else []), user
    order_ids = [order_id for ids in recorded.values() for order_id in ids]
    assert len(order_ids) == len(set(order_ids)) == TOTAL

    # Sold out: newcomers get sold_out, people who have a ticket still get already_bought.
    assert api.buy("late") == SOLD_OUT
    assert api.buy("early-0") == ALREADY_BOUGHT
    assert api.remaining() == 0


def test_same_person_many_times_at_once_gets_one_ticket(api):
    results = api.buy_together(["u1"] * 40)
    assert outcomes(results) == {"sold": 1, (409, "already_bought"): 39}
    [order_id] = [body["order_id"] for status, body in results if status == 201]
    assert [order["order_id"] for order in api.orders("u1")] == [order_id]
    assert api.remaining() == 99
