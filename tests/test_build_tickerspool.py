import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from scripts import build_tickerspool as b

NOW=1797168000
ISO='2026-12-13T13:20:00Z'

def token(i=11, supply=80, maximum=100, cap=20_000_000, ts=ISO):
    return {'id':i,'name':'Example','symbol':'EX','circulating_supply':supply,
            'max_supply':maximum,'quote':[{'symbol':'USD','last_updated':ts,'market_cap':cap}]}

def book():
    return {'E':NOW*1000,'bids':[['99','2'],['98','3']],'asks':[['101','1'],['103','3']]}

def paper():
    return {'LONG':{'q50':'100','q95':'900','source':'paper_ticker'},
            'SHORT':{'q50':'200','q95':'900','source':'paper_ticker'}}

class Tests(unittest.TestCase):
    def test_clock_bracketing_and_missing_clock(self):
        ticks=[dict(sent=NOW,received=NOW+.2,server_ms=NOW*1000+12050),
               dict(sent=NOW+25,received=NOW+25.2,server_ms=(NOW+25)*1000+12050)]
        self.assertAlmostEqual(b.clock_offset(ticks),11.95,places=4)
        self.assertIsNone(b.clock_offset(ticks[:1]))
        ticks[1]['server_ms']+=1000
        self.assertIsNone(b.clock_offset(ticks))

    def test_cmc_cache_preserves_origin_and_rejects_future(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d)
            p=base/'cut'/'evidence.json'
            p.parent.mkdir()
            b.dump(p,dict(publication='p',cutoff=NOW,cmc_retrieved_at=NOW-30,cmc={'data':[token()]}))
            self.assertEqual(b.cmc_cached(base,'p',NOW,31)[1],NOW-30)
            self.assertIsNone(b.cmc_cached(base,'p',NOW,29))
            self.assertIsNone(b.cmc_cached(base,'p',NOW-31,600))

    def test_supply_boundaries_and_stale(self):
        for row, expected in ((token(),'pass'),(token(cap=10_000_000),'fail'),
                              (token(supply=69.99),'fail'),(token(supply=70),'pass'),(token(supply=100),'pass'),
                               (token(maximum=None,cap=9_000_000),'fail'),
                              (token(supply=110),'unknown'),(token(maximum=None),'unknown'),
                              (token(ts='2026-12-10T00:00:00Z'),'unknown')):
            self.assertEqual(b.cmc_fundamentals({'data':[row]},'EX',11,NOW)['result'],expected)

    def test_universe_reference_is_only_for_comparison(self):
        def row(symbol, base, **kw):
            return dict(symbol=symbol,baseAsset=base,status='TRADING',quoteAsset='USDT',**kw)
        e = dict(spot={'symbols':[row('EXUSDT','EX')]},futures={'symbols':[row('OTHERUSDT','OTHER',contractType='PERPETUAL'),row('NEXTUSDT','NEXT',contractType='CURRENT_QUARTER')]},
                 cmc={'data':[token(supply=70)]},pinned_cmc_ids={},cutoff=NOW)
        r=b.universe_report(e,['NEXTUSDT','OTHERUSDT'])
        self.assertEqual(r['proposed'],['EXUSDT'])
        self.assertEqual(r['comparison']['matches'],0)
        self.assertEqual(r['comparison']['missing_by_reason']['no_trading_usdt_market'],1)

    def test_identity_conflict_requires_pin(self):
        p={'data':[token(1),token(2)]}
        self.assertEqual(b.cmc_fundamentals(p,'EX',None,NOW)['result'],'unknown')
        self.assertEqual(b.cmc_fundamentals(p,'EX',2,NOW)['cmc_id'],2)

    def test_depth_per_side_and_no_extrapolation(self):
        m,err=b.order_book_snapshot(book(),NOW,paper())
        self.assertIsNone(err)
        self.assertEqual(m['LONG_q50'],100)
        self.assertEqual(m['SHORT_q50'],200)
        self.assertIsNone(m['SHORT_q95'])
        self.assertIsNone(m['LONG_q95'])

    def test_stale_crossed_and_bad_books_rejected(self):
        self.assertEqual(b.order_book_snapshot(book(),NOW+11,paper())[1],'stale_or_missing_book_timestamp')
        x=book(); x['asks']=[['98','1']]
        self.assertEqual(b.order_book_snapshot(x,NOW,paper())[1],'crossed_book')
        x=book(); x['asks']=[['101','0']]
        self.assertEqual(b.order_book_snapshot(x,NOW,paper())[1],'bad_book_levels')

    def test_archive_strict_asof_and_fallback_labeled(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'db'
            c=sqlite3.connect(path)
            c.execute('create table snapshots(path text,ts real,body blob)')
            def add(name,ts,q):
                c.execute('insert into snapshots values(?,?,?)',('core/paper_shadow_'+name+'.json',ts,
                          json.dumps({'base_ticker':name,'last_price':'2','positions':
                                      {name+'_LONG':q,name+'_SHORT':q}})))
            for i in range(1,21):
                add('EXUSDT',NOW-i*901,i)
            add('EXUSDT',NOW,999)
            add('EXUSDT',NOW+1,999)
            c.commit();c.close()
            r=b.paper_nominals(path,['EXUSDT','NEWUSDT'],NOW)
            self.assertEqual(r['EXUSDT']['LONG']['sample_size'],20)
            self.assertEqual(r['EXUSDT']['LONG']['q95'],38)
            self.assertEqual(r['NEWUSDT']['SHORT']['source'],'paper_swarm')

    def test_one_cut_never_overrides_unknown_or_partial(self):
        i={'symbol':'EXUSDT','baseAsset':'EX','status':'TRADING','contractType':'PERPETUAL',
           'quoteAsset':'USDT','marginAsset':'USDT'}
        e={'publication':'fixture','cutoff':NOW,'tickers':['EXUSDT'],'exchange':{'symbols':[i]},
           'cmc':{'data':[token()]},'market':{'EXUSDT':{'quoteVolume':'20000000'}},
           'paper':{'EXUSDT':paper()},'depth':{'EXUSDT':[{'received':NOW,'body':book()}]},
           'clock':[dict(sent=NOW,received=NOW,server_ms=NOW*1000)]*2}
        row=b.build(e)['rows'][0]
        self.assertEqual(row['decision'],'watch')
        self.assertIn('identity_requires_confirmation',row['reasons'])
        self.assertIn('insufficient_book_depth',row['reasons'])
        i['status']='BREAK'
        self.assertEqual(b.build(e)['rows'][0]['decision'],'exclude')

