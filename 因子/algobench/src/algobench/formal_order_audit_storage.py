"""Persist complete scientific checks with an explicit order-detail storage policy."""
from __future__ import annotations

import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq

from .formal_derived_fragments import (
    RAW_BANK_AUDIT_SCHEMAS, ORDER_AUDIT_SUMMARY_KIND, ORDER_AUDIT_SUMMARY_SCHEMA,
    write_derived_fragment, write_raw_bank_audit_fragments,
)
from .formal_model328_manifest import content_hash


ORDER_AUDIT_STORAGE_MODES = ('full', 'summary', 'both')
ORDER_AUDIT_SAMPLE_DATES = ('2024-03-20', '2026-03-19', '2026-06-15')
SUMMARY_COMPLETION_NAME = 'ORDER_AUDIT_SUMMARY_COMPLETE.json'


def resolve_order_audit_storage(policy, day):
    if policy == 'full':
        return 'full'
    if policy != 'memory_summary':
        raise ValueError('order audit policy must be full or memory_summary')
    return 'both' if str(day) in ORDER_AUDIT_SAMPLE_DATES else 'summary'


def required_order_audit_kinds(mode):
    if mode not in ORDER_AUDIT_STORAGE_MODES:
        raise ValueError('unsupported order audit storage mode')
    return ((ORDER_AUDIT_SUMMARY_KIND,) if mode == 'summary' else
            (*RAW_BANK_AUDIT_SCHEMAS, ORDER_AUDIT_SUMMARY_KIND) if mode == 'both' else
            tuple(RAW_BANK_AUDIT_SCHEMAS))


def write_stock_order_audits(scratch_root, *, run_id, date, code, tables, stock, mode, metadata):
    """Check every owned detail row before retaining summaries or sample details."""
    required_order_audit_kinds(mode)
    if mode == 'full':
        return write_raw_bank_audit_fragments(scratch_root, run_id=run_id, date=date, code=code,
            tables=tables, metadata=metadata)
    from .formal_raw_bank_diagnostics import verify_in_memory_order_audits
    from .formal_derived_fragments import prepare_raw_bank_audit
    status = metadata.get('input_status', 'available')
    if status == 'available':
        prepared, verification = verify_in_memory_order_audits(tables, stock, date=date, code=code,
            window_token=metadata['factor_window_token'])
    else:
        if status not in ('no_evidence', 'registered_source_gap') or tables:
            raise ValueError('empty order audit summary requires an explicit unavailable input')
        prepared = {kind: prepare_raw_bank_audit(kind,
            pa.Table.from_pylist([], schema=schema).to_pandas(), date=date, code=code)[0]
            for kind, schema in RAW_BANK_AUDIT_SCHEMAS.items()}
        verification = dict(schema_version='formal-order-audit-memory-verification-v1',
            date=str(date), code=str(code).zfill(6), factor_window_token=metadata['factor_window_token'],
            row_counts={kind: 0 for kind in prepared}, tables={kind: dict(row_count=0,
                logical_fingerprint=value.logical_fingerprint, passed=True, anomaly_count=0)
                for kind, value in prepared.items()}, evidence_sha256=None, passed=True)
    summary = {key: value for key, value in verification.items() if key != 'content_sha256'}
    summary['input_status'] = status
    if status == 'registered_source_gap':
        summary['registered_source_gap'] = metadata['registered_source_gap']
    summary['content_sha256'] = content_hash(summary)
    payload = json.dumps(summary, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    table = pa.Table.from_pylist([dict(date=str(date), code=str(code).zfill(6), verification_json=payload)],
        schema=ORDER_AUDIT_SUMMARY_SCHEMA)
    fragment = write_derived_fragment(scratch_root, run_id=run_id, kind=ORDER_AUDIT_SUMMARY_KIND,
        date=date, code=code, table=table, schema_version='order_audit_summary_v1',
        logical_fingerprint=summary['content_sha256'],
        metadata={**metadata, 'order_audit_storage': mode, 'memory_verification': summary})
    details = write_raw_bank_audit_fragments(scratch_root, run_id=run_id, date=date, code=code,
        tables=prepared, metadata=metadata) if mode == 'both' else ()
    return (*details, fragment)


def _memory_entries(bucket, *, mode, date):
    from .formal_day_buckets import restore_day_bucket_entry
    if mode not in ('summary', 'both'):
        raise ValueError('unsupported order audit summary storage mode')
    entries = bucket['metadata']['entries']
    summaries, totals = {}, {kind: 0 for kind in RAW_BANK_AUDIT_SCHEMAS}
    for code, packed in entries[ORDER_AUDIT_SUMMARY_KIND].items():
        entry = restore_day_bucket_entry(bucket['metadata'], packed)
        summary = entry['metadata']['memory_verification']
        if (summary.get('content_sha256') != content_hash({key: value for key, value in summary.items()
                if key != 'content_sha256'}) or summary.get('passed') is not True
                or (summary.get('code'), summary.get('date'), summary.get('factor_window_token'))
                != (code, date, bucket['metadata']['factor_window_token'])
                or summary.get('schema_version') != 'formal-order-audit-memory-verification-v1'
                or entry['logical_fingerprint'] != summary['content_sha256']
                or entry['row_count'] != 1 or entry['metadata']['order_audit_storage'] != mode
                or entry['metadata']['input_status'] != summary.get('input_status')
                or set(summary['tables']) != set(totals) or set(summary['row_counts']) != set(totals)):
            raise ValueError('order audit memory summary identity differs')
        for kind, row in summary['tables'].items():
            if (row.get('passed') is not True or row.get('anomaly_count') != 0
                    or type(row.get('row_count')) is not int or row['row_count'] < 0
                    or row['row_count'] != summary['row_counts'][kind]
                    or not re.fullmatch('[0-9a-f]{64}', row.get('logical_fingerprint', ''))):
                raise ValueError('order audit memory summary counts or conclusion differ')
            totals[kind] += row['row_count']
            if mode == 'both':
                full = entries[kind][code]
                if (int(full['row_count']) != row['row_count']
                        or full['logical_fingerprint'] != row['logical_fingerprint']):
                    raise ValueError('sample details differ from memory checks')
        summaries[code] = summary
    return summaries, totals


def memory_summary_inventory(manifest, bucket):
    """Bind all complete verification identities to current scientific evidence."""
    from .formal_raw_bank_diagnostics import order_audit_evidence_identity
    summaries, totals = _memory_entries(bucket, mode=manifest['order_audit_storage'], date=manifest['date'])
    stocks = {row['code']: row for row in manifest['stock_proxy_bank_telemetry']}
    if set(summaries) != set(manifest['expected_codes']):
        raise ValueError('order audit summary stock coverage differs')
    no_evidence = set(manifest['no_evidence_codes'])
    gaps = {row['code']: row for row in manifest.get('registered_source_gaps', ())}
    for code, summary in summaries.items():
        status = ('registered_source_gap' if code in gaps else 'no_evidence' if code in no_evidence else 'available')
        if summary['input_status'] != status:
            raise ValueError('order audit memory summary availability differs')
        if status == 'available':
            stock = stocks[code]
            science = dict(date=manifest['date'], factor_window_token=manifest['factor_window_token'],
                stock_proxy_bank_telemetry=[stock])
            if summary['evidence_sha256'] != order_audit_evidence_identity(science):
                raise ValueError('order audit memory summary differs from scientific evidence')
            for kind, row in summary['tables'].items():
                count = (sum(side['order_count'] for audit in stock['mechanism_audit']['directional_maxima'].values()
                    for side in audit['by_side'].values()) if kind == 'raw_consensus_orders' else
                    sum(value['matched_edge_count'] for value in stock['f40_matching'])
                    if kind == 'f40_matching_edges' else stock[kind]['order_count'])
                if row['row_count'] != count:
                    raise ValueError('order audit summary count differs from current scientific evidence')
        elif (summary.get('evidence_sha256') is not None
                or summary.get('registered_source_gap') != gaps.get(code) or any(summary['row_counts'].values())):
            raise ValueError('unavailable order audit summary contains scored evidence')
    return summaries, totals, content_hash({code: summaries[code] for code in sorted(summaries)})


def verify_summary_components(root, bucket, summaries, *, publisher=None, staging_root=None):
    """Read complete bounded summary payloads and compare them to signed metadata."""
    from .formal_artifact_commit import resolve_artifact_components
    from .formal_day_buckets import DAY_BUCKET_SCHEMA_VERSION
    from .formal_raw_bank_startup import file_identity
    components = resolve_artifact_components(root, expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION,
        object_publication=publisher, manifest_snapshot=bucket)
    sizes = {row['name']: row['byte_size'] for row in bucket['components']}
    seen = set()
    for name, path in components.items():
        if name.split('__', 1)[0] != ORDER_AUDIT_SUMMARY_KIND:
            continue
        digest = bucket['metadata']['component_file_sha256'][name]
        if sizes[name] > 32 * 1024**2:
            raise ValueError('order audit summary component exceeds its byte budget')
        with TemporaryDirectory(prefix='memory-audit-', dir=staging_root) as temporary:
            if publisher:
                source = Path(temporary) / 'summary.parquet'
                size = publisher.stage_verified(path, source, expected_sha256=digest, maximum_bytes=32*1024**2)
            else:
                source, size = path, Path(path).stat().st_size
                if file_identity(path)['file_sha256'] != digest:
                    raise ValueError('order audit summary component hash differs')
            if size != sizes[name]:
                raise ValueError('order audit summary byte size differs')
            table = pq.ParquetFile(source).read(use_threads=False)
            if not table.schema.equals(ORDER_AUDIT_SUMMARY_SCHEMA, check_metadata=False):
                raise ValueError('order audit summary schema differs')
            for row in table.to_pylist():
                code = row['code']
                if (code in seen or code not in summaries or row['date'] != summaries[code]['date']
                        or json.loads(row['verification_json']) != summaries[code]):
                    raise ValueError('persisted order audit summary differs from checked memory values')
                seen.add(code)
    if seen != set(summaries):
        raise ValueError('persisted order audit summary coverage differs')


def accepted_summary_inventory(bucket, verification, *, mode):
    """Validate immutable summary identities against the completed readback receipt."""
    if verification.get('order_audit_storage') != mode:
        raise ValueError('accepted order audit summary storage mode differs')
    summaries, totals = _memory_entries(bucket, mode=mode, date=verification['date'])
    if (totals != verification['row_counts'] or verification.get('memory_summary_sha256') !=
            content_hash({code: summaries[code] for code in sorted(summaries)})):
        raise ValueError('accepted order audit memory receipt differs')
    return summaries


def summary_completion(bucket_root, *, publisher=None, run_identity_sha256=None):
    path = Path(bucket_root) / SUMMARY_COMPLETION_NAME
    record = (publisher.read_json(path, optional=True) if publisher else
              json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None)
    if record is None:
        return None
    if (record.get('schema_version') != 'accepted-order-audit-summary-completion-v1'
            or record.get('status') != 'verified_summary_retained'
            or record.get('bucket_root') != str(bucket_root)
            or record.get('content_sha256') != content_hash({key: value for key, value in record.items()
                if key != 'content_sha256'})
            or run_identity_sha256 is not None and record.get('run_identity_sha256') != run_identity_sha256
            or record.get('original_order_validation', {}).get('order_audit_storage') != 'summary'
            or not record.get('retained')):
        raise ValueError('order audit summary completion identity differs')
    from .formal_day_buckets import formal_day_bucket_root
    root, raw = Path(record['factor_bank_root']), Path(record['raw_root'])
    try:
        relative = raw.relative_to(root).parts
        safe_retained = all(root in Path(row['path']).parents and '..' not in Path(row['path']).parts
            and re.fullmatch('[0-9a-f]{64}', row['sha256']) for row in record['retained'])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError('order audit summary retained paths differ') from error
    if (len(relative) != 4 or relative[:3] != ('old256', 'runs', record['date'])
            or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9._-]{0,127}', relative[3])
            or Path(bucket_root) != formal_day_bucket_root(raw, record['date'], window_token='win_0930_0935')
            or record['original_order_validation']['date'] != record['date']
            or record['original_order_validation']['manifest']['path'] != str(Path(bucket_root)/'manifest.json')
            or not safe_retained or len({row['path'] for row in record['retained']}) != len(record['retained'])):
        raise ValueError('order audit summary completion paths differ')
    return record
