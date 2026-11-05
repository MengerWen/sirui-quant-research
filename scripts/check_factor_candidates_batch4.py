"""Round19 M2/L1/V1 input checks on signed wenjie sources; no factor production."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from algobench.anchors.rqdata_futures_contracts import FuturesContracts, active_contracts, immutable_json
from algobench.durable_control import durable_json
from algobench.read_cache import sha256_file
from algobench.artifact_io import ObjectPublication
from result_transfer_contract import _validate_relative_path
from factor_candidates_round10_support import scopes
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
from sirui_trading_window import BEIJING, seconds_until_allowed

REPO = Path(__file__).resolve().parents[1]
PUBLISHED = Path('/home/wenjie/hdd-store/outputs/sirui/published')
SYMBOLS = {'IH': '000016.XSHG', 'IF': '000300.XSHG', 'IC': '000905.XSHG', 'IM': '000852.XSHG'}
GATE_DAYS = ('2024-08-14', '2025-10-23', '2025-09-01', '2026-06-22', '2026-10-28')
TRADE_COLUMNS = ('code', 'data_time', 'price', 'qty', 'seq', 'channel_no', 'bid_id', 'ask_id')
TASK_BUDGET = 64 << 20
VENDOR_RULE_SHA = 'f2762ccd1295a9169e5f969518b9887bc8283c39e0727d102d690f78dba1c40b'
SOURCE_SPECS = {
    'full': ('rqdata-1m/rq1m-full-20261031-r01', '1fdbbf7df987e24e99b07b9eafec37125f2d88bdb9a4aa518232fe56ccc8bc4f'),
    'prior': ('rqdata-1m/rq1m-szse-signal-20261029-r01', '51bea75412779bda89d2752ceeaae7729a0a20969da188b45845f6939c7da3d2'),
    'futures': ('rqdata-futures-contracts/rq-futures-contracts-20261102-r01', '121199cdfd45bd31205e811183f4e9cd1a9330bea169f39c53f81e42594933ee'),
}


def moment():
    return datetime.now(BEIJING).isoformat()


class WenjieSource:
    """Adapt the signed reader to an original publication, without import markers."""
    def __init__(self, name, hot):
        relative, expected = SOURCE_SPECS[name]
        self.root, self.hot = PUBLISHED / relative, Path(hot)
        self.hot.mkdir(parents=True, exist_ok=True)
        self.publication = ObjectPublication.for_path(self.root)
        manifest, digest = self.publication.read_json(self.root / 'TRANSFER_MANIFEST.json', with_sha256=True)
        success = self.publication.read_json(self.root / '_SUCCESS')
        if (digest != expected or success['manifest_sha256'] != digest
                or manifest['producer'] != 'wenjie' or manifest['producer_host'] != 'dataserver-1'
                or manifest['run_id'] != self.root.name):
            raise ValueError('original publication identity differs: ' + name)
        self.files = {_validate_relative_path(r['path']): r for r in manifest['files']}
        if len(self.files) != len(manifest['files']):
            raise ValueError('duplicate source paths')
        self.identity = dict(root=str(self.root), manifest_sha256=digest)
        self.used = {}

    def record(self, relative):
        item = self.files[_validate_relative_path(relative)]
        row = dict(path=str(self.root/relative), sha256=item['sha256'], bytes=item['bytes'])
        self.used[relative] = row
        return row

    def json(self, relative):
        row = self.record(relative)
        value, digest = self.publication.read_json(self.root/relative, with_sha256=True)
        if digest != row['sha256']:
            raise ValueError('signed JSON content differs')
        if isinstance(value, dict) and set(value) == {'value', 'sha256'}:
            return immutable_json(self.root/relative)
        return value

    def frame(self, relative, *, columns=None, codes=None):
        """Read a manifest-bound shard through the common bounded publication IO."""
        row = self.record(relative)
        with TemporaryDirectory(prefix='read-', dir=self.hot) as directory:
            local = Path(directory)/'part.parquet'
            self.publication.stage_verified(Path(row['path']), local,
                expected_sha256=row['sha256'], maximum_bytes=64 << 20)
            filters = [('rq_code', 'in', list(codes))] if codes is not None else None
            return pq.read_table(local, columns=columns, filters=filters, use_threads=False).to_pandas()


def publish(path, value):
    expected = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    if len(json.dumps(expected, ensure_ascii=False).encode('utf-8')) > TASK_BUDGET:
        raise ValueError('derived result exceeds task budget')
    durable_json(path, value)
    raw = Path(path).read_bytes()
    publication = ObjectPublication.for_path(path)
    observed, digest = publication.read_json(path, with_sha256=True)
    if observed != expected or digest != hashlib.sha256(raw).hexdigest():
        raise ValueError('result readback differs')
    if len(raw) > TASK_BUDGET:
        raise ValueError('derived result exceeds task budget')
    return dict(path=str(path), sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw))


def admission(args):
    if Path.home() != Path('/home/wenjie') or os.getuid() != 1005:
        raise ValueError('wenjie account required')
    actual = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip()
    if actual != args.revision or seconds_until_allowed(datetime.now(BEIJING)):
        raise ValueError('execution SHA or trading window differs')
    peers = scopes()
    own = Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    if not any(r['group'] == own and r['cpu'] <= 2 for r in peers):
        raise ValueError('two-core guard required')
    memory_max = 0
    for row in peers:
        root = Path('/sys/fs/cgroup') / row['group'].lstrip('/')
        value = (root / 'memory.max').read_text().strip()
        if value == 'max':
            raise ValueError('unbounded peer memory')
        row.update(memory_max_bytes=int(value), memory_current_bytes=int((root / 'memory.current').read_text()))
        memory_max += int(value)
    account_root = Path('/sys/fs/cgroup/user.slice/user-1005.slice')
    current = int((account_root / 'memory.current').read_text())
    if sum(r['cpu'] for r in peers) > 16 or memory_max > 100 << 30 or current > 100 << 30:
        raise ValueError('account resources require waiting')
    q = subprocess.run(['quota', '-w'], capture_output=True, text=True, check=True)
    row = next(r.split() for r in q.stdout.splitlines() if '/dev/' in r)
    remaining = (int(row[3]) - int(row[1])) * 1024
    if remaining < SYSTEM_FREE_RESERVE_BYTES + (64 << 20):
        raise ValueError('system disk reserve insufficient')
    from cleanup_s3_retired_trials import client
    account = client('wenjie').account()
    quota = int(account['details']['quota']['quota'])
    if int(account['size']) + (2 << 30) + TASK_BUDGET > quota:
        raise ValueError('S3 capacity insufficient')
    environment_path = Path(sys.prefix).parent / 'COMPLETE.json'
    environment = json.loads(environment_path.read_text())
    if not environment['complete'] or environment['lock_sha256'] != sha256_file(REPO/'requirements/server-py314.lock'):
        raise ValueError('server environment receipt or lock differs')
    return dict(at=moment(), revision=actual, python=sys.executable, peers=peers,
        account_memory_current_bytes=current, system_remaining_bytes=remaining,
        s3_current_bytes=int(account['size']), s3_quota_bytes=quota,
        s3_other_and_failure_reserve_bytes=2 << 30, own_output_budget_bytes=TASK_BUDGET,
        own_guard_memory_bytes=8 << 30, raw_rows_persisted=False,
        environment=dict(path=str(environment_path), sha256=sha256_file(environment_path),
                         pandas=pd.__version__, pyarrow=pa.__version__))


def roll_selection(day, dominant, information, calendar):
    if dominant not in information:
        return None, 'unknown_contract'
    expiry = information[dominant]['last_trading_date']
    remaining = sum(day < d <= expiry for d in calendar)
    if expiry > calendar[-1] and remaining < 5:
        return None, 'trading_calendar_not_cover_expiry_threshold'
    if remaining >= 5:
        return dominant, None
    active = active_contracts(information, day, dominant[:2])
    if dominant not in active or active.index(dominant) + 1 == len(active):
        return None, 'next_live_contract_missing'
    return active[active.index(dominant) + 1], None


def switch_evidence(day, previous_day, old, new, daily):
    """Compare prior-day leaders, without claiming vendor publication time."""
    part = daily.loc[daily.date.eq(previous_day) & daily.rq_code.str.startswith(new[:2])]
    values = part[['rq_code', 'open_interest', 'volume']].to_dict('records')
    leaders = {}
    for name in ('open_interest', 'volume'):
        valid = part.loc[pd.to_numeric(part[name], errors='coerce').notna()]
        leaders[name] = sorted(valid.loc[valid[name].eq(valid[name].max()), 'rq_code'].tolist()) if len(valid) else []
    matched = all(leaders[k] == [new] for k in leaders)
    return dict(date=day, previous_date=previous_day, previous_dominant=old, dominant=new,
        prior_day_contracts=values, leaders=leaders, prior_day_joint_leader_match=matched,
        publication_time_proven=False,
        reason='T−1量仓双领先对照；不替代rule=0' if matched else '量仓双领先对照不满足；这不是rule=0的否决条件')


def vendor_rule():
    import ast
    import importlib.util
    spec = importlib.util.find_spec('rqdatac')
    path = Path(spec.origin).parent/'services/future.py'
    if sha256_file(path) != VENDOR_RULE_SHA:
        raise ValueError('installed RQData rule contract differs')
    tree = ast.parse(path.read_text(encoding='utf-8'))
    doc = next(ast.get_docstring(n) for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == 'get_dominant')
    return dict(path=str(path), sha256=VENDOR_RULE_SHA, get_dominant_doc=doc,
        rule=0, rank=1, threshold='other prior-close OI strictly greater than 1.1 times incumbent',
        effective='next trading day', eligible='current and next calendar month; no repeated dominance')


def rule0_evidence(switch, information, seen):
    values = {r['rq_code']: r for r in switch['prior_day_contracts']}
    old, new, day = switch['previous_dominant'], switch['dominant'], switch['date']
    a, b = values.get(old, {}).get('open_interest'), values.get(new, {}).get('open_interest')
    valid = all(v is not None and pd.notna(v) and float(v) >= 0 and float(v).is_integer() for v in (a,b))
    next_month = str(pd.Period(day, freq='M') + 1)
    allowed = new in information and information[new]['last_trading_date'][:7] in (day[:7], next_month)
    exceeded = valid and 10*int(b) > 11*int(a)
    repeated = new in seen
    reproduced = bool(valid and exceeded and allowed and not repeated)
    reasons = []
    if not valid: reasons.append('prior_open_interest_missing_or_invalid')
    elif not exceeded: reasons.append('prior_OI_not_strictly_above_1p1_incumbent')
    if not allowed: reasons.append('outside_current_next_month')
    if repeated: reasons.append('already_dominant_in_observed_history')
    return dict(**switch, rule0_reproduced_from_tminus1=reproduced,
        prior_incumbent_open_interest=int(a) if valid else None,
        prior_new_open_interest=int(b) if valid else None, eligible_month=allowed,
        repeated_in_observed_scope=repeated, rule0_failure_reasons=reasons,
        actual_historical_publication_time_available=False)


def reconcile_rule0(value, information):
    result = []
    for switch in value['switches']:
        seen = {r['dominant'] for r in value['daily_records']
                if r['symbol'] == switch['symbol'] and r['date'] < switch['date']}
        result.append(rule0_evidence(switch, information, seen))
    return dict(switches=result, vendor_contract=vendor_rule(),
        status='reproduced_switches' if all(r['rule0_reproduced_from_tminus1'] for r in result) else 'stop_failed_symbols_at_m2',
        boundary='Initial dominant is the signed first-day seed; no independent listing-to-scope replay. Actual historical delivery times are not persisted.')


def price_at(frame, code, day, time_label, field):
    if frame.empty:
        return None
    f = frame.loc[frame.rq_code.eq(code) & pd.to_datetime(frame.timestamp).eq(pd.Timestamp(day + ' ' + time_label))]
    if len(f) > 1:
        raise ValueError('duplicate signed minute endpoint')
    if len(f) != 1 or pd.isna(f.iloc[0][field]) or float(f.iloc[0][field]) <= 0:
        return None
    return float(f.iloc[0][field])


def normalize_daily(frame):
    f = frame.copy()
    f['date'] = pd.to_datetime(f.date).dt.strftime('%Y-%m-%d')
    if f.duplicated(['date', 'rq_code']).any():
        raise ValueError('duplicate futures daily key')
    return f


def m2_l1(args, sources):
    full, extra = sources['full'], sources['futures']
    dominant, dates = full.json('dominant_contracts.json'), full.json('dates.json')
    information = extra.json('contract_information.json')
    # Reuse the immutable metadata verifier as well as manifest-bound JSON reads.
    if immutable_json(extra.root / 'contract_information.json') != information:
        raise ValueError('contract metadata differs')
    calendar = extra.json('identity.json')['dates']
    daily = normalize_daily(extra.frame('daily.parquet'))
    coverage = extra.frame('coverage.parquet')
    coverage['date'] = pd.to_datetime(coverage.date).dt.strftime('%Y-%m-%d')
    descriptor = SimpleNamespace(source=full.root, source_files=full.files, source_identity=full.identity)
    rows, switches = [], []
    for index, day in enumerate(dates):
        previous = max((d for d in calendar if d < day), default=None)
        main_rel, index_rel = f'futures/{day}.parquet', f'indices/{day}.parquet'
        main, _ = FuturesContracts.source_day(descriptor, day)
        if main_rel in full.files:
            full.record(main_rel)
        indices = full.frame(index_rel) if index_rel in full.files else pd.DataFrame()
        supplementary = {}
        for symbol, spot in SYMBOLS.items():
            dom = dominant[symbol][day]
            if index and dom != dominant[symbol][dates[index-1]]:
                switches.append(dict(symbol=symbol, **switch_evidence(day, previous, dominant[symbol][dates[index-1]], dom, daily)))
            selected, error = roll_selection(day, dom, information, calendar)
            frame = main
            if selected and selected not in set(main.rq_code):
                candidate = coverage.loc[coverage.date.eq(day) & coverage.rq_code.eq(selected)]
                if len(candidate) == 1:
                    relative = candidate.iloc[0].price_path
                    if relative not in supplementary:
                        supplementary[relative] = extra.frame(relative)
                    frame = supplementary[relative]
            prior = daily.loc[daily.date.eq(previous) & daily.rq_code.eq(selected)]
            current = daily.loc[daily.date.eq(day) & daily.rq_code.eq(selected)]
            future_close = price_at(frame, selected, day, '09:35', 'close') if selected else None
            future_open = price_at(frame, selected, day, '09:31', 'open') if selected else None
            daily_open = float(current.iloc[0]['open']) if len(current) == 1 and pd.notna(current.iloc[0]['open']) else None
            prior_close = float(prior.iloc[0].close) if len(prior) == 1 and pd.notna(prior.iloc[0].close) else None
            spot_close = price_at(indices, spot, day, '09:35', 'close')
            spot_open = price_at(indices, spot, day, '09:31', 'open')
            # Index daily bars are not part of either signed minute/futures root.
            # A last-minute close is deliberately not substituted for a daily close.
            missing = []
            for name, value in [('selection', selected), ('future_0935_close', future_close),
                    ('future_prior_close', prior_close), ('spot_0935_close', spot_close)]:
                if value is None:
                    reason = error if name == 'selection' else ('selection_unresolved' if selected is None and name.startswith('future_') else 'signed_source_key_or_positive_price_missing')
                    missing.append(dict(field=name, reason=reason))
            missing.extend([dict(field='spot_prior_close', reason='index_daily_not_in_signed_wenjie_sources'),
                            dict(field='spot_daily_open', reason='index_daily_not_in_signed_wenjie_sources')])
            rows.append(dict(date=day, year=day[:4], symbol=symbol, spot=spot, dominant=dom,
                selected=selected, selection_error=error, previous_date=previous,
                future_0935_close=future_close, future_prior_close=prior_close,
                spot_0935_close=spot_close, spot_prior_close=None,
                remaining_calendar_days=(pd.Timestamp(information[selected]['last_trading_date']) - pd.Timestamp(day)).days if selected else None,
                future_0931_open=future_open, future_daily_open=daily_open,
                future_open_equal=None if future_open is None or daily_open is None else future_open == daily_open,
                spot_0931_open=spot_open, spot_daily_open=None, spot_open_equal=None, missing=missing))
        if index % 20 == 0:
            print(json.dumps(dict(stage='m2_l1', date=day, completed_days=index+1)), flush=True)
    value = dict(dates=len(dates), daily_records=rows, switches=switches,
        l1_index_status='blocked_missing_index_daily')
    value['rule0'] = reconcile_rule0(value, information)
    return value


def checked_trades(frame, day, market):
    from snapshot.events import _to_exchange_local_naive
    if frame.empty:
        return frame.copy(), dict(cancellation_rows=0, identical_duplicate_rows=0)
    f = frame.copy()
    f['data_time'] = _to_exchange_local_naive(pd.to_datetime(f.data_time, format='ISO8601', errors='raise'))
    if not (f.data_time.ge(day+' 09:34:00') & f.data_time.le(day+' 09:35:00')).all():
        raise ValueError('trade event clock outside the inclusive approved window')
    for col in ('seq', 'channel_no', 'qty', 'bid_id', 'ask_id'):
        x = pd.to_numeric(f[col], errors='raise')
        if x.isna().any() or not np.equal(x, np.floor(x)).all():
            raise ValueError('trade integer identity differs')
        f[col] = x.astype('int64')
    cancel = (f.bid_id.eq(0) | f.ask_id.eq(0)) if market == 'szse' else pd.Series(False, index=f.index)
    cancelled = int(cancel.sum())
    f = f.loc[~cancel].copy()
    if f.price.le(0).any() or f.qty.le(0).any() or f.price.isna().any():
        raise ValueError('invalid actual trade price/quantity')
    duplicate = f.duplicated(['code', 'channel_no', 'seq'], keep=False)
    if duplicate.any() and (f.loc[duplicate].groupby(['code', 'channel_no', 'seq'])[list(set(TRADE_COLUMNS)-{'code','channel_no','seq'})].nunique(dropna=False).gt(1).any().any()):
        raise ValueError('conflicting native trade duplicate')
    count = len(f)
    f = f.drop_duplicates(['code', 'channel_no', 'seq']).sort_values(['data_time', 'channel_no', 'seq'], kind='stable')
    return f, dict(cancellation_rows=cancelled, identical_duplicate_rows=count-len(f))


def compare_stock(day, code, minute, trades, market):
    trades, cleaning = checked_trades(trades, day, market)
    inside = trades.loc[trades.data_time.lt(day+' 09:35:00')] if len(trades) else trades
    at_end = trades.loc[trades.data_time.eq(day+' 09:35:00')] if len(trades) else trades
    if len(minute) > 1:
        raise ValueError('duplicate 09:35 minute')
    valid_minute = len(minute) == 1 and pd.notna(minute.iloc[0].volume)
    volume = int(minute.iloc[0].volume) if valid_minute else None
    if valid_minute and (volume < 0 or volume != float(minute.iloc[0].volume)):
        raise ValueError('minute volume is not nonnegative integer shares')
    positive, present = volume is not None and volume > 0, bool(len(trades))
    category = ('both' if present else 'minute_only') if positive else ('trade_only' if present else 'neither')
    if not valid_minute:
        category = 'missing_minute'
    last = float(inside.iloc[-1].price) if len(inside) else None
    close = float(minute.iloc[0].close) if valid_minute and pd.notna(minute.iloc[0].close) else None
    strict_qty, cutoff_qty = int(inside.qty.sum()), int(at_end.qty.sum())
    return dict(date=day, code=code, category=category, minute_volume=volume, minute_close=close,
        strict_trade_rows=len(inside), strict_trade_qty=strict_qty, strict_last_price=last,
        cutoff_rows=len(at_end), cutoff_qty=cutoff_qty,
        close_equal=bool(close == last) if category == 'both' and last is not None else None,
        volume_equal=bool(volume == strict_qty) if category == 'both' else None,
        volume_equal_including_cutoff=bool(volume == strict_qty+cutoff_qty) if category == 'both' else None,
        **cleaning)


@contextmanager
def inclusive_trade_end(day):
    from snapshot import io
    original = io.build_select_sql
    def build(spec):
        if spec.table != 'trade' or spec.date != day or tuple(spec.columns) != TRADE_COLUMNS:
            raise ValueError('inclusive endpoint only authorized for batch4 trade projection')
        sql = original(spec)
        needle = f"data_time < '{day} 09:35:00'"
        if sql.count(needle) != 1:
            raise ValueError('inclusive endpoint predicate differs')
        return sql.replace(needle, f"data_time <= '{day} 09:35:00'")
    with patch.object(io, 'build_select_sql', build):
        yield


class QueryBudget:
    def __init__(self, path, limit=200):
        self.path, self.limit, self.lock = Path(path), limit, threading.Lock()
        self.attempts = json.loads(self.path.read_text()) if self.path.exists() else []

    def popen(self, *args, **kwargs):
        with self.lock:
            if len(self.attempts) >= self.limit:
                raise RuntimeError('V1 200-query limit reached; stop without another query')
            self.attempts.append(dict(number=len(self.attempts)+1, at=moment()))
            durable_json(self.path, self.attempts)
        return subprocess.Popen(*args, **kwargs)


def stock_minutes(day, sources):
    full, prior = sources['full'], sources['prior']
    index = full.json('coverage_index.json')
    row = next(r for r in index['files'] if Path(r['path']).stem == day)
    coverage = full.frame(row['path'])
    frames = []
    for (run, relative), group in coverage.loc[coverage.status.isin(['returned', 'prior'])].groupby(['run_id', 'path']):
        source = full if run == full.root.name else prior if run == prior.root.name else None
        if source is None:
            raise ValueError('unknown stock minute source')
        f = source.frame(relative, columns=['rq_code', 'timestamp', 'close', 'volume'])
        f = f.loc[pd.to_datetime(f.timestamp).eq(day+' 09:35:00') & f.rq_code.isin(group.rq_code)]
        frames.append(f)
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=['rq_code','timestamp','close','volume'])
    if result.duplicated(['rq_code', 'timestamp']).any():
        raise ValueError('duplicate joined signed stock minute')
    return coverage.rq_code.tolist(), result


def v1(args, sources):
    from snapshot.io import DataTimeInterval
    from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
    budget = QueryBudget(args.hot / 'query-attempts.json')
    old = args.root / 'v1.json'
    results = json.loads(old.read_text())['results'] if old.exists() else []
    completed = {(r['date'], r['market']) for r in results if r['status'] == 'completed_for_review'}
    results = [r for r in results if r['status'] == 'completed_for_review']
    for day in GATE_DAYS:
        rq_codes, minutes = stock_minutes(day, sources)
        for market in ('szse', 'sse'):
            if (day, market) in completed:
                continue
            codes = sorted(c[:6] for c in rq_codes if c.endswith('.XSHE' if market == 'szse' else '.XSHG'))
            plan = QueryPlan.for_research(day, codes, tables=('trade',),
                columns_by_table={'trade': TRADE_COLUMNS},
                data_time_intervals_by_table={'trade': (DataTimeInterval(day+' 09:34:00', day+' 09:35:00'),)})
            counts = dict(both=0, minute_only=0, trade_only=0, neither=0, missing_minute=0)
            summary = dict(price_equal=0, volume_equal=0, volume_equal_including_cutoff=0,
                cutoff_stock_days=0, cutoff_rows=0, cutoff_qty=0, cancellation_rows=0, identical_duplicate_rows=0)
            differences, cutoff = [], []
            start, attempts = time.perf_counter(), len(budget.attempts)
            telemetry = []
            bycode = {str(c)[:6]: f for c,f in minutes.groupby('rq_code')}
            try:
                with inclusive_trade_end(day):
                    for raw in iter_raw_day_by_code(plan, arrow_threads=1, popen_factory=budget.popen,
                            telemetry_sink=lambda t: telemetry.append(asdict(t))):
                        row = compare_stock(day, raw.code, bycode.get(raw.code, minutes.iloc[:0]), raw.trade, market)
                        counts[row['category']] += 1
                        for key in ('cancellation_rows','identical_duplicate_rows','cutoff_rows','cutoff_qty'):
                            summary[key] += row[key]
                        if row['category'] == 'both':
                            summary['price_equal'] += row['close_equal'] is True
                            summary['volume_equal'] += row['volume_equal'] is True
                            summary['volume_equal_including_cutoff'] += row['volume_equal_including_cutoff'] is True
                        if row['cutoff_rows']:
                            summary['cutoff_stock_days'] += 1
                            cutoff.append(row)
                        if row['category'] not in ('both','neither') or row['close_equal'] is not True or row['volume_equal'] is not True:
                            if row['category'] != 'neither':
                                differences.append(row)
                status = 'completed_for_review'
            except Exception as exc:
                status = 'stopped'
                results.append(dict(date=day, market=market, status=status, error=str(exc), counts=counts,
                    summary=summary, differences=differences, cutoff_details=cutoff, telemetry=telemetry,
                    attempted_queries=len(budget.attempts)-attempts, wall_seconds=time.perf_counter()-start))
                publish(args.root / 'v1.json', dict(results=results, query_attempts=budget.attempts, complete=False))
                return dict(results=results, query_attempts=budget.attempts, complete=False)
            results.append(dict(date=day, market=market, status=status, universe=len(codes), counts=counts,
                summary=summary, differences=differences, cutoff_details=cutoff, telemetry=telemetry,
                attempted_queries=len(budget.attempts)-attempts, wall_seconds=time.perf_counter()-start))
            publish(args.root / 'v1.json', dict(results=results, query_attempts=budget.attempts, complete=len(results)==10))
            print(json.dumps(dict(stage='v1', date=day, market=market, counts=counts, queries=len(budget.attempts))), flush=True)
    return dict(results=results, query_attempts=budget.attempts, complete=True)


def run(args):
    if (args.root / (args.stage+'-receipt.json')).exists():
        raise ValueError('completed check receipt already exists; preserve it without another run')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    started, wall, cpu = moment(), time.perf_counter(), time.process_time()
    proof = admission(args)
    args.hot.mkdir(parents=True, exist_ok=True)
    sources = {name: WenjieSource(name, args.hot/'reads') for name in ('full','prior','futures')}
    if args.stage == 'inventory':
        import ast
        import importlib.util
        spec = importlib.util.find_spec('rqdatac')
        vendor_file = Path(spec.origin).parent / 'futures.py' if spec else None
        vendor_doc = None
        if vendor_file and vendor_file.exists():
            tree = ast.parse(vendor_file.read_text(encoding='utf-8'))
            vendor_doc = next((ast.get_docstring(n) for n in ast.walk(tree)
                               if isinstance(n, ast.FunctionDef) and n.name == 'get_dominant'), None)
        value = dict(sources={k: v.identity for k,v in sources.items()},
            dominant_sample=str(sources['full'].json('dominant_contracts.json'))[:800],
            dates_sample=sources['full'].json('dates.json')[:3],
            future_identity=sources['futures'].json('identity.json'),
            file_samples={k: list(v.files)[:10] for k,v in sources.items()}, vendor_rule0_doc=vendor_doc)
    elif args.stage == 'm2l1':
        value = m2_l1(args, sources)
    elif args.stage == 'm2rule0':
        publication = ObjectPublication.for_path(args.root)
        old, digest = publication.read_json(args.root/'m2l1-receipt.json', with_sha256=True)
        value = reconcile_rule0(old['result'], sources['futures'].json('contract_information.json'))
        value['input_receipt'] = dict(path=str(args.root/'m2l1-receipt.json'), sha256=digest,
            note='Reuse the existing signed input comparison; no minute reread or new query')
    else:
        value = v1(args, sources)
    result = dict(stage=args.stage, account='wenjie', revision=args.revision, start=started, end=moment(),
        wall_seconds=time.perf_counter()-wall, cpu_seconds=time.process_time()-cpu, admission=proof,
        sources={k: dict(identity=v.identity, consumed=list(v.used.values())) for k,v in sources.items()}, result=value,
        raw_rows_persisted=False, new_rq_downloads=0, factor_columns_computed=0)
    publish(args.root / (args.stage+'-receipt.json'), result)
    print(json.dumps(dict(stage=args.stage, status='recorded', wall_seconds=result['wall_seconds'])), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['inventory','m2l1','m2rule0','v1'])
    parser.add_argument('--revision', required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--hot', type=Path, required=True)
    run(parser.parse_args())


if __name__ == '__main__':
    main()
