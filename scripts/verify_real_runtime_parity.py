"""Offline REAL strategy replay with independent exchange facts and synthetic funding."""
import ast
from contextlib import nullcontext
import asyncio
from copy import deepcopy
from decimal import Decimal as D
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import funding
from core.main import rebalance_loop
from core.real_allocation import prepare
from scripts.parity_funding import funding_delivery_offset_ms
from scripts.verify_runtime_parity import EndReplay, ReplayFailure, Quiet, Notifier, isolated_reserve_store


class Exchange:
    """Immediate market fills; private trade facts are independent of the shadow wallet."""
    api_key, testnet, client = 'offline-replay-no-exchange-credentials', False, True

    def __init__(self, ticker, prices, stamps, index, capital, reserve, targets, archive_applied=False,
                 funding_model='legacy_constant', funding_rates=None, clock=None,
                 delivery_offset=funding_delivery_offset_ms()):
        self.ticker, self.prices, self.stamps, self.index = ticker, prices, stamps, index
        self.clock = clock
        self.delivery_offset = delivery_offset
        self.wallet = D(str(capital)) + D(str(reserve))
        self.targets = targets
        self.archive_applied = archive_applied
        self.funding_model = funding_model
        self.funding_rates = funding_rates
        self.positions = {leg: [D(0), D(0)] for leg in ('LONG', 'SHORT')}
        self.orders, self.trades, self.fills, self.income = {}, {}, [], []
        self.funding_bar = -1
        self.futures_client = SimpleNamespace(futures_create_order=self.create_order)

    def price(self):
        return D(str(self.prices[self.index[0]]))

    def create_order(self, **params):
        assert params['symbol'] == self.ticker and params['type'] == 'MARKET'
        leg, side = params['positionSide'], params['side']
        qty, price = D(params['quantity']), self.price() * (D('1.0005') if side == 'BUY' else D('.9995'))
        old, entry = self.positions[leg]
        reduction = (leg == 'LONG' and side == 'SELL') or (leg == 'SHORT' and side == 'BUY')
        pnl = D(0)
        if reduction:
            assert 0 < qty <= old, (qty, old)
            pnl = qty * (price-entry) * (1 if leg == 'LONG' else -1)
            self.positions[leg] = [old-qty, entry if old > qty else D(0)]
        else:
            self.positions[leg] = [old+qty, (old*entry+qty*price)/(old+qty)]
        fee = qty*price*D('.0004')
        self.wallet += pnl-fee
        identity = len(self.orders)+1
        result = dict(orderId=identity, status='FILLED', executedQty=str(qty), avgPrice=str(price),
                      clientOrderId=params.get('newClientOrderId', ''))
        self.orders[identity] = result
        self.trades[identity] = [dict(qty=str(qty), price=str(price), realizedPnl=str(pnl),
                                      commission=str(fee), commissionAsset='USDT')]
        self.fills.append(dict(bar=self.index[0], symbol=f'{self.ticker}_{leg}', side=side,
                               qty=str(qty), price=str(price), pnl=str(pnl), commission=str(fee), order_id=identity))
        return dict(result)

    async def ioc_commission_bound(self, symbol):
        if symbol != self.ticker:
            raise ValueError("Wrong simulated symbol")
        return D(".0004")

    async def short_ioc_price_cap(self, symbol):
        if symbol != self.ticker:
            raise ValueError("Wrong simulated symbol")
        return self.price() * D(".9995")

    @staticmethod
    def _expired():
        return {"status": "EXPIRED", "executedQty": "0"}

    async def place_ioc_order(self, symbol, side, qty, price, position_side, client_order_id):
        return await self.place_fee_bounded_ioc_order(
            symbol, side, qty, price, position_side, client_order_id, D(".0004"))

    async def place_fee_bounded_ioc_order(self, symbol, side, qty, price, leg, client_id, fee):
        if fee < await self.ioc_commission_bound(symbol):
            raise ValueError("Simulated taker fee exceeds bound")
        if side == "SELL" and leg == "SHORT":
            raise ValueError("SHORT expansion requires the two-sided simulated price bound")
        execution = self.price() * (D("1.0005") if side == "BUY" else D(".9995"))
        if (side == "BUY" and execution > price) or (side == "SELL" and execution < price):
            return self._expired()
        return self.create_order(symbol=symbol, side=side, quantity=str(qty), positionSide=leg,
                                 newClientOrderId=client_id, type="MARKET")

    async def place_price_and_fee_bounded_short_ioc(self, symbol, qty, floor, ceiling, client_id, fee):
        if fee < await self.ioc_commission_bound(symbol):
            raise ValueError("Simulated taker fee exceeds bound")
        execution = await self.short_ioc_price_cap(symbol)
        if not floor <= execution <= ceiling:
            return self._expired()
        return self.create_order(symbol=symbol, side="SELL", quantity=str(qty), positionSide="SHORT",
                                 newClientOrderId=client_id, type="MARKET")

    async def get_order_status(self, symbol, identity): return dict(self.orders[int(identity)])
    async def get_order_trades(self, symbol, identity): return deepcopy(self.trades[int(identity)])
    async def get_open_orders(self, *args, **kwargs): return []
    async def get_hedge_mode(self): return True
    async def set_leverage(self, *args, **kwargs): pass
    async def set_margin_type(self, *args, **kwargs): pass
    async def get_commission_rates(self, *args): return {'takerCommissionRate': '.0004'}
    async def get_mark_prices(self, *args): return {self.ticker: float(self.price())}
    async def get_futures_prices(self, *args): return await self.get_mark_prices()

    async def get_positions(self):
        return {f'{self.ticker}_{leg}': dict(qty=float(qty if leg == 'LONG' else -qty), entry_price=float(entry))
                for leg, (qty, entry) in self.positions.items()}

    async def get_position_risk(self): return await self.get_positions()

    async def get_usdt_account(self):
        margin = sum(qty*entry/D(str(self.targets[f'BASE_{leg}']['leverage']))
                     for leg, (qty, entry) in self.positions.items())
        return dict(wallet=str(self.wallet), available=str(self.wallet-margin))

    async def get_margin_ratio(self):
        unrealized = sum(qty*(self.price()-entry)*(1 if leg == 'LONG' else -1)
                         for leg, (qty, entry) in self.positions.items())
        maintenance = sum(qty*self.price()*D('.004') for qty, _ in self.positions.values())
        equity = self.wallet+unrealized
        return dict(margin_ratio=float(equity/maintenance) if maintenance else float('inf'),
                    total_wallet_balance=float(self.wallet), total_margin_balance=float(equity),
                    total_maint_margin=float(maintenance))

    async def get_exchange_info(self):
        return {'symbols': [{'symbol': self.ticker, 'quoteAsset': 'USDT', 'marginAsset': 'USDT',
            'orderTypes': ['MARKET', 'LIMIT'], 'timeInForce': ['IOC'], 'filters': [
            {'filterType': 'PRICE_FILTER', 'tickSize': '0.00000000000000000001'},
            {'filterType': 'LOT_SIZE', 'stepSize': '.001'}, {'filterType': 'MIN_NOTIONAL', 'notional': '5'}]}]}

    async def get_order_book(self, *args, **kwargs):
        return dict(bids=[[str(self.price()*D('.9995')), '1000000000000']],
                    asks=[[str(self.price()*D('1.0005')), '1000000000000']],
                    _fetched_at=self.clock() if self.clock else (int(self.stamps[self.index[0]])+60000)/1000)

    async def get_futures_klines(self, symbol, interval, limit):
        return [[int(self.stamps[j]), float(self.prices[j]), float(self.prices[j]), float(self.prices[j]),
                 float(self.prices[j]), 1]
                for j in range(max(0, self.index[0]-limit+2), min(len(self.prices), self.index[0]+2))]

    async def get_funding_income(self, symbol, since, until):
        if self.funding_model == 'disabled':
            return []
        if self.funding_rates is not None:
            previous_count = len(self.income)
            for row in self.funding_rates.due(int(self.stamps[self.index[0]])):
                amount = self.funding_rates.amount(row, self.positions['LONG'][0], self.positions['SHORT'][0])
                self.wallet += amount
                self.income.append(dict(symbol=symbol, incomeType='FUNDING_FEE', asset='USDT',
                    tranId=row['fundingTime'], time=row['fundingTime']+self.delivery_offset,
                    income=str(amount)))
            return [r for r in self.income[-max(2, len(self.income)-previous_count):]
                    if since < r['time'] <= until and D(r['income']) != 0]
        if self.funding_bar != self.index[0]:
            amount = -sum(qty*self.price() for qty, _ in self.positions.values())*D('.0002')/1440
            self.wallet += amount
            self.income.append(dict(symbol=symbol, incomeType='FUNDING_FEE', asset='USDT',
                tranId=self.index[0]+1, time=int(self.stamps[self.index[0]])+60000, income=str(amount)))
            self.funding_bar = self.index[0]
        rows = self.income[-2:] if self.archive_applied else self.income
        return [r for r in rows if since < r['time'] <= until and D(r['income']) != 0]


class ReplayLogger(Quiet):
    def __init__(self):
        self.cash_blocks = 0

    def error(self, message, *args, **kwargs):
        if message.startswith('Cash invariant violation active: blocked '):
            self.cash_blocks += 1
            return
        raise ReplayFailure(str((message, *args)))


async def replay(config_path, feather, count, archive_applied=False, memory_reserve_store=False, native_persistence=False,
                 funding_rates=None, virtual_clock=False):
    if native_persistence and memory_reserve_store:
        raise ValueError('Native persistence cannot use a memory reserve store')
    config = json.loads(config_path.read_text())
    ticker = feather.stem.split('_')[0]
    assert ticker.isascii() and ticker.isalnum() and ticker == ticker.upper() and ticker.endswith('USDT')
    assert config.get('funding_model') in ('legacy_constant', 'disabled', 'signed_actual')
    assert (config.get('funding_model') == 'signed_actual') == (funding_rates is not None)
    config.update(base_ticker=ticker, paper_mode=False, max_bots=9, paper_mode_bots=8, telegram_enabled=False)
    initial_siphon_receipts = set(config.get('siphoning_credits', {}))
    frame = pd.read_feather(feather).iloc[:count]
    prices = frame.close.to_numpy()
    stamps = pd.to_datetime(frame.time, utc=True).dt.as_unit('ms').astype('int64').to_numpy()
    assert len(frame) == count and np.all(np.diff(stamps) == 60000)
    index, curve = [0], np.full(count, np.nan)
    portfolio = config['portfolios'][0]
    capital = portfolio['initial_capital']
    exchange = Exchange(ticker, prices, stamps, index, capital, portfolio['cash_reserve_usdt'],
                        portfolio['targets'], archive_applied, config.get('funding_model'), funding_rates,
                        clock=lambda: current(), delivery_offset=funding_delivery_offset_ms(virtual_clock))
    totals = dict(cycles=0, stops=0)
    session_start = [0]
    # SAFE already credited to the external account margin by a verified earlier session, and
    # the amount waiting for the clean restart of the session that just closed.
    credited_safe, pending_safe = [D(0)], [D(0)]

    def reported_tpv():
        """Account wealth: the live bot book plus SAFE held in the external account margin.

        The session's own ``siphoning_reserve`` is already inside ``last_tpv`` until the restart
        clears it, so the credited SAFE is only added after that reset and never counted twice.
        """
        return float(D(str(docs[strategy]['last_tpv'])) + credited_safe[0])
    runtime_logger = ReplayLogger()
    minimum_cash, minimum_virtual = [D(str(capital))], [D(0)]
    docs, sessions, archived = {}, [], {}
    trace = []
    real_sleep = asyncio.sleep
    poll_phase = [0]
    poll_counts = dict(premature=0, valid=0)
    skipped = [0]
    clock_offsets = (1000, 6000) if virtual_clock else (0, 0)
    from core import storage
    native_boundary = funding.save_funding_boundary

    def current(): return (int(stamps[min(index[0], count-1)])+60000+clock_offsets[poll_phase[0]])/1000

    async def load(path, default=None):
        if native_persistence and str(path) in docs:
            return storage.safe_load_json_sync(str(path),default)
        return deepcopy(docs.get(str(path), default))

    async def save(path, value):
        if native_persistence and str(path) in docs:
            storage.safe_save_json_sync(str(path),value)
        if str(path) in docs: docs[str(path)] = deepcopy(value)

    def boundary(sp, wp, state, wallet, journal, halt):
        native_boundary(sp,wp,state,wallet,journal,halt)
        for row in state['funding_journal']:
            if row['status'] == 'applied':
                assert archived.setdefault(row['event_id'], row) == row
        docs[str(sp)], docs[str(wp)] = deepcopy(state), deepcopy(wallet)

    def memory_atomic(path, value):
        docs[str(path)] = deepcopy(value)

    def update_config(path, updater): return updater(config)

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

    with (nullcontext(tempfile.mkdtemp(prefix='native-real-',dir=config_path.parent)) if native_persistence
          else tempfile.TemporaryDirectory(prefix='agt-real-replay-', ignore_cleanup_errors=True)) as temporary:
        root = Path(temporary)
        (root/'core').mkdir()
        sp, wp = root/f'core/real_state_{ticker}.json', root/f'core/shadow_state_{ticker}.json'
        strategy, wallet_path = str(sp), str(wp)
        with patch('core.real_allocation.time.time', new=lambda: current()-1):
            await prepare(exchange, root, ticker, config)
        docs.update({strategy: json.loads(sp.read_text()), wallet_path: json.loads(wp.read_text())})
        source = ROOT/'supervisor/swarm_manager.py'
        function = next(n for n in ast.parse(source.read_text(encoding='utf-8')).body
                        if isinstance(n, ast.AsyncFunctionDef) and n.name == 'reset_bot_state_files')
        namespace = dict(BASE_PATH=root, CORE_PATH=root/'core', math=math, os=os, shutil=shutil,
                         time=time, logger=Quiet(), safe_load_json=load, Decimal=D)
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)

        async def advance(seconds):
            if seconds == 86400: raise ReplayFailure(f'REAL quarantine at bar {index[0]}: {docs[strategy]}')
            if Path(sys._getframe(1).f_code.co_filename).resolve() == ROOT/'core/executor.py':
                await real_sleep(0)
                return
            if virtual_clock and poll_phase[0] == 0:
                poll_phase[0] = 1
                await real_sleep(0)
                return
            if virtual_clock: poll_phase[0] = 0
            if docs[strategy].get('strategy_bar_ms') != int(stamps[index[0]]):
                if seconds in (.3, .5, 1):
                    await real_sleep(0)
                    return
                raise ReplayFailure(f'Unexpected REAL delay {seconds} at bar {index[0]}')
            curve[index[0]] = reported_tpv()
            state, wallet = docs[strategy], docs[wallet_path]
            if 246500 <= index[0] <= 246900:
                trace.append(dict(bar=index[0], state={key:deepcopy(state.get(key)) for key in
                    ('virt_debt', 'share_trail', 'velocity_cooldown_bars', 'rebalance_preferred_side', 'last_rebalance_price', 'rebalance_cycles', 'cash_invariant_violation')},
                    wallet={key:deepcopy(wallet.get(key)) for key in ('balance', 'positions', 'long_entry_price', 'short_entry_price')}))
            virtual = D(str(state.get('virt_debt', 0)))
            cash = D(str(wallet['balance']))-virtual-sum(D(str(wallet['positions'].get(f'{ticker}_{leg}', 0)))*D(str(wallet.get(f'{leg.lower()}_entry_price', 0)))/D(str(portfolio['targets'][f'BASE_{leg}']['leverage'])) for leg in ('LONG', 'SHORT'))
            minimum_cash[0], minimum_virtual[0] = min(minimum_cash[0], cash), min(minimum_virtual[0], virtual)
            index[0] += 1
            if index[0] % 50000 == 0: print(f'REAL replay: {index[0]}/{count} bars', flush=True)
            if index[0] >= count: raise EndReplay()
            await real_sleep(0)

        def finish():
            state = docs[strategy]
            totals['cycles'] += state['rebalance_cycles']
            sessions.append(dict(bar=index[0], tpv=state['last_tpv'], funding=state.get('funding_paid', 0),
                                 reason=state.get('stop_reason'), cycles=state['rebalance_cycles'],start_bar=session_start[0]))

        runtime_config_path=root/'config.json' if native_persistence else config_path
        with (nullcontext() if native_persistence else patch('core.funding.atomic_save_json', new=memory_atomic)), \
             isolated_reserve_store(config, memory_reserve_store, root if native_persistence else None) as (settle, credit_safe), patch('core.funding_store.settle', new=settle), \
               patch('core.main.time.time', new=current), patch('core.main.asyncio.sleep', new=advance), \
               (nullcontext() if virtual_clock else patch('core.backtest_rules.MINUTE_FINALIZE_MARGIN_MS', 0)), \
               (patch('core.backtest_rules.strategy_minutes', new=strategy_minutes_checked) if virtual_clock else nullcontext()), \
               patch('core.main.TelegramNotifier', new=lambda *a, **kw: Notifier()), \
             patch('core.main.load_json', new=load), patch('core.main.save_json', new=save), \
             patch('core.main.safe_load_json_sync', new=storage.safe_load_json_sync if native_persistence else lambda *a, **kw: config), \
             patch('core.storage.update_json_sync', new=update_config), \
             patch('core.funding.save_funding_boundary', new=boundary), \
             patch('core.main.self_kill_pm2', new=noop), patch('core.main.emit_signal', new=lambda *a, **kw: None):
            while index[0] < count:
                for path in (strategy, wallet_path):
                    Path(path).write_text(json.dumps(docs[path]), encoding='utf-8')
                try:
                    await rebalance_loop(exchange, str(runtime_config_path), strategy, wallet_path, runtime_logger,
                                         ticker_override=ticker, paper_mode_override=False)
                except EndReplay:
                    finish()
                    break
                except ReplayFailure as error:
                    failure = dict(status='BLOCKED', mode='SIMULATED_REAL', ticker=ticker, bar=index[0],
                        bar_utc=str(pd.Timestamp(int(stamps[index[0]]), unit='ms', tz='UTC')),
                        error=str(error), fills=exchange.fills, funding_income=exchange.income,
                        state=docs[strategy], wallet=docs[wallet_path],
                        config_sha256=hashlib.sha256(config_path.read_bytes()).hexdigest(),
                        data_sha256=hashlib.sha256(feather.read_bytes()).hexdigest())
                    (config_path.parent/'real_failure.json').write_text(json.dumps(failure, indent=2), encoding='utf-8')
                    raise
                state, wallet = docs[strategy], docs[wallet_path]
                assert state.get('live_close', {}).get('status') == 'complete'
                assert all(q == 0 for q in wallet['positions'].values())
                assert all(q == 0 for q, _ in exchange.positions.values())
                # supervisor work: SAFE is credited to the external margin once the terminal close
                # is verified flat (supervisor/swarm_manager.py siphon signal handler); the clean
                # restart then clears the session reserve, so the credited amount leaves the bot book exactly once.
                if state.get('stop_reason') == 'siphon':
                    assert state.get('trailing_stop_triggered') and not state.get('startup_blocked')
                    assert not state.get('rebalance_inflight') and not (state.get('funding_halt') or {}).get('active')
                    if credit_safe('real', ticker, state):
                        pending_safe[0] += D(str(state['siphon_amount']))
                finish()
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
                # Confirmed REAL cash is stored as an exact decimal string.
                # Decode once and pass the same numeric type as the supervisor.
                restart_cash = D(str(wallet['balance']))
                if not restart_cash.is_finite():
                    raise ReplayFailure("Invalid confirmed cash at simulated REAL restart")
                if target >= count or restart_cash < D(5):
                    skipped[0] += count-target
                    curve[start:] = reported_tpv()
                    break
                await namespace['reset_bot_state_files'](ticker, False, config, capital_override=float(restart_cash))
                credited_safe[0] += pending_safe[0]
                pending_safe[0] = D(0)
                session_start[0] = index[0]
        assert np.all(np.isfinite(curve))
        clock = None
        if virtual_clock:
            from core import backtest_rules
            processed = count-skipped[0]
            assert poll_counts['premature'] == poll_counts['valid'] == processed, dict(poll_counts, processed=processed)
            clock = dict(margin_ms=backtest_rules.MINUTE_FINALIZE_MARGIN_MS, offsets_ms=list(clock_offsets),
                         file_rows=count, processed_bars=processed, skipped_bars=skipped[0], **poll_counts)
        peak = np.maximum(np.maximum.accumulate(curve), capital)
        return dict(totals, ticker=ticker, mode='SIMULATED_REAL', bars=count, fills=len(exchange.fills),
            funding=float(-sum(D(row['income']) for row in exchange.income)),
            funding_events=len(archived),
            journal_adapter='native_sqlite_archive' if native_persistence else 'core_sqlite_archive_with_memory_json',
            persistence_adapter='native_json_wal' if native_persistence else 'isolated',
            persistence_root=str(root) if native_persistence else None,
            reserve_store_adapter='sqlite_memory' if memory_reserve_store else 'sqlite_disk',
            cash_guard_block_messages=runtime_logger.cash_blocks,
            min_cash=str(minimum_cash[0]), min_virtual=str(minimum_virtual[0]),
            funding_reserve=config['portfolios'][0]['cash_reserve_usdt'],
            safe_credited=str(sum((D(str(amount)) for key, amount in config.get('siphoning_credits', {}).items()
                                   if key not in initial_siphon_receipts and key.startswith(f'real:{ticker}:')), D(0))),
            final_tpv=float(curve[-1]), profit_pct=float((curve[-1]/capital-1)*100),
            max_dd_pct=float(np.max((peak-curve)/peak)*100), positions=docs[wallet_path]['positions'],
            config_sha256=hashlib.sha256(config_path.read_bytes()).hexdigest(),
            data_sha256=hashlib.sha256(feather.read_bytes()).hexdigest(),
            _curve=curve.tolist(), _fills=exchange.fills, _sessions=sessions,
            _funding=exchange.income, _funding_receipts=list(archived.values()), _trace=trace,
            final_state=docs[strategy], final_wallet=docs[wallet_path],
            exchange_account_wallet=str(exchange.wallet),
            funding_rate_observations=funding_rates.observations if funding_rates else [], _clock=clock)


if __name__ == '__main__':
    result = asyncio.run(replay(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), '--archive-applied' in sys.argv[5:], '--memory-reserve-store' in sys.argv[5:], '--native-persistence' in sys.argv[5:]))
    output = Path(sys.argv[4])
    for key in ('_curve', '_fills', '_sessions', '_funding', '_funding_receipts', '_trace', '_clock'):
        output.with_name(output.stem+key+'.json').write_text(json.dumps(result.pop(key)), encoding='utf-8')
    output.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))
