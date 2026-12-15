from contextlib import closing
import ast
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import time

from supervisor.aggregator import StatusAggregator, OBS, QUEUE

import pytest


@pytest.mark.parametrize("state_counter", [False, True])
def test_paper_telegram_policy(state_counter):
    source=ast.parse((Path(__file__).resolve().parents[1] / "monitoring/telegram_sender.py").read_text(encoding="utf-8"))
    fn=next(n for n in source.body if isinstance(n,ast.FunctionDef) and n.name=="is_rebalance_start")
    ns={"re":re}
    exec(compile(ast.Module(body=[fn],type_ignores=[]), "<sender-filter>", "exec"), ns)
    filter_=ns[fn.name]
    assert filter_({"text":"🔄 <b>Rebalance #2 Starting</b>: <code>UAIUSDT</code>\nTPV: 1"})
    assert not filter_({"text":"<b>✅ Rebalance #2 Complete</b>: <code>UAIUSDT</code>"})
    assert not filter_({"text":"⚠️ <b>CRITICAL MARGIN</b>"} )
    assert not filter_({})
    w=next(n for n in source.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="worker")
    assert any(isinstance(n,ast.If) and ast.unparse(n.test)=="is_rebalance_start(data)"
               and any(isinstance(b,ast.Continue) for b in n.body) for n in ast.walk(w))
    now=time.time()
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        (root/OBS).parent.mkdir(parents=True)
        (root/"core/logs").mkdir(parents=True)
        cfg=root/"config.json"
        cfg.write_text('{"telegram_enabled": false, "telegram_summary_interval_min": 60}')
        state=root/"core/paper_state_UAIUSDT.json"
        log=root/"core/logs/paper_UAIUSDT.log"
        def setstate(t, cycles=1, start=now-100, attempts=()):
            row = dict(base_ticker="UAIUSDT",started_at=start,last_update=t,rebalance_cycles=cycles)
            if state_counter:
                row["cash_block_attempts"] = {"BASE_SHORT": list(attempts)}
            state.write_text(json.dumps(row))
        def logline(t):
            d=datetime.fromtimestamp(t)
            return f"{d:%Y-%m-%d %H:%M:%S},123 WARNING: ❌ SHORT BASE_SHORT execution status: SKIPPED. Message: Insufficient confirmed CASH\n"
        def observe(t,errors=()):
            with closing(sqlite3.connect(root/OBS)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS observations(ts REAL, summary TEXT)")
                db.execute("INSERT INTO observations VALUES (?, ?)",(t,json.dumps(dict(
                    system=dict(allocations=dict(UAIUSDT=1000),equity=8280,cash=983),
                    reported_cumulative_net=280,reported_closed_net=275,session_count=15,errors=errors))))
        messages=lambda:[json.loads(p.read_text(encoding="utf-8"))["text"] for p in (root/QUEUE).glob("msg_*.json")]
        agg=StatusAggregator(root)
        assert not agg.tick(now) and not (root/QUEUE).exists()
        cfg.write_text('{"telegram_enabled": true, "telegram_summary_interval_min": 60}')
        observe(now-200); setstate(now); log.write_text(logline(now-25)*2,encoding="utf-8")
        assert not agg.tick(now) and not messages()
        observe(now)
        assert agg.tick(now) and len(messages())==1
        assert "8,280.00" in messages()[0] and "1/1" in messages()[0]
        if state_counter:
            setstate(now, attempts=(now-25, now-2))
            log.write_text(logline(now-25), encoding="utf-8")
        else:
            log.write_text(logline(now-25)+logline(now-2),encoding="utf-8")
        assert not agg.tick(now) and len(messages())==2 and any("ребаланс #2" in m for m in messages())
        assert not StatusAggregator(root).tick(now+1) and len(messages())==2
        setstate(now+2,2)
        log.write_text(logline(now-25)+logline(now-2)+
                       f"{datetime.fromtimestamp(now):%Y-%m-%d %H:%M:%S},123 INFO: Rebalance #2 complete.\n",encoding="utf-8")
        assert not agg.tick(now+2) and len(messages())==2
        observe(now+3599); setstate(now+3599,2)
        assert not agg.tick(now+3599) and len(messages())==2
        observe(now+3600); setstate(now+3600,2)
        assert agg.tick(now+3600) and len(messages())==3
        observe(now+7200,["PM2 status unavailable"]); setstate(now+7200,2)
        assert not agg.tick(now+7200) and len(messages())==3
