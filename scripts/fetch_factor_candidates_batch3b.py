"""Quota-accounted RQData inputs for the approved round14 batch 3b contract."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout, redirect_stderr
import importlib.metadata
import io
import json
from pathlib import Path
import sys

import check_factor_candidates_batch3b as prior

from algobench.anchors.rqdata_minute_dataset import RQDataRequests, QuotaWait, canonical_hash
from algobench.anchors.rqdata_network import SocketBudget, assert_download_window, load_paced_client, session_rate_applies
from algobench.read_cache import set_read_cache_policy, release_read_cache
from sirui_trading_window import is_trading_day

PROBE_DAYS = ('2026-04-30', '2026-04-30', '2024-01-02', '2023-08-31', '2026-10-30')
STOCKS = ('000001.XSHE', '600000.XSHG', '300750.XSHE', '688981.XSHG')
LIMITS = {'etf_probe': 11, 'announcement_probe': 5}
DAILY_BYTES_LIMIT = 10 << 30
CONTROL_NAME = 'fc-round14-batch3b-20261104-01a1a09c'


def control_budget(root):
    """Bound small verification evidence independently from bulk S3 admission."""
    control = Path('/home/wangly/.local/state/sirui')/CONTROL_NAME
    if not root.is_relative_to(control):
        return
    total = sum(p.stat().st_size for p in control.rglob('*') if p.is_file())
    if total > 4 << 20:
        raise ValueError('batch3b control evidence exceeds its 4MiB envelope')


class AdmissionWait(RuntimeError):
    """Global admission changed before a business request was dispatched."""


def require_mutable_root(root):
    from result_transfer_contract import RESERVED_ROOT_NAMES
    if any((root/name).exists() for name in RESERVED_ROOT_NAMES):
        raise ValueError('published or imported input roots are immutable')


class AuthorizedQuotaClient:
    """Expose the tighter provider/user limit while retaining the provider's raw limit."""
    def __init__(self, client):
        from types import SimpleNamespace
        self.client = client
        self.user = SimpleNamespace(get_quota=self.quota)

    def __getattr__(self, name):
        return getattr(self.client, name)

    def quota(self):
        value = dict(self.client.user.get_quota())
        value['provider_bytes_limit'] = value['bytes_limit']
        value['authorized_daily_limit_bytes'] = DAILY_BYTES_LIMIT
        value['bytes_limit'] = min(int(value['bytes_limit']), DAILY_BYTES_LIMIT)
        return value


def download_budget(server_clock_lead_seconds):
    """Protect both ends of the observed server-to-reference clock interval."""
    from datetime import timedelta
    import math
    if not math.isfinite(server_clock_lead_seconds) or not 0 <= server_clock_lead_seconds <= 300:
        raise ValueError('fresh bounded nonnegative server clock lead required')

    def moments():
        actual = prior.moment()
        return actual, actual-timedelta(seconds=server_clock_lead_seconds)

    def window():
        for moment in moments():
            assert_download_window(moment, is_trading_day=is_trading_day)

    return SocketBudget(window=window, throttle=lambda: any(
        session_rate_applies(moment, is_trading_day=is_trading_day) for moment in moments()))


def instrument_fields(value):
    """Read only the SDK response dictionary; instrument properties can issue RPCs."""
    from datetime import date, datetime
    import math
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): instrument_fields(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [instrument_fields(v) for v in value]
    return dict(python_type=type(value).__name__)


class ProbeLedger(prior.CallLedger):
    """Retain dispatched attempts across quota waits and verified code revisions."""
    def __init__(self, path, revision, account='wenjie'):
        path = Path(path)
        if path.exists():
            self.path = path
            self.value = json.loads(path.read_text(encoding='utf-8'))
            release_read_cache(path)
            if self.value['limits'] != LIMITS or self.value['identity']['contract'] != 'round14-batch3b-probe-v1':
                raise ValueError('probe ledger contract differs')
            if self.value['identity']['account'] != account:
                raise ValueError('probe ledger account differs')
        else:
            super().__init__(path, dict(account=account, contract='round14-batch3b-probe-v1'), LIMITS)
        self.revision = revision
        revisions = self.value.setdefault('execution_revisions', [])
        if revision not in revisions:
            revisions.append(revision)
        self.save()

    def completed(self, key):
        return next((r for r in self.value['results'] if r['request_key'] == key), None)

    def save(self):
        super().save()
        release_read_cache(self.path)
        control_budget(self.path.parent)


def collect_probe(requests, ledger, *, admit=lambda: None, persist_announcement=lambda value, ordinal, day: {}):
    import numpy as np
    import pandas as pd

    def call(category, api, parameters, function, summarize, *, ordinal=0, estimated_rows=10000):
        request = dict(api=api, **parameters)
        key = canonical_hash(dict(request=request, ordinal=ordinal))
        cached = ledger.completed(key)
        if cached is not None:
            return cached

        def dispatch():
            try:
                admit()
            except ValueError as exc:
                raise AdmissionWait('request admission changed before dispatch') from exc
            ledger.reserve(category, dict(request, revision=ledger.revision, ordinal=ordinal))
            return function()

        try:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                value = requests.request(api, dispatch, parameters=parameters, estimated_rows=estimated_rows)
            row = dict(request_key=key, category=category, request=request, status='sampled', **summarize(value))
        except QuotaWait:
            ledger.value['status'] = 'waiting_quota'
            ledger.save()
            raise
        except AdmissionWait:
            ledger.value['status'] = 'waiting_admission'
            ledger.save()
            raise
        except Exception as exc:
            row = dict(request_key=key, category=category, request=request, status='request_failed',
                       error_type=type(exc).__name__)
        ledger.value['results'].append(row)
        ledger.save()
        return row

    codes = [c + ('.XSHE' if c.startswith('15') else '.XSHG') for c in prior.ETF_CODES]
    fields = ('order_book_id', 'symbol', 'listed_date', 'underlying_order_book_id',
              'underlying_symbol', 'fund_type', 'exchange', 'benchmark', 'tracking_index')

    def instruments(value):
        if value is None:
            return dict(instruments=[], returned_count=0)
        rows = []
        for item in value:
            source = vars(item)
            returned = instrument_fields(source)
            row = {name: str(returned[name]) for name in fields
                   if isinstance(returned.get(name), (str, bool, int, float))}
            row['returned_fields'] = returned
            rows.append(row)
        return dict(instruments=rows, returned_count=len(rows))

    call('etf_probe', 'instruments', dict(codes=codes), lambda: requests.client.instruments(codes),
         instruments, estimated_rows=10)

    def weights(value):
        values = pd.Series(dtype=float) if value is None else pd.Series(value, dtype=float)
        usable = values.notna() & np.isfinite(values) & values.ge(0)
        return dict(rows=len(values), non_null=int(values.notna().sum()), valid_weights=int(usable.sum()),
            unique_components=values.index.nunique(),
            weight_sum=float(values.sum()) if usable.all() else None,
            payload={str(k): float(x) if np.isfinite(x) else None for k, x in values.items()})

    for index in prior.INDICES:
        call('etf_probe', 'index_weights', dict(index=index, date='2023-06-30'),
             lambda index=index: requests.client.index_weights(index, '2023-06-30'), weights, estimated_rows=1000)
    for ordinal, day in enumerate(PROBE_DAYS):
        call('announcement_probe', 'get_announcement', dict(codes=list(STOCKS), date=day),
             lambda day=day: requests.client.get_announcement(list(STOCKS), start_date=day, end_date=day),
             lambda value: dict(summary=prior.announcement_summary(value),
                 **persist_announcement(value, ordinal, day)), ordinal=ordinal, estimated_rows=1000)
    ledger.value['status'] = 'completed_samples_only'
    ledger.save()


def with_client(args, collect):
    from datetime import datetime
    from fetch_factor_candidates_references import active_rqdata_peers
    import pyarrow as pa
    prior.admit(args.account, args.revision)
    group = Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    memory = (Path('/sys/fs/cgroup')/group.lstrip('/')/'memory.max').read_text().strip()
    if memory == 'max' or int(memory) > 8 << 30:
        raise ValueError('batch3b downloader requires an at-most-8GiB memory guard')
    confirmed = datetime.fromisoformat(args.confirmed_at)
    if confirmed.tzinfo is None or confirmed > prior.moment():
        raise ValueError('user-transmitted controller availability confirmation required')
    allowed = Path('/home')/args.account/'hdd-store/scratch/sirui/factor-candidates/round14-batch3b'
    bounded = (args.account == 'wangly' and args.root == Path('/home/wangly/.local/state/sirui')/CONTROL_NAME/'rq-probes'
               and getattr(args, 'stage', 'probe') in ('probe', 'prefix_minutes'))
    if not bounded and (not args.root.is_absolute() or not args.root.is_relative_to(allowed) or args.root == allowed):
        raise ValueError('batch3b results must use the execution account task scratch root')
    control_budget(args.root)
    require_mutable_root(args.root)
    if active_rqdata_peers():
        raise ValueError('another RQData downloader is active')
    set_read_cache_policy(drop_cache=True)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    args.root.mkdir(parents=True, exist_ok=True)
    ledger = ProbeLedger(args.root/'probe.json', args.revision, args.account)
    started_at = prior.moment().isoformat()
    budget = download_budget(args.server_clock_lead_seconds)
    ledger.value['server_clock_lead_seconds'] = args.server_clock_lead_seconds
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            client = load_paced_client(budget)
        requests = RQDataRequests(args.root/'requests', client=AuthorizedQuotaClient(client), revision=args.revision,
            window_check=budget.window, adaptive_quota_estimates=False)
        ledger.value.update(client_version=importlib.metadata.version('rqdatac'),
                            controller_confirmation=args.confirmed_at)
        collect(requests, ledger, budget)
    finally:
        completed_at = prior.moment().isoformat()
        snapshot = budget.snapshot()
        ledger.value.setdefault('network_sessions', []).append(dict(started_at=started_at,
            completed_at=completed_at, revision=args.revision, stage=getattr(args, 'stage', 'probe'),
            network=snapshot, server_clock_lead_seconds=args.server_clock_lead_seconds))
        ledger.value.update(last_completed_at=completed_at, network=snapshot)
        ledger.save()


def save_announcement_sample(root, value, ordinal, day):
    """Keep returned fields and native index identities for the five authorized samples."""
    from algobench.read_cache import sha256_file
    path = root/'announcement_probes'/f'{ordinal:02d}-{day}.json'
    if path.exists():
        raise ValueError('unregistered announcement sample already exists')
    body = None if value is None else dict(
        frame_split=json.loads(value.to_json(orient='split', date_format='iso', date_unit='ns', default_handler=str)),
        dtypes={str(c): str(value[c].dtype) for c in value}, index_names=list(value.index.names))
    prior.write(path, dict(date=day, ordinal=ordinal, response=body))
    release_read_cache(path)
    return dict(response_file=dict(path=path.relative_to(root).as_posix(),
                                  bytes=path.stat().st_size, sha256=sha256_file(path)))


def run(args):
    with_client(args, lambda requests, ledger, budget:
                collect_probe(requests, ledger, admit=lambda: prior.admit(args.account, args.revision),
                    persist_announcement=lambda value, ordinal, day:
                        save_announcement_sample(args.root, value, ordinal, day)))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--account', choices=['wenjie', 'wangly'], required=True)
    p.add_argument('--revision', required=True)
    p.add_argument('--confirmed-at', required=True)
    p.add_argument('--server-clock-lead-seconds', type=float, required=True)
    p.add_argument('--root', type=Path, required=True)
    try:
        run(p.parse_args())
    except QuotaWait:
        print(json.dumps(dict(status='waiting_daily_quota')))
        return 75
    except AdmissionWait:
        print(json.dumps(dict(status='waiting_admission')))
        return 76
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
