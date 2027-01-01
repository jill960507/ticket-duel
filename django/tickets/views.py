"""The API in docs/spec.md. An exception that is not caught here is answered by internal_error (500)."""

import json
from functools import wraps

from django.db import IntegrityError
from django.http import JsonResponse
from psycopg.errors import UniqueViolation

from . import stock
from .models import Event, Order

MAX_USER_ID_LENGTH = 64


def _error(status, code):
    return JsonResponse({"error": code}, status=status)


def bad_request(request, exception=None):
    return _error(400, "bad_request")


def not_found(request, exception=None):
    return _error(404, "not_found")


def internal_error(request):
    return _error(500, "internal_error")


def allow(method):
    """Like Django's require_http_methods, which answers without JSON."""

    def decorate(view):
        @wraps(view)
        def checked(request, **kwargs):
            if request.method == method:
                return view(request, **kwargs)
            response = _error(405, "method_not_allowed")
            response["Allow"] = method
            return response

        return checked

    return decorate


@allow("GET")
def event(request, event_id):
    found = Event.objects.filter(id=event_id).first()
    if found is None:
        return not_found(request)
    return JsonResponse(
        {"id": found.id, "name": found.name, "total": found.total, "remaining": stock.remaining(found.id)}
    )


def _no_stock_data(request, event_id):
    """Redis knows nothing about this event: either it does not exist, or its stock got lost."""
    if Event.objects.filter(id=event_id).exists():
        raise stock.NoStockData(event_id)
    return not_found(request)


def _read_user_id(request):
    """The user_id in the body, or None when the request is not valid."""
    try:
        body = json.loads(request.body.decode())
    except (ValueError, RecursionError):  # Not UTF-8, not JSON, or nested too deeply.
        return None
    user_id = body.get("user_id") if isinstance(body, dict) else None
    if not isinstance(user_id, str) or not 1 <= len(user_id) <= MAX_USER_ID_LENGTH:
        return None
    # Text that PostgreSQL cannot store: NUL, and half of a surrogate pair (which JSON can spell as "\ud800").
    if any(c == "\0" or "\ud800" <= c <= "\udfff" for c in user_id):
        return None
    return user_id


@allow("POST")
def buy(request, event_id):
    user_id = _read_user_id(request)
    if user_id is None:
        return bad_request(request)

    result = stock.take(event_id, user_id)
    if result == "no_stock_data":
        return _no_stock_data(request, event_id)
    if result == "not_admitted":
        return _error(403, result)
    if result != "ok":  # "sold_out" or "already_bought"
        return _error(409, result)

    try:
        order = Order.objects.create(event_id=event_id, user_id=user_id)
    except Exception as error:
        if isinstance(error, IntegrityError) and isinstance(error.__cause__, UniqueViolation):
            # This person does have a ticket, Redis just did not know: keep them recorded as a buyer.
            stock.put_back(event_id)
            return _error(409, "already_bought")
        stock.put_back(event_id, forget_buyer=user_id)
        raise
    return JsonResponse({"order_id": order.id}, status=201)


def _queue(request, event_id, user_id, action):
    result, number = stock.queue(event_id, user_id, action)
    if result == "waiting":
        return JsonResponse({"status": result, "position": number})
    if result == "admitted":
        return JsonResponse({"status": result, "seconds_left": number})
    if result == "no_stock_data":
        return _no_stock_data(request, event_id)
    if result == "no_queue":
        return not_found(request)
    return _error(404 if result == "not_in_queue" else 409, result)  # 409: "sold_out" or "already_bought"


@allow("POST")
def join_queue(request, event_id):
    user_id = _read_user_id(request)
    if user_id is None:
        return bad_request(request)
    return _queue(request, event_id, user_id, "join")


@allow("GET")
def queue_place(request, event_id, user_id):
    return _queue(request, event_id, user_id, "check")


@allow("GET")
def user_orders(request, user_id):
    if "\0" in user_id:  # PostgreSQL refuses to even search for it, and nobody can have it.
        return JsonResponse([], safe=False)
    orders = Order.objects.filter(user_id=user_id).order_by("id")
    return JsonResponse(
        [{"order_id": o.id, "event_id": o.event_id, "created_at": o.created_at} for o in orders], safe=False
    )


@allow("POST")
def reset(request):
    Order.objects.all().delete()
    stock.rebuild()
    return JsonResponse({"ok": True})
