"""Wenjie-only inputs. This module never opens a blind-period shard."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
import io
import json
import os
import re
import subprocess
import tempfile

from t0_stage0_contracts import (
    FIRST, LAST, PROBES, calendar_check, day_check, encode, membership, require, sha, szse_check,
)

ROOT = 'outputs/sirui/published/'
COMPONENTS = ROOT+'rqdata-index-components/rq-components-202312-202610-r01/'
COMPONENT_SHA = 'a1d39b5c89a7bb7194767f7aa3926e8dec2c349777b30fcafe66a532c228e41d'
CALENDAR = ROOT+'factor-candidates-reference/fc-batch1a-rq-20261102-r01/calendar.json'
CALENDAR_SHA = 'c95fb30b60fe739547bad8f2c763100ddb67d834b5dc30b36a136655502f6627'
MARKETS = {'XSHG':r'(60[0-9]{4}|688[0-9]{3})', 'XSHE':r'(00[0-9]{4}|300[0-9]{3})'}
INDEX_IDS = {'000905.XSHG':'csi500', '000852.XSHG':'csi1000'}


def signed_json(store, key, expected):
    raw = store.get(key)
    require(raw and sha(raw) == expected, 'reference digest mismatch')
    return json.loads(raw)


def load_calendar(store):
    from prepare_szse344_model_inputs import unwrap
    raw = unwrap(signed_json(store, CALENDAR, CALENDAR_SHA))
    days = raw['dates'] if isinstance(raw, dict) else raw
    return calendar_check([d for d in days if FIRST <= d <= LAST])


def load_pools(store, days, supplement, digest):
    """Bind supplemental 300/2000 sets to exactly the same prior snapshot dates."""
    import pyarrow.parquet as pq
    manifest = signed_json(store, COMPONENTS+'manifest.json', COMPONENT_SHA)
    require(manifest['complete'] and set(manifest['indexes'].values()) == set(INDEX_IDS), 'component manifest')
    require(supplement.startswith(ROOT) and '..' not in supplement.split('/'), 'supplement path')
    extra = signed_json(store,supplement,digest)
    require(extra['schema']=='stage0-prior-index-sets-v1' and max(extra['sets']) <= LAST,
            'need development-only supplemental membership')
    # Only the previous monthly observation strictly before D-1 is admissible.
    available = sorted(d for d in manifest['dates'] if d <= LAST)
    stamps = {}
    for day in days:
        before = (date.fromisoformat(day_check(day))-timedelta(days=1)).isoformat()
        candidates = [s for s in available if s < before and s[:7] < day[:7]]
        require(candidates, 'missing prior monthly snapshot')
        stamp = max(candidates)
        require(0 < (date.fromisoformat(day)-date.fromisoformat(stamp)).days <= 63, 'stale membership')
        stamps[day] = stamp
    wanted = set(stamps.values())
    require(wanted <= extra['sets'].keys(),'incomplete prior 300/2000 membership')
    sets = {stamp:dict(extra['sets'][stamp]) for stamp in wanted}
    for file in manifest['files']:
        path = file['path']
        if not (path.startswith('index_components/') and path.endswith('.parquet')):
            continue
        match = re.search(r'__(\d{4}-\d\d-\d\d)_(\d{4}-\d\d-\d\d)\.parquet$',path)
        require(match and match[1] == match[2] and '..' not in path.split('/'), 'unknown shard time')
        stamp = match[1]
        if stamp not in wanted:
            continue
        raw = store.get(COMPONENTS+path)
        require(raw and sha(raw)==file['sha256'], 'component digest')
        data = pq.ParquetFile(io.BytesIO(raw)).read(columns=['date','code','index_code']).to_pydict()
        ids = set(data['index_code'])
        require(len(ids)==1 and set(map(str,data['date']))=={stamp}, 'component bounds')
        key = INDEX_IDS[ids.pop()]
        require(key not in sets[stamp], 'duplicated monthly set')
        sets[stamp][key] = data['code']
    pools = {s:membership(sets[s]) for s in wanted}
    return {d:pools[stamps[d]] for d in days}


_L1_BULK: dict[tuple[str, str, str], dict[str, list[str]]] = {}


def _parse_l1_lines(raw: bytes, market: str, with_date: bool = False):
    require(0 < len(raw) < 64*1024**2 and raw.count(b'\n') < 1_000_000, 'L1 page size')
    pattern = r'[03][0-9]{5}' if market=='XSHE' else MARKETS[market]
    if not with_date:
        result = {}
        for line in raw.decode('ascii').splitlines():
            symbol, *values = line.split('\t')
            if not symbol.endswith('.'+market):
                continue
            code = symbol[:6]
            if not re.fullmatch(pattern, code) or len(symbol) != 11:
                continue
            require(code not in result, 'duplicate L1 stock')
            result[code] = values
        require(result, 'empty L1 pool')
        return result
    by_day: dict[str, dict[str, list[str]]] = defaultdict(dict)
    for line in raw.decode('ascii').splitlines():
        d_str, symbol, *values = line.split('\t')
        d_key = d_str[:10]
        day_check(d_key)
        if not symbol.endswith('.'+market):
            continue
        code = symbol[:6]
        if not re.fullmatch(pattern, code) or len(symbol) != 11:
            continue
        day_map = by_day[d_key]
        require(code not in day_map, 'duplicate L1 stock')
        day_map[code] = values
    return by_day


@lru_cache(maxsize=32)
def _l1_cached(day, market, table):
    from snapshot.account_sql import query_slot
    from snapshot.io import wait_for_doris_window
    projection = {'daily_bar':'order_book_id, num_trades, limit_up, limit_down',
                  'st_status':'order_book_id, is_st'}[table]
    # One single-day, exchange-sized L1 reference page. No SQL sorting or aggregation.
    exchange = f"exchange = '{market}'" if table=='daily_bar' else f"order_book_id LIKE '%.{market}'"
    sql = f"SELECT {projection} FROM l1.{table} WHERE date = '{day}' AND {exchange};"
    login_path = os.environ.get('SIRUI_DB_LOGIN_PATH', 'l2')
    with query_slot():
        wait_for_doris_window()
        raw = subprocess.check_output(
            ['mysql','--login-path='+login_path,'--batch','--raw',
             '--quick','--skip-column-names','-e',sql], timeout=120, stderr=subprocess.DEVNULL)
    return _parse_l1_lines(raw, market, with_date=False)


def preload_l1(days, workers: int = 4):
    """Pre-fetch development-only monthly L1 pages up front so C++ Doris scans run with zero mysql CLI spawns."""
    from concurrent.futures import ThreadPoolExecutor
    from snapshot.account_sql import query_slot
    from snapshot.io import wait_for_doris_window
    wanted = {day_check(d) for d in days}
    missing = [d for d in sorted(wanted)
               if any((d, m, t) not in _L1_BULK for m in ('XSHG', 'XSHE') for t in ('daily_bar', 'st_status'))]
    if not missing:
        return
    months = defaultdict(list)
    for d in missing:
        months[d[:7]].append(d)
    tasks = [(ym, min(ds), max(ds), market, table)
             for ym, ds in sorted(months.items())
             for market in ('XSHG', 'XSHE')
             for table in ('daily_bar', 'st_status')]
    login_path = os.environ.get('SIRUI_DB_LOGIN_PATH', 'l2')

    def fetch_chunk(task):
        _, d_min, d_max, market, table = task
        day_check(d_min)
        day_check(d_max)
        projection = {'daily_bar':'date, order_book_id, num_trades, limit_up, limit_down',
                      'st_status':'date, order_book_id, is_st'}[table]
        exchange = f"exchange = '{market}'" if table=='daily_bar' else f"order_book_id LIKE '%.{market}'"
        sql = f"SELECT {projection} FROM l1.{table} WHERE date >= '{d_min}' AND date <= '{d_max}' AND {exchange};"
        with query_slot():
            wait_for_doris_window()
            raw = subprocess.check_output(
                ['mysql','--login-path='+login_path,'--batch','--raw',
                 '--quick','--skip-column-names','-e',sql], timeout=180, stderr=subprocess.DEVNULL)
        return market, table, _parse_l1_lines(raw, market, with_date=True)

    with ThreadPoolExecutor(max_workers=max(1, min(4, workers))) as pool:
        for market, table, by_day in pool.map(fetch_chunk, tasks):
            for d_key, stock_map in by_day.items():
                if d_key in wanted and stock_map:
                    _L1_BULK[(d_key, market, table)] = stock_map


def l1(day, market, table):
    day_check(day)
    require(market in MARKETS, 'exchange')
    hit = _L1_BULK.get((day, market, table))
    if hit is not None:
        return hit
    return _l1_cached(day, market, table)


def _fmt_price(value):
    return value if value in ('NULL', '\\N') else f'{float(value):.6f}'


def prepare(day, family, index):
    rows, pairs, expected = [], {}, defaultdict(lambda: [0,0,0])
    for market in (('XSHG','XSHE') if family=='snapshot' else ('XSHG',)):
        daily = l1(day,market,'daily_bar')
        st = l1(day,market,'st_status')
        for code,(trades,up,down) in sorted(daily.items()):
            trades = 0 if trades in ('NULL','\\N') else int(trades)
            require(0<=trades<=2**32-1,'invalid workload hint')
            if market=='XSHE':
                pairs[code] = trades
            if not re.fullmatch(MARKETS[market],code):
                continue
            require(st.get(code) in (['0'],['1']),'missing or invalid ST status')
            pool = index.get(code,'other')
            flag = st[code] == ['1']
            board = 'star' if code.startswith('688') else 'chinext' if code.startswith('300') else 'main'
            key = '.'.join((market,board,pool))
            totals = expected[key]
            totals[0] += 1
            totals[1] += flag
            totals[2] += trades
            rows.append(dict(code=code,trades=trades,up=_fmt_price(up),down=_fmt_price(down),st=flag,pool=pool))
        require(any(k.startswith(market+'.') for k in expected), 'empty target market')
    request = encode(dict(date=day,stocks=sorted(rows,key=lambda x:x['code'])))
    return request, {k:tuple(v) for k,v in expected.items()}, pairs


def compare_szse(day, counts, binaries, reference, revision, hot):
    """Only aggregate comparison receipts leave this function. Original SZSE universe is intentional."""
    import measure_szse_intraday_workload_campaign as old
    require(day_check(day) in PROBES and counts,'pair outside pilot')
    codes = sorted(counts)
    with tempfile.TemporaryDirectory(dir=hot) as tmp:
        picks, hints = Path(tmp)/'picks.json', Path(tmp)/'counts.json'
        picks.write_bytes(old.encode({day:codes}))
        hints.write_bytes(old.encode({day:counts}))
        results = []
        for binary in (False, True):
            library = binaries/'libszse_intraday_counts.so'
            driver = binaries/'doris_prepared_mysql'
            args = [binaries/'collect_szse_intraday_workload','--library',library,'--picks',picks,
                    '--l1-trade-counts',hints,'--query-workers','2','--stock-workers','6']
            if binary:
                args.extend(['--prepared-mysql',driver])
            raw = subprocess.check_output(args,stderr=subprocess.DEVNULL)
            run = dict(revision=revision,library_sha256=sha(library.read_bytes()),
                       prepared_mysql_sha256=sha(driver.read_bytes()) if binary else None,
                       query_workers=2,stock_workers=6)
            actual = old.validate(raw,day,codes,counts,run,sha(hints.read_bytes()))
            results.append(szse_check(day,actual,reference))
        require(results[0]==results[1],'SZSE text and prepared differ')
    return results[0]
