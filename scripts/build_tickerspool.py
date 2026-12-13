"""Shadow-only Binance USD-M / CoinMarketCap whitelist builder. Never publishes."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'reports' / 'tickerspool_shadow'
BIN = 'https://fapi.binance.com/fapi/v1/'
CMC = 'https://pro-api.coinmarketcap.com/public-api/v3/cryptocurrency/quotes/latest'
SIDES = {'LONG': 'bids', 'SHORT': 'asks'}
SYMBOL = re.compile(r'[A-Z0-9]+USDT')
MIN_SAMPLE = 20
MIN_FLOAT = Decimal(".70")
COLLECTION_MAX_AGE = 20 * 60


def dec(value):
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def positive(value):
    n = dec(value)
    return n if n is not None and n > 0 else None


def quantile(values, p):
    s = sorted(values)
    return s[max(0, (len(s)*p+99)//100-1)] if s else None


def epoch(value):
    try:
        d = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return d.timestamp() if d.tzinfo else None
    except (ValueError, AttributeError, TypeError):
        return None


def dump(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str, allow_nan=False),
                    encoding='utf-8')


def read(path):
    return json.loads(path.read_bytes())


def fetch(url, *, binance=False):
    for attempt in range(3):
        try:
            if binance:
                if str(ROOT) not in sys.path:
                    sys.path.insert(0, str(ROOT))
                from core.direct_network import public_urlopen
                resp = public_urlopen(url, timeout=7)
            else:
                resp = urlopen(Request(url, headers={'Accept': 'application/json'}), timeout=12)
            with resp:
                return json.load(resp)
        except HTTPError as exc:
            if exc.code != 429 or binance or attempt == 2:
                raise
            delay = exc.headers.get('Retry-After', '0')
            if not delay.isdigit() or int(delay) > 30:
                raise
            time.sleep(max(int(delay), 2**attempt))


def clock_offset(samples):
    if len(samples) < 2:
        return None
    lows, highs = [], []
    for sample in samples:
        a, b = sample['sent'], sample['received']
        server = sample['server_ms']/1000
        if not (0 <= b-a <= 2):
            return None
        lows.append(server-b)
        highs.append(server-a)
    lo, hi = max(lows), min(highs)
    # Bound jitter and millisecond resolution, refuse an inconsistent clock.
    return (lo+hi)/2 if lo-hi <= .100 else None


def order_book_snapshot(book, stamp, nominal):
    """Cost against the same snapshot mid. No extrapolation or use of crossed books."""
    stamp_e = dec(book.get('E'))
    if stamp_e is None or abs(stamp_e/1000 - Decimal(str(stamp))) > 10:
        return {}, 'stale_or_missing_book_timestamp'
    parsed = {}
    for side, key in SIDES.items():
        try:
            levels = [(positive(p), positive(q)) for p,q in book.get(key, [])]
        except (ValueError,TypeError):
            return {}, 'bad_book_levels'
        if not levels or any(p is None or q is None for p,q in levels):
            return {}, 'bad_book_levels'
        if any((a <= b if side == 'LONG' else a >= b)
               for (a,_),(b,_) in zip(levels, levels[1:])):
            return {}, 'unordered_book'
        parsed[side] = levels
    bid, ask = parsed['LONG'][0][0], parsed['SHORT'][0][0]
    if bid >= ask:
        return {}, 'crossed_book'
    mid = (bid+ask)/2
    measured = {'spread_bps': (ask-bid)/mid*10000}
    for side, levels in parsed.items():
        for q in (50,95):
            target = positive(nominal[side].get(f'q{q}'))
            if target is None:
                continue
            qty = target/mid
            remain = qty
            total = Decimal(0)
            for price, size in levels:
                take = min(remain, size)
                total += take*price
                remain -= take
                if remain == 0:
                    break
            measured[f'{side}_q{q}'] = (abs(total/qty-mid)/mid*10000) if remain == 0 else None
    return measured, None


def paper_nominals(db_path, tickers, cutoff):
    result = {}
    samples = {}
    tickers = set(tickers)
    uri = db_path.resolve().as_uri() + '?mode=ro'
    con = sqlite3.connect(uri, uri=True, timeout=3)
    try:
        con.execute('PRAGMA query_only=ON')
        paths = [p for p, in con.execute("SELECT DISTINCT path FROM snapshots WHERE path LIKE '%paper_shadow_%'")]
        for path in paths:
            leaf = path.replace('\\','/').rsplit('/',1)[-1]
            m = re.fullmatch(r'paper_shadow_([A-Z0-9]+USDT)\.json',leaf)
            if not m or path.replace('\\','/').split('/')[0] != 'core':
                continue
            ticker = m.group(1)
            for ts, body in con.execute('SELECT ts, body FROM snapshots WHERE path=? AND ts>=? AND ts<? '
                                        'ORDER BY ts DESC LIMIT 3000',
                                        (path,cutoff-30*86400,cutoff)):
                try:
                    row = json.loads(body)
                    price = positive(row.get('last_price'))
                    if row.get('base_ticker') != ticker or price is None:
                        continue
                    for side in SIDES:
                        qty = positive(row.get('positions',{}).get(ticker+'_'+side))
                        if qty:
                            # One archived observation per 15-minute bucket and side.
                            samples.setdefault((ticker,side),{}).setdefault(int(ts//900),qty*price)
                except (ValueError,TypeError):
                    continue
    finally:
        con.close()
    for ticker in tickers:
        result[ticker] = {}
        for side in SIDES:
            own = list(samples.get((ticker,side),{}).values())
            other = [n for (s,k), values in samples.items() if s!=ticker and k==side for n in values.values()]
            selected, source = (own,'paper_ticker') if len(own)>=MIN_SAMPLE else (other,'paper_swarm')
            if len(selected)<MIN_SAMPLE:
                selected, source = [],'unavailable'
            result[ticker][side] = dict(source=source, sample_size=len(selected), own_sample_size=len(own),
                                         q50=quantile(selected,50), q95=quantile(selected,95))
    return result


def cmc_cached(folder, target, when, max_age):
    for path in sorted(folder.glob('*/evidence.json'),reverse=True)[:12]:
        try:
            old=read(path)
            if old.get('publication')!=target or not old.get('cmc',{}).get('data'):
                continue
            origin=old.get('cmc_retrieved_at',old['cutoff'])
            if 0<=when-origin<=max_age:
                return old['cmc'], origin, hashlib.sha256(path.read_bytes()).hexdigest()
        except (OSError,ValueError,TypeError,KeyError):
            continue
    return None


def cmc_fundamentals(payload, base, pinned, when):
    data = payload.get('data',[])
    if isinstance(data,dict):
        data = [v for vv in data.values() for v in (vv if isinstance(vv,list) else [vv])]
    candidates = {r['id']:r for r in data if isinstance(r,dict) and r.get('symbol')==base
                  and r.get('id') is not None and r.get('is_active',1)==1 and not r.get('is_fiat',0)}
    if pinned is not None:
        candidates = {i:r for i,r in candidates.items() if str(i)==str(pinned)}
    if len(candidates)!=1:
        return {'candidates':sorted(candidates), 'result':'unknown',
                'reason':'cmc_missing_or_ambiguous_identity'}
    row = next(iter(candidates.values()))
    q = row.get('quote',[])
    usd = q.get('USD',{}) if isinstance(q,dict) else next((x for x in q if x.get('symbol')=='USD'),{})
    circulating, cap_supply, cap = map(positive,(row.get('circulating_supply'),row.get('max_supply'),usd.get('market_cap')))
    ts = epoch(usd.get('last_updated') or row.get('last_updated'))
    ratio = circulating/cap_supply if circulating and cap_supply and not row.get('infinite_supply') else None
    result, reason = 'unknown','cmc_invalid_or_stale_supply_or_marketcap'
    fresh = ts is not None and -120 <= when-ts <= 86400
    cap_check = ('pass' if cap > 10_000_000 else 'fail') if fresh and cap is not None else 'unknown'
    supply_check = ('pass' if ratio >= MIN_FLOAT else 'fail') if fresh and ratio is not None and ratio <= 1 else 'unknown'
    if 'fail' in (cap_check, supply_check):
        result, reason = 'fail', 'marketcap_or_supply_below_threshold'
    elif cap_check == supply_check == 'pass':
        result, reason = 'pass', 'fundamentals_pass'
    return dict(cmc_id=row['id'], name=row.get('name'), identity='pinned' if pinned is not None else 'symbol_only',
                market_cap=cap, circulating_supply=circulating, max_supply=cap_supply, circulating_ratio=ratio,
                observed_at=ts, result=result, reason=reason, cap_check=cap_check, supply_check=supply_check)


def trends(bars, cutoff):
    good = [b for b in bars if len(b)>=8 and b[6]<cutoff*1000]
    if len(good)<24 or any(b[0]-a[0]!=86400000 for a,b in zip(good,good[1:])):
        return {'sample_size':len(good)}
    vols = [dec(b[7]) for b in good]
    closes = [positive(b[4]) for b in good]
    if any(v is None or v<0 for v in vols) or not all(closes):
        return {'sample_size':0}
    changes = [(b/a-1)*100 for a,b in zip(closes,closes[1:])]
    return dict(sample_size=len(good), daily_quote_p10=quantile(vols,10), daily_quote_p50=quantile(vols,50),
                daily_move_abs_p50_pct=quantile([abs(x) for x in changes],50),
                worst_day_down_pct=min(changes), worst_day_up_pct=max(changes))


def build(evidence):
    when, exchange = evidence['cutoff'], evidence.get('exchange') or {}
    matched = {s['symbol']:s for s in exchange.get('symbols',[])}
    market = evidence.get('market',{})
    depth = evidence.get('depth',{})
    ids = evidence.get('pinned_cmc_ids',{})
    offset = clock_offset(evidence.get('clock', []))
    rows = []
    for ticker in evidence['tickers']:
        info = matched.get(ticker,{})
        cmc = cmc_fundamentals(evidence.get('cmc',{}),info.get('baseAsset',ticker[:-4]),ids.get(ticker),when)
        vol = dec(market.get(ticker,{}).get('quoteVolume'))
        paper = evidence.get('paper',{}).get(ticker) or {s:{} for s in SIDES}
        good, bad, seen = [], [], set()
        for snap in depth.get(ticker,[]):
            update = snap['body'].get('lastUpdateId')
            if update is not None and update in seen:
                bad.append('duplicate_book_update')
                continue
            if update is not None:
                seen.add(update)
            if (snap['received'] < when or snap['received']-when > COLLECTION_MAX_AGE):
                bad.append('book_outside_run_window')
                continue
            if offset is None:
                bad.append('exchange_clock_unconfirmed')
                continue
            metric, error = order_book_snapshot(snap['body'],snap['received']+offset,paper)
            (bad if error else good).append(error or metric)
        stats = {}
        for key in ['spread_bps'] + [f'{s}_q{q}' for s in SIDES for q in (50,95)]:
            v = [g[key] for g in good if key in g]
            measured = [n for n in v if n is not None]
            stats[key] = dict(observed=len(v), incomplete=len(v)-len(measured),
                              p50=quantile(measured,50), worst=max(measured,default=None))
        reason = []
        if not info:
            reason.append('binance_symbol_unconfirmed')
        elif not (info.get('status')=='TRADING' and info.get('contractType')=='PERPETUAL'
                  and info.get('quoteAsset')==info.get('marginAsset')=='USDT'):
            reason.append('binance_not_active_usdt_perpetual')
        if cmc['result']!='pass':
            reason.append(cmc['reason'])
        if cmc.get('identity')!='pinned':
            reason.append('identity_requires_confirmation')
        if vol is None or vol<15_000_000:
            reason.append('daily_turnover_below_15m_or_missing')
        if len(good)<5:
            reason.append('incomplete_book_series')
        if any(paper[s].get('source')!='paper_ticker' for s in SIDES):
            reason.append('paper_nominal_fallback_or_missing')
        if any(v['incomplete'] for v in stats.values()):
            reason.append('insufficient_book_depth')
        if (info and 'binance_not_active_usdt_perpetual' in reason) or (cmc.get('identity')=='pinned' and cmc['result']=='fail'):
            decision = 'exclude'
        elif reason:
            decision = 'watch'
        else:
            decision = 'review_candidate'  # not a PAPER/REAL admission
        rows.append(dict(symbol=ticker, decision=decision,reasons=reason,cmc=cmc,quote_volume_24h=vol,
                         paper=paper, book_valid=len(good), book_rejected=bad, book_cost_bps=stats,
                         monthly=trends(evidence.get('candles',{}).get(ticker,[]),when)))
    return {'scope':'shadow_only_one_cut','publication':evidence['publication'],
            'cutoff':datetime.fromtimestamp(when,timezone.utc).isoformat(),
            'counts':{label:sum(r['decision']==label for r in rows) for label in ('exclude','watch','review_candidate')},
            'source_errors':evidence.get('errors',{}), 'exchange_clock_offset_sec':offset,
            'cmc_source':evidence.get('cmc_source'), 'cmc_retrieved_at':evidence.get('cmc_retrieved_at'), 'rows':rows}


def collect(publication, need_history, ids, output):
    if not re.fullmatch(r'\d{8}_\d{6}_\d{6}',publication):
        raise ValueError('publication must be a scanner run ID')
    audit = ROOT/'reports'/'daily_universe'/publication
    status = read(audit/'status.json')
    names = status['selected']
    if (status['status']!='published' or not names or len(names)>50 or len(set(names))!=len(names)
            or any(not SYMBOL.fullmatch(n) for n in names)):
        raise ValueError('unverified or unexpected publication')
    cutoff = time.time()
    e = dict(publication=publication,tickers=names,cutoff=cutoff,pinned_cmc_ids=ids,
             market={},exchange={},cmc={},paper={},depth={},candles={},clock=[],errors={})
    errors = e['errors']
    binance_blocked = False

    def get(label,url,binance):
        nonlocal binance_blocked
        if binance and binance_blocked:
            return None
        try:
            return fetch(url,binance=binance)
        except (OSError,ValueError) as err:
            errors[label] = type(err).__name__ + (f':{err.code}' if isinstance(err,HTTPError) else '')
            if binance and isinstance(err,HTTPError) and err.code in (418,429):
                binance_blocked=True
            return None

    e['exchange'] = get('exchange',BIN+'exchangeInfo',True) or {}
    info = {s['symbol']:s for s in e['exchange'].get('symbols',[])}
    bases=sorted({info.get(t,{}).get('baseAsset',t[:-4]) for t in names})
    cached = cmc_cached(output.parent, publication, cutoff, 20*3600)
    if cached is None:
        e['cmc'] = get('cmc',CMC+'?'+urlencode({'symbol':','.join(bases),'convert':'USD','skip_invalid':'true'}),False) or {}
        if e['cmc'].get('data'):
            e['cmc_retrieved_at']=time.time()
            e['cmc_source']='live_keyless'
        else:
            errors.setdefault('cmc','no_data')
            cached=cmc_cached(output.parent, publication, cutoff,24*3600)
    if cached is not None:
        e['cmc'], e['cmc_retrieved_at'], e['cmc_archive_sha256']=cached
        e['cmc_source']='point_in_time_cache'
    try:
        e['paper'] = paper_nominals(ROOT/'reports/paper_swarm_continuous/observations.sqlite',names,cutoff)
    except (OSError, sqlite3.Error):
        errors['paper']='archive_unavailable'
    for ticker in names:
        if info.get(ticker,{}).get('status')!='TRADING':
            continue
        row = get(ticker+':turnover',BIN+'ticker/24hr?'+urlencode({'symbol':ticker}),True)
        if isinstance(row,dict) and row.get('symbol')==ticker:
            e['market'][ticker]=row
        if need_history:
            data=get(ticker+':candles',BIN+'klines?'+urlencode({'symbol':ticker,'interval':'1d','limit':31}),True)
            if isinstance(data,list):
                e['candles'][ticker]=data
        time.sleep(.15)
    def sample_clock():
        sent=time.time()
        clock=get('exchange_clock',BIN+'time',True)
        received=time.time()
        if isinstance(clock,dict) and type(clock.get('serverTime')) is int:
            e['clock'].append(dict(sent=sent, received=received, server_ms=clock['serverTime']))

    sample_clock()
    for i in range(5):
        begun=time.monotonic()
        for ticker in names:
            if binance_blocked or time.time()-cutoff>COLLECTION_MAX_AGE:
                break
            if info.get(ticker,{}).get('status')!='TRADING':
                continue
            row=get(f'{ticker}:depth:{i}',BIN+'depth?'+urlencode({'symbol':ticker,'limit':50}),True)
            if isinstance(row,dict):
                e['depth'].setdefault(ticker,[]).append({'received':time.time(),'body':row})
            time.sleep(.15)
        if binance_blocked:
            break
        if i<4:
            time.sleep(max(0,3-(time.monotonic()-begun)))
    sample_clock()
    dump(output/'evidence.json',e)
    return read(output/'evidence.json')



def universe_markets(spot, futures):
    out = {}
    for kind, data in (('spot', spot), ('usd_m', futures)):
        if not isinstance(data.get('symbols'), list) or not data['symbols']:
            raise ValueError(f'{kind}: invalid exchangeInfo')
        for s in data['symbols']:
            symbol, base = s.get('symbol'), s.get('baseAsset')
            if s.get('status') != 'TRADING' or s.get('quoteAsset') != 'USDT':
                continue
            if (kind == 'spot' and s.get('isSpotTradingAllowed') is False
                    or kind == 'usd_m' and s.get('contractType') != 'PERPETUAL'):
                continue
            if not isinstance(symbol, str) or not isinstance(base, str) or not re.fullmatch(r'[\w$]+USDT', symbol, re.I):
                continue
            item = out.setdefault(symbol.upper(), {'symbol': symbol, 'base': base, 'markets': []})
            if item['base'].upper() != base.upper():
                raise ValueError(f'Inconsistent base asset for {symbol}')
            item['markets'].append(kind)
    return out


def universe_report(e, reference):
    market = universe_markets(e['spot'], e['futures'])
    indexed = {}
    for row in e['cmc']['data']:
        if isinstance(row, dict) and isinstance(row.get('symbol'), str):
            indexed.setdefault(row['symbol'].upper(), []).append(row)
    rows = []
    for _, item in sorted(market.items()):
        s, base = item['symbol'], item['base'].upper()
        candidates = [dict(r, symbol=base) for r in indexed.get(base, [])]
        result = cmc_fundamentals({'data': candidates}, base, e['pinned_cmc_ids'].get(s), e['cutoff'])
        if not candidates:
            result['reason'] = 'no_symbol_in_cmc_catalog'
        elif result.get('identity') == 'symbol_only':
            result['identity'] = 'symbol_only_within_cmc_catalog'
        rows.append(dict(item, **result))
    def keys(values):
        return {v.upper(): v for v in values}
    found = keys(r['symbol'] for r in rows if r['result'] == 'pass')
    ref = keys(reference)
    mapped = {r['symbol'].upper(): r for r in rows}
    overlap, only_ref, only_new = ref.keys() & found.keys(), ref.keys() - found.keys(), found.keys() - ref.keys()
    from collections import Counter
    causes = Counter((mapped[k]['reason'] if k in mapped else 'no_trading_usdt_market') for k in only_ref)
    return dict(mode='fundamentals_universe', cutoff=e['cutoff'], rules={'cap_usd_exclusive':10000000,'circulating_min_inclusive':str(MIN_FLOAT)},
                counts=dict(Counter(r['result'] for r in rows)),
                source_errors=e.get('errors',{}), candidate_count=len(market),
                catalog_scope=e.get('catalog_scope'), cmc_rows=len(e['cmc']['data']),
                comparison=dict(reference_size=len(ref), matches=len(overlap),
                    jaccard=len(overlap)/len(ref.keys()|found.keys()) if (ref or found) else None,
                    only_reference=[ref[k] for k in sorted(only_ref)],
                    only_proposed=[found[k] for k in sorted(only_new)], missing_by_reason=dict(causes)),
                proposed=list(found.values()), rows=rows)


def collect_universe(ids):
    spot = fetch('https://api.binance.com/api/v3/exchangeInfo', binance=True)
    futures = fetch(BIN+'exchangeInfo', binance=True)
    universe_markets(spot,futures)
    limit = 5000
    cmc = fetch(CMC.replace('quotes/','listings/')+'?'+urlencode({
        'start':1,'limit':limit,'market_cap_min':10000000,'convert':'USD'}))
    if (not isinstance(cmc.get('data'), list) or not cmc['data']
            or len(cmc['data']) >= limit or str(cmc.get('status',{}).get('error_code')) != '0'):
        raise ValueError('CoinMarketCap catalog returned no data or may be truncated')
    return dict(spot=spot,futures=futures,cmc=cmc,pinned_cmc_ids=ids,cutoff=time.time(),errors={},
                catalog_scope='CMC keyless listings/latest, cap at least USD 10M')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--universe', action='store_true', help='Compare fresh Binance/CMC universe in shadow mode')
    mode.add_argument('--universe-replay', type=Path, help='Replay universe evidence offline')
    mode.add_argument('--publication',help='Pinned scanner publication ID')
    mode.add_argument('--replay',type=Path,help='Replay previously saved evidence.json without network')
    parser.add_argument('--reference', type=Path, help='Ticker list for comparison, never used to generate candidates')
    parser.add_argument('--cmc-ids',type=Path,help='Optional independently verified mapping of ticker to CMC ID')
    parser.add_argument('--with-history',action='store_true',help='Add 30-day daily-candle diagnostics')
    args=parser.parse_args()
    ids=read(args.cmc_ids) if args.cmc_ids else {}
    output=OUT/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    if not output.resolve().is_relative_to((ROOT/'reports').resolve()):
        raise ValueError('Invalid shadow output location')
    if args.universe or args.universe_replay:
        if not args.reference:
            parser.error('--reference is required for universe comparison')
        ref_bytes = args.reference.read_bytes()
        reference = ref_bytes.decode('utf-8-sig').split()
        if not reference or any(not re.fullmatch(r'[\w$]+USDT', v, re.I) for v in reference):
            parser.error('reference must contain one USDT ticker per line')
        data = read(args.universe_replay) if args.universe_replay else collect_universe(ids)
        report = universe_report(data, reference)
        output.mkdir(parents=True)
        evidence = output/'universe_evidence.json'
        dump(evidence,data)
        report['evidence_sha256'] = hashlib.sha256(evidence.read_bytes()).hexdigest()
        report['reference_sha256'] = hashlib.sha256(ref_bytes).hexdigest()
        report['script_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        (output/'tickerspool.fundamentals.proposed.txt').write_text(''.join(v+'\n' for v in report['proposed']), encoding='utf-8')
        dump(output/'report.json',report)
        print(json.dumps({'report':str(output/'report.json'), 'counts':report['counts'], 'candidate_count':report['candidate_count'], 'comparison':{k:v for k,v in report['comparison'].items() if not isinstance(v,list)}},ensure_ascii=False))
        return
    output.mkdir(parents=True)
    e=read(args.replay) if args.replay else collect(args.publication,args.with_history,ids,output)
    report=build(e)
    source = args.replay if args.replay else output/'evidence.json'
    report['evidence_sha256']=hashlib.sha256(source.read_bytes()).hexdigest()
    report['script_sha256']=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    (output/'tickerspool.proposed.txt').write_text(''.join(r['symbol']+'\n' for r in report['rows']
                                                         if r['decision']=='review_candidate'),encoding='utf-8')
    dump(output/'report.json',report)
    print(json.dumps({'report':str(output/'report.json'),'counts':report['counts'],'errors':report['source_errors']},
                     ensure_ascii=False))


if __name__=='__main__':
    main()

