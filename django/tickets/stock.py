"""Ticket stock and waiting room in Redis. Key names and the rules are in shared/buy.lua and shared/queue.lua."""

import redis
from django.conf import settings
from redis.backoff import NoBackoff
from redis.retry import Retry

from .models import Event, Order

# No automatic retry: if a reply got lost, buying again would answer "already_bought" to someone without an order.
_redis = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True, retry=Retry(NoBackoff(), 0))
_buy = _redis.register_script((settings.SHARED_DIR / "buy.lua").read_text())
_queue = _redis.register_script((settings.SHARED_DIR / "queue.lua").read_text())
_restock = _redis.register_script((settings.SHARED_DIR / "restock.lua").read_text())


class NoStockData(Exception):
    """Redis has no stock for an event that exists. Sales stop until the server is restarted."""


def _keys(event_id, *names):
    return [f"event:{event_id}:{name}" for name in names]


def remaining(event_id):
    value = _redis.get(*_keys(event_id, "remaining"))
    if value is None:
        raise NoStockData(event_id)
    return int(value)


def take(event_id, user_id):
    """Returns "ok", "already_bought", "sold_out", "not_admitted" or "no_stock_data"."""
    return _buy(keys=_keys(event_id, "remaining", "buyers", "queue_rules", "admitted"), args=[user_id])


def queue(event_id, user_id, action):
    """action: "join" or "check". Returns the two values described in shared/queue.lua."""
    return _queue(
        keys=_keys(event_id, "remaining", "buyers", "queue_rules", "waiting", "admitted"), args=[user_id, action]
    )


def put_back(event_id, forget_buyer=None):
    _restock(keys=_keys(event_id, "remaining", "buyers"), args=[] if forget_buyer is None else [forget_buyer])


def rebuild():
    """Overwrites Redis with what the database says, and empties the waiting rooms. Only safe while nobody is buying."""
    for event in Event.objects.all():
        buyers = list(Order.objects.filter(event=event).values_list("user_id", flat=True))
        remaining_key, buyers_key, rules_key, *line_keys = _keys(
            event.id, "remaining", "buyers", "queue_rules", "waiting", "admitted"
        )
        with _redis.pipeline(transaction=True) as pipe:
            pipe.set(remaining_key, event.total - len(buyers))
            pipe.delete(buyers_key, rules_key, *line_keys)
            if buyers:
                pipe.sadd(buyers_key, *buyers)
            if event.queue_slots is not None:
                pipe.hset(rules_key, mapping={"slots": event.queue_slots, "seconds": event.queue_seconds})
            pipe.execute()
