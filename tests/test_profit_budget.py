import json
from decimal import Decimal as D
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core import profit_budget as pb
from core.calculator import PortfolioCalculator
from core.connector import BinanceConnector
from core.executor import PortfolioExecutor, financials_confirmed


def fill(identity, reduction, pnl=0, fee=0, qty=1, price=100, **extra):
    return dict(status='SUCCESS', execution_id=identity, type='LONG', symbol='TESTUSDT_LONG',
                side='SELL' if reduction else 'BUY', reduce_only=reduction, qty=qty,
                price=price, trade_pnl=pnl, commission=fee, **extra)


def test_only_confirmed_net_profit_survives_restart_and_is_not_credited_twice():
    book = {'balance': 1000000}
    assert pb.available(book) == 0
    pb.record_fill(book, fill('initial', False, fee=1), 3, initial_build=True)
    assert pb.balance(book) == -1
    sale = fill('sale', True, pnl=20, fee=1)
    pb.record_fill(book, sale, 3)
    assert pb.available(book) == 18
    book = json.loads(json.dumps(book))
    assert not pb.record_fill(book, sale, 3)
    assert pb.available(book) == 18
    with pytest.raises(ValueError, match='reconciliation'):
        pb.record_fill(book, dict(sale, trade_pnl=21), 3)
    pb.record_fill(book, fill('addition', False, fee=.5, qty=.45), 3)
    assert pb.available(book) == D('2.5')
    assert book['balance'] == 1000000
    assert not pb.ledger(book)['blocked']


def test_failure_and_returned_virtual_margin_do_not_create_profit():
    book = {}
    assert not pb.record_fill(book, dict(fill('failed', True, pnl=999), status='ERROR'), 3)
    pb.record_fill(book, dict(type='VIRTUAL_ORDER', status='SUCCESS', execution_id='release', diff_usdt=-500))
    assert pb.available(book) == 0
    pb.charge(book, D('2'))
    pb.record_fill(book, fill('sale', True, pnl=10, fee=1), 3)
    assert pb.available(book) == 7


def test_unconfirmed_fill_blocks_but_negative_profit_ledger_does_not():
    book = {}
    pb.record_fill(book, fill('unknown', True, pnl=999, financials_confirmed=False), 3, require_confirmed=True)
    assert pb.available(book) == 0 and pb.ledger(book)['blocked']
    book = {}
    pb.record_fill(book, fill('sale', True, pnl=10), 3)
    pb.record_fill(book, fill('bad-fee', False, qty=.3, fee=2), 3)
    assert pb.balance(book) == -2 and not pb.ledger(book)['blocked']


def test_internal_virtual_transfer_does_not_require_exchange_trade_financials():
    book = {}
    transfer = dict(type='VIRTUAL_ORDER', status='SUCCESS', execution_id='internal-release', diff_usdt=-40)
    assert pb.record_fill(book, transfer, require_confirmed=True)
    assert not pb.ledger(book)['blocked'] and pb.balance(book) == 0
    assert not pb.record_fill(book, transfer, require_confirmed=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('opening_cash', [0, 100])
async def test_real_virtual_release_funds_same_tick_addition(opening_cash):
    connector = MagicMock()
    connector.get_order_book = AsyncMock(return_value={'bids': [['100', '1000']], 'asks': [['100', '1000']]})
    executor = PortfolioExecutor(connector)
    transfer = dict(type='VIRTUAL_ORDER', key='VIRTUAL', position_side='BOTH', diff_usdt=-40, is_reduction=True)
    cfg = {'targets': {'BASE_LONG': {'leverage': 3}}, 'fuse_gate': {'LONG': {'taker_fee': .0004}}}
    results = [dict(type='VIRTUAL_ORDER', status='SUCCESS', execution_id='release', diff_usdt=-40),
               fill('confirmed-buy', False, qty=1, fee=.04, financials_confirmed=True)]
    with patch.object(executor, '_execute_single_action', AsyncMock(side_effect=results)) as execute:
        actual = await executor.execute_actions([transfer, action('LONG', False, 100)], 100, False, cfg,
            {'TESTUSDT': .001}, {'balance': 1000, 'positions': {}}, cash_budget=D(opening_cash), virtual_balance=D('40'))
    assert actual[0]['status'] == 'SUCCESS'
    assert actual[1]['status'] == 'SUCCESS'
    assert execute.await_count == 2


def test_calculator_reports_deficit_without_counting_external_reserve_as_cash():
    targets = {'BASE_LONG': {'share': .5, 'leverage': 3},
               'BASE_SHORT': {'share': .5, 'leverage': 3}, 'VIRTUAL': {'share': 0, 'leverage': 1}}
    calc = PortfolioCalculator({'TESTUSDT_SHORT': 300}, 1, 100, 0,
        short_entry_price=1, base_ticker='TESTUSDT', targets=targets, siphoning_reserve=1000000)
    actions = calc.calculate_rebalance(targets, .04, .04, calc.tpv, fuse_enabled=False)['actions']
    assert any(not a['is_reduction'] for a in actions)
    assert calc.val_cash == 0


def action(leg, reduction, amount):
    return dict(type='ORDER', key=f'BASE_{leg}', symbol=f'TESTUSDT_{leg}', base_symbol='TESTUSDT',
                position_side=leg, leverage=3, is_reduction=reduction, diff_usdt=-amount if reduction else amount)


@pytest.mark.asyncio
async def test_executor_uses_confirmed_cash_instead_of_profit_ledger_cap():
    connector = MagicMock()
    connector.get_order_book = AsyncMock(return_value={'bids': [['120', '1000']], 'asks': [['120', '1000']]})
    executor = PortfolioExecutor(connector, 'TESTUSDT')
    cfg = {'min_notional_usdt': 1, 'targets': {'BASE_LONG': {'leverage': 3}, 'BASE_SHORT': {'leverage': 3}}}
    wallet = {'balance': 1000000, 'positions': {'TESTUSDT_LONG': 1, 'TESTUSDT_SHORT': 1},
              'long_entry_price': 100, 'short_entry_price': 100}
    results = await executor.execute_actions([action('LONG', True, 120), action('SHORT', False, 10000)],
        120, True, cfg, {'TESTUSDT': .001}, wallet, cash_budget=D('999000'))
    sale, addition = results
    assert sale['status'] == addition['status'] == 'SUCCESS'
    cost = D(str(addition['qty'])) * D(str(addition['price'])) / 3 + D(str(addition['commission']))
    assert cost > D(str(sale['trade_pnl'])) - D(str(sale['commission']))
    assert cost <= D('999000')
    assert wallet['balance'] == 1000000 and 'profit_budget' not in wallet


@pytest.mark.asyncio
@pytest.mark.parametrize('status,pending', [('ERROR', False), ('SUCCESS', True)])
async def test_failed_or_pending_sale_cannot_fund_addition(status, pending):
    connector = MagicMock()
    connector.get_order_book = AsyncMock(return_value={'bids': [['120', '1']], 'asks': [['120', '1']]})
    executor = PortfolioExecutor(connector, 'TESTUSDT')
    sale = dict(fill('sale', True, pnl=20, fee=.05), status=status, execution_pending=pending)
    execute = AsyncMock(return_value=sale)
    with patch.object(executor, '_execute_single_action', execute):
        results = await executor.execute_actions([action('LONG', True, 120), action('SHORT', False, 10000)],
            120, True, {'min_notional_usdt': 1}, {},
            {'balance': 1000000, 'positions': {'TESTUSDT_LONG': 1}, 'long_entry_price': 100},
            cash_budget=D('0'))
    assert execute.await_count == 1 and results[1]['status'] == 'SKIPPED'


def test_live_profit_requires_complete_usdt_trade_facts():
    trade = dict(qty='1', realizedPnl='20', commission='.05', commissionAsset='USDT')
    assert financials_confirmed([trade], D('1'))
    assert not financials_confirmed([], D('1'))
    assert not financials_confirmed([trade], D('2'))
    assert not financials_confirmed([dict(trade, commissionAsset='BNB')], D('1'))


@pytest.mark.asyncio
async def test_persisted_budget_uncertainty_blocks_runtime_restart():
    import tests.test_main_coverage as author
    book = author._make_paper_state()
    book['profit_budget'] = {'balance': '1000', 'receipts': {}, 'blocked': True}
    with pytest.raises(ValueError, match='Profit budget requires reconciliation'):
        await author._run_rebalance(author._make_config(), author._make_state(), book, loop_limit=1)


@pytest.mark.asyncio
async def test_unfilled_additions_do_not_advance_cycles_or_fuse_reference(tmp_path):
    import pandas as pd
    from backtest.backtest_rebalance import run_backtest
    cfg = {'base_ticker': 'TESTUSDT', 'max_drawdown_limit': 200, 'min_notional_usdt': 7,
        'portfolios': [{'initial_capital': 1000, 'cash_reserve_usdt': 8900, 'targets': {
            'BASE_LONG': {'share': .5, 'leverage': 3}, 'BASE_SHORT': {'share': .5, 'leverage': 3},
            'VIRTUAL': {'share': 0, 'leverage': 1}}}]}
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(cfg))
    prices = [100+i*.01 for i in range(10)]
    pd.DataFrame({k: prices for k in ('open', 'high', 'low', 'close', 'volume')}).to_feather(tmp_path/'TESTUSDT_live.feather')
    original = PortfolioCalculator.calculate_rebalance
    references = []
    def forced(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        if not self.initial_build:
            references.append(self.last_rebalance_price)
            result['actions'] = [action('LONG', False, 100)]
        return result
    with patch.object(PortfolioCalculator, 'calculate_rebalance', forced):
        result = await run_backtest(str(path), str(tmp_path), days=1, quiet=True)
    assert result and result['accounting_ok']
    assert result['cycles']==len(result['rebalances'])==1
    assert len(references)==9 and set(references)=={D('100.0')}

@pytest.fixture
def ioc_connector():
    class FeeBoundedTestConnector(BinanceConnector):
        async def ioc_commission_bound(self, symbol):
            return (await self.get_commission_rates(symbol))["takerCommissionRate"]

        async def place_fee_bounded_ioc_order(self, symbol, side, qty, price, leg, client_id, fee):
            return await self.place_ioc_order(symbol, side, qty, price, leg, client_id)

    connector = FeeBoundedTestConnector.__new__(FeeBoundedTestConnector)
    connector.futures_client = MagicMock()
    connector.get_exchange_info = AsyncMock(return_value={'symbols': [{
        'symbol': 'TESTUSDT', 'marginAsset': 'USDT', 'quoteAsset': 'USDT',
        'orderTypes': ['LIMIT'], 'timeInForce': ['IOC'],
        'filters': [{'filterType': 'PRICE_FILTER', 'tickSize': '.01'},
                    {'filterType': 'LOT_SIZE', 'stepSize': '.1'}],
    }]})
    connector.get_commission_rates = AsyncMock(return_value={
        'symbol': 'TESTUSDT', 'makerCommissionRate': '.0002', 'takerCommissionRate': '.0004'})
    connector.get_order_book = AsyncMock(return_value={'bids': [['100', '2']], 'asks': [['100', '2']]})
    connector.get_order_trades = AsyncMock(return_value=[])
    return connector


IOC_CONFIG = {'targets': {'BASE_LONG': {'leverage': 2}, 'BASE_SHORT': {'leverage': 2}}}
IOC_WALLET = {'balance': 100, 'positions': {'TESTUSDT_LONG': 2, 'TESTUSDT_SHORT': 2},
              'long_entry_price': 100, 'short_entry_price': 100}


@pytest.mark.asyncio
@pytest.mark.parametrize('leg,reduction,side,cash,executed,avg,pnl', [
    ('LONG', False, 'BUY', '50.04', '1', '100', '0'),
    ('LONG', True, 'SELL', '0', '.5', '110', '5'),
    ('SHORT', True, 'BUY', '0', '.5', '90', '5'),
    ('LONG', False, 'BUY', '50.04', '0', '0', '0'),
])
async def test_real_cash_ioc_has_no_market_fallback(ioc_connector, leg, reduction, side, cash, executed, avg, pnl):
    submit = ioc_connector.futures_client.futures_create_order
    submit.return_value = {'status': 'FILLED' if executed == '1' else 'EXPIRED',
                           'executedQty': executed, 'avgPrice': avg, 'orderId': 7}
    if D(executed):
        ioc_connector.get_order_trades.return_value = [{
            'qty': executed, 'commissionAsset': 'USDT', 'commission': str(D(executed) * D(avg) * D('.0004')),
            'realizedPnl': pnl,
        }]
    executor = PortfolioExecutor(ioc_connector)
    order = dict(action(leg, reduction, 100), client_order_id='reb-test')
    result, = await executor.execute_actions([order], 100, False, IOC_CONFIG, paper_state=IOC_WALLET,
                                            cash_budget=D(cash))
    submit.assert_called_once_with(symbol='TESTUSDT', side=side, type='LIMIT', timeInForce='IOC',
        quantity='1', price='100', positionSide=leg, newOrderRespType='RESULT', newClientOrderId='reb-test')
    if D(executed):
        assert result['status'] == 'SUCCESS' and not result['execution_pending']
        assert D(str(result['qty'])) == D(executed)
        assert D(str(result['price'])) == D(avg)
    else:
        assert result['status'] == 'NO_ORDER'
        ioc_connector.get_order_trades.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('leg,reduction,cash,quote,fee,message', [
    ('LONG', True, '0', '49', '.0004', 'No affordable IOC quantity'),
    ('SHORT', True, '0', '151', '.0004', 'No affordable IOC quantity'),
    ('LONG', False, '4', '100', '.0004', 'No affordable IOC quantity'),
    ('LONG', False, '60', '100', 'NaN', 'Unverified IOC bounds'),
    ('SHORT', False, '100', '100', '.0004', 'SHORT increase needs an upper execution-price bound'),
])
async def test_real_cash_ioc_rejects_unbounded_or_unaffordable_actions(
        ioc_connector, leg, reduction, cash, quote, fee, message):
    ioc_connector.get_order_book.return_value = {'bids': [[quote, '2']], 'asks': [[quote, '2']]}
    ioc_connector.get_commission_rates.return_value['takerCommissionRate'] = fee
    result, = await PortfolioExecutor(ioc_connector).execute_actions([action(leg, reduction, 100)],
        100, False, IOC_CONFIG, paper_state=IOC_WALLET, cash_budget=D(cash))
    assert result['status'] == 'SKIPPED'
    assert result['message'].startswith(message)
    ioc_connector.futures_client.futures_create_order.assert_not_called()


@pytest.mark.asyncio
async def test_real_cash_ioc_rejects_unsupported_adapter():
    connector = MagicMock()
    result, = await PortfolioExecutor(connector).execute_actions([action('LONG', False, 100)],
        100, False, IOC_CONFIG, paper_state=IOC_WALLET, cash_budget=D('60'))
    assert result['message'] == 'Adapter does not support bounded IOC execution'
    connector.futures_client.futures_create_order.assert_not_called()


@pytest.mark.asyncio
async def test_expired_partial_short_reduction_and_virtual_release_fund_long_ioc(ioc_connector):
    submit = ioc_connector.futures_client.futures_create_order
    submit.side_effect = [
        {'status': 'EXPIRED', 'executedQty': '.5', 'avgPrice': '100', 'orderId': 1},
        {'status': 'FILLED', 'executedQty': '.6', 'avgPrice': '100', 'orderId': 2},
    ]
    ioc_connector.get_order_trades.side_effect = [
        [{'qty': '.5', 'commissionAsset': 'USDT', 'commission': '.02', 'realizedPnl': '0'}],
        [{'qty': '.6', 'commissionAsset': 'USDT', 'commission': '.024', 'realizedPnl': '0'}],
    ]
    release = dict(type='VIRTUAL_ORDER', key='VIRTUAL', diff_usdt=-10, is_reduction=True)
    buy, sell, virtual = await PortfolioExecutor(ioc_connector).execute_actions(
        [action('LONG', False, 100), action('SHORT', True, 100), release],
        100, False, IOC_CONFIG, paper_state=IOC_WALLET, cash_budget=D('0'), virtual_balance=D('10'))
    assert [call.kwargs['positionSide'] for call in submit.call_args_list] == ['SHORT', 'LONG']
    assert submit.call_args.kwargs['quantity'] == '0.6'
    assert buy['status'] == sell['status'] == virtual['status'] == 'SUCCESS'
    assert D(str(virtual['diff_usdt'])) == -10


@pytest.mark.asyncio
@pytest.mark.parametrize('price,fee', [(105, .04), (100, 1)])
async def test_real_confirmed_overrun_keeps_fill_and_stops_batch(price, fee):
    connector = MagicMock()
    connector.get_order_book = AsyncMock(return_value={'bids': [['100', '2']], 'asks': [['100', '2']]})
    executor = PortfolioExecutor(connector)
    cfg = {'targets': {'BASE_LONG': {'leverage': 3}}, 'fuse_gate': {'LONG': {'taker_fee': .0004}}}
    debit = fill('actual-buy', False, price=price, fee=fee, financials_confirmed=True)
    transfer = dict(type='VIRTUAL_ORDER', key='VIRTUAL', diff_usdt=1, is_reduction=False)
    with patch.object(executor, '_execute_single_action', AsyncMock(return_value=debit)) as execute:
        actual, skipped = await executor.execute_actions([action('LONG', False, 100), transfer],
            100, False, cfg, {'TESTUSDT': .001}, {'balance': 1000, 'positions': {}}, cash_budget=D('33.5'))
    assert actual == debit
    assert skipped == {'status': 'SKIPPED', 'message': 'Confirmed fill exhausted CASH'}
    execute.assert_awaited_once()

@pytest.mark.asyncio
async def test_real_initial_hedge_skips_long_if_short_has_no_bound(ioc_connector):
    results = await PortfolioExecutor(ioc_connector).execute_actions(
        [action('LONG', False, 100), action('SHORT', False, 100)], 100, False,
        IOC_CONFIG, paper_state=IOC_WALLET, cash_budget=D('200'), initial_build=True)
    assert all(result['message'] == 'Initial hedge needs a bounded SHORT increase' for result in results)
    ioc_connector.futures_client.futures_create_order.assert_not_called()


@pytest.mark.asyncio
async def test_uncertain_ioc_submission_never_retries_or_falls_back(ioc_connector):
    submit = ioc_connector.futures_client.futures_create_order
    submit.side_effect = TimeoutError("Order status unknown")
    results = await PortfolioExecutor(ioc_connector).execute_actions(
        [action('SHORT', True, 100), action('LONG', True, 100)], 100, False,
        IOC_CONFIG, paper_state=IOC_WALLET, cash_budget=D('0'))
    assert [r['status'] for r in results] == ['ERROR', 'SKIPPED']
    assert results[1]['message'] == 'Unconfirmed IOC execution'
    submit.assert_called_once()
    assert submit.call_args.kwargs['type'] == 'LIMIT'

@pytest.mark.asyncio
async def test_binance_fee_quote_cannot_authorize_an_exact_budget_order():
    connector = BinanceConnector.__new__(BinanceConnector)
    connector.futures_client = MagicMock()
    connector.get_commission_rates = AsyncMock(side_effect=[{"takerCommissionRate": ".0004"},
                                                            {"takerCommissionRate": ".0005"}])
    result, = await PortfolioExecutor(connector).execute_actions([action("LONG", False, 100)],
        100, False, IOC_CONFIG, paper_state=IOC_WALLET, cash_budget=D("50.04"))
    assert result["message"] == "Adapter cannot enforce an IOC commission bound"
    connector.get_commission_rates.assert_not_awaited()
    connector.futures_client.futures_create_order.assert_not_called()
