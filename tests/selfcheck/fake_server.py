"""An in-memory stand-in for a backend, with bugs that can be switched on. Only for checking tests/api itself."""
import json
import re
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from threading import Lock
from urllib.parse import unquote


class FakeServer(ThreadingHTTPServer):
    request_queue_size = 128  # the default of 5 makes a crowd of new connections wait

    def __init__(self, bug=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.bug, self.lock, self.order_ids = bug, Lock(), count(1)
        self.reset()

    def reset(self):
        self.remaining, self.buyers, self.orders = 100, set(), []
        return 200, {"ok": True}

    def buy(self, user_id):
        # "no_lock": checking and writing become two steps that other requests can get between.
        with nullcontext() if self.bug == "no_lock" else self.lock:
            bought, sold_out = user_id in self.buyers, self.remaining <= 0
            if self.bug == "no_lock":
                time.sleep(0.05)
            if bought and not (sold_out and self.bug == "sold_out_first"):
                return 409, {"error": "already_bought"}
            if sold_out:
                return 409, {"error": "sold_out"}
            self.remaining -= 1
            self.buyers.add(user_id)
            order_id = next(self.order_ids)
            self.orders.append((user_id, {
                "order_id": order_id, "event_id": 1, "created_at": datetime.now(timezone.utc).isoformat()}))
            return 201, {"order_id": order_id}


class Handler(BaseHTTPRequestHandler):
    def answer(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        route, server = f"{self.command} {self.path}", self.server
        if route == "POST /test/reset":
            return server.reset()
        if server.bug == "redirect" and self.command == "GET":
            if not self.path.endswith("/"):
                return 301, {}
            route = route.rstrip("/")
        if route == "GET /events/1":
            return 200, {"id": 1, "name": "Fake", "total": 100, "remaining": max(server.remaining, 0)}
        if match := re.fullmatch(r"GET /users/([^/]+)/orders", route):
            return 200, [order for user, order in server.orders if user == unquote(match[1])]
        if route == "POST /events/1/buy":
            try:
                user_id = json.loads(body)["user_id"]
            except (ValueError, TypeError, KeyError):
                user_id = None
            if not isinstance(user_id, str) or not 1 <= len(user_id) <= 64 or re.search("[\0\ud800-\udfff]", user_id):
                return 400, {"error": "bad_request"}
            status, answer = server.buy(user_id)
            return 500 if server.bug == "wrong_status" and status == 409 else status, answer
        if re.fullmatch(r"/events/1(/buy)?|/users/[^/]+/orders|/test/reset", self.path):
            return 405, {"error": "method_not_allowed"}
        return 404, {"error": "not_found"}

    def do_GET(self):
        status, body = self.answer()
        data = json.dumps(body).encode()
        self.send_response(status)
        if status == 301:
            self.send_header("Location", self.path + "/")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET

    def log_message(self, *args):
        pass
