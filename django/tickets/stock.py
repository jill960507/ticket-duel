"""Ticket stock in Redis. Key names and the buying rules are in shared/buy.lua."""

import redis
from django.conf import settings
from redis.backoff import NoBackoff
from redis.retry import Retry

from .models import Event, Order

# No automatic retry: if a reply got lost, buying again would answer "already_bought" to someone without an order.
_redis = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True, retry=Retry(NoBackoff(), 0))
_buy = _redis.register_script((settings.SHARED_DIR / "buy.lua").read_text())
_restock = _redis.register_script((settings.SHARED_DIR / "restock.lua").read_text())


class NoStockData(Exception):
    """Redis has no stock for an event that exists. Sales stop until the server is restarted."""


def _keys(event_id):
    return [f"event:{event_id}:remaining", f"event:{event_id}:buyers"]


def remaining(event_id):
    value = _redis.get(_keys(event_id)[0])
    if value is None:
        raise NoStockData(event_id)
    return int(value)


def take(event_id, user_id):
    """Returns "ok", "already_bought", "sold_out" or "no_stock_data"."""
    return _buy(keys=_keys(event_id), args=[user_id])


def put_back(event_id, forget_buyer=None):
    _restock(keys=_keys(event_id), args=[] if forget_buyer is None else [forget_buyer])


def rebuild():
    """Overwrites Redis with what the database says. Only safe while nobody is buying."""
    for event in Event.objects.all():
        buyers = list(Order.objects.filter(event=event).values_list("user_id", flat=True))
        remaining_key, buyers_key = _keys(event.id)
        with _redis.pipeline(transaction=True) as pipe:
            pipe.set(remaining_key, event.total - len(buyers))
            pipe.delete(buyers_key)
            if buyers:
                pipe.sadd(buyers_key, *buyers)
            pipe.execute()
