"""Many people rush for the 100 tickets at once: python scripts/rush.py [people]

Works on whichever backend scripts/serve.sh started. Deletes all orders first (POST /test/reset, needs TEST_MODE=1).
Everyone sends two requests at the same time, so the run also shows whether one person can get two tickets.
Shows correctness only. Speed is measured by the bench workflow, not here.
"""
import argparse
import http.client
import json
import os
import random
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

EVENT = 1
CONNECTIONS = 100  # Requests in flight at any moment.
PORT = int(os.environ.get("PORT", "8000"))


def call(method, path, body=None):
    """Returns (status, parsed body)."""
    connection = http.client.HTTPConnection("localhost", PORT, timeout=60)
    try:
        connection.request(method, path, body and json.dumps(body), {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def buy(user_id):
    """Returns "ok", "sold_out" or "already_bought"; anything else is an answer that should not happen."""
    try:
        status, body = call("POST", f"/events/{EVENT}/buy", {"user_id": user_id})
    except (OSError, http.client.HTTPException, ValueError):
        return "no_valid_answer"
    if status == 201:
        return "ok"
    for error in ("sold_out", "already_bought"):
        if status == 409 and body == {"error": error}:
            return error
    return f"{status} {json.dumps(body)}"


def get(path):
    status, body = call("GET", path)
    if status != 200:
        sys.exit(f"GET {path} 回應 {status}：{body}")
    return body


def main():
    parser = argparse.ArgumentParser(description="模擬很多人同時搶票（會先清空訂單）")
    parser.add_argument("people", nargs="?", type=int, default=1000, help="人數，預設 1000")
    people = parser.parse_args().people
    if people < 1:
        parser.error("人數至少要 1")

    try:
        status, _ = call("POST", "/test/reset")
    except OSError:
        sys.exit(f"連不上 port {PORT} 的伺服器。請先在另一個終端機執行：bash scripts/serve.sh <django|rust>")
    if status != 200:
        sys.exit(f"重設失敗（{status}）。伺服器要用 TEST_MODE=1 啟動。")
    total = get(f"/events/{EVENT}")["remaining"]

    print(f"{people} 人搶 {total} 張票，每人同時送出 2 次，共 {people * 2} 個請求……")
    users = [f"user-{n}" for n in range(1, people + 1)]
    random.shuffle(users)
    with ThreadPoolExecutor(CONNECTIONS) as pool:
        answers = Counter(pool.map(buy, [user for user in users for _ in range(2)]))
        # What was really stored, not only what the answers said.
        orders = list(pool.map(lambda user: len(get(f"/users/{user}/orders")), users))
    remaining = get(f"/events/{EVENT}")["remaining"]

    sold, twice = sum(orders), sum(count > 1 for count in orders)
    ok = answers.pop("ok", 0)
    print(f"搶到：{ok} 筆（資料庫訂單 {sold} 筆）")
    print(f"賣完：{answers.pop('sold_out', 0)} 筆")
    print(f"已買過被擋：{answers.pop('already_bought', 0)} 筆")
    for answer, count in answers.items():
        print(f"其他（{answer}）：{count} 筆")
    print(f"剩餘張數：{remaining} 張")
    print(f"買到兩張的人：{f'有，{twice} 人' if twice else '沒有'}")

    # answers now holds only what should not happen.
    if ok == sold == min(people, total) and remaining == total - sold and not twice and not answers:
        print("結論：通過，沒有超賣")
    else:
        sys.exit("結論：不通過，數字對不上")


if __name__ == "__main__":
    main()
