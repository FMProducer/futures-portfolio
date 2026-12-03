"""Runtime decision rules matching the 01e4df4 minute-bar backtest contract."""

import math
import logging
from decimal import Decimal, InvalidOperation

# A just-closed 1m kline is often still settling a few seconds after its close
# boundary (last-second trade settlement), so a decision made on a pre-final close
# can diverge from the later finalized series. strategy_minutes defers the
# latest-closed bar for this fixed margin after its close boundary (no fetch, no
# state/wallet mutation, no gap/reconcile) and retries it after the margin. This is
# an engineering delay informed by the observed close-mismatch rate (<2s 53%, 2-5s
# 22%, >=5s 0.28%); it is NOT a finality guarantee (a >=5s residual remains).
# Fixed constant by design: not user config, not a risk/strategy parameter.
MINUTE_FINALIZE_MARGIN_MS = 5000


def filter_actions(actions, prices, config, portfolio, memory, initial_build=False, flat=False):
    i = len(prices) - 1
    safety = portfolio.get("safety_guards", {})
    trend = config.get("trend_guard", {})
    window = int(safety.get("trend_lookback_bars", 30))
    if window <= 0 or not prices or any(not math.isfinite(p) or p <= 0 for p in prices):
        raise ValueError("Guard history requires positive finite prices and lookback")
    if actions and i >= window:
        sample = prices[max(0, i - window):i + 1]
        move = abs(sample[-1] - sample[0])
        path = sum(abs(b - a) for a, b in zip(sample, sample[1:]))
        efficiency = move / path if path else 0
        minimum = trend.get("min_move_pct", safety.get("trend_min_move_pct", .5)) / 100
        limit = trend.get("eff_threshold", safety.get("trend_eff_threshold", .85))
        if move / sample[0] > minimum and efficiency > limit:
            actions = []
        net_window = max(1, trend.get("net_move_window_sec", safety.get("net_move_window_sec", 30)) // 60)
        net_limit = trend.get("net_move_block_pct", safety.get("net_move_block_pct", 1.5)) / 100
        if actions and i >= net_window and net_limit > 0:
            if abs(prices[i] - prices[i - int(net_window)]) / prices[i - int(net_window)] > net_limit:
                actions = []
    cooldown = memory.get("velocity_cooldown_bars", 0)
    velocity_window = max(1, safety.get("velocity_window_sec", 60) // 60)
    if actions and cooldown > 0:
        memory["velocity_cooldown_bars"] = cooldown - 1
        actions = []
    elif actions and i >= velocity_window:
        old = prices[i - int(velocity_window)]
        if abs(prices[i] - old) / old > safety.get("max_price_velocity_pct", 2.) / 100:
            actions = []
            memory["velocity_cooldown_bars"] = velocity_window
    addition = portfolio.get("trend_add_block") or {}
    threshold, window = addition.get("pct"), int(addition.get("window_bars", 120))
    if actions and threshold and i >= window:
        move = (prices[i] - prices[i - window]) / prices[i - window]
        if abs(move) >= float(threshold):
            opposite = "BASE_SHORT" if move > 0 else "BASE_LONG"
            blocked = [a for a in actions if a.get("key") == opposite and not a.get("is_reduction", False)]
            if blocked:
                actions = [a for a in actions if a not in blocked]
                if initial_build and flat:
                    actions = [a for a in actions if a["key"] == "VIRTUAL"]
    return actions


def maxdd_reached(equity, peak, initial_capital, limit):
    from core.capital import drawdown_threshold
    if not math.isfinite(equity):
        raise ValueError("Drawdown equity must be finite")
    peak = max(peak, equity)
    return equity <= drawdown_threshold(peak, initial_capital, limit), peak


def closed_minutes(rows, now_ms):
    boundary = int(now_ms) // 60000 * 60000
    bars = [(int(row[0]), float(row[4])) for row in rows if int(row[0]) < boundary]
    if (not bars or bars != sorted(bars) or len({t for t, _ in bars}) != len(bars)
            or any(t % 60000 or not math.isfinite(p) or p <= 0 for t, p in bars)
            or any(b[0] - a[0] != 60000 for a, b in zip(bars, bars[1:]))
            or bars[-1][0] != boundary - 60000):
        raise ValueError("Strategy requires contiguous, current, closed minute candles")
    return bars


def reconcile_paper_gap(ticker, state, wallet):
    """Verify the last observed wallet without inventing fills or changing its checkpoint."""
    def amount(value):
        try:
            result = Decimal(str(value))
        except InvalidOperation as error:
            raise ValueError('PAPER gap amounts must be numeric') from error
        if not result.is_finite():
            raise ValueError('PAPER gap amounts must be finite')
        return result

    if (not isinstance(wallet, dict) or state.get('base_ticker') != ticker or wallet.get('base_ticker') != ticker
            or any(state.get(k) for k in ('startup_blocked', 'rebalance_inflight', 'initial_build_pending',
                                         'trailing_stop_triggered', 'paper_close_complete', 'cash_invariant_violation'))
            or state.get('status') in ('portfolio_default', 'modeled_liquidation', 'reconciliation_required')
            or (state.get('funding_halt') or {}).get('active') or (wallet.get('profit_budget') or {}).get('blocked')
            or any(e.get('status') != 'applied' for e in state.get('funding_journal', []))):
        raise ValueError('PAPER gap has unresolved execution or funding state')
    positions = wallet.get('positions')
    expected = {f'{ticker}_LONG', f'{ticker}_SHORT'}
    if not isinstance(positions, dict) or set(positions) != expected:
        raise ValueError('PAPER gap requires both hedge positions and matching ticker')
    if any(amount(q) < 0 for q in positions.values()):
        raise ValueError('PAPER gap hedge quantities must be nonnegative')
    price = amount(state['valuation_price'])
    if price <= 0 or amount(wallet['last_price']) != price:
        raise ValueError('PAPER gap valuation snapshots disagree')
    equity = amount(wallet['balance']) + amount(state.get('siphoning_reserve', 0))
    for leg, sign in (('long', 1), ('short', -1)):
        quantity, entry = amount(positions[f'{ticker}_{leg.upper()}']), amount(wallet[f'{leg}_entry_price'])
        if entry < 0 or (quantity > 0 and entry <= 0):
            raise ValueError('PAPER gap entry price is invalid')
        equity += quantity * (price - entry) * sign
    from core.capital import validate_virtual_balance
    validate_virtual_balance(state["virt_debt"])
    last_fill = state.get('share_trail_last_fill')
    if last_fill and (last_fill not in wallet.get('share_fill_receipts', {})
                      or wallet.get('share_trail_checkpoint', {}).get('execution_id') != last_fill):
        raise ValueError('PAPER gap execution checkpoint mismatch')
    residual = equity - amount(state['last_tpv'])
    if abs(residual) > Decimal('.0001'):
        raise ValueError('PAPER gap wallet/strategy equity mismatch')
    return {'snapshot_equity': str(equity), 'equity_residual': str(residual)}


async def strategy_minutes(connector, ticker, state, config, portfolio, now_ms, wallet=None, paper_mode=True):
    # Ingestion-finalization guard: the just-closed bar (open boundary-60000, closed at
    # `boundary`) is often still settling for a few seconds after `boundary`. Defer the
    # decision for it during the first MINUTE_FINALIZE_MARGIN_MS: before any kline fetch
    # and before any state/wallet/cursor/trailing change; return [] (the caller sleeps
    # and re-polls within the same minute), not raise/gap/reconcile. The same bar is
    # then retried after the margin (an engineering delay, not a finality guarantee).
    # Prior state is untouched and no retroactive fills are created.
    boundary = int(now_ms) // 60000 * 60000
    if int(now_ms) - boundary < MINUTE_FINALIZE_MARGIN_MS:
        return []
    safety, addition = portfolio.get('safety_guards', {}), portfolio.get('trend_add_block') or {}
    trend = config.get('trend_guard', {})
    lookback = max(int(safety.get('trend_lookback_bars', 30)), int(addition.get('window_bars', 120)),
                   int(trend.get('net_move_window_sec', safety.get('net_move_window_sec', 30)) // 60),
                   int(safety.get('velocity_window_sec', 60) // 60)) + 2
    if not 2 <= lookback <= 1499:
        raise ValueError('Strategy lookback exceeds the closed-candle request bound')
    bars = closed_minutes(await connector.get_futures_klines(ticker, '1m', lookback + 1), now_ms)
    previous = state.get('strategy_bar_ms')
    if previous is not None and (type(previous) is not int or previous < 0 or previous % 60000):
        raise ValueError('Invalid persisted strategy minute')
    if previous is not None and bars[-1][0] <= previous:
        return []
    if previous is not None and bars[-1][0] != previous + 60000:
        clean = (wallet is not None and isinstance(wallet.get('positions'), dict)
                 and {f'{ticker}_LONG', f'{ticker}_SHORT'}.issubset(wallet['positions'])
                 and state.get('rebalance_cycles') == 0
                 and Decimal(str(state.get('virt_debt', 0))) == 0
                 and not state.get('initial_build_pending') and not state.get('rebalance_inflight')
                 and not state.get('startup_blocked') and not state.get('trailing_stop_triggered')
                 and not (state.get('funding_halt') or {}).get('active')
                 and all(Decimal(str(q)) == 0 for q in wallet.get('positions', {}).values())
                 and all(Decimal(str(wallet.get(f'{leg}_entry_price', 0))) == 0 for leg in ('long', 'short')))
        if clean and not paper_mode:
            actual = await connector.get_positions()
            clean = all(Decimal(str(p.get('qty', 'NaN'))) == 0
                        for key, p in actual.items() if key.split('_')[0] == ticker)
        if not clean and paper_mode and config.get('funding_model') == 'disabled':
            try:
                metrics = reconcile_paper_gap(ticker, state, wallet)
            except (ValueError, KeyError, TypeError) as error:
                raise ValueError(f'Missed strategy bars require reconciliation before trading: {error}') from error
            state['strategy_gap_reconciliation'] = dict(
                metrics, policy='hold_positions_no_retroactive_trades', previous_bar_ms=previous,
                resume_bar_ms=bars[-1][0], missed_minutes=(bars[-1][0] - previous) // 60000 - 1,
                observed_at_ms=int(now_ms))
            logging.getLogger(__name__).warning('PAPER gap reconciled for %s: %s', ticker, state['strategy_gap_reconciliation'])
        elif not clean:
            raise ValueError('Missed strategy bars require reconciliation before trading')
    origin = state.get('strategy_origin_ms', bars[-1][0])
    return [(t, p) for t, p in bars if t >= origin]


def paper_legacy_funding(wallet, state, targets, ticker, price, bar_ms):
    if state.get('legacy_funding_bar_ms', -1) >= bar_ms:
        return Decimal('0')
    value = Decimal(str(price))
    notional = Decimal('0')
    for leg in ('LONG', 'SHORT'):
        qty = abs(Decimal(str(wallet['positions'].get(f'{ticker}_{leg}', 0))))
        notional += qty * value
    amount = notional * Decimal('.0002') / 1440
    state['legacy_funding_bar_ms'] = bar_ms
    return amount
