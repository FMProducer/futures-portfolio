from decimal import Decimal
import json

import pandas as pd
import pytest

from backtest.backtest_rebalance import run_backtest
from core.calculator import PortfolioCalculator
from core.share_trail import fresh_state


@pytest.mark.parametrize("short_qty, real_equity, virtual", [(1465828.945, 17670.671882, 237.79), (0, -500, 500)])
@pytest.mark.parametrize("ignore_limits", [False, True])
def test_nonpositive_tpv_cannot_flip_allocation_orders(short_qty, real_equity, virtual, ignore_limits):
    targets = {"BASE_LONG": {"share": .25, "leverage": 3},
               "BASE_SHORT": {"share": .25, "leverage": 3}, "VIRTUAL": {"share": .50, "leverage": 1}}
    calc = PortfolioCalculator({"AKEUSDT_SHORT": short_qty}, .045132, real_equity, 0,
                               virt_debt=virtual, short_entry_price=.03024380927651258,
                               base_ticker="AKEUSDT", targets=targets)
    trail = fresh_state()
    trail["BASE_SHORT"]["peak"] = "4"
    result = calc.calculate_rebalance(targets, .04, .04, calc.tpv, ignore_limits=ignore_limits,
                                      fuse_enabled=False, share_trail=trail, trail_distance=.058)
    assert result["actions"] == []
    assert trail["BASE_SHORT"]["peak"] == "4"
    assert result["tpv"] == float(calc.tpv)


@pytest.mark.asyncio
async def test_backtest_virtual_release_funds_same_bar_from_zero_opening_cash(tmp_path, monkeypatch):
    prices = [100.0] * 30
    pd.DataFrame({key: prices for key in ("open", "high", "low", "close", "volume")}).to_feather(
        tmp_path / "BTCUSDT_live.feather")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"funding_model": "disabled", "portfolios": [{
        "initial_capital": 1000, "targets": {"BASE_LONG": {"share": .25, "leverage": 3},
        "BASE_SHORT": {"share": .25, "leverage": 3}, "VIRTUAL": {"share": .50, "leverage": 1}},
    }]}), encoding="utf-8")
    original = PortfolioCalculator.calculate_rebalance
    requests = [
        {"key": "VIRTUAL", "diff_usdt": -100, "is_reduction": True, "leverage": 1},
        {"key": "BASE_SHORT", "diff_usdt": 90, "is_reduction": False, "leverage": 3},
    ]

    def rebalance(calc, *args, **kwargs):
        result = original(calc, *args, **kwargs)
        if not calc.initial_build:
            result["actions"] = [dict(action) for action in requests]
        return result

    monkeypatch.setattr(PortfolioCalculator, "calculate_rebalance", rebalance)
    result = await run_backtest(str(config), str(tmp_path), days=1, quiet=True)
    assert result is not None and result["accounting_ok"]
    release = next(fill for fill in result["fills"] if fill["side"] == "RELEASE")
    added = next(fill for fill in result["fills"] if fill["leg"] == "BASE_SHORT" and not fill["initial_build"])
    assert result["initial_formation"]["cash"] == 0
    assert added["bar"] == release["bar"]
    assert result["fills"].index(release) < result["fills"].index(added)
    assert added["qty"] * added["price"] / 3 + added["commission"] <= 100


@pytest.mark.asyncio
async def test_zero_net_move_threshold_disables_guard(tmp_path):
    prices = [100.0 + i * 0.5 for i in range(45)]
    pd.DataFrame({k: prices for k in ("open", "high", "low", "close", "volume")}).to_feather(
        tmp_path / "BTCUSDT_live.feather"
    )
    config = {
        "max_drawdown_limit": 200,
        "portfolios": [{
            "initial_capital": 1000,
            "cash_reserve_usdt": 5000,
            "targets": {"BASE_LONG": {"share": 0.25, "leverage": 3},
                        "BASE_SHORT": {"share": 0.25, "leverage": 3},
                        "VIRTUAL": {"share": 0.50, "leverage": 1}},
            "rebalance_threshold_surplus": 0.001,
            "rebalance_threshold_deficit": 0.001,
            "safety_guards": {"trend_lookback_bars": 2, "trend_eff_threshold": 2,
                              "net_move_window_sec": 60, "max_price_velocity_pct": 100},
        }],
    }
    path = tmp_path / "config.json"
    counts = {}
    for threshold in (0, 0.01):
        config["portfolios"][0]["safety_guards"]["net_move_block_pct"] = threshold
        path.write_text(json.dumps(config), encoding="utf-8")
        result = await run_backtest(str(path), str(tmp_path), days=1, quiet=True)
        assert result is not None and result["accounting_ok"]
        counts[threshold] = result["trend_guard_blocks"]
    assert counts[0] == 0
    assert counts[0.01] > 0


@pytest.mark.parametrize("price", [80, 100, 120])
def test_virtual_surplus_bypasses_asset_fuse(price):
    targets = {
        "BASE_LONG": {"share": 0.35, "leverage": 1},
        "BASE_SHORT": {"share": 0.35, "leverage": 1},
        "VIRTUAL": {"share": 0.30, "leverage": 1},
    }
    calc = PortfolioCalculator(
        positions={}, spot_price=price, real_equity=500, virt_qty=0,
        virt_debt=500, long_entry_price=200, last_rebalance_price=150,
        targets=targets,
    )
    result = calc.calculate_rebalance(targets, 0.02, 0.04, calc.tpv)
    action = next(a for a in result["actions"] if a["key"] == "VIRTUAL")
    assert action["is_reduction"]
    assert action["diff_usdt"] == pytest.approx(-200)


@pytest.mark.parametrize("leg", ["LONG", "SHORT"])
@pytest.mark.parametrize("cash", [100, 500])
def test_futures_and_virtual_deficit_requests_reach_execution(leg, cash):
    targets = {
        "BASE_LONG": {"share": 0.35, "leverage": 1},
        "BASE_SHORT": {"share": 0.35, "leverage": 1},
        "VIRTUAL": {"share": 0.30, "leverage": 1},
    }
    calc = PortfolioCalculator(
        positions={"BTCUSDT_LONG": 1 if leg == "LONG" else 7,
                   "BTCUSDT_SHORT": 1 if leg == "SHORT" else 7},
        spot_price=100, real_equity=800 + cash, virt_qty=0, virt_debt=100,
        long_entry_price=100, short_entry_price=100,
        last_rebalance_price=150, targets=targets, profit_budget=cash,
    )
    actions = calc.calculate_rebalance(targets, 0.02, 0.04, calc.tpv)["actions"]
    assert not any(a["is_reduction"] for a in actions)
    assert actions[0]["key"] == f"BASE_{leg}"
    required = Decimal("0.35") * calc.tpv - 100
    assert actions[0]["requested_usdt"] == pytest.approx(float(required))
    assert actions[1]["key"] == "VIRTUAL"
    assert actions[1]["requested_usdt"] == pytest.approx(float(Decimal(".30") * calc.tpv - 100))


@pytest.mark.asyncio
async def test_backtest_uses_configured_trend_window(tmp_path):
    prices = [100.0] * 10 + [100 + i * 0.5 for i in range(1, 36)]
    pd.DataFrame({k: prices for k in ("open", "high", "low", "close", "volume")}).to_feather(
        tmp_path / "BTCUSDT_live.feather"
    )
    config = {
        "portfolios": [{
            "initial_capital": 1000,
            "cash_reserve_usdt": 5000,
            "targets": {
                "BASE_LONG": {"share": 0.35, "leverage": 7},
                "BASE_SHORT": {"share": 0.35, "leverage": 7},
                "VIRTUAL": {"share": 0.30, "leverage": 1},
            },
            "rebalance_threshold_surplus": 0.001,
            "rebalance_threshold_deficit": 0.001,
            "safety_guards": {
                "trend_min_move_pct": 0.1,
                "trend_eff_threshold": 0.55,
                "net_move_block_pct": 100,
                "max_price_velocity_pct": 100,
            },
        }],
    }
    path = tmp_path / "config.json"
    guards = config["portfolios"][0]["safety_guards"]
    results = {}
    for window in (None, 30, 10):
        if window is not None:
            guards["trend_lookback_bars"] = window
        path.write_text(json.dumps(config), encoding="utf-8")
        results[window] = await run_backtest(str(path), str(tmp_path), days=1)
        assert results[window] is not None
    assert results[None]["equity_curve"] == results[30]["equity_curve"]
    blocks = lambda result: [e["bar"] for e in result["events"] if e["kind"] == "trend_guard_block"]
    assert blocks(results[30])
    assert blocks(results[10]) != blocks(results[30])
    for window in (0, -1):
        guards["trend_lookback_bars"] = window
        path.write_text(json.dumps(config), encoding="utf-8")
        assert await run_backtest(str(path), str(tmp_path), days=1) is None
