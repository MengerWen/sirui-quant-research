"""Reuse hash-bound quote validation for an explicitly checked stock subset."""
from __future__ import annotations

import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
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
        szse_manifest = Path(root) / 'XSHE' / day / 'quote-reference.json'
        if szse_manifest.is_file():
            selected = universe.loc[universe.date.astype(str).eq(day)]
            result[day] = _load_szse_reference_validation(szse_manifest, selected, day)
            continue
        sse_manifest=Path(root)/'XSHG'/day/'quote-reference.json'
        selected=universe.loc[universe.date.astype(str).eq(day)]
        if not selected.empty and 'exchange' in selected and selected.exchange.astype(str).eq('XSHG').all():
            result[day]=_load_sse_reference_validation(sse_manifest,selected,day)
            continue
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


def _load_szse_reference_validation(path, selected, day):
    raw = path.read_bytes()
    document = json.loads(raw)
    source = document['quote_tick_daily_validation']
    codes = sorted(selected.code.astype(str).unique())
    covered = document.get('expected_codes', [])
    if (document.get('schema_version') != 'szse-quote-tick-reference-v1' or document.get('exchange') != 'XSHE' or
            document.get('date') != day or not codes or covered != sorted(set(covered)) or not set(codes) <= set(covered) or
            source.get('status') != 'passed' or source.get('failures') or source.get('target_date') != day or
            source.get('expected_stock_count') != len(covered) or source.get('validation_hash') != _payload_hash(source)):
        raise ValueError('cached XSHE quote reference membership/date/hash/status differs')
    proof_path = Path(document['source_proof']['path'])
    proof_raw = proof_path.read_bytes()
    proof = json.loads(proof_raw)
    if (hashlib.sha256(proof_raw).hexdigest() != document['source_proof']['sha256'] or
            proof.get('status') != 'accepted' or proof.get('policy') != 'single-date-code-range-v1' or
            source.get('source_evidence', {}).get('bounded_query_evidence', {}).get('source_proof_sha256') != document['source_proof']['sha256']):
        raise ValueError('cached XSHE bounded source proof differs')
    result = dict(source)
    result['source_evidence'] = {**source['source_evidence'], 'cached_source_manifest': str(path),
        'cached_source_manifest_sha256': hashlib.sha256(raw).hexdigest(), 'selected_codes': codes}
    if codes != covered:
        result.update(expected_stock_count=len(codes), validation_scope='inherited_stock_subset')
        result['source_evidence'].update(source_validation_hash=source['validation_hash'],
            source_expected_stock_count=len(covered), counters_scope='source_full_universe')
    result['validation_hash'] = _payload_hash(result)
    return result


def validate_szse_quote_reference_inputs(root, *, canonical_dates=None, object_publication=None):
    """Check the complete raw L1 evidence once during full input preflight."""
    proof_path = Path(root) / 'source-proof.json'
    if object_publication is not None:
        bound = object_publication.read_json(proof_path, optional=True, with_sha256=True)
    else:
        raw = proof_path.read_bytes() if proof_path.is_file() else None
        bound = (json.loads(raw), hashlib.sha256(raw).hexdigest()) if raw is not None else None
    if bound is None:
        if canonical_dates is not None: raise ValueError('complete XSHE quote source proof is absent')
        return None
    proof, proof_sha256 = bound
    manifest_path = Path(proof['collection_manifest']['path'])
    if object_publication is not None:
        collection, manifest_sha256 = object_publication.read_json(manifest_path, with_sha256=True)
    else:
        raw = manifest_path.read_bytes()
        collection, manifest_sha256 = json.loads(raw), hashlib.sha256(raw).hexdigest()
    if proof.get('status') != 'accepted' or manifest_sha256 != proof['collection_manifest']['sha256']:
        raise ValueError('quote source collection manifest hash/status differs')
    if canonical_dates is not None:
        from datetime import date, timedelta
        from .formal_quote_tick_evidence import HISTORY_CALENDAR_DAYS
        first = date.fromisoformat(canonical_dates[0])
        prior = first - timedelta(days=HISTORY_CALENDAR_DAYS)
        context = []
        while prior < first:
            if prior.weekday() < 5: context.append(prior.isoformat())
            prior += timedelta(days=1)
        dates = context + list(canonical_dates)
        identity = object_publication.target if object_publication is not None else lambda path: str(Path(path).resolve())
        expected = {identity(Path(root) / 'l1-bars' / day / name) for day in dates
                    for name in ('bars.parquet', 'query.json')}
        paths = [identity(item['path']) for item in collection['artifacts']]
        if (proof.get('policy') != 'single-date-code-range-v1' or proof.get('date_count') != len(dates) or
                collection.get('dates') != dates or len(paths) != len(expected) or set(paths) != expected or
                identity(manifest_path) != identity(Path(root) / 'collection_manifest.json')):
            raise ValueError('complete XSHE quote raw source dates/paths/coverage differs')
    def verify(item):
        actual = (object_publication.readback_sha256(item['path']) if object_publication is not None else
                  hashlib.sha256(Path(item['path']).read_bytes()).hexdigest())
        if actual != item['sha256']:
            raise ValueError('quote raw L1 evidence file changed')
    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in pool.map(verify, collection['artifacts']):
            pass
    return dict(path=str(proof_path), sha256=proof_sha256,
                raw_input_file_count=len(collection['artifacts']), collection_manifest_sha256=proof['collection_manifest']['sha256'])


def _load_sse_reference_validation(path,selected,day):
    document=json.loads(path.read_text(encoding='utf-8'))
    source=document['quote_tick_daily_validation']
    if (document.get('schema_version')!='sse-quote-tick-reference-v1' or document.get('exchange')!='XSHG'
            or document.get('date')!=day or source.get('status')!='passed' or source.get('failures')
            or source.get('target_date')!=day or source.get('validation_hash')!=_payload_hash(source)):
        raise ValueError('cached XSHG quote validation identity/status/hash differs')
    evidence=source['source_evidence']
    identity=selected.attrs.get('xshg_reference_identity',{})
    if evidence.get('reference_manifest_sha256')!=identity.get('manifest_sha256'):
        raise ValueError('cached XSHG quote reference manifest differs')
    from .formal_price_units import SSE_RULE_CATALOG
    if evidence.get('rule_catalog_sha256')!=hashlib.sha256(SSE_RULE_CATALOG.read_bytes()).hexdigest():
        raise ValueError('cached XSHG quote rule catalog differs')
    from .sse_quote_tick import EXEMPTION_CATALOG
    if evidence.get('exemption_catalog_sha256')!=hashlib.sha256(EXEMPTION_CATALOG.read_bytes()).hexdigest():
        raise ValueError('cached XSHG quote exemption catalog differs')
    measurement=evidence['l2_measurement']
    if measurement.get('date')!=day or measurement.get('pilot') or measurement.get('quote_alignment_failure_count')!=0:
        raise ValueError('cached XSHG L2 grid scope differs')
    for item in [*evidence['input_files'],*measurement['input_files']]:
        if hashlib.sha256(Path(item['path']).read_bytes()).hexdigest()!=item['sha256']:
            raise ValueError('cached XSHG quote source hash differs')
    covered=set(document['expected_codes'])
    codes=sorted(selected.code.astype(str).unique())
    if len(covered)!=source['expected_stock_count'] or not codes or set(codes).difference(covered):
        raise ValueError('cached XSHG quote membership differs')
    payload=dict(source)
    payload.update(expected_stock_count=len(codes),validation_scope='inherited_stock_subset',
        source_evidence={**evidence,'cached_source_manifest':str(path),'source_validation_hash':source['validation_hash'],
            'source_expected_stock_count':len(covered),'selected_codes':codes,'counters_scope':'source_full_universe'})
    payload['validation_hash']=_payload_hash(payload)
    return payload
