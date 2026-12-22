"""Wenjie-only inputs. This module never opens a blind-period shard or issues cross-day Doris range SQL."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from functools import lru_cache
import io
import json
import os
from pathlib import Path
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
XSHG_L1_REF_PREFIX = 'outputs/sirui/algobench/anchors/raw/reference/XSHG/v1/'
XSHG_L1_REF_MANIFEST_SHA = 'a0e36df4a67fd4672227b0c3ab98b7bfb81f63f083126359ab00563297fd3ce5'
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


def _parse_l1_lines(raw: bytes, market: str):
    require(0 < len(raw) < 64*1024**2 and raw.count(b'\n') < 1_000_000, 'L1 page size')
    pattern = r'[03][0-9]{5}' if market=='XSHE' else MARKETS[market]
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


@lru_cache(maxsize=64)
def _l1_cached(day, market, table):
    from snapshot.account_sql import query_slot
    from snapshot.io import wait_for_doris_window
    day_check(day)
    projection = {'daily_bar':'order_book_id, num_trades, limit_up, limit_down',
                  'st_status':'order_book_id, is_st'}[table]
    # Strictly single-day, exchange-sized L1 reference page. No date-range SQL, sorting or aggregation.
    exchange = f"exchange = '{market}'" if table=='daily_bar' else f"order_book_id LIKE '%.{market}'"
    sql = f"SELECT {projection} FROM l1.{table} WHERE date = '{day}' AND {exchange};"
    login_path = os.environ.get('SIRUI_DB_LOGIN_PATH', 'l2')
    with query_slot():
        wait_for_doris_window()
        raw = subprocess.check_output(
            ['mysql','--login-path='+login_path,'--batch','--raw',
             '--quick','--skip-column-names','-e',sql], timeout=120, stderr=subprocess.DEVNULL)
    return _parse_l1_lines(raw, market)


def _normalize_l1_str(value) -> str:
    if value is None:
        return 'NULL'
    text = str(value).strip()
    if text in ('', 'None', 'nan', 'NaN', 'NULL', '\\N'):
        return 'NULL'
    return text


def preload_l1_from_xshg_ref_cache(days, store=None) -> int:
    """Zero-SQL read-only preload of XSHG daily_bar & st_status from wenjie's signed XSHG/v1 reference cache."""
    from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, DevSealedCatalog

    wanted = {day_check(d) for d in days}
    missing = [d for d in sorted(wanted)
               if (d, 'XSHG', 'daily_bar') not in _L1_BULK or (d, 'XSHG', 'st_status') not in _L1_BULK]
    if not missing:
        return 0

    if store is None:
        from storage_lifecycle_cli import NativeS3
        store = NativeS3('wenjie')

    manifest = signed_json(store, XSHG_L1_REF_PREFIX + 'manifest.json', XSHG_L1_REF_MANIFEST_SHA)
    months_map = manifest.get('months', {})
    needed_months = sorted({d[:7] for d in missing})
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    xshg_pat = re.compile(MARKETS['XSHG'])
    loaded_days: set[str] = set()

    for ym in needed_months:
        require(ym <= LAST[:7], f'month outside development bound: {ym}')
        require(ym in months_map, f'missing month in XSHG/v1 reference manifest: {ym}')
        files = months_map[ym]['files']

        for dataset, cols in (
            ('daily_bar', ['date', 'order_book_id', 'num_trades', 'limit_up', 'limit_down']),
            ('st_status', ['date', 'order_book_id', 'is_st']),
        ):
            rec = next(r for r in files if r['dataset'] == dataset)
            key = XSHG_L1_REF_PREFIX + rec['path']
            raw = store.get(key)
            require(raw is not None and sha(raw) == rec['sha256'], f'XSHG/v1 {dataset} digest mismatch: {ym}')
            tbl = cat.read_parquet_bytes(
                raw,
                columns=cols,
                has_verified_partition_bound=False,
                source_label=key,
                date_col='date',
            )
            data = tbl.to_pydict()
            dates_col = data['date']
            oids_col = data['order_book_id']
            by_day: dict[str, dict[str, list[str]]] = defaultdict(dict)

            if dataset == 'daily_bar':
                tr_col = data['num_trades']
                up_col = data['limit_up']
                dn_col = data['limit_down']
                for d_raw, oid_raw, tr_raw, up_raw, dn_raw in zip(dates_col, oids_col, tr_col, up_col, dn_col):
                    d_key = str(d_raw)[:10]
                    if d_key not in wanted:
                        continue
                    oid = str(oid_raw)
                    if not oid.endswith('.XSHG') or len(oid) != 11:
                        continue
                    code = oid[:6]
                    if not xshg_pat.fullmatch(code):
                        continue
                    day_map = by_day[d_key]
                    require(code not in day_map, f'duplicate XSHG L1 daily_bar stock on {d_key}')
                    day_map[code] = [
                        _normalize_l1_str(tr_raw),
                        _normalize_l1_str(up_raw),
                        _normalize_l1_str(dn_raw),
                    ]
            else:
                st_col = data['is_st']
                for d_raw, oid_raw, st_raw in zip(dates_col, oids_col, st_col):
                    d_key = str(d_raw)[:10]
                    if d_key not in wanted:
                        continue
                    oid = str(oid_raw)
                    if not oid.endswith('.XSHG') or len(oid) != 11:
                        continue
                    code = oid[:6]
                    if not xshg_pat.fullmatch(code):
                        continue
                    day_map = by_day[d_key]
                    require(code not in day_map, f'duplicate XSHG L1 st_status stock on {d_key}')
                    sv = '1' if str(st_raw).strip().lower() in ('1', 'true') else '0'
                    day_map[code] = [sv]

            for d_key, stock_map in by_day.items():
                require(bool(stock_map), f'empty XSHG/v1 {dataset} on {d_key}')
                _L1_BULK[(d_key, 'XSHG', dataset)] = stock_map
                loaded_days.add(d_key)

    return len(loaded_days)


def preload_l1(days, workers: int = 2, *, markets: tuple[str, ...] = ('XSHG', 'XSHE'),
               prefer_ref_cache: bool = True, store=None):
    """Preload L1 daily_bar & st_status using signed local XSHG ref cache first, falling back strictly to single-day SQL."""
    wanted = sorted({day_check(d) for d in days})
    if not wanted:
        return

    if prefer_ref_cache and 'XSHG' in markets:
        preload_l1_from_xshg_ref_cache(wanted, store=store)

    tasks = [
        (d, market, table)
        for d in wanted
        for market in markets
        for table in ('daily_bar', 'st_status')
        if (d, market, table) not in _L1_BULK
    ]
    if not tasks:
        return

    # Strictly single-day queries bounded to <= 2 shared account SQL slots (zero date-range SQL).
    with ThreadPoolExecutor(max_workers=max(1, min(2, workers))) as pool:
        for (d, market, table), stock_map in zip(tasks, pool.map(lambda t: _l1_cached(*t), tasks)):
            _L1_BULK[(d, market, table)] = stock_map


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
