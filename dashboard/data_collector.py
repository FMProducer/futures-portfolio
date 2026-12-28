#!/usr/bin/env python3
"""
Data Collector — сбор метрик из файлов состояния и логов (READ-ONLY).

НЕ изменяет файлы бота. Только читает:
  - state-файлы (paper_state_*.json, real_state_*.json)
  - shadow-файлы (paper_shadow_*.json, shadow_state_*.json)
  - логи (logs/*.log, PM2 logs)
  - PM2 processes (existing daemon RPC only)
  - config.json (только чтение)
"""

import hashlib
import json
import math
import sqlite3
import time
import os
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.pm2_status import read_pm2_status
from core.paper_budget import ticker_history
try:
    from .log_reader import read_tail, line_count
except ImportError:
    from log_reader import read_tail, line_count
from typing import Any, Optional

import yaml

# ─── Config ───────────────────────────────────────────────────

DASHBOARD_DIR = Path(__file__).parent
CONFIG_PATH = DASHBOARD_DIR / "config.yaml"

with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    config = yaml.safe_load(f)

PROJECT_PATH = Path(config["paths"]["project"])
STATE_PATH = PROJECT_PATH / "core"
LOGS_PATH = Path(config["paths"]["logs"])
DATA_PATH = Path(config["paths"]["data"])
PM2_LOGS_PATH = Path(config["paths"]["pm2_logs"])

HEARTBEAT_MAX_AGE_SEC = 120
_PM2_UNSET = object()


# ─── Helpers ──────────────────────────────────────────────────


def _read_json(path: Path) -> Optional[dict]:
    """Безопасное чтение JSON."""
    try:
        if path.exists() and path.stat().st_size > 0:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except (json.JSONDecodeError, OSError):
        pass
    return None


def _find_state_files(mode: str) -> list[str]:
    """Найти все тикеры по state-файлам."""
    pattern = f"{mode}_state_*.json"
    files = list(STATE_PATH.glob(pattern))
    return [f.stem.replace(f"{mode}_state_", "") for f in files]


def _active_real_owner_tickers() -> set:
    """Read active REAL owner tickers from the SQLite ledger (mode=ro, best effort)."""
    ledger = STATE_PATH / "real_budget.sqlite"
    if not ledger.is_file():
        return set()
    try:
        with closing(sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db, db:
            rows = db.execute("SELECT proof FROM allocations WHERE active=1").fetchall()
        tickers = set()
        for (raw,) in rows:
            proof = json.loads(raw) if raw else None
            if isinstance(proof, dict) and isinstance(proof.get("ticker"), str) and proof["ticker"]:
                tickers.add(proof["ticker"])
        return tickers
    except Exception:
        return set()


def _real_tickers() -> list[str]:
    """Union of existing REAL snapshots and active SQLite REAL owners."""
    return sorted(set(_find_state_files("real")) | _active_real_owner_tickers())


def _read_real_stop_marker(ticker: str) -> Optional[dict]:
    path = STATE_PATH / f"operator_stop_{ticker}.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("stop marker is not an object")
    return data


def _real_ledger_rows() -> list[dict]:
    ledger = STATE_PATH / "real_budget.sqlite"
    if not ledger.is_file():
        raise ValueError("REAL ledger missing")
    with closing(sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db, db:
        rows = db.execute("SELECT id, active, proof, closed FROM allocations").fetchall()
    parsed = []
    for row_id, active, proof_raw, closed_raw in rows:
        if active not in (0, 1):
            raise ValueError("invalid REAL active flag")
        proof = json.loads(proof_raw) if proof_raw else None
        closed = json.loads(closed_raw) if closed_raw else None
        if not isinstance(proof, dict) or proof.get("id") != row_id or not isinstance(proof.get("ticker"), str):
            raise ValueError("invalid REAL allocation proof")
        if closed is not None and not isinstance(closed, dict):
            raise ValueError("invalid REAL terminal receipt")
        parsed.append({"id": row_id, "active": active, "proof": proof, "closed": closed})
    return parsed


def _flat_positions(wallet: dict, ticker: str) -> bool:
    if not isinstance(wallet, dict) or wallet.get("base_ticker") != ticker:
        return False
    positions = wallet.get("positions")
    if not isinstance(positions, dict) or f"{ticker}_LONG" not in positions or f"{ticker}_SHORT" not in positions:
        return False
    try:
        return all(math.isfinite(float(value)) and float(value) == 0 for value in positions.values())
    except (TypeError, ValueError):
        return False


def _real_terminal_state(state: dict, ticker: str, proof: dict) -> bool:
    if not isinstance(state, dict) or state.get("base_ticker") != ticker:
        return False
    live_funding = state.get("live_funding")
    if (not isinstance(live_funding, dict) or live_funding.get("allocation") != proof
            or live_funding.get("blocked") or state.get("startup_blocked")):
        return False
    live_close = state.get("live_close")
    return (state.get("trailing_stop_triggered") is True
            and isinstance(live_close, dict) and live_close.get("status") == "complete")


def _real_worker_count(ticker: str, pm2_procs: Optional[list]) -> Optional[int]:
    """None means PM2 status unavailable, never zero workers."""
    if pm2_procs is None:
        return None
    name = f"real-{ticker.removesuffix('USDT').lower()}"
    return sum(1 for p in pm2_procs if isinstance(p, dict)
               and p.get("name") == name and p.get("status") == "online")


def _worker_fields(ticker: str, pm2_procs: Optional[list]) -> dict:
    count = _real_worker_count(ticker, pm2_procs)
    return {
        "worker_count": count,
        "workers_known": count is not None,
        "worker_active": None if count is None else count > 0,
        "worker_status": "unknown" if count is None else ("online" if count > 0 else "absent"),
        "pm2_available": pm2_procs is not None,
    }


def _worker_text(count: Optional[int]) -> str:
    if count is None:
        return "workers unknown (PM2 unavailable)"
    return f"workers={count}"


def _needs_reconciliation(state: Optional[dict], reason: str = "") -> bool:
    if not isinstance(state, dict):
        return str(reason).startswith("reconciliation_required")
    manual = state.get("manual_market") if isinstance(state.get("manual_market"), dict) else {}
    live_funding = state.get("live_funding") if isinstance(state.get("live_funding"), dict) else {}
    return bool(state.get("startup_blocked") is True
                or state.get("status") == "reconciliation_required"
                or live_funding.get("blocked")
                or manual.get("status") in (
                    "unknown", "blocked_unpaired", "blocked_binding",
                    "blocked_preflight", "blocked_registration")
                or str(reason).startswith("reconciliation_required"))


def _canonical_json_sha(value) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _verify_reconciliation_receipt(ticker: str, proof: dict, closed: dict) -> tuple:
    """Read-only verification of a reconciliation closure receipt and archive."""
    try:
        if not isinstance(proof, dict) or not isinstance(closed, dict):
            return False, "closed receipt or proof missing"
        meta = closed.get("reconciliation")
        if not isinstance(meta, dict):
            return False, "reconciliation metadata missing"
        if (meta.get("owner_id") != proof.get("id")
                or proof.get("ticker") != ticker
                or meta.get("ticker") not in (None, ticker)):
            return False, "reconciliation owner/ticker mismatch"
        if meta.get("flat") is not True:
            return False, "reconciliation flat not proven"
        if meta.get("ordinary_orders") != 0 or meta.get("conditional_orders") != 0:
            return False, "reconciliation orders not zero"
        decision = meta.get("decision_id")
        manifest_sha = meta.get("manifest_sha256")
        archive_raw = meta.get("archive_dir")
        if not isinstance(decision, str) or not decision.strip():
            return False, "reconciliation decision id missing"
        if not isinstance(manifest_sha, str) or len(manifest_sha) != 64:
            return False, "reconciliation manifest sha missing"
        if not isinstance(archive_raw, str) or not archive_raw:
            return False, "reconciliation archive dir missing"
        account_wallet = closed.get("account_wallet")
        accounting = meta.get("accounting")
        if account_wallet in (None, "") or not isinstance(accounting, dict):
            return False, "reconciliation accounting missing"
        if str(accounting.get("actual_account_wallet")) != str(account_wallet):
            return False, "reconciliation account wallet mismatch"
        archive = Path(archive_raw).resolve()
        history_root = (PROJECT_PATH / "history").resolve()
        try:
            archive.relative_to(history_root)
        except ValueError:
            return False, "reconciliation archive outside history root"
        manifest_path = archive / "manifest.json"
        if not manifest_path.is_file():
            return False, "reconciliation archive manifest missing"
        if hashlib.sha256(manifest_path.read_bytes()).hexdigest() != manifest_sha:
            return False, "reconciliation archive manifest sha mismatch"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            return False, "reconciliation archive manifest invalid"
        order_id = meta.get("order_fills", {}).get("order_id") if isinstance(meta.get("order_fills"), dict) else None
        if (manifest.get("schema") != "btw-reconciliation-archive-v1"
                or manifest.get("ticker") != ticker
                or manifest.get("owner_id") != proof.get("id")
                or manifest.get("decision_id") != decision
                or manifest.get("order_id") != order_id or order_id is None):
            return False, "reconciliation archive manifest identity mismatch"
        evidence = manifest.get("evidence")
        if not isinstance(evidence, dict) or set(evidence) != {
                "config", "attempt", "state", "wallet", "alert", "ledger"}:
            return False, "reconciliation archive evidence set invalid"
        expected_files = {"manifest.json"}
        for key, item in evidence.items():
            if (not isinstance(item, dict) or not isinstance(item.get("file"), str)
                    or not isinstance(item.get("sha256"), str)):
                return False, f"reconciliation archive evidence entry invalid: {key}"
            rel_path = Path(item["file"])
            if rel_path.is_absolute() or ".." in rel_path.parts:
                return False, f"reconciliation archive evidence path invalid: {key}"
            target = (archive / rel_path).resolve()
            try:
                target.relative_to(archive / "evidence")
            except ValueError:
                return False, f"reconciliation archive evidence outside evidence dir: {key}"
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != item["sha256"]:
                return False, f"reconciliation archive evidence missing or modified: {key}"
            expected_files.add(rel_path.as_posix())
        actual_files = {p.relative_to(archive).as_posix() for p in archive.rglob("*") if p.is_file()}
        if actual_files != expected_files:
            return False, "reconciliation archive file set mismatch"
        archived_state = _read_json(archive / evidence["state"]["file"])
        archived_wallet = _read_json(archive / evidence["wallet"]["file"])
        if archived_state is None or archived_wallet is None:
            return False, "reconciliation archive state/wallet unreadable"
        if closed.get("state") != archived_state or closed.get("wallet") != archived_wallet:
            return False, "reconciliation receipt differs from archive state/wallet"
        manifest_recon = manifest.get("reconciliation")
        if not isinstance(manifest_recon, dict):
            return False, "reconciliation archive manifest reconciliation missing"
        for key in ("order_fills", "history", "accounting"):
            if key not in manifest_recon or key not in meta:
                return False, f"reconciliation receipt {key} missing with archived manifest"
            if _canonical_json_sha(manifest_recon[key]) != _canonical_json_sha(meta[key]):
                return False, f"reconciliation receipt {key} mismatch with archived manifest"
        if (manifest.get("accepted_attempt_sha256") != meta.get("accepted_attempt_sha256")
                or manifest.get("accepted_attempt_sha256") is None):
            return False, "reconciliation receipt accepted attempt SHA mismatch"
        for key in ("fresh_snapshot", "fresh_process"):
            if key in manifest or key in meta:
                if (key not in manifest or key not in meta
                        or _canonical_json_sha(manifest[key]) != _canonical_json_sha(meta[key])):
                    return False, f"reconciliation receipt {key} mismatch with archived manifest"
        return True, ""
    except Exception as error:
        return False, f"reconciliation archive verification failed: {type(error).__name__}"


def _classify_real(ticker: str, state: Optional[dict], shadow: Optional[dict], *, ledger_rows=None) -> tuple:
    """Read-only REAL classification: active / closed / unknown."""
    try:
        rows = _real_ledger_rows() if ledger_rows is None else ledger_rows
        active_rows = [row for row in rows if row["active"] == 1]
        if len(active_rows) > 1:
            return "unknown", "multiple active REAL owners"
        marker = _read_real_stop_marker(ticker)
    except Exception as error:
        return "unknown", f"REAL ledger/marker unavailable: {type(error).__name__}"
    if not isinstance(state, dict) or not isinstance(shadow, dict):
        if active_rows and active_rows[0]["proof"].get("ticker") == ticker:
            return "unknown", "reconciliation_required: active REAL owner snapshot missing"
        return "unknown", "missing or invalid state/shadow snapshot"
    if state.get("base_ticker") != ticker or shadow.get("base_ticker") != ticker:
        return "unknown", "state/shadow ticker mismatch"
    if not isinstance(shadow.get("positions"), dict):
        return "unknown", "shadow positions missing"
    live_funding = state.get("live_funding")
    allocation = live_funding.get("allocation") if isinstance(live_funding, dict) else None
    if not isinstance(allocation, dict) or allocation.get("ticker") != ticker:
        return "unknown", "state allocation missing or ticker mismatch"
    if active_rows and active_rows[0]["proof"].get("ticker") == ticker:
        proof = active_rows[0]["proof"]
        if marker is not None:
            return "unknown", "stop marker present for active owner"
        if (allocation != proof or live_funding.get("blocked")
                or state.get("startup_blocked")
                or state.get("status") == "reconciliation_required"):
            return "unknown", "reconciliation_required: active REAL owner blocked/unknown; manual reconciliation required"
        if (state.get("trailing_stop_triggered")
                or (state.get("live_close") or {}).get("status") == "complete"):
            return "unknown", "active owner/snapshot mismatch or terminal state"
        return "active", ""
    matches = [row for row in rows if row["active"] == 0 and row["proof"] == allocation]
    if len(matches) != 1:
        return "unknown", "matching closed owner receipt missing or ambiguous"
    proof, closed = matches[0]["proof"], matches[0]["closed"]
    if not isinstance(closed, dict):
        return "unknown", "closed receipt missing terminal payload"
    if "reconciliation" in closed:
        ok, why = _verify_reconciliation_receipt(ticker, proof, closed)
        if not ok:
            return "unknown", f"reconciliation receipt verification failed: {why}"
        if not isinstance(state, dict) or state.get("base_ticker") != ticker:
            return "unknown", "current state missing or ticker mismatch"
        if not _flat_positions(closed.get("wallet"), ticker) or not _flat_positions(shadow, ticker):
            return "unknown", "reconciliation flat positions not confirmed"
        return "closed", "reconciliation closed receipt verified"
    closed_at = closed.get("closed_at")
    if type(closed_at) not in (int, float) or not math.isfinite(closed_at) or closed_at <= 0:
        return "unknown", "closed receipt timestamp invalid"
    closed_state, closed_wallet = closed.get("state"), closed.get("wallet")
    if not _real_terminal_state(closed_state, ticker, proof):
        return "unknown", "closed receipt state incomplete or not terminal"
    if not _flat_positions(closed_wallet, ticker):
        return "unknown", "closed receipt wallet not confirmed flat"
    if str(closed.get("account_wallet")) != str(proof.get("account_wallet")):
        return "unknown", "closed receipt account wallet mismatch"
    if marker is None:
        return "unknown", "closed stop marker missing"
    if (marker.get("ticker") != ticker or marker.get("owner_id") != proof.get("id")
            or marker.get("status") != "closed"):
        return "unknown", "closed stop marker mismatch"
    summary = marker.get("terminal_receipt")
    if not isinstance(summary, dict):
        return "unknown", "closed stop marker terminal receipt missing"
    if (summary.get("id") != proof.get("id")
            or summary.get("closed_at") != closed_at
            or str(summary.get("account_wallet")) != str(closed.get("account_wallet"))):
        return "unknown", "closed stop marker terminal receipt mismatch"
    if not _real_terminal_state(state, ticker, proof):
        return "unknown", "current state not terminal closed snapshot"
    if not _flat_positions(shadow, ticker):
        return "unknown", "current shadow positions not confirmed flat"
    return "closed", ""


def _parse_log_timestamp(line: str) -> Optional[datetime]:
    """Парсинг таймстампа из строки лога."""
    try:
        ts_str = line[:19]
        return datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
    except (ValueError, IndexError):
        return None


# ─── System Overview ──────────────────────────────────────────


def get_system_overview() -> dict:
    """Обзор всей системы — для главной страницы."""
    now = datetime.now()

    # PM2 процессы
    pm2_procs = _get_pm2_list()
    pm2_available = pm2_procs is not None
    try:
        from .swarm_history import reconstruct
    except ImportError:
        from swarm_history import reconstruct
    history = reconstruct(PROJECT_PATH, {p["name"] for p in pm2_procs if p.get("status") == "online"} if pm2_procs else None)
    try:
        from .swarm_curve import read_curve
    except ImportError:
        from swarm_curve import read_curve
    history["as_of"] = datetime.now().timestamp()
    curve = read_curve(PROJECT_PATH, (history["as_of"], history["reported_cumulative_net"]),
                       (history.get("system") or {}).get("initial"))

    # Тикеры
    paper_tickers = _find_state_files("paper")
    if history.get("system"):
        paper_tickers = [t for t in paper_tickers if t in history["system"]["allocations"]]
    real_tickers = _real_tickers()

    # Собираем данные по каждому тикеру
    paper_bots = []
    for t in paper_tickers:
        paper_bots.append(_get_ticker_summary(t, "paper"))

    real_entries = [_get_ticker_summary(t, "real", pm2_procs=pm2_procs) for t in real_tickers]
    real_bots = [b for b in real_entries if b.get("classification") in ("active", "unknown")]
    closed_real_bots = [b for b in real_entries if b.get("classification") == "closed"]
    active_real_bots = [b for b in real_entries if b.get("classification") == "active"]

    # Агрегированные метрики — только proven active REAL; closed в истории, unknown в warnings.
    total_tpv = sum(b.get("tpv", 0) for b in active_real_bots)
    total_pnl = sum(b.get("pnl", 0) for b in active_real_bots)
    total_initial = sum(b.get("initial_capital", 0) for b in active_real_bots)

    # Supervisor статус
    supervisor_status = "unknown" if pm2_procs is None else "offline"
    for p in pm2_procs or []:
        if p.get("name") == "supervisor-service":
            supervisor_status = p.get("status", "unknown")
            break

    return {
        "timestamp": now.isoformat(),
        "supervisor": supervisor_status,
        "summary": {
            "paper_count": len(paper_bots),
            "real_count": len(active_real_bots),
            "real_closed_count": len(closed_real_bots),
            "real_unknown_count": sum(1 for b in real_entries if b.get("classification") == "unknown"),
            "total_tpv": round(total_tpv, 2),
            "total_pnl": round(total_pnl, 2),
            "total_initial": round(total_initial, 2),
            "total_pnl_pct": round(
                (total_pnl / total_initial * 100) if total_initial > 0 else 0, 2
            ),
        },
        "paper_bots": paper_bots,
        "paper_history": history,
        "paper_curve": curve,
        "real_bots": real_bots,
        "closed_real_bots": closed_real_bots,
        "pm2_processes": pm2_procs or [],
        "pm2_available": pm2_available,
        "alerts": _get_alerts(paper_bots, real_bots, pm2_procs),
    }


def _get_ticker_summary(ticker: str, mode: str, pm2_procs=_PM2_UNSET) -> dict:
    """Short ticker summary with explicit reconciliation/stale markers for REAL."""
    if mode == "real" and pm2_procs is _PM2_UNSET:
        pm2_procs = _get_pm2_list()
    state = _read_json(STATE_PATH / f"{mode}_state_{ticker}.json")
    shadow = _read_json(STATE_PATH / (f"paper_shadow_{ticker}.json" if mode == "paper" else f"shadow_state_{ticker}.json"))

    if not state:
        if mode == "real":
            classification, reason = _classify_real(ticker, None, shadow)
            positions = shadow.get("positions", {}) if isinstance(shadow, dict) else {}
            reconciliation_required = reason.startswith("reconciliation_required")
            worker_info = _worker_fields(ticker, pm2_procs)
            status = "reconciliation_required" if reconciliation_required else classification
            return {
                "ticker": ticker,
                "mode": mode,
                "status": status,
                "tpv": 0.0,
                "initial_capital": 0.0,
                "pnl": 0.0,
                "pnl_pct": 0.0,
                "cycles": 0,
                "heartbeat_ok": False,
                "heartbeat_age_sec": None,
                "positions": positions,
                "last_update": "",
                "classification": classification,
                "classification_reason": reason,
                "reconciliation_required": reconciliation_required,
                "blocked": reconciliation_required or classification == "unknown",
                **worker_info,
                "tpv_current": False,
                "tpv_note": "stale/unverified snapshot TPV, not current",
            }
        return {"ticker": ticker, "mode": mode, "status": "no_state"}

    tpv = state.get("last_tpv", state.get("tpv", 0))
    initial = state.get("initial_tpv", state.get("initial_capital", 0))
    pnl = state.get("last_profit", state.get("pnl", tpv - initial if initial else 0))
    pnl_pct = (pnl / initial * 100) if initial > 0 else 0
    cycles = state.get("rebalance_cycles", state.get("cycles", 0))

    # Heartbeat
    heartbeat_ok, heartbeat_age = _check_heartbeat(ticker, mode, state)
    classification, reason = None, ""

    # Status
    reconciliation_required = False
    worker_info = {}
    if mode == "real":
        classification, reason = _classify_real(ticker, state, shadow)
        reconciliation_required = (classification == "unknown"
                                   and _needs_reconciliation(state, reason))
        status = "active" if classification == "active" else classification
        if classification == "closed":
            heartbeat_ok, heartbeat_age = False, None
        elif classification == "active":
            status = "stale" if not heartbeat_ok else "ok"
            if state.get("pnl_guard_active"):
                status = "pnl_guard"
        elif reconciliation_required:
            status = "reconciliation_required"
            heartbeat_ok, heartbeat_age = False, None
        worker_info = _worker_fields(ticker, pm2_procs)
    else:
        status = "ok"
        if not heartbeat_ok:
            status = "stale"
        if state.get("pnl_guard_active"):
            status = "pnl_guard"

    # Positions from shadow
    positions = {}
    if shadow:
        positions = shadow.get("positions", shadow.get("pos", {}))

    result = {
        "ticker": ticker,
        "mode": mode,
        "status": status,
        "tpv": round(tpv, 2),
        "initial_capital": round(initial, 2),
        "pnl": round(pnl, 2),
        "pnl_pct": round(pnl_pct, 2),
        "cycles": cycles,
        "heartbeat_ok": heartbeat_ok,
        "heartbeat_age_sec": heartbeat_age,
        "positions": positions,
        "last_update": state.get("last_update", state.get("timestamp", "")),
    }
    if mode == "real":
        result["classification"] = classification
        result["classification_reason"] = reason
        result["reconciliation_required"] = reconciliation_required
        result["blocked"] = reconciliation_required or classification == "unknown"
        result.update(worker_info)
        result["tpv_current"] = classification == "active"
        result["tpv_note"] = (None if classification == "active" else
                              ("reconciliation_required: stale snapshot TPV, not current"
                               if reconciliation_required else
                               "stale/unverified snapshot TPV, not current"))
    return result


def _check_heartbeat(ticker: str, mode: str, state: dict) -> tuple:
    """Check heartbeat freshness for the current session."""
    if mode == "paper":
        started = state.get("started_at")
        updated = state.get("last_update")
        if (state.get("paper_close_complete") or state.get("startup_blocked") or
                type(started) not in (int, float) or type(updated) not in (int, float) or
                not math.isfinite(started) or not math.isfinite(updated) or not 0 < started <= updated):
            return False, None
        try:
            if ticker_history(PROJECT_PATH, ticker)["active_session"] != str(started):
                return False, None
        except (OSError, sqlite3.Error, ValueError):
            return False, None
        age = time.time() - updated
        return 0 <= age < HEARTBEAT_MAX_AGE_SEC, int(age)

    log_file = LOGS_PATH / f"{mode}_{ticker}.log"
    if not log_file.exists():
        return False, None

    try:
        lines = read_tail(log_file, 100)

        for line in reversed(lines):
            if "Heartbeat" in line or "heartbeat" in line:
                ts = _parse_log_timestamp(line)
                if ts:
                    age = (datetime.now() - ts).total_seconds()
                    return age < HEARTBEAT_MAX_AGE_SEC, int(age)
    except OSError:
        pass

    return False, None


def _get_alerts(paper_bots: list, real_bots: list, pm2_procs: list) -> list:
    """Сбор алертов."""
    alerts = []

    # Supervisor status (PM2 unavailable is unknown, not zero workers)
    if pm2_procs is None:
        alerts.append({
            "level": "critical",
            "message": "PM2 status unavailable; worker state unknown",
        })
    else:
        sup = next(
            (p for p in pm2_procs if p.get("name") == "supervisor-service"), None
        )
        if not sup:
            alerts.append({
                "level": "critical",
                "message": "Supervisor not found in PM2",
            })
        elif sup.get("status") != "online":
            alerts.append({
                "level": "critical",
                "message": f"Supervisor status: {sup.get('status')}",
            })

    # Real bots
    for bot in real_bots:
        if bot.get("classification") == "unknown":
            if bot.get("reconciliation_required"):
                alerts.append({
                    "level": "warning",
                    "message": (
                        f"REAL {bot['ticker']}: reconciliation_required/blocked "
                        f"({bot.get('classification_reason', 'unconfirmed')}); "
                        f"{_worker_text(bot.get('worker_count'))}"
                    ),
                })
            else:
                alerts.append({
                    "level": "warning",
                    "message": (
                        f"REAL {bot['ticker']}: classification unknown "
                        f"({bot.get('classification_reason', 'unconfirmed')})"
                    ),
                })
        if bot.get("classification") != "active":
            continue
        if bot.get("status") == "stale":
            alerts.append({
                "level": "warning",
                "message": (
                    f"REAL {bot['ticker']}: heartbeat stale "
                    f"({bot.get('heartbeat_age_sec', '?')}s)"
                ),
            })
        if bot.get("pnl_pct", 0) < -10:
            alerts.append({
                "level": "warning",
                "message": (
                    f"REAL {bot['ticker']}: PnL {bot['pnl_pct']:.1f}%"
                ),
            })

    return alerts


# ─── Ticker Details ───────────────────────────────────────────


def get_ticker_details(mode: str, ticker: str) -> dict:
    """Detailed ticker view with explicit REAL reconciliation/worker markers."""
    state = _read_json(STATE_PATH / f"{mode}_state_{ticker}.json")
    shadow = _read_json(STATE_PATH / (f"paper_shadow_{ticker}.json" if mode == "paper" else f"shadow_state_{ticker}.json"))
    pm2_procs = _get_pm2_list()

    pm2_proc = None
    pm2_name = f"{mode}-{ticker.removesuffix('USDT').lower()}"
    for p in pm2_procs or []:
        if p.get("name") == pm2_name:
            pm2_proc = p
            break

    if not state:
        if mode != "real" or ticker not in _active_real_owner_tickers():
            return {"error": f"State file not found for {mode}/{ticker}"}
        classification, reason = _classify_real(ticker, None, shadow)
        reconciliation_required = reason.startswith("reconciliation_required")
        worker_info = _worker_fields(ticker, pm2_procs)
        status = "reconciliation_required" if reconciliation_required else classification
        warning = (f"REAL reconciliation_required/blocked: {reason}; "
                   f"{_worker_text(worker_info['worker_count'])}"
                   if reconciliation_required else
                   f"REAL classification unknown: {reason}; "
                   f"{_worker_text(worker_info['worker_count'])}")
        return {
            "ticker": ticker,
            "mode": mode,
            "state": state,
            "shadow": shadow,
            "pm2": pm2_proc,
            "heartbeat": {"ok": False, "age_sec": None},
            "log_tail": get_log_tail(mode, ticker, 150).get("lines", []),
            "classification": classification,
            "classification_reason": reason,
            "status": status,
            "reconciliation_required": reconciliation_required,
            "blocked": reconciliation_required or classification == "unknown",
            **worker_info,
            "tpv_current": False,
            "warning": warning,
        }

    hb_ok, hb_age = _check_heartbeat(ticker, mode, state)
    log_tail = get_log_tail(mode, ticker, 150).get("lines", [])
    result = {
        "ticker": ticker,
        "mode": mode,
        "state": state,
        "shadow": shadow,
        "pm2": pm2_proc,
        "heartbeat": {"ok": hb_ok, "age_sec": hb_age},
        "log_tail": log_tail,
    }
    if mode == "real":
        classification, reason = _classify_real(ticker, state, shadow)
        reconciliation_required = (classification == "unknown"
                                   and _needs_reconciliation(state, reason))
        worker_info = _worker_fields(ticker, pm2_procs)
        result["classification"] = classification
        result["classification_reason"] = reason
        result["status"] = ("reconciliation_required" if reconciliation_required
                            else ("active" if classification == "active" else classification))
        result["reconciliation_required"] = reconciliation_required
        result["blocked"] = reconciliation_required or classification == "unknown"
        result.update(worker_info)
        result["tpv_current"] = classification == "active"
        if classification == "closed":
            result["heartbeat"] = {"ok": False, "age_sec": None}
        if classification == "unknown":
            result["warning"] = (
                f"REAL reconciliation_required/blocked: {reason}; "
                f"{_worker_text(worker_info['worker_count'])}"
                if reconciliation_required else
                f"REAL classification unknown: {reason}; "
                f"{_worker_text(worker_info['worker_count'])}")
    return result


def _history_json(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate JSON key")
            value[key] = item
        return value
    return json.loads(raw, object_pairs_hook=unique)


def _history_ticker(value):
    return isinstance(value, str) and value.isascii() and value.isalnum() and value == value.upper()


def _history_ledger():
    """Keep malformed closed rows visible without treating them as valid receipts."""
    ledger = STATE_PATH / "real_budget.sqlite"
    if not ledger.is_file():
        return [], "REAL ledger missing"
    try:
        _history_safe_path(ledger)
        with closing(sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            raw_rows = db.execute("SELECT id, active, proof, closed FROM allocations").fetchall()
    except (OSError, ValueError, sqlite3.Error) as error:
        return [], f"REAL ledger unavailable: {type(error).__name__}"
    rows = []
    for owner_id, active, proof_raw, closed_raw in raw_rows:
        row = {"id": owner_id, "active": active, "proof": None, "closed": None, "error": ""}
        try:
            proof = _history_json(proof_raw)
            if (not isinstance(owner_id, str) or not owner_id or active not in (0, 1)
                    or not isinstance(proof, dict) or proof.get("id") != owner_id
                    or not _history_ticker(proof.get("ticker"))):
                raise ValueError("invalid allocation proof")
            row["proof"] = proof
            row["closed"] = _history_json(closed_raw) if closed_raw else None
            if row["closed"] is not None and (not isinstance(row["closed"], dict) or active == 1):
                raise ValueError("invalid or contradictory closed receipt")
        except (ValueError, TypeError):
            row["error"] = "malformed allocation proof or closed receipt"
        rows.append(row)
    counts = {}
    for row in rows:
        counts[row["id"]] = counts.get(row["id"], 0) + 1
    for row in rows:
        if counts[row["id"]] != 1:
            row["error"] = "ambiguous duplicate ledger allocation"
    return rows, ""


def _history_safe_path(path):
    info = path.lstat()
    if path.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("archive symlink/reparse point")
    return path


def _history_archives():
    """Discover references only; an archive alone cannot prove a closed allocation."""
    root = PROJECT_PATH / "history"
    archives, errors = {}, []
    if not root.exists():
        return archives, ["reconciliation archive directory missing"]
    try:
        _history_safe_path(root)
        candidates = sorted(root.glob("recon_*"))
    except (OSError, ValueError):
        return archives, ["reconciliation archive directory unavailable"]
    for archive in candidates:
        try:
            path = _history_safe_path(_history_safe_path(archive) / "manifest.json")
            raw = path.read_bytes()
            manifest = _history_json(raw)
            owner, ticker = manifest.get("owner_id"), manifest.get("ticker")
            if (manifest.get("schema") != "btw-reconciliation-archive-v1"
                    or not isinstance(owner, str) or not owner
                    or not _history_ticker(ticker)):
                raise ValueError("unknown archive schema or identity")
            archives.setdefault(owner, []).append((archive, ticker, hashlib.sha256(raw).hexdigest()))
        except (OSError, ValueError, TypeError, AttributeError):
            errors.append(f"unverified archive reference: {archive.name}")
    return archives, errors


def _history_money(value):
    if value is None or isinstance(value, bool):
        raise ValueError("missing monetary evidence")
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("invalid monetary evidence")
    return result


def _history_verified_closed(row, archives):
    """Use the proven reconciliation verifier, then bind immutable finance/owner evidence."""
    proof, closed = row["proof"], row["closed"]
    if row["error"] or not isinstance(proof, dict) or not isinstance(closed, dict):
        raise ValueError(row["error"] or "closed ledger receipt missing")
    ticker, owner = proof["ticker"], proof["id"]
    meta = closed.get("reconciliation")
    if not isinstance(meta, dict) or meta.get("ticker") != ticker or meta.get("owner_id") != owner:
        raise ValueError("closed receipt has no supported verified archive/identity")
    archive_raw = meta.get("archive_dir")
    if not isinstance(archive_raw, str) or not archive_raw:
        raise ValueError("archive path missing")
    archive = Path(archive_raw)
    root = PROJECT_PATH / "history"
    if not archive.is_absolute() or archive.parent != root or not archive.name.startswith("recon_"):
        raise ValueError("archive outside history root")
    expected = meta.get("manifest_sha256")
    matches = archives.get(owner, [])
    if not any(path == archive and symbol == ticker and sha == expected for path, symbol, sha in matches):
        raise ValueError("bound archive missing or SHA mismatch")
    if any(symbol != ticker or sha != expected for _, symbol, sha in matches):
        raise ValueError("conflicting archive references for allocation")
    _history_safe_path(root)
    _history_safe_path(archive)
    manifest_path = _history_safe_path(archive / "manifest.json")
    manifest = _history_json(manifest_path.read_bytes())
    evidence = manifest.get("evidence")
    if not isinstance(evidence, dict) or set(evidence) != {"config", "attempt", "state", "wallet", "alert", "ledger"}:
        raise ValueError("archive evidence set invalid")
    _history_safe_path(archive / "evidence")
    paths = {}
    for key, item in evidence.items():
        rel = Path(item["file"])
        if rel.is_absolute() or len(rel.parts) != 2 or rel.parts[0] != "evidence" or rel.name in (".", "..") or ":" in rel.name:
            raise ValueError("archive evidence path invalid")
        path = _history_safe_path(archive / rel)
        if path in paths.values() or not path.is_file():
            raise ValueError("archive evidence path duplicate or missing")
        paths[key] = path
    # Do not let the existing verifier recurse through an unexpected linked directory.
    if set(archive.iterdir()) != {manifest_path, archive / "evidence"} or set((archive / "evidence").iterdir()) != set(paths.values()):
        raise ValueError("archive contains unlisted entries")
    ok, reason = _verify_reconciliation_receipt(ticker, proof, closed)
    if not ok:
        raise ValueError(reason)
    source = manifest.get("source_binding")
    if not isinstance(source, dict) or not source or "error" in source or source != meta.get("source_binding"):
        raise ValueError("archive source binding missing/mismatch")
    state, wallet = closed["state"], closed["wallet"]
    attempt = _history_json(paths["attempt"].read_bytes())
    alert = _history_json(paths["alert"].read_bytes())
    funding, manual = state.get("live_funding", {}), state.get("manual_market", {})
    attempt_id = attempt.get("attempt_id")
    if (not isinstance(attempt_id, str) or not attempt_id or not isinstance(proof.get("account_key"), str)
            or not proof["account_key"] or attempt.get("account_key") != proof["account_key"]
            or attempt.get("owner_id") != owner or attempt.get("ticker") != ticker
            or evidence["attempt"]["sha256"] != meta["accepted_attempt_sha256"]
            or state.get("base_ticker") != ticker or funding.get("symbol") != ticker
            or funding.get("allocation") != proof or manual.get("ticker") != ticker
            or manual.get("owner_id") != owner or manual.get("attempt_id") != attempt_id
            or alert.get("owner") != proof or alert.get("attempt", {}).get("attempt_id") != attempt_id
            or alert.get("warning", {}).get("owner_id") != owner or alert.get("warning", {}).get("ticker") != ticker
            or not _flat_positions(wallet, ticker)):
        raise ValueError("archive owner/account/attempt/flat proof mismatch")
    if wallet.get("live_funding_snapshot") != {"symbol": ticker, "snapshot_ms": funding.get("snapshot_ms")}:
        raise ValueError("archive wallet funding binding mismatch")
    with closing(sqlite3.connect(paths["ledger"].resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=1)) as db:
        rows = db.execute("SELECT id, active, proof FROM allocations WHERE id=?", (owner,)).fetchall()
    if len(rows) != 1 or rows[0][0:2] != (owner, 1) or _history_json(rows[0][2]) != proof:
        raise ValueError("archive ledger allocation proof mismatch")
    fresh = meta.get("fresh_snapshot")
    if (not isinstance(fresh, dict) or fresh.get("account_binding") is not True or fresh.get("positions_flat") is not True
            or type(fresh.get("ordinary_orders")) is not int or fresh["ordinary_orders"] != 0
            or type(fresh.get("conditional_orders")) is not int or fresh["conditional_orders"] != 0):
        raise ValueError("archived account/flat/orders proof unknown")
    accounting = meta["accounting"]
    opening = _history_money(accounting.get("opening_account_wallet"))
    realized = _history_money(accounting.get("total_realized"))
    fees = _history_money(accounting.get("total_fee"))
    fund = _history_money(accounting.get("funding_total"))
    transfers = _history_money(accounting.get("transfers_applied_total"))
    actual = _history_money(accounting.get("actual_account_wallet"))
    net = realized - fees + fund
    expected_wallet = opening + net + transfers
    if (fees < 0 or opening != _history_money(proof.get("account_wallet"))
            or actual != _history_money(closed.get("account_wallet")) or actual != _history_money(fresh.get("account_wallet"))
            or accounting.get("transfers_scope") != "transfers_at_or_after_opening_snapshot"
            or transfers != _history_money(accounting.get("transfers_incident_total"))
            or transfers != _history_money(accounting.get("transfers_total"))
            or realized != _history_money(meta["history"].get("total_realized"))
            or fees != _history_money(meta["history"].get("total_fee"))
            or expected_wallet != _history_money(accounting.get("expected_account_wallet"))
            or actual - expected_wallet != _history_money(accounting.get("delta"))
            or abs(actual - expected_wallet) > Decimal("0.00000001")):
        raise ValueError("archive net/accounting evidence mismatch")
    opening_ms = proof.get("snapshot_ms")
    # Allocation and initial funding snapshot share the opening stamp; funding boundary_ms advances independently.
    if (type(opening_ms) is not int or opening_ms <= 0
            or type(funding.get("snapshot_ms")) is not int or funding["snapshot_ms"] != opening_ms
            or type(wallet["live_funding_snapshot"].get("snapshot_ms")) is not int
            or wallet["live_funding_snapshot"]["snapshot_ms"] != opening_ms
            or type(accounting.get("incident_boundary_ms")) is not int or accounting["incident_boundary_ms"] != opening_ms):
        raise ValueError("opening snapshot/funding/incident timestamp mismatch")
    closed_at, created_at = closed.get("closed_at"), manifest.get("created_at")
    if type(closed_at) not in (int, float) or type(created_at) not in (int, float):
        raise ValueError("closed receipt timestamp invalid")
    opened_seconds = Decimal(opening_ms) / Decimal(1000)
    archive_seconds, closed_seconds = _history_money(created_at), _history_money(closed_at)
    if not opened_seconds <= archive_seconds <= closed_seconds:
        raise ValueError("closed chronology contradicts opening snapshot")
    # Older archive metadata may omit this capture time; do not synthesize it.
    if "snapshot_time_ms" in fresh:
        fresh_ms = fresh["snapshot_time_ms"]
        if type(fresh_ms) is not int or fresh_ms < opening_ms or Decimal(fresh_ms) / Decimal(1000) > closed_seconds:
            raise ValueError("fresh account snapshot outside closed chronology")
    # The opening/closing account wallets include transfers; do not label them strategy TPV.
    result = _history_row(ticker, owner, "closed", "immutable ledger receipt and archive verified")
    result.update(date=datetime.fromtimestamp(closed_at, timezone.utc).isoformat(), closed_at=closed_at,
                  pnl=float(net), net_exact=format(net, "f"), source_status="verified_ledger_archive",
                  reconciliation_verified=True, archive_manifest_sha256=expected)
    if not math.isfinite(result["pnl"]):
        raise ValueError("net is not finite")
    return result


def _history_row(ticker, owner, classification, reason):
    return {"ticker": ticker, "owner_id": owner, "allocation_id": owner, "date": None, "closed_at": None,
            "tpv": None, "initial": None, "pnl": None, "pnl_pct": None, "net_exact": None,
            "classification": classification, "classification_reason": reason,
            "source_status": "unknown", "reconciliation_verified": False}


def _history_current(ticker, owner, state, shadow, safe_rows):
    if safe_rows is None:
        return _history_row(ticker, owner, "unknown", "REAL ledger/active ownership unavailable")
    funding = state.get("live_funding") if isinstance(state, dict) else None
    allocation = funding.get("allocation") if isinstance(funding, dict) else None
    if not isinstance(allocation, dict) or allocation.get("id") != owner:
        return _history_row(ticker, owner, "unknown", "current owner snapshot missing or stale")
    classification, reason = _classify_real(ticker, state, shadow, ledger_rows=safe_rows)
    if classification != "active":
        return _history_row(ticker, owner, "unknown", reason or "current owner unverified")
    result = _history_row(ticker, owner, "active", reason)
    try:
        tpv = state.get("last_tpv", state.get("tpv"))
        initial = state.get("initial_tpv", state.get("initial_capital"))
        pnl = state.get("last_profit", tpv - initial if initial else None)
        if any(type(x) not in (int, float) or not math.isfinite(x) for x in (tpv, initial, pnl)):
            raise ValueError("invalid current PnL")
        result.update(date=datetime.now().strftime("%Y-%m-%d"), tpv=round(tpv, 2), initial=round(initial, 2),
                      pnl=round(pnl, 2), pnl_pct=round(pnl / initial * 100, 2) if initial > 0 else None,
                      source_status="current_snapshot")
    except (TypeError, ValueError, ArithmeticError):
        return _history_row(ticker, owner, "unknown", "current monetary evidence unavailable")
    return result


def get_history_data() -> dict:
    """Display closed owners by immutable allocation identity, not current ticker snapshots."""
    rows, ledger_error = _history_ledger()
    archives, archive_errors = _history_archives()
    history, seen = [], set()
    safe_rows = None if ledger_error or any(r["active"] != 0 and r["error"] for r in rows) else [r for r in rows if not r["error"]]
    for row in rows:
        owner = row["id"]
        proof = row["proof"] or {}
        ticker = proof.get("ticker") or next((item[1] for item in archives.get(owner, [])), None)
        if owner in seen:
            continue
        seen.add(owner)
        if row["error"] or row["active"] not in (0, 1):
            result = _history_row(ticker, owner, "unknown", row["error"] or "invalid allocation status")
        elif row["active"] == 0:
            try:
                result = _history_verified_closed(row, archives)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, sqlite3.Error) as error:
                result = _history_row(ticker, owner, "unknown", f"closed evidence unavailable: {error}")
        else:
            state = _read_json(STATE_PATH / f"real_state_{ticker}.json")
            shadow = _read_json(STATE_PATH / f"shadow_state_{ticker}.json")
            result = _history_current(ticker, owner, state, shadow, safe_rows)
        history.append(result)
    for owner, refs in archives.items():
        if owner not in seen:
            seen.add(owner)
            history.append(_history_row(refs[0][1], owner, "unknown", "archive reference has no closed ledger receipt"))
    for ticker in _find_state_files("real"):
        state = _read_json(STATE_PATH / f"real_state_{ticker}.json")
        funding = state.get("live_funding") if isinstance(state, dict) else None
        allocation = funding.get("allocation") if isinstance(funding, dict) else None
        owner = allocation.get("id") if isinstance(allocation, dict) else None
        if not isinstance(owner, str) or not owner:
            owner = None
        if owner is not None and owner in seen:
            continue
        if owner is not None:
            seen.add(owner)
        history.append(_history_row(ticker, owner, "unknown", "snapshot has no matching verified allocation receipt"))
    history.sort(key=lambda r: (r["closed_at"] is None, -(r["closed_at"] or 0), r["ticker"] or "", str(r["owner_id"] or "")))
    errors = ([ledger_error] if ledger_error else []) + archive_errors
    if any(r["error"] for r in rows):
        errors.append("one or more ledger receipts malformed")
    return {"history": history, "timestamp": datetime.now().isoformat(),
            "history_source_status": "unknown" if errors or any(r["classification"] == "unknown" for r in history) else "available",
            "history_source_errors": errors}

# ─── Logs ─────────────────────────────────────────────────────


def get_log_tail(
    mode: str, ticker: str, lines: int = 100, offset: int = 0
) -> dict:
    """Последние строки лога."""
    lines, offset = max(0, min(lines, 2000)), max(0, offset)
    log_file = LOGS_PATH / f"{mode}_{ticker}.log"

    if not log_file.exists():
        # Проверяем PM2 логи
        pm2_logs = list(PM2_LOGS_PATH.glob(f"{mode}-{ticker.lower()}*.log"))
        if pm2_logs:
            log_file = pm2_logs[0]
        else:
            return {"lines": [], "error": "Log file not found"}

    try:
        selected = read_tail(log_file, lines, offset) if lines else []

        return {
            "lines": selected,
            "total": line_count(log_file),
            "file": str(log_file),
        }
    except OSError as e:
        return {"lines": [], "error": str(e)}


# ─── PM2 ──────────────────────────────────────────────────────


def get_pm2_processes() -> list:
    """PM2 list for API compatibility; None unavailable is returned as empty list."""
    return _get_pm2_list() or []


def _get_pm2_list():
    """Return PM2 rows, or None when PM2 status is unavailable (never fake zero)."""
    try:
        procs = read_pm2_status()
        if not isinstance(procs, list):
            return None
        return [
            {
                "name": p.get("name", ""),
                "status": p.get("pm2_env", {}).get("status", "unknown"),
                "restarts": p.get("pm2_env", {}).get("restart_time", 0),
                "uptime": p.get("pm2_env", {}).get("pm_uptime", 0),
                "memory": p.get("monit", {}).get("memory", 0),
                "cpu": p.get("monit", {}).get("cpu", 0),
            }
            for p in procs
        ]
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError, RuntimeError, ValueError, TypeError):
        return None


def get_config_summary() -> dict:
    """Безопасная выдержка из config.json (без секретов)."""
    config_path = PROJECT_PATH / "config.json"
    cfg = _read_json(config_path)
    if not cfg:
        return {"error": "config.json not found"}

    # Только безопасные поля
    safe_keys = [
        "initial_capital", "leverage", "paper_initial_capital",
        "rebalance_threshold_surplus", "rebalance_threshold_deficit",
        "max_drawdown_limit", "equity_trailing_stop_pct",
        "equity_trailing_stop_activation_pct",
        "max_price_velocity_pct", "net_move_block_pct",
        "liquidation_distance_warn_pct", "liquidation_distance_crit_pct",
        "margin_ratio_warning", "margin_ratio_critical",
        "max_bots", "max_replace_per_cycle", "min_cycles_for_rank",
        "use_real_whitelist", "real_whitelist",
    ]
    return {k: cfg.get(k) for k in safe_keys if k in cfg}
