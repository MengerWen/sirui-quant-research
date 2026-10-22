"""Compare committed calibration statistics across declared replay versions."""
from pathlib import Path
import hashlib
import json
import struct

import _bootstrap  # noqa: F401
import numpy as np
import pandas as pd

from compare_open5m_kernel_calibration_exact import NON_BUSINESS_SUMMARY_COLUMNS, RECEIPT_IDENTITY_FIELDS
from snapshot.replay.options import ReplayOptions


def canonical_statistics_sha256(frame):
    ordered = frame.sort_values(['date', 'code']).reset_index(drop=True)
    digest = hashlib.sha256()
    for name in ordered:
        column = ordered[name]
        digest.update(json.dumps([name, str(column.dtype)], ensure_ascii=False).encode()+b'\0')
        if column.dtype.kind in 'biuf':
            digest.update(np.ascontiguousarray(column.to_numpy()).tobytes())
        else:
            for value in column:
                raw = str(value).encode('utf-8')
                digest.update(struct.pack('<Q', len(raw))+raw)
    return digest.hexdigest()


def comparable_lineage(lineage):
    result = dict(lineage)
    for key in ('scientific_code_sha256', 'worker_lineage_sha256'):
        result.pop(key, None)
    for key in ('cutoff_truncated_blocks', 'cutoff_unpublished_quantity', 'data_source_gap_stock_days'):
        if int(result.pop(key, 0)) != 0:
            raise ValueError('compatibility date contains truncation or a source gap')
    result.pop('cutoff_truncation_contract', None)
    for name in ('replay_options', 'resolved_replay_options'):
        source = result[name]
        options = ReplayOptions(source['version'], source['post_event_hold']).resolve(is_sse=False)
        normalized = options.metadata()
        normalized.pop('version')
        normalized.pop('cutoff_truncation_contract', None)
        result[name] = normalized
    return result


def compare_compatibility_date(baseline_root, current_root, day):
    from run_open5m_kernel_calibration_szse_history import sha256_file, read_committed_json, read_committed_parquet
    relative = Path('completed_dates')/f'date={day}.json'
    before = read_committed_json(Path(baseline_root)/relative)
    after = read_committed_json(Path(current_root)/relative)
    for name in (*RECEIPT_IDENTITY_FIELDS, 'candidate_fingerprint_manifest_sha256'):
        if before[name] != after[name]:
            raise AssertionError(f'compatibility receipt differs: {day}/{name}')
    components = {}
    frames = []
    for receipt in (before, after):
        for name in ('summary', 'date_median'):
            if sha256_file(Path(receipt[name+'_path'])) != receipt[name+'_sha256']:
                raise ValueError(f'corrupt compatibility component: {day}/{name}')
        frame = read_committed_parquet(receipt['summary_path'], expected_sha256=receipt['summary_sha256']).sort_values(['date', 'code']).reset_index(drop=True)
        columns = [name for name in frame if (name not in NON_BUSINESS_SUMMARY_COLUMNS
            or name == 'input_identity') and name != 'fragment_archive_member']
        if len(columns) != 30:
            raise ValueError('compatibility requires all 30 stock-day statistics and input fields')
        frames.append(frame[columns])
        fingerprint = frame[['date', 'code', 'fragment_logical_fingerprint', 'fragment_logical_fingerprint_kind']]
        components['source' if receipt is before else 'target'] = dict(
            statistics_sha256=canonical_statistics_sha256(frame[columns]),
            date_median_sha256=receipt['date_median_sha256'], raw_summary_sha256=receipt['summary_sha256'],
            candidate_fingerprints_sha256=canonical_statistics_sha256(fingerprint))
    pd.testing.assert_frame_equal(*frames, check_exact=True)
    for name in ('statistics_sha256', 'date_median_sha256', 'candidate_fingerprints_sha256'):
        if components['source'][name] != components['target'][name]:
            raise AssertionError(f'compatibility statistics differ: {day}/{name}')
    if comparable_lineage(before['calibration_lineage']) != comparable_lineage(after['calibration_lineage']):
        raise AssertionError(f'compatibility lineage differs beyond scientific identities: {day}')
    return dict(date=day, status='exact', stock_day_count=before['stock_day_count'],
        source_universe_sha256=before['source_universe_sha256'], candidate_edge_count=before['candidate_edge_count'],
        candidate_fingerprint_manifest_sha256=before['candidate_fingerprint_manifest_sha256'],
        statistics_columns=list(frames[0]), components=components,
        source_scientific_code_sha256=before['calibration_lineage']['scientific_code_sha256'],
        target_scientific_code_sha256=after['calibration_lineage']['scientific_code_sha256'],
        lineage_identity_derivatives=['worker_lineage_sha256'])
