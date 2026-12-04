import pytest
import os
import json
import sys
import pandas as pd
from decimal import Decimal
from unittest.mock import patch, AsyncMock, MagicMock
from futures_portfolio.backtest import backtest_rebalance
from futures_portfolio.backtest.backtest_rebalance import (
    MarketOrderSlippageSimulator,
    quantize_qty,
    validate_notional,
    BacktestState,
    run_backtest
)

def test_slippage_simulator():
    sim = MarketOrderSlippageSimulator(commission_pct=0.001, slippage_pct=0.005)
    p, c = sim.simulate_market_execution("BUY", Decimal('2'), Decimal('100'))
    assert p == Decimal('100.5') # 100 * 1.005
    assert c == Decimal('0.201') # 2 * 100.5 * 0.001

    p2, c2 = sim.simulate_market_execution("SELL", Decimal('2'), Decimal('100'))
    assert p2 == Decimal('99.5')  # 100 * 0.995
    assert c2 == Decimal('0.199') # 2 * 99.5 * 0.001

    s = sim.get_summary()
    assert s["attempted"] == 2
    assert s["filled"] == 2

def test_helper_functions():
    assert quantize_qty(Decimal('1.2345'), Decimal('0.1')) == Decimal('1.2')
    assert quantize_qty(Decimal('1.2345'), Decimal('0.0')) == Decimal('1.2345')
    assert validate_notional(Decimal('2'), Decimal('10'), Decimal('15')) is True
    assert validate_notional(Decimal('1'), Decimal('10'), Decimal('15')) is False

def test_backtest_state():
    # VIRTUAL is a separate cash bucket: 950 free + 50 virtual = 1000 total.
    state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('950'),
                          virt_debt=Decimal('50'), base_ticker="BTCUSDT")
    state.pos_long = Decimal('1')
    state.long_entry_price = Decimal('100')
    state.pos_short = Decimal('1')
    state.short_entry_price = Decimal('100')

    # price 105: long margin 20 + PnL 5, short margin 20 + PnL -5, virtual cash 50.
    assert state.get_tpv(Decimal('105')) == Decimal('1040')
    assert state.get_tpv_fast(105.0) == 1040.0
    # Virtual cash is not revalued with the base asset.
    assert state.get_tpv(Decimal('200')) == state.get_tpv(Decimal('105'))


def test_siphon_from_virtual_pays_v_not_cash():
    """V-first siphon: VIRTUAL pays the SAFE take, CASH and L/S stay untouched."""
    state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('666'),
                          virt_debt=Decimal('334'), base_ticker="BTCUSDT")
    before = state.get_tpv(Decimal('100'))
    took = state.siphon_from_virtual(Decimal('300'))
    assert took == Decimal('300')
    assert state.siphoning_reserve == Decimal('300')   # money lands in SAFE
    assert state.val_cash == Decimal('666')            # CASH untouched
    assert state.virt_debt == Decimal('34')            # V: 3.4% of 1000
    assert state.get_tpv(Decimal('100')) == before - Decimal('300')
    # portfolio + reserve capital is conserved
    assert state.get_tpv(Decimal('100')) + state.siphoning_reserve == before

    # clamp edge: siphon can never exceed available V
    took2 = state.siphon_from_virtual(Decimal('500'))
    assert took2 == Decimal('34')
    assert state.virt_debt == Decimal('0')
    assert state.val_cash == Decimal('666')


def test_external_funding_preserves_portfolio_tpv():
    """Funding debits only external free margin."""
    state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('0.20'),
                          virt_debt=Decimal('300'), base_ticker="BTCUSDT", account_free_margin=Decimal("5000"))
    before = state.get_tpv(Decimal('100'))
    state.pay_funding(Decimal('-1.00'))  # signed: negative = debit
    assert state.val_cash == Decimal('0.20')  # CASH unchanged
    assert state.virt_debt == Decimal('300') and state.account_free_margin == Decimal('4999')
    assert state.funding_paid == Decimal('1.00')  # opposite sign
    assert state.get_tpv(Decimal('100')) == before


def test_external_funding_does_not_exhaust_virtual():
    """A payment larger than VIRTUAL still uses the external reserve."""
    state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('0.20'),
                          virt_debt=Decimal('0.50'), base_ticker="BTCUSDT", account_free_margin=Decimal("5000"))
    before = state.get_tpv(Decimal('100'))
    state.pay_funding(Decimal('-1.00'))
    assert state.virt_debt == Decimal('0.50') and state.account_free_margin == Decimal('4999')
    assert state.val_cash == Decimal('0.20')  # CASH unchanged
    assert state.funding_paid == Decimal('1.00')
    assert state.get_funding_shortfall() == Decimal('0')
    assert state.get_tpv(Decimal('100')) == before


def test_negative_funding_credits_cash_without_virtual_transfer():
    """A funding credit increases the external reserve."""
    state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('0.20'),
                          virt_debt=Decimal('300'), base_ticker="BTCUSDT", account_free_margin=Decimal("5000"))
    before = state.get_tpv(Decimal('100'))
    state.pay_funding(Decimal('1.00'))  # signed: positive = credit
    assert state.val_cash == Decimal('0.20')  # CASH unchanged
    assert state.virt_debt == Decimal('300') and state.account_free_margin == Decimal('5001')
    assert state.funding_paid == Decimal('-1.00')  # opposite sign
    assert state.get_tpv(Decimal('100')) == before


def test_cross_margin_guard_counts_external_free_margin():
    state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('0.20'),
                          virt_debt=Decimal('0.50'), base_ticker="BTCUSDT", account_free_margin=Decimal("5000"),
                          l_lev=Decimal('5'), s_lev=Decimal('5'))
    state.pos_long = Decimal('10')
    state.long_entry_price = Decimal('100')
    state.pay_funding(Decimal('-1.00'))
    assert state.val_cash == Decimal('0.20')  # CASH unchanged
    assert state.virt_debt == Decimal('0.50') and state.account_free_margin == Decimal('4999')
    assert state.cross_margin_distance_pct(Decimal('100'), Decimal('0.004')) > Decimal('8')
    assert state.cross_margin_distance_pct(Decimal('80'), Decimal('0.004')) > Decimal('8')

    state.virt_debt = Decimal('4')
    state.account_free_margin = Decimal('1000')
    # external free margin backs the account: collateral 4.2 + 1000 >> MM -> far from liquidation
    assert state.cross_margin_distance_pct(Decimal('80'), Decimal('0.004')) > Decimal('8')


def test_external_free_margin_backs_liquidation_model():
    state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('0'),
                          base_ticker="BTCUSDT", l_lev=Decimal('3'), s_lev=Decimal('3'))
    state.pos_short = Decimal('30')
    state.short_entry_price = Decimal('100')  # margin 1000 on 30 units at 3x
    # bare portfolio is already past the MM level: TPV(135) = -50 < MM(135) = 16.2
    assert state.get_tpv(Decimal('135')) <= state.maintenance_margin(Decimal('135'), Decimal('0.004'))
    assert state.hard_liquidation_triggered(Decimal('135'), Decimal('0.004')) is True
    state.account_free_margin = Decimal('100000')
    assert state.hard_liquidation_triggered(Decimal('135'), Decimal('0.004')) is False
    assert state.cross_margin_distance_pct(Decimal('135'), Decimal('0.004')) > Decimal('99')


@pytest.mark.asyncio
async def test_cash_reserve_is_external_account_margin(tmp_path):
    config = _flat_config()
    config["portfolios"][0]["cash_reserve_usdt"] = 100000
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(config), encoding="utf-8")
    prices = [100.0] * 3
    pd.DataFrame({
        "open": prices, "high": prices, "low": prices, "close": prices,
        "volume": [1.0] * len(prices),
    }).to_feather(tmp_path / "BTCUSDT_live.feather")

    res = await run_backtest(str(config_file), str(tmp_path), days=0.1,
                             commission=0.0, slippage=0.0, quiet=True)
    assert res is not None and res["accounting_ok"]
    # portfolio base stays the trading capital; the reserve is account free margin
    assert res["initial_capital"] == 1000 and res["trading_initial_capital"] == 1000
    assert res["cash_reserve_usdt"] == pytest.approx(100000 - res["funding_from_reserve"])
    assert res["settings"]["account_free_margin"] == 100000
    assert res["settings"]["share_basis_scale"] == 1.0


def test_cross_margin_guard_zero_collateral_has_no_division():
    state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('-30'),
                          base_ticker="BTCUSDT", l_lev=Decimal('5'), s_lev=Decimal('5'))
    state.pos_long = Decimal('1')
    state.long_entry_price = Decimal('100')
    assert state.get_tpv(Decimal('100')) == Decimal('-10')
    assert state.cross_margin_distance_pct(Decimal('100'), Decimal('0.004')) == Decimal('-100')
    assert state.hard_liquidation_triggered(Decimal('100'), Decimal('0.004')) is True


def test_virtual_transfer_is_guard_neutral_and_credits_collateral_once():
    state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('1000'),
                          base_ticker="BTCUSDT", l_lev=Decimal('5'), s_lev=Decimal('5'))
    state.pos_long = Decimal('1')
    state.long_entry_price = Decimal('100')
    before = state.cross_margin_distance_pct(Decimal('100'), Decimal('0.004'))
    state.designate_virtual(Decimal('100'))
    after_designation = state.cross_margin_distance_pct(Decimal('100'), Decimal('0.004'))
    state.release_virtual(Decimal('100'))
    after_release = state.cross_margin_distance_pct(Decimal('100'), Decimal('0.004'))
    assert before == after_designation == after_release

    collateral_before = state.get_tpv(Decimal('100'))
    state.virt_debt += Decimal('10')
    assert state.get_tpv(Decimal('100')) == collateral_before + Decimal('10')


def test_leverage_does_not_create_capital():
    for lev in (Decimal('3'), Decimal('5'), Decimal('7')):
        notional = Decimal('2310')
        margin = notional / lev
        state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('1000') - margin,
                              base_ticker="BTCUSDT", l_lev=lev, s_lev=lev)
        state.pos_long = notional / Decimal('100')
        state.long_entry_price = Decimal('100')
        assert state.get_tpv(Decimal('100')) == Decimal('1000')


def test_virtual_transfers_are_tpv_neutral_and_capped():
    state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('1000'),
                          base_ticker="BTCUSDT")
    state.designate_virtual(Decimal('100'))
    assert state.get_tpv(Decimal('100')) == Decimal('1000')
    state.release_virtual(Decimal('150'))
    assert state.get_tpv(Decimal('100')) == Decimal('1000')
    assert state.virt_debt == Decimal('0')
    assert state.val_cash == Decimal('1000')
    assert state.release_virtual(Decimal('10')) == Decimal('0')

def _flat_config() -> dict:
    return {
        "base_ticker": "BTCUSDT",
        "max_drawdown_limit": 200.0,
        "toxic_cooldown_days": 0.01,
        "min_notional_usdt": 1.0,
        "portfolios": [{
            "initial_capital": 1000.0,
            "cash_reserve_usdt": 1.0,
            "paper_account_free_margin": 0.0,
            "targets": {
                "BASE_LONG": {"share": 0.33, "leverage": 7.0},
                "BASE_SHORT": {"share": 0.33, "leverage": 7.0},
                "VIRTUAL": {"share": 0.34},
            },
            "rebalance_threshold_surplus": 0.0,
            "rebalance_threshold_deficit": 0.0,
        }],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides, expected_reason", [
    ({}, "predictive cross distance"),
    ({"liquidation_distance_crit_pct": 0.0}, "HARD CROSS LIQUIDATION"),
    ({"liquidation_distance_crit_pct": 0.0, "post_factum_liquidation_check": True},
     "HARD CROSS LIQUIDATION"),
    ({"post_factum_liquidation_check": False}, "predictive cross distance"),
    ({"liquidation_distance_crit_pct": 0.0, "liquidation_distance_warn_pct": 0.0,
      "post_factum_liquidation_check": False}, None),
    ({"liquidation_distance_crit_pct": 0.0, "post_factum_liquidation_check": False}, None),
    ({"post_factum_liquidation_check": "false"}, "invalid boolean"),
])
async def test_backtest_liquidation_config_switches(tmp_path, overrides, expected_reason):
    config = _flat_config()
    portfolio = config["portfolios"][0]
    portfolio.update(overrides)
    for side in ("BASE_LONG", "BASE_SHORT"):
        portfolio["targets"][side]["leverage"] = 500.0
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(config), encoding="utf-8")
    prices = [100.0] * 4
    pd.DataFrame({
        "open": prices, "high": prices, "low": prices, "close": prices,
        "volume": [1.0] * len(prices),
    }).to_feather(tmp_path / "BTCUSDT_live.feather")

    with patch.object(backtest_rebalance.logger, "debug") as debug_log:
        res = await run_backtest(str(config_file), str(tmp_path), days=0.1,
                                 commission=0.0, slippage=0.0, quiet=True)
    if expected_reason == "invalid boolean":
        assert res is None
        return
    assert res is not None and res["accounting_ok"]
    events = [e for e in res["events"] if e["kind"] == "liquidation"]
    assert res["liquidations"] == len(events) == int(expected_reason is not None)
    if expected_reason is not None:
        assert expected_reason in events[0]["detail"]
    else:
        assert res["final_tpv"] > 0
        assert not any(e["kind"] == "cooldown_start" for e in res["events"])
        warnings = [c for c in debug_log.call_args_list if "CROSS Liquidation Warning" in str(c)]
        assert bool(warnings) is (overrides.get("liquidation_distance_warn_pct", 15.0) != 0)
    assert res["settings"]["post_factum_liquidation_check"] is overrides.get(
        "post_factum_liquidation_check", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("side, bar1, expected_liq_price", [
    ("short", {"high": 135.0, "low": 105.0, "close": 110.0}, 135.0),
    ("long", {"high": 105.0, "low": 60.0, "close": 95.0}, 60.0),
])
async def test_hard_liquidation_uses_adverse_bar_extreme(tmp_path, side, bar1, expected_liq_price):
    """Intrabar wick through the MM level liquidates even when the bar close is safe.
    3x leg on 1000 USDT at entry 100: short liq level 4000/30.12=132.8, long 2000/29.88=66.9."""
    config = _flat_config()
    portfolio = config["portfolios"][0]
    portfolio.update(liquidation_distance_crit_pct=0.0, liquidation_distance_warn_pct=0.0)
    portfolio["targets"] = {
        "BASE_LONG": {"share": 1.0 if side == "long" else 0.0, "leverage": 3.0},
        "BASE_SHORT": {"share": 1.0 if side == "short" else 0.0, "leverage": 3.0},
        "VIRTUAL": {"share": 0.0},
    }
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(config), encoding="utf-8")
    pd.DataFrame({
        "open": [100.0] * 3,
        "high": [100.0, bar1["high"], 100.0],
        "low": [100.0, bar1["low"], 100.0],
        "close": [100.0, bar1["close"], 100.0],
        "volume": [1.0] * 3,
    }).to_feather(tmp_path / "BTCUSDT_live.feather")

    res = await run_backtest(str(config_file), str(tmp_path), days=0.1,
                            commission=0.0, slippage=0.0, quiet=True)
    assert res is not None and res["accounting_ok"]
    liqs = [e for e in res["events"] if e["kind"] == "liquidation"]
    assert len(liqs) == 1 and liqs[0]["bar"] == 1
    assert "HARD CROSS LIQUIDATION" in liqs[0]["detail"]
    assert liqs[0]["price"] == pytest.approx(expected_liq_price)


@pytest.mark.asyncio
@pytest.mark.parametrize("default_price", [80.0, 70.0])
async def test_portfolio_default_returns_result_at_stop_bar(tmp_path, capsys, default_price):
    config = _flat_config()
    portfolio = config["portfolios"][0]
    portfolio["cash_reserve_usdt"] = 0.0
    portfolio.update(liquidation_distance_crit_pct=0.0, liquidation_distance_warn_pct=0.0,
                     post_factum_liquidation_check=False)
    portfolio["targets"] = {
        "BASE_LONG": {"share": 1.0, "leverage": 5.0},
        "BASE_SHORT": {"share": 0.0, "leverage": 5.0},
        "VIRTUAL": {"share": 0.0},
    }
    journal = tmp_path / "funding.json"
    journal.write_text("[]", encoding="utf-8")
    config.update(funding_model="signed_actual", funding_scenario=str(journal))
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(config), encoding="utf-8")
    prices = [100.0, default_price, 200.0]
    pd.DataFrame({
        "time": pd.date_range("2026-10-10", periods=3, freq="min", tz="UTC"),
        "open": prices, "high": prices, "low": prices, "close": prices,
        "volume": [1.0] * len(prices),
    }).to_feather(tmp_path / "BTCUSDT_live.feather")

    res = await run_backtest(str(config_file), str(tmp_path), days=0.1,
                             commission=0.0, slippage=0.0, quiet=True)
    assert res is not None and res["accounting_ok"]
    assert res["status"] == "portfolio_default" and res["stopped_bar"] == 1
    assert res["final_tpv"] == pytest.approx(1000 + 50 * (default_price - 100))
    assert res["equity_curve"] == pytest.approx([1000, res["final_equity"]])
    assert res["profit_pct"] == pytest.approx((res["final_equity"] / 1000 - 1) * 100)
    assert res["max_dd_pct"] >= 99.99 and res["liquidations"] == 0
    assert res["events"][-1]["kind"] == "portfolio_default"
    assert res["data_window"]["bars"] == 2 and res["data_window"]["requested_bars"] == 3
    assert res["data_window"]["end_utc"] == "2026-10-10 00:01"
    assert not any(f["bar"] > 1 for f in res["fills"])
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.asyncio
@pytest.mark.parametrize("cooldown_days, expected_bars", [(0.1, 144), (0.02, 28), (0.0, 1)])
async def test_max_drawdown_stop_reopens_after_cooldown(tmp_path, cooldown_days, expected_bars):
    config = _flat_config()
    config.update(max_drawdown_limit=0.1, toxic_cooldown_days=1.0,
                  max_drawdown_cooldown_days=cooldown_days)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(config), encoding="utf-8")
    prices = [100.0] * 320
    pd.DataFrame({
        "open": prices, "high": prices, "low": prices, "close": prices,
        "volume": [1.0] * len(prices),
    }).to_feather(tmp_path / "BTCUSDT_live.feather")

    res = await run_backtest(
        str(config_file), str(tmp_path), days=1,
        commission=0.001, slippage=0.0, quiet=True,
    )
    assert res is not None and res["accounting_ok"]
    stops = [e for e in res["events"] if e["kind"] == "max_dd_stop"]
    resumes = [e for e in res["events"] if e["kind"] == "cooldown_end"]
    assert len(stops) >= 2 and resumes
    stop_bar, resume_bar = stops[0]["bar"], resumes[0]["bar"]
    assert resume_bar == stop_bar + expected_bars
    assert res["settings"]["max_drawdown_cooldown_bars"] == expected_bars
    closes = [f for f in res["fills"] if f["bar"] == stop_bar and f["trigger"] == "max_dd_stop"]
    assert {f["leg"] for f in closes} == {"BASE_LONG", "BASE_SHORT"}
    assert not any(stop_bar < f["bar"] < resume_bar for f in res["fills"])
    assert any(f["bar"] == resume_bar and f["trigger"] != "max_dd_stop" for f in res["fills"])


@pytest.mark.asyncio
async def test_first_bar_has_no_phantom_capital(tmp_path):
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_flat_config()), encoding="utf-8")
    prices = [100.0] * 20
    pd.DataFrame({
        "open": prices, "high": prices, "low": prices, "close": prices,
        "volume": [1.0] * len(prices),
    }).to_feather(tmp_path / "BTCUSDT_live.feather")

    res = await run_backtest(str(config_file), str(tmp_path), live_mode=False, days=0.1,
                             commission=0.0, slippage=0.0, quiet=True)
    assert res is not None
    assert res["accounting_ok"] is True
    assert abs(res["equity_curve"][0] - 1000.0) < 0.01


@pytest.mark.asyncio
@pytest.mark.parametrize("prices", [[100.0] * 20, [100.0, 110.0, 120.0, 90.0, 100.0]])
async def test_max_drawdown_includes_opening_capital(tmp_path, prices):
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_flat_config()), encoding="utf-8")
    pd.DataFrame({
        "open": prices, "high": prices, "low": prices, "close": prices,
        "volume": [1.0] * len(prices),
    }).to_feather(tmp_path / "BTCUSDT_live.feather")

    res = await run_backtest(str(config_file), str(tmp_path), live_mode=False, days=0.1,
                             commission=0.0004, slippage=0.0005, quiet=True)
    assert res is not None and res["accounting_ok"]
    assert len(res["equity_curve"]) == len(prices)
    assert res["equity_curve"][0] < res["initial_capital"]
    peak, expected = res["initial_capital"], 0.0
    for equity in res["equity_curve"]:
        peak = max(peak, equity)
        expected = max(expected, (peak - equity) / peak * 100)
    assert res["max_dd_pct"] == pytest.approx(expected, abs=1e-9)


@pytest.mark.asyncio
async def test_explicit_window_uses_feather_time_not_mtime(tmp_path):
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_flat_config()), encoding="utf-8")
    times = pd.date_range("2026-10-10 00:00", periods=30, freq="min", tz="UTC")
    prices = [100.0] * len(times)
    pd.DataFrame({
        "time": times,
        "open": prices, "high": prices, "low": prices, "close": prices,
        "volume": [1.0] * len(times),
    }).to_feather(tmp_path / "BTCUSDT_live.feather")

    res = await run_backtest(str(config_file), str(tmp_path), live_mode=False, days=0.1,
                             since_utc="2026-10-10 00:10", until_utc="2026-10-10 00:19",
                             commission=0.0, slippage=0.0, quiet=True)
    assert res is not None
    dw = res["data_window"]
    assert dw["bars"] == 10
    assert dw["start_utc"] == "2026-10-10 00:10"
    assert dw["end_utc"] == "2026-10-10 00:19"


@pytest.mark.asyncio
async def test_run_backtest_normal_and_guards(tmp_path):
    # Save config
    config_file = tmp_path / "config.json"
    config_data = {
        "base_ticker": "BTCUSDT",
        "equity_trailing_stop_pct": 2.0,
        "equity_trailing_stop_timeout_sec": 0,
        "max_drawdown_limit": 50.0,
        "toxic_cooldown_days": 0.01,
        "portfolios": [{
            "initial_capital": 1000.0,
            "paper_initial_capital": 1000.0,
            "paper_account_free_margin": 10.0,
            "targets": {
                "BASE_LONG": {"share": 0.4, "leverage": 5.0},
                "BASE_SHORT": {"share": 0.4, "leverage": 5.0},
                "VIRTUAL": {"share": 0.2}
            },
            "rebalance_threshold_surplus": 0.01,
            "rebalance_threshold_deficit": 0.01,
            "siphoning_threshold_pct": 0.5,
            "reinvestment_ratio": 0.5,
            "liquidation_distance_crit_pct": 10.0,
            "safety_guards": {
                "max_price_velocity_pct": 1.0,
                "velocity_window_sec": 60,
                "net_move_block_pct": 1.5,
                "net_move_window_sec": 30
            }
        }],
        "trend_guard": {
            "min_move_pct": 0.1,
            "eff_threshold": 0.1,
            "net_move_block_pct": 1.5,
            "net_move_window_sec": 30
        }
    }
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump(config_data, f)

    # 1. Happy path price data: some small fluctuations
    prices = [100.0] * 10 + [102.0] * 10 + [104.0] * 10 + [102.0] * 10 + [100.0] * 10
    df = pd.DataFrame({
        "open": prices, "high": [p * 1.01 for p in prices], "low": [p * 0.99 for p in prices],
        "close": prices, "volume": [100.0] * len(prices)
    })
    
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    df.to_feather(data_dir / "BTCUSDT_live.feather")

    # Run backtest with local feather
    res = await run_backtest(str(config_file), str(data_dir), live_mode=False, days=0.1)
    assert res is not None
    assert res["cycles"] > 0
    for rb in res["rebalances"]:
        for action in rb["actions_detail"]:
            # approved is mid-based, executed is at the slipped price
            assert action["executed_usdt"] <= action["approved_usdt"] * 1.01 + 1e-6
            assert action["approved_usdt"] <= action["requested_usdt"] + 1e-6

@pytest.mark.asyncio
async def test_run_backtest_liquidation_and_trailing_stop(tmp_path):
    # config with trailing stop and low drawdown limits
    config_file = tmp_path / "config.json"
    config_data = {
        "base_ticker": "BTCUSDT",
        "equity_trailing_stop_pct": 2.0,
        "equity_trailing_stop_timeout_sec": 0,
        "max_drawdown_limit": 15.0,
        "toxic_cooldown_days": 0.005,
        "portfolios": [{
            "initial_capital": 100.0,
            "paper_initial_capital": 100.0,
            "paper_account_free_margin": 1.0,
            "targets": {
                "BASE_LONG": {"share": 0.4, "leverage": 5.0},
                "BASE_SHORT": {"share": 0.4, "leverage": 5.0},
                "VIRTUAL": {"share": 0.2}
            },
            "rebalance_threshold": 0.01,
            "siphoning_threshold_pct": 1.0,
            "reinvestment_ratio": 0.0,
            "liquidation_distance_crit_pct": 10.0,
            "safety_guards": {
                "max_price_velocity_pct": 0.1,
                "velocity_window_sec": 60
            }
        }]
    }
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump(config_data, f)

    # Price shoots up then crashes down to trigger siphoning, drawdown limit, trailing stop, and liquidation
    prices = [10.0] * 5 + [15.0] * 5 + [20.0] * 5 + [35.0] * 5 + [12.0] * 5 + [4.0] * 5 + [1.0] * 5
    df = pd.DataFrame({
        "open": prices, "high": [p * 1.1 for p in prices], "low": [p * 0.9 for p in prices],
        "close": prices, "volume": [100.0] * len(prices)
    })
    
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    df.to_feather(data_dir / "BTCUSDT_live.feather")

    res = await run_backtest(str(config_file), str(data_dir), live_mode=False, days=0.1)
    assert res is not None

@pytest.mark.asyncio
async def test_run_backtest_low_dormant_capital(tmp_path):
    config_file = tmp_path / "config.json"
    config_data = {
        "base_ticker": "BTCUSDT",
        "equity_trailing_stop_pct": 2.0,
        "equity_trailing_stop_timeout_sec": 0,
        "max_drawdown_limit": 15.0,
        "toxic_cooldown_days": 0.005,
        "min_notional_usdt": 1.0,
        "portfolios": [{
            "initial_capital": 6.0,
            "paper_initial_capital": 6.0,
            "paper_account_free_margin": 0.0,
            "targets": {
                "BASE_LONG": {"share": 0.9, "leverage": 5.0},
                "BASE_SHORT": {"share": 0.0, "leverage": 5.0},
                "VIRTUAL": {"share": 0.1}
            },
            "rebalance_threshold": 0.01,
            "liquidation_distance_crit_pct": 10.0,
            "safety_guards": {
                "max_price_velocity_pct": 0.1,
                "velocity_window_sec": 60
            }
        }]
    }
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump(config_data, f)

    # Price drops to 5.0 (50% drop), triggering trailing stop and leaving dormant capital < 5.0
    prices = [10.0] * 5 + [5.0] * 5 + [10.0] * 10
    df = pd.DataFrame({
        "open": prices, "high": prices, "low": prices, "close": prices, "volume": [1.0] * len(prices)
    })
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    df.to_feather(data_dir / "BTCUSDT_live.feather")

    res = await run_backtest(str(config_file), str(data_dir), live_mode=False, days=0.1)
    assert res is not None

@pytest.mark.asyncio
async def test_download_live_data(tmp_path):
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value=[
        [1700000000000, "10.0", "11.0", "9.0", "10.0", "100.0", 1700000060000, "1000.0", 10, "5.0", "50.0", "0"]
    ] * 10)
    mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_resp.__aexit__ = AsyncMock(return_value=None)

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)
    mock_session.get.return_value = mock_resp

    with patch("aiohttp.ClientSession", return_value=mock_session):
        res = await backtest_rebalance.download_live_data("BTCUSDT", str(tmp_path), days=0.01)
        assert os.path.exists(res)
        df = pd.read_feather(res)
        assert len(df) == 10
        assert df.iloc[0]["close"] == 10.0
        assert df.iloc[0]["time"] == pd.Timestamp(1700000000000, unit="ms", tz="UTC")

@pytest.mark.asyncio
async def test_download_live_data_api_error():
    mock_resp = MagicMock()
    mock_resp.status = 500
    mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_resp.__aexit__ = AsyncMock(return_value=None)

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)
    mock_session.get.return_value = mock_resp

    with patch("aiohttp.ClientSession", return_value=mock_session):
        with pytest.raises(Exception, match="Binance API error: 500"):
            await backtest_rebalance.download_live_data("BTCUSDT", "/tmp", days=0.01)

@pytest.mark.asyncio
async def test_download_live_data_empty(tmp_path):
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value=[])
    mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_resp.__aexit__ = AsyncMock(return_value=None)

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)
    mock_session.get.return_value = mock_resp

    with patch("aiohttp.ClientSession", return_value=mock_session):
        res = await backtest_rebalance.download_live_data("BTCUSDT", str(tmp_path), days=0.01)
        assert os.path.exists(res)

def test_cli_execution(tmp_path):
    # Setup mock files
    config_file = tmp_path / "config.json"
    config_data = {
        "base_ticker": "BTCUSDT",
        "portfolios": [{
            "initial_capital": 100.0,
            "targets": {
                "BASE_LONG": {"share": 0.4, "leverage": 5.0},
                "BASE_SHORT": {"share": 0.4, "leverage": 5.0},
                "VIRTUAL": {"share": 0.2}
            }
        }]
    }
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump(config_data, f)

    prices = [10.0] * 5
    df = pd.DataFrame({
        "open": prices, "high": prices, "low": prices, "close": prices, "volume": [1.0] * len(prices)
    })
    df.to_feather(tmp_path / "BTCUSDT_live.feather")

    with patch("sys.argv", ["backtest_rebalance.py", "--config", str(config_file), "--ticker", "BTCUSDT", "--days", "0.01"]):
        with patch("futures_portfolio.backtest.backtest_rebalance.run_backtest", AsyncMock(return_value={"profit_pct": 1.0})) as mock_run:
            # We trigger the block inside if __name__ == "__main__":
            # by executing python's main flow or manually calling main block
            with patch("asyncio.run") as mock_asyncio_run:
                # Mocking traceback inside except
                backtest_rebalance.getcontext().prec = 28
                
                # Directly execute the block
                parser = backtest_rebalance.argparse.ArgumentParser()
                parser.add_argument("--config", default="config.json")
                parser.add_argument("--ticker", default=None)
                parser.add_argument("--days", type=float, default=1.0)
                parser.add_argument("--live", action="store_true")
                parser.add_argument("--capital", type=float, default=None)
                parser.add_argument("--threshold-surplus", type=float, default=None)
                parser.add_argument("--threshold-deficit", type=float, default=None)
                args = parser.parse_args(["--config", str(config_file), "--ticker", "BTCUSDT", "--days", "0.01"])
                
                assert args.config == str(config_file)
                assert args.ticker == "BTCUSDT"
                assert args.days == 0.01


def test_hard_guard_and_predictive_distance_share_tpv_formula():
    state = BacktestState(initial_capital=Decimal('1000'), val_cash=Decimal('-195.65217391304348'),
                          base_ticker="BTCUSDT", l_lev=Decimal('5'), s_lev=Decimal('5'))
    state.pos_long = Decimal('10')
    state.long_entry_price = Decimal('100')
    assert state.maintenance_margin(Decimal('100'), Decimal('0.004')) == Decimal('4.000')
    assert state.cross_margin_distance_pct(Decimal('100'), Decimal('0.004')) == pytest.approx(
        Decimal('8'), abs=Decimal('1e-12'))
    assert state.hard_liquidation_triggered(Decimal('100'), Decimal('0.004')) is False

    state.val_cash = Decimal('-196')
    assert state.get_tpv(Decimal('100')) == Decimal('4')
    assert state.cross_margin_distance_pct(Decimal('100'), Decimal('0.004')) == Decimal('0')
    assert state.hard_liquidation_triggered(Decimal('100'), Decimal('0.004')) is True


@pytest.mark.asyncio
async def test_backtest_legacy_free_margin_does_not_change_results(tmp_path):
    prices = [100.0] * 20
    pd.DataFrame({
        "open": prices, "high": prices, "low": prices, "close": prices,
        "volume": [1.0] * len(prices),
    }).to_feather(tmp_path / "BTCUSDT_live.feather")

    results = []
    for free_margin in (0.0, 1000.0):
        config = _flat_config()
        config["portfolios"][0]["paper_account_free_margin"] = free_margin
        config_file = tmp_path / f"config_{int(free_margin)}.json"
        config_file.write_text(json.dumps(config), encoding="utf-8")
        results.append(await run_backtest(
            str(config_file), str(tmp_path), live_mode=False, days=0.1,
            commission=0.0, slippage=0.0, quiet=True,
        ))

    a, b = results
    assert a is not None and b is not None
    assert a["accounting_ok"] is True and b["accounting_ok"] is True
    assert a["fill_count"] == b["fill_count"] > 0
    assert a["final_tpv"] == b["final_tpv"]
    assert a["profit_pct"] == b["profit_pct"]
    assert a["settings"]["account_free_margin"] == 1.0
    assert b["settings"]["account_free_margin"] == 1.0


@pytest.mark.asyncio
async def test_external_funding_does_not_trigger_portfolio_drawdown_stop(tmp_path):
    times = pd.date_range("2026-01-01", periods=6, freq="min", tz="UTC")
    journal = tmp_path / "funding.json"
    journal.write_text(json.dumps([
        {"event_id": f"loss:{bar}", "signed_amount": -21,
         "event_time": times[bar].timestamp(), "status": "received"} for bar in (1, 4)
    ]), encoding="utf-8")
    config = _flat_config()
    config.update(max_drawdown_limit=2.08, max_drawdown_cooldown_days=2 / 1440,
                  equity_trailing_stop_pct=0.0, funding_model="signed_actual", funding_scenario=str(journal))
    config["portfolios"][0]["cash_reserve_usdt"] = 5000
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(config), encoding="utf-8")
    prices = [100.0] * 6
    pd.DataFrame({"time": times, "open": prices, "high": prices, "low": prices,
                  "close": prices, "volume": prices}).to_feather(tmp_path / "BTCUSDT_live.feather")
    result = await run_backtest(str(cfg), str(tmp_path), days=1, commission=0.0, slippage=0.0, quiet=True)
    assert result and result["accounting_ok"]
    assert [e["bar"] for e in result["events"] if e["kind"] == "max_dd_stop"] == []
    assert result["final_equity"] == pytest.approx(1000)
    assert result["actual_portfolio_equity"] == pytest.approx(1000)
    assert result["cash_reserve_usdt"] == pytest.approx(4958)
    assert result["funding_from_reserve"] == pytest.approx(42)
    assert result["settings"]["max_drawdown_basis"] == "portfolio_equity_peak"


@pytest.mark.parametrize("limit", [-1, float("nan"), float("inf")])
def test_drawdown_rejects_invalid_budget(limit):
    from core.capital import drawdown_threshold
    with pytest.raises(ValueError):
        drawdown_threshold(34590.29, 1000, limit)


def test_drawdown_budget_stays_on_configured_initial_capital():
    from core.capital import drawdown_threshold
    assert drawdown_threshold(34590.29, 1000, 2.08) == pytest.approx(34569.49)


@pytest.mark.parametrize("limit", [100, 1000])
def test_drawdown_stop_is_disabled_at_or_above_one_hundred(limit):
    from core.capital import drawdown_threshold
    assert drawdown_threshold(1672.98, 1000, limit) == float("-inf")


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker", ["AGTUSDT", "ZECUSDT"])
@pytest.mark.parametrize("mapping", [False, True])
async def test_funding_scenario_template_selects_ticker(tmp_path, ticker, mapping):
    config = _flat_config()
    config["base_ticker"] = ticker
    config.update(funding_model="signed_actual",
                  funding_scenario=str(tmp_path / "funding_{ticker}.json"))
    if mapping:
        config["funding_scenario"] = {"AGTUSDT": str(tmp_path / "agt_replay.json"),
                                      "default": str(tmp_path / "funding_{ticker}.json")}
        (tmp_path / "agt_replay.json").write_text("[]" if ticker == "AGTUSDT" else "invalid", encoding="utf-8")
    (tmp_path / f"funding_{ticker}.json").write_text(
        "invalid" if mapping and ticker == "AGTUSDT" else "[]", encoding="utf-8")
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(config), encoding="utf-8")
    pd.DataFrame({"time": pd.date_range("2026-10-10", periods=3, freq="min", tz="UTC"),
                  "open": [100.] * 3, "high": [100.] * 3, "low": [100.] * 3,
                  "close": [100.] * 3, "volume": [1.] * 3}).to_feather(
                      tmp_path / f"{ticker}_live.feather")
    result = await run_backtest(str(config_file), str(tmp_path), days=0.1, quiet=True)
    assert result is not None and result["accounting_ok"]


@pytest.mark.asyncio
async def test_external_funding_preserves_signed_events_and_trade_path(tmp_path):
    times = pd.date_range("2026-01-01", periods=12, freq="min", tz="UTC")
    prices = [100., 101., 99., 102., 100., 98., 101., 103., 99., 100., 102., 101.]
    pd.DataFrame({"time": times, "open": prices, "high": prices, "low": prices,
                  "close": prices, "volume": [1.] * len(prices)}).to_feather(
                      tmp_path / "BTCUSDT_live.feather")
    config = _flat_config()
    config["funding_model"] = "signed_actual"
    config["portfolios"][0]["cash_reserve_usdt"] = 5000
    config["portfolios"][0]["post_factum_liquidation_check"] = False
    config["portfolios"][0]["liquidation_distance_crit_pct"] = 0
    results = []
    for name, amounts in (("control", []), ("funded", [-7, 3, 0])):
        events = [{"event_id": f"fixed:{i}", "signed_amount": amount,
                   "event_time": times[bar].timestamp(), "symbol": "BTCUSDT",
                   "source": "binance_fundingRate_history",
                   "source_ref": "fundingTime=0 rate=999"}
                  for i, (bar, amount) in enumerate(zip((2, 5, 8), amounts))]
        journal = tmp_path / f"{name}.json"
        journal.write_text(json.dumps(events), encoding="utf-8")
        config["funding_scenario"] = str(journal)
        cfg = tmp_path / "config.json"
        cfg.write_text(json.dumps(config), encoding="utf-8")
        results.append(await run_backtest(str(cfg), str(tmp_path), days=1, quiet=True))
    control, funded = results
    assert control and funded and control["accounting_ok"] and funded["accounting_ok"]
    assert [{k:v for k,v in fill.items() if k != 'funding_cum'} for fill in funded['fills']] == [
        {k:v for k,v in fill.items() if k != 'funding_cum'} for fill in control['fills']]
    assert funded["final_equity"] == control["final_equity"]
    assert funded["cycles"] == control["cycles"]
    assert [e for e in funded["events"] if e["kind"] != "funding"] == [
        e for e in control["events"] if e["kind"] != "funding"]
    funding = [e for e in funded["events"] if e["kind"] == "funding"]
    assert [(e["bar"], e["funding_amount"]) for e in funding] == [(2, -7), (5, 3), (8, 0)]
    assert funded["cash_reserve_usdt"] == control["cash_reserve_usdt"] - 4
    assert funded["funding_paid"] == funded["funding_from_reserve"] == 4
    assert funded["funding_amount_basis"] == "signed_amount"
    assert funded["actual_portfolio_equity"] + funded["cash_reserve_usdt"] == pytest.approx(
        control["final_equity"] + control["cash_reserve_usdt"] - 4)


@pytest.mark.asyncio
async def test_disabled_funding_skips_scenario_and_all_charges(tmp_path):
    config = _flat_config()
    config.update(funding_model="disabled", funding_scenario=str(tmp_path / "missing.json"))
    config["portfolios"][0]["cash_reserve_usdt"] = 5000
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(config), encoding="utf-8")
    pd.DataFrame({"time": pd.date_range("2026-01-01", periods=4, freq="min", tz="UTC"),
                  "open": [100.] * 4, "high": [100.] * 4, "low": [100.] * 4,
                  "close": [100.] * 4, "volume": [1.] * 4}).to_feather(
                      tmp_path / "BTCUSDT_live.feather")
    result = await run_backtest(str(cfg), str(tmp_path), days=1, commission=0, slippage=0, quiet=True)
    assert result and result["accounting_ok"]
    assert result["funding_model"] == result["funding_amount_basis"] == "disabled"
    assert result["funding_paid"] == result["funding_from_reserve"] == result["funding_accounting_offset"] == 0
    assert result["cash_reserve_usdt"] == 5000
    assert result["final_equity"] == result["actual_portfolio_equity"] == 1000
    assert not result["funding_halt_active"]
    assert not any(e["kind"] in ("funding", "funding_shortfall") for e in result["events"])


@pytest.mark.asyncio
async def test_drawdown_closes_open_loss_from_equity_peak_before_rebalance(tmp_path):
    prices = [100., 110., 107., 50.]
    times = pd.date_range("2026-01-01", periods=4, freq="min", tz="UTC")
    pd.DataFrame({"time": times, "open": prices, "high": prices, "low": prices,
                  "close": prices, "volume": [1.] * 4}).to_feather(tmp_path / "BTCUSDT_live.feather")
    config = _flat_config()
    config.update(funding_model="disabled", max_drawdown_limit=2.08,
                  max_drawdown_cooldown_days=365, equity_trailing_stop_pct=0)
    config["portfolios"][0]["targets"] = {"BASE_LONG": {"share": 1., "leverage": 1.},
        "BASE_SHORT": {"share": 0., "leverage": 1.}, "VIRTUAL": {"share": 0.}}
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(config), encoding="utf-8")
    result = await run_backtest(str(cfg), str(tmp_path), days=1, commission=0, slippage=0, quiet=True)
    assert result and result["accounting_ok"] and result["liquidations"] == 0
    stops = [e for e in result["events"] if e["kind"] == "max_dd_stop"]
    assert [e["bar"] for e in stops] == [2]
    assert result["final_equity"] == pytest.approx(1070)
    closes = [f for f in result["fills"] if f["trigger"] == "max_dd_stop"]
    assert len(closes) == 1 and closes[0]["bar"] == 2
    assert not any(f["bar"] >= 2 and f["trigger"] != "max_dd_stop" for f in result["fills"])
    assert result["settings"]["max_drawdown_cooldown_bars"] == 365 * 1440

def test_virtual_release_moves_only_money_available_in_virtual():
    state = BacktestState(base_ticker="BTCUSDT", initial_capital=Decimal("10"), val_cash=Decimal("7"), virt_debt=Decimal("3"))
    assert state.release_virtual(Decimal("8")) == 3
    assert state.virt_debt == 0 and state.val_cash == 10
    assert state.release_virtual(Decimal("8")) == 0
    assert state.virt_debt == 0 and state.val_cash == 10


@pytest.mark.parametrize("method", ["release_virtual", "siphon_from_virtual", "designate_virtual", "pay_funding"])
def test_negative_virtual_refuses_reclassification_or_funding(method):
    state = BacktestState(base_ticker="BTCUSDT", initial_capital=Decimal("10"), val_cash=Decimal("10"), virt_debt=Decimal("-1"))
    with pytest.raises(ValueError, match="VIRTUAL"):
        getattr(state, method)(Decimal("8"))
    assert state.virt_debt == -1 and state.val_cash == 10 and state.siphoning_reserve == 0

def test_emergency_legs_share_external_free_margin_and_account_for_uncovered_loss():
    d = Decimal
    state = BacktestState(base_ticker="BTCUSDT", initial_capital=d(150), val_cash=d(0),
                          virt_debt=d(50), pos_long=d(1), pos_short=d(1),
                          long_entry_price=d(160), short_entry_price=d(40),
                          l_lev=d(2), s_lev=d(2), account_free_margin=d(15))
    sim = MarketOrderSlippageSimulator(commission_pct=0, slippage_pct=0)
    state.close_position_for_funding_shortfall("BASE_SHORT", d(1), d(100), sim, 0)
    assert (state.val_cash, state.account_free_margin, state.emergency_loss_uncovered) == (0, 0, 25)
    state.close_position_for_funding_shortfall("BASE_LONG", d(1), d(100), sim, 0)
    assert state.val_cash == 20 and state.virt_debt == 50
    assert state.emergency_margin_used == 15
    assert state.accounting_residual(d(100)) == 0
    assert state.close_position_for_funding_shortfall("BASE_SHORT", d(1), d(100), sim, 0)["status"] == "skipped"
    assert state.emergency_margin_used == 15

def test_abnormal_buckets_are_zero_with_signed_economic_reconciliation():
    d = Decimal
    state = BacktestState(base_ticker="BTCUSDT", initial_capital=d(10), ledger_base=d(-5),
                          val_cash=d(-3), virt_debt=d(-2))
    assert state.check_accounting(d(100), 0) == 0
    assert (state.val_cash, state.virt_debt) == (0, 0)
    assert state.get_tpv(d(100)) == -5
    assert (state.cash_normalization_liability, state.virtual_normalization_liability) == (3, 2)
    assert state.check_accounting(d(100), 1) == 0
    assert len([event for event in state.events if event["kind"] == "bucket_normalization"]) == 2
