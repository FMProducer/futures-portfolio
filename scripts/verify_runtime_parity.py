"""Offline runtime replay; exchange and persistence are isolated test adapters."""
import ast
import asyncio
from copy import deepcopy
from decimal import Decimal as D
import hashlib
import json
import logging
from pathlib import Path
import sys
import time
import tempfile
from contextlib import contextmanager, ExitStack, nullcontext, closing
import builtins
import io
import sqlite3
from unittest.mock import patch

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import funding, siphoning
from core.main import rebalance_loop


class EndReplay(BaseException):
    pass


class ReplayFailure(BaseException):
    pass


class Quiet:
    def __getattr__(self, name):
        if name == 'error':
            return lambda *args, **kwargs: (_ for _ in ()).throw(ReplayFailure(str(args)))
        return lambda *args, **kwargs: None


class Notifier:
    async def send_message(self, *args, **kwargs): pass
    async def send_alert(self, *args, **kwargs): pass
    async def send_status(self, *args, **kwargs): pass
    async def close(self): pass


@contextmanager
def isolated_reserve_store(config, memory=False, directory=None):
    """Exercise the real SQLite ledger without modifying the replay input configuration."""
    from core import funding_store
    original = funding_store.settle
    original_archive, original_lookup = funding_store.archive_events, funding_store.archived_event
    with (tempfile.TemporaryDirectory() if directory is None else nullcontext(str(directory))) as location:
        path = Path(location) / 'config.json'
        path.write_text(json.dumps(config), encoding='utf-8')

        snapshot = [deepcopy(config)]
        original_open = builtins.open
        original_save = __import__('core.storage', fromlist=['_atomic_save_json'])._atomic_save_json

        def read(file, *args, **kwargs):
            return io.StringIO(json.dumps(snapshot[0])) if str(file) == str(path) else original_open(file, *args, **kwargs)

        def save(file, value, **kwargs):
            if str(file) == str(path):
                snapshot[0] = deepcopy(value)
            else:
                original_save(file, value, **kwargs)

        def settle(_path, mode, symbol, event):
            result = original(str(path), mode, symbol, event)
            saved = snapshot[0] if memory else json.loads(path.read_text(encoding='utf-8'))
            for key in funding_store.KEYS:
                if key in saved['portfolios'][0]:
                    config['portfolios'][0][key] = saved['portfolios'][0][key]
            config.pop('funding_reserve_receipts', None)
            config['funding_reserve_totals'] = saved.get('funding_reserve_totals', {})
            config['funding_reserve_checkpoint'] = saved.get('funding_reserve_checkpoint')
            return result

        def credit_safe(mode, ticker, state):
            """Credit SAFE into the isolated store once; the live config only mirrors it."""
            saved = snapshot[0] if memory else json.loads(path.read_text(encoding='utf-8'))
            if not siphoning.credit_reserve(saved, mode, ticker, state):
                return False
            from core import storage
            storage._atomic_save_json(path, saved)
            for key in funding_store.KEYS:
                if key in saved['portfolios'][0]:
                    config['portfolios'][0][key] = saved['portfolios'][0][key]
            config['siphoning_credits'] = saved.get('siphoning_credits', {})
            config['paper_safe_credits'] = saved.get('paper_safe_credits', {})
            return True

        with ExitStack() as stack:
            stack.enter_context(patch('core.funding_store.archive_events',
                                      new=lambda _path, *args: original_archive(str(path), *args)))
            stack.enter_context(patch('core.funding_store.archived_event',
                                      new=lambda _path, *args, **kwargs: original_lookup(str(path), *args, **kwargs)))
            if memory:
                class Connection(sqlite3.Connection):
                    def close(self): pass
                db = sqlite3.connect(':memory:', factory=Connection, check_same_thread=False)
                stack.callback(sqlite3.Connection.close, db)
                with closing(funding_store.connect(path)) as source:
                    source.backup(db)
                stack.enter_context(patch('core.funding_store.connect', new=lambda *a, **kw: db))
                stack.enter_context(patch('core.funding_store.FileLock', new=lambda *a, **kw: nullcontext()))
                stack.enter_context(patch('core.storage._atomic_save_json', new=save))
                stack.enter_context(patch('builtins.open', new=read))
            yield settle, credit_safe


async def replay(config_path, feather, count, memory_reserve_store=False, native_persistence=False,
                 funding_rates=None, virtual_clock=False):
    if native_persistence and memory_reserve_store:
        raise ValueError('Native persistence cannot use a memory reserve store')
    config = json.loads(config_path.read_text())
    assert (config.get('funding_model') == 'signed_actual') == (funding_rates is not None)
    ticker = feather.stem.split('_')[0]
    if not ticker.isascii() or not ticker.isalnum() or ticker != ticker.upper() or not ticker.endswith('USDT'):
        raise ValueError('Replay history filename must identify a USDT ticker')
    config.update(base_ticker=ticker, paper_mode=True)
    initial_safe_receipts = set(config.get('paper_safe_credits', {}))
    frame = pd.read_feather(feather).iloc[:count]
    prices = frame.close.to_numpy()
    stamps = pd.to_datetime(frame.time, utc=True).dt.as_unit('ms').astype('int64').to_numpy()
    assert len(frame) == count and np.all(np.diff(stamps) == 60000)
    index = [0]
    capital = config['portfolios'][0]['paper_initial_capital']
    state_root = Path(tempfile.mkdtemp(prefix='native-paper-' if native_persistence else 'isolated-paper-',
                                    dir=config_path.parent))
    state_root.mkdir(parents=True, exist_ok=True)
    paths = [str(state_root / n) for n in [f'paper_state_{ticker}.json', f'paper_shadow_{ticker}.json']]
    strategy, wallet_path = paths
    docs = {strategy: {'base_ticker': ticker, 'initial_tpv': capital, 'reference_tpv': capital,
                       'tpv_ath': capital, 'last_tpv': capital, 'last_profit': 0.0,
                       'started_at': float(stamps[0]/1000-1), 'rebalance_cycles': 0,
                       'virt_qty': 0, 'virt_debt': 0, 'siphoning_reserve': 0,
                       'funding_model': config.get('funding_model', 'legacy_constant')},
            wallet_path: {'base_ticker': ticker, 'balance': capital,
                          'positions': {f'{ticker}_LONG': 0, f'{ticker}_SHORT': 0},
                          'long_entry_price': 0, 'short_entry_price': 0}}
    from core import storage
    native_boundary = funding.save_funding_boundary
    runtime_config_path = state_root/'config.json' if native_persistence else config_path
    if native_persistence:
        for path, value in docs.items():
            storage.safe_save_json_sync(path, value)
    curve = np.full(count, np.nan)
    totals = {'cycles': 0, 'funding': 0., 'fills': 0, 'stops': 0}
    seen, fills = set(), []
    skipped = [0]
    archived_funding = {}
    minimum_cash, minimum_virtual = [D(str(capital))], [D(0)]
    trace = []
    sessions = []
    session_start = [0]
    # SAFE already credited by a verified earlier session, and
    # the amount waiting for the clean restart of the session that just closed.
    credited_safe, pending_safe = [D(0)], [D(0)]

    def reported_tpv():
        """Account wealth: the live bot book plus separately held SAFE.

        The session's own ``siphoning_reserve`` is already inside ``last_tpv`` until the restart
        clears it, so the credited SAFE is only added after that reset and never counted twice.
        """
        return float(D(str(docs[strategy]['last_tpv'])) + credited_safe[0])

    def record_wallet(wallet):
        for identity, receipt in wallet.get('share_fill_receipts', {}).items():
            if identity not in seen:
                seen.add(identity)
                fills.append(dict(receipt, bar=index[0]))

    def current():
        return (int(stamps[min(index[0], count-1)]) + 60000 + clock_offsets[poll_phase[0]]) / 1000

    async def load(path, default=None):
        if native_persistence and str(path) in docs:
            value = storage.safe_load_json_sync(str(path), default)
        else:
            value = deepcopy(docs.get(str(path), default))
        if str(path) == strategy and value is not None:
            value['funding_model'] = config.get('funding_model', 'legacy_constant')
        return value

    async def save(path, value):
        if native_persistence and str(path) in docs:
            storage.safe_save_json_sync(str(path), value)
        if str(path) in docs:
            docs[str(path)] = deepcopy(value)
            if str(path) == wallet_path:
                record_wallet(value)

    def boundary(sp, wp, state, wallet, journal, halt):
        native_boundary(sp, wp, state, wallet, journal, halt)
        applied = [row for row in state['funding_journal'] if row['status'] == 'applied']
        for row in applied:
            assert archived_funding.setdefault(row['event_id'], row) == row
        docs[sp], docs[wp] = deepcopy(state), deepcopy(wallet)
        record_wallet(wallet)

    def memory_atomic(path, value):
        docs[str(path)] = deepcopy(value)

    real_sleep = asyncio.sleep
    poll_phase = [0]
    poll_counts = dict(premature=0, valid=0)
    sleep_sites = {}
    clock_offsets = (1000, 6000) if virtual_clock else (0, 0)

    async def advance(seconds):
        if virtual_clock:
            site = sys._getframe(1).f_lineno
            sleep_sites[site] = sleep_sites.get(site, 0) + 1
        if virtual_clock and poll_phase[0] == 0:
            poll_phase[0] = 1
            await real_sleep(0)
            return
        if virtual_clock:
            poll_phase[0] = 0
        if seconds == 86400:
            raise ReplayFailure('Unexpected quarantine or terminal zombie')
        curve[index[0]] = reported_tpv()
        state, wallet = docs[strategy], docs[wallet_path]
        if 246500 <= index[0] <= 246900:
            trace.append(dict(bar=index[0], state={key:deepcopy(state.get(key)) for key in
                ('virt_debt', 'share_trail', 'velocity_cooldown_bars', 'rebalance_preferred_side', 'last_rebalance_price', 'rebalance_cycles', 'cash_invariant_violation')},
                wallet={key:deepcopy(wallet.get(key)) for key in ('balance', 'positions', 'long_entry_price', 'short_entry_price')}))
        virtual = D(str(state.get('virt_debt', 0)))
        cash = D(str(wallet['balance']))-virtual-sum(D(str(wallet['positions'].get(f'{ticker}_{leg}', 0)))*D(str(wallet.get(f'{leg.lower()}_entry_price', 0)))/D(str(config['portfolios'][0]['targets'][f'BASE_{leg}']['leverage'])) for leg in ('LONG', 'SHORT'))
        minimum_cash[0], minimum_virtual[0] = min(minimum_cash[0], cash), min(minimum_virtual[0], virtual)
        index[0] += 1
        if index[0] % 50000 == 0:
            print(f'PAPER replay: {index[0]}/{count} bars', flush=True)
        if index[0] >= count:
            raise EndReplay()
        await real_sleep(0)

    class Connector:
        async def get_exchange_info(self):
            return {'symbols': [{'symbol': ticker, 'filters': [
                {'filterType': 'LOT_SIZE', 'stepSize': '.001'}, {'filterType': 'MIN_NOTIONAL', 'notional': '5'}]}]}

        async def get_mark_prices(self, *args): return {ticker: float(prices[index[0]])}
        async def get_futures_prices(self, *args): return {ticker: float(prices[index[0]])}

        async def get_futures_klines(self, symbol, interval, limit):
            return [[int(stamps[j]), float(prices[j]), float(prices[j]), float(prices[j]), float(prices[j]), 1]
                    for j in range(max(0, index[0]-limit+2), min(count, index[0]+2))]

    source = ROOT / 'supervisor/swarm_manager.py'
    tree = ast.parse(source.read_text(encoding='utf-8'))
    function = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'reset_bot_state_files')
    import math, os, shutil
    namespace = dict(BASE_PATH=state_root, CORE_PATH=Path(strategy).parent,
                     math=math, os=os, shutil=shutil, time=time, logger=Quiet(), safe_load_json=load)
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)

    def finish_session():
        state, wallet = docs[strategy], docs[wallet_path]
        sessions.append(dict(bar=index[0], tpv=state['last_tpv'], funding=state.get('funding_paid', 0),
                             reason=state.get('stop_reason'), cycles=state['rebalance_cycles'],start_bar=session_start[0]))
        totals['cycles'] += state['rebalance_cycles']
        totals['funding'] += float(state.get('funding_paid', 0))
        totals['fills'] += sum(float(r.get('qty', 0)) > 0 for r in wallet.get('share_fill_receipts', {}).values())

    async def noop(*args, **kwargs): pass

    if virtual_clock:
        from core import backtest_rules
        original_minutes = backtest_rules.strategy_minutes

        async def strategy_minutes_checked(connector, ticker, state, config, portfolio, now_ms, wallet=None, paper_mode=True):
            premature = int(now_ms) % 60000 < backtest_rules.MINUTE_FINALIZE_MARGIN_MS
            before = (deepcopy(state), deepcopy(wallet)) if premature else None
            result = await original_minutes(connector, ticker, state, config, portfolio, now_ms, wallet, paper_mode)
            if premature:
                if result or before != (state, wallet):
                    raise ReplayFailure(f'Premature poll mutated decision state at bar {index[0]}')
            poll_counts['premature' if premature else 'valid'] += 1
            return result

    from scripts.parity_funding import paper_funding_bridge
    # The default boundary-aligned clock needs the margin disabled; the opt-in virtual clock keeps
    # the real 5000ms margin and polls once before it and once after it for every bar.
    with paper_funding_bridge(funding_rates), \
         (nullcontext() if native_persistence else patch('core.funding.atomic_save_json', new=memory_atomic)), \
         isolated_reserve_store(config, memory_reserve_store, state_root if native_persistence else None) as (settle, credit_safe), patch('core.funding_store.settle', new=settle), \
          patch('core.main.time.time', new=current), patch('core.main.asyncio.sleep', new=advance), \
          (nullcontext() if virtual_clock else patch('core.backtest_rules.MINUTE_FINALIZE_MARGIN_MS', 0)), \
          (patch('core.backtest_rules.strategy_minutes', new=strategy_minutes_checked) if virtual_clock else nullcontext()), \
          patch('core.main.TelegramNotifier', new=lambda *a, **kw: Notifier()), patch('core.main.load_json', new=load), \
         patch('core.main.save_json', new=save), patch('core.main.safe_load_json_sync', new=storage.safe_load_json_sync if native_persistence else lambda *a, **kw: config), \
         patch('core.funding.save_funding_boundary', new=boundary), \
         patch('core.storage.update_json_sync', new=lambda path, updater: updater(config)), \
         patch('core.main.self_kill_pm2', new=noop), patch('core.main.emit_signal', new=lambda *a, **kw: None):
        while index[0] < count:
            try:
                await rebalance_loop(Connector(), str(runtime_config_path), strategy, wallet_path, Quiet(),
                                     ticker_override=ticker, paper_mode_override=True)
            except EndReplay:
                finish_session()
                break
            state, wallet = docs[strategy], docs[wallet_path]
            assert state.get('paper_close_complete') and all(q == 0 for q in wallet['positions'].values())
            # Mirror the supervisor's flat-only SAFE credit; restart removes it from the bot book.
            if state.get('stop_reason') == 'siphon':
                assert state.get('trailing_stop_triggered') and not state.get('startup_blocked')
                assert not state.get('rebalance_inflight') and not (state.get('funding_halt') or {}).get('active')
                if credit_safe('paper', ticker, state):
                    pending_safe[0] += D(str(state['siphon_amount']))
            finish_session()
            # only the equity trailing stop is a stop: the SAFE siphon closes a profitable session
            # and the BACKTEST trailing_stops metric counts trailing stops only
            if state.get('stop_reason') == 'equity_trailing_stop':
                totals['stops'] += 1
            if virtual_clock: poll_phase[0] = 0
            start = index[0]
            target = max(start+1, int(np.searchsorted(stamps, state['restart_not_before']*1000)))
            skipped[0] += target-start-1
            curve[start:min(target, count)] = reported_tpv()
            index[0] = target
            if target >= count or wallet['balance'] < 5:
                skipped[0] += count-target
                curve[start:] = reported_tpv()
                break
            await namespace['reset_bot_state_files'](ticker, True, config, capital_override=wallet['balance'])
            credited_safe[0] += pending_safe[0]
            pending_safe[0] = D(0)
            session_start[0] = index[0]
    assert np.all(np.isfinite(curve))
    clock = None
    if virtual_clock:
        from core import backtest_rules
        processed = count-skipped[0]
        assert poll_counts['premature'] == poll_counts['valid'] == processed, dict(poll_counts, processed=processed, sleep_sites=sleep_sites)
        clock = dict(margin_ms=backtest_rules.MINUTE_FINALIZE_MARGIN_MS, offsets_ms=list(clock_offsets),
                     file_rows=count, processed_bars=processed, skipped_bars=skipped[0],
                     sleep_sites=dict(sorted(sleep_sites.items())), **poll_counts)
    peak = np.maximum(np.maximum.accumulate(curve), capital)
    return dict(totals, ticker=ticker, mode='PAPER', final_tpv=float(curve[-1]), profit_pct=float((curve[-1]/capital-1)*100),
                max_dd_pct=float(np.max((peak-curve)/peak)*100), positions=docs[wallet_path]['positions'],
                bars=count, persistence_adapter='native_json_wal' if native_persistence else 'isolated',
                persistence_root=str(state_root) if native_persistence else None,
                reserve_store_adapter='sqlite_memory' if memory_reserve_store else 'sqlite_disk',
                min_cash=str(minimum_cash[0]), min_virtual=str(minimum_virtual[0]),
                funding_reserve=config['portfolios'][0].get('paper_account_free_margin', 0),
                safe_credited=str(sum((D(str(amount)) for key, amount in config.get('paper_safe_credits', {}).items()
                                       if key not in initial_safe_receipts and key.startswith(f'paper:{ticker}:')), D(0))),
                funding_events=len(archived_funding), _funding=list(archived_funding.values()), _trace=trace,
                _sessions=sessions, final_state=docs[strategy], final_wallet=docs[wallet_path],
                funding_rate_observations=funding_rates.observations if funding_rates else [],
                config_sha256=hashlib.sha256(config_path.read_bytes()).hexdigest(),
                data_sha256=hashlib.sha256(feather.read_bytes()).hexdigest(), _curve=curve.tolist(), _fills=fills, _clock=clock)


if __name__ == '__main__':
    result = asyncio.run(replay(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), '--memory-reserve-store' in sys.argv[5:], '--native-persistence' in sys.argv[5:]))
    for key in ('_curve', '_fills', '_funding', '_trace', '_sessions', '_clock'):
        output = Path(sys.argv[4])
        output.with_name(output.stem + key + '.json').write_text(json.dumps(result.pop(key)), encoding='utf-8')
    Path(sys.argv[4]).write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))
