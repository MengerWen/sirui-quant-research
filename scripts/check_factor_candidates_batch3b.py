"""Collect the round13 ETF location and bounded RQData evidence; never compute factors."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import asdict
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / 'scripts'), str(REPO / '因子/algobench/src'),
               str(REPO / 'lv2_snapshot_workspace/src')]

ETF_CODES = ('510050', '510300', '510500', '512100', '159915', '588000',
             '512800', '512880', '512480', '512170')
INDICES = ('000016.XSHG', '000300.XSHG', '000905.XSHG', '000852.XSHG',
           '399006.XSHE', '000688.XSHG', '399986.XSHE', '399975.XSHE',
           'H30184.XSHG', '399989.XSHE')
DAYS = ('2026-07-03', '2026-07-06')
TRADE_COLUMNS = ('code', 'data_time', 'received_time', 'price', 'qty', 'side',
                 'seq', 'channel_no', 'bid_id', 'ask_id')
PROJECTIONS = {
    'book_3s': ('snapshot_time', ('code', 'snapshot_time', 'snapshot_id',
                                'bid_price_1', 'ask_price_1', 'bid_qty_1', 'ask_qty_1')),
    'open_auction_snapshot': ('time', ('code', 'time', 'exchange', 'open_price',
                                     'open_volume', 'buy_unmatched', 'sell_unmatched')),
}


def moment():
    from sirui_trading_window import BEIJING
    return datetime.now(BEIJING)


def digest(path):
    from algobench.anchors.rqdata_fetch import _sha256_file
    return _sha256_file(Path(path))


def write(path, value):
    from algobench.durable_control import durable_json
    durable_json(Path(path), value)


class CallLedger:
    """Record attempts before dispatch, including failed requests and split pages."""
    def __init__(self, path, identity, limits):
        self.path = Path(path)
        if self.path.exists():
            raise ValueError('attempt ledger already exists; retain it without retrying')
        self.value = dict(identity=identity, started_at=moment().isoformat(),
                          limits=limits, attempts=[], results=[])
        self.save()

    def save(self):
        write(self.path, self.value)

    def reserve(self, category, request):
        if category not in self.value['limits']:
            raise ValueError('unapproved request category')
        if sum(a['category'] == category for a in self.value['attempts']) >= self.value['limits'][category]:
            raise ValueError(category + ' attempt ceiling reached')
        self.value['attempts'].append(dict(category=category, request=request,
                                           at=moment().isoformat()))
        self.save()


def admit(account, revision):
    from factor_candidates_round10_support import scopes
    from sirui_trading_window import seconds_until_allowed
    import pwd
    if pwd.getpwuid(os.getuid()).pw_name != account or Path.home() != Path('/home/' + account):
        raise ValueError('execution account differs')
    actual = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip()
    if actual != revision or seconds_until_allowed(moment()):
        raise ValueError('execution SHA or trading-window admission failed')
    peers = scopes()
    own = Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    if sum(p['cpu'] for p in peers) > 16 or not any(p['group'] == own and p['cpu'] <= 1 for p in peers):
        raise ValueError('one-core guard and aggregate account admission required')
    return peers


@contextmanager
def projection(table):
    """Use the shared range reader for the two fixed derived-table schemas."""
    from snapshot import io as gateway
    from snapshot.external_snapshot import external_gateway
    time_column, columns = PROJECTIONS[table]

    def sql(spec):
        if spec.table != 'snapshot' or spec.code_range is None or spec.columns != columns:
            raise ValueError('fixed projection and single-day code range required')
        lo, hi = spec.code_range
        periods = ' OR '.join(f"(`{time_column}` >= '{i.start_inclusive}' AND "
                              f"`{time_column}` < '{i.end_exclusive}')" for i in spec.data_time_intervals)
        if not periods:
            raise ValueError('bounded time interval required')
        names = ','.join('`' + c + '`' for c in columns)
        return (f"SELECT {names} FROM l2.{table} WHERE date = '{spec.date}' "
                f"AND code >= '{lo}' AND code <= '{hi}' AND ({periods})")

    with external_gateway(None, columns, history=False, date_column='date', physical={}):
        with patch.object(gateway, 'build_select_sql', sql):
            yield columns


def trade_summary(frame, day):
    import pandas as pd
    stamps = pd.to_datetime(frame.data_time, errors='raise')
    if not stamps.empty and (not stamps.dt.strftime('%Y-%m-%d').eq(day).all()
                            or not (stamps.ge(day + ' 09:30:00') & stamps.lt(day + ' 09:35:00')).all()):
        raise ValueError('trade event time outside the requested window')
    sides = frame.side.astype('string')
    known = sides.isin(['B', 'S'])
    price, qty = pd.to_numeric(frame.price, errors='raise'), pd.to_numeric(frame.qty, errors='raise')
    amount = price * qty
    valid = price.gt(0) & qty.gt(0)
    total = float(amount[valid].sum())
    return dict(rows=len(frame), fields=list(frame.columns),
                non_null={c: int(frame[c].notna().sum()) for c in frame},
                side_values={str(k): int(v) for k, v in sides.value_counts(dropna=False).items()},
                null_side_rows=int(sides.isna().sum()), recognized_bs_rows=int(known.sum()),
                positive_amount_rows=int(valid.sum()),
                bs_amount_coverage=float(amount[valid & known].sum()) / total if total else None,
                direction_semantics='B/S tokens only; source semantics require separate verification',
                duplicate_identity_rows=int(frame.duplicated(['code', 'channel_no', 'seq']).sum()),
                raw_rows_persisted=False)


def quote_summary(frame, table):
    import pandas as pd
    clock = PROJECTIONS[table][0]
    stamps = pd.to_datetime(frame[clock], errors='raise')
    gaps = stamps.sort_values().diff().dt.total_seconds().dropna()
    result = dict(rows=len(frame), fields=list(frame.columns),
                  non_null={c: int(frame[c].notna().sum()) for c in frame},
                  timestamp_field=clock, observed_interval_seconds=gaps.value_counts().head(10).to_dict(),
                  original_quote_update_timestamp_verified=False,
                  freshness_60s_verified=False, common_3s_endpoints_verified=False)
    if table == 'book_3s':
        values = frame[['bid_price_1', 'ask_price_1', 'bid_qty_1', 'ask_qty_1']].apply(pd.to_numeric)
        result['valid_bbo_rows'] = int((values.notna().all(axis=1) &
            values.gt(0).fillna(False).all(axis=1) & values.bid_price_1.le(values.ask_price_1)).sum())
    else:
        result['supports_two_sided_quote_midpoint'] = False
    return result


def doris(args):
    import pandas as pd
    import pyarrow as pa
    from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range, DorisQueryError
    from snapshot.query_plan import QueryPlan
    from snapshot.account_sql import account_sql_limit
    peers = admit('wangly', args.revision)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    ledger = CallLedger(args.output, dict(account='wangly', revision=args.revision,
                                         peers=peers, shared_sql_limit=account_sql_limit()), {'doris': 10})
    wall, cpu = time.perf_counter(), time.process_time()
    current = {}

    def counted(*a, **kw):
        admit('wangly', args.revision)
        ledger.reserve('doris', current.copy())
        return subprocess.Popen(*a, **kw)

    def sample(table, day, code):
        current.clear()
        current.update(table='l2.' + table, date=day, code=code)
        metrics = StreamMetrics()
        def read(logical, columns):
            period = ('09:15:00', '09:25:00') if table == 'open_auction_snapshot' else ('09:30:00', '09:35:00')
            plan = QueryPlan.for_research(day, [code], tables=(logical,), columns_by_table={logical: columns},
                data_time_intervals_by_table={logical: (DataTimeInterval(day + ' ' + period[0], day + ' ' + period[1]),)})
            parts = load_table_code_range(plan.code_range_spec(logical, [code]), arrow_threads=1,
                metrics=metrics, max_rows=100000, max_bytes=32 << 20,
                query_timeout_seconds=90, popen_factory=counted)
            return pd.concat(list(parts.values()), ignore_index=True) if parts else pd.DataFrame(columns=columns)
        try:
            if table == 'trade':
                frame = read('trade', TRADE_COLUMNS)
                summary = trade_summary(frame, day)
            else:
                with projection(table) as columns:
                    frame = read('snapshot', columns)
                summary = quote_summary(frame, table)
            result = dict(current, status='sampled', summary=summary)
        except DorisQueryError as exc:
            result = dict(current, status='query_failed', error_type=type(exc).__name__)
        result['telemetry'] = asdict(metrics)
        ledger.value['results'].append(result)
        ledger.save()
        return result

    try:
        rows = [sample('trade', day, code) for day in DAYS for code in ('159915', '510300')]
        if any(r.get('summary', {}).get('recognized_bs_rows', 0) for r in rows):
            sample('trade', '2023-08-31', '510300')
            sample('trade', '2024-01-02', '159915')
        for table in PROJECTIONS:
            for day, code in zip(DAYS, ('510300', '159915')):
                sample(table, day, code)
        ledger.value['status'] = 'completed_samples_only'
    finally:
        ledger.value.update(completed_at=moment().isoformat(), wall_seconds=time.perf_counter()-wall,
                            cpu_seconds=time.process_time()-cpu, raw_rows_persisted=False)
        ledger.save()


def announcement_summary(frame):
    """Keep field/precision evidence and content identities, without exporting announcement bodies."""
    import pandas as pd
    if frame is None:
        return dict(rows=0, columns=[], fields={}, row_sha256=[])
    data = frame.copy()
    fields, index_fields = {}, {}

    def describe(name, series):
        item = dict(dtype=str(series.dtype), non_null=int(series.notna().sum()))
        if name in ('info_date', 'create_tm', 'rice_create_tm'):
            if pd.api.types.is_numeric_dtype(series) and not (
                    name == 'info_date' and series.dropna().astype(str).str.fullmatch(r'\d{8}').all()):
                item['numeric_time_unit_unverified'] = True
            else:
                stamps = pd.to_datetime(series.astype('string'), format='mixed', errors='coerce')
                item.update(parseable=int(stamps.notna().sum()),
                            non_midnight=int(stamps.ne(stamps.dt.normalize()).where(stamps.notna(), False).sum()),
                            minimum=str(stamps.min()), maximum=str(stamps.max()))
        return item

    for name in data:
        fields[str(name)] = describe(name, data[name])
    named_levels = [(i, name) for i, name in enumerate(data.index.names) if name is not None]
    for i, name in named_levels:
        index_fields[str(name)] = describe(name, pd.Series(data.index.get_level_values(i)))
    hashes = []
    for index, row in data.iterrows():
        levels = index if isinstance(data.index, pd.MultiIndex) else (index,)
        identity = {str(name): str(levels[i]) for i, name in named_levels}
        encoded = json.dumps(identity, sort_keys=True) + '\n' + row.to_json(date_format='iso', date_unit='ns')
        hashes.append(hashlib.sha256(encoded.encode()).hexdigest())
    return dict(rows=len(data), columns=[str(c) for c in data], fields=fields,
                index_names=list(data.index.names), index_fields=index_fields, row_sha256=sorted(hashes),
                explicit_id_fields=[str(c) for c in data if str(c).lower() in ('id', 'announcement_id', 'event_id')])


def production_scope(unit):
    return unit.startswith('guard-sse') and 'label' not in unit and any(
        role in unit for role in ('incremental', 'production', 'takeover', 'latest'))


def require_wenjie_completion(path, revision):
    peers = admit('wenjie', revision)
    proof = json.loads(Path(path).read_text())
    age = (moment() - datetime.fromisoformat(proof['observed_at'])).total_seconds()
    if proof['sse_production_finished'] is not True or not 0 <= age <= 900:
        raise ValueError('fresh, read-only SSE completion evidence required')
    for row in proof['receipts']:
        if digest(row['path']) != row['sha256']:
            raise ValueError('SSE completion receipt content differs')
    if not proof['receipts']:
        raise ValueError('SSE final receipt evidence required')
    import psutil
    for proc in psutil.process_iter(['pid', 'uids', 'cmdline']):
        if proc.info['uids'].real != os.getuid() or proc.pid == os.getpid():
            continue
        command = ' '.join(proc.info['cmdline'] or [])
        if any(s in command for s in ('run_sse_incremental_factor_campaign', 'run_sse_public340_factor_production',
                                      'run_sse_channel_production', 'run_sse_takeover', 'sse683-incremental')):
            raise ValueError('SSE production process is still present')
    if any(production_scope(row['unit']) for row in peers):
        raise ValueError('SSE production scope is still present')


def rqdata(args):
    import importlib.metadata
    import pandas as pd
    from algobench.anchors.rqdata_network import SocketBudget, assert_download_window, load_paced_client, session_rate_applies
    from sirui_trading_window import is_trading_day
    from fetch_factor_candidates_references import active_rqdata_peers
    require_wenjie_completion(args.sse_completion_evidence, args.revision)
    if active_rqdata_peers():
        raise ValueError('active RQData peer; shared download rate not available')
    ledger = CallLedger(args.output, dict(account='wenjie', revision=args.revision,
        completion_evidence_sha256=digest(args.sse_completion_evidence)), {'etf': 12, 'announcement': 5})
    budget = SocketBudget(window=lambda: assert_download_window(moment(), is_trading_day=is_trading_day),
        throttle=lambda: session_rate_applies(moment(), is_trading_day=is_trading_day))

    def call(category, request, function):
        require_wenjie_completion(args.sse_completion_evidence, args.revision)
        ledger.reserve(category, request)
        try:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                return True, function()
        except Exception as exc:
            ledger.value['results'].append(dict(request=request, status='request_failed',
                                                 error_type=type(exc).__name__))
            ledger.save()
            return False, None

    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            client = load_paced_client(budget)
        ledger.value['client_version'] = importlib.metadata.version('rqdatac')
        codes = [code + ('.XSHE' if code.startswith('15') else '.XSHG') for code in ETF_CODES]
        ok, instruments = call('etf', dict(api='instruments', codes=codes), lambda: client.instruments(codes))
        fields = ('order_book_id', 'symbol', 'listed_date', 'underlying_order_book_id',
                  'underlying_symbol', 'fund_type', 'exchange', 'benchmark', 'tracking_index')
        ledger.value['instruments'] = [{name: str(getattr(item, name)) for name in fields
                                       if getattr(item, name, None) is not None} for item in instruments] if ok else []
        ledger.save()
        for index in INDICES:
            ok, value = call('etf', dict(api='index_weights', index=index, date='2023-06-30'),
                             lambda: client.index_weights(index, '2023-06-30'))
            if not ok:
                continue
            if value is None:
                result = dict(index=index, date='2023-06-30', rows=0)
            else:
                weights = pd.Series(value, dtype=float)
                result = dict(index=index, date='2023-06-30', rows=len(weights),
                              non_null=int(weights.notna().sum()), weight_sum=float(weights.sum()),
                              payload=weights.to_dict())
            ledger.value['results'].append(result)
            ledger.save()
        stocks = ['000001.XSHE', '600000.XSHG', '300750.XSHE', '688981.XSHG']
        for day in ('2026-04-30', '2026-04-30', '2024-01-02', '2023-08-31', '2026-10-30'):
            ok, value = call('announcement', dict(api='get_announcement', codes=stocks, date=day),
                             lambda: client.get_announcement(stocks, start_date=day, end_date=day))
            if not ok:
                continue
            ledger.value['results'].append(dict(api='get_announcement', date=day,
                                                summary=announcement_summary(value)))
            ledger.save()
        ledger.value['status'] = 'completed_samples_only'
    finally:
        ledger.value.update(completed_at=moment().isoformat(), network=budget.snapshot())
        ledger.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('doris', 'rqdata'))
    parser.add_argument('--revision', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--sse-completion-evidence', type=Path)
    args = parser.parse_args()
    if args.action == 'rqdata' and args.sse_completion_evidence is None:
        parser.error('rqdata requires --sse-completion-evidence')
    (doris if args.action == 'doris' else rqdata)(args)


if __name__ == '__main__':
    main()
