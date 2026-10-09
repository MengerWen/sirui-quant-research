"""Reuse hash-bound quote validation for an explicitly checked stock subset."""
from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pandas as pd

from .paths import formal_panel_shard_path, formal_panel_telemetry_path


def _payload_hash(payload):
    return hashlib.sha256(json.dumps({k:v for k,v in payload.items() if k != 'validation_hash'},
        ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def load_cached_quote_tick_validations(universe, dates, *, root, window_token):
    """Counters retain source scope; membership and hashes certify the subset."""
    result = {}
    for day in dates:
        manifest = formal_panel_telemetry_path(root, day, window_token=window_token)
        if not manifest.is_file():
            manifest = manifest.with_suffix(manifest.suffix+'.gz')
        raw = manifest.read_bytes()
        document = json.loads(gzip.decompress(raw) if manifest.suffix == '.gz' else raw)
        source = document['quote_tick_daily_validation']
        if (source.get('status') != 'passed' or source.get('failures') or source.get('target_date') != day
                or source.get('validation_hash') != _payload_hash(source)):
            raise ValueError(f'cached quote validation failed its hash/date/status contract: {day}')
        shard = formal_panel_shard_path(root, day, window_token=window_token)
        panel_sha256 = hashlib.sha256(shard.read_bytes()).hexdigest()
        if document.get('panel_parquet_sha256') != panel_sha256:
            raise ValueError('cached quote source panel hash differs from its manifest')
        frame = pd.read_parquet(shard, columns=['date', 'code'])
        if not frame.date.astype(str).eq(day).all() or frame.code.duplicated().any():
            raise ValueError('cached quote source panel has invalid stock-day identities')
        covered = set(frame.code.astype(str))
        if (len(covered) != source['expected_stock_count']
                or covered != set(document.get('expected_codes', ()))):
            raise ValueError('cached quote validation count differs from source panel membership')
        selected = universe.loc[universe.date.astype(str).eq(day)]
        codes = sorted(selected.code.astype(str).unique())
        if not codes or set(codes).difference(covered):
            raise ValueError(f'cached quote validation does not cover requested stocks: {codes}')
        payload = dict(source)
        payload.update(expected_stock_count=len(codes), validation_scope='inherited_stock_subset',
            source_evidence={**source.get('source_evidence', {}),
                'cached_source_manifest':str(manifest),
                'cached_source_manifest_sha256':hashlib.sha256(raw).hexdigest(),
                'cached_source_panel_sha256':panel_sha256,
                'source_validation_hash':source['validation_hash'],
                'source_expected_stock_count':source['expected_stock_count'],
                'selected_codes':codes, 'counters_scope':'source_full_universe'})
        payload['validation_hash'] = _payload_hash(payload)
        result[day] = payload
    return result
