from decimal import Decimal
import asyncio
import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

import pytest

from scripts import run_real_sim_slot as slot


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    (tmp_path / ".git").write_text("gitdir: /test/worktrees/sim\n", encoding="utf-8")
    for key in slot.BLOCKED_ENV:
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def run(checkout, run_id, *args):
    return slot.main(["--run-id", run_id, "--symbol", "ZECUSDT", *args], checkout=checkout)


def evidence(checkout, run_id):
    return [json.loads(row) for row in
            (checkout / "reports" / "real_sim_slots" / run_id / "evidence.jsonl").read_text(
                encoding="utf-8").splitlines()]


def forbidden(*args, **kwargs):
    pytest.fail("unexpected production process, credential or HTTP initialization")


def test_actual_real_loop_open_close_and_stop(checkout, monkeypatch):
    import binance
    import dotenv
    import requests
    monkeypatch.setattr(dotenv, "load_dotenv", forbidden)
    monkeypatch.setattr(binance.Client, "__init__", forbidden)
    monkeypatch.setattr(requests.Session, "request", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    assert run(checkout, "normal", "--seconds", "65", "--close") == 0
    e = evidence(checkout, "normal")[-1]
    assert e["result"] == "closed" and not e["unresolved"]
    x = e["exchange"]
    assert e["new_confirmed_orders"] == 2 and x["stopped"]
    assert slot.all_flat(x)
    assert len(x["trades"]) == 2
    assert e["reconciliation"]["matches"]
    assert {order["side"] for order in x["orders"].values()} == {"BUY", "SELL"}
    assert all(Decimal(order["executedQty"]) > 0 for order in x["orders"].values())
    path = slot.run_paths(checkout, "normal", "ZECUSDT")
    current = json.loads(path.strategy.read_text(encoding="utf-8"))
    assert current["live_close"]["status"] == "complete"
    assert not (checkout / "signals").exists()
    assert not (checkout / "core").exists()


def test_ack_lost_then_restart_keeps_one_accepted_order(checkout):
    assert run(checkout, "ack", "--fault", "ack_timeout", "--seconds", "65") == 2
    e = evidence(checkout, "ack")[-1]
    assert e["unresolved"] and e["new_confirmed_orders"] == 1
    assert not e["reconciliation"]["matches"]
    x = e["exchange"]
    assert len(x["orders"]) == 1
    cid = next(iter(x["orders"]))
    assert e["order_witness"][cid]["status"] == "FILLED"
    assert any(item["kind"] == "accepted_without_ack" for item in x["ledger"])
    assert run(checkout, "ack", "--resume", "--seconds", "65") == 2
    resumed = evidence(checkout, "ack")[-1]
    assert resumed["result"] == "core_stop"
    assert resumed["unresolved"] and resumed["new_confirmed_orders"] == 0
    assert resumed["exchange"]["orders"] == x["orders"]
    assert resumed["order_witness"][cid]["status"] == "FILLED"


def test_replay_one_shot_stream_loss_and_confirmed_partial(checkout):
    run(checkout, "partial", "--fault", "partial", "--feed-fault-at", "1", "--seconds", "125")
    e = evidence(checkout, "partial")[-1]
    assert e["new_confirmed_orders"] >= 1
    assert e["quotes"] > 0
    assert e["interruptions"] == 1
    assert any(o["status"] == "EXPIRED" and
               0 < Decimal(o["executedQty"]) < Decimal(o["origQty"])
               for o in e["exchange"]["orders"].values())


def test_hedge_cold_start_veto(checkout):
    assert run(checkout, "hedge", "--profile", "hedge", "--seconds", "1") == 2
    e = evidence(checkout, "hedge")[-1]
    assert not e["exchange"]["orders"]
    assert e["result"] == "no_orders"


@pytest.mark.parametrize("run_id,symbol", [("../root", "ZECUSDT"), ("ok", "BTCUSDT,ZECUSDT"),
                                          ("ok", "zecusdt"), ("ok", "BINANCE")])
def test_invalid_paths(checkout, run_id, symbol):
    with pytest.raises(ValueError):
        slot.run_paths(checkout, run_id, symbol)


def test_refuse_primary_checkout_and_credentials(checkout, monkeypatch):
    monkeypatch.setenv("BINANCE_SECRET_KEY", "TEST-PRIVATE-MARKER")
    assert run(checkout, "auth") == 2
    assert not (checkout / "reports").exists()
    monkeypatch.delenv("BINANCE_SECRET_KEY")
    (checkout / ".git").unlink()
    (checkout / ".git").mkdir()
    assert run(checkout, "primary") == 2
    assert not (checkout / "reports").exists()


def test_fail_for_hardlinked_file_and_refuse_changed_config(checkout):
    p = slot.run_paths(checkout, "link", "ZECUSDT")
    p.root.parent.mkdir(parents=True)
    slot.init_paths(p, "ZECUSDT", False, "single-leg")
    os.link(p.config, p.evidence)
    with pytest.raises(ValueError, match="linked file"):
        slot.run_paths(checkout, "link", "ZECUSDT")
    p.evidence.unlink()
    p.config.write_bytes(b"{}")
    assert run(checkout, "link", "--resume") == 2


def test_refuse_unowned_resume_and_reused_fresh_id(checkout):
    assert run(checkout, "unknown", "--resume") == 2
    p = slot.run_paths(checkout, "exists", "ZECUSDT")
    p.root.mkdir(parents=True)
    assert run(checkout, "exists") == 2
    assert run(checkout, "exists", "--resume", "--fault", "partial") == 2
    assert run(checkout, "exists", "--seconds", "1000") == 2


def test_simulation_mutex_is_global_to_worktree(checkout):
    from filelock import FileLock
    p = slot.run_paths(checkout, "any-run", "ZECUSDT")
    p.root.parent.mkdir(parents=True)
    with FileLock(p.root.parent / "slot.lock", timeout=0):
        assert run(checkout, "other-id") == 2
    assert not p.root.with_name("other-id").exists()


def response(payload, status=200):
    return SimpleNamespace(status_code=status, json=lambda: payload)


def public_session(price_stamp=1000000):
    return Mock(get=Mock(side_effect=[
        response([[0, 100, 100, 100, 100, 1]]),
        response({"symbol": "ZECUSDT", "time": price_stamp, "bidPrice": "99.99", "askPrice": "100.01"}),
    ]))


def test_live_feed_uses_two_exact_public_gets_and_rejects_all_else():
    client = public_session()
    exchange = Mock()
    feed = slot.MarketFeed("ZECUSDT", exchange, lambda: 1000, "live", client=client)
    assert asyncio.run(feed.klines("ZECUSDT", "1m", 1))
    exchange.clear_quote.assert_called_once()
    exchange.set_quote.assert_called_once_with("99.99", "100.01")
    a, b = client.get.call_args_list
    assert a.args[0] == slot.PUBLIC_ORIGIN + "/fapi/v1/klines"
    assert b.args[0] == slot.PUBLIC_ORIGIN + "/fapi/v1/ticker/bookTicker"
    for call in (a, b):
        assert call.kwargs["allow_redirects"] is False
        assert call.kwargs["params"]["symbol"] == "ZECUSDT"
    with pytest.raises(ValueError, match="non-public"):
        feed._get("/fapi/v1/order")
    with pytest.raises(ValueError, match="restricted"):
        asyncio.run(feed.klines("BTCUSDT", "1m", 1))
    assert client.get.call_count == 2


@pytest.mark.parametrize("problem", ("redirect", "stale", "future", "shape"))
def test_live_feed_errors_clear_quote_and_never_fill(problem):
    client = public_session({"stale": 980000, "future": 1004000}.get(problem, 1000000))
    if problem == "redirect":
        client.get.side_effect = [response({}, 302)]
    elif problem == "shape":
        client.get.side_effect = [response({}), response({"symbol": "ZECUSDT"})]
    exchange = Mock()
    feed = slot.MarketFeed("ZECUSDT", exchange, lambda: 1000, "live", client=client)
    with pytest.raises(ValueError):
        asyncio.run(feed.klines("ZECUSDT", "1m", 1))
    exchange.clear_quote.assert_called_once()
    exchange.set_quote.assert_not_called()
    assert feed.errors == 1


def jct_symbol(tick="0.0000010", market_step="1"):
    return {"symbol": "JCTUSDT", "status": "TRADING", "quoteAsset": "USDT",
            "marginAsset": "USDT", "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": tick},
                {"filterType": "LOT_SIZE", "stepSize": "1"},
                {"filterType": "MARKET_LOT_SIZE", "stepSize": market_step},
                {"filterType": "MIN_NOTIONAL", "notional": "5"}]}


def test_public_filters_wire_into_jct_adapter(tmp_path):
    client = Mock(get=Mock(return_value=response({"symbols": [jct_symbol()]})))
    increments = slot.public_symbol_increments(client, "JCTUSDT")
    client.get.assert_called_once_with(
        slot.PUBLIC_ORIGIN + "/fapi/v1/exchangeInfo", timeout=(3, 5),
        allow_redirects=False, headers={"Cache-Control": "no-cache"})
    exchange = slot.exchange_adapter("JCTUSDT", tmp_path / "ex.json",
                                     slot.TestClock("replay", 1), None, 1, **increments)
    assert exchange.tick == Decimal("0.000001")
    assert exchange.step == Decimal("1")


@pytest.mark.parametrize("rows,status", [
    ([], 200), ([jct_symbol(), jct_symbol()], 200), ([jct_symbol("NaN")], 200),
    ([jct_symbol("0")], 200), ([jct_symbol(market_step="2")], 200),
    ([jct_symbol()], 302),
])
def test_bad_public_filters_fail_closed(rows, status):
    client = Mock(get=Mock(return_value=response({"symbols": rows}, status)))
    with pytest.raises(ValueError):
        slot.public_symbol_increments(client, "JCTUSDT")



def test_no_quotes_does_not_pass_real_time_run(checkout, monkeypatch):
    import requests
    metadata = response({"symbols": [dict(jct_symbol(), symbol="ZECUSDT")]})
    session = Mock(get=Mock(side_effect=[metadata] + [response({}, 502)] * 8))
    session.__enter__ = Mock(return_value=session)
    session.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(requests, "Session", Mock(return_value=session))
    assert run(checkout, "live-no-quotes", "--mode", "live", "--seconds", "1") == 2
    assert session.trust_env is False
    assert evidence(checkout, "live-no-quotes")[-1]["result"] == "no_quotes"


def test_bounded_clock_and_notifications():
    async def simulate():
        clock = slot.TestClock("replay", 1, now=lambda: 60.)
        assert clock.time() == 70
        await clock.sleep(1)
        assert clock.time() == 130
        with pytest.raises(slot.Finished, match="window_complete"):
            await clock.sleep(0)
        with pytest.raises(slot.Finished, match="blocked"):
            await clock.sleep(86400)
        with pytest.raises(slot.Finished, match="core_stop"):
            await slot.replace_proc_stop("ZECUSDT", False)
        nt = slot.SilentNotifier()
        await nt.send_alert("test", "detail")
        await nt.close()
        assert nt.events == ["test: detail"]
    asyncio.run(simulate())


def test_order_witness_preserves_unknown_and_success():
    exchange = SimpleNamespace(get_order_by_client_id=AsyncMock(side_effect=[
        KeyError("missing"), {"status": "FILLED"}]))
    state = {"rebalance_inflight": {"actions": [{}, {"client_order_id": "x"}, {"client_order_id": "y"}]}}
    assert asyncio.run(slot.order_witness(exchange, state, "ZECUSDT")) == {
        "x": {"unconfirmed": "KeyError"}, "y": {"status": "FILLED"}}



@pytest.mark.parametrize("extra", [
    ("--mode", "replay", "--seconds", "901", "--close"),
    ("--mode", "live", "--seconds", "7201", "--close"),
    ("--mode", "live", "--seconds", "7200"),
    ("--mode", "live", "--seconds", "7200", "--close", "--resume"),
    ("--mode", "live", "--seconds", "7200", "--close", "--fault", "partial"),
    ("--mode", "live", "--seconds", "7200", "--close", "--feed-fault-at", "1"),
])
def test_long_window_refused_outside_fresh_clean_live_close(checkout, extra):
    assert run(checkout, "duration-rejected", *extra) == 2
    assert not (checkout / "reports").exists()


def test_two_hour_window_passes_deadline_and_close_to_worker(checkout, monkeypatch):
    worker = AsyncMock(return_value=0)
    monkeypatch.setattr(slot, "run_worker", worker)
    assert run(checkout, "two-hour", "--mode", "live", "--seconds", "7200", "--close") == 0
    args, _, _, clock, client = worker.await_args.args
    assert args.close and not args.resume and not args.fault
    assert 7190 < clock.end - clock.time() <= 7200
    assert client.trust_env is False


def test_live_deadline_does_not_sleep_past_window(monkeypatch):
    now = [1000.0]
    clock = slot.TestClock("live", 7200, now=lambda: now[0])
    now[0] = 8199.5

    async def advance(seconds):
        assert seconds == 0.5
        now[0] += seconds

    monkeypatch.setattr(slot.asyncio, "sleep", advance)
    with pytest.raises(slot.Finished, match="window_complete"):
        asyncio.run(clock.sleep(2))


@pytest.mark.parametrize("times, expected", [
    ([1004000, 1000000], [False, True]),
    ([980000, 1004000, 980000, 1004000], [False, False, False, False]),
])
def test_close_book_retries_fail_closed_and_never_request_candles(checkout, times, expected):
    def public_quote(stamp):
        return response({"symbol": "ZECUSDT", "time": stamp, "bidPrice": "99.99", "askPrice": "100.01"})

    client = Mock(get=Mock(side_effect=[public_quote(stamp) for stamp in times]))
    exchange = Mock()
    feed = slot.MarketFeed("ZECUSDT", exchange, lambda: 1000, "live", client=client)
    paths = slot.run_paths(checkout, "quote", "ZECUSDT")
    paths.root.mkdir(parents=True)
    logger, sleep = Mock(), AsyncMock()
    assert asyncio.run(slot.refresh_close_quote(feed, paths, logger, sleep)) is expected[-1]
    attempts = evidence(checkout, "quote")
    assert [row["accepted"] for row in attempts] == expected
    assert [row["attempt"] for row in attempts] == list(range(1, len(times) + 1))
    assert [row["observer_minus_quote_ms"] for row in attempts] == [1000000-stamp for stamp in times]
    assert [row["quote_ms"] for row in attempts] == times
    assert all(row["observed_utc_ms"] == 1000000 for row in attempts)
    assert all(call.args[0].endswith("/ticker/bookTicker") for call in client.get.call_args_list)
    assert exchange.set_quote.call_count == int(expected[-1])
    assert exchange.clear_quote.call_count == len(times)
    assert sleep.await_count == len(times)-1


def test_scheduled_candle_close_time_does_not_drive_book_freshness():
    client = public_session()
    # Row[6] is scheduled close time for an open candle; it is not the book event time.
    rows = [[960000, 100, 100, 100, 100, 1, 1019999]]
    client.get.side_effect = [response(rows), response({"symbol": "ZECUSDT", "time": 1000000,
                                                      "bidPrice": "99.9", "askPrice": "100.1"})]
    exchange = Mock()
    feed = slot.MarketFeed("ZECUSDT", exchange, lambda: 1000, "live", client=client)
    assert asyncio.run(feed.klines("ZECUSDT", "1m", 1)) == rows
    exchange.set_quote.assert_called_once_with("99.9", "100.1")


@pytest.mark.parametrize("permanent", [False, True])
def test_close_with_transient_or_permanent_bad_quote(checkout, monkeypatch, permanent):
    original = slot.MarketFeed.close_quote
    close_calls = 0

    async def close_quote(feed):
        nonlocal close_calls
        close_calls += 1
        if permanent or close_calls == 1:
            feed.exchange.clear_quote()
            raise slot.QuoteFreshnessError(1004000, 1000000)
        return await original(feed)

    monkeypatch.setattr(slot.MarketFeed, "close_quote", close_quote)
    monkeypatch.setattr(slot, "CLOSE_QUOTE_RETRY_DELAYS", (0, 0, 0))
    assert run(checkout, "faulty-close", "--seconds", "65", "--close") == (2 if permanent else 0)
    rows = evidence(checkout, "faulty-close")
    e = rows[-1]
    q = [row for row in rows if row["type"] == "close_quote_attempt"]
    assert q[0]["reason"] == "future" and q[0]["observer_minus_quote_ms"] == -4000
    assert len(q) == (4 if permanent else 2)
    if permanent:
        assert e["result"] == "close_quote_unavailable" and e["unresolved"]
        assert e["new_confirmed_orders"] == 1
        assert not e["exchange"]["stopped"]
        assert not slot.all_flat(e["exchange"])
        assert all(o["side"] == "BUY" for o in e["exchange"]["orders"].values())
    else:
        assert e["result"] == "closed" and not e["unresolved"]
        assert q[-1]["accepted"] and e["new_confirmed_orders"] == 2
        assert slot.all_flat(e["exchange"])



def test_exchange_clock_bracket_corrects_contemporaneous_positive_peer_skew():
    def quote(stamp):
        return response({"symbol": "ZECUSDT", "time": stamp, "bidPrice": "99.99", "askPrice": "100.01"})

    client = Mock(get=Mock(side_effect=[response({"serverTime": 1002500}), quote(1002300),
                                      quote(1005000), quote(982000)]))
    exchange = Mock()
    feed = slot.MarketFeed("ZECUSDT", exchange, lambda: 1000, "live", client=client,
                           calibrate=True, monotonic=lambda: 50)
    ok = asyncio.run(feed.close_quote())
    assert ok["observer_minus_quote_ms"] == -2300
    assert ok["exchange_offset_interval_ms"] == [2399, 2601]
    assert ok["exchange_age_interval_ms"] == [99, 301]
    for reason in ("future", "stale"):
        with pytest.raises(slot.QuoteFreshnessError) as fault:
            asyncio.run(feed.close_quote())
        assert fault.value.reason == reason
    exchange.set_quote.assert_called_once()
    assert client.get.call_args_list[0].args[0].endswith("/fapi/v1/time")
    assert client.get.call_args_list[0].kwargs["params"] == {}


@pytest.mark.parametrize("clock_response, local, mono", [
    (response({}), [1000, 1000], [10, 10]),
    (response({"serverTime": 1002500}), [1000, 1000], [10, 12]),
    (response({"serverTime": 1002500}), [1000, 1000.5], [10, 10]),
    (response({"serverTime": 1006500}), [1000, 1000], [10, 10]),
])
def test_bad_public_clock_sample_never_installs_a_quote(clock_response, local, mono):
    client = Mock(get=Mock(return_value=clock_response))
    exchange = Mock()
    feed = slot.MarketFeed("ZECUSDT", exchange, iter(local).__next__, "live", client=client,
                           calibrate=True, monotonic=iter(mono).__next__)
    with pytest.raises(ValueError, match="public exchange"):
        asyncio.run(feed.close_quote())
    exchange.set_quote.assert_not_called()


def test_expired_clock_sample_not_used_at_quote_install():
    feed = slot.MarketFeed("ZECUSDT", Mock(), lambda: 1000, "live",
                           calibrate=True, monotonic=lambda: 60)
    with pytest.raises(ValueError, match="no validated"):
        feed._install_book((1000000, "99", "101"))
    feed.clock_sample = (30000, 970000, (0, 1))
    with pytest.raises(ValueError, match="expired"):
        feed._install_book((1000000, "99", "101"))
    feed.exchange.set_quote.assert_not_called()


def test_entire_clock_age_interval_must_satisfy_original_bounds():
    exchange = Mock()
    feed = slot.MarketFeed("ZECUSDT", exchange, lambda: 1000, "live",
                           calibrate=True, monotonic=lambda: 50)
    feed.clock_sample = (50000, 1000000, (2000, 2500))
    with pytest.raises(slot.QuoteFreshnessError, match="stale"):
        feed._install_book((987400, "99", "101"))  # interval 14.6–15.1 s
    with pytest.raises(slot.QuoteFreshnessError, match="future"):
        feed._install_book((1004200, "99", "101"))  # interval -2.2–-1.7 s
    exchange.set_quote.assert_not_called()


def test_clock_sample_is_refetched_after_ttl():
    local = [1000.]
    mono = [50.]

    def quote(stamp):
        return response({"symbol": "ZECUSDT", "time": stamp, "bidPrice": "99.99", "askPrice": "100.01"})

    client = Mock(get=Mock(side_effect=[response({"serverTime": 1002500}), quote(1002300),
                                      response({"serverTime": 1018500}), quote(1018300)]))
    exchange = Mock()
    feed = slot.MarketFeed("ZECUSDT", exchange, lambda: local[0], "live", client=client,
                           calibrate=True, monotonic=lambda: mono[0])
    asyncio.run(feed.close_quote())
    local[0] += 16
    mono[0] += 16
    assert asyncio.run(feed.close_quote())["exchange_age_interval_ms"] == [99, 301]
    assert [call.args[0].rsplit("/", 1)[-1] for call in client.get.call_args_list] == [
        "time", "bookTicker", "time", "bookTicker"]
