from decimal import Decimal as D

import pytest

from core.executor import PortfolioExecutor
from scripts.verify_real_runtime_parity import Exchange

SYMBOL = "BTWUSDT"
TARGETS = {"BASE_LONG": {"leverage": 3}, "BASE_SHORT": {"leverage": 3}}
CONFIG = {"targets": TARGETS, "min_notional_usdt": 5}

def make_exchange():
    return Exchange(SYMBOL, [100], [0], [0], 1000, 5000, TARGETS)

def pos(leg, diff=100):
    return {"type": "ORDER", "key": "BASE_" + leg, "symbol": SYMBOL + "_" + leg,
            "base_symbol": SYMBOL, "position_side": leg, "diff_usdt": diff,
            "is_reduction": False, "leverage": 3}

def empty_wallet():
    return {"balance": 1000, "positions": {SYMBOL + "_LONG": 0, SYMBOL + "_SHORT": 0}}

@pytest.mark.asyncio
async def test_fixed_price_offline_short_sizes_against_ceiling_and_fees():
    exchange = make_exchange()
    result, = await PortfolioExecutor(exchange).execute_actions(
        [pos("SHORT")], 100, False, CONFIG, {SYMBOL: .001},
        empty_wallet(), cash_budget=D("20"))
    assert result["status"] == "SUCCESS"
    assert result["financials_confirmed"] is True
    assert exchange.positions["SHORT"][0] == D(".599")
    assert D(str(result["qty"])) * D(str(result["price"])) / 3 + D(str(result["commission"])) <= 20

@pytest.mark.asyncio
@pytest.mark.parametrize("floor,cap", [("99.9", "99.94"), ("100", "100.1")])
async def test_short_execution_outside_interval_has_no_fill(floor, cap):
    ex = make_exchange()
    result = await ex.place_price_and_fee_bounded_short_ioc(
        SYMBOL, D(1), D(floor), D(cap), "budget", D(".0004"))
    assert result["status"] == "EXPIRED"
    assert not ex.fills

@pytest.mark.asyncio
@pytest.mark.parametrize("cap", ["NaN", "0", "99.9"])
async def test_invalid_initial_short_cap_also_blocks_long(monkeypatch, cap):
    async def invalid(self, symbol): return D(cap)
    monkeypatch.setattr(Exchange, "short_ioc_price_cap", invalid)
    ex = make_exchange()
    result = await PortfolioExecutor(ex).execute_actions(
        [pos("LONG"), pos("SHORT")], 100, False, CONFIG, {SYMBOL: .001},
        empty_wallet(), cash_budget=D("200"), initial_build=True)
    assert [r["status"] for r in result] == ["SKIPPED", "SKIPPED"]
    assert not ex.fills


@pytest.mark.asyncio
@pytest.mark.parametrize("paper", [True, False])
async def test_subresolution_cash_does_not_complete_a_virtual_rebalance(paper):
    ex = make_exchange()
    act = {"type": "VIRTUAL_ORDER", "key": "VIRTUAL", "diff_usdt": 50, "is_reduction": False}
    ex2 = PortfolioExecutor(ex)
    result, = await ex2.execute_actions([act], 100, paper, CONFIG, {SYMBOL: .001},
                                      empty_wallet(), cash_budget=D("1.230302936666e-13"))
    assert result == {"status": "SKIPPED", "message": "VIRTUAL designation below accounting resolution"}
    result, = await ex2.execute_actions([act], 100, paper, CONFIG, {SYMBOL: .001},
                                      empty_wallet(), cash_budget=D(".0000006"))
    assert result["status"] == "SUCCESS"
    assert D(str(result["diff_usdt"])) == D(".00000059")

def test_virtual_designation_never_uses_last_cash_atom_or_hides_negative_cash():
    from core.capital import funded_virtual_designation
    assert funded_virtual_designation(D("30"), D("10")) == D("9.99999999")
    assert funded_virtual_designation(D("3"), D("10")) == D("3")
    assert funded_virtual_designation(D("3"), D("-.01")) == 0
