import json
from decimal import Decimal

import pandas as pd
import pytest

from backtest.backtest_rebalance import BacktestState, run_backtest


@pytest.mark.parametrize("cash,virtual,expected", [
    ("550", "500", "50"),
    ("1090", "10", "100"),
    ("480", "500", "0"),
    ("500", "500", "0"),
])
def test_bank_only_positive_net_profit(cash, virtual, expected):
    price = Decimal("100")
    cash, virtual, expected = map(Decimal, (cash, virtual, expected))
    state = BacktestState(
        base_ticker="SOPHUSDT", initial_capital=Decimal("1000"), val_cash=cash, virt_debt=virtual,
        siphoning_reserve=Decimal("130"), account_free_margin=Decimal("5130"),
        ledger_base=cash + virtual + Decimal("130"),
    )
    before = state.get_tpv(price) + state.siphoning_reserve
    assert state.bank_trailing_stop_profit(price) == expected
    assert state.siphoning_reserve == Decimal("130") + expected
    assert state.account_free_margin == Decimal("5130") + expected
    assert state.virt_debt == max(Decimal(0), virtual - expected)
    assert state.get_tpv(price) == min(cash + virtual, Decimal("1000"))
    assert state.get_tpv(price) + state.siphoning_reserve == before
    assert state.check_accounting(price, 0) == 0
    assert state.bank_trailing_stop_profit(price) == 0


def test_cannot_bank_unrealized_profit():
    state = BacktestState(
        base_ticker="SOPHUSDT", initial_capital=Decimal("1000"), val_cash=Decimal("1000"),
        pos_long=Decimal("1"), long_entry_price=Decimal("100"),
    )
    with pytest.raises(ValueError, match="closed positions"):
        state.bank_trailing_stop_profit(Decimal("120"))


@pytest.mark.asyncio
async def test_trailing_stop_reinvestment_switch(tmp_path):
    cfg = {
        "funding_model": "disabled", "equity_trailing_stop_pct": .3,
        "equity_trailing_stop_activation_pct": 1.0,
        "equity_trailing_stop_timeout_sec": 60, "toxic_cooldown_days": .002,
        "max_drawdown_limit": 100,
        "portfolios": [{
            "initial_capital": 1000, "paper_initial_capital": 1000,
            "liquidation_distance_crit_pct": 0, "post_factum_liquidation_check": False,
            "targets": {"BASE_LONG": {"share": .4, "leverage": 3},
                        "BASE_SHORT": {"share": .1, "leverage": 3},
                        "VIRTUAL": {"share": .5, "leverage": 1}},
        }],
    }
    prices = [100.] * 4 + [103.] * 3 + [102.] * 8
    pd.DataFrame({key: prices for key in ["open", "high", "low", "close"]},
                 ).assign(volume=100.).to_feather(tmp_path / "SOPHUSDT_live.feather")
    path = tmp_path / "config.json"
    runs = []
    for value in (None, True, False):
        if value is not None:
            cfg["equity_trailing_stop_reinvest"] = value
        path.write_text(json.dumps(cfg), encoding="utf-8")
        runs.append(await run_backtest(str(path), str(tmp_path), ticker_override="SOPHUSDT",
                                       days=1, quiet=True))
    legacy, yes, no = runs
    assert all(r is not None and r["accounting_ok"] for r in runs)
    assert legacy["trailing_stops"] == yes["trailing_stops"] == no["trailing_stops"] == 1
    assert legacy["siphoning_reserve"] == yes["siphoning_reserve"] == 0
    assert legacy["final_tpv"] == yes["final_tpv"]
    assert no["siphoning_reserve"] > 0
    legacy_restart = next(e for e in legacy["events"] if e["kind"] == "cooldown_end")
    yes_restart = next(e for e in yes["events"] if e["kind"] == "cooldown_end")
    no_restart = next(e for e in no["events"] if e["kind"] == "cooldown_end")
    bank = next(e for e in no["events"] if e["kind"] == "trailing_stop_profit_to_safe")
    assert no_restart["rebased"] == pytest.approx(1000)
    assert legacy_restart["rebased"] == yes_restart["rebased"]
    assert yes_restart["rebased"] > 1000
    assert bank["amount"] == pytest.approx(yes_restart["rebased"] - 1000)
    assert bank["active_tpv"] == pytest.approx(1000)
    assert no_restart["tpv"] == pytest.approx(yes_restart["tpv"])
    assert no_restart["reserve_retained"] == pytest.approx(bank["amount"])
