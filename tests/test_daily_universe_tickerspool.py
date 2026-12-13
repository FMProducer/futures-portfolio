
import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path
import asyncio
import json
from scanner import daily_universe as du


def market(n=75):
    names = [f'S{i}USDT' for i in range(n)]
    exchange = {'symbols': [dict(symbol=s, contractType='PERPETUAL', status='TRADING',
                                quoteAsset='USDT', marginAsset='USDT') for s in names]}
    volumes = [dict(symbol=s, quoteVolume=40_000_000-i) for i,s in enumerate(names)]
    return exchange, volumes


class TickersPoolTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.original = b'S1USDT\nS2USDT\n'
        (self.root/'tickers.txt').write_bytes(self.original)

    def json(self, name, obj):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj), encoding='utf-8')

    def run_scanner(self, passed=True, change=None):
        def read(url):
            exchange, volumes = market()
            return json.dumps(exchange if url.endswith('exchangeInfo') else volumes).encode()

        async def evaluate(_root, symbols, _cfg, _end, report_dir=None):
            if change:
                change()
            return {s:dict(symbol=s, net_pct=1, max_dd_pct=2, **{'pass':passed}) for s in symbols}

        with patch.object(du,'evaluate',side_effect=evaluate) as evaluator, patch.object(du,'read_public_url',side_effect=read) as network:
            self.evaluator, self.network = evaluator, network
            asyncio.run(du.main(self.root))
        return json.loads((self.root/'reports/daily_universe/latest.json').read_text())

    def test_false_or_missing_uses_market_without_reading_pool(self):
        for config in ({}, {'tickerspool':False}):
            with self.subTest(config=config):
                self.json('config.json',config)
                (self.root/'tickers.txt').write_bytes(self.original)
                with patch.object(du,'read_tickerspool',side_effect=AssertionError):
                    result = self.run_scanner()
                self.assertEqual(result['tested'],70)
                self.assertEqual(len(result['selected']),50)
                self.assertFalse(result['tickerspool'])

    def test_true_short_pool_historical_must_also_be_listed(self):
        self.json('config.json',{'tickerspool':True})
        raw=b'\xef\xbb\xbfS0USDT\r\nS1USDT\r\nS1USDT\r\n'
        (self.root/'tickerspool.txt').write_bytes(raw)
        history = 'reports/daily_universe/old/'
        oldpass = {'pass':True, 'windows':{str(w):{'pass':True,'funding_model':'legacy_constant'} for w in (48,24)}}
        self.json(history+'status.json',{'status':'published'})
        self.json(history+'results.json',{'S1USDT':oldpass,'S2USDT':oldpass})
        result=self.run_scanner(passed=False)
        self.assertEqual(result['tested'],2)
        self.assertEqual(result['selected'],['S1USDT'])
        self.assertEqual(result['retained_historical'],1)
        self.assertEqual(result['tickerspool_size'],2)
        self.assertEqual((Path(result['report'])/'tickerspool.input.txt').read_bytes(),raw)

    def test_empty_missing_invalid_pool_cannot_publish(self):
        self.json('config.json',{'tickerspool':True})
        for payload in (None,b'\r\n ',b'S1USDT S2USDT',b'\xff'):
            with self.subTest(payload=payload):
                if payload is not None:
                    (self.root/'tickerspool.txt').write_bytes(payload)
                with self.assertRaises(ValueError):
                    self.run_scanner()
                self.network.assert_not_called()
                self.assertEqual((self.root/'tickers.txt').read_bytes(),self.original)

    def test_change_during_evaluation_aborts_publication(self):
        for config_changes in (True,False):
            with self.subTest(config_changes=config_changes):
                self.json('config.json',{'tickerspool':True})
                pool=self.root/'tickerspool.txt'
                pool.write_bytes(b'S1USDT\n')
                change=(lambda:self.json('config.json',{'tickerspool':False})) if config_changes else (lambda:pool.write_bytes(b'S2USDT\n'))
                with self.assertRaisesRegex(ValueError,'changed during evaluation'):
                    self.run_scanner(change=change)
                self.assertEqual((self.root/'tickers.txt').read_bytes(),self.original)

    def test_no_admits_never_falls_back_to_market(self):
        self.json('config.json',{'tickerspool':True})
        (self.root/'tickerspool.txt').write_bytes(b'NOPEUSDT\n')
        result=self.run_scanner()
        self.assertEqual(result['tested'],0)
        self.assertEqual(result['selected'],[])
        self.assertEqual((self.root/'tickers.txt').read_bytes(),b'')

    def test_selects_liquid_active_names_only_and_keeps_market_limit(self):
        exchange, volumes = market(90)
        exchange['symbols'][0]['status']='HALT'
        volumes[1]['quoteVolume']=1
        allowed={s['symbol'] for s in exchange['symbols']}
        rows=du.top_symbols(exchange,volumes,['S89USDT'],min_volume=15_000_000,allowed=allowed)
        self.assertEqual(len(rows),71)
        self.assertEqual(rows[0]['symbol'],'S2USDT')
        self.assertEqual(rows[-1]['symbol'],'S89USDT')

