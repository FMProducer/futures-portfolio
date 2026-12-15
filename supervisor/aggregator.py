"""PAPER Telegram summaries and confirmed recurring blockers. No exchange I/O."""
from contextlib import closing
import html
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from datetime import datetime
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
OBS = Path("reports/paper_swarm_continuous/observations.sqlite")
DELIVERY = Path("reports/paper_swarm_continuous/telegram_aggregator.sqlite")
QUEUE = Path("core/signals/telegram_queue")
FRESH = 150
CASH_SKIP = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3}) WARNING: .* "
    r"execution status: SKIPPED\. Message: Insufficient confirmed CASH\s*$"
)
DONE = re.compile(r" INFO: Rebalance #\d+ complete\.")
TICKER = re.compile(r"[A-Z0-9]{2,30}")

logger = logging.getLogger("Aggregator")


def snapshot(root, now):
    uri = (root / OBS).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        row = db.execute("SELECT ts, summary FROM observations ORDER BY ts DESC LIMIT 1").fetchone()
    if not row or not 0 <= now - row[0] <= FRESH:
        return None
    data = json.loads(row[1])
    if not isinstance(data.get("system"), dict) or any(
        "PM2 status unavailable" in str(err) for err in data.get("errors", ())
    ):
        return None
    return row[0], data


def format_summary(ts, data, active, allocated):
    system = data["system"]
    fields = [float(system["equity"]), float(data["reported_cumulative_net"]),
              float(data["reported_closed_net"]), float(system["cash"])]
    if not all(map(math.isfinite, fields)):
        raise ValueError("Non-finite snapshot metrics")
    equity, net, closed, cash = fields
    as_of = datetime.fromtimestamp(ts).astimezone().strftime("%H:%M %z")
    return (f"<b>Futures Portfolio · PAPER</b> ({as_of})\n"
            f"Боты со свежим сигналом: {active}/{allocated}\n"
            f"Equity (оценка): {equity:,.2f} USDT\n"
            f"Net по отчётам: {net:+,.2f} USDT (закрытые: {closed:+,.2f})\n"
            f"Свободный пул: {cash:,.2f} USDT\n"
            f"Сессий в истории: {int(data['session_count'])}")


def tail(path):
    with path.open("rb") as stream:
        end = stream.seek(0, os.SEEK_END)
        stream.seek(max(end - 64 * 1024, 0))
        data = stream.read(64 * 1024 + 1)
    if not data:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    if end > 64 * 1024:
        lines = lines[1:]
    if not data.endswith(b"\n"):
        lines = lines[:-1]
    return lines


def cash_attempts(lines, since, now):
    times = set()
    for line in reversed(lines):
        if DONE.search(line):
            break
        match = CASH_SKIP.fullmatch(line)
        if not match:
            continue
        stamp = datetime.strptime(match[1], "%Y-%m-%d %H:%M:%S").timestamp()
        if max(since, now - 300) <= stamp <= now + 1:
            # One attempt per logged second, not one per leg/action.
            times.add(stamp)
    return len(times)


class StatusAggregator:
    def __init__(self, root=ROOT):
        self.root = root

    def publish(self, db, key, now, text, cooldown=None):
        row = db.execute("SELECT ts FROM posted WHERE key = ?", (key,)).fetchone()
        if row and (cooldown is None or now - row[0] < cooldown):
            return False
        # Commit before the rename to prevent replay on a process restart.
        out = self.root / QUEUE
        out.mkdir(parents=True, exist_ok=True)
        suffix = uuid4().hex
        target = out / f"msg_{int(now * 1000)}_aggregator_{suffix}.json"
        staged = target.with_suffix(".tmp")
        staged.write_text(json.dumps({"type": "text", "text": text}, ensure_ascii=False), encoding="utf-8")
        try:
            with db:
                db.execute("INSERT OR REPLACE INTO posted VALUES (?, ?)", (key, now))
            try:
                staged.replace(target)
            except OSError:
                with db:
                    if row:
                        db.execute("UPDATE posted SET ts = ? WHERE key = ?", (row[0], key))
                    else:
                            raise
        finally:
            staged.unlink(missing_ok=True)
        logger.info("Queued %s", "PAPER summary" if key == "summary" else "PAPER repeat blocker")
        return True

    def tick(self, now=None):
        now = time.time() if now is None else now
        with (self.root / "config.json").open(encoding="utf-8-sig") as file:
            config = json.load(file)
        if config.get("telegram_enabled") is not True:
            return False
        interval = int(config.get("telegram_summary_interval_min", 60))
        if interval < 1:
            raise ValueError("telegram_summary_interval_min must be positive")
        record = snapshot(self.root, now)
        if not record:
            return False
        ts, data = record
        allocations = data["system"].get("allocations")
        if not isinstance(allocations, dict):
            return False
        states = {}
        for ticker in allocations:
            if not TICKER.fullmatch(ticker):
                continue
            try:
                path = self.root / "core" / f"paper_state_{ticker}.json"
                state = json.loads(path.read_text(encoding="utf-8"))
                age = now - float(state["last_update"])
                start = float(state["started_at"])
                if (state["base_ticker"] == ticker and 0 <= age <= FRESH and
                        math.isfinite(start) and 0 < start <= now):
                    states[ticker] = state
            except (OSError, KeyError, TypeError, ValueError):
                continue

        with closing(sqlite3.connect(self.root / DELIVERY, timeout=2)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS posted (key TEXT PRIMARY KEY, ts REAL NOT NULL)")
            db.execute("DELETE FROM posted WHERE key != 'summary' AND ts < ?", (now - 30 * 86400,))
            db.commit()
            summary = self.publish(db, "summary", now, format_summary(ts, data, len(states), len(allocations)),
                                   cooldown=interval * 60)
            for ticker, state in states.items():
                try:
                    start = float(state["started_at"])
                    cycles = int(state["rebalance_cycles"])
                    boundary = max(start, float(state.get("last_rebalance_completed_at") or 0))
                    if "cash_block_attempts" in state:
                        recent = {stamp for stamps in state["cash_block_attempts"].values() for stamp in stamps
                                  if max(boundary, now - 300) <= stamp <= now + 1}
                        count = len(recent)
                    else:
                        logfile = self.root / "core/logs" / f"paper_{ticker}.log"
                        count = cash_attempts(tail(logfile), boundary, now)
                    if count < 2:
                        continue
                    # Re-read identity after reading logs to avoid alerting on an obsolete cycle.
                    current = json.loads((self.root / "core" / f"paper_state_{ticker}.json").read_text(encoding="utf-8"))
                    if any(current.get(k) != state.get(k) for k in (
                        "started_at", "rebalance_cycles", "last_rebalance_completed_at", "cash_block_attempts"
                    )):
                        continue
                    self.publish(db, f"cash:{ticker}:{start}:{cycles}", now,
                                 f"⚠️ <b>{html.escape(ticker)} · PAPER</b>: "
                                 f"ребаланс #{cycles + 1} повторно пропущен. "
                                 "Недостаточно подтверждённых средств CASH.")
                except (OSError, sqlite3.Error, AttributeError, KeyError, TypeError, ValueError) as exc:
                    logger.warning("PAPER blocker check failed for %s: %s", ticker, type(exc).__name__)
        return summary

    def run(self):
        logger.info("PAPER Status Aggregator started (local observer, Telegram queue).")
        while True:
            try:
                self.tick()
            except (OSError, sqlite3.Error, KeyError, TypeError, ValueError) as exc:
                logger.warning("PAPER summary skipped: %s", type(exc).__name__)
            time.sleep(20)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
    StatusAggregator().run()
