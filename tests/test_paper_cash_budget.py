from decimal import Decimal as D
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from futures_portfolio.core.executor import PortfolioExecutor


def action(leg='LONG', amount=332.29024, reduction=False):
    return {'type': 'ORDER', 'key': f'BASE_{leg}', 'symbol': f'ZECUSDT_{leg}',
            'base_symbol': 'ZECUSDT', 'position_side': leg, 'leverage': 7,
            'diff_usdt': -amount if reduction else amount, 'is_reduction': reduction}


def setup_executor(price=1339.88):
    connector = MagicMock()
    connector.get_order_book = AsyncMock(return_value={'bids': [[str(price), '1']], 'asks': [[str(price), '1']]})
    return PortfolioExecutor(connector)


CFG = {'min_notional_usdt': 6, 'targets': {'BASE_LONG': {'leverage': 7}, 'BASE_SHORT': {'leverage': 7}}}


@pytest.mark.asyncio
async def test_evaa_trailing_rebound_waits_when_cash_cannot_fund_minimum():
    from core.calculator import PortfolioCalculator
    from core.share_trail import fresh_state
    from core.executor import PAPER_COMMISSION_RATE, PAPER_SLIPPAGE_RATE

    price = D("0.5222")
    wallet = dict(balance=1081.2322394659411, positions={"EVAAUSDT_LONG": 2566.5, "EVAAUSDT_SHORT": 399.9},
                  long_entry_price=0.6578016532915707, short_entry_price=0.7695345380354505)
    targets = {"BASE_LONG": {"share": .25, "leverage": 3}, "BASE_SHORT": {"share": .25, "leverage": 3},
               "VIRTUAL": {"share": .50, "leverage": 1}}
    virtual = D("415.90397114487681450")
    calc = PortfolioCalculator(wallet["positions"], price, D(str(wallet["balance"])) - virtual,
        0, long_entry_price=wallet["long_entry_price"], short_entry_price=wallet["short_entry_price"],
        virt_debt=virtual, base_ticker="EVAAUSDT", targets=targets,
        commission_pct=PAPER_COMMISSION_RATE, slippage_pct=PAPER_SLIPPAGE_RATE)
    trail = fresh_state()
    trail["BASE_SHORT"]["trough"] = "0.1965856462988721748581027170"
    args = (targets, .0452, .0412, calc.tpv)
    assert calc.calculate_rebalance(*args)["actions"] == []
    request, = calc.calculate_rebalance(*args, share_trail=trail, trail_distance=.0342)["actions"]
    assert request["trigger"] == "share_trail" and request["key"] == "BASE_SHORT"
    assert request["diff_usdt"] == pytest.approx(19.63939, abs=.05)
    assert 0 < calc.raw_cash < D("0.000001")

    executor = setup_executor(float(price))
    with patch.object(executor, "_execute_single_action", wraps=executor._execute_single_action) as execute:
        result, = await executor.execute_actions([request], price, True,
            dict(min_notional_usdt=7, targets=targets), {"EVAAUSDT": .1}, wallet, cash_budget=calc.raw_cash)
        execute.assert_not_awaited()
    assert result["status"] == "SKIPPED" and result["message"] == "Insufficient confirmed CASH"
    assert 0 < D(result["approved_usdt"]) < 7
    assert trail["BASE_SHORT"]["trough"] == "0.1965856462988721748581027170"
PAPER = {'balance': 1000, 'positions': {'ZECUSDT_LONG': 1, 'ZECUSDT_SHORT': 1},
         'long_entry_price': 1339.88, 'short_entry_price': 1339.88,
         'profit_budget': {'balance': '50', 'receipts': {}, 'blocked': False}}


@pytest.mark.asyncio
async def test_incident_deficit_reserves_commission_before_rounding():
    executor = setup_executor()
    budget = D('47.4743358')
    results = await executor.execute_actions([action()], 1339.88, True, CFG,
        {'ZECUSDT': .001}, PAPER, cash_budget=budget)
    fill = results[0]
    assert fill['status'] == 'SUCCESS'
    assert fill['qty'] == .247
    expense = D(str(fill['qty'])) * D(str(fill['price'])) / 7 + D(str(fill['commission']))
    assert expense <= budget
    assert PAPER['balance'] == 1000


@pytest.mark.asyncio
async def test_two_expansions_share_one_budget_at_actual_price():
    executor = setup_executor(1400)
    budget = D('50')
    results = await executor.execute_actions([action(), action('SHORT')], 1300, True, CFG,
        {'ZECUSDT': .001}, PAPER, cash_budget=budget)
    expenses = sum((D(str(r['qty'])) * D(str(r['price'])) / 7 + D(str(r['commission']))
                   for r in results if r['status'] == 'SUCCESS'), D('0'))
    assert expenses <= budget
    assert results[1]['status'] == 'SUCCESS'
    assert results[1]['qty'] < results[0]['qty']


@pytest.mark.asyncio
@pytest.mark.parametrize('status', ['ERROR', 'SKIPPED'])
async def test_failed_reduction_creates_no_buying_budget(status):
    executor = setup_executor()
    execute = AsyncMock(return_value={'status': status})
    with patch.object(executor, '_execute_single_action', execute):
        results = await executor.execute_actions([action('SHORT', 300, True), action()],
            1339.88, True, CFG, {'ZECUSDT': .001}, PAPER, cash_budget=D('0'))
    assert execute.await_count == 1
    assert results[1]['status'] == 'SKIPPED'


@pytest.mark.asyncio
async def test_partial_reduction_funds_same_cycle():
    executor = setup_executor(1300)
    original = executor._execute_single_action
    async def partial(a, *args):
        if a['is_reduction']:
            return {'status': 'SUCCESS', 'qty': .1, 'price': 1300, 'reduce_only': True,
                    'execution_id': 'test:partial', 'commission': .052, 'trade_pnl': 3.988, 'type': 'SHORT'}
        return await original(a, *args)
    with patch.object(executor, '_execute_single_action', side_effect=partial):
        results = await executor.execute_actions([action('SHORT', 1000, True), action()],
            1300, True, CFG, {'ZECUSDT': .001},
            dict(PAPER, profit_budget={'balance': '0', 'receipts': {}, 'blocked': False}), cash_budget=D('0'))
    sale, fill = results
    assert sale['status'] == fill['status'] == 'SUCCESS'
    actual_proceeds = D('3.988') - D('.052') + D('.1') * D(str(PAPER['short_entry_price'])) / 7
    cost = D(str(fill['qty'])) * D(str(fill['price'])) / 7 + D(str(fill['commission']))
    assert 0 <= actual_proceeds - cost < D('.2')


@pytest.mark.asyncio
async def test_normal_rebalance_unexpected_fee_records_cash_violation():
    import test_main_coverage as author
    config = author._make_config(equity_trailing_stop_activation_pct=9000, max_drawdown_limit=200)
    state = author._make_state()
    paper = author._make_paper_state(balance=100,
        positions={'BTCUSDT_LONG': .001, 'BTCUSDT_SHORT': .001},
        long_entry_price=60000, short_entry_price=60000)
    calc_result = {'total_tpv': 100, 'tpv': 100, 'total_pnl_pct': 0, 'total_pnl': 0,
        'share_long_pct': 0, 'share_short_pct': 0, 'share_virt_pct': 100, 'share_cash_pct': 0,
        'val_long': 0, 'val_short': 0, 'val_virt': 0, 'val_cash': 10,
        'actions': [dict(action(amount=10), symbol='BTCUSDT_LONG', base_symbol='BTCUSDT', side='BUY')]}
    executor = MagicMock()
    executor.execute_actions = AsyncMock(return_value=[{'status': 'SUCCESS', 'type': 'LONG',
        'symbol': 'BTCUSDT_LONG', 'side': 'BUY', 'qty': .001, 'price': 60000,
        'commission': 101, 'trade_pnl': 0, 'reduce_only': False, 'execution_id': 'paper:fee-fixture'}])
    with patch(f'{author.M}.PortfolioExecutor', return_value=executor):
        saves, _, _ = await author._run_rebalance(config, state, paper, loop_limit=1,
            calc_return=calc_result, calc_val_cash=-1)
    saved = [v for p, v in saves if p == 'state.json'][-1]
    assert saved['cash_invariant_violation']['cash'] == -1
    assert saved['cash_invariant_violation']['executions'][0]['commission'] == 101

@pytest.mark.asyncio
async def test_combined_virtual_and_futures_release_fund_addition():
    executor = setup_executor(1300)
    transfer = dict(type='VIRTUAL_ORDER', key='VIRTUAL', diff_usdt=-40, is_reduction=True)
    order = [action('LONG', 1000), transfer, action('SHORT', 130, True)]
    addition, release, sale = await executor.execute_actions(
        order, 1300, True, CFG, {'ZECUSDT': .001}, PAPER, cash_budget=D('0'), virtual_balance=D('25'))
    assert addition['status'] == release['status'] == sale['status'] == 'SUCCESS'
    assert D(str(release['diff_usdt'])) == -25
    proceeds = (D('25') + D(str(sale['qty'])) * D(str(PAPER['short_entry_price'])) / 7
                + D(str(sale['trade_pnl'])) - D(str(sale['commission'])))
    cost = D(str(addition['qty'])) * D(str(addition['price'])) / 7 + D(str(addition['commission']))
    assert 0 <= proceeds - cost < D('.2')

@pytest.mark.asyncio
async def test_negative_restored_cash_does_not_authorize_an_increase_in_same_batch():
    executor = setup_executor(1300)
    transfer = dict(type='VIRTUAL_ORDER', key='VIRTUAL', diff_usdt=-40, is_reduction=True)
    release, addition = await executor.execute_actions(
        [transfer, action()], 1300, True, CFG, {'ZECUSDT': .001}, PAPER,
        cash_budget=D('-.02'), virtual_balance=D('40'))
    assert release['status'] == 'SUCCESS'
    assert addition['status'] == 'SKIPPED'

@pytest.mark.asyncio
async def test_virtual_release_exhausts_balance_and_second_request_has_no_fill():
    executor = setup_executor()
    releases = [dict(type="VIRTUAL_ORDER", key="VIRTUAL", diff_usdt=-40, is_reduction=True)
                for _ in range(2)]
    first, second = await executor.execute_actions(
        releases, 1339.88, True, CFG, paper_state=PAPER, cash_budget=D("0"),
        virtual_balance=D("1.234567890123456789"))
    assert D(str(first["diff_usdt"])) == D("-1.234567890123456789")
    assert second["status"] == "SKIPPED"


@pytest.mark.asyncio
async def test_over_release_result_cannot_create_buying_cash():
    executor = setup_executor()
    release = dict(type="VIRTUAL_ORDER", key="VIRTUAL", diff_usdt=-40, is_reduction=True)
    with patch.object(executor, "_execute_single_action", AsyncMock(return_value={
            "status": "SUCCESS", "type": "VIRTUAL_ORDER", "diff_usdt": -40,
            "execution_id": "virtual:invalid"})) as execute:
        bad, addition = await executor.execute_actions(
            [release, action()], 1339.88, True, CFG, paper_state=PAPER,
            cash_budget=D("0"), virtual_balance=D("1"))
    assert bad["status"] == "ERROR"
    assert addition["status"] == "SKIPPED"
    execute.assert_awaited_once()

@pytest.mark.asyncio
async def test_exact_paper_budget_accounts_for_persisted_wallet_rounding():
    mark = D("0.02061855670103092783505154639")
    price = .020628865979381444
    commission = .000008251546391752577
    budget = D(str(price)) + D(str(commission))
    executor = setup_executor()
    request = dict(action(amount=float(mark)), leverage=1)
    fill = {"status": "SUCCESS", "type": "LONG", "symbol": "ZECUSDT_LONG", "side": "BUY",
            "qty": 1, "price": price, "commission": commission, "trade_pnl": 0,
            "execution_id": "paper:rounding", "reduce_only": False}
    with patch.object(executor, "_execute_single_action", AsyncMock(return_value=fill)):
        result, = await executor.execute_actions([request], mark, True,
            paper_state={"balance": 1000, "positions": {}}, cash_budget=budget)
    assert result == {"status": "SKIPPED", "message": "Addition would exhaust CASH"}
