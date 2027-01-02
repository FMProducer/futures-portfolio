"""Owner-approved practical MANUAL MARKET entry contract for TRUSTUSDT (isolated stand).

This module is reachable only through the explicit operator path. It keeps the
legacy fail-closed REAL boundary unchanged for automatic and direct workers.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from pathlib import Path
from uuid import uuid4
import asyncio
import hashlib
import json
import logging
import math
import time

from filelock import FileLock, Timeout

from core import funding, profit_budget, real_allocation, share_trail
from core.calculator import book_vwap
from core.executor import PortfolioExecutor
from core.funding import json_decimal

logger = logging.getLogger(__name__)

MANUAL_TICKER = "TRUSTUSDT"
VERSION = "trust-practical-market-v1"
BOOK_MAX_AGE_SEC = 5.0
ADVERSE_MOVE = Decimal("0.01")
MIN_FEE_RATE = Decimal("0.001")
DEFAULT_STEP = Decimal("0.001")
_LEG_ORDER = (("BASE_LONG", "LONG", "BUY", "asks"),
              ("BASE_SHORT", "SHORT", "SELL", "bids"))


class ManualMarketError(ValueError):
    pass


class ManualMarketBlocked(ManualMarketError):
    pass



# No actual enrollment is made here. These code-only seams must be enrolled
# independently under owner control, never from config, env, CLI or envelope.
def manual_execution_scope():
    return "OWNER_MANUAL_REAL"

def enrolled_owner_public_key(scope):
    raise ManualMarketError("Owner signing key not enrolled; REAL refused")

def enrolled_dedicated_real_connector(scope, role):
    raise ManualMarketError("Dedicated REAL provider not enrolled; REAL refused")

def _scope_venue():
    scope = manual_execution_scope()
    if scope == "OWNER_MANUAL_REAL":
        return scope, "BINANCE_USDT_M"
    if scope == "SIMULATED_ONLY":
        return scope, "SIMULATED_USDT_M"
    raise ManualMarketError("Unknown manual execution route")

def dedicated_real_connector(config, role, expected_account_key=None):
    """Construct only; enrolled provider may not perform I/O in this factory."""
    if role not in ("OPEN", "MANAGER", "WORKER", "STOP", "STOP_CHILD"):
        raise ManualMarketError("Unknown dedicated REAL role")
    scope, _ = _scope_venue()
    connector = enrolled_dedicated_real_connector(scope, role)
    if getattr(connector, "testnet", None) is not False or config.get("testnet", True) is not False:
        raise ManualMarketError("Dedicated REAL venue mismatch")
    key = real_allocation.account_key(connector)
    if expected_account_key is not None and key != expected_account_key:
        raise ManualMarketError("Dedicated REAL account binding mismatch")
    return connector

def verify_owner_manual_approval(envelope):
    """Only trusted, independently enrolled Ed25519 public key; no embedded key."""
    from Crypto.Signature import eddsa
    doc = envelope["document"]
    scope, venue = _scope_venue()
    if doc.get("execution_scope") != scope or doc.get("venue") != venue:
        raise ManualMarketError("Owner approval execution route mismatch")
    key = enrolled_owner_public_key(scope)
    if not isinstance(key, bytes) or len(key) != 32:
        raise ManualMarketError("Owner signing key invalid")
    if doc.get("owner_principal") != hashlib.sha256(key).hexdigest():
        raise ManualMarketError("Owner principal mismatch")
    sig = envelope.get("signature")
    if not isinstance(sig, str) or len(sig) != 128:
        raise ManualMarketError("Invalid owner signature")
    try:
        payload = json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        eddsa.new(eddsa.import_public_key(key), "rfc8032").verify(payload, bytes.fromhex(sig))
    except (ValueError, TypeError) as error:
        raise ManualMarketError("Invalid owner signature") from error
    return True


_APPROVAL_SOURCES = (
    "core/manual_market.py", "supervisor/operator_real.py", "supervisor/swarm_manager.py",
    "core/executor.py", "core/real_allocation.py", "core/connector.py", "core/main.py",
    "core/calculator.py", "core/bank_pilot_roles.py", "core/notifier.py", "core/pm2_status.py",
    "core/live_close.py", "scanner/rank_tickers.py", "supervisor/supervisor_service.py",
)


def approval_source_pins():
    root = Path(__file__).resolve().parents[1]
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in _APPROVAL_SOURCES}


def approval_claim_path(root):
    return Path(root) / "core" / "manual_market_approval_TRUSTUSDT.json"


def _approval_check(envelope, root, config_path, ticker, paper_binding,
                    account_key=None, *, registered=False):
    if not isinstance(envelope, dict) or set(envelope) != {"document", "signature"}:
        raise ManualMarketError("Explicit owner approval envelope required")
    doc = envelope["document"]
    fields = {"scope", "execution_scope", "decision_id", "root", "ticker", "account_key",
              "owner_principal", "venue",
              "config_sha256", "source_sha256", "paper_binding", "issued_ms", "expires_ms"}
    if (type(doc) is not dict or set(doc) != fields
            or doc["scope"] != "TRUST_MANUAL_ONE_USE"
            or (doc["execution_scope"], doc["venue"]) != _scope_venue()
            or Path(config_path).resolve() != Path(root).resolve() / "config.json"
            or type(doc["decision_id"]) is not str or not doc["decision_id"]
            or doc["root"] != str(Path(root).resolve())):
        raise ManualMarketError("Owner approval scope/refused")
    if ticker != MANUAL_TICKER or doc["ticker"] != ticker:
        raise ManualMarketError("Foreign manual pilot ticker refused")
    now = time.time_ns() // 1_000_000
    if (type(doc["issued_ms"]) is not int or type(doc["expires_ms"]) is not int
            or not doc["issued_ms"] <= now < doc["expires_ms"] <= doc["issued_ms"] + 120000):
        raise ManualMarketError("Owner approval expired or invalid")
    if (type(doc["account_key"]) is not str or len(doc["account_key"]) != 64
            or (account_key is not None and doc["account_key"] != account_key)
            or doc["source_sha256"] != approval_source_pins()
            or doc["paper_binding"] != paper_binding):
        raise ManualMarketError("Owner approval source/account/PAPER binding mismatch")
    if not registered and doc["config_sha256"] != config_digest(config_path):
        raise ManualMarketError("Owner approval config binding mismatch")
    if registered and config_digests(config_path)["config"].get("live_swarm") != [ticker]:
        raise ManualMarketError("Owner approval REAL registration mismatch")
    if verify_owner_manual_approval(envelope) is not True:
        raise ManualMarketError("Owner approval not independently verified")
    return doc


def _durable_claim(root, envelope):
    import os
    path = approval_claim_path(root)
    raw = json.dumps(envelope, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    try:
        with path.open("xb") as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
    except FileExistsError as error:
        raise ManualMarketError("Manual approval already consumed; no repeat") from error
    return hashlib.sha256(raw).hexdigest()


def _verify_claim(root, approval_sha):
    path = approval_claim_path(root)
    raw = path.read_bytes()
    if type(approval_sha) is not str or hashlib.sha256(raw).hexdigest() != approval_sha:
        raise ManualMarketError("Durable owner approval claim mismatch")
    return json.loads(raw)


def _exclusive_json(path, record, refused):
    import os
    raw = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    try:
        with path.open("xb") as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
    except FileExistsError as error:
        raise ManualMarketError(refused) from error
    return hashlib.sha256(raw).hexdigest()

def worker_start_path(root):
    return Path(root) / "core" / "manual_market_worker_start_TRUSTUSDT.json"

def worker_consume_path(root):
    return Path(root) / "core" / "manual_market_worker_consume_TRUSTUSDT.json"

def worker_ready_path(root):
    return Path(root) / "core" / "manual_market_worker_ready_TRUSTUSDT.json"

def _worker_binding(root, config_path, ticker, connector, attempt, envelope, paper_binding):
    doc = _approval_check(envelope, root, config_path, ticker, paper_binding,
                          real_allocation.account_key(connector), registered=True)
    return {"root": str(Path(root).resolve()), "ticker": ticker, "owner_id": attempt["owner_id"],
            "attempt_id": attempt["attempt_id"], "approval_sha256": attempt["approval_sha256"],
            "account_key": attempt["account_key"], "owner_principal": doc["owner_principal"],
            "venue": doc["venue"], "execution_scope": doc["execution_scope"],
            "source_sha256": approval_source_pins(), "config_sha256": config_digest(config_path),
            "paper_binding": paper_binding, "expires_ms": doc["expires_ms"]}

def claim_manual_worker_start(root, config_path, ticker, connector, manual_admission, paper_binding):
    import secrets
    attempt = verify_worker_admission(root, config_path, ticker, connector, manual_admission)
    envelope = _verify_claim(root, attempt.get("approval_sha256"))
    binding = _worker_binding(root, config_path, ticker, connector, attempt, envelope, paper_binding)
    token = secrets.token_hex(32)
    rec = {**binding, "token_sha256": hashlib.sha256(token.encode("ascii")).hexdigest(),
           "started_ms": time.time_ns() // 1_000_000}
    _exclusive_json(worker_start_path(root), rec, "Manual worker start already consumed; no automatic recovery")
    return token

async def consume_manual_worker_start(root, config_path, ticker, connector, token, observe_paper):
    """Called by actual worker CLI before connection verification or strategy effects."""
    import os,re
    root = Path(root)
    if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{64}", token):
        raise ManualMarketError("Manual worker launch token required")
    if worker_consume_path(root).exists() or worker_ready_path(root).exists():
        raise ManualMarketError("Manual worker already consumed; reconciliation required")
    rec_raw = worker_start_path(root).read_bytes()
    rec = json.loads(rec_raw)
    if rec.get("token_sha256") != hashlib.sha256(token.encode("ascii")).hexdigest():
        raise ManualMarketError("Manual worker launch token mismatch")
    attempt = verify_worker_admission(root, config_path, ticker, connector,
        {"owner_id": rec.get("owner_id"), "attempt_id": rec.get("attempt_id")})
    envelope = _verify_claim(root, attempt["approval_sha256"])
    if not callable(observe_paper):
        raise ManualMarketError("Exact PAPER binding observation required")
    binding = _worker_binding(root, config_path, ticker, connector, attempt, envelope,
                              await observe_paper())
    if (set(rec) != set(binding) | {"token_sha256", "started_ms"}
            or any(rec[k] != v for k,v in binding.items())
            or type(rec["started_ms"]) is not int
            or not rec["started_ms"] <= time.time_ns() // 1_000_000 < rec["expires_ms"]
            or worker_start_path(root).read_bytes() != rec_raw):
        raise ManualMarketError("Manual worker launch binding mismatch/expired")
    consumed = {**rec, "start_sha256": hashlib.sha256(rec_raw).hexdigest(),
                "pid": os.getpid(), "consumed_ms": time.time_ns() // 1_000_000}
    digest = _exclusive_json(worker_consume_path(root), consumed,
                             "Manual worker already consumed; reconciliation required")
    return digest

def acknowledge_manual_worker(root, consume_sha):
    import os
    raw = worker_consume_path(root).read_bytes()
    rec = json.loads(raw)
    if hashlib.sha256(raw).hexdigest() != consume_sha or rec.get("pid") != os.getpid():
        raise ManualMarketError("Manual worker receipt owner mismatch")
    _exclusive_json(worker_ready_path(root),
        {"consume_sha256": consume_sha, "pid": rec["pid"], "owner_id": rec["owner_id"],
         "account_key": rec["account_key"], "ready_ms": time.time_ns() // 1_000_000},
        "Manual worker READY already recorded")
    return rec

def verify_manual_worker_ready(root, owner):
    start_raw = worker_start_path(root).read_bytes()
    consume_raw = worker_consume_path(root).read_bytes()
    ready = json.loads(worker_ready_path(root).read_bytes())
    rec = json.loads(consume_raw)
    issued = json.loads(start_raw)
    if (any(rec.get(k) != v for k,v in issued.items())
            or rec.get("start_sha256") != hashlib.sha256(start_raw).hexdigest()
            or ready.get("consume_sha256") != hashlib.sha256(consume_raw).hexdigest()
            or ready.get("owner_id") != rec.get("owner_id") or rec.get("owner_id") != owner["id"]
            or ready.get("account_key") != rec.get("account_key") or rec.get("account_key") != owner["account_key"]
            or ready.get("pid") != rec.get("pid") or type(rec.get("pid")) is not int or rec["pid"] <= 0):
        raise ManualMarketError("Manual worker READY binding mismatch")
    return ready


def _dec(value, label):
    if isinstance(value, bool):
        raise ManualMarketError(f"Invalid {label}")
    try:
        out = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ManualMarketError(f"Invalid {label}") from error
    if not out.is_finite():
        raise ManualMarketError(f"Non-finite {label}")
    return out


def _canonical_json_digest(value):
    try:
        payload = json.dumps(value, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ManualMarketError(f"Manual market config canonicalization failed: {error}") from error
    return hashlib.sha256(payload).hexdigest()


def _config_document(path):
    try:
        raw = Path(path).read_bytes()
    except OSError as error:
        raise ManualMarketError(f"Manual market config unavailable: {error}") from error
    try:
        config = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ManualMarketError(f"Manual market config invalid: {error}") from error
    if not isinstance(config, dict) or not config:
        raise ManualMarketError("Manual market config must be a non-empty JSON object")
    return raw, config


def validate_paper_tickers(config):
    tickers = config.get("tickers")
    max_paper = config.get("paper_mode_bots")
    if (not isinstance(tickers, list)
            or isinstance(max_paper, bool) or not isinstance(max_paper, int) or max_paper < 0
            or len(tickers) > max_paper):
        raise ManualMarketError("Manual market config PAPER tickers nonstandard")
    if any(not isinstance(ticker, str) or not ticker.isascii() or not ticker.isalnum()
           or not ticker.endswith("USDT") or ticker != ticker.upper() for ticker in tickers):
        raise ManualMarketError("Manual market config PAPER tickers nonstandard")
    if len(set(tickers)) != len(tickers) or tickers != sorted(tickers):
        raise ManualMarketError("Manual market config PAPER tickers nonstandard")
    return tickers


def config_digests(path):
    raw, config = _config_document(path)
    tickers = validate_paper_tickers(config)
    protected = {key: value for key, value in config.items() if key != "tickers"}
    return {
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
        "protected_sha256": _canonical_json_digest(protected),
        "config_tickers_sha256": _canonical_json_digest(tickers),
        "config": config,
    }


def registration_protected_digest(binding, ticker):
    config = binding.get("config") if isinstance(binding, dict) else None
    if not isinstance(config, dict):
        raise ManualMarketError("Manual preflight config binding missing")
    live = config.get("live_swarm", [])
    if not isinstance(live, list) or (live and live != [ticker]):
        raise ManualMarketError(
            "Manual preflight live_swarm is not eligible for sole-TRUST registration")
    expected = deepcopy(config)
    expected["live_swarm"] = [ticker]
    protected = {key: value for key, value in expected.items() if key != "tickers"}
    return _canonical_json_digest(protected)


def config_digest(path):
    return config_digests(path)["raw_sha256"]


def attempt_path(root, ticker=MANUAL_TICKER):
    return Path(root) / "core" / f"manual_market_attempt_{ticker}.json"


def alert_path(root, ticker=MANUAL_TICKER):
    return Path(root) / "core" / f"manual_market_alert_{ticker}.json"


def read_attempt(root, ticker=MANUAL_TICKER):
    path = attempt_path(root, ticker)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ManualMarketError(f"Manual market attempt unreadable: {error}") from error
    if not isinstance(data, dict):
        raise ManualMarketError("Manual market attempt is not a JSON object")
    return data


def _save_attempt(root, attempt):
    funding.atomic_save_json(str(attempt_path(root, attempt["ticker"])), attempt)


def validate_manual_config(ticker, config):
    if ticker != MANUAL_TICKER:
        raise ManualMarketError("Manual practical MARKET is authorized for TRUSTUSDT only")
    if not isinstance(config, dict) or not config:
        raise ManualMarketError("Manual practical MARKET requires existing config")
    if config.get("max_bots", 0) - config.get("paper_mode_bots", 0) != 1:
        raise ManualMarketError("Manual practical MARKET requires exactly one REAL slot")
    if (config.get("use_real_whitelist") is not True
            or ticker not in (config.get("real_whitelist") or [])):
        raise ManualMarketError("Manual practical MARKET ticker is not in real_whitelist")
    if ticker not in validate_paper_tickers(config) or config.get("live_swarm", []) not in ([], [ticker]):
        raise ManualMarketError("Manual pilot requires matching PAPER ticker and sole REAL registration")
    portfolio = (config.get("portfolios") or [None])[0]
    if not isinstance(portfolio, dict):
        raise ManualMarketError("Manual practical MARKET requires one portfolio")
    if config.get("limit_order_enabled") or portfolio.get("limit_order_enabled"):
        raise ManualMarketError("Manual practical MARKET is MARKET-only; limit_order_enabled must be false")
    capital = _dec(portfolio.get("initial_capital"), "initial_capital")
    reserve = _dec(portfolio.get("cash_reserve_usdt", 0), "cash_reserve_usdt")
    if (_dec(portfolio.get("paper_initial_capital"), "paper_initial_capital") != capital
            or _dec(portfolio.get("paper_account_free_margin"), "paper_account_free_margin") != reserve):
        raise ManualMarketError("PAPER/REAL starting amounts differ")
    if capital <= 0 or reserve < 0:
        raise ManualMarketError("Manual practical MARKET requires positive capital and nonnegative reserve")
    targets = portfolio.get("targets")
    if not isinstance(targets, dict):
        raise ManualMarketError("Manual practical MARKET requires configured targets")
    shares, leverages = {}, {}
    for key, leg in (("BASE_LONG", "LONG"), ("BASE_SHORT", "SHORT")):
        target = targets.get(key)
        if not isinstance(target, dict):
            raise ManualMarketError(f"Manual practical MARKET requires {key} target")
        share = _dec(target.get("share"), f"{key} share")
        leverage = _dec(target.get("leverage"), f"{key} leverage")
        if share <= 0 or share > 1 or leverage <= 0 or leverage != leverage.to_integral_value():
            raise ManualMarketError(f"Manual practical MARKET requires valid {key} share/leverage")
        shares[leg] = share
        leverages[leg] = leverage
    if leverages["LONG"] != leverages["SHORT"]:
        raise ManualMarketError("Manual practical MARKET requires one symbol leverage for both legs")
    virtual_target = targets.get("VIRTUAL")
    if not isinstance(virtual_target, dict):
        raise ManualMarketError("Manual practical MARKET requires VIRTUAL target")
    virtual_share = _dec(virtual_target.get("share"), "VIRTUAL share")
    if virtual_share < 0 or sum(shares.values()) + virtual_share > Decimal("1") + Decimal("1e-12"):
        raise ManualMarketError("Manual practical MARKET target shares invalid")
    virtual = capital * virtual_share
    budget = capital - virtual
    if virtual < 0 or virtual > capital or budget <= 0:
        raise ManualMarketError("Manual practical MARKET real-leg budget is not positive")
    min_value = portfolio.get("min_notional_usdt", config.get("min_notional_usdt"))
    if min_value is None:
        raise ManualMarketError("Manual practical MARKET requires min_notional_usdt")
    min_notional = _dec(min_value, "min_notional_usdt")
    if min_notional < 0:
        raise ManualMarketError("Manual practical MARKET min_notional_usdt must be nonnegative")
    return {
        "capital": capital,
        "reserve": reserve,
        "admission_required": capital + reserve,
        "virtual": virtual,
        "budget": budget,
        "shares": shares,
        "leverage": leverages["LONG"],
        "min_notional": min_notional,
        "targets": targets,
        "trail_distance": _dec(config.get("rebalance_share_trail_distance", 0),
                               "rebalance_share_trail_distance"),
        "threshold_surplus": portfolio.get("rebalance_threshold_surplus",
                                           portfolio.get("rebalance_threshold", 0.02)),
        "threshold_deficit": portfolio.get("rebalance_threshold_deficit",
                                           portfolio.get("rebalance_threshold", 0.02)),
    }


def validate_symbol_rules(exchange_info, ticker, configured_min):
    if not isinstance(exchange_info, dict) or not isinstance(exchange_info.get("symbols"), list):
        raise ManualMarketError("Exchange symbol rules unavailable; zero orders")
    rows = [row for row in exchange_info["symbols"]
            if isinstance(row, dict) and row.get("symbol") == ticker]
    if len(rows) != 1:
        raise ManualMarketError("Exchange symbol rules missing or duplicated; zero orders")
    symbol = rows[0]
    if (symbol.get("status") != "TRADING" or symbol.get("quoteAsset") != "USDT"
            or symbol.get("marginAsset") != "USDT"
            or "MARKET" not in (symbol.get("orderTypes") or [])):
        raise ManualMarketError("Exchange symbol is not a tradable USDT MARKET contract; zero orders")
    filters = {}
    for row in symbol.get("filters") or []:
        if isinstance(row, dict) and isinstance(row.get("filterType"), str):
            if row["filterType"] in filters:
                raise ManualMarketError("Duplicate exchange symbol filter; zero orders")
            filters[row["filterType"]] = row
    for name in ("LOT_SIZE", "MARKET_LOT_SIZE", "MIN_NOTIONAL"):
        if name not in filters:
            raise ManualMarketError(f"Exchange {name} filter missing; zero orders")
    lot, market_lot = filters["LOT_SIZE"], filters["MARKET_LOT_SIZE"]
    steps, minimums, maximums = [], [], []
    for name, row in (("LOT_SIZE", lot), ("MARKET_LOT_SIZE", market_lot)):
        step = _dec(row.get("stepSize"), f"{name} stepSize")
        min_qty = _dec(row.get("minQty", 0), f"{name} minQty")
        max_qty = _dec(row.get("maxQty", 0), f"{name} maxQty")
        if (step <= 0 or min_qty < 0 or max_qty <= 0 or min_qty > max_qty):
            raise ManualMarketError(f"Exchange {name} filter invalid; zero orders")
        steps.append(step)
        minimums.append(min_qty)
        maximums.append(max_qty)
    step, min_qty, max_qty = max(steps), max(minimums), min(maximums)
    if min_qty > max_qty:
        raise ManualMarketError("Exchange quantity limits are inconsistent; zero orders")
    exchange_notional = _dec(filters["MIN_NOTIONAL"].get("notional",
                              filters["MIN_NOTIONAL"].get("minNotional")),
                             "MIN_NOTIONAL")
    if exchange_notional < 0:
        raise ManualMarketError("Exchange MIN_NOTIONAL invalid; zero orders")
    tick = Decimal("0.00000001")
    if "PRICE_FILTER" in filters:
        tick = _dec(filters["PRICE_FILTER"].get("tickSize"), "PRICE_FILTER tickSize")
        if tick <= 0:
            raise ManualMarketError("Exchange PRICE_FILTER tickSize invalid; zero orders")
    return {
        "step": step,
        "min_qty": min_qty,
        "max_qty": max_qty,
        "tick_size": tick,
        "configured_min_notional": configured_min,
        "exchange_min_notional": exchange_notional,
        "min_notional": max(configured_min, exchange_notional),
    }


def _book_levels(levels, label):
    if not isinstance(levels, list) or not levels:
        raise ManualMarketError(f"Order book {label} missing; zero orders")
    result = []
    for row in levels:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            raise ManualMarketError(f"Order book {label} level invalid; zero orders")
        price = _dec(row[0], f"order book {label} price")
        qty = _dec(row[1], f"order book {label} quantity")
        if price <= 0 or qty < 0:
            raise ManualMarketError(f"Order book {label} level invalid; zero orders")
        if qty == 0:
            continue
        result.append((price, qty))
    if not result:
        raise ManualMarketError(f"Order book {label} has no depth; zero orders")
    return result


def validate_fresh_book(book, symbol, now):
    if not isinstance(book, dict):
        raise ManualMarketError("Order book missing or invalid; zero orders")
    stamp = book.get("_fetched_at")
    if (isinstance(stamp, bool) or not isinstance(stamp, (int, float))
            or not math.isfinite(float(stamp))):
        raise ManualMarketError("Order book snapshot unstamped; zero orders")
    age = float(now) - float(stamp)
    if age < -0.5 or age > BOOK_MAX_AGE_SEC:
        raise ManualMarketError(
            f"Order book snapshot stale or invalid for {symbol} (age={age:.3f}s); zero orders")
    bids = _book_levels(book.get("bids"), "bids")
    asks = _book_levels(book.get("asks"), "asks")
    if bids[0][0] >= asks[0][0]:
        raise ManualMarketError("Order book is crossed or locked; zero orders")
    return {"bids": bids, "asks": asks, "fetched_at": float(stamp), "age": age}


def parse_taker_rate(rates):
    if not isinstance(rates, dict):
        raise ManualMarketError("Actual taker commission unavailable; zero orders")
    taker = _dec(rates.get("takerCommissionRate"), "takerCommissionRate")
    if taker < 0 or taker >= 1:
        raise ManualMarketError("Actual taker commission invalid; zero orders")
    return taker, max(MIN_FEE_RATE, taker)


async def fresh_mark_price(connector, ticker):
    getter = getattr(connector, "get_mark_prices", None)
    if not callable(getter):
        raise ManualMarketError("Fresh mark price source unavailable; zero orders")
    try:
        prices = await getter([ticker])
    except Exception as error:
        raise ManualMarketError(f"Fresh mark price unavailable; zero orders: {error}") from error
    if not isinstance(prices, dict) or ticker not in prices:
        raise ManualMarketError("Fresh mark price missing for ticker; zero orders")
    price = _dec(prices.get(ticker), "markPrice")
    if price <= 0:
        raise ManualMarketError("Fresh mark price invalid; zero orders")
    return price


def _time_ms(value, label):
    if type(value) is not int or value <= 0:
        raise ManualMarketError(f"{label} missing or invalid")
    return value


def _validate_time_window(value, label, submitted_at_ms, now_ms):
    stamp = _time_ms(value, label)
    if type(submitted_at_ms) is not int or submitted_at_ms <= 0:
        raise ManualMarketError("Order submission time unavailable")
    if type(now_ms) is not int or now_ms <= 0:
        raise ManualMarketError("Order validation time unavailable")
    if stamp < submitted_at_ms - 300000 or stamp > now_ms + 60000:
        raise ManualMarketError(f"{label} outside submission window")
    return stamp


def validate_market_order_payload(payload, *, symbol, side, leg, requested_qty,
                                  client_order_id, previous=None,
                                  submitted_at_ms=None, now_ms=None,
                                  require_client_id=True):
    if not isinstance(payload, dict):
        return None, "order payload is not an object"
    order_id = payload.get("orderId")
    if order_id is None or str(order_id).strip() == "":
        return None, "orderId missing"
    if payload.get("symbol") != symbol:
        return None, "symbol missing or mismatched"
    status = payload.get("status")
    if status not in {"NEW", "PARTIALLY_FILLED", "FILLED", "CANCELED",
                      "EXPIRED", "EXPIRED_IN_MATCH"}:
        return None, "status missing or invalid"
    if "side" in payload and payload.get("side") != side:
        return None, "side mismatched"
    if "positionSide" in payload and payload.get("positionSide") != leg:
        return None, "positionSide mismatched"
    raw_client = payload.get("clientOrderId")
    if require_client_id:
        if not isinstance(raw_client, str) or raw_client != client_order_id:
            return None, "clientOrderId missing or mismatched"
    elif "clientOrderId" in payload and raw_client != client_order_id:
        return None, "clientOrderId mismatched"
    if submitted_at_ms is not None:
        for field in ("time", "updateTime", "transactTime"):
            if field in payload and payload.get(field) not in (None, ""):
                try:
                    _validate_time_window(payload.get(field), field, submitted_at_ms, now_ms)
                except ManualMarketError as error:
                    return None, str(error)
    try:
        requested = _dec(requested_qty, "requested quantity")
    except ManualMarketError as error:
        return None, str(error)
    if requested <= 0:
        return None, "requested quantity invalid"
    raw_orig = payload.get("origQty")
    if "origQty" not in payload or raw_orig is None or str(raw_orig).strip() == "":
        return None, "origQty missing"
    try:
        orig_qty = _dec(raw_orig, "origQty")
    except ManualMarketError as error:
        return None, str(error)
    if orig_qty <= 0 or orig_qty != requested:
        return None, "origQty invalid or mismatched with requested quantity"
    raw_executed = payload.get("executedQty")
    if ("executedQty" not in payload or raw_executed is None
            or str(raw_executed).strip() == ""):
        return None, "executedQty missing"
    try:
        executed = _dec(raw_executed, "executedQty")
    except ManualMarketError as error:
        return None, str(error)
    if not executed.is_finite() or executed < 0 or executed > orig_qty:
        return None, "executedQty out of range"
    raw_cum_qty = payload.get("cumQty")
    if ("cumQty" not in payload or raw_cum_qty is None
            or str(raw_cum_qty).strip() == ""):
        return None, "cumQty missing"
    try:
        cum_qty = _dec(raw_cum_qty, "cumQty")
    except ManualMarketError as error:
        return None, str(error)
    if not cum_qty.is_finite() or cum_qty < 0:
        return None, "cumQty invalid"
    if cum_qty != executed:
        return None, "cumQty incompatible with executedQty"
    if status == "NEW" and executed != 0:
        return None, "NEW status requires zero executedQty"
    if status == "PARTIALLY_FILLED" and not (0 < executed < orig_qty):
        return None, "PARTIALLY_FILLED status quantity invalid"
    if status == "FILLED" and (executed <= 0 or executed != orig_qty):
        return None, "FILLED status requires full executedQty"

    avg_price = None
    avg_present = "avgPrice" in payload
    if avg_present:
        raw_avg = payload.get("avgPrice")
        if raw_avg is None or (isinstance(raw_avg, str) and not raw_avg.strip()):
            return None, "avgPrice present but invalid"
        try:
            avg_price = _dec(raw_avg, "avgPrice")
        except ManualMarketError as error:
            return None, "avgPrice present but invalid"
        if not avg_price.is_finite() or avg_price < 0:
            return None, "avgPrice present but invalid"
        if executed > 0 and avg_price <= 0:
            return None, "avgPrice present but invalid for executed quantity"

    cum_quote = None
    cum_quote_present = "cumQuote" in payload
    if cum_quote_present:
        raw_quote = payload.get("cumQuote")
        if raw_quote is None or (isinstance(raw_quote, str) and not raw_quote.strip()):
            return None, "cumQuote present but invalid"
        try:
            cum_quote = _dec(raw_quote, "cumQuote")
        except ManualMarketError as error:
            return None, "cumQuote present but invalid"
        if not cum_quote.is_finite() or cum_quote < 0:
            return None, "cumQuote present but invalid"
        if executed > 0 and cum_quote <= 0:
            return None, "cumQuote present but invalid for executed quantity"

    if previous is not None:
        if str(previous.get("order_id")) != str(order_id):
            return None, "orderId mismatch"
        if executed < previous.get("executed"):
            return None, "executedQty decreased"
    order_time = payload.get("time")
    if order_time in (None, ""):
        order_time = payload.get("updateTime")
    return {"order_id": order_id, "status": status, "executed": executed,
            "orig_qty": orig_qty, "cum_qty": cum_qty,
            "avg_price": avg_price, "avg_price_present": avg_present,
            "client_order_id": raw_client, "cum_quote": cum_quote,
            "cum_quote_present": cum_quote_present,
            "order_time_ms": order_time}, None


def validate_market_trades(trades, *, symbol, side, leg, order_id, executed_qty,
                           order_avg_price=None, expected_taker_rate,
                           submitted_at_ms, now_ms, price_tick,
                           order_cum_quote=None):
    if not isinstance(trades, list) or not trades:
        raise ManualMarketError("MARKET trades missing")
    if price_tick is None:
        price_tick = Decimal("0.00000001")
    price_tick = _dec(price_tick, "price_tick")
    if price_tick <= 0:
        raise ManualMarketError("Invalid price tick")
    executed_qty = _dec(executed_qty, "executed quantity")
    if executed_qty <= 0:
        raise ManualMarketError("Invalid executed quantity")
    if order_avg_price not in (None, ""):
        order_avg_price = _dec(order_avg_price, "order avgPrice")
        if order_avg_price <= 0:
            raise ManualMarketError("order avgPrice invalid")
    else:
        order_avg_price = None
    if order_cum_quote not in (None, ""):
        order_cum_quote = _dec(order_cum_quote, "order cumQuote")
        if order_cum_quote < 0:
            raise ManualMarketError("order cumQuote invalid")
    else:
        order_cum_quote = None
    trade_ids, sanitized = [], []
    seen_trade_ids = set()
    total_qty = Decimal(0)
    total_fee = Decimal(0)
    total_quote = Decimal(0)
    total_realized = Decimal(0)
    for trade in trades:
        if not isinstance(trade, dict):
            raise ManualMarketError("trade is not an object")
        trade_id = trade.get("id")
        trade_id_key = str(trade_id) if trade_id is not None else ""
        if (trade_id is None or not trade_id_key.strip()
                or trade_id_key in seen_trade_ids):
            raise ManualMarketError("trade id missing or duplicated")
        if str(trade.get("orderId")) != str(order_id):
            raise ManualMarketError("trade orderId mismatch")
        if (trade.get("symbol") != symbol or trade.get("side") != side
                or trade.get("positionSide") != leg):
            raise ManualMarketError("trade identity or hedge side mismatch")
        trade_time = _validate_time_window(trade.get("time"), "trade time",
                                           submitted_at_ms, now_ms)
        raw_realized = trade.get("realizedPnl")
        if ("realizedPnl" not in trade or raw_realized is None
                or (isinstance(raw_realized, str) and not raw_realized.strip())):
            raise ManualMarketError("trade realizedPnl missing")
        try:
            price = Decimal(str(trade.get("price")))
            trade_qty = Decimal(str(trade.get("qty")))
            fee = Decimal(str(trade.get("commission")))
        except (InvalidOperation, TypeError, ValueError) as error:
            raise ManualMarketError("trade facts invalid") from error
        try:
            realized = Decimal(str(raw_realized))
        except (InvalidOperation, TypeError, ValueError) as error:
            raise ManualMarketError("trade realizedPnl invalid") from error
        if not realized.is_finite():
            raise ManualMarketError("trade realizedPnl invalid")
        if (not all(value.is_finite() for value in (price, trade_qty, fee))
                or price <= 0 or trade_qty <= 0 or fee < 0):
            raise ManualMarketError("trade facts invalid")
        if trade.get("commissionAsset") != "USDT":
            raise ManualMarketError("trade commission asset is not USDT")
        computed_quote = price * trade_qty
        quote_raw = trade.get("quoteQty")
        quote_value = computed_quote
        if quote_raw not in (None, ""):
            quote_value = _dec(quote_raw, "trade quoteQty")
            quote_tol = max(price_tick * trade_qty, computed_quote * Decimal("0.00000001"),
                            Decimal("0.00000001"))
            if quote_value < 0 or abs(quote_value - computed_quote) > quote_tol:
                raise ManualMarketError("trade quoteQty incompatible with price/qty")
        if expected_taker_rate is not None:
            taker = _dec(expected_taker_rate, "expected taker rate")
            if taker < 0 or taker >= 1:
                raise ManualMarketError("Invalid expected taker rate")
            expected_fee = quote_value * taker
            fee_tol = max(Decimal("0.00000001"), abs(expected_fee) * Decimal("0.000001"),
                          quote_value * Decimal("0.0000001"))
            if fee < expected_fee - fee_tol or fee > expected_fee + fee_tol:
                raise ManualMarketError("trade commission incompatible with actual taker rate/quote")
        seen_trade_ids.add(trade_id_key)
        trade_ids.append(trade_id)
        total_qty += trade_qty
        total_fee += fee
        total_quote += quote_value
        total_realized += realized
        sanitized.append({
            "id": trade_id, "orderId": trade.get("orderId"),
            "symbol": trade.get("symbol"), "side": trade.get("side"),
            "positionSide": trade.get("positionSide"), "price": str(price),
            "qty": str(trade_qty), "quoteQty": str(quote_value),
            "commission": str(fee), "commissionAsset": trade.get("commissionAsset"),
            "realizedPnl": str(realized), "time": trade_time,
        })
    if total_qty != executed_qty:
        raise ManualMarketError("trade quantity sum does not match executed quantity")
    weighted = total_quote / total_qty
    price_tol = max(price_tick, weighted * Decimal("0.0000001"), Decimal("0.00000001"))
    if order_avg_price is not None:
        if abs(weighted - order_avg_price) > price_tol:
            raise ManualMarketError("order avgPrice incompatible with weighted trade price")
    if order_cum_quote is not None:
        quote_tol = max(price_tol * total_qty, total_quote * Decimal("0.0000001"),
                        Decimal("0.00000001"))
        if abs(order_cum_quote - total_quote) > quote_tol:
            raise ManualMarketError("order cumQuote incompatible with trade quote")
    return {"trade_ids": trade_ids, "trades": sanitized,
            "total_qty": total_qty, "weighted_price": weighted,
            "total_quote": total_quote, "total_fee": total_fee,
            "total_realized": total_realized}


def validate_confirmed_fill_record(fill, *, ticker, leg,
                                   expected_client_order_id=None,
                                   expected_taker_rate=None,
                                   price_tick=None, reduce_only=False):
    if not isinstance(fill, dict) or fill.get("status") != "CONFIRMED":
        raise ManualMarketError("Confirmed fill facts required")
    if fill.get("financials_confirmed") is not True:
        raise ManualMarketError("Confirmed fill financials required")
    if fill.get("symbol") != ticker or fill.get("leg") != leg:
        raise ManualMarketError("Confirmed fill symbol/leg mismatch")
    if fill.get("client_order_id") is None or (expected_client_order_id is not None
            and fill.get("client_order_id") != expected_client_order_id):
        raise ManualMarketError("Confirmed fill clientOrderId mismatch")
    order_id = fill.get("order_id")
    if order_id is None or str(order_id).strip() == "":
        raise ManualMarketError("Confirmed fill has no order id")
    side = (("SELL" if leg == "LONG" else "BUY") if reduce_only
            else ("BUY" if leg == "LONG" else "SELL"))
    if fill.get("side") != side:
        raise ManualMarketError("Confirmed fill side mismatch")
    qty = _dec(fill.get("executed_qty"), "executed quantity")
    raw_avg = fill.get("avg_price")
    raw_weighted = fill.get("weighted_trade_price")
    reported_avg = None
    if "avg_price" in fill:
        if raw_avg is None or (isinstance(raw_avg, str) and not raw_avg.strip()):
            raise ManualMarketError("Confirmed fill avg_price present but invalid")
        try:
            reported_avg = _dec(raw_avg, "fill price")
        except ManualMarketError as error:
            raise ManualMarketError("Confirmed fill avg_price present but invalid") from error
        if not reported_avg.is_finite() or reported_avg <= 0:
            raise ManualMarketError("Invalid confirmed fill facts")
    weighted_claim = None
    if "weighted_trade_price" in fill:
        if raw_weighted is None or (isinstance(raw_weighted, str)
                                    and not raw_weighted.strip()):
            raise ManualMarketError("Confirmed fill weighted price present but invalid")
        try:
            weighted_claim = _dec(raw_weighted, "weighted trade price")
        except ManualMarketError as error:
            raise ManualMarketError("Confirmed fill weighted price present but invalid") from error
        if not weighted_claim.is_finite() or weighted_claim <= 0:
            raise ManualMarketError("Invalid confirmed fill facts")
    if reported_avg is None and weighted_claim is None:
        raise ManualMarketError("Confirmed fill price missing")
    fee = _dec(fill.get("commission"), "commission")
    if qty <= 0 or fee < 0:
        raise ManualMarketError("Invalid confirmed fill facts")
    submitted_at_ms = fill.get("submitted_at_ms")
    now_ms = fill.get("validated_at_ms")
    if type(submitted_at_ms) is not int or submitted_at_ms <= 0:
        raise ManualMarketError("Confirmed fill submission time missing")
    if type(now_ms) is not int or now_ms <= 0:
        raise ManualMarketError("Confirmed fill validation time missing")
    tick = price_tick if price_tick is not None else fill.get("price_tick", Decimal("0.00000001"))
    taker = (expected_taker_rate if expected_taker_rate is not None
             else fill.get("taker_rate"))
    cum_quote = fill.get("order_cum_quote")
    if cum_quote in (None, ""):
        cum_quote = None
    else:
        cum_quote = _dec(cum_quote, "order cumQuote")
    validated = validate_market_trades(
        fill.get("trades"), symbol=ticker, side=side, leg=leg, order_id=order_id,
        executed_qty=qty, order_avg_price=reported_avg,
        expected_taker_rate=(_dec(taker, "taker rate") if taker not in (None, "") else None),
        submitted_at_ms=submitted_at_ms, now_ms=now_ms, price_tick=tick,
        order_cum_quote=cum_quote)
    if validated["total_fee"] != fee:
        raise ManualMarketError("Confirmed fill commission does not match trade receipts")
    if fill.get("commission_asset") not in (None, "USDT"):
        raise ManualMarketError("Confirmed fill commission asset is not USDT")
    if fill.get("quote") not in (None, ""):
        if _dec(fill.get("quote"), "fill quote") != validated["total_quote"]:
            raise ManualMarketError("Confirmed fill quote does not match trade quote")
    if weighted_claim is not None and weighted_claim != validated["weighted_price"]:
        raise ManualMarketError("Confirmed fill weighted price does not match trades")
    trade_ids = fill.get("trade_ids")
    if trade_ids is not None and list(trade_ids) != validated["trade_ids"]:
        raise ManualMarketError("Confirmed fill trade IDs mismatch")
    normalized = deepcopy(fill)
    normalized.update({
        "executed_qty": str(qty),
        "avg_price": str(validated["weighted_price"]),
        "weighted_trade_price": str(validated["weighted_price"]),
        "quote": str(validated["total_quote"]),
        "accounting_price": str(validated["weighted_price"]),
        "accounting_quote": str(validated["total_quote"]),
        "commission": str(validated["total_fee"]),
        "commission_asset": "USDT",
        "realized_pnl": str(validated["total_realized"]),
        "trade_ids": validated["trade_ids"], "trades": validated["trades"],
        "price_tick": str(tick),
    })
    if taker not in (None, ""):
        normalized["taker_rate"] = str(_dec(taker, "taker rate"))
    return normalized


def _floor_step(qty, step):
    return (qty / step).to_integral_value(rounding=ROUND_FLOOR) * step


def _quantity_text(qty):
    text = format(qty.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def plan_pair(params, rules, book_view, taker_rate, mark_price):
    step = rules["step"]
    mark_price = _dec(mark_price, "markPrice")
    if mark_price <= 0:
        raise ManualMarketError("Fresh mark price invalid; zero orders")
    levels = {"asks": book_view["asks"], "bids": book_view["bids"]}
    best_bid, best_ask = levels["bids"][0][0], levels["asks"][0][0]
    mid = (best_bid + best_ask) / Decimal("2")
    if mid <= 0:
        raise ManualMarketError("Order book mid price invalid; zero orders")
    fee_rate = max(MIN_FEE_RATE, taker_rate)
    quantities = {}
    for key, leg, side, side_name in _LEG_ORDER:
        target_notional = params["capital"] * params["shares"][leg] * params["leverage"]
        raw_qty = _floor_step(target_notional / mid, step)
        if raw_qty <= 0:
            raise ManualMarketError(f"{leg} target quantity rounds to zero; zero orders")
        if raw_qty < rules["min_qty"] or raw_qty > rules["max_qty"]:
            raise ManualMarketError(f"{leg} target quantity violates LOT limits; zero orders")
        quantities[leg] = raw_qty

    def leg_cost(leg, side_name, qty):
        vwap = book_vwap(levels[side_name], qty)
        if vwap is None:
            raise ManualMarketError(f"Insufficient {side_name} depth for {leg}; zero orders")
        adverse = vwap * (Decimal("1") + ADVERSE_MOVE)
        notional = qty * adverse
        margin = notional / params["leverage"]
        fee_reserve = max(MIN_FEE_RATE * notional, taker_rate * notional)
        return {"vwap": vwap, "adverse_price": adverse, "notional": notional,
                "margin": margin, "fee_reserve": fee_reserve,
                "total": margin + fee_reserve}

    for _attempt in range(32):
        legs = {}
        for key, leg, side, side_name in _LEG_ORDER:
            legs[leg] = leg_cost(leg, side_name, quantities[leg])
        total_cost = sum((row["total"] for row in legs.values()), Decimal(0))
        projected_cash = params["budget"] - total_cost
        if projected_cash >= 0:
            break
        scale = params["budget"] / total_cost
        changed = False
        for key, leg, side, side_name in _LEG_ORDER:
            reduced = _floor_step(quantities[leg] * scale, step)
            if reduced >= quantities[leg]:
                reduced = quantities[leg] - step
            if reduced <= 0 or reduced < rules["min_qty"] or reduced > rules["max_qty"]:
                raise ManualMarketError(f"{leg} reduced quantity violates LOT/minimum; zero orders")
            changed = changed or reduced != quantities[leg]
            quantities[leg] = reduced
        if not changed:
            break
    else:
        raise ManualMarketError("Unable to fit both legs in CASH budget; zero orders")
    if projected_cash < 0:
        raise ManualMarketError("Projected CASH is negative; zero orders")
    leg_plan = {}
    for key, leg, side, side_name in _LEG_ORDER:
        row = legs[leg]
        if quantities[leg] * row["vwap"] < rules["configured_min_notional"]:
            raise ManualMarketError(f"{leg} below internal min_notional; zero orders")
        if quantities[leg] * mark_price < rules["exchange_min_notional"]:
            raise ManualMarketError(
                f"{leg} below exchange MIN_NOTIONAL at fresh markPrice; zero orders")
        leg_plan[leg] = {
            "key": key, "leg": leg, "side": side, "side_book": side_name,
            "qty": _quantity_text(quantities[leg]),
            "vwap": str(row["vwap"]),
            "adverse_price": str(row["adverse_price"]),
            "notional_at_adverse": str(row["notional"]),
            "margin": str(row["margin"]),
            "fee_reserve": str(row["fee_reserve"]),
            "total_cost": str(row["total"]),
            "exchange_min_notional": str(rules["exchange_min_notional"]),
            "mark_price": str(mark_price),
            "mark_notional": str(quantities[leg] * mark_price),
        }
    return {
        "book_fetched_at": book_view["fetched_at"],
        "planned_at": time.time(),
        "reference_price": str(mid),
        "best_bid": str(best_bid),
        "best_ask": str(best_ask),
        "mark_price": str(mark_price),
        "taker_rate": str(taker_rate),
        "fee_rate": str(fee_rate),
        "adverse_move": str(ADVERSE_MOVE),
        "fee_reserve_rule": "max(0.10% notional, actual taker)",
        "budget": str(params["budget"]),
        "virtual": str(params["virtual"]),
        "capital": str(params["capital"]),
        "reserve_separate": str(params["reserve"]),
        "configured_min_notional": str(rules["configured_min_notional"]),
        "exchange_min_notional": str(rules["exchange_min_notional"]),
        "min_notional": str(rules["min_notional"]),
        "step": _quantity_text(step),
        "projected_total_cost": str(total_cost),
        "projected_cash": str(projected_cash),
        "legs": leg_plan,
    }


def recheck_second_leg(params, rules, book_view, taker_rate, first_leg_facts,
                       planned_second_leg, planned_second_qty, mark_price):
    first_leg_facts = validate_confirmed_fill_record(
        first_leg_facts,
        ticker=first_leg_facts.get("symbol", MANUAL_TICKER),
        leg=first_leg_facts.get("leg", "LONG"),
        expected_client_order_id=first_leg_facts.get("client_order_id"),
        expected_taker_rate=first_leg_facts.get("taker_rate"),
        price_tick=first_leg_facts.get("price_tick"))
    mark_price = _dec(mark_price, "markPrice")
    if mark_price <= 0:
        raise ManualMarketError("Fresh mark price invalid before second leg; unpaired block")
    levels = {"asks": book_view["asks"], "bids": book_view["bids"]}
    qty = _dec(planned_second_qty, "second leg quantity")
    step = rules["step"]
    if qty <= 0 or qty < rules["min_qty"] or qty > rules["max_qty"] or qty != _floor_step(qty, step):
        raise ManualMarketError("Second leg quantity violates LOT/step; unpaired block")
    side_name = planned_second_leg["side_book"]
    vwap = book_vwap(levels[side_name], qty)
    if vwap is None:
        raise ManualMarketError("Insufficient fresh depth for second leg; unpaired block")
    adverse = vwap * (Decimal("1") + ADVERSE_MOVE)
    notional = qty * adverse
    fee_rate = max(MIN_FEE_RATE, taker_rate)
    margin_second = notional / params["leverage"]
    fee_second = max(MIN_FEE_RATE * notional, taker_rate * notional)
    second_total = margin_second + fee_second
    first_qty = _dec(first_leg_facts["executed_qty"], "first executed quantity")
    first_price = _dec(first_leg_facts["weighted_trade_price"], "first weighted fill price")
    first_quote = _dec(first_leg_facts.get("quote", first_qty * first_price),
                       "first cumulative quote")
    first_fee = _dec(first_leg_facts["commission"], "first commission")
    margin_first = first_quote / params["leverage"]
    first_total = margin_first + first_fee
    remaining_budget = params["budget"] - first_total
    projected_cash = params["budget"] - first_total - second_total
    if remaining_budget < 0 or projected_cash < 0:
        raise ManualMarketError(
            f"Second leg does not fit remaining budget (remaining={remaining_budget}, projected_cash={projected_cash}); unpaired block")
    if qty * vwap < rules["configured_min_notional"]:
        raise ManualMarketError("Second leg below internal min_notional on fresh book; unpaired block")
    if qty * mark_price < rules["exchange_min_notional"]:
        raise ManualMarketError(
            "Second leg below exchange MIN_NOTIONAL at fresh markPrice; unpaired block")
    return {
        "book_fetched_at": book_view["fetched_at"],
        "checked_at": time.time(),
        "vwap": str(vwap),
        "adverse_price": str(adverse),
        "notional_at_adverse": str(notional),
        "margin": str(margin_second),
        "fee_reserve": str(fee_second),
        "total_cost": str(second_total),
        "first_leg_margin": str(margin_first),
        "first_leg_quote": str(first_quote),
        "first_leg_weighted_price": str(first_price),
        "first_leg_commission": str(first_fee),
        "first_leg_total": str(first_total),
        "remaining_budget_before_second": str(remaining_budget),
        "both_legs_projected_cost": str(first_total + second_total),
        "projected_cash": str(projected_cash),
        "taker_rate": str(taker_rate),
        "fee_rate": str(fee_rate),
        "adverse_move": str(ADVERSE_MOVE),
        "mark_price": str(mark_price),
        "mark_notional": str(qty * mark_price),
        "configured_min_notional": str(rules["configured_min_notional"]),
        "exchange_min_notional": str(rules["exchange_min_notional"]),
    }


def verify_attempt_binding(root, config_path, ticker, connector, owner, attempt):
    if ticker != MANUAL_TICKER:
        raise ManualMarketError("Manual practical MARKET is authorized for TRUSTUSDT only")
    if not isinstance(attempt, dict) or not attempt.get("attempt_id"):
        raise ManualMarketError("Manual attempt binding missing")
    if attempt.get("ticker") != ticker:
        raise ManualMarketError("Manual attempt ticker binding mismatch")
    if attempt.get("version") != VERSION:
        raise ManualMarketError("Manual attempt version binding mismatch")
    if not isinstance(attempt.get("config_sha256"), str) or not attempt.get("config_sha256"):
        raise ManualMarketError("Manual attempt raw config audit missing")
    config_state = config_digests(config_path)
    validate_manual_config(ticker, config_state["config"])
    if (not isinstance(attempt.get("protected_config_sha256"), str)
            or attempt.get("protected_config_sha256") != config_state["protected_sha256"]):
        raise ManualMarketError("Manual attempt protected config binding mismatch")
    if (not isinstance(attempt.get("config_tickers_sha256"), str)
            or not attempt.get("config_tickers_sha256")):
        raise ManualMarketError("Manual attempt PAPER tickers binding missing")
    if config_state["raw_sha256"] != attempt.get("config_sha256"):
        if config_state["config_tickers_sha256"] == attempt.get("config_tickers_sha256"):
            raise ManualMarketError("Manual attempt config changed outside PAPER tickers")
    elif config_state["config_tickers_sha256"] != attempt.get("config_tickers_sha256"):
        raise ManualMarketError("Manual attempt PAPER tickers binding mismatch")
    if not isinstance(owner, dict) or owner.get("ticker") != ticker or not owner.get("id"):
        raise ManualMarketError("Manual attempt owner binding missing")
    try:
        key = real_allocation.account_key(connector)
    except Exception as error:
        raise ManualMarketError(f"Manual attempt account binding failed: {error}") from error
    if attempt.get("account_key") != key or owner.get("account_key") != key:
        raise ManualMarketError("Manual attempt account binding mismatch")
    if attempt.get("owner_id") != owner.get("id"):
        raise ManualMarketError("Manual attempt owner binding mismatch")
    try:
        state = json.loads((Path(root) / "core" / f"real_state_{ticker}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ManualMarketError(f"Manual attempt durable state binding unavailable: {error}") from error
    record = state.get("manual_market") if isinstance(state, dict) else None
    if not isinstance(record, dict):
        raise ManualMarketError("Manual attempt durable state binding missing")
    _verify_claim(root, attempt.get("approval_sha256"))
    if record.get("approval_sha256") != attempt.get("approval_sha256"):
        raise ManualMarketError("Manual attempt approval/state binding mismatch")
    if record.get("attempt_id") != attempt.get("attempt_id"):
        raise ManualMarketError("Manual attempt id binding mismatch")
    if record.get("version") != attempt.get("version"):
        raise ManualMarketError("Manual attempt state version binding mismatch")
    if record.get("config_sha256") != attempt.get("config_sha256"):
        raise ManualMarketError("Manual attempt state config binding mismatch")
    if record.get("protected_config_sha256") != attempt.get("protected_config_sha256"):
        raise ManualMarketError("Manual attempt state protected config binding mismatch")
    if record.get("config_tickers_sha256") != attempt.get("config_tickers_sha256"):
        raise ManualMarketError("Manual attempt state PAPER tickers binding mismatch")
    if record.get("account_key") != attempt.get("account_key"):
        raise ManualMarketError("Manual attempt state account binding mismatch")
    if record.get("owner_id") != owner.get("id"):
        raise ManualMarketError("Manual attempt state owner binding mismatch")
    try:
        real_allocation.validate(Path(root), owner, ticker, key)
    except Exception as error:
        raise ManualMarketError(f"Manual attempt active owner binding failed: {error}") from error
    return True


def verify_worker_admission(root, config_path, ticker, connector, manual_admission):
    if ticker != MANUAL_TICKER or not isinstance(manual_admission, dict):
        raise ManualMarketError("Manual worker admission requires explicit TRUSTUSDT attempt proof")
    attempt = read_attempt(root, ticker)
    if not isinstance(attempt, dict):
        raise ManualMarketError("Manual worker admission requires a durable attempt receipt")
    if attempt.get("status") != "complete":
        raise ManualMarketError(
            f"Manual worker admission refused: attempt status is {attempt.get('status') or 'unknown'}")
    if (attempt.get("attempt_id") != manual_admission.get("attempt_id")
            or attempt.get("owner_id") != manual_admission.get("owner_id")):
        raise ManualMarketError("Manual worker admission attempt id mismatch")
    owner = real_allocation.active_owner(root)
    verify_attempt_binding(root, config_path, ticker, connector, owner, attempt)
    return attempt


def verify_rebalance_admission(root, config_path, ticker, connector, state, wallet,
                               *, allow_cycle_token=None, expected_client_order_id=None):
    """Return a narrow practical-admission proof for the confirmed manual owner only."""
    if ticker != MANUAL_TICKER:
        raise ManualMarketError("Manual rebalance admission is TRUSTUSDT only")
    if not isinstance(state, dict) or not isinstance(wallet, dict):
        raise ManualMarketError("Manual rebalance state/wallet missing")
    inflight = state.get("rebalance_inflight")
    cycle_ok = bool(
        isinstance(allow_cycle_token, str) and allow_cycle_token
        and state.get("startup_blocked") is True
        and isinstance(inflight, dict) and inflight.get("ticker") == ticker
        and inflight.get("manual_admission_token") == allow_cycle_token
        and (expected_client_order_id is None or any(
            isinstance(action, dict)
            and action.get("client_order_id") == expected_client_order_id
            for action in (inflight.get("actions") or []))))
    if (state.get("startup_blocked") and not cycle_ok) or state.get("status") in (
            "portfolio_default", "modeled_liquidation", "reconciliation_required"):
        raise ManualMarketError("Manual rebalance state requires reconciliation")
    if (inflight is not None and not cycle_ok) or (state.get("live_funding") or {}).get("blocked"):
        raise ManualMarketError("Manual rebalance state has pending/blocked execution")
    if state.get("initial_build_pending"):
        raise ManualMarketError("Manual rebalance state has pending initial build")
    if isinstance(wallet.get("profit_budget"), dict) and wallet["profit_budget"].get("blocked"):
        raise ManualMarketError("Manual rebalance profit budget is blocked")
    if state.get("cash_invariant_violation"):
        raise ManualMarketError("Manual rebalance CASH invariant violation active")
    if state.get("trailing_stop_triggered"):
        raise ManualMarketError("Manual rebalance terminal stop active")
    if isinstance(state.get("live_close"), dict) and state["live_close"].get("status") in (
            "pending", "complete"):
        raise ManualMarketError("Manual rebalance close state active")
    if wallet.get("unsettled_cash_loss"):
        raise ManualMarketError("Manual rebalance unsettled CASH loss requires reconciliation")
    if (Path(root) / "core" / f"operator_stop_{ticker}.json").exists():
        raise ManualMarketError("Manual rebalance stop marker present")
    owner = real_allocation.active_owner(Path(root))
    if not isinstance(owner, dict) or owner.get("ticker") != ticker or not owner.get("id"):
        raise ManualMarketError("Manual rebalance active owner missing or foreign")
    attempt = read_attempt(root, ticker)
    if not isinstance(attempt, dict) or attempt.get("status") != "complete":
        raise ManualMarketError("Manual rebalance attempt is not complete")
    record = state.get("manual_market")
    if not isinstance(record, dict) or record.get("status") != "complete":
        raise ManualMarketError("Manual rebalance durable state record is not complete")
    if state.get("base_ticker") != ticker or wallet.get("base_ticker") != ticker:
        raise ManualMarketError("Manual rebalance ticker mismatch")
    if (state.get("live_funding") or {}).get("allocation") != owner:
        raise ManualMarketError("Manual rebalance owner/state mismatch")
    verify_attempt_binding(root, config_path, ticker, connector, owner, attempt)
    for field in ("attempt_id", "version", "config_sha256", "protected_config_sha256",
                  "config_tickers_sha256", "account_key", "owner_id"):
        if record.get(field) != attempt.get(field):
            raise ManualMarketError("Manual rebalance state/attempt binding mismatch")
    return {
        "ticker": ticker, "attempt_id": attempt["attempt_id"],
        "version": attempt["version"], "owner_id": owner["id"],
        "account_key": attempt["account_key"],
        "config_sha256": attempt["config_sha256"],
        "protected_config_sha256": attempt["protected_config_sha256"],
        "config_tickers_sha256": attempt["config_tickers_sha256"],
        "status": "complete", "admitted_at": time.time(),
        "root": str(Path(root).resolve()),
        "config_path": str(Path(config_path).resolve()),
    }


def admission_valid(admission, connector, ticker):
    if ticker != MANUAL_TICKER or not isinstance(admission, dict):
        return False
    if admission.get("ticker") != ticker or admission.get("status") != "complete":
        return False
    if admission.get("version") != VERSION:
        return False
    for field in ("attempt_id", "owner_id", "config_sha256",
                  "protected_config_sha256", "config_tickers_sha256", "account_key"):
        if not isinstance(admission.get(field), str) or not admission.get(field):
            return False
    try:
        key = real_allocation.account_key(connector)
    except Exception:
        return False
    return admission.get("account_key") == key


def _read_durable_admission_pair(root, ticker):
    root = Path(root)
    sp = root / "core" / f"real_state_{ticker}.json"
    wp = root / "core" / f"shadow_state_{ticker}.json"
    if list(sp.parent.glob(sp.name + ".funding_intent*")):
        raise ManualMarketError("Manual admission has unresolved funding intent")
    state, wallet = _read_state_wallet(root, ticker)
    return state, wallet


def reverify_manual_increase_admission(admission, connector, ticker, *, action=None):
    """Re-read durable owner/attempt/config/stop/blocked/inflight before every order."""
    if not admission_valid(admission, connector, ticker):
        raise ManualMarketError("Manual increase admission proof structure/account invalid")
    root, config_path = admission.get("root"), admission.get("config_path")
    if (not isinstance(root, str) or not root
            or not isinstance(config_path, str) or not config_path):
        raise ManualMarketError("Manual increase admission root/config binding missing")
    if not Path(root).is_dir() or not Path(config_path).is_file():
        raise ManualMarketError("Manual increase admission root/config unavailable")
    state, wallet = _read_durable_admission_pair(root, ticker)
    expected_client_id = action.get("client_order_id") if isinstance(action, dict) else None
    fresh = verify_rebalance_admission(
        root, config_path, ticker, connector, state, wallet,
        allow_cycle_token=admission.get("cycle_token"),
        expected_client_order_id=expected_client_id)
    for field in ("ticker", "attempt_id", "version", "owner_id", "account_key",
                  "config_sha256", "protected_config_sha256", "config_tickers_sha256",
                  "status"):
        if fresh.get(field) != admission.get(field):
            raise ManualMarketError(
                f"Manual increase admission changed/stale: {field} mismatch")
    return fresh


async def manual_execution_terms(connector, symbol, min_notional):
    """Fetch fresh symbol rules and actual taker rate for a strict manual order."""
    if symbol != MANUAL_TICKER:
        raise ManualMarketError("Manual MARKET is TRUSTUSDT only")
    minimum = _dec(min_notional, "manual min_notional")
    if minimum < 0:
        raise ManualMarketError("Manual MARKET min_notional invalid")
    try:
        exchange_info = await connector.get_exchange_info()
    except Exception as error:
        raise ManualMarketError(f"Manual MARKET exchange rules unavailable: {error}") from error
    rules = validate_symbol_rules(exchange_info, symbol, minimum)
    try:
        rates = await connector.get_commission_rates(symbol)
    except Exception as error:
        raise ManualMarketError(f"Actual taker commission unavailable: {error}") from error
    taker_rate, fee_rate = parse_taker_rate(rates)
    return {"rules": rules, "taker_rate": taker_rate, "fee_rate": fee_rate}


async def precheck_manual_increase(connector, *, symbol, leg, side, requested_qty,
                                   min_notional, leverage, budget):
    """Pre-submit practical MARKET check for a standard manual REAL increase."""
    if symbol != MANUAL_TICKER:
        raise ManualMarketError("Manual increase is TRUSTUSDT only")
    expected_side = "BUY" if leg == "LONG" else "SELL" if leg == "SHORT" else None
    if expected_side is None or side != expected_side:
        raise ManualMarketError("Manual increase leg/side mismatch")
    requested = _dec(requested_qty, "increase requested quantity")
    minimum = _dec(min_notional, "increase min_notional")
    lev = _dec(leverage, "increase leverage")
    budget = _dec(budget, "increase cash_budget")
    if (requested <= 0 or minimum < 0 or lev <= 0
            or not budget.is_finite() or budget <= 0):
        raise ManualMarketError("Insufficient confirmed CASH for manual increase")
    try:
        exchange_info = await connector.get_exchange_info()
    except Exception as error:
        raise ManualMarketError(f"Manual increase exchange rules unavailable: {error}") from error
    rules = validate_symbol_rules(exchange_info, symbol, minimum)
    qty = _floor_step(requested, rules["step"])
    if qty <= 0 or qty < rules["min_qty"] or qty > rules["max_qty"]:
        raise ManualMarketError("Manual increase quantity violates LOT/minimum; zero orders")
    try:
        book = await connector.get_order_book(symbol, limit=20)
    except Exception as error:
        raise ManualMarketError(f"Manual increase fresh book unavailable: {error}") from error
    book_view = validate_fresh_book(book, symbol, time.time())
    side_book = "asks" if side == "BUY" else "bids"
    vwap = book_vwap(book_view[side_book], qty)
    if vwap is None:
        raise ManualMarketError("Insufficient fresh depth for manual increase")
    if qty * vwap < rules["configured_min_notional"]:
        raise ManualMarketError("Manual increase below internal min_notional at fresh VWAP")
    mark_price = await fresh_mark_price(connector, symbol)
    if qty * mark_price < rules["exchange_min_notional"]:
        raise ManualMarketError(
            "Manual increase below exchange MIN_NOTIONAL at fresh markPrice")
    try:
        rates = await connector.get_commission_rates(symbol)
    except Exception as error:
        raise ManualMarketError(f"Manual increase taker commission unavailable: {error}") from error
    taker_rate, fee_rate = parse_taker_rate(rates)
    adverse = vwap * (Decimal("1") + ADVERSE_MOVE)
    notional = qty * adverse
    margin = notional / lev
    fee_reserve = max(MIN_FEE_RATE * notional, taker_rate * notional)
    projected_cost = margin + fee_reserve
    projected_cash = budget - projected_cost
    if projected_cash < 0:
        raise ManualMarketError(
            f"Insufficient confirmed CASH for manual increase: budget={budget} "
            f"projected_cost={projected_cost} projected_cash={projected_cash}")
    return {
        "requested_qty": str(requested), "qty": str(qty), "step": _quantity_text(rules["step"]),
        "min_qty": _quantity_text(rules["min_qty"]), "max_qty": _quantity_text(rules["max_qty"]),
        "price_tick": str(rules["tick_size"]),
        "vwap": str(vwap), "adverse_price": str(adverse),
        "mark_price": str(mark_price), "taker_rate": str(taker_rate),
        "fee_rate": str(fee_rate), "margin": str(margin),
        "fee_reserve": str(fee_reserve), "projected_cost": str(projected_cost),
        "budget": str(budget), "projected_cash": str(projected_cash),
        "configured_min_notional": str(rules["configured_min_notional"]),
        "exchange_min_notional": str(rules["exchange_min_notional"]),
        "book_fetched_at": book_view["fetched_at"], "checked_at": time.time(),
    }


def compute_raw_cash(state, wallet, params, ticker):
    virtual = _dec(state.get("virt_debt", 0), "virt_debt")
    margin = Decimal(0)
    for leg in ("LONG", "SHORT"):
        qty = _dec(wallet.get("positions", {}).get(f"{ticker}_{leg}", 0), f"{leg} position")
        entry = _dec(wallet.get(f"{leg.lower()}_entry_price", 0), f"{leg} entry")
        if qty < 0 or entry < 0:
            raise ManualMarketError("Invalid shadow position or entry")
        if qty:
            margin += qty * entry / params["leverage"]
    balance = _dec(wallet.get("balance", 0), "balance")
    return margin, balance - virtual - margin


def _share_checkpoint(state, wallet, execution_id):
    receipts = profit_budget.ledger(wallet)["receipts"]
    selected = sorted(
        key for key, payload in receipts.items()
        if not (isinstance(payload, dict) and payload.get("type") == "VIRTUAL_ORDER"))
    return {
        "spec": state.get("share_trail_spec"),
        "trail": share_trail.load_state(state.get("share_trail")),
        "execution_id": execution_id,
        "applied": {
            "positions": {key: str(value) for key, value in wallet["positions"].items()},
            "balance": str(wallet["balance"]),
            "receipts": selected,
            "receipt_records": {key: receipts[key] for key in selected},
            "share_receipts": json.loads(json.dumps(
                wallet.get("share_fill_receipts", {}), default=str)),
        },
    }


def apply_confirmed_fill(state, wallet, params, ticker, leg, fill, *,
                         expected_client_order_id=None,
                         expected_taker_rate=None,
                         price_tick=None):
    fill = validate_confirmed_fill_record(
        fill, ticker=ticker, leg=leg,
        expected_client_order_id=expected_client_order_id,
        expected_taker_rate=expected_taker_rate, price_tick=price_tick)
    qty = _dec(fill.get("executed_qty"), "executed quantity")
    price = _dec(fill.get("weighted_trade_price"), "weighted fill price")
    quote = _dec(fill.get("quote", qty * price), "fill cumulative quote")
    fee = _dec(fill.get("commission"), "commission")
    pnl = _dec(fill.get("realized_pnl"), "realized pnl")
    if qty <= 0 or price <= 0 or quote <= 0 or fee < 0:
        raise ManualMarketError("Invalid confirmed fill facts")
    if leg not in ("LONG", "SHORT"):
        raise ManualMarketError("Invalid fill leg")
    side = "BUY" if leg == "LONG" else "SELL"
    symbol = f"{ticker}_{leg}"
    order_id = fill.get("order_id")
    execution_id = f"binance:{ticker}:{order_id}"
    result = {
        "status": "SUCCESS", "type": leg, "symbol": symbol, "side": side,
        "qty": str(qty), "price": str(price), "quote": str(quote),
        "commission": str(fee), "trade_pnl": str(pnl), "reduce_only": False,
        "execution_id": execution_id, "financials_confirmed": True,
        "execution_pending": False,
    }
    journal = wallet.get("share_fill_receipts")
    if not isinstance(journal, dict) and journal is not None:
        raise ManualMarketError("Invalid fill receipt journal")
    if isinstance(journal, dict) and execution_id in journal:
        expected = {key: str(result.get(key)) for key in
                    ("symbol", "type", "side", "qty", "price", "commission",
                     "trade_pnl", "reduce_only")}
        if journal[execution_id] != expected:
            raise ManualMarketError("Changed confirmed fill requires reconciliation")
        return deepcopy(state), deepcopy(wallet), result, False

    updated_wallet = deepcopy(wallet)
    updated_state = deepcopy(state)
    positions = updated_wallet.get("positions")
    if not isinstance(positions, dict):
        raise ManualMarketError("Wallet positions missing")
    pos_key = symbol
    old_qty = _dec(positions.get(pos_key, 0), "position quantity")
    if old_qty != 0:
        raise ManualMarketError("Opening fill requires a flat leg; reconciliation required")
    new_qty = old_qty + qty
    old_balance = _dec(updated_wallet.get("balance", 0), "balance")
    updated_wallet["positions"] = dict(positions)
    updated_wallet["positions"][pos_key] = json_decimal(new_qty)
    updated_wallet[f"{leg.lower()}_entry_price"] = json_decimal(price)
    updated_wallet["balance"] = json_decimal(old_balance + pnl - fee)
    updated_wallet["last_price"] = json_decimal(price)
    if not share_trail.fill_receipt(updated_wallet, result, record=True):
        raise ManualMarketError("Duplicate fill receipt requires reconciliation")
    if not profit_budget.record_fill(updated_wallet, result, params["leverage"],
                                     True, require_confirmed=True):
        raise ManualMarketError("Profit budget did not accept confirmed fill")
    if profit_budget.ledger(updated_wallet).get("blocked"):
        raise ManualMarketError("Profit budget blocked after confirmed fill")
    trail_state = share_trail.load_state(updated_state.get("share_trail"))
    share_trail.consume(trail_state, f"BASE_{leg}", "ADD")
    updated_state["share_trail"] = trail_state
    updated_state["share_trail_last_fill"] = execution_id
    updated_wallet["share_trail_checkpoint"] = _share_checkpoint(
        updated_state, updated_wallet, execution_id)
    return updated_state, updated_wallet, result, True


def _save_pair(root, config_path, ticker, state, wallet):
    root = Path(root)
    state_path = root / "core" / f"real_state_{ticker}.json"
    wallet_path = root / "core" / f"shadow_state_{ticker}.json"
    journal, halt = funding.load_funding_state(state, config_path=str(config_path))
    funding.save_funding_boundary(str(state_path), str(wallet_path), state, wallet, journal, halt)


async def _safe_positions(connector):
    try:
        positions = await connector.get_positions()
        return json.loads(json.dumps(positions, default=str))
    except Exception:
        return None


async def _notify(config, message, notifier=None):
    try:
        if notifier is not None:
            sender = getattr(notifier, "send_alert", None) or getattr(notifier, "send_message", None)
            if callable(sender):
                await sender("MANUAL MARKET RECONCILIATION REQUIRED", message)
        elif isinstance(config, dict) and config.get("telegram_enabled") is True:
            from core.notifier import TelegramNotifier
            sender = TelegramNotifier(queue_only=True)
            try:
                await sender.send_alert("MANUAL MARKET RECONCILIATION REQUIRED", message)
            finally:
                close = getattr(sender, "close", None)
                if callable(close):
                    await close()
    except Exception:
        logger.exception("Manual market operator notification failed; durable warning retained")


async def _block(root, config_path, config, ticker, owner, attempt, state, wallet,
                 status, reason, *, notifier=None, exchange_snapshot=None,
                 raw_cash=None):
    now = time.time()
    warning = {
        "at": now,
        "status": status,
        "reason": reason,
        "ticker": ticker,
        "owner_id": owner.get("id") if isinstance(owner, dict) else None,
        "requires_manual_reconciliation": True,
        "targeted_stop_owner_id": owner.get("id") if isinstance(owner, dict) else None,
        "raw_cash": raw_cash,
        "positions": deepcopy(wallet.get("positions")) if isinstance(wallet, dict) else None,
    }
    state = deepcopy(state)
    attempt = deepcopy(attempt)
    state["startup_blocked"] = True
    state["status"] = "reconciliation_required"
    state["startup_block_reason"] = reason
    state["manual_market_warning"] = warning
    state.setdefault("manual_market", {})
    for key in ("attempt_id", "version", "config_sha256", "protected_config_sha256",
                "config_tickers_sha256", "account_key", "owner_id", "ticker"):
        if attempt.get(key) is not None:
            state["manual_market"][key] = attempt.get(key)
    state["manual_market"].update({
        "status": status, "block_reason": reason, "raw_cash": raw_cash,
        "operator_warning": warning,
        "known_positions": deepcopy(wallet.get("positions")),
        "balance": deepcopy(wallet.get("balance")),
        "virt_debt": deepcopy(state.get("virt_debt")),
    })
    attempt["status"] = status
    attempt["blocked_at"] = now
    attempt["block_reason"] = reason
    attempt["operator_warning"] = warning
    attempt["raw_cash"] = raw_cash
    attempt["known_positions"] = deepcopy(wallet.get("positions"))
    if exchange_snapshot is not None:
        attempt["exchange_position_snapshot"] = exchange_snapshot
    _save_pair(root, config_path, ticker, state, wallet)
    _save_attempt(root, attempt)
    alert = {
        "warning": warning,
        "owner": deepcopy(owner),
        "attempt": deepcopy(attempt),
        "state": {
            "base_ticker": ticker,
            "startup_blocked": True,
            "status": state.get("status"),
            "startup_block_reason": reason,
            "virt_debt": state.get("virt_debt"),
            "siphoning_reserve": state.get("siphoning_reserve"),
        },
        "wallet": {
            "balance": wallet.get("balance"),
            "positions": deepcopy(wallet.get("positions")),
            "long_entry_price": wallet.get("long_entry_price"),
            "short_entry_price": wallet.get("short_entry_price"),
            "raw_cash": raw_cash,
        },
        "exchange_position_snapshot": deepcopy(exchange_snapshot),
    }
    funding.atomic_save_json(str(alert_path(root, ticker)), alert)
    logger.critical("Manual practical MARKET blocked (%s): %s; owner=%s raw_cash=%s",
                    status, reason, owner.get("id") if isinstance(owner, dict) else None,
                    raw_cash)
    await _notify(config, f"{ticker}: {reason}", notifier=notifier)
    return state, attempt


def _require_account(account, params):
    if not isinstance(account, dict):
        raise ManualMarketError("Confirmed USDT account snapshot missing; zero orders")
    wallet = _dec(account.get("wallet"), "account wallet")
    available = _dec(account.get("available"), "account available")
    required = params["admission_required"]
    if wallet < required or available < required:
        raise ManualMarketError(
            f"Insufficient confirmed account funds for capital/reserve admission: "
            f"wallet={wallet} available={available} required={required}; zero orders")
    return wallet, available


async def _require_flat_account(connector):
    try:
        positions = await connector.get_positions()
    except Exception as error:
        raise ManualMarketError(f"Exchange positions unavailable; zero orders: {error}") from error
    if not isinstance(positions, dict):
        raise ManualMarketError("Exchange positions invalid; zero orders")
    for key, position in positions.items():
        if not isinstance(position, dict) or "qty" not in position:
            raise ManualMarketError(f"Exchange position invalid: {key}; zero orders")
        qty = _dec(position.get("qty"), f"exchange position {key}")
        if qty != 0:
            raise ManualMarketError(f"Account is not flat: {key} qty={qty}; zero orders")


async def _require_no_orders(connector):
    try:
        orders = await connector.get_open_orders()
    except Exception as error:
        raise ManualMarketError(f"Ordinary orders unavailable; zero orders: {error}") from error
    if not isinstance(orders, list) or orders:
        raise ManualMarketError("Ordinary orders not empty or unverified; zero orders")
    lookup = getattr(connector, "get_conditional_orders", None)
    if not callable(lookup):
        raise ManualMarketError("Conditional order lookup unavailable; zero orders")
    try:
        conditional = await lookup()
    except Exception as error:
        raise ManualMarketError(f"Conditional orders unavailable; zero orders: {error}") from error
    if not isinstance(conditional, list) or conditional:
        raise ManualMarketError("Conditional orders not empty or unverified; zero orders")


async def open_pair(connector, root, config_path, ticker, config, notifier=None,
                    register_owner=None, approval=None, observe_paper=None):
    root, config_path = Path(root), Path(config_path)
    params = validate_manual_config(ticker, config)
    lock_path = root / "core" / "manual_market_launch.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(lock_path), timeout=0)
    try:
        lock.acquire()
    except Timeout as error:
        raise ManualMarketError("Manual practical MARKET launch already in progress") from error
    try:
        if attempt_path(root, ticker).exists():
            raise ManualMarketError("Existing manual attempt requires reconciliation; repeat refused")
        if real_allocation.active_owner(root) is not None:
            raise ManualMarketError("Active REAL owner already exists; manual launch refused")
        if (root / "core" / f"operator_stop_{ticker}.json").exists():
            raise ManualMarketError("Existing stop marker blocks manual launch; reconciliation required")
        config_binding = config_digests(config_path)
        config_sha = config_binding["raw_sha256"]
        expected_registration_protected = registration_protected_digest(
            config_binding, ticker)
        try:
            account_key = real_allocation.account_key(connector)
        except Exception as error:
            raise ManualMarketError(f"Manual market account identity unavailable: {error}") from error
        if not callable(observe_paper):
            raise ManualMarketError("Exact PAPER binding observation required")
        _approval_check(approval, root, config_path, ticker, await observe_paper(), account_key)
        verify = getattr(connector, "verify_connection", None)
        if not callable(verify):
            raise ManualMarketError("Exchange connector verification unavailable; zero orders")
        try:
            await verify()
        except Exception as error:
            raise ManualMarketError(f"Exchange connection verification failed; zero orders: {error}") from error
        futures_client = getattr(connector, "futures_client", None)
        if futures_client is None or not callable(getattr(futures_client, "futures_create_order", None)):
            raise ManualMarketError("MARKET order adapter unavailable; zero orders")
        account_before = await connector.get_usdt_account()
        opening_wallet, opening_available = _require_account(account_before, params)
        await _require_flat_account(connector)
        await _require_no_orders(connector)
        try:
            hedge = await connector.get_hedge_mode()
        except Exception as error:
            raise ManualMarketError(f"Hedge mode unavailable; zero orders: {error}") from error
        if hedge is not True:
            raise ManualMarketError("Hedge Mode is not confirmed; zero orders")
        try:
            exchange_info = await connector.get_exchange_info()
        except Exception as error:
            raise ManualMarketError(f"Exchange symbol rules unavailable; zero orders: {error}") from error
        rules = validate_symbol_rules(exchange_info, ticker, params["min_notional"])
        try:
            rates = await connector.get_commission_rates(ticker)
        except Exception as error:
            raise ManualMarketError(f"Actual taker commission unavailable; zero orders: {error}") from error
        taker_rate, _fee_rate = parse_taker_rate(rates)
        try:
            book = await connector.get_order_book(ticker, limit=20)
        except Exception as error:
            raise ManualMarketError(f"Fresh order book unavailable; zero orders: {error}") from error
        book_view = validate_fresh_book(book, ticker, time.time())
        mark_price = await fresh_mark_price(connector, ticker)
        plan = plan_pair(params, rules, book_view, taker_rate, mark_price)
        if config_digest(config_path) != config_sha:
            raise ManualMarketError("Config changed during manual preflight; zero orders")
        if config_digests(config_path)["protected_sha256"] != config_binding["protected_sha256"]:
            raise ManualMarketError("Protected config changed during manual preflight; zero orders")
        for name in ("set_margin_type", "set_leverage"):
            if not callable(getattr(connector, name, None)):
                raise ManualMarketError(f"Exchange {name} unavailable; zero orders")
        _approval_check(approval, root, config_path, ticker, await observe_paper(), account_key)
        approval_sha = _durable_claim(root, approval)
        try:
            _approval_check(_verify_claim(root, approval_sha), root, config_path, ticker, await observe_paper(), account_key)
            await connector.set_margin_type(ticker, "CROSSED")
            _approval_check(_verify_claim(root, approval_sha), root, config_path, ticker, await observe_paper(), account_key)
            await connector.set_leverage(ticker, int(params["leverage"]))
        except Exception as error:
            raise ManualMarketError(f"CROSS/leverage setup failed; zero orders: {error}") from error
        _approval_check(_verify_claim(root, approval_sha), root, config_path, ticker, await observe_paper(), account_key)
        state, wallet = await real_allocation.prepare(connector, root, ticker, config)
        owner = real_allocation.active_owner(root)
        if (not isinstance(owner, dict) or owner.get("ticker") != ticker
                or owner.get("account_key") != account_key
                or _dec(owner.get("capital"), "owner capital") != params["capital"]
                or _dec(owner.get("reserve"), "owner reserve") != params["reserve"]):
            raise ManualMarketError("Manual owner allocation does not match preflight; reconciliation required")
        if (state.get("live_funding") or {}).get("allocation") != owner:
            raise ManualMarketError("Manual owner snapshot allocation mismatch; reconciliation required")
        state["share_trail"] = share_trail.fresh_state()
        state["share_trail_receipts"] = []
        state["share_trail_spec"] = share_trail.spec_fingerprint(
            params["trail_distance"], params["targets"],
            params["threshold_surplus"], params["threshold_deficit"])
        if register_owner is not None:
            registered = register_owner()
            if asyncio.iscoroutine(registered):
                await registered
            try:
                latest_binding = config_digests(config_path)
                latest_config = latest_binding["config"]
                if validate_manual_config(ticker, latest_config) != params:
                    raise ManualMarketError(
                        "Config parameters changed during owner registration; reconciliation required")
                if latest_config.get("live_swarm") != [ticker]:
                    raise ManualMarketError(
                        "Manual registration live_swarm is not exactly sole TRUST ticker")
                if latest_binding["protected_sha256"] != expected_registration_protected:
                    raise ManualMarketError(
                        "Protected config changed during owner registration outside expected "
                        "sole-TRUST live_swarm/PAPER tickers binding")
            except Exception as error:
                reason = str(error)
                blocked_attempt = {
                    "attempt_id": uuid4().hex, "ticker": ticker, "version": VERSION,
                    "approval_sha256": approval_sha,
                    "config_sha256": config_binding["raw_sha256"],
                    "protected_config_sha256": config_binding["protected_sha256"],
                    "config_tickers_sha256": config_binding["config_tickers_sha256"],
                    "account_key": account_key, "owner_id": owner["id"],
                    "status": "authorized", "created_at": time.time(),
                    "orders": {}, "fills": {}, "raw_cash": None,
                }
                try:
                    raw = str(compute_raw_cash(state, wallet, params, ticker)[1])
                except Exception:
                    raw = None
                try:
                    snapshot = await _safe_positions(connector)
                    state, blocked_attempt = await _block(
                        root, config_path, config, ticker, owner, blocked_attempt,
                        state, wallet, "blocked_registration", reason,
                        notifier=notifier, exchange_snapshot=snapshot, raw_cash=raw)
                except Exception as block_error:
                    raise ManualMarketBlocked(
                        f"Manual registration binding mismatch; durable block failed: "
                        f"{reason}; {block_error}") from block_error
                raise ManualMarketBlocked(reason) from error
            config_binding = latest_binding
            config_sha = config_binding["raw_sha256"]
        protected_sha = config_binding["protected_sha256"]
        tickers_sha = config_binding["config_tickers_sha256"]
        attempt_id = uuid4().hex
        attempt = {
            "attempt_id": attempt_id,
            "ticker": ticker,
            "version": VERSION,
            "approval_sha256": approval_sha,
            "config_sha256": config_sha,
            "protected_config_sha256": protected_sha,
            "config_tickers_sha256": tickers_sha,
            "account_key": account_key,
            "owner_id": owner["id"],
            "status": "authorized",
            "created_at": time.time(),
            "opening_account": {"wallet": str(opening_wallet), "available": str(opening_available)},
            "budget": {"capital": str(params["capital"]), "reserve_separate": str(params["reserve"]),
                       "virtual": str(params["virtual"]), "real_leg_budget": str(params["budget"])},
            "rules": {key: str(value) for key, value in rules.items()},
            "plan": plan,
            "mark_price": str(mark_price),
            "orders": {
                "LONG": {"leg": "LONG", "side": "BUY",
                         "client_order_id": "mm-" + uuid4().hex[:30]},
                "SHORT": {"leg": "SHORT", "side": "SELL",
                          "client_order_id": "mm-" + uuid4().hex[:30]},
            },
            "fills": {},
            "raw_cash": None,
        }
        state["startup_blocked"] = True
        state["startup_block_reason"] = "Manual MARKET first leg submission pending"
        state["status"] = "reconciliation_required"
        state["manual_market"] = {
            "attempt_id": attempt_id, "version": VERSION, "status": "authorized",
            "approval_sha256": approval_sha,
            "ticker": ticker, "owner_id": owner["id"],
            "config_sha256": config_sha, "protected_config_sha256": protected_sha,
            "config_tickers_sha256": tickers_sha, "account_key": account_key,
            "real_leg_budget": str(params["budget"]), "virtual": str(params["virtual"]),
            "plan": plan, "raw_cash": str(compute_raw_cash(state, wallet, params, ticker)[1]),
        }
        _save_pair(root, config_path, ticker, state, wallet)
        _save_attempt(root, attempt)
        try:
            verify_attempt_binding(root, config_path, ticker, connector, owner, read_attempt(root, ticker))
        except Exception as error:
            raw = str(compute_raw_cash(state, wallet, params, ticker)[1])
            state, attempt = await _block(
                root, config_path, config, ticker, owner, attempt, state, wallet,
                "blocked_binding", f"Manual attempt binding verification failed before first order: {error}",
                notifier=notifier, raw_cash=raw)
            raise ManualMarketBlocked(attempt["block_reason"]) from error
        if time.time() - book_view["fetched_at"] > BOOK_MAX_AGE_SEC:
            state, attempt = await _block(
                root, config_path, config, ticker, owner, attempt, state, wallet,
                "blocked_preflight", "Fresh order book expired before first MARKET order; zero orders",
                notifier=notifier, raw_cash=str(compute_raw_cash(state, wallet, params, ticker)[1]))
            raise ManualMarketBlocked("Fresh order book expired before first MARKET order; zero orders")
        first_leg = "LONG"
        second_leg = "SHORT"
        state["manual_market"]["status"] = "submitting_first"
        state["manual_market"]["raw_cash"] = str(compute_raw_cash(state, wallet, params, ticker)[1])
        attempt["status"] = "submitting_first"
        attempt["first_submitted_at"] = time.time()
        _save_pair(root, config_path, ticker, state, wallet)
        _save_attempt(root, attempt)
        try:
            verify_attempt_binding(root, config_path, ticker, connector, owner, read_attempt(root, ticker))
            _approval_check(_verify_claim(root, approval_sha), root, config_path, ticker, await observe_paper(), account_key, registered=True)
        except Exception as error:
            state, attempt = await _block(root, config_path, config, ticker, owner, attempt, state, wallet,
                "blocked_binding", f"Manual approval/binding changed before first order: {error}",
                notifier=notifier, raw_cash=str(compute_raw_cash(state, wallet, params, ticker)[1]))
            raise ManualMarketBlocked(attempt["block_reason"]) from error
        executor = PortfolioExecutor(connector, base_ticker=ticker)
        first_plan = plan["legs"][first_leg]
        first_order = attempt["orders"][first_leg]
        first_result = await executor.execute_manual_market_leg(
            symbol=ticker, leg=first_leg, side=first_order["side"],
            qty=_dec(first_plan["qty"], "first leg qty"),
            step_size=rules["step"], min_notional=rules["min_notional"],
            client_order_id=first_order["client_order_id"],
            price=_dec(first_plan["vwap"], "first leg vwap"),
            price_tick=rules["tick_size"], expected_taker_rate=taker_rate)
        if first_result.get("status") == "CONFIRMED":
            try:
                first_result = validate_confirmed_fill_record(
                    first_result, ticker=ticker, leg=first_leg,
                    expected_client_order_id=first_order["client_order_id"],
                    expected_taker_rate=taker_rate, price_tick=rules["tick_size"])
            except Exception as error:
                first_result = {
                    "status": "UNKNOWN", "order_id": first_result.get("order_id"),
                    "client_order_id": first_order["client_order_id"],
                    "requested_qty": first_plan["qty"],
                    "message": f"First leg receipt incompatible; no second leg: {error}",
                }
        if first_result.get("status") != "CONFIRMED":
            snapshot = await _safe_positions(connector)
            raw = str(compute_raw_cash(state, wallet, params, ticker)[1])
            attempt["first_order_result"] = first_result
            state, attempt = await _block(
                root, config_path, config, ticker, owner, attempt, state, wallet,
                "unknown" if first_result.get("status") == "UNKNOWN" else "blocked_no_fill",
                first_result.get("message") or "First MARKET leg not confirmed; no repeat and no second leg",
                notifier=notifier, exchange_snapshot=snapshot, raw_cash=raw)
            raise ManualMarketBlocked(attempt["block_reason"])
        try:
            state, wallet, first_applied, _new = apply_confirmed_fill(
                state, wallet, params, ticker, first_leg, first_result,
                expected_client_order_id=first_order["client_order_id"],
                expected_taker_rate=taker_rate, price_tick=rules["tick_size"])
        except Exception as error:
            snapshot = await _safe_positions(connector)
            raw = str(compute_raw_cash(state, wallet, params, ticker)[1])
            attempt["first_order_result"] = first_result
            state, attempt = await _block(
                root, config_path, config, ticker, owner, attempt, state, wallet,
                "unknown", f"First leg accounting receipt incompatible; no second leg: {error}",
                notifier=notifier, exchange_snapshot=snapshot, raw_cash=raw)
            raise ManualMarketBlocked(attempt["block_reason"]) from error
        if not _new:
            raise ManualMarketBlocked("First leg fill receipt already applied; reconciliation required")
        attempt["fills"][first_leg] = first_result
        attempt["orders"][first_leg].update({
            "order_id": first_result.get("order_id"),
            "trade_ids": first_result.get("trade_ids"),
            "status": first_result.get("reported_status"),
        })
        attempt["first_partial"] = bool(first_result.get("partial"))
        margin_first, raw_first = compute_raw_cash(state, wallet, params, ticker)
        attempt["raw_cash"] = str(raw_first)
        attempt["margin"] = str(margin_first)
        state["manual_market"].update({
            "status": "first_filled",
            "fills": deepcopy(attempt["fills"]),
            "raw_cash": str(raw_first),
            "margin": str(margin_first),
            "known_positions": deepcopy(wallet.get("positions")),
            "balance": deepcopy(wallet.get("balance")),
            "first_partial": bool(first_result.get("partial")),
        })
        attempt["status"] = "first_filled"
        attempt["first_filled_at"] = time.time()
        _save_pair(root, config_path, ticker, state, wallet)
        _save_attempt(root, attempt)
        if raw_first < 0:
            state, attempt = await _block(
                root, config_path, config, ticker, owner, attempt, state, wallet,
                "blocked_overrun",
                f"Actual first leg overran CASH budget: raw_cash={raw_first}; no second leg",
                notifier=notifier, raw_cash=str(raw_first))
            raise ManualMarketBlocked(attempt["block_reason"])
        try:
            book2 = await connector.get_order_book(ticker, limit=20)
            book2_view = validate_fresh_book(book2, ticker, time.time())
            rates2 = await connector.get_commission_rates(ticker)
            taker2, _fee2 = parse_taker_rate(rates2)
            mark2 = await fresh_mark_price(connector, ticker)
            second_plan = plan["legs"][second_leg]
            recheck = recheck_second_leg(
                params, rules, book2_view, taker2, first_result,
                second_plan, second_plan["qty"], mark2)
        except Exception as error:
            snapshot = await _safe_positions(connector)
            state, attempt = await _block(
                root, config_path, config, ticker, owner, attempt, state, wallet,
                "blocked_unpaired",
                f"Second leg fresh book/budget recheck failed; unpaired state retained: {error}",
                notifier=notifier, exchange_snapshot=snapshot, raw_cash=str(raw_first))
            raise ManualMarketBlocked(attempt["block_reason"]) from error
        attempt["second_recheck"] = recheck
        attempt["status"] = "submitting_second"
        attempt["second_submitted_at"] = time.time()
        state["startup_block_reason"] = "Manual MARKET second leg submission pending"
        state["manual_market"].update({
            "status": "submitting_second", "second_recheck": deepcopy(recheck)})
        _save_pair(root, config_path, ticker, state, wallet)
        _save_attempt(root, attempt)
        try:
            verify_attempt_binding(root, config_path, ticker, connector, owner, read_attempt(root, ticker))
            _approval_check(_verify_claim(root, approval_sha), root, config_path, ticker, await observe_paper(), account_key, registered=True)
        except Exception as error:
            snapshot = await _safe_positions(connector)
            state, attempt = await _block(
                root, config_path, config, ticker, owner, attempt, state, wallet,
                "blocked_unpaired",
                f"Manual attempt binding verification failed before second order: {error}",
                notifier=notifier, exchange_snapshot=snapshot, raw_cash=str(raw_first))
            raise ManualMarketBlocked(attempt["block_reason"]) from error
        if time.time() - book2_view["fetched_at"] > BOOK_MAX_AGE_SEC:
            snapshot = await _safe_positions(connector)
            state, attempt = await _block(
                root, config_path, config, ticker, owner, attempt, state, wallet,
                "blocked_unpaired", "Fresh order book expired before second MARKET order; unpaired block",
                notifier=notifier, exchange_snapshot=snapshot, raw_cash=str(raw_first))
            raise ManualMarketBlocked(attempt["block_reason"])
        second_order = attempt["orders"][second_leg]
        second_result = await executor.execute_manual_market_leg(
            symbol=ticker, leg=second_leg, side=second_order["side"],
            qty=_dec(second_plan["qty"], "second leg qty"),
            step_size=rules["step"], min_notional=rules["min_notional"],
            client_order_id=second_order["client_order_id"],
            price=_dec(recheck["vwap"], "second leg vwap"),
            price_tick=rules["tick_size"], expected_taker_rate=taker2)
        if second_result.get("status") == "CONFIRMED":
            try:
                second_result = validate_confirmed_fill_record(
                    second_result, ticker=ticker, leg=second_leg,
                    expected_client_order_id=second_order["client_order_id"],
                    expected_taker_rate=taker2, price_tick=rules["tick_size"])
            except Exception as error:
                second_result = {
                    "status": "UNKNOWN", "order_id": second_result.get("order_id"),
                    "client_order_id": second_order["client_order_id"],
                    "requested_qty": second_plan["qty"],
                    "message": f"Second leg receipt incompatible; no repeat: {error}",
                }
        if second_result.get("status") != "CONFIRMED":
            snapshot = await _safe_positions(connector)
            attempt["second_order_result"] = second_result
            state, attempt = await _block(
                root, config_path, config, ticker, owner, attempt, state, wallet,
                "unknown_second" if second_result.get("status") == "UNKNOWN" else "blocked_unpaired",
                second_result.get("message") or "Second MARKET leg not confirmed; unpaired state retained",
                notifier=notifier, exchange_snapshot=snapshot, raw_cash=str(raw_first))
            raise ManualMarketBlocked(attempt["block_reason"])
        try:
            state, wallet, second_applied, _new = apply_confirmed_fill(
                state, wallet, params, ticker, second_leg, second_result,
                expected_client_order_id=second_order["client_order_id"],
                expected_taker_rate=taker2, price_tick=rules["tick_size"])
        except Exception as error:
            snapshot = await _safe_positions(connector)
            attempt["second_order_result"] = second_result
            state, attempt = await _block(
                root, config_path, config, ticker, owner, attempt, state, wallet,
                "unknown_second", f"Second leg accounting receipt incompatible; no repeat: {error}",
                notifier=notifier, exchange_snapshot=snapshot, raw_cash=str(raw_first))
            raise ManualMarketBlocked(attempt["block_reason"]) from error
        if not _new:
            raise ManualMarketBlocked("Second leg fill receipt already applied; reconciliation required")
        attempt["fills"][second_leg] = second_result
        attempt["orders"][second_leg].update({
            "order_id": second_result.get("order_id"),
            "trade_ids": second_result.get("trade_ids"),
            "status": second_result.get("reported_status"),
        })
        attempt["second_partial"] = bool(second_result.get("partial"))
        margin_final, raw_final = compute_raw_cash(state, wallet, params, ticker)
        attempt["raw_cash"] = str(raw_final)
        attempt["margin"] = str(margin_final)
        attempt["completed_at"] = time.time()
        state["manual_market"].update({
            "status": "complete", "fills": deepcopy(attempt["fills"]),
            "raw_cash": str(raw_final), "margin": str(margin_final),
            "known_positions": deepcopy(wallet.get("positions")),
            "balance": deepcopy(wallet.get("balance")),
            "projected_cash_before_first": plan["projected_cash"],
            "second_recheck": deepcopy(recheck),
            "first_partial": bool(first_result.get("partial")),
            "second_partial": bool(second_result.get("partial")),
        })
        if raw_final < 0:
            state, attempt = await _block(
                root, config_path, config, ticker, owner, attempt, state, wallet,
                "blocked_overrun",
                f"Actual fills overran CASH budget: raw_cash={raw_final}; no auto compensation",
                notifier=notifier, raw_cash=str(raw_final))
            raise ManualMarketBlocked(attempt["block_reason"])
        state.pop("startup_blocked", None)
        state.pop("startup_block_reason", None)
        state.pop("status", None)
        state["rebalance_cycles"] = max(1, int(state.get("rebalance_cycles", 0) or 0))
        state["initial_build_completed_at"] = time.time()
        state["last_rebalance_price"] = float(_dec(plan["reference_price"], "reference price"))
        attempt["status"] = "complete"
        _save_pair(root, config_path, ticker, state, wallet)
        _save_attempt(root, attempt)
        return {
            "owner": deepcopy(owner),
            "attempt": deepcopy(attempt),
            "fills": deepcopy(attempt["fills"]),
            "plan": deepcopy(plan),
            "raw_cash": str(raw_final),
            "margin": str(margin_final),
            "state": deepcopy(state),
            "wallet": deepcopy(wallet),
        }
    finally:
        lock.release()


def _read_state_wallet(root, ticker):
    root = Path(root)
    sp = root / "core" / f"real_state_{ticker}.json"
    wp = root / "core" / f"shadow_state_{ticker}.json"
    if not sp.is_file() or not wp.is_file():
        raise ManualMarketError("Manual recovery requires existing state/wallet snapshots")
    try:
        state = json.loads(sp.read_text(encoding="utf-8"))
        wallet = json.loads(wp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ManualMarketError(f"Manual recovery snapshots unreadable: {error}") from error
    if not isinstance(state, dict) or not isinstance(wallet, dict):
        raise ManualMarketError("Manual recovery snapshots invalid")
    return state, wallet


def _copy_durable_fills(attempt, record):
    prepared = deepcopy(attempt)
    attempt_fills = prepared.get("fills") if isinstance(prepared.get("fills"), dict) else {}
    state_fills = record.get("fills") if isinstance(record.get("fills"), dict) else {}
    for leg, fill in state_fills.items():
        if isinstance(fill, dict):
            old = attempt_fills.get(leg)
            if isinstance(old, dict):
                keys = ("order_id", "executed_qty", "avg_price", "commission", "trade_ids")
                if any(str(old.get(k)) != str(fill.get(k)) for k in keys):
                    raise ManualMarketError(
                        f"Manual recovery fill conflict for {leg}; reconciliation required")
            attempt_fills[leg] = deepcopy(fill)
    prepared["fills"] = attempt_fills
    for leg, fill in attempt_fills.items():
        if isinstance(fill, dict):
            prepared.setdefault("orders", {}).setdefault(leg, {}).update({
                "order_id": fill.get("order_id"),
                "trade_ids": fill.get("trade_ids"),
                "status": fill.get("reported_status"),
            })
    if record.get("raw_cash") is not None:
        prepared["raw_cash"] = record.get("raw_cash")
        prepared["margin"] = record.get("margin")
    return prepared


async def recover_incomplete_attempt(root, config_path, config, ticker, connector,
                                     owner, attempt, notifier=None):
    """Reconcile an interrupted manual attempt from durable bytes without new orders."""
    root, config_path = Path(root), Path(config_path)
    sp = root / "core" / f"real_state_{ticker}.json"
    wp = root / "core" / f"shadow_state_{ticker}.json"
    try:
        recovery_status, _, _ = funding.recover_funding_boundary(str(sp), str(wp))
    except Exception as error:
        raise ManualMarketError(f"Manual attempt WAL recovery failed: {error}") from error
    if recovery_status == funding.RECOVERY_FAILED:
        raise ManualMarketError("Manual attempt WAL recovery failed; reconciliation required")
    state, wallet = _read_state_wallet(root, ticker)
    record = state.get("manual_market") if isinstance(state.get("manual_market"), dict) else {}
    prepared = _copy_durable_fills(attempt, record)
    state_fills = record.get("fills") if isinstance(record.get("fills"), dict) else {}
    if (record.get("status") == "complete"
            and {"LONG", "SHORT"}.issubset(set(state_fills))
            and record.get("raw_cash") is not None
            and not state.get("startup_blocked")
            and state.get("status") not in ("portfolio_default", "modeled_liquidation",
                                            "reconciliation_required")):
        synced = deepcopy(prepared)
        synced["fills"] = deepcopy(state_fills)
        synced["raw_cash"] = record.get("raw_cash")
        synced["margin"] = record.get("margin")
        synced["status"] = "complete"
        synced["recovered_at"] = time.time()
        synced["recovered_from_pair_snapshot"] = True
        _save_attempt(root, synced)
        return synced

    attempt_status = prepared.get("status") or "unknown"
    state_status = record.get("status") or "unknown"
    has_fills = bool(state_fills or prepared.get("fills"))
    if (attempt_status == "submitting_second" or state_status == "submitting_second"
            or attempt_status.startswith("unknown_second")):
        next_status = "unknown_second"
        reason = ("Interrupted manual MARKET second leg submission; first confirmed facts preserved; "
                  "unknown outcome may include exchange execution; no repeat")
    elif attempt_status in ("authorized", "submitting_first") or state_status in ("authorized", "submitting_first"):
        next_status = "blocked_unpaired" if has_fills else "unknown"
        reason = ("Interrupted manual MARKET first leg submission; unknown outcome may include "
                  "exchange execution; no repeat")
    elif has_fills or attempt_status in ("first_filled", "blocked_unpaired") or state_status in (
            "first_filled", "blocked_unpaired"):
        next_status = "blocked_unpaired"
        reason = ("Interrupted manual MARKET attempt after confirmed first leg; unpaired state "
                  "preserved; no second order repeat")
    elif attempt_status.startswith(("unknown", "blocked")) or state_status.startswith(("unknown", "blocked")):
        next_status = attempt_status if attempt_status.startswith(("unknown", "blocked")) else state_status
        reason = (prepared.get("block_reason") or record.get("block_reason")
                  or "Manual attempt requires reconciliation; no repeat")
    else:
        next_status = "unknown"
        reason = ("Interrupted manual MARKET attempt; unknown outcome may include exchange execution; "
                  "no repeat")
    prepared["status"] = next_status
    prepared["block_reason"] = reason
    if prepared.get("raw_cash") is None and record.get("raw_cash") is not None:
        prepared["raw_cash"] = record.get("raw_cash")
    raw_cash = prepared.get("raw_cash")
    if raw_cash is None:
        try:
            raw_cash = str(compute_raw_cash(
                state, wallet, validate_manual_config(ticker, config), ticker)[1])
        except Exception:
            raw_cash = None
    snapshot = await _safe_positions(connector)
    _, recovered_attempt = await _block(
        root, config_path, config or {}, ticker, owner, prepared, state, wallet,
        next_status, reason, notifier=notifier, exchange_snapshot=snapshot,
        raw_cash=(str(raw_cash) if raw_cash is not None else None))
    return recovered_attempt


async def recover_missing_attempt(root, config_path, config, ticker, connector,
                                  owner, notifier=None):
    root, config_path = Path(root), Path(config_path)
    sp = root / "core" / f"real_state_{ticker}.json"
    wp = root / "core" / f"shadow_state_{ticker}.json"
    try:
        funding.recover_funding_boundary(str(sp), str(wp))
    except Exception:
        pass
    state, wallet = _read_state_wallet(root, ticker)
    record = state.get("manual_market") if isinstance(state.get("manual_market"), dict) else {}
    attempt = {
        "attempt_id": record.get("attempt_id") or uuid4().hex,
        "ticker": ticker, "version": record.get("version") or VERSION,
        "config_sha256": record.get("config_sha256") or config_digest(config_path),
        "protected_config_sha256": record.get("protected_config_sha256"),
        "config_tickers_sha256": record.get("config_tickers_sha256"),
        "account_key": record.get("account_key") or (owner or {}).get("account_key") or "",
        "owner_id": (owner or {}).get("id"),
        "status": record.get("status") or "unknown",
        "orders": {}, "fills": deepcopy(record.get("fills") or {}),
        "raw_cash": record.get("raw_cash"),
    }
    return await recover_incomplete_attempt(
        root, config_path, config, ticker, connector, owner, attempt, notifier=notifier)


async def record_rebalance_overrun(root, config_path, config, ticker, connector,
                                   state, wallet, raw_cash, reason=None, notifier=None):
    root, config_path = Path(root), Path(config_path)
    raw_cash = _dec(raw_cash, "raw_cash")
    reason = reason or (f"Actual CASH deficit after practical rebalance: raw_cash={raw_cash}; "
                        "no auto compensation")
    owner = real_allocation.active_owner(root)
    try:
        attempt = read_attempt(root, ticker)
    except Exception:
        attempt = None
    if isinstance(owner, dict) and isinstance(attempt, dict):
        snapshot = await _safe_positions(connector)
        state, _ = await _block(
            root, config_path, config or {}, ticker, owner, attempt, state, wallet,
            "blocked_overrun", reason, notifier=notifier, exchange_snapshot=snapshot,
            raw_cash=str(raw_cash))
        return state
    state = deepcopy(state)
    state["startup_blocked"] = True
    state["status"] = "reconciliation_required"
    state["startup_block_reason"] = reason
    state["manual_market_warning"] = {
        "at": time.time(), "status": "blocked_overrun", "reason": reason,
        "ticker": ticker, "owner_id": (owner or {}).get("id") if isinstance(owner, dict) else None,
        "requires_manual_reconciliation": True, "raw_cash": str(raw_cash),
        "positions": deepcopy(wallet.get("positions")) if isinstance(wallet, dict) else None,
    }
    if isinstance(state.get("manual_market"), dict):
        state["manual_market"].update({
            "status": "blocked_overrun", "block_reason": reason,
            "raw_cash": str(raw_cash), "operator_warning": state["manual_market_warning"],
            "known_positions": deepcopy(wallet.get("positions")),
            "balance": deepcopy(wallet.get("balance")),
        })
    _save_pair(root, config_path, ticker, state, wallet)
    return state


async def mark_worker_start_failure(root, config_path, config, ticker, owner, attempt,
                                    state, wallet, reason, notifier=None):
    snapshot = None
    raw = None
    try:
        raw = str(compute_raw_cash(state, wallet, validate_manual_config(ticker, config), ticker)[1])
    except Exception:
        pass
    state, attempt = await _block(
        root, config_path, config, ticker, owner, attempt, state, wallet,
        "blocked_worker_start", f"Manual worker start failed; owner/fills retained: {reason}",
        notifier=notifier, exchange_snapshot=snapshot, raw_cash=raw)
    return state, attempt
