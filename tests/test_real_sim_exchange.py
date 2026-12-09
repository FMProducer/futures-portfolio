from decimal import Decimal
import json

import pytest

from core.real_sim_exchange import SimExchange


SYMBOL = "MOCKUSDT"


@pytest.fixture
def exchange(tmp_path):
    e = SimExchange(SYMBOL, tmp_path / "exchange.json", clock=lambda: 123.0)
    e.set_quote(99, 101)
    return e


def submit(e, client_id=None, side="BUY", leg="LONG", qty="2", kind="MARKET", **params):
    return e.futures_create_order(symbol=SYMBOL, side=side, type=kind, quantity=qty,
                                  positionSide=leg, newClientOrderId=client_id, **params)


@pytest.mark.asyncio
async def test_market_order_wallet_and_position(exchange):
    buy = submit(exchange, "open-long")
    assert buy["status"] == "FILLED"
    assert Decimal(buy["executedQty"]) == 2
    assert (await exchange.get_positions())[SYMBOL + "_LONG"] == {"qty": 2.0, "entry_price": 101.0}
    assert await exchange.get_order_status(SYMBOL, 1) == buy
    assert await exchange.get_order_by_client_id(SYMBOL, "open-long") == buy
    trades = await exchange.get_order_trades(SYMBOL, 1)
    assert trades[0]["commission"] == "0.0808"
    assert trades[0]["realizedPnl"] == "0"
    assert await exchange.get_open_orders() == []
    sell = submit(exchange, side="SELL")
    assert sell["clientOrderId"] == "sim-2"
    assert await exchange.get_positions() == {}
    assert Decimal((await exchange.get_order_trades(SYMBOL, 2))[0]["realizedPnl"]) == -4
    assert Decimal((await exchange.get_usdt_account())["wallet"]) == Decimal("995.8400")


@pytest.mark.asyncio
async def test_short_and_leverage(exchange):
    submit(exchange, "open-short", "SELL", "SHORT")
    await exchange.set_leverage(SYMBOL, 2)
    assert Decimal((await exchange.get_usdt_account())["available"]) == Decimal("900.9208")
    assert (await exchange.get_position_risk())[SYMBOL + "_SHORT"]["qty"] == -2.0
    submit(exchange, "close-short", "BUY", "SHORT")
    assert Decimal((await exchange.get_order_trades(SYMBOL, 2))[0]["realizedPnl"]) == -4
    assert await exchange.get_free_balance() == pytest.approx(995.84)
    assert (await exchange.get_margin_ratio())["total_wallet_balance"] == pytest.approx(995.84)


@pytest.mark.asyncio
async def test_accept_without_ack_persists_and_duplicate_is_visible(exchange):
    exchange.arm_fault("ack_timeout")
    with pytest.raises(TimeoutError, match="acknowledgement"):
        submit(exchange, "lost")
    resumed = SimExchange(SYMBOL, exchange.path)
    order = await resumed.get_order_by_client_id(SYMBOL, "lost")
    assert order["status"] == "FILLED"
    assert (await resumed.get_positions())[SYMBOL + "_LONG"]["qty"] == 2.0
    with pytest.raises(ValueError, match="duplicate client"):
        submit(resumed, "lost")
    s = resumed.snapshot()
    assert len(s["orders"]) == 1
    assert [x["kind"] for x in s["ledger"]] == [
        "fault_armed", "accepted", "fill", "accepted_without_ack", "duplicate_submission",
    ]
    s["orders"].clear()
    assert len(resumed.snapshot()["orders"]) == 1
    assert not list(resumed.path.parent.glob(".sim-exchange-*"))


@pytest.mark.asyncio
async def test_partial_cancel_and_exchange_fill_deduplicated_after_restart(exchange):
    exchange.arm_fault("partial")
    order = submit(exchange, "partial", qty="4", kind="LIMIT", price="101")
    assert order["status"] == "PARTIALLY_FILLED"
    assert Decimal(order["executedQty"]) == 2
    assert await exchange.get_open_orders(SYMBOL) == [order]
    assert exchange.apply_fill(order["clientOrderId"], "evt", "1", "97")
    assert (await exchange.get_positions())[SYMBOL + "_LONG"]["qty"] == 3.0
    canceled = await exchange.cancel_order(SYMBOL, order["orderId"])
    assert canceled["status"] == "CANCELED" and Decimal(canceled["executedQty"]) == 3
    assert await exchange.get_open_orders(SYMBOL) == []
    assert await exchange.cancel_order(SYMBOL, order["orderId"]) == canceled
    resumed = SimExchange(SYMBOL, exchange.path)
    assert not resumed.apply_fill(order["clientOrderId"], "evt", "1", "97")
    with pytest.raises(ValueError, match="conflicting duplicate"):
        resumed.apply_fill(order["clientOrderId"], "evt", "1", "98")
    assert len(await resumed.get_order_trades(SYMBOL, order["orderId"])) == 2
    assert Decimal((await resumed.get_order_status(SYMBOL, order["orderId"]))["avgPrice"]) == Decimal(299) / 3


@pytest.mark.asyncio
async def test_ioc_expires_remainder_and_maker_rejects_crossing(exchange):
    with pytest.raises(ValueError, match="maker would"):
        await exchange.place_limit_maker_order(SYMBOL, "BUY", "2", "101", "LONG")
    miss = await exchange.place_ioc_order(SYMBOL, "BUY", "2", "100", "LONG", "ioc-miss")
    assert miss["status"] == "EXPIRED" and miss["executedQty"] == "0"
    exchange.arm_fault("partial")
    part = await exchange.place_ioc_order(SYMBOL, "BUY", "2", "101", "LONG", "ioc-part")
    assert part["status"] == "EXPIRED" and part["executedQty"] == "1"
    close = await exchange.place_ioc_order(SYMBOL, "SELL", "1", "99", "LONG", "ioc-close")
    assert close["status"] == "FILLED"


@pytest.mark.asyncio
async def test_status_timeout_one_shot_reject_and_durable_emergency_stop(exchange):
    submit(exchange, "first")
    exchange.arm_fault("status_timeout")
    with pytest.raises(TimeoutError, match="status unavailable"):
        await exchange.get_order_status(SYMBOL, 1)
    assert (await exchange.get_order_status(SYMBOL, 1))["status"] == "FILLED"
    exchange.arm_fault("reject")
    with pytest.raises(ValueError, match="rejection"):
        submit(exchange, "rejected")
    assert "rejected" not in exchange.snapshot()["orders"]
    exchange.stop()
    resumed = SimExchange(SYMBOL, exchange.path)
    assert resumed.snapshot()["stopped"]
    with pytest.raises(RuntimeError, match="emergency stop"):
        submit(resumed, "blocked")
    assert len(resumed.snapshot()["orders"]) == 1
    assert (await resumed.get_positions())[SYMBOL + "_LONG"]["qty"] == 2.0


@pytest.mark.asyncio
async def test_quotes_accounts_and_symbol_metadata(exchange):
    assert await exchange.get_order_book(SYMBOL) == {
        "bids": [["99", "10000000"]], "asks": [["101", "10000000"]], "_fetched_at": 123.0,
    }
    assert await exchange.get_futures_prices([SYMBOL]) == {SYMBOL: 100.0}
    assert await exchange.get_mark_prices([SYMBOL]) == {SYMBOL: 100.0}
    assert await exchange.get_funding_income(SYMBOL, 0, 1000) == []
    assert (await exchange.get_exchange_info())["symbols"][0]["filters"][0]["stepSize"] == "0.001"
    assert await exchange.get_hedge_mode()
    assert await exchange.set_margin_type(SYMBOL, "CROSSED") is None
    assert await exchange.get_commission_rates(SYMBOL) == {"takerCommissionRate": "0.0004"}
    exchange.clear_quote()
    with pytest.raises(RuntimeError, match="no usable"):
        submit(exchange, "no-quote")
    assert exchange.snapshot()["orders"] == {}


@pytest.mark.asyncio
async def test_bad_values_and_no_cross_symbol_orders(exchange):
    with pytest.raises(ValueError, match="only one"):
        await exchange.get_order_status("OTHERUSDT", 1)
    with pytest.raises(ValueError, match="invalid bid/ask"):
        exchange.set_quote(101, 100)
    for invalid in ("not-a-number", "NaN", "-.01"):
        with pytest.raises(ValueError, match="decimal"):
            exchange.set_quote(invalid, 100)
    with pytest.raises(ValueError, match="simulation fault"):
        exchange.arm_fault("unexpected")
    with pytest.raises(ValueError, match="hedge order"):
        submit(exchange, leg="BOTH")
    with pytest.raises(ValueError, match="order type"):
        submit(exchange, kind="UNSUPPORTED")
    with pytest.raises(ValueError, match="reverse simulated"):
        submit(exchange, side="SELL")
    with pytest.raises(ValueError, match="invalid simulated leverage"):
        await exchange.set_leverage(SYMBOL, 0)
    with pytest.raises(ValueError, match="symbol increment"):
        SimExchange(SYMBOL, exchange.path, step_size="0")
    submit(exchange, "persist")
    with pytest.raises(ValueError, match="identity differs"):
        SimExchange("OTHERUSDT", exchange.path)
    with pytest.raises(ValueError, match="identity differs"):
        SimExchange(SYMBOL, exchange.path, commission_rate="0")
    exchange.path.write_text("invalid json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        SimExchange(SYMBOL, exchange.path)


def test_fill_cannot_exceed_remainder_or_live_hedge(exchange):
    submit(exchange, "long")
    submit(exchange, "limit-one", side="SELL", kind="LIMIT", price="110")
    submit(exchange, "limit-two", side="SELL", kind="LIMIT", price="110")
    with pytest.raises(ValueError, match="open remainder"):
        exchange.apply_fill("limit-one", "overfill", "3", "110")
    with pytest.raises(ValueError, match="zero fill"):
        exchange.apply_fill("limit-one", "zero", "0", "110")
    assert exchange.apply_fill("limit-one", "close", "2", "110")
    with pytest.raises(ValueError, match="current position"):
        exchange.apply_fill("limit-two", "over-close", "1", "110")
    with pytest.raises(ValueError, match="open remainder"):
        exchange.apply_fill("limit-one", "after-terminal", "1", "110")


@pytest.mark.asyncio
async def test_fee_bounded_ioc_leaves_partial_reduction_balance(exchange):
    assert await exchange.ioc_commission_bound(SYMBOL) == "0.0004"
    with pytest.raises(ValueError, match="commission exceeds"):
        await exchange.place_fee_bounded_ioc_order(SYMBOL, "BUY", 2, 101, "LONG", "cheap", ".0003")
    assert exchange.snapshot()["orders"] == {}
    await exchange.place_fee_bounded_ioc_order(SYMBOL, "BUY", 2, 101, "LONG", "long", ".0004")
    await exchange.place_fee_bounded_ioc_order(SYMBOL, "SELL", 1, 99, "LONG", "reduce", ".0004")
    assert (await exchange.get_positions())[SYMBOL + "_LONG"] == {"qty": 1.0, "entry_price": 101.0}
    info = (await exchange.get_exchange_info())["symbols"][0]
    assert info["quoteAsset"] == info["marginAsset"] == "USDT"
    assert "LIMIT" in info["orderTypes"] and "IOC" in info["timeInForce"]


@pytest.mark.asyncio
async def test_stale_quote_stops_new_order_but_not_safety_queries(tmp_path):
    now = [1000]
    e = SimExchange(SYMBOL, tmp_path / "exchange.json", clock=lambda: now[0], max_quote_age_seconds=5)
    e.set_quote(99, 101)
    order = submit(e, "first")
    now[0] += 6
    with pytest.raises(RuntimeError, match="stale public quote"):
        submit(e, "outdated")
    assert await e.get_order_status(SYMBOL, order["orderId"]) == order
    with pytest.raises(KeyError, match="unknown simulated order"):
        await e.get_order_status(SYMBOL, 999)
    now[0] -= 40
    with pytest.raises(RuntimeError, match="stale public quote"):
        await e.get_order_book(SYMBOL)


@pytest.mark.asyncio
async def test_partial_fault_does_not_invent_liquidity_and_respects_lots(exchange):
    exchange.arm_fault("partial")
    resting = await exchange.place_limit_maker_order(SYMBOL, "BUY", ".003", "98", "LONG")
    assert resting["status"] == "NEW"
    assert exchange.snapshot()["faults"] == ["partial"]
    with pytest.raises(ValueError, match="below one lot"):
        submit(exchange, "too-small", qty=".001")
    exchange.arm_fault("partial")
    market = submit(exchange, "partial", qty=".003")
    assert Decimal(market["executedQty"]) == Decimal(".001")


def test_failed_disk_replacement_blocks_further_orders(exchange, monkeypatch):
    cls = type(exchange.path)

    def no_replace(*args):
        raise OSError("test replacement failure")

    monkeypatch.setattr(cls, "replace", no_replace)
    with pytest.raises(OSError, match="replacement failure"):
        submit(exchange, "no-disk")
    assert exchange.snapshot()["stopped"]
    assert not list(exchange.path.parent.glob(".sim-exchange-*"))


def test_failed_json_write_blocks_further_orders(exchange, monkeypatch):
    def no_dump(*args, **kwargs):
        raise OSError("test disk failure")

    monkeypatch.setattr(json, "dump", no_dump)
    with pytest.raises(OSError, match="test disk"):
        submit(exchange, "no-disk")
    assert exchange.snapshot()["stopped"]
    assert not list(exchange.path.parent.glob(".sim-exchange-*"))
