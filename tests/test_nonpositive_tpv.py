"""Reproduce the HOMEUSDT heartbeat without a live runtime."""
from decimal import Decimal
import logging
import subprocess
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.calculator import PortfolioCalculator
from core.share_trail import fresh_state
from scripts.pm2_log_parser import parse_log_file
from tools.visualize_bot_log import parse_rebalance_log
import test_main_coverage as harness


TARGETS = {
    "BASE_LONG": {"share": .25, "leverage": 3},
    "BASE_SHORT": {"share": .25, "leverage": 3},
    "VIRTUAL": {"share": .5},
}
HOME = dict(balance=1280.5685088827297, positions={"HOMEUSDT_LONG": 3294, "HOMEUSDT_SHORT": 311982},
            long_entry_price=.007639786510067114, short_entry_price=.009727714598837435)
ZERO = dict(balance=900, positions={"HOMEUSDT_LONG": 1, "HOMEUSDT_SHORT": 10},
            long_entry_price=100, short_entry_price=100)


def calculate(book, price, virtual, reserve=0):
    return PortfolioCalculator(
        positions=book["positions"], spot_price=price,
        real_equity=Decimal(str(book["balance"])) - Decimal(str(virtual)),
        virt_qty=0, virt_debt=virtual, targets=TARGETS, initial_capital=1000,
        long_entry_price=book["long_entry_price"], short_entry_price=book["short_entry_price"],
        base_ticker="HOMEUSDT", siphoning_reserve=reserve)


@pytest.mark.parametrize("book,price,virtual,expected", [
    (HOME, .014935, "10.096902046534636462", -319.98),
    (ZERO, 200, "100", 0),
])
def test_nonpositive_equity_has_no_weights_or_actions(book, price, virtual, expected):
    calc = calculate(book, price, virtual, reserve=7)
    trail = fresh_state()
    result = calc.calculate_rebalance(TARGETS, .02, .02, calc.tpv, ignore_limits=True,
                                      fuse_enabled=False, share_trail=trail, trail_distance=.04)
    assert result["actions"] == []
    assert trail == fresh_state()
    assert calc.nav_bias_side(TARGETS, .01) is None
    assert round(result["tpv"], 2) == expected
    assert result["total_tpv"] == pytest.approx(result["tpv"] + 7)
    assert result["total_pnl"] == pytest.approx(result["tpv"] - 1000)
    assert sum(result[key] for key in ("val_long", "val_short", "val_virt", "val_cash")) == pytest.approx(result["tpv"])
    assert result["val_virt"] == pytest.approx(float(virtual))
    assert result["val_cash"] == result["available_funds"] == pytest.approx(
        250.46 if book is HOME else 433.33, abs=.005)
    print(f"TPV={calc.tpv!s}, signed_cash={calc.raw_cash!s}, weights="
          f"{[result[f'share_{leg}_pct'] for leg in ('long', 'short', 'virt', 'cash')]}")
    assert all(result[f"share_{leg}_pct"] is None for leg in ("long", "short", "virt", "cash"))
    assert all(getattr(calc, f"share_{leg}_raw") is None for leg in ("long", "short", "virt", "cash"))
    if expected == 0:
        assert calc.tpv == result["tpv"] == 0


def test_deficits_are_retained_without_becoming_available_funds():
    calc = PortfolioCalculator({}, 1, -2, 0, virt_debt=-3, initial_capital=1000)
    result = calc.calculate_rebalance(TARGETS, .02, .02, calc.tpv)
    assert result["tpv"] == result["signed_cash"] == -5
    assert result["signed_virtual"] == -3
    assert result["val_cash"] == result["val_virt"] == result["available_funds"] == 0
    assert result["actions"] == []


def test_positive_weights_and_orders_resume_after_invalid_basis():
    def run(price):
        calc = calculate(ZERO, price, "100")
        return calc.calculate_rebalance(TARGETS, .02, .02, calc.tpv, fuse_enabled=False)

    before = run(150)
    assert before["tpv"] == 450
    assert [before[f"share_{leg}_pct"] for leg in ("long", "short", "virt", "cash")] == [
        18.52, -37.04, 22.22, 96.30]
    assert before["actions"]
    assert run(200)["actions"] == []
    assert run(150) == before
    print(f"positive actions: {before['actions']!r}")


@pytest.mark.asyncio
@pytest.mark.parametrize("book,price,virtual,reserve,expected", [
    (HOME, .014935, "10.096902046534636462", 0, -319.98),
    (ZERO, 200, "100", 7, 0),
    (ZERO, 150, "100", 0, 450),
])
async def test_real_heartbeat_and_log_readers(book, price, virtual, reserve, expected,
                                              monkeypatch, caplog, tmp_path):
    config = harness._make_config(base_ticker="HOMEUSDT", funding_model="disabled",
        max_drawdown_limit=200, liquidation_distance_crit_pct=0, liquidation_distance_warn_pct=0)
    config["portfolios"][0].update(targets=TARGETS, paper_initial_capital=1000, initial_capital=1000,
        paper_account_free_margin=5000, siphoning_threshold_pct=0)
    state = harness._make_state(base_ticker="HOMEUSDT", virt_debt=virtual, initial_tpv=1000,
        reference_tpv=1000, tpv_ath=1000, siphoning_reserve=reserve)
    wallet = harness._make_paper_state(base_ticker="HOMEUSDT", **book)
    connector = MagicMock()
    connector.get_mark_prices = AsyncMock(return_value={"HOMEUSDT": price})
    connector.get_bnb_balance = AsyncMock(return_value=1)
    connector.get_exchange_info = AsyncMock(return_value={"symbols": []})
    connector.get_order_book = AsyncMock(return_value={"bids": [[str(price), "1"]],
                                                       "asks": [[str(price), "1"]]})
    executor = MagicMock(execute_actions=AsyncMock(return_value=[]))
    monkeypatch.setattr(harness.sys.modules[harness.M], "PortfolioExecutor", lambda *_args, **_kw: executor)
    real_loop = harness.rebalance_loop

    async def logged_loop(conn, config_path, state_path, wallet_path, _logger):
        await real_loop(conn, config_path, state_path, wallet_path, logging.getLogger("offline.heartbeat"))

    def no_subprocess(*_args, **_kwargs):
        raise AssertionError("offline fixture refuses subprocess creation")

    monkeypatch.setattr(subprocess, "Popen", no_subprocess)
    monkeypatch.setattr(harness, "rebalance_loop", logged_loop)
    with caplog.at_level(logging.INFO):
        await harness._run_rebalance(config, state, wallet, connector=connector, loop_limit=1,
                                     calculator_class=PortfolioCalculator, price=price)
    line = next((r.message for r in caplog.records if r.message.startswith("Heartbeat:")), None)
    assert line is not None, caplog.text
    print(line)
    assert f"TPV={expected:.2f}" in line and f"PnL={expected-1000:+.2f}" in line
    if expected <= 0:
        assert "L:N/A [N/A]" in line and "S:N/A [N/A]" in line
        assert f"V:N/A [N/A] {{+{float(virtual):.2f}$}}" in line
        assert "C:N/A" in line
        executor.execute_actions.assert_not_awaited()
    else:
        assert "L:18.52% [-6.5%]" in line and "V:22.22% [-27.8%]" in line

    log = tmp_path / "paper_HOMEUSDT.log"
    log.write_text(f"2026-12-28 19:58:10,869 INFO: {line}\n", encoding="utf-8")
    parsed, = parse_log_file(str(log), "HOMEUSDT", "paper")["heartbeats"]
    assert parsed["tpv"] == expected and parsed["pnl"] == expected - 1000
    frame, _ = parse_rebalance_log(log)
    assert frame["tpv"].iloc[0] == expected
    if expected <= 0:
        assert frame[["L", "S", "V", "C"]].isna().all().all()
