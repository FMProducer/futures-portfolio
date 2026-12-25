"""Explicit operator REAL lifecycle candidate for the single REAL slot (offline v3).

The base checkout has no standard operator command: core/main.py can be pointed directly at a
worker, manage_swarm selects REAL automatically, and dashboard PM2 controls bypass allocation.
This isolated candidate keeps explicit --ticker selection and runs the existing production
entrypoints (start_bot/prepare/claim/stop_bot). It is not a live/trading execution path.
"""
import argparse
import asyncio
import copy
import json
import os
import re
import time
from decimal import Decimal, InvalidOperation

from filelock import FileLock, Timeout

from core import manual_market, real_allocation
from core.storage import update_json

try:
    from . import swarm_manager as manager
except ImportError:
    import swarm_manager as manager


def _validate_explicit_ticker(ticker):
    if not isinstance(ticker, str) or not re.fullmatch(r"[A-Z0-9]+USDT", ticker):
        raise ValueError("Explicit USDT ticker is required")
    return ticker


def validate_ticker(ticker, config):
    _validate_explicit_ticker(ticker)
    if config.get("max_bots", 0) - config.get("paper_mode_bots", 0) != 1:
        raise ValueError("Operator REAL launch requires exactly one REAL slot")
    if (config.get("use_real_whitelist") is not True
            or ticker not in (config.get("real_whitelist") or [])):
        raise ValueError("Explicit operator ticker is not in real_whitelist")
    return ticker


def _receipt_snapshot_check(ticker, owner):
    from core.funding import live_snapshot_pair_error

    state_path = manager.CORE_PATH / f"real_state_{ticker}.json"
    wallet_path = manager.CORE_PATH / f"shadow_state_{ticker}.json"
    error = live_snapshot_pair_error(str(state_path), str(wallet_path), ticker)
    if error:
        raise ValueError(f"Operator REAL launch requires a reconciled snapshot pair: {error}")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    wallet = json.loads(wallet_path.read_text(encoding="utf-8"))
    allocation = (state.get("live_funding") or {}).get("allocation")
    if allocation != owner or state.get("base_ticker") != ticker or wallet.get("base_ticker") != ticker:
        raise ValueError("REAL receipt and strategy/wallet snapshots are inconsistent")
    return state, wallet


def _receipt_summary(receipt):
    closed = receipt.get("closed") if isinstance(receipt, dict) else None
    if not isinstance(closed, dict):
        return None
    return {"id": receipt.get("id"), "closed_at": closed.get("closed_at"),
            "account_wallet": closed.get("account_wallet")}


def _create_stop_marker(ticker, owner):
    path = manager.real_stop_marker_path(manager.CORE_PATH, ticker)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"ticker": ticker, "owner_id": owner.get("id"), "status": "pending",
               "reason": "", "updated_at": time.time()}
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as error:
        raise RuntimeError(
            f"REAL stop already pending/unknown/closed; repeat refused: {ticker}") from error
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    return payload


def _update_stop_marker(ticker, owner_id, status, *, expected_statuses,
                        reason="", receipt=None):
    from core.funding import atomic_save_json
    path = manager.real_stop_marker_path(manager.CORE_PATH, ticker)
    with FileLock(str(path) + ".lock"):
        marker = manager.read_real_stop_marker(manager.CORE_PATH, ticker)
        if not marker or marker.get("owner_id") != owner_id:
            raise ValueError("REAL stop expected owner id changed in marker")
        if marker.get("status") not in expected_statuses:
            raise ValueError(f"REAL stop marker state changed: {marker.get('status')}")
        updated = dict(marker)
        updated.update({"ticker": ticker, "owner_id": owner_id, "status": status,
                        "reason": reason, "updated_at": time.time()})
        if receipt is not None:
            updated["terminal_receipt"] = receipt
        atomic_save_json(str(path), updated)
        return updated


def _mark_unknown_if_owned(ticker, owner_id, error):
    marker = manager.read_real_stop_marker(manager.CORE_PATH, ticker)
    if not marker or marker.get("owner_id") != owner_id:
        return
    if marker.get("status") not in ("pending", "retired"):
        return
    try:
        _update_stop_marker(ticker, owner_id, "unknown",
                            expected_statuses=("pending", "retired"),
                            reason=f"{type(error).__name__}: {error}")
    except Exception:
        pass


async def _register_live_swarm(ticker):
    def updater(latest):
        if not isinstance(latest, dict) or not latest:
            raise ValueError("Operator REAL launch requires existing config")
        registered = latest.get("live_swarm") or []
        if not isinstance(registered, (list, set, tuple)):
            raise ValueError("Invalid live_swarm registration")
        registered = sorted(registered)
        if registered and ticker not in registered:
            raise ValueError("Another REAL ticker is already registered in live_swarm")
        if registered != [ticker]:
            latest["live_swarm"] = [ticker]
        return copy.deepcopy(latest)
    return await update_json(manager.CONFIG_PATH, updater)


def _manual_connector(config):
    return manager.BinanceConnector(
        api_key=os.environ.get("BINANCE_API_KEY", config.get("api_key", "")),
        secret_key=os.environ.get("BINANCE_SECRET_KEY", config.get("secret_key", "")),
        testnet=config.get("testnet", True))


async def _manual_process_preflight(ticker, owner=None):
    try:
        processes = await manager.get_pm2_processes()
    except Exception as error:
        raise ValueError(f"REAL launch refused: process status unknown: {error}") from error
    if not isinstance(processes, list):
        raise ValueError("REAL launch refused: process status unknown")
    expected_name = f"real-{ticker.replace('USDT', '').lower()}"
    real_names = []
    for process in processes:
        if not isinstance(process, dict) or not isinstance(process.get("name"), str) or not process["name"]:
            raise ValueError("REAL launch refused: process list invalid or unknown")
        pm2_env = process.get("pm2_env")
        if pm2_env is not None and not isinstance(pm2_env, dict):
            raise ValueError("REAL launch refused: process list invalid or unknown")
        args = (pm2_env or {}).get("args")
        if args is not None and not isinstance(args, list):
            raise ValueError("REAL launch refused: process list invalid or unknown")
        is_real = process["name"].startswith("real-") or (isinstance(args, list) and "--real" in args)
        if is_real:
            if not process["name"].startswith("real-"):
                raise ValueError("REAL launch refused: inconsistent REAL process identity")
            real_names.append(process["name"])
    if owner is None:
        if real_names:
            raise ValueError(
                f"REAL launch refused: existing REAL process has no confirmed owner: {sorted(real_names)[0]}")
    else:
        foreign = [name for name in real_names if name != expected_name]
        if foreign:
            raise ValueError(f"REAL launch refused: foreign REAL process present: {sorted(foreign)[0]}")
    return real_names


async def _launch_manual_market(ticker, config):
    manual_market.validate_manual_config(ticker, config)
    lock_path = manager.CORE_PATH / "manual_market_operator.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(lock_path), timeout=0)
    try:
        lock.acquire()
    except Timeout as error:
        raise ValueError("Manual practical MARKET launch already in progress; repeat refused") from error
    try:
        return await _launch_manual_market_locked(ticker, config)
    finally:
        lock.release()


async def _launch_manual_market_locked(ticker, config):
    marker = manager.read_real_stop_marker(manager.CORE_PATH, ticker)
    if marker is not None:
        raise ValueError(
            f"REAL launch refused: stop registration blocks restart: {ticker} "
            f"({marker.get('status', 'unknown')})")
    owner = real_allocation.active_owner(manager.BASE_PATH)
    attempt = (manual_market.read_attempt(manager.BASE_PATH, ticker)
               if manual_market.attempt_path(manager.BASE_PATH, ticker).exists() else None)
    if owner is not None:
        if owner.get("ticker") != ticker:
            raise ValueError(f"REAL launch refused: active owner already exists: {owner.get('ticker')}")
        connector = _manual_connector(config)
        if not isinstance(attempt, dict):
            await manual_market.recover_missing_attempt(
                manager.BASE_PATH, manager.CONFIG_PATH, config, ticker, connector, owner)
            raise ValueError(
                "Manual practical MARKET owner/attempt incomplete; durable reconciliation required")
        manual_market.verify_attempt_binding(
            manager.BASE_PATH, manager.CONFIG_PATH, ticker, connector, owner, attempt)
        state_status = None
        try:
            state_doc = json.loads(
                (manager.CORE_PATH / f"real_state_{ticker}.json").read_text(encoding="utf-8"))
            if isinstance(state_doc, dict) and isinstance(state_doc.get("manual_market"), dict):
                state_status = state_doc["manual_market"].get("status")
        except (OSError, ValueError):
            state_status = None
        if attempt.get("status") != "complete" or state_status != "complete":
            await manual_market.recover_incomplete_attempt(
                manager.BASE_PATH, manager.CONFIG_PATH, config, ticker, connector, owner, attempt)
            raise ValueError(
                "Manual practical MARKET attempt requires reconciliation; repeat refused")
        await _manual_process_preflight(ticker, owner)
        state, wallet = _receipt_snapshot_check(ticker, owner)
        if state.get("startup_blocked") or state.get("status") in (
                "portfolio_default", "modeled_liquidation", "reconciliation_required"):
            raise ValueError("Manual practical MARKET state requires reconciliation; repeat refused")
        confirmation = await manager.confirm_real_owner(ticker, owner, config=config)
        latest = await manager.safe_load_json(manager.CONFIG_PATH, {})
        if ticker not in (latest.get("live_swarm") or []):
            raise ValueError("Manual practical MARKET registration missing; config binding mismatch")
        return {"status": "active", "already_active": True, "ticker": ticker,
                "owner_id": owner["id"], "live_swarm": latest.get("live_swarm", []),
                "initial_tpv": state["initial_tpv"], "balance": wallet["balance"],
                "confirmation": confirmation,
                "manual_market": {"attempt_id": attempt["attempt_id"],
                                  "version": attempt["version"],
                                  "status": attempt["status"],
                                  "raw_cash": attempt.get("raw_cash")}}
    if attempt is not None:
        raise ValueError(
            f"Manual practical MARKET attempt exists without active owner "
            f"({attempt.get('status') or 'unknown'}); reconciliation required")
    await _manual_process_preflight(ticker, None)
    connector = _manual_connector(config)

    async def register_owner():
        return await _register_live_swarm(ticker)

    opened = await manual_market.open_pair(
        connector, manager.BASE_PATH, manager.CONFIG_PATH, ticker, config,
        register_owner=register_owner)
    owner = opened["owner"]
    completed_attempt = opened["attempt"]
    try:
        latest = await manager.safe_load_json(manager.CONFIG_PATH, {})
        if ticker not in (latest.get("live_swarm") or []):
            raise ValueError("Manual practical MARKET registration missing after open")
        await manager.start_bot(
            ticker, is_paper=False, config=latest,
            manual_admission={"attempt_id": completed_attempt["attempt_id"],
                              "owner_id": owner["id"]})
    except Exception as error:
        await manual_market.mark_worker_start_failure(
            manager.BASE_PATH, manager.CONFIG_PATH, config, ticker, owner,
            completed_attempt, opened["state"], opened["wallet"], str(error))
        raise ValueError(
            f"Manual practical MARKET worker start failed; owner/fills retained: {error}") from error
    state, wallet = _receipt_snapshot_check(ticker, owner)
    confirmation = await manager.confirm_real_owner(ticker, owner, config=latest)
    return {"status": "active", "already_active": False, "ticker": ticker,
            "owner_id": owner["id"], "live_swarm": latest.get("live_swarm", []),
            "initial_tpv": state["initial_tpv"], "balance": wallet["balance"],
            "confirmation": confirmation,
            "manual_market": {"attempt_id": completed_attempt["attempt_id"],
                              "version": completed_attempt["version"],
                              "status": completed_attempt["status"],
                              "raw_cash": opened["raw_cash"],
                              "fills": opened["fills"],
                              "plan": opened["plan"]}}


async def launch(ticker):
    config = await manager.safe_load_json(manager.CONFIG_PATH, {})
    if not isinstance(config, dict) or not config:
        raise ValueError("Operator REAL launch requires existing config")
    validate_ticker(ticker, config)
    if ticker == manual_market.MANUAL_TICKER:
        return await _launch_manual_market(ticker, config)
    guard_connector = manager.BinanceConnector(
        api_key=os.environ.get("BINANCE_API_KEY", config.get("api_key", "")),
        secret_key=os.environ.get("BINANCE_SECRET_KEY", config.get("secret_key", "")),
        testnet=config.get("testnet", True))
    manager.require_bounded_real_execution(guard_connector, ticker, config)
    owner = real_allocation.active_owner(manager.BASE_PATH)
    if owner is not None:
        if owner.get("ticker") != ticker:
            raise ValueError(f"REAL launch refused: active owner already exists: {owner.get('ticker')}")
        marker = manager.read_real_stop_marker(manager.CORE_PATH, ticker)
        if marker is not None:
            raise ValueError(
                f"REAL launch refused: stop registration blocks restart: {ticker} "
                f"({marker.get('status', 'unknown')})")
        try:
            confirmation = await manager.confirm_real_owner(ticker, owner, config=config)
        except ValueError as error:
            raise ValueError(
                f"REAL launch refused: active owner already exists: {ticker}; {error}") from error
        latest = await _register_live_swarm(ticker)
        state, wallet = _receipt_snapshot_check(ticker, owner)
        return {"status": "active", "already_active": True, "ticker": ticker,
                "owner_id": owner["id"], "live_swarm": latest.get("live_swarm", []),
                "initial_tpv": state["initial_tpv"], "balance": wallet["balance"],
                "confirmation": confirmation}
    await manager.start_bot(ticker, is_paper=False, config=config)
    owner = real_allocation.active_owner(manager.BASE_PATH)
    if not owner or owner.get("ticker") != ticker:
        raise ValueError("REAL launch did not register an active owner receipt")
    state, wallet = _receipt_snapshot_check(ticker, owner)
    confirmation = await manager.confirm_real_owner(ticker, owner, config=config)
    latest = await _register_live_swarm(ticker)
    return {"status": "active", "already_active": False, "ticker": ticker,
            "owner_id": owner["id"], "live_swarm": latest.get("live_swarm", []),
            "initial_tpv": state["initial_tpv"], "balance": wallet["balance"],
            "confirmation": confirmation}


def _require_wallet_flat(wallet, ticker):
    positions = wallet.get("positions")
    if not isinstance(positions, dict):
        raise ValueError("REAL stop unknown: wallet positions missing")
    required = {f"{ticker}_LONG", f"{ticker}_SHORT"}
    if not required.issubset(positions):
        raise ValueError("REAL stop unknown: wallet legs missing")
    for key, value in positions.items():
        try:
            qty = Decimal(str(value))
        except (InvalidOperation, ValueError) as error:
            raise ValueError(f"REAL stop unknown: invalid wallet position {key}") from error
        if not qty.is_finite() or qty != 0:
            raise ValueError(f"REAL stop unknown: wallet not flat: {key}")


async def _require_pid_absent(ticker):
    proc_name = f"real-{ticker.replace('USDT', '').lower()}"
    try:
        processes = await manager.get_pm2_processes()
    except Exception as error:
        raise ValueError(f"REAL stop unknown: process list unavailable: {error}") from error
    if not isinstance(processes, list):
        raise ValueError("REAL stop unknown: process list invalid")
    if any(isinstance(p, dict) and p.get("name") == proc_name for p in processes):
        raise ValueError(f"REAL stop unknown: PID/process still present: {proc_name}")
    try:
        running = await manager.get_running_bots_info()
    except Exception as error:
        raise ValueError(f"REAL stop unknown: running bots unavailable: {error}") from error
    if f"r_{ticker}" in running:
        raise ValueError(f"REAL stop unknown: REAL worker still running: {ticker}")


async def _require_exchange_flat_and_no_orders(connector, ticker):
    try:
        positions = await connector.get_positions()
    except Exception as error:
        raise ValueError(f"REAL stop unknown: exchange positions unavailable: {error}") from error
    if not isinstance(positions, dict):
        raise ValueError("REAL stop unknown: exchange positions invalid")
    for key, position in positions.items():
        if not isinstance(position, dict):
            raise ValueError(f"REAL stop unknown: invalid exchange position {key}")
        try:
            qty = Decimal(str(position.get("qty", "0")))
        except (InvalidOperation, ValueError) as error:
            raise ValueError(f"REAL stop unknown: invalid exchange qty {key}") from error
        if not qty.is_finite() or qty != 0:
            raise ValueError(f"REAL stop unknown: exchange position not flat: {key}")
    try:
        orders = await connector.get_open_orders()
    except Exception as error:
        raise ValueError(f"REAL stop unknown: ordinary orders unavailable: {error}") from error
    if not isinstance(orders, list) or orders:
        raise ValueError("REAL stop unknown: ordinary orders not empty")
    conditional_lookup = getattr(connector, "get_conditional_orders", None)
    if not callable(conditional_lookup):
        raise ValueError("REAL stop unknown: conditional order lookup unavailable")
    try:
        conditional = await conditional_lookup()
    except Exception as error:
        raise ValueError(f"REAL stop unknown: conditional orders unavailable: {error}") from error
    if not isinstance(conditional, list) or conditional:
        raise ValueError("REAL stop unknown: conditional orders not empty")


def _require_terminal_state(state, ticker, owner):
    live_close = state.get("live_close")
    if (not isinstance(state, dict) or state.get("trailing_stop_triggered") is not True
            or not isinstance(live_close, dict) or live_close.get("status") != "complete"
            or state.get("startup_blocked")
            or (state.get("live_funding") or {}).get("allocation") != owner
            or state.get("base_ticker") != ticker):
        raise ValueError("REAL stop unknown: terminal close receipt missing")


def _closed_receipt_check(ticker, owner_id, expected_proof=None):
    receipt = real_allocation.allocation_receipt(manager.BASE_PATH, owner_id)
    if not receipt or receipt.get("active") != 0:
        raise ValueError("REAL stop unknown: closed allocation receipt missing")
    proof = receipt.get("proof") if isinstance(receipt.get("proof"), dict) else {}
    if proof.get("id") != owner_id or proof.get("ticker") != ticker:
        raise ValueError("REAL stop unknown: closed allocation owner mismatch")
    if expected_proof is not None and proof != expected_proof:
        raise ValueError("REAL stop expected owner id changed")
    closed = receipt.get("closed")
    if not isinstance(closed, dict):
        raise ValueError("REAL stop unknown: terminal allocation receipt missing")
    state = closed.get("state")
    wallet = closed.get("wallet")
    if (not isinstance(state, dict) or not isinstance(wallet, dict)
            or closed.get("account_wallet") is None or closed.get("closed_at") is None):
        raise ValueError("REAL stop unknown: terminal allocation receipt incomplete")
    _require_terminal_state(state, ticker, proof)
    _require_wallet_flat(wallet, ticker)
    return receipt


def _owned_marker(ticker, owner_id, allowed_statuses):
    marker = manager.read_real_stop_marker(manager.CORE_PATH, ticker)
    if not marker or marker.get("owner_id") != owner_id:
        raise ValueError("REAL stop expected owner id changed in marker")
    if marker.get("status") not in allowed_statuses:
        raise ValueError(f"REAL stop marker state changed: {marker.get('status')}")
    return marker


async def _finalize_stop_bookkeeping(ticker, owner_id, *, expected_proof, expected_owner_id=None):
    if expected_owner_id is not None and expected_owner_id != owner_id:
        raise ValueError("REAL stop expected owner id mismatch")
    marker = _owned_marker(ticker, owner_id, ("pending", "retired"))
    if real_allocation.active_owner(manager.BASE_PATH) is not None:
        raise ValueError("REAL stop owner changed before finalization: active owner appeared")
    receipt = _closed_receipt_check(ticker, owner_id, expected_proof)
    summary = _receipt_summary(receipt)
    if marker.get("status") == "pending":
        _update_stop_marker(ticker, owner_id, "retired", expected_statuses=("pending",),
                            receipt=summary)

    def updater(latest):
        if not isinstance(latest, dict) or not latest:
            raise ValueError("REAL stop unknown: config unavailable")
        _owned_marker(ticker, owner_id, ("pending", "retired"))
        if real_allocation.active_owner(manager.BASE_PATH) is not None:
            raise ValueError("REAL stop owner changed before config write")
        _closed_receipt_check(ticker, owner_id, expected_proof)
        registered = latest.get("live_swarm") or []
        if not isinstance(registered, (list, set, tuple)):
            raise ValueError("REAL stop unknown: invalid live_swarm registration")
        latest["live_swarm"] = sorted(set(registered) - {ticker})
        return copy.deepcopy(latest)

    after = await update_json(manager.CONFIG_PATH, updater)
    if ticker in (after.get("live_swarm") or []):
        raise ValueError("REAL stop unknown: registration removal not confirmed")
    _owned_marker(ticker, owner_id, ("pending", "retired"))
    if real_allocation.active_owner(manager.BASE_PATH) is not None:
        raise ValueError("REAL stop owner changed before final marker")
    receipt = _closed_receipt_check(ticker, owner_id, expected_proof)
    final_marker = _update_stop_marker(ticker, owner_id, "closed",
                                       expected_statuses=("pending", "retired"),
                                       receipt=_receipt_summary(receipt))
    return after, receipt, final_marker


async def stop(ticker, expected_owner_id=None):
    _validate_explicit_ticker(ticker)
    if expected_owner_id is not None and not isinstance(expected_owner_id, str):
        raise ValueError("REAL stop expected owner id must be a string")
    existing = manager.read_real_stop_marker(manager.CORE_PATH, ticker)
    if existing is not None:
        marker_owner_id = existing.get("owner_id")
        if expected_owner_id is not None and marker_owner_id != expected_owner_id:
            raise ValueError("REAL stop expected owner id mismatch")
        status = existing.get("status")
        if status == "closed":
            try:
                receipt = _closed_receipt_check(ticker, marker_owner_id)
            except Exception as error:
                raise RuntimeError(f"REAL stop closed receipt unconfirmed: {error}") from error
            after = await manager.safe_load_json(manager.CONFIG_PATH, {})
            return {"status": "stopped", "already_stopped": True, "ticker": ticker,
                    "owner_id": marker_owner_id,
                    "receipt_summary": _receipt_summary(receipt),
                    "live_swarm": after.get("live_swarm", [])}
        if status in ("pending", "retired") and real_allocation.active_owner(manager.BASE_PATH) is None:
            try:
                receipt = _closed_receipt_check(ticker, marker_owner_id)
            except Exception:
                raise RuntimeError(f"REAL stop already {status}; repeat refused: {ticker}")
            after, receipt, final_marker = await _finalize_stop_bookkeeping(
                ticker, marker_owner_id, expected_proof=receipt["proof"],
                expected_owner_id=expected_owner_id)
            return {"status": "stopped", "resumed": True, "ticker": ticker,
                    "owner_id": marker_owner_id,
                    "terminal_receipt": receipt["closed"],
                    "receipt_summary": _receipt_summary(receipt),
                    "live_swarm": after.get("live_swarm", [])}
        raise RuntimeError(
            f"REAL stop already {status or 'unknown'}; repeat refused: {ticker}")

    owner = real_allocation.active_owner(manager.BASE_PATH)
    if not owner or owner.get("ticker") != ticker:
        raise ValueError(f"REAL stop requires exact active owner: {ticker}")
    owner_id = owner["id"]
    if expected_owner_id is not None and expected_owner_id != owner_id:
        raise ValueError("REAL stop expected owner id mismatch")
    config = await manager.safe_load_json(manager.CONFIG_PATH, {})
    if not isinstance(config, dict) or not config:
        raise ValueError("Operator REAL stop requires existing config")
    connector = manager.BinanceConnector(
        api_key=os.environ.get("BINANCE_API_KEY", config.get("api_key", "")),
        secret_key=os.environ.get("BINANCE_SECRET_KEY", config.get("secret_key", "")),
        testnet=config.get("testnet", True))
    # All binding checks happen before marker/delete/close/order effects.
    binding = await manager.bind_real_stop_target(
        ticker, expected_owner_id=owner_id, connector=connector, config=config)
    owner = binding["owner"]
    connector = binding["connector"]
    config = binding["config"]
    _receipt_snapshot_check(ticker, owner)
    _create_stop_marker(ticker, owner)
    finalizing = False
    try:
        await manager.stop_bot(ticker, is_paper=False, expected_owner_id=owner_id,
                               connector=connector, config=config)
        await _require_pid_absent(ticker)
        if real_allocation.active_owner(manager.BASE_PATH) != owner:
            raise ValueError("REAL stop expected owner changed after close")
        _owned_marker(ticker, owner_id, ("pending",))
        state, wallet = _receipt_snapshot_check(ticker, owner)
        _require_wallet_flat(wallet, ticker)
        await _require_exchange_flat_and_no_orders(connector, ticker)
        _require_terminal_state(state, ticker, owner)
        if real_allocation.active_owner(manager.BASE_PATH) != owner:
            raise ValueError("REAL stop expected owner changed before retire")
        try:
            actual = await connector.get_usdt_account()
        except Exception as error:
            raise ValueError(f"REAL stop unknown: account snapshot unavailable: {error}") from error
        if not isinstance(actual, dict) or "wallet" not in actual:
            raise ValueError("REAL stop unknown: account snapshot invalid")
        if real_allocation.active_owner(manager.BASE_PATH) != owner:
            raise ValueError("REAL stop expected owner changed before retire")
        await real_allocation.retire(connector, manager.BASE_PATH, actual["wallet"],
                                     expected_owner_id=owner_id, expected_proof=owner)
        receipt = _closed_receipt_check(ticker, owner_id, owner)
        finalizing = True
        after, receipt, final_marker = await _finalize_stop_bookkeeping(
            ticker, owner_id, expected_proof=owner, expected_owner_id=expected_owner_id)
        return {"status": "stopped", "ticker": ticker, "owner_id": owner_id,
                "terminal_receipt": receipt["closed"],
                "receipt_summary": _receipt_summary(receipt),
                "live_swarm": after.get("live_swarm", []),
                "final_marker": final_marker}
    except Exception as error:
        if finalizing:
            resumable = False
            try:
                marker_now = manager.read_real_stop_marker(manager.CORE_PATH, ticker)
                if (marker_now and marker_now.get("owner_id") == owner_id
                        and marker_now.get("status") in ("pending", "retired")
                        and real_allocation.active_owner(manager.BASE_PATH) is None):
                    _closed_receipt_check(ticker, owner_id, owner)
                    resumable = True
            except Exception:
                resumable = False
            if not resumable:
                _mark_unknown_if_owned(ticker, owner_id, error)
        else:
            _mark_unknown_if_owned(ticker, owner_id, error)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Explicit operator REAL lifecycle (offline candidate)")
    parser.add_argument("action", choices=("launch", "stop"))
    parser.add_argument("--ticker", required=True, help="Explicit USDT ticker")
    parser.add_argument("--expected-owner-id", default=None,
                        help="Optional expected active owner receipt id for stop")
    args = parser.parse_args(argv)
    try:
        if args.action == "launch":
            if args.expected_owner_id is not None:
                raise ValueError("expected-owner-id is only valid for stop")
            result = asyncio.run(launch(args.ticker))
        else:
            result = asyncio.run(stop(args.ticker, expected_owner_id=args.expected_owner_id))
    except Exception as error:
        print(json.dumps({"status": "refused", "action": args.action,
                          "ticker": args.ticker, "error": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
