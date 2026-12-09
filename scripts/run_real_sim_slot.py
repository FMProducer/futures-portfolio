"""Run one Futures Portfolio REAL execution loop against a local simulated exchange."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import importlib
import json
import logging
import os
from pathlib import Path
import re
import stat
import time
from types import SimpleNamespace
from unittest.mock import patch

from filelock import FileLock

CHECKOUT = Path(__file__).resolve().parents[1]
PUBLIC_ORIGIN = "https://fapi.binance.com"
ORDER_FAULTS = ("ack_timeout", "partial", "reject", "status_timeout")
BLOCKED_ENV = ("BINANCE_API_KEY", "BINANCE_SECRET_KEY", "TELEGRAM_BOT_TOKEN")
REPLAY_BID, REPLAY_ASK = Decimal("99.99"), Decimal("100.01")
CLOSE_QUOTE_RETRY_DELAYS = (1, 2, 4)
CLOCK_SAMPLE_RTT_MS = 1000
CLOCK_SAMPLE_SKEW_MS = 5000
CLOCK_SAMPLE_TTL_MS = 15000
CLOCK_ERROR_MARGIN_MS = 101  # timestamp precision plus bounded short-term clock drift


class Finished(BaseException):
    """Stop only between loop sleeps; do not cancel an in-flight simulated order."""


class QuoteFreshnessError(ValueError):
    def __init__(self, quote_ms, observed_ms, offset=(0, 0)):
        self.measurement = quote_timing(quote_ms, observed_ms, offset)
        low, high = self.measurement["exchange_age_interval_ms"]
        self.reason = "future" if low < -2000 else "stale"
        super().__init__(f"{self.reason} public quote; no orders permitted "
                         f"(quote_ms={quote_ms}, observed_utc_ms={observed_ms:.3f}, "
                         f"observer_minus_quote_ms={self.measurement['observer_minus_quote_ms']:+.3f}, "
                         f"exchange_age_ms=[{low:+.3f},{high:+.3f}])")

    def evidence(self):
        return {"reason": self.reason, **self.measurement}


def quote_timing(quote_ms, observed_ms, offset):
    raw = observed_ms - quote_ms
    return {"quote_ms": quote_ms, "observed_utc_ms": observed_ms,
            "observer_minus_quote_ms": raw, "exchange_offset_interval_ms": list(offset),
            "exchange_age_interval_ms": [raw + offset[0], raw + offset[1]]}


class SilentNotifier:
    def __init__(self, *args, **kwargs):
        self.events = []

    async def send_message(self, message):
        self.events.append(message)

    async def send_alert(self, title, message):
        await self.send_message(f"{title}: {message}")

    async def close(self):
        return None


@dataclass(frozen=True)
class Paths:
    root: Path
    config: Path
    strategy: Path
    wallet: Path
    exchange: Path
    evidence: Path


def _safe_components(root, destination):
    current = root
    for part in destination.relative_to(root).parts:
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        flags = getattr(info, "st_file_attributes", 0)
        if stat.S_ISLNK(info.st_mode) or flags & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"reparse point refused: {current.name}")
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise ValueError(f"linked file refused: {current.name}")


def run_paths(checkout, run_id, symbol):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", run_id, re.ASCII):
        raise ValueError("invalid run ID")
    if not re.fullmatch(r"[A-Z0-9]{2,20}USDT", symbol, re.ASCII):
        raise ValueError("exactly one uppercase USDT futures symbol is required")
    root = checkout / "reports" / "real_sim_slots" / run_id
    paths = Paths(root, root / "config.json", root / "core" / f"real_state_{symbol}.json",
                  root / "core" / f"shadow_state_{symbol}.json", root / "exchange.json",
                  root / "evidence.jsonl")
    for p in (paths.config, paths.strategy, paths.wallet, paths.exchange, paths.evidence,
              root / "metadata.json", root / "worker.log", root.parent / "slot.lock"):
        _safe_components(checkout, p)
    return paths


def synthetic_config(symbol, profile="single-leg"):
    return {
        "base_ticker": symbol, "paper_mode": False, "testnet": False,
        "max_bots": 1, "paper_mode_bots": 0, "funding_model": "signed_actual",
        "telegram_enabled": False, "max_drawdown_limit": 100.0,
        "limit_order_enabled": False, "min_notional_usdt": 5,
        "portfolios": [{"initial_capital": 1000, "cash_reserve_usdt": 5000,
                        "check_interval_sec": 2, "fuse_enabled": False,
                        "targets": {"BASE_LONG": {"share": .25, "leverage": 3},
                                    "BASE_SHORT": {"share": .25 if profile == "hedge" else 0, "leverage": 3},
                                    "VIRTUAL": {"share": .5 if profile == "hedge" else .75, "leverage": 1}}}],
    }


def assert_linked_checkout(checkout):
    marker = checkout / ".git"
    if not marker.is_file() or not marker.read_text(encoding="utf-8").startswith("gitdir: "):
        raise ValueError("use a dedicated linked worktree, not the primary checkout")


def init_paths(paths, symbol, resume, profile, mode="replay"):
    config = synthetic_config(symbol, profile)
    body = json.dumps(config, sort_keys=True, indent=2).encode("utf-8")
    marker = paths.root / "metadata.json"
    ident = {"role": "local-real-sim-slot-v1", "symbol": symbol, "mode": mode,
             "config_sha256": hashlib.sha256(body).hexdigest()}
    if resume:
        if not marker.is_file() or json.loads(marker.read_text(encoding="utf-8")) != ident:
            raise ValueError("refusing resume: run identity does not match")
        if paths.config.read_bytes() != body or not all(p.is_file() for p in
                    (paths.strategy, paths.wallet, paths.exchange)):
            raise ValueError("refusing resume: changed config or incomplete state")
        # Check also derived WAL/SQLite/log paths before the core can reopen them.
        for folder, dirs, files in os.walk(paths.root, followlinks=False):
            for name in dirs + files:
                _safe_components(paths.root, Path(folder) / name)
    else:
        paths.root.mkdir(parents=False, exist_ok=False)
        paths.strategy.parent.mkdir()
        paths.config.write_bytes(body)
        marker.write_text(json.dumps(ident), encoding="utf-8")
    return config


class MarketFeed:
    def __init__(self, symbol, exchange, clock, mode, feed_fault_at=0, client=None, *, calibrate=False, monotonic=time.monotonic):
        self.symbol, self.exchange, self.clock = symbol, exchange, clock
        self.mode, self.feed_fault_at, self.client = mode, feed_fault_at, client
        self.polls = self.quotes = self.interruptions = self.errors = 0
        self.calibrate, self.monotonic = calibrate, monotonic
        self.clock_sample = None

    def _get(self, path, **params):
        if path not in ("/fapi/v1/ticker/bookTicker", "/fapi/v1/klines", "/fapi/v1/time"):
            raise ValueError("non-public path refused")
        parameters = {} if path == "/fapi/v1/time" else {"symbol": self.symbol, **params}
        r = self.client.get(PUBLIC_ORIGIN + path, params=parameters,
                            timeout=(3, 5), allow_redirects=False, headers={"Cache-Control": "no-cache"})
        if r.status_code != 200:
            raise ValueError(f"public quote HTTP status {r.status_code}")
        return r.json()

    def _sample_clock(self):
        monotonic_start = self.monotonic()*1000
        local_start = self.clock()*1000
        response = self._get("/fapi/v1/time")
        local_end = self.clock()*1000
        monotonic_end = self.monotonic()*1000
        rtt = monotonic_end - monotonic_start
        server = response.get("serverTime") if isinstance(response, dict) else None
        if type(server) is not int or server <= 0 or not 0 <= rtt <= CLOCK_SAMPLE_RTT_MS:
            raise ValueError("unusable public exchange time response or excessive RTT")
        low = server - local_end - CLOCK_ERROR_MARGIN_MS
        high = server - local_start + CLOCK_ERROR_MARGIN_MS
        if (abs(local_end-local_start-rtt) > 100 or
                not -CLOCK_SAMPLE_SKEW_MS <= low <= high <= CLOCK_SAMPLE_SKEW_MS):
            raise ValueError("public exchange clock skew or local clock jump outside bounds")
        self.clock_sample = (monotonic_end, local_end, (low, high))

    def _prepare_clock(self):
        if not self.calibrate:
            return
        if self.clock_sample is not None:
            monotonic_end, local_end, _ = self.clock_sample
            elapsed = self.monotonic()*1000 - monotonic_end
            if (0 <= elapsed <= CLOCK_SAMPLE_TTL_MS
                    and abs(self.clock()*1000-local_end-elapsed) <= 100):
                return
        self.clock_sample = None
        self._sample_clock()

    def _book(self):
        self._prepare_clock()
        quote = self._get("/fapi/v1/ticker/bookTicker")
        if not isinstance(quote, dict) or quote.get("symbol") != self.symbol:
            raise ValueError("unexpected public market response")
        return int(quote["time"]), quote["bidPrice"], quote["askPrice"]

    def _install_book(self, book):
        quote_ms, bid, ask = book
        observed_ms = self.clock() * 1000
        if self.calibrate:
            if self.clock_sample is None:
                raise ValueError("no validated exchange clock")
            monotonic_end, local_end, offset = self.clock_sample
            elapsed = self.monotonic()*1000 - monotonic_end
            if not (0 <= elapsed <= CLOCK_SAMPLE_TTL_MS and abs(observed_ms-local_end-elapsed) <= 100):
                raise ValueError("public exchange clock sample expired or local clock shifted")
        else:
            offset = (0, 0)
        seen = quote_timing(quote_ms, observed_ms, offset)
        low, high = seen["exchange_age_interval_ms"]
        if not -2000 <= low <= high <= 15000:
            raise QuoteFreshnessError(quote_ms, observed_ms, offset)
        self.exchange.set_quote(bid, ask)
        return seen

    def _live(self, limit):
        rows = self._get("/fapi/v1/klines", interval="1m", limit=limit)
        if not isinstance(rows, list):
            raise ValueError("unexpected public market response")
        # Candle closeTime is a scheduled boundary, not the timestamp of a book event.
        return rows, self._book()

    async def close_quote(self):
        self.exchange.clear_quote()
        if self.mode == "live":
            book = await asyncio.to_thread(self._book)
        else:
            book = int(self.clock()*1000), REPLAY_BID, REPLAY_ASK
        return self._install_book(book)

    async def klines(self, symbol, interval, limit):
        if symbol != self.symbol or interval != "1m" or type(limit) is not int or not 1 <= limit <= 1500:
            raise ValueError("feed is restricted to this symbol and one-minute bars")
        self.polls += 1
        self.exchange.clear_quote()
        if self.polls == self.feed_fault_at:
            self.interruptions += 1
            raise TimeoutError("simulated public feed interruption")
        try:
            if self.mode == "live":
                rows, book = await asyncio.to_thread(self._live, limit)
                self._install_book(book)
            else:
                end = int(self.clock()) // 60 * 60000
                rows = [[end - 60000*i, 100, 100, 100, 100, 1] for i in range(limit-1, -1, -1)]
                self.exchange.set_quote(REPLAY_BID, REPLAY_ASK)
        except Exception:
            self.errors += 1
            raise
        self.quotes += 1
        return rows


class TestClock:
    def __init__(self, mode, seconds, now=time.time):
        self.mode = mode
        start = now()
        self.current = int(start) // 60 * 60 + 10
        self.end = (self.current if mode == "replay" else start) + seconds
        self.now = now

    def time(self):
        return self.current if self.mode == "replay" else self.now()

    async def sleep(self, duration):
        if duration >= 86400:
            raise Finished("blocked")
        remaining = self.end - self.time()
        if remaining <= 0:
            raise Finished("window_complete")
        if self.mode == "replay":
            # Jump to a known next closed-minute boundary plus cache-settlement margin.
            self.current += max(float(duration), 60)
        else:
            await asyncio.sleep(min(duration, remaining))
            if self.time() >= self.end:
                raise Finished("window_complete")


async def replace_proc_stop(*args, **kwargs):
    raise Finished("core_stop")


@contextmanager
def isolated_core(clock):
    # Both core.main and core.notifier call load_dotenv at import time.
    import dotenv
    with ExitStack() as stack:
        stack.enter_context(patch.object(dotenv, "load_dotenv", return_value=False))
        m = importlib.import_module("core.main")
        allocation = importlib.import_module("core.real_allocation")
        stack.enter_context(patch.object(m, "TelegramNotifier", SilentNotifier))
        stack.enter_context(patch.object(m, "emit_signal", lambda *a, **k: None))
        stack.enter_context(patch.object(m, "self_kill_pm2", replace_proc_stop))
        for module in (m, allocation):
            binding = SimpleNamespace(**{**vars(time), "time": clock.time})
            stack.enter_context(patch.object(module, "time", binding))
        async_api = SimpleNamespace(**{**vars(asyncio), "sleep": clock.sleep})
        stack.enter_context(patch.object(m, "asyncio", async_api))
        yield m, allocation


def private_environment_is_clear():
    if any(os.environ.get(key) for key in BLOCKED_ENV):
        raise ValueError("private credentials present in inherited environment; launch refused")


def record(paths, key, payload):
    item = {"type": key, "timestamp_utc_epoch": time.time(), **payload}
    with paths.evidence.open("a", encoding="utf-8") as file:
        file.write(json.dumps(item, default=str) + "\n")


def public_symbol_increments(client, symbol):
    """Read only the increments the local adapter can faithfully represent."""
    response = client.get(PUBLIC_ORIGIN + "/fapi/v1/exchangeInfo", timeout=(3, 5),
                          allow_redirects=False, headers={"Cache-Control": "no-cache"})
    if response.status_code != 200:
        raise ValueError(f"public symbol metadata HTTP status {response.status_code}")
    payload = response.json()
    try:
        row, = (r for r in payload["symbols"] if r["symbol"] == symbol)
        if (row["status"], row["quoteAsset"], row["marginAsset"]) != ("TRADING", "USDT", "USDT"):
            raise ValueError("symbol is not an active USDT-margined contract")
        fields = {}
        for kind, field in (("PRICE_FILTER", "tickSize"), ("LOT_SIZE", "stepSize"),
                            ("MARKET_LOT_SIZE", "stepSize"), ("MIN_NOTIONAL", "notional")):
            value, = (f[field] for f in row["filters"] if f["filterType"] == kind)
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
                raise ValueError("invalid symbol filter")
            fields[kind] = Decimal(value)
        tick, lot, market, minimum = (fields[k] for k in (
            "PRICE_FILTER", "LOT_SIZE", "MARKET_LOT_SIZE", "MIN_NOTIONAL"))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("missing or invalid public symbol filters") from exc
    if tick <= 0 or lot <= 0 or lot != market or minimum != 5:
        raise ValueError("public symbol filters unsupported by the local adapter")
    return {"tick_size": str(tick), "step_size": str(lot)}



def exchange_adapter(symbol, path, clock, fault, fault_order, **increments):
    from core.real_sim_exchange import SimExchange

    class Adapter(SimExchange):
        attempted = 0

        def futures_create_order(self, **params):
            self.attempted += 1
            if fault and self.attempted == fault_order:
                self.arm_fault(fault)
            return super().futures_create_order(**params)

    return Adapter(symbol, path, starting_cash="6000", clock=clock.time, **increments)


def all_flat(snapshot):
    return all(Decimal(p["qty"]) == 0 for p in snapshot["positions"].values())


def confirmed_orders(snapshot):
    return {cid for cid, order in snapshot["orders"].items()
            if Decimal(order["executedQty"]) > 0 and snapshot["trades"].get(cid)}


async def order_witness(exchange, state, symbol):
    out = {}
    for key in (state.get("rebalance_inflight") or {}).get("actions", ()):
        cid = key.get("client_order_id")
        if cid:
            try:
                out[cid] = await exchange.get_order_by_client_id(symbol, cid)
            except (ValueError, KeyError, TimeoutError) as error:
                out[cid] = {"unconfirmed": type(error).__name__}
    return out


def verify_ledger(snapshot, wallet, symbol):
    cash = Decimal("6000") + sum((Decimal(t["realizedPnl"]) - Decimal(t["commission"])
                                  for order in snapshot["trades"].values() for t in order.values()), Decimal(0))
    position_gap = {leg: str(Decimal(p["qty"]) - abs(Decimal(str(wallet["positions"][f"{symbol}_{leg}"]))))
                    for leg, p in snapshot["positions"].items()}
    cash_gap = Decimal(snapshot["wallet"]) - Decimal("5000") - Decimal(str(wallet["balance"]))
    return {"exchange_receipts_match": cash == Decimal(snapshot["wallet"]),
            "shadow_cash_gap": str(cash_gap), "shadow_position_gap": position_gap,
            "matches": cash == Decimal(snapshot["wallet"]) and abs(cash_gap) <= Decimal("0.00000001")
                       and all(abs(Decimal(q)) <= Decimal("0.00000001") for q in position_gap.values())}


def _logger(path):
    logger = logging.Logger("REAL-SIM")
    logger.addHandler(logging.FileHandler(path, encoding="utf-8"))
    return logger


async def refresh_close_quote(feed, paths, logger, sleep=asyncio.sleep):
    # Retry only public quote acquisition. Never retry a close submission with an unknown outcome.
    delays = (*CLOSE_QUOTE_RETRY_DELAYS, None)
    for attempt, delay in enumerate(delays, 1):
        try:
            seen = await feed.close_quote()
        except Exception as error:
            info = error.evidence() if isinstance(error, QuoteFreshnessError) else {}
            record(paths, "close_quote_attempt", {"attempt": attempt, "accepted": False,
                                                    "error_type": type(error).__name__, **info})
            logger.warning("Close quote attempt %s/%s rejected: %s", attempt, len(delays), error)
            if delay is None:
                return False
            await sleep(delay)
        else:
            record(paths, "close_quote_attempt", {"attempt": attempt, "accepted": True, **seen})
            return True


async def run_worker(args, paths, config, clock, client):
    increments = public_symbol_increments(client, args.symbol) if args.mode == "live" else {}
    if args.resume and increments:
        previous = json.loads(paths.evidence.read_text(encoding="utf-8").splitlines()[0])
        if previous.get("public_symbol_increments") != increments:
            raise ValueError("refusing live resume: missing or changed public symbol increments")
    exchange = exchange_adapter(args.symbol, paths.exchange, clock, args.fault, args.fault_order, **increments)
    before = confirmed_orders(exchange.snapshot())
    feed = MarketFeed(args.symbol, exchange, clock.time, args.mode, args.feed_fault_at, client, calibrate=args.mode == "live")
    exchange.get_futures_klines = feed.klines
    logger = _logger(paths.root / "worker.log")
    state, wallet = str(paths.strategy), str(paths.wallet)
    record(paths, "start", {"mode": args.mode, "symbol": args.symbol, "fault": args.fault,
                           "fault_order": args.fault_order, "resume": args.resume,
                           "profile": args.profile, "public_symbol_increments": increments})
    try:
        with isolated_core(clock) as (module, allocation):
            if not args.resume:
                await allocation.prepare(exchange, paths.root, args.symbol, config)
            try:
                await module.rebalance_loop(exchange, str(paths.config), state, wallet, logger,
                                            ticker_override=args.symbol, paper_mode_override=False)
            except Finished as exc:
                result = str(exc)
            else:
                result = "core_returned"
            current = json.loads(paths.strategy.read_text(encoding="utf-8"))
            unresolved = bool(current.get("startup_blocked") or current.get("rebalance_inflight"))
            witness = await order_witness(exchange, current, args.symbol) if unresolved else {}
            after_open = confirmed_orders(exchange.snapshot())
            if args.close and after_open and not unresolved and result == "window_complete":
                if await refresh_close_quote(feed, paths, logger):
                    await module.emergency_stop(exchange, str(paths.config), state, wallet, logger,
                                                ticker_override=args.symbol, paper_mode=False)
                    exchange.stop()
                    current = json.loads(paths.strategy.read_text(encoding="utf-8"))
                    unresolved = bool(current.get("startup_blocked") or current.get("rebalance_inflight"))
                    closed = (current.get("live_close", {}).get("status") == "complete"
                              and all_flat(exchange.snapshot()) and not await exchange.get_open_orders())
                    result = "closed" if closed else "closure_unconfirmed"
                else:
                    result = "close_quote_unavailable"
                    unresolved = True
                    logger.critical("No fresh public quote after bounded retries; simulated position retained")
            elif not after_open and not unresolved:
                result = "no_orders" if feed.quotes else "no_quotes"
        snapshot = exchange.snapshot()
        shadow = json.loads(paths.wallet.read_text(encoding="utf-8"))
        reconciliation = verify_ledger(snapshot, shadow, args.symbol)
        record(paths, "finish", {"result": result, "unresolved": unresolved, "quotes": feed.quotes,
                                "interruptions": feed.interruptions, "feed_errors": feed.errors,
                                "polls": feed.polls, "exchange": snapshot, "order_witness": witness,
                                "reconciliation": reconciliation,
                                "confirmed_orders_before": len(before),
                                "new_confirmed_orders": len(confirmed_orders(snapshot) - before)})
        if unresolved or not reconciliation["matches"]:
            return 2
        if not (confirmed_orders(snapshot) - before):
            return 2
        return 0 if result in (("closed",) if args.close else ("window_complete", "closed")) else 2
    except Exception as exc:
        record(paths, "error", {"error_type": type(exc).__name__, "exchange": exchange.snapshot()})
        raise
    finally:
        for handler in logger.handlers:
            handler.close()


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--run-id", required=True)
    cli.add_argument("--symbol", required=True)
    cli.add_argument("--mode", choices=("replay", "live"), default="replay")
    cli.add_argument("--seconds", type=int, default=120)
    cli.add_argument("--fault", choices=ORDER_FAULTS)
    cli.add_argument("--fault-order", type=int, default=1)
    cli.add_argument("--feed-fault-at", type=int, default=0)
    cli.add_argument("--resume", action="store_true")
    cli.add_argument("--close", action="store_true")
    cli.add_argument("--profile", choices=("single-leg", "hedge"), default="single-leg")
    return cli


def main(argv=None, checkout=CHECKOUT):
    args = parser().parse_args(argv)
    try:
        long_live = (args.mode == "live" and args.close and not args.resume
                     and not args.fault and not args.feed_fault_at)
        max_seconds = 7200 if long_live else 900
        if not (1 <= args.seconds <= max_seconds and 1 <= args.fault_order <= 100
                and 0 <= args.feed_fault_at <= 100):
            raise ValueError("seconds or fault index outside simulation bounds")
        if args.resume and (args.fault or args.feed_fault_at):
            raise ValueError("resume cannot silently inject a new fault")
        private_environment_is_clear()
        assert_linked_checkout(checkout)
        paths = run_paths(checkout, args.run_id, args.symbol)
        if not args.resume:
            paths.root.parent.mkdir(parents=True, exist_ok=True)
        with ExitStack() as stack:
            # A different run ID or ticker must not create another concurrent simulated slot.
            stack.enter_context(FileLock(paths.root.parent / "slot.lock", timeout=0))
            config = init_paths(paths, args.symbol, args.resume, args.profile, args.mode)
            client = None
            if args.mode == "live":
                import requests
                client = stack.enter_context(requests.Session())
                client.trust_env = False
            return asyncio.run(run_worker(args, paths, config, TestClock(args.mode, args.seconds), client))
    except Exception as exc:
        # Keep terminal output bounded, avoiding tracebacks that may include local paths.
        print(f"REAL-SIM refused or failed: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
