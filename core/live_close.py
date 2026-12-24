"""Durable REAL close intents and confirmed exchange accounting."""

from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from core import profit_budget, share_trail
from core.executor import PortfolioExecutor
from core import funding
from core.paper_close import book_unsettled_cash_loss, settled_wallet_balance, settle_terminal_loss, terminal_equity


def verify_real_close_binding(root, ticker, state, wallet, connector, *,
                              expected_owner_id=None, expected_account_key=None):
    from core import real_allocation
    root = Path(root)
    owner = real_allocation.active_owner(root)
    if not isinstance(owner, dict) or owner.get("ticker") != ticker or not owner.get("id"):
        raise ValueError("REAL close binding refused: active owner missing or mismatched")
    if expected_owner_id is not None and owner.get("id") != expected_owner_id:
        raise ValueError("REAL close binding refused: owner id changed")
    if not isinstance(state, dict) or not isinstance(wallet, dict):
        raise ValueError("REAL close binding refused: snapshots missing")
    if state.get("base_ticker") != ticker or wallet.get("base_ticker") != ticker:
        raise ValueError("REAL close binding refused: snapshot ticker mismatch")
    source = state.get("live_funding") if isinstance(state.get("live_funding"), dict) else {}
    if (source.get("symbol") != ticker or type(source.get("snapshot_ms")) is not int
            or source.get("snapshot_ms", 0) <= 0
            or wallet.get("live_funding_snapshot") != {"symbol": ticker,
                                                       "snapshot_ms": source.get("snapshot_ms")}):
        raise ValueError("REAL close binding refused: snapshot markers mismatch")
    if source.get("allocation") != owner:
        raise ValueError("REAL close binding refused: owner allocation does not match state")
    try:
        key = real_allocation.account_key(connector)
    except Exception as error:
        raise ValueError(f"REAL close binding refused: account identity failed: {error}") from error
    if expected_account_key is not None and key != expected_account_key:
        raise ValueError("REAL close binding refused: account key changed")
    if owner.get("account_key") != key:
        raise ValueError("REAL close binding refused: connector account does not match owner")
    return owner


def reconcile_positions(wallet, actual, ticker):
    for leg in ('LONG', 'SHORT'):
        key = f'{ticker}_{leg}'
        shadow = Decimal(str(wallet['positions'].get(key, 0)))
        exchange = abs(Decimal(str(actual.get(key, {}).get('qty', 0))))
        if not shadow.is_finite() or shadow < 0 or not exchange.is_finite() or shadow != exchange:
            raise ValueError('REAL positions differ from confirmed wallet; reconciliation required')


async def close_live_wallet(connector, state, wallet, ticker, targets, step_sizes,
                            strategy_path, wallet_path, reason, config_path=None, *,
                            expected_owner_id=None, expected_account_key=None):
    root = Path(strategy_path).resolve().parent.parent
    verify_real_close_binding(root, ticker, state, wallet, connector,
                              expected_owner_id=expected_owner_id,
                              expected_account_key=expected_account_key)
    if state.get("live_close", {}).get("status") == "pending":
        raise ValueError("Pending REAL close requires exchange reconciliation before resubmission")
    actual = await connector.get_positions()
    verify_real_close_binding(root, ticker, state, wallet, connector,
                              expected_owner_id=expected_owner_id,
                              expected_account_key=expected_account_key)
    reconcile_positions(wallet, actual, ticker)
    orders = []
    for leg in ("LONG", "SHORT"):
        symbol = f"{ticker}_{leg}"
        qty = Decimal(str(wallet["positions"].get(symbol, 0)))
        exchange_qty = abs(Decimal(str(actual.get(symbol, {}).get("qty", 0))))
        if not qty.is_finite() or qty < 0 or not exchange_qty.is_finite() or qty != exchange_qty:
            raise ValueError("REAL close requires matching exchange and shadow quantities")
        if qty:
            orders.append({"type": "ORDER", "key": f"BASE_{leg}", "symbol": symbol,
                           "base_symbol": ticker, "position_side": leg, "is_reduction": True,
                           "qty": str(qty), "client_order_id": "close-" + uuid4().hex[:26]})
    if not orders:
        state.update(live_close={'status': 'complete', 'reason': reason, 'orders': []},
                     trailing_stop_triggered=True,
                     last_tpv=float(terminal_equity(wallet, state)))
        state['last_profit'] = state['last_tpv'] - float(state['initial_tpv'])
        state['total_pnl_pct'] = state['last_profit'] / float(state['initial_tpv']) * 100
        journal, halt = funding.load_funding_state(state)
        funding.save_funding_boundary(strategy_path, wallet_path, state, wallet, journal, halt)
        return
    state["startup_blocked"] = True
    state['trailing_stop_triggered'] = True
    state["live_close"] = {"status": "pending", "reason": reason, "orders": orders}

    def commit():
        journal, halt = funding.load_funding_state(state)
        funding.save_funding_boundary(strategy_path, wallet_path, state, wallet, journal, halt)

    commit()
    external_available = None
    opening = None
    raw_opening = settled_wallet_balance(wallet)
    if config_path and (state.get("live_funding") or {}).get("allocation"):
        try:
            from core.real_allocation import account_key, reconcile
            opening = await connector.get_usdt_account()
            reconcile(Path(strategy_path).resolve().parent.parent, state["live_funding"], state,
                      wallet, opening["wallet"], account_key(connector))
            available = Decimal(str(opening["available"]))
            physical = Decimal(str(opening["wallet"]))
            if available.is_finite() and physical.is_finite():
                # Exclude the whole worker wallet from the observed free-balance bound.
                external_available = max(Decimal(0), min(physical, available) - raw_opening
                                         - Decimal(str(state.get("siphoning_reserve", 0))))
        except Exception:
            external_available = None
    prices = await connector.get_mark_prices([ticker])
    price = Decimal(str(prices.get(ticker, 0)))
    if not price.is_finite() or price <= 0:
        raise ValueError("REAL close requires a valid current price")
    executor = PortfolioExecutor(connector)
    config = {"targets": targets, "limit_order_enabled": False, "min_notional_usdt": 0}
    for order in orders:
        verify_real_close_binding(root, ticker, state, wallet, connector,
                                  expected_owner_id=expected_owner_id,
                                  expected_account_key=expected_account_key)
        action = dict(order, diff_usdt=-float(Decimal(order["qty"]) * price))
        result = await executor._execute_single_action(action, float(price), False, config,
                                                        step_sizes, wallet, {ticker: price})
        order["result"] = deepcopy(result)
        commit()
        if (result.get("status") not in ("SUCCESS", "SUCCESS_LIMIT", "SUCCESS_FALLBACK")
                or result.get("financials_confirmed") is not True or result.get("execution_pending")):
            raise ValueError("REAL close outcome is unconfirmed; reconciliation required")
        qty, pnl, fee = (Decimal(str(result.get(key, "NaN")))
                         for key in ("qty", "trade_pnl", "commission"))
        symbol, leg = order["symbol"], order["position_side"]
        expected = Decimal(order["qty"])
        if (not all(value.is_finite() for value in (qty, pnl, fee)) or not 0 < qty <= expected or fee < 0
                or result.get("symbol") != symbol or result.get("type") != leg
                or result.get("side") != ("SELL" if leg == "LONG" else "BUY")
                or result.get("reduce_only") is not True):
            raise ValueError("Invalid confirmed REAL close facts")
        updated = deepcopy(wallet)
        if not share_trail.fill_receipt(updated, result):
            raise ValueError("REAL close receipt already applied; reconcile before continuing")
        profit_budget.record_fill(updated, result, targets[f"BASE_{leg}"]["leverage"], require_confirmed=True)
        raw_balance = settled_wallet_balance(updated) + pnl - fee
        updated["positions"][symbol] = float(expected - qty)
        if qty == expected:
            updated[f"{leg.lower()}_entry_price"] = 0.0
        book_unsettled_cash_loss(updated, state, ticker, targets, raw_balance)
        share_trail.fill_receipt(updated, result, record=True)
        wallet.clear()
        wallet.update(updated)
        order["confirmed_qty"] = str(qty)
        commit()
        if qty != expected:
            raise ValueError("Partial REAL close recorded; residual position requires reconciliation")
    remaining = await connector.get_positions()
    if any(abs(Decimal(str(remaining.get(f"{ticker}_{leg}", {}).get("qty", 0)))) for leg in ("LONG", "SHORT")):
        raise ValueError("Exchange still reports a position after REAL close")
    state["live_close"]["status"] = "complete"
    state["startup_blocked"] = False
    if external_available is not None and settled_wallet_balance(wallet) < Decimal(str(state.get("virt_debt", 0))):
        try:
            closing = await connector.get_usdt_account()
            if (Decimal(str(closing["wallet"])) - Decimal(str(opening["wallet"]))
                    != settled_wallet_balance(wallet) - raw_opening):
                external_available = None
        except Exception:
            external_available = None
    settle_terminal_loss(wallet, state, config_path, orders[0]["client_order_id"], "real", external_available)
    state["last_tpv"] = float(terminal_equity(wallet, state))
    state["last_profit"] = state["last_tpv"] - float(state["initial_tpv"])
    state['total_pnl_pct'] = state['last_profit'] / float(state['initial_tpv']) * 100
    commit()
