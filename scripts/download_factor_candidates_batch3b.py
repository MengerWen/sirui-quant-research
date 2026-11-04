"""Download bounded ETF inputs with immutable parts and one shared RQData request log."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import fetch_factor_candidates_batch3b as probe
from algobench.anchors.rqdata_fetch import _atomic_write_parquet, normalize_price_bars, MINUTE_FIELDS
from algobench.anchors.rqdata_minute_dataset import canonical_hash
from algobench.durable_control import durable_json
from algobench.read_cache import sha256_file, release_read_cache

METADATA_SHA = '0626201218ede8af676cf008d92cbef27d42222a17ff3eb62e9c198d91e3f0ae'


def read_metadata(path):
    from prepare_factor_candidates_batch3b import RAW_MANIFEST_SHA, CALENDAR_SHA
    if sha256_file(path) != METADATA_SHA:
        raise ValueError('signed PIT/calendar metadata content differs')
    value = json.loads(path.read_text(encoding='utf-8'))
    release_read_cache(path)
    if (not value['complete'] or value['source_manifest_sha256'] != RAW_MANIFEST_SHA
            or value['calendar_sha256'] != CALENDAR_SHA or len(value['month_ends']) != 39):
        raise ValueError('signed metadata identity differs')
    return value


def frozen_mapping():
    """Approved product/index pairs; current instrument metadata is a separate gate."""
    return {c + ('.XSHE' if c.startswith('15') else '.XSHG'): i
            for c, i in zip(probe.prior.ETF_CODES, probe.prior.INDICES, strict=True)}


def checked_mapping(ledger):
    result = next((r for r in ledger.value['results'] if r['request']['api'] == 'instruments'), None)
    if result is None or result['status'] != 'sampled':
        raise ValueError('current ETF mapping probe has not succeeded')
    actual = {r.get('order_book_id'): r.get('underlying_order_book_id') for r in result['instruments']}
    expected = frozen_mapping()
    if len(result['instruments']) != len(expected) or actual != expected:
        raise ValueError('current mapping differs or is incomplete; retain actual probe for review')
    return expected


class Downloads:
    def __init__(self, root, revision):
        self.root, self.path = Path(root), Path(root)/'downloads.json'
        self.revision = revision
        if self.path.exists():
            self.value = json.loads(self.path.read_text(encoding='utf-8'))
            release_read_cache(self.path)
            if self.value['contract'] != 'round14-batch3b-etf-inputs-v1':
                raise ValueError('download contract differs')
        else:
            self.value = dict(contract='round14-batch3b-etf-inputs-v1', attempts=[], parts=[], stages={})
        self.check_budget()

    def check_budget(self):
        parts = self.value['parts']
        if sum(p['bytes'] for p in parts if p['stage'] in ('weights', 'etf_minutes')) > 320 << 20:
            raise ValueError('ETF inputs exceed the approved 320MiB envelope')
        if sum(p['bytes'] for p in parts if p['stage'] == 'announcements') > 2 << 30:
            raise ValueError('announcement inputs exceed the approved 2GiB envelope')
        if sum(p['bytes'] for p in parts) > (5 << 29):
            raise ValueError('batch3b source inputs exceed the approved 2.5GiB envelope')

    def save(self):
        durable_json(self.path, self.value)
        release_read_cache(self.path)

    def existing(self, key):
        part = next((p for p in self.value['parts'] if p['request_key'] == key), None)
        if part is not None:
            if sha256_file(self.root/part['path']) != part['sha256']:
                raise ValueError('signed downloaded part changed')
            return part
        if any(a['request_key'] == key for a in self.value['attempts']):
            raise ValueError('dispatched request has no signed part; retain evidence without automatic replay')
        return None

    def store(self, frame, key, parameters, stage, *, reused_probe=False):
        import pandas as pd
        from run_rqdata_minute_full_history import release_day_memory
        target = self.root/stage/(key+'.parquet')
        if target.exists():
            raise ValueError('unregistered part already exists')
        target.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_parquet(frame, target, compression='zstd')
        pd.testing.assert_frame_equal(frame, pd.read_parquet(target))
        release_read_cache(target)
        part = dict(path=target.relative_to(self.root).as_posix(), sha256=sha256_file(target),
            bytes=target.stat().st_size, rows=len(frame), request_key=key, parameters=parameters,
            stage=stage, reused_probe=reused_probe, revision=self.revision,
            completed_at=probe.prior.moment().isoformat())
        self.value['parts'].append(part)
        self.save()
        release_day_memory([target])
        self.check_budget()
        return part

    def request(self, requests, method, parameters, function, normalize, stage, estimated_rows, admit):
        key = canonical_hash(dict(method=method, parameters=parameters))
        if self.existing(key) is not None:
            return
        if (self.root/stage/(key+'.parquet')).exists():
            raise ValueError('unregistered part prevents another API request')

        def dispatch():
            admit()
            self.value['attempts'].append(dict(request_key=key, method=method, parameters=parameters,
                revision=self.revision, at=probe.prior.moment().isoformat()))
            self.save()
            return function()

        response = requests.request(method, dispatch, parameters=parameters, estimated_rows=estimated_rows)
        self.store(normalize(response), key, parameters, stage)


def weight_frame(response, etf, index, day):
    import numpy as np
    import pandas as pd
    s = pd.Series(dtype=float) if response is None else pd.Series(response, dtype=float)
    if (s.empty or s.index.has_duplicates or s.isna().any() or not np.isfinite(s).all()
            or s.lt(0).any() or s.sum() <= 0):
        raise ValueError('index weights are empty, duplicated, or invalid')
    if not s.index.astype(str).str.fullmatch(r'(?:[03]\d{5}\.XSHE|6\d{5}\.XSHG)').all():
        raise ValueError('index member identity exceeds the approved mainland equity universe')
    return pd.DataFrame(dict(etf=etf[:6], index=index, date=day,
                             code=s.index.astype(str).str[:6], weight=s.to_numpy())).reset_index(drop=True)


def download_weights(requests, ledger, metadata, downloads, admit):
    mapping = frozen_mapping()
    for etf, index in mapping.items():
        for day in metadata['month_ends']:
            parameters = dict(index=index, date=day)
            key = canonical_hash(dict(method='index_weights', parameters=parameters))
            if downloads.existing(key) is not None:
                continue
            if day == '2023-06-30':
                row = next((r for r in ledger.value['results'] if r['request'] == dict(api='index_weights', **parameters)), None)
                if row is None or row['status'] != 'sampled':
                    raise ValueError('June 2023 signed probe is missing; no duplicate request')
                if row['rows'] != row['valid_weights'] or row['rows'] != row['unique_components']:
                    raise ValueError('June 2023 probe weights contain invalid or duplicated members')
                downloads.store(weight_frame(row['payload'], etf, index, day), key, parameters, 'weights', reused_probe=True)
            else:
                downloads.request(requests, 'index_weights', parameters,
                    lambda index=index, day=day: requests.client.index_weights(index, day),
                    lambda value, etf=etf, index=index, day=day: weight_frame(value, etf, index, day),
                    'weights', 1000, admit)
    total = len(mapping)*len(metadata['month_ends'])
    reused = len(mapping)*int('2023-06-30' in metadata['month_ends'])
    downloads.value['stages']['weights'] = dict(complete=True, unique_requests=total,
        reused_probe_parts=reused, new_requests=total-reused, association='approved pairs; current mapping checked separately')
    downloads.save()


def download_minutes(requests, ledger, metadata, downloads, admit):
    codes = list(frozen_mapping())
    days = [d for d in metadata['public_calendar'] if '2023-12-01' <= d <= '2026-10-30']
    for month in sorted({d[:7] for d in days}):
        batch = [d for d in days if d.startswith(month)]
        start, end = batch[0], batch[-1]
        parameters = dict(codes=codes, start=start, end=end, frequency='1m', fields=list(MINUTE_FIELDS),
                          adjust_type='none', skip_suspended=True)

        def normalize(value):
            bars = normalize_price_bars(value, frequency='1m')
            if (bars.empty or not bars.rq_code.isin(codes).all() or not bars.date.isin(batch).all()
                    or set(bars.rq_code) != set(codes)):
                raise ValueError('ETF minute response is empty, incomplete, or exceeds requested identities')
            return bars

        downloads.request(requests, 'get_price', parameters,
            lambda: requests.client.get_price(codes, start, end, frequency='1m', fields=list(MINUTE_FIELDS),
                                               adjust_type='none', skip_suspended=True),
            normalize, 'etf_minutes', len(batch)*len(codes)*240, admit)
    downloads.value['stages']['etf_minutes'] = dict(complete=True, first=days[0], last=days[-1], codes=codes)
    downloads.save()


def download_prefix_minutes(requests, downloads, admit):
    from prepare_factor_candidates_batch3b_prefix_sample import validate_sample, FIELDS
    codes, day = ['510300.XSHG'], '2026-07-03'
    parameters = dict(codes=codes, start=day, end=day, frequency='1m', fields=list(MINUTE_FIELDS),
                      adjust_type='none', skip_suspended=True)

    def normalize(value):
        bars = normalize_price_bars(value, frequency='1m')
        validate_sample(bars[FIELDS])
        return bars

    downloads.request(requests, 'get_price', parameters,
        lambda: requests.client.get_price(codes, day, day, frequency='1m', fields=list(MINUTE_FIELDS),
                                         adjust_type='none', skip_suspended=True),
        normalize, 'etf_minutes', 240, admit)
    probe.control_budget(downloads.root)
    downloads.value['stages']['prefix_minutes'] = dict(complete=True, date=day, codes=codes,
        purpose='one-day F3 verification; full ETF minute stage remains incomplete')
    downloads.save()


def run(args):
    def collect(requests, ledger, budget):
        metadata = read_metadata(args.metadata)
        downloads = Downloads(args.root, args.revision)
        if args.stage == 'prefix_minutes':
            download_prefix_minutes(requests, downloads, lambda: probe.prior.admit(args.account, args.revision))
            return
        operation = download_weights if args.stage == 'weights' else download_minutes
        operation(requests, ledger, metadata, downloads,
                  lambda: probe.prior.admit(args.account, args.revision))
        downloads.value['last_network'] = budget.snapshot()
        downloads.save()
    probe.with_client(args, collect)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage', choices=['weights', 'etf_minutes', 'prefix_minutes'])
    p.add_argument('--account', choices=['wenjie', 'wangly'], required=True)
    p.add_argument('--revision', required=True)
    p.add_argument('--confirmed-at', required=True)
    p.add_argument('--server-clock-lead-seconds', type=float, required=True)
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--metadata', type=Path, required=True)
    try:
        run(p.parse_args())
    except probe.QuotaWait:
        print(json.dumps(dict(status='waiting_daily_quota')))
        sys.exit(75)
