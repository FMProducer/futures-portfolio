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

import json
import math
import sqlite3
import time
import os
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta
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


def _classify_real(ticker: str, state: Optional[dict], shadow: Optional[dict]) -> tuple:
    """Read-only REAL classification: active / closed / unknown."""
    try:
        rows = _real_ledger_rows()
        active_rows = [row for row in rows if row["active"] == 1]
        if len(active_rows) > 1:
            return "unknown", "multiple active REAL owners"
        marker = _read_real_stop_marker(ticker)
    except Exception as error:
        return "unknown", f"REAL ledger/marker unavailable: {type(error).__name__}"
    if not isinstance(state, dict) or not isinstance(shadow, dict):
        if active_rows and active_rows[0]["proof"].get("ticker") == ticker:
            return "unknown", "active REAL owner snapshot missing"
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
        if (allocation != proof or live_funding.get("blocked") or state.get("startup_blocked")
                or state.get("trailing_stop_triggered")
                or (state.get("live_close") or {}).get("status") == "complete"):
            return "unknown", "active owner/snapshot mismatch or terminal state"
        return "active", ""
    matches = [row for row in rows if row["active"] == 0 and row["proof"] == allocation]
    if len(matches) != 1:
        return "unknown", "matching closed owner receipt missing or ambiguous"
    proof, closed = matches[0]["proof"], matches[0]["closed"]
    if not isinstance(closed, dict):
        return "unknown", "closed receipt missing terminal payload"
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

    real_entries = [_get_ticker_summary(t, "real") for t in real_tickers]
    real_bots = [b for b in real_entries if b.get("classification") in ("active", "unknown")]
    closed_real_bots = [b for b in real_entries if b.get("classification") == "closed"]
    active_real_bots = [b for b in real_entries if b.get("classification") == "active"]

    # Агрегированные метрики — только proven active REAL; closed в истории, unknown в warnings.
    total_tpv = sum(b.get("tpv", 0) for b in active_real_bots)
    total_pnl = sum(b.get("pnl", 0) for b in active_real_bots)
    total_initial = sum(b.get("initial_capital", 0) for b in active_real_bots)

    # Supervisor статус
    supervisor_status = "offline"
    for p in pm2_procs:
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
        "pm2_processes": pm2_procs,
        "alerts": _get_alerts(paper_bots, real_bots, pm2_procs),
    }


def _get_ticker_summary(ticker: str, mode: str) -> dict:
    """Краткая сводка по тикеру."""
    state = _read_json(STATE_PATH / f"{mode}_state_{ticker}.json")
    shadow = _read_json(STATE_PATH / (f"paper_shadow_{ticker}.json" if mode == "paper" else f"shadow_state_{ticker}.json"))

    if not state:
        if mode == "real":
            classification, reason = _classify_real(ticker, None, shadow)
            positions = shadow.get("positions", {}) if isinstance(shadow, dict) else {}
            return {
                "ticker": ticker,
                "mode": mode,
                "status": "unknown",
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

    # Статус
    if mode == "real":
        classification, reason = _classify_real(ticker, state, shadow)
        status = "active" if classification == "active" else classification
        if classification == "closed":
            heartbeat_ok, heartbeat_age = False, None
        elif classification == "active":
            status = "stale" if not heartbeat_ok else "ok"
            if state.get("pnl_guard_active"):
                status = "pnl_guard"
    else:
        status = "ok"
        if not heartbeat_ok:
            status = "stale"
        if state.get("pnl_guard_active"):
            status = "pnl_guard"

    # Позиции из shadow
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

    # Supervisor
    sup = next(
        (p for p in pm2_procs if p.get("name") == "supervisor-service"), None
    )
    if not sup:
        alerts.append({
            "level": "critical",
            "message": "Supervisor не найден в PM2",
        })
    elif sup.get("status") != "online":
        alerts.append({
            "level": "critical",
            "message": f"Supervisor статус: {sup.get('status')}",
        })

    # Real bots
    for bot in real_bots:
        if bot.get("classification") == "unknown":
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
    """Детальная информация по тикеру."""
    state = _read_json(STATE_PATH / f"{mode}_state_{ticker}.json")
    shadow = _read_json(STATE_PATH / (f"paper_shadow_{ticker}.json" if mode == "paper" else f"shadow_state_{ticker}.json"))

    # PM2 процесс
    pm2_proc = None
    pm2_name = f"{mode}-{ticker.removesuffix('USDT').lower()}"
    for p in _get_pm2_list():
        if p.get("name") == pm2_name:
            pm2_proc = p
            break

    if not state:
        if mode != "real" or ticker not in _active_real_owner_tickers():
            return {"error": f"State file not found for {mode}/{ticker}"}
        classification, reason = _classify_real(ticker, None, shadow)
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
            "warning": f"REAL classification unknown: {reason}",
        }

    # Heartbeat
    hb_ok, hb_age = _check_heartbeat(ticker, mode, state)

    # Последние записи лога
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
        result["classification"] = classification
        result["classification_reason"] = reason
        if classification == "closed":
            result["heartbeat"] = {"ok": False, "age_sec": None}
        if classification == "unknown":
            result["warning"] = f"REAL classification unknown: {reason}"
    return result


# ─── History ──────────────────────────────────────────────────


def get_history_data() -> dict:
    """Исторические данные: closed и missing-snapshot REAL сохраняются с классификацией."""
    # Собираем текущие значения всех real ботов (union snapshots и active owners)
    real_tickers = _real_tickers()
    history = []

    for t in real_tickers:
        state = _read_json(STATE_PATH / f"real_state_{t}.json")
        shadow = _read_json(STATE_PATH / f"shadow_state_{t}.json")
        classification, reason = _classify_real(t, state, shadow)
        if state:
            tpv = state.get("last_tpv", state.get("tpv", 0))
            initial = state.get("initial_tpv", state.get("initial_capital", 0))
            pnl = state.get("last_profit", tpv - initial if initial else 0)
        else:
            tpv, initial, pnl = 0, 0, 0
        history.append({
            "ticker": t,
            "date": datetime.now().strftime("%Y-%m-%d"),
            "tpv": round(tpv, 2),
            "initial": round(initial, 2),
            "pnl": round(pnl, 2),
            "pnl_pct": round(
                (pnl / initial * 100) if initial > 0 else 0, 2
            ),
            "classification": classification,
            "classification_reason": reason,
        })

    return {"history": history, "timestamp": datetime.now().isoformat()}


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
    """Список PM2 процессов."""
    return _get_pm2_list()


def _get_pm2_list() -> list:
    """Получить список PM2 процессов."""
    try:
        procs = read_pm2_status()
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
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError, RuntimeError, ValueError):
        pass
    return []


# ─── Config (read-only) ───────────────────────────────────────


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
