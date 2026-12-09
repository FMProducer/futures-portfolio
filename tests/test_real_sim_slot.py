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


def test_no_quotes_does_not_pass_real_time_run(checkout, monkeypatch):
    import requests
    session = Mock(get=Mock(return_value=response({}, 502)))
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
