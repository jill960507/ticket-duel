"""Load-tests one backend and keeps the middle value of several rounds: bench/run.sh <django|rust> <runs>

Needs k6 and the packages in django/requirements.txt. Reads PORT, DATABASE_URL, REDIS_URL and TEST_MODE (must be 1).
Writes bench/results/<backend>.json and <backend>-server.log, and adds a table to the Actions run summary.
Fails, without middle values, when any round did not sell exactly 100 tickets.
"""
import argparse
import json
import os
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread

import psycopg
import redis

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "bench" / "results"
PORT = int(os.environ.get("PORT", "8000"))
BASE_URL = f"http://127.0.0.1:{PORT}"
REQUESTS, TICKETS = 10_000, 100
START_TIMEOUT = 300  # Seconds. Long enough for a first Rust build.
MEMORY_INTERVAL = 0.1  # Seconds between two looks at the server's memory.

# What is compared: key in the results file, label in the table, number format.
METRICS = [
    ("requests_per_second", "每秒處理數", ",.0f"),
    ("p50_ms", "延遲 p50（ms）", ".1f"),
    ("p99_ms", "延遲 p99（ms）", ".1f"),
    ("peak_memory_mb", "記憶體最高用量（MB）", ".1f"),
]


# ---------- rules (no server needed, tested in tests/selfcheck/test_bench.py) ----------

def problems(round_):
    """What is wrong with the result of one round. An empty list means exactly 100 tickets were sold to 100 people."""
    expected = {
        "ok": TICKETS, "sold_out": REQUESTS - TICKETS, "other": 0,
        "redis_remaining": 0, "database_orders": TICKETS, "duplicate_orders": 0,
    }
    return [f"{key} 是 {round_[key]}，應該是 {value}" for key, value in expected.items() if round_[key] != value]


def middle(rounds):
    """The middle value of each metric on its own, so the four numbers can come from different rounds."""
    return {key: statistics.median(round_[key] for round_ in rounds) for key, _, _ in METRICS}


def table(report):
    """The report as Markdown, for the Actions run summary."""
    def row(name, values, *rest):
        return "| " + " | ".join([name, *(format(values[key], spec) for key, _, spec in METRICS), *rest]) + " |"

    header = ["輪次", *(label for _, label, _ in METRICS), "成功訂單", "重複訂單"]
    lines = [f"### {report['backend']}", "", "| " + " | ".join(header) + " |", "| --- " + "| ---: " * (len(header) - 1) + "|"]
    for number, round_ in enumerate(report["rounds"], 1):
        lines.append(row(f"第 {number} 輪", round_, str(round_["database_orders"]), str(round_["duplicate_orders"])))
    if report["median"]:
        lines.append(row("**中間值**", report["median"], "", ""))
    lines += [f"\n**第 {number} 輪不正確，數字不能採用：** {'；'.join(problems(round_))}"
              for number, round_ in enumerate(report["rounds"], 1) if problems(round_)]
    return "\n".join(lines) + "\n"


# ---------- server ----------

def call(method, path):
    """Returns the status. Raises OSError when nothing answers."""
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE_URL + path, method=method), timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def port_is_taken():
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", PORT)) == 0


@contextmanager
def server(backend, log_path):
    """Runs scripts/serve.sh until the block ends. Gives its process id, which is also the id of its session."""
    # Otherwise an older server, maybe the other backend, would be measured.
    if port_is_taken():
        sys.exit(f"port {PORT} 已經有伺服器在用，請先停止它")
    with open(log_path, "wb") as log:
        process = subprocess.Popen(
            ["bash", "scripts/serve.sh", backend], cwd=ROOT, stdout=log, stderr=log, start_new_session=True)
    try:
        wait_until_ready(process)
        yield process.pid
    except BaseException:
        print(f"--- {backend} 伺服器記錄（最後 50 行）---", *log_path.read_text(errors="replace").splitlines()[-50:],
              sep="\n", file=sys.stderr)
        raise
    finally:
        process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)  # Anything it left behind.
        except ProcessLookupError:
            pass
        process.wait()


def wait_until_ready(process):
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            sys.exit("伺服器啟動失敗")
        try:
            if call("GET", "/events/1") == 200:
                return
        except OSError:
            pass
        time.sleep(0.2)
    sys.exit(f"伺服器在 {START_TIMEOUT} 秒內沒有準備好")


# ---------- memory ----------

def memory_mb(session):
    """Memory of the server and all its child processes.

    PSS, not RSS: Django's worker processes share many pages, and adding up RSS would count those once per process.
    """
    total_kb = 0
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            # The name, in parentheses, may contain spaces. After it come: state, parent, group, session.
            if int(stat.read_text().rpartition(")")[2].split()[3]) != session:
                continue
            rollup = stat.with_name("smaps_rollup").read_text()
        except (FileNotFoundError, ProcessLookupError):
            continue  # It ended while we were looking.
        total_kb += sum(int(line.split()[1]) for line in rollup.splitlines() if line.startswith("Pss:"))
    return total_kb / 1024


@contextmanager
def peak_memory(session):
    """Gives a function that returns the highest memory use seen so far."""
    seen, stop = [memory_mb(session)], Event()

    def watch():
        while not stop.wait(MEMORY_INTERVAL):
            seen.append(memory_mb(session))

    thread = Thread(target=watch)
    thread.start()
    try:
        yield lambda: max(seen)
    finally:
        stop.set()
        thread.join()
        seen.append(memory_mb(session))


# ---------- one round ----------

def stored():
    """What was really stored, read directly and not through the server under test."""
    with redis.Redis.from_url(os.environ["REDIS_URL"]) as client:
        remaining = client.get("event:1:remaining")  # Key name: shared/buy.lua
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        orders, people = connection.execute(
            "SELECT count(*), count(DISTINCT user_id) FROM orders WHERE event_id = 1").fetchone()
    return {
        "redis_remaining": None if remaining is None else int(remaining),
        "database_orders": orders,
        "duplicate_orders": orders - people,
    }


def run_round(session):
    status = call("POST", "/test/reset")
    if status != 200:
        sys.exit(f"重設失敗（{status}）。伺服器要用 TEST_MODE=1 啟動。")
    with tempfile.TemporaryDirectory() as folder:
        summary = Path(folder) / "summary.json"
        with peak_memory(session) as peak:
            subprocess.run(
                ["k6", "run", "--quiet", "--no-usage-report", "-e", f"BASE_URL={BASE_URL}", "-e", f"SUMMARY={summary}",
                 "bench/buy.js"],
                cwd=ROOT, check=True)
        result = json.loads(summary.read_text())
    return {**result, "peak_memory_mb": peak(), **stored()}


def machine():
    """What the numbers depend on, besides the code."""
    model = [line.partition(":")[2].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
             if line.startswith("model name")]
    return {
        "cpu": model[0] if model else "unknown",
        "cpu_count": os.cpu_count(),
        "k6": subprocess.run(["k6", "version"], capture_output=True, text=True, check=True).stdout.strip(),
        "commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip(),
    }


def main():
    parser = argparse.ArgumentParser(prog="bench/run.sh", description="壓測一版伺服器（會先清空訂單）")
    parser.add_argument("backend", choices=["django", "rust"])
    parser.add_argument("runs", type=int, help="跑幾輪，取中間值")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("次數至少要 1")

    RESULTS.mkdir(parents=True, exist_ok=True)
    result_path = RESULTS / f"{args.backend}.json"
    result_path.unlink(missing_ok=True)  # A failed run must not leave an older result behind.
    report = {"backend": args.backend, "started_at": datetime.now(timezone.utc).isoformat(), "machine": machine()}
    with server(args.backend, RESULTS / f"{args.backend}-server.log") as session:
        report["rounds"] = [run_round(session) for _ in range(args.runs)]
    correct = not any(problems(round_) for round_ in report["rounds"])
    report["median"] = middle(report["rounds"]) if correct else None

    result_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    text = table(report)
    print(text)
    if summary_file := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary_file, "a") as summary:
            summary.write(text + "\n")
    if not correct:
        sys.exit("壓測不通過：有一輪的結果不正確")


if __name__ == "__main__":
    main()
