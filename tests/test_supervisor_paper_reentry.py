import json
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core import paper_budget
from supervisor import swarm_manager as manager

TICKER = "RIVERUSDT"


@pytest.fixture
def closed_river(tmp_path, monkeypatch):
    core = tmp_path / "core"
    core.mkdir()
    history = tmp_path / "history"
    history.mkdir()
    started = time.time() - 3600
    closed = started + 1800
    state = dict(base_ticker=TICKER, started_at=started, paper_closed_at=closed,
                 paper_close_complete=True, trailing_stop_triggered=True, last_tpv=1025.94,
                 initial_tpv=1000, siphoning_reserve=30.14, stop_reason="siphon", rebalance_cycles=3)
    event = f"stop:{started}:3"
    wallet = dict(base_ticker=TICKER, balance=995.8, positions={f"{TICKER}_LONG": 0, f"{TICKER}_SHORT": 0},
                  share_fill_receipts={f"paper-close:{event}:LONG":
                                      dict(event_id=event, type="LONG", symbol=f"{TICKER}_LONG", reduce_only=True)})
    config = dict(portfolios=[dict(paper_initial_capital=1000)], tickers=[],
                  paper_safe_credits={f"paper:{TICKER}:{started}:3": 30.14})

    def save(path, value):
        path.write_text(json.dumps(value), encoding="utf-8")

    def events():
        with sqlite3.connect(paper_budget.database(tmp_path)) as db:
            return db.execute("SELECT kind,amount FROM events WHERE ticker=? ORDER BY rowid", (TICKER,)).fetchall()

    sp = core / f"paper_state_{TICKER}.json"
    wp = core / f"paper_shadow_{TICKER}.json"
    archive = history / f"paper_close_{TICKER}_{started}.json"
    save(tmp_path / "config.json", config)
    save(sp, state)
    save(wp, wallet)
    save(archive, dict(state=state, paper_state=wallet, close_event=event, timestamp=closed))
    paper_budget.initialize(tmp_path, 1, 1000, {TICKER: state})
    paper_budget.release(tmp_path, TICKER, state, wallet)
    monkeypatch.setattr(manager, "BASE_PATH", tmp_path)
    monkeypatch.setattr(manager, "CORE_PATH", core)
    monkeypatch.setattr(manager, "_last_start_time", {})
    running = AsyncMock(return_value={})
    monkeypatch.setattr(manager, "get_running_bots_info", running)
    child = SimpleNamespace(communicate=AsyncMock(return_value=(b"", b"")), returncode=0)
    launch = AsyncMock(return_value=child)
    monkeypatch.setattr(manager.asyncio, "create_subprocess_shell", launch)
    return SimpleNamespace(root=tmp_path, state=state, wallet=wallet, config=config, events=events,
                           sp=sp, wp=wp, archive=archive, launch=launch, running=running, save=save)


@pytest.mark.asyncio
@pytest.mark.parametrize("already_reserved", [False, True])
async def test_closed_paper_reentry_binds_exact_funded_capital_once(closed_river, already_reserved):
    x = closed_river
    if already_reserved:
        paper_budget.reserve(x.root, TICKER, 1000, fund_from_safe=True)
        assert paper_budget.reconcile_terminal_allocations(x.root) == ([], {})
    old_archive = x.archive.read_bytes()
    await manager.start_bot(TICKER, True, x.config)
    fresh = json.loads(x.sp.read_bytes())
    wallet = json.loads(x.wp.read_bytes())
    assert fresh["started_at"] != x.state["started_at"]
    assert fresh["initial_tpv"] == wallet["balance"] == 1000
    assert not fresh.get("paper_close_complete")
    assert paper_budget.ticker_history(x.root, TICKER)["active_session"] == str(fresh["started_at"])
    assert paper_budget.read_budget(x.root)["cash"] == 0
    assert x.events() == [("adopt", "1000.00000000"), ("return", "995.80000000"),
                          ("safe_topup", "4.20000000"), ("reserve", "1000.00000000")]
    assert x.archive.read_bytes() == old_archive
    x.launch.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["archive", "ledger", "positions", "wal", "receipt"])
async def test_unproven_pending_reentry_stays_frozen(closed_river, invalid):
    x = closed_river
    paper_budget.reserve(x.root, TICKER, 1000, fund_from_safe=True)
    if invalid == "archive":
        x.archive.unlink()
    elif invalid == "ledger":
        with sqlite3.connect(paper_budget.database(x.root)) as db:
            db.execute("UPDATE events SET amount='995' WHERE kind='return' AND ticker=?", (TICKER,))
    elif invalid == "positions":
        x.wallet["positions"][f"{TICKER}_SHORT"] = 1
        x.save(x.wp, x.wallet)
    elif invalid == "wal":
        x.sp.with_suffix(".json.funding_intent").touch()
    else:
        x.config["paper_safe_credits"].clear()
        x.save(x.root / "config.json", x.config)
        x.config["paper_safe_credits"][f"paper:{TICKER}:{x.state['started_at']}:3"] = 30.14
    before = x.events(), x.sp.read_bytes(), x.wp.read_bytes()
    with pytest.raises((OSError, ValueError)):
        await manager.start_bot(TICKER, True, x.config)
    assert (x.events(), x.sp.read_bytes(), x.wp.read_bytes()) == before
    assert paper_budget.ticker_history(x.root, TICKER)["active_session"] is None
    x.launch.assert_not_awaited()


@pytest.mark.asyncio
async def test_existing_pm2_worker_blocks_terminal_reset(closed_river):
    x = closed_river
    paper_budget.reserve(x.root, TICKER, 1000, fund_from_safe=True)
    x.running.return_value = {f"p_{TICKER}": {}}
    before = x.events(), x.sp.read_bytes(), x.wp.read_bytes()
    await manager.start_bot(TICKER, True, x.config)
    assert (x.events(), x.sp.read_bytes(), x.wp.read_bytes()) == before
    x.launch.assert_not_awaited()
