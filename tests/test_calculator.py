import pytest
from decimal import Decimal
from futures_portfolio.core.calculator import PortfolioCalculator

@pytest.fixture
def targets():
    return {
        "BASE_LONG": {"share": 0.4, "leverage": 5.0},
        "BASE_SHORT": {"share": 0.4, "leverage": 5.0},
        "VIRTUAL": {"share": 0.2, "leverage": 1.0}
    }

@pytest.fixture
def sample_params(targets):
    return {
        "positions": {"BTCUSDT_LONG": 0.5, "BTCUSDT_SHORT": 0.0},
        "spot_price": 60000.0,
        "real_equity": 10000.0,
        "virt_qty": 0.0,  # virt_qty unused in new model (V = pure cash)
        "virt_debt": 2000.0,  # V = fixed USDT value
        "long_entry_price": 60000.0,
        "short_entry_price": 0.0,
        "base_ticker": "BTCUSDT",
        "siphoning_reserve": 0.0,
        "targets": targets
    }

def test_calculator_initialization(sample_params):
    calc = PortfolioCalculator(**sample_params)
    # [NEW MODEL] V = virt_debt (fixed USDT).
    # TPV = real_equity + mtm_l + mtm_s + virt_value = 10000 + 0 + 0 + 2000 = 12000.
    assert float(calc.tpv) == pytest.approx(12000.0)
    assert float(calc.total_tpv) == pytest.approx(12000.0)

    # Notional Long = 0.5 * 60000 = 30000
    # Val Long = Margin (30000/5=6000) + PnL (0) = 6000
    # Share Long = 6000 / 12000 = 50%
    assert float(calc.share_long_pct) == 50.0
    assert float(calc.share_short_pct) == 0.0
    # V = 2000 / 12000 = 16.67%
    assert float(calc.share_virt_pct) == pytest.approx(16.67, abs=0.1)

def test_bias_uses_marked_nav_and_each_legs_target(sample_params, targets):
    sample_params.update(positions={"BTCUSDT_LONG": 2, "BTCUSDT_SHORT": 1},
                         spot_price=8, long_entry_price=10, short_entry_price=10,
                         virt_debt=0, real_equity=12)
    calc = PortfolioCalculator(**sample_params)
    assert (calc.val_long, calc.val_short, calc.tpv) == (0, 4, 10)
    assert calc.nav_bias_side(targets, .1) == "BASE_SHORT"
    assert calc.nav_bias_side(targets, .4) is None
    targets["BASE_SHORT"]["share"] = .9
    targets["BASE_LONG"]["share"] = .1
    assert calc.nav_bias_side(targets, .1) == "BASE_LONG"


def test_rounding_preserves_zero_cash(sample_params):
    sample_params.update(positions={"BTCUSDT_LONG": 1, "BTCUSDT_SHORT": 1},
                         spot_price=5, long_entry_price=5, short_entry_price=5,
                         real_equity=2, virt_debt=4)
    calc = PortfolioCalculator(**sample_params)
    assert calc.val_cash == calc.share_cash_pct == 0
    assert calc.share_long_pct + calc.share_short_pct + calc.share_virt_pct == 100


def test_negative_cash_preserves_equity_but_provides_no_funds(sample_params, targets):
    sample_params["real_equity"] = 5000
    calc = PortfolioCalculator(**sample_params)
    result = calc.calculate_rebalance(targets, 0.04, 0.04, calc.tpv)

    assert result["signed_cash"] == -1000
    assert result["val_cash"] == 0
    assert result["available_funds"] == 0
    assert result["total_tpv"] == 7000


def test_calculate_deviations(sample_params, targets):
    calc = PortfolioCalculator(**sample_params, profit_budget=5000)
    threshold = 0.05
    # Isolate sizing from the profitability gate at an unchanged entry price.
    res = calc.calculate_deviations(targets, threshold_surplus=threshold, threshold_deficit=threshold, current_equity=calc.tpv, fuse_enabled=False)
    actions = res["actions"]

    # [NEW MODEL] Shares: L:50%, S:0%, V:16.7% (V = virt_debt=2000, fixed USDT).
    # Targets: L:40%, S:40%, V:20%.
    # Deviations: L: +10% (BREACH), S: -40% (BREACH), V: -3.3% (NO BREACH)
    # Threshold is 5%.
    assert len(actions) == 2
    
    long_action = next(a for a in actions if a["symbol"] == "BTCUSDT_LONG")
    # Current Share L = 50%. Target Share L = 40%. Diff Share = 10%.
    # Diff USDT = -0.1 * 12000 * 5 = -6000.
    assert long_action["diff_usdt"] == pytest.approx(-6000.0)
    
    short_action = next(a for a in actions if a["symbol"] == "BTCUSDT_SHORT")
    # The executor approves the request using the balance after reductions.
    assert short_action["diff_usdt"] == pytest.approx(24000.0)
    assert res["available_funds"] == 4000
    
    # Virtual should not be here since 3.3% < 5%
    assert not any(a["symbol"] == "VIRTUAL" for a in actions)

def test_siphoning_reserve_impact(sample_params):
    params = sample_params.copy()
    params["siphoning_reserve"] = 1000.0
    calc = PortfolioCalculator(**params)
    # TPV = real_equity + mtm + virt_value = 10000 + 0 + 2000 = 12000
    # total_tpv = TPV + siphoning_reserve = 13000
    assert float(calc.total_tpv) == pytest.approx(13000.0)
    assert float(calc.tpv) == pytest.approx(12000.0)

def test_price_change_impact(sample_params):
    params = sample_params.copy()
    params["spot_price"] = 66000.0
    # l_qty = 0.5, long_entry_price = 60000.0. mtm_pnl_l = 0.5 * (66000 - 60000) = 3000.
    # real_equity = 10000 (fixed, not price-linked).
    # V = virt_debt = 2000 (fixed USDT, no revaluation by price).
    # TPV = 10000 (real_equity) + 3000 (mtm) + 2000 (virt_value) = 15000.
    calc = PortfolioCalculator(**params)
    assert float(calc.tpv) == pytest.approx(15000.0)
    # val_long = margin + mtm = (0.5 * 60000 / 5) + 3000 = 6000 + 3000 = 9000
    # Share Long = 9000 / 15000 * 100 = 60%
    assert float(calc.share_long_pct) == pytest.approx(60.0, abs=0.1)

def test_negative_tpv_protection():
    calc = PortfolioCalculator(
        positions={},
        spot_price=60000.0,
        real_equity=-1000.0,
        virt_qty=0.01 # 600 USDT
    )
    # Negative equity must remain visible; virt_qty alone is not a USDT allocation.
    assert float(calc.tpv) == -1000.0
    assert calc.val_cash == 0
    assert float(calc.raw_cash) == -1000.0

def test_ignore_limits_deviation(sample_params, targets):
    params = sample_params.copy()
    params["real_equity"] = 100000.0
    params["virt_qty"] = 0.0
    params["positions"] = {"BTCUSDT_LONG": 10.0}
    # val_long = (10 * 60000 / 5) = 120000.
    # TPV = real_equity + virt_value = 100000 + 2000 = 102000.
    # val_long = (10 * 60000 / 5) = 120000.
    # share_long = 120000 / 102000 = 1.1765.
    # diff_share = 1.1765 - 0.4 = 0.7765.
    # diff_usdt = -0.7765 * 102000 * 5 = -396030 ≈ -396000.
    calc = PortfolioCalculator(**params)
    res = calc.calculate_deviations(targets, threshold_surplus=0.01, threshold_deficit=0.01, current_equity=calc.tpv, ignore_limits=True)
    actions = res["actions"]
    long_action = next(a for a in actions if a["symbol"] == "BTCUSDT_LONG")
    assert long_action["diff_usdt"] == pytest.approx(-396000.0, abs=5000)

def test_limits_deviation(sample_params, targets):
    params = sample_params.copy()
    params["real_equity"] = 100000.0
    params["virt_qty"] = 0.0
    params["positions"] = {"BTCUSDT_LONG": 10.0}
    # TPV = 100000 + 2000 (virt_debt) = 102000
    # val_long = 10 * 60000 / 5 = 120000
    # share_long = 120000 / 102000 = 1.1765
    # diff_share = 1.1765 - 0.4 = 0.7765
    # diff_usdt = -0.7765 * 102000 * 5 = -396030 ≈ -396000
    calc = PortfolioCalculator(**params)
    res = calc.calculate_rebalance(targets, threshold_surplus=0.01, threshold_deficit=0.01, current_equity=calc.tpv, ignore_limits=False, fuse_enabled=False)
    actions = res["actions"]
    long_action = next(a for a in actions if a["symbol"] == "BTCUSDT_LONG")
    assert long_action["diff_usdt"] == pytest.approx(-396000.0, abs=5000)

def test_anti_churn_fuse(targets):
    # last_reb = 60000. Target share LONG = 40%.
    # Current share LONG = 50%. (surplus)
    # Price must be >= last_reb * (1 + threshold) to allow sell.
    params = {
        "positions": {"BTCUSDT_LONG": 0.5, "BTCUSDT_SHORT": 0.0},
        "spot_price": 60300.0, # 0.5% increase
        "last_rebalance_price": 60000.0,
        "real_equity": 10000.0,
        "virt_qty": 0.0,
        "long_entry_price": 60000.0,
        "targets": targets,
        "min_notional": 6.0
    }
    # TPV = 10000 + 0.5*(60300-60000) = 10150.
    # val_long = (0.5*60000/5) + 150 = 6150.
    # share_long = 6150 / 10150 = 60.59%
    # threshold_surplus = 0.01 (1%)
    # limit_price = 60000 * 1.01 = 60600.
    # spot_price 60300 < 60600 -> Surplus action should be BLOCKED.
    calc = PortfolioCalculator(**params)
    res = calc.calculate_rebalance(targets, threshold_surplus=0.01, threshold_deficit=0.01, current_equity=calc.tpv)
    assert not any(a["symbol"] == "BTCUSDT_LONG" for a in res["actions"])
    
    # Now price at 60700 (> 60600)
    params["spot_price"] = 60700.0
    calc = PortfolioCalculator(**params)
    res = calc.calculate_rebalance(targets, threshold_surplus=0.01, threshold_deficit=0.01, current_equity=calc.tpv)
    assert any(a["symbol"] == "BTCUSDT_LONG" for a in res["actions"])

def test_pnl_protection_mode(targets):
    # allow_surplus_sell=False
    params = {
        "positions": {"BTCUSDT_LONG": 0.5, "BTCUSDT_SHORT": 0.0},
        "spot_price": 60000.0,
        "real_equity": 5000.0, # Low equity, total PnL < 0
        "initial_capital": 10000.0,
        "virt_qty": 0.0,
        "long_entry_price": 60000.0,
        "targets": targets,
        "min_notional": 6.0
    }
    calc = PortfolioCalculator(**params)
    # share_long = 6000 / 5000 = 120%. target=40%. surplus=80%.
    res = calc.calculate_rebalance(targets, threshold_surplus=0.01, threshold_deficit=0.01, current_equity=calc.tpv, allow_surplus_sell=False)
    assert not any(a["is_reduction"] for a in res["actions"])

def test_force_block_net_move_guard(targets):
    params = {
        "positions": {"BTCUSDT_LONG": 0.5, "BTCUSDT_SHORT": 0.0},
        "spot_price": 60000.0,
        "real_equity": 10000.0,
        "virt_qty": 0.0,
        "targets": targets
    }
    calc = PortfolioCalculator(**params)
    res = calc.calculate_rebalance(targets, threshold_surplus=0.01, threshold_deficit=0.01, current_equity=calc.tpv, force_block=True)
    assert len(res["actions"]) == 0

def test_edge_cases(targets):
    # entry_price=0
    calc = PortfolioCalculator(
        positions={"BTCUSDT_LONG": 1.0},
        spot_price=50000.0,
        real_equity=10000.0,
        virt_qty=0.0,
        long_entry_price=0.0,
        targets=targets
    )
    # val_long = ((l_qty * Decimal(str(long_entry_price)) / l_lev) + mtm_pnl_l)
    # If long_entry_price is 0, (1.0 * 0 / 5) + (1.0 * (50000 - 0)) = 50000.
    assert float(calc.val_long) == 50000.0
    
    # initial TPV=0
    calc = PortfolioCalculator(positions={}, spot_price=50000.0, real_equity=0.0, virt_qty=0.0, initial_capital=0.0)
    assert calc.tpv == 0
    assert all(share is None for share in (
        calc.share_long_pct, calc.share_short_pct, calc.share_virt_pct, calc.share_cash_pct))

def test_virt_pnl_paths(targets):
    # [NEW MODEL] VIRTUAL = чистый USDT-кэш. PnL всегда 0 (нет price-linked revaluation).
    calc = PortfolioCalculator(
        positions={}, spot_price=50000.0, real_equity=10000.0, virt_qty=0.1,
        virt_entry_price=40000.0, targets=targets
    )
    assert float(calc.pnl_v) == pytest.approx(0.0)  # V is pure cash, no MTM

    calc = PortfolioCalculator(
        positions={}, spot_price=50000.0, real_equity=10000.0, virt_qty=0.1,
        virt_entry_price=0.0, virt_debt=4500.0, targets=targets
    )
    assert float(calc.pnl_v) == pytest.approx(0.0)  # V is pure cash, no MTM
