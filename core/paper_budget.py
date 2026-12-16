"""Fixed PAPER capital pool; allocations survive process and config changes."""

import json
import sqlite3
import time
import math
import random
from decimal import Decimal
from contextlib import closing as ctx_closing
import os
import errno

def _read_bytes_with_retry(path, retries=3, delay=0.05):
    """Read file bytes with retry on PermissionError (Windows transient locks)."""
    for attempt in range(retries):
        try:
            return path.read_bytes()
        except PermissionError as e:
            if attempt == retries - 1:
                raise
            time.sleep(delay)
        except OSError as e:
            if e.errno != errno.EACCES or attempt == retries - 1:
                raise
            time.sleep(delay)
    # Should not reach here
    return path.read_bytes()


def confirm_close(root, ticker):
    from core.storage import safe_save_json_sync
    state_path = root/'core'/f'paper_state_{ticker}.json'
    wallet_path = root/'core'/f'paper_shadow_{ticker}.json'
    state = json.loads(state_path.read_text(encoding='utf-8'))
    wallet = json.loads(wallet_path.read_text(encoding='utf-8'))
    positions = wallet.get('positions', {})
    if (not state.get('paper_close_complete')
            or state.get('base_ticker') != ticker or wallet.get('base_ticker') != ticker
            or any(state.get(k) for k in ('rebalance_inflight', 'initial_build_pending', 'startup_blocked', 'cash_invariant_violation'))
            or state.get('funding_halt', {}).get('active')
            or not all(f'{ticker}_{leg}' in positions for leg in ('LONG', 'SHORT'))
            or any(not Decimal(str(q)).is_finite() or Decimal(str(q)) != 0 for q in positions.values())):
        raise ValueError('PAPER close is not confirmed; allocation retained')
    config = json.loads((root/'config.json').read_text(encoding='utf-8'))
    equity = amount(wallet['balance']) + amount(state.get('siphoning_reserve', 0))
    key = 'probation_period_days' if equity > amount(state['initial_tpv']) else 'toxic_cooldown_days'
    days = float(config.get(key, .01 if key == 'probation_period_days' else .1))
    if not math.isfinite(days) or days < 0:
        raise ValueError('Invalid PAPER cooldown')
    if not state.get('paper_closed_at'):
        state['paper_closed_at'] = time.time()
        state['restart_not_before'] = state['paper_closed_at'] + days * 86400
        safe_save_json_sync(str(state_path), state)
    suffix = f"{state['started_at']}:{state.get('rebalance_cycles', 0)}"
    receipts = wallet.get('share_fill_receipts', {})
    event = next((r.get('event_id') for r in receipts.values()
                  if r.get('event_id') in (f'stop:{suffix}', f'trailing:{suffix}')), None)
    if not event:
        raise ValueError('PAPER closing receipts missing; allocation retained')
    archive = root/'history'/f"paper_close_{ticker}_{state['started_at']}.json"
    archive.parent.mkdir(exist_ok=True)
    safe_save_json_sync(str(archive), {'state':state, 'paper_state':wallet,
                                     'timestamp':state['paper_closed_at'], 'close_event':event})
    returned, blocked = reconcile_terminal_allocations(root)
    if ticker in blocked:
        raise ValueError(blocked[ticker])
    return returned


def amount(value):
    value = Decimal(str(value))
    if not value.is_finite() or value < 0:
        raise ValueError("Invalid PAPER capital")
    return value.quantize(Decimal("0.00000001"))


def database(root):
    from pathlib import Path
    return Path(root) / "core/paper_budget.sqlite"


def selection_ready(root, config):
    if not database(root).exists():
        return True
    with ctx_closing(sqlite3.connect(database(root).resolve().as_uri()+'?mode=ro', uri=True)) as db:
        latest = db.execute("SELECT coalesce(max(ts),0) FROM events WHERE kind='return'").fetchone()[0]
    return time.time() >= latest + max(300, float(config.get('supervisor_interval_days', .125))*86400)


def initialize(root, slots, capital, states, closed_result=0):
    initial = amount(capital) * int(slots)
    if initial <= 0:
        raise ValueError("PAPER initial budget must be positive")
    with ctx_closing(sqlite3.connect(database(root))) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE IF NOT EXISTS account(initial TEXT, cash TEXT, created REAL)")
        db.execute("CREATE TABLE IF NOT EXISTS allocations(ticker TEXT PRIMARY KEY, capital TEXT, released INTEGER, session TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS events(ts REAL, ticker TEXT, kind TEXT, amount TEXT)")
        if db.execute("SELECT count(*) FROM account").fetchone()[0]:
            db.commit()
            return
        reserved = sum((amount(s["initial_tpv"]) for s in states.values()), Decimal(0))
        funded = (initial + Decimal(str(closed_result))).quantize(Decimal("0.00000001"))
        if not funded.is_finite() or funded < 0 or reserved > funded:
            raise ValueError("Existing PAPER allocations exceed fixed system budget")
        db.execute("INSERT INTO account VALUES(?,?,?)", (str(initial), str(funded-reserved), time.time()))
        db.execute("INSERT INTO events VALUES(?,?,?,?)", (time.time(), "SYSTEM", "migration_result", str(closed_result)))
        for ticker, state in states.items():
            if not state.get("started_at"):
                raise ValueError("Cannot adopt unidentified PAPER session")
            db.execute("INSERT INTO allocations VALUES(?,?,0,?)", (ticker, str(amount(state['initial_tpv'])), str(state['started_at'])))
            db.execute("INSERT INTO events VALUES(?,?,?,?)", (time.time(), ticker, "adopt", str(amount(state['initial_tpv']))))
        db.commit()


def _safe_available(root, db):
    path = database(root).parents[1] / "config.json"
    config = json.loads(_read_bytes_with_retry(path)) if path.exists() else {}
    legacy = config.get("siphoning_credits") or {}
    credited = Decimal(0)
    for identity, value in (config.get("paper_safe_credits") or {}).items():
        value = Decimal(str(value))
        if (not identity.startswith("paper:") or identity in legacy
                or not value.is_finite() or value <= 0):
            raise ValueError("Invalid PAPER SAFE receipt")
        credited += value
    spent = sum((amount(v) for (v,) in db.execute(
        "SELECT amount FROM events WHERE kind='safe_topup'")), Decimal(0))
    if spent > credited:
        raise ValueError("PAPER SAFE ledger is underfunded")
    return credited - spent


def reserve(root, ticker, requested, *, fund_from_safe=False):
    with ctx_closing(sqlite3.connect(database(root))) as db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT capital,released,session FROM allocations WHERE ticker=?", (ticker,)).fetchone()
        if old and not old[1]:
            db.rollback()
            return float(old[0]), False, old[2]
        cash = amount(db.execute("SELECT cash FROM account").fetchone()[0])
        capital = amount(requested)
        shortfall = max(Decimal(0), capital - cash)
        if capital <= 0 or (shortfall and (not fund_from_safe or _safe_available(root, db) < shortfall)):
            db.rollback()
            return 0, True, None
        if shortfall:
            db.execute("INSERT INTO events VALUES(?,?,?,?)", (time.time(), ticker, "safe_topup", str(shortfall)))
        db.execute("UPDATE account SET cash=?", (str(cash+shortfall-capital),))
        db.execute("INSERT OR REPLACE INTO allocations VALUES(?,?,0,NULL)", (ticker, str(capital)))
        db.execute("INSERT INTO events VALUES(?,?,?,?)", (time.time(), ticker, "reserve", str(capital)))
        db.commit()
        return float(capital), True, None


def bind(root, ticker, state):
    with ctx_closing(sqlite3.connect(database(root))) as db:
        row = db.execute("SELECT capital,session,released FROM allocations WHERE ticker=?", (ticker,)).fetchone()
        if not row or row[2] or amount(row[0]) != amount(state["initial_tpv"]):
            db.rollback()
            raise ValueError("PAPER allocation/state mismatch")
        identity = str(state["started_at"])
        if row[1] is not None and row[1] != identity:
            db.rollback()
            raise ValueError("PAPER session identity mismatch")
        db.execute("UPDATE allocations SET session=? WHERE ticker=?", (identity, ticker))
        db.commit()


def safe_receipts(root, ticker, state):
    """Exact positive external SAFE credit receipts bound to this session."""
    config_path = root / "config.json"
    if not config_path.exists():
        return []
    config = json.loads(config_path.read_text(encoding='utf-8'))
    identity = f":{ticker}:{state.get('started_at')}:{state.get('rebalance_cycles', 0)}"
    receipts = []
    legacy = config.get("siphoning_credits") or {}
    paper = config.get("paper_safe_credits") or {}
    for value in (legacy.get(f"paper{identity}"), legacy.get(f"real{identity}"), paper.get(f"paper{identity}")):
        if value is None:
            continue
        credited = amount(value)
        if credited <= 0:
            raise ValueError("Invalid SAFE credit receipt")
        receipts.append(credited)
    return receipts


def pending_restart_capital(root, ticker, state, wallet):
    """Prove that a new unbound reservation follows this already returned close."""
    with ctx_closing(sqlite3.connect(database(root).resolve().as_uri()+'?mode=ro', uri=True)) as db:
        with db:
            db.execute("BEGIN")
            row = db.execute("SELECT capital FROM allocations WHERE ticker=? AND released=0 AND session IS NULL",
                             (ticker,)).fetchone()
            if row is None:
                return None
            events = db.execute(
                "SELECT ts,kind,amount FROM events WHERE ticker=? AND kind IN ('reserve','adopt','return')"
                " ORDER BY rowid DESC LIMIT 3", (ticker,)).fetchall()
    identity = str(state["started_at"])
    opened = Decimal(identity)
    closed = Decimal(str(state.get("paper_closed_at", 0)))
    positions = wallet.get("positions", {})
    if (not ticker.isascii() or not ticker.isalnum() or not opened.is_finite() or not closed.is_finite()
            or not 0 < opened <= closed or not state.get("paper_close_complete")
            or state.get("base_ticker") != ticker or wallet.get("base_ticker") != ticker
            or not all(f"{ticker}_{leg}" in positions for leg in ("LONG", "SHORT"))
            or any(Decimal(str(q)) != 0 for q in positions.values())
            or any(state.get(k) for k in ("rebalance_inflight", "initial_build_pending", "startup_blocked", "cash_invariant_violation"))
            or (state.get("funding_halt") or {}).get("active")
            or list(database(root).parent.glob(f"paper_state_{ticker}.json.funding_intent*"))):
        raise ValueError(f"PAPER pending restart requires a confirmed flat close: {ticker}")
    safed = amount(state.get("siphoning_reserve", 0))
    if safed and safe_receipts(root, ticker, state) != [safed]:
        raise ValueError(f"PAPER pending restart SAFE receipt mismatch: {ticker}")
    archive = json.loads(_read_bytes_with_retry(database(root).parents[1] / "history" /
                                               f"paper_close_{ticker}_{identity}.json"))
    suffix = f"{identity}:{state.get('rebalance_cycles', 0)}"
    event = archive.get("close_event")
    if (archive.get("state") != state or archive.get("paper_state") != wallet
            or Decimal(str(archive.get("timestamp"))) != closed
            or event not in (f"stop:{suffix}", f"trailing:{suffix}")
            or not any(r.get("event_id") == event and r.get("type") == leg
                       and r.get("symbol") == f"{ticker}_{leg}" and str(r.get("reduce_only")).lower() == "true"
                       for leg in ("LONG", "SHORT")
                       if (r := wallet.get("share_fill_receipts", {}).get(f"paper-close:{event}:{leg}", {})))):
        raise ValueError(f"PAPER pending restart archive mismatch: {ticker}")
    if len(events) != 3:
        raise ValueError(f"PAPER pending restart has no prior capital return: {ticker}")
    reserved, returned, previous = events
    if (reserved[1] != "reserve" or returned[1] != "return" or previous[1] not in ("reserve", "adopt")
            or not (previous[0] <= (float(opened) if previous[1] == "reserve" else returned[0])
                    and float(closed) <= returned[0] < reserved[0])
            or amount(row[0]) != amount(reserved[2]) or amount(returned[2]) != amount(wallet["balance"])
            or abs(amount(wallet["balance"]) + safed - Decimal(str(state["last_tpv"]))) > Decimal("0.0001")):
        raise ValueError(f"PAPER pending restart ledger mismatch: {ticker}")
    return amount(row[0])


def release(root, ticker, state, wallet, rotation=False):
    if not state.get("paper_close_complete") or any(Decimal(str(q)) != 0 for q in wallet.get("positions", {}).values()):
        raise ValueError("PAPER capital return requires confirmed flat close")
    equity = amount(wallet["balance"]) + amount(state.get("siphoning_reserve", 0))
    if abs(equity - Decimal(str(state['last_tpv']))) > Decimal('0.0001'):
        raise ValueError("PAPER closing equity mismatch")
    # SAFE stays external: only the deployable pool delta returns, and only once
    # the matching external credit receipt proves the reserve left the pool.
    deployable, safed = amount(wallet["balance"]), amount(state.get("siphoning_reserve", 0))
    if safed > 0 and safe_receipts(root, ticker, state) != [safed]:
        raise ValueError("SAFE receipt pending or mismatched; capital retained")
    with ctx_closing(sqlite3.connect(database(root))) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT released,session,capital FROM allocations WHERE ticker=?", (ticker,)).fetchone()
        if not row or row[1] != str(state['started_at']):
            db.rollback()
            raise ValueError("PAPER release identity mismatch")
        rebased = "initial_tpv" in state and amount(row[2]) != amount(state["initial_tpv"])
        if rebased and not (state.get("stop_reason") == "siphon"
                            and safe_receipts(root, ticker, state) == [safed] and safed > 0):
            db.rollback()
            raise ValueError("PAPER terminal ticker/capital mismatch")
        if row[0]:
            db.rollback()
            return
        cash = amount(db.execute("SELECT cash FROM account").fetchone()[0])
        db.execute("UPDATE account SET cash=?", (str(cash+deployable),))
        db.execute("UPDATE allocations SET released=1 WHERE ticker=?", (ticker,))
        db.execute("INSERT INTO events VALUES(?,?,?,?)", (time.time(), ticker, "return", str(deployable)))
        if rotation and deployable < amount(row[2]):
            db.execute("INSERT INTO events VALUES(?,?,?,?)", (time.time(), ticker, "rotation_loss", str(deployable-amount(row[2]))))
        db.commit()


def ticker_history(root, ticker):
    closed, opening, loss_at = Decimal(0), None, 0.0
    with ctx_closing(sqlite3.connect(database(root).resolve().as_uri()+"?mode=ro", uri=True)) as db:
        for ts, kind, value in db.execute("SELECT ts,kind,amount FROM events WHERE ticker=? ORDER BY rowid", (ticker,)):
            if kind in ("reserve", "adopt"):
                opening = amount(value)
            elif kind == "return":
                if opening is None:
                    raise ValueError("PAPER return without opening allocation")
                closed += amount(value)-opening
                opening = None
            elif kind == "rotation_loss":
                loss_at = max(loss_at, ts)
        row = db.execute("SELECT released,session FROM allocations WHERE ticker=?", (ticker,)).fetchone()
    return {"closed_net": float(closed), "loss_at": loss_at,
            "active_session": row[1] if row and not row[0] else None}


def read_budget(root):
    path = database(root)
    if not path.exists():
        return None
    with ctx_closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        initial, cash, created = db.execute("SELECT initial,cash,created FROM account").fetchone()
        allocations = {t:float(c) for t,c in db.execute("SELECT ticker,capital FROM allocations WHERE released=0")}
        excluded = sum(float(row[0]) for row in db.execute("SELECT amount FROM events WHERE kind='excluded_historical_gain'"))
    return {"initial":float(initial), "cash":float(cash), "created":created, "allocations":allocations,
            "unverified_historical_gain":excluded}


def reconcile_terminal_allocations(root, recover=False):
    """Return proven terminal wallets independently of process presence."""
    if not database(root).exists():
        return [], {}
    with ctx_closing(sqlite3.connect(database(root).resolve().as_uri()+"?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT ticker,capital,session FROM allocations WHERE released=0").fetchall()
    returned, blocked = [], {}
    from core.storage import safe_load_json_sync

    def _read_bytes_with_retries(path: str, retries: int = 5) -> bytes:
        """Read file bytes with retries on transient PermissionError/OSError."""
        last_err = None
        for attempt in range(retries):
            try:
                return Path(path).read_bytes()
            except (PermissionError, OSError) as e:
                last_err = e
                if attempt == retries - 1:
                    raise
                time.sleep(0.05 + random.random() * 0.1)
        raise last_err

    for ticker, capital, identity in rows:
        try:
            if not ticker.isascii() or not ticker.isalnum():
                raise ValueError("Unidentified PAPER allocation")
            if not identity:
                state = safe_load_json_sync(str(root/"core"/f"paper_state_{ticker}.json"), {})
                if state.get("paper_close_complete"):
                    wallet = json.loads(_read_bytes_with_retry(root/"core"/f"paper_shadow_{ticker}.json"))
                    if pending_restart_capital(root, ticker, state, wallet) is not None:
                        continue
                raise ValueError("Unidentified PAPER allocation")
            number = Decimal(identity)
            if not number.is_finite() or number <= 0:
                raise ValueError("Invalid PAPER identity")
            state_path = root/"core"/f"paper_state_{ticker}.json"
            wallet_path = root/"core"/f"paper_shadow_{ticker}.json"
            archive_path = root/"history"/f"paper_close_{ticker}_{identity}.json"
            state_raw, wallet_raw = _read_bytes_with_retry(state_path), _read_bytes_with_retry(wallet_path)
            state, wallet = json.loads(state_raw), json.loads(wallet_raw)
            if str(state.get("started_at")) != identity:
                raise ValueError("PAPER allocation/state identity mismatch")
            if not state.get("paper_close_complete") and not archive_path.exists():
                continue
            if recover and state.get('paper_close_complete') and (not archive_path.exists() or not state.get('paper_closed_at')):
                confirm_close(root, ticker)
                returned.append(ticker)
                continue
            archive_raw = _read_bytes_with_retry(archive_path)
            archive = json.loads(archive_raw)
            if archive.get("state") != json.loads(state_raw) or archive.get("paper_state") != json.loads(wallet_raw) or not archive.get("close_event"):
                raise ValueError("PAPER terminal archive/state/wallet mismatch")
            if state.get("base_ticker") != ticker or wallet.get("base_ticker") != ticker:
                raise ValueError("PAPER terminal ticker/capital mismatch")
            if amount(state["initial_tpv"]) != amount(capital):
                # Legacy SAFE-rebased sessions release only with a proven external
                # receipt; without one the capital stays allocated (fail-closed).
                if state.get("stop_reason") != "siphon":
                    raise ValueError("PAPER terminal ticker/capital mismatch")
                if safe_receipts(root, ticker, state) != [amount(state.get("siphoning_reserve", 0))]:
                    continue
            # No pool return before the receipt: a pending SAFE credit retains the
            # allocation instead of blocking the confirmed close.
            if amount(state.get("siphoning_reserve", 0)) > 0 and \
                    safe_receipts(root, ticker, state) != [amount(state.get("siphoning_reserve", 0))]:
                continue
            positions = wallet.get("positions", {})
            if not all(f"{ticker}_{leg}" in positions for leg in ("LONG", "SHORT")):
                raise ValueError("PAPER terminal positions missing")
            if any(not Decimal(str(q)).is_finite() or Decimal(str(q)) != 0 for q in positions.values()):
                raise ValueError("PAPER terminal positions are not flat")
            if any(state.get(k) for k in ("rebalance_inflight", "initial_build_pending", "startup_blocked", "cash_invariant_violation")) or state.get("funding_halt", {}).get("active"):
                raise ValueError("PAPER terminal execution/accounting unresolved")
            if list(state_path.parent.glob(state_path.name+".funding_intent*")):
                raise ValueError("PAPER terminal funding intent unresolved")
            receipts = wallet.get("share_fill_receipts", {})
            suffix = f"{identity}:{state.get('rebalance_cycles', 0)}"
            if archive["close_event"] not in (f"stop:{suffix}", f"trailing:{suffix}"):
                raise ValueError("PAPER terminal archive event mismatch")
            closing = [(key, receipt) for key, receipt in receipts.items()
                       if receipt.get("event_id") in (f"stop:{suffix}", f"trailing:{suffix}")]
            if not closing or any(
                receipt.get("type") not in ("LONG", "SHORT")
                or key != f"paper-close:{receipt['event_id']}:{receipt['type']}"
                or receipt.get("symbol") != f"{ticker}_{receipt['type']}"
                or str(receipt.get("reduce_only")).lower() != "true"
                for key, receipt in closing):
                raise ValueError("PAPER terminal closing receipts missing or inconsistent")
            # Integrity check: compare current bytes with the snapshot we parsed from.
            if state_path.read_bytes() != state_raw or wallet_path.read_bytes() != wallet_raw:
                raise ValueError("PAPER terminal snapshots changed during reconciliation")
            release(root, ticker, state, wallet)
            returned.append(ticker)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError) as error:
            blocked[ticker] = str(error)
    return returned, blocked


def cumulative_cycles(root, ticker, current):
    """Count each confirmed PAPER session once, preserving current-session metrics."""
    sessions = {}
    for path in sorted((root/'history').glob(f'paper_close_{ticker}_*.json')):
        archive = json.loads(path.read_text(encoding='utf-8'))
        state, wallet = archive['state'], archive['paper_state']
        identity, count = str(state['started_at']), state['rebalance_cycles']
        if (state.get('base_ticker') != ticker or wallet.get('base_ticker') != ticker
                or not state.get('paper_close_complete') or type(count) is not int or count < 0
                or not all(f'{ticker}_{leg}' in wallet.get('positions', {}) for leg in ('LONG', 'SHORT'))
                or any(not Decimal(str(q)).is_finite() or Decimal(str(q)) != 0 for q in wallet['positions'].values())
                or any(state.get(k) for k in ('rebalance_inflight', 'initial_build_pending', 'startup_blocked', 'cash_invariant_violation'))
                or state.get('funding_halt', {}).get('active')
                or archive.get('close_event') not in (f'stop:{identity}:{count}', f'trailing:{identity}:{count}')
                or not any(r.get('event_id') == archive['close_event'] for r in wallet.get('share_fill_receipts', {}).values())):
            raise ValueError('Unconfirmed PAPER cycle history')
        if identity in sessions and sessions[identity] != count:
            raise ValueError('Conflicting PAPER session cycles')
        sessions[identity] = count
    identity, count = str(current['started_at']), current.get('rebalance_cycles', 0)
    if current.get('base_ticker') != ticker or type(count) is not int or count < 0:
        raise ValueError('Invalid current PAPER session cycles')
    if identity in sessions and sessions[identity] != count:
        raise ValueError('Conflicting current PAPER session cycles')
    sessions[identity] = count
    return sum(sessions.values())
