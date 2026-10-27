"""Verify the three frozen decomposition gates from accepted Z3 panels."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for name in ('scripts', '因子/algobench/src', 'lv2_snapshot_workspace/src'):
    sys.path.insert(0, str(ROOT / name))

import pandas as pd
from algobench.artifact_io import ObjectPublication
from algobench.formal_corrected344_manifest import DEFAULT_SCOPE, CURRENT_METHOD_SCOPE, load_corrected344_manifest
from algobench.formal_factor_run_schedule import ReceiptStore
from algobench.formal_model328_sources import source_panel_frame
from algobench.formal_panel import resolve_day_manifest
from algobench.ml.artifacts import atomic_write_json, sha256_file
from compare_factor_computation_panels import compare_abcd


def read_day(bank, hot, scope, publication):
    hot.mkdir(parents=True, exist_ok=True)
    identity = publication.read_json(bank / 'run_identity.json')
    store = ReceiptStore(bank, hot, identity, load_corrected344_manifest(scope), publisher=publication)
    receipt = store.load('2026-03-19', 'model328')
    if receipt is None:
        raise ValueError('Z3 comparison requires a complete accepted four-source panel')
    panel = source_panel_frame(store, next(x for x in receipt['artifacts'] if x['role'] == 'panel'))
    old = store.load('2026-03-19', 'old')
    raw = bank / 'old256/runs/2026-03-19' / old['attempt']
    result = publication.read_json(raw / 'result.json')
    manifest = resolve_day_manifest(result['factor_manifests'][0], object_publication=publication,
        staging_root=hot / 'verification-readback')
    return panel, manifest, dict(identity=identity, merged_receipt_sha256=store.receipt_hash('2026-03-19', 'model328'),
        panel_artifact=next(x for x in receipt['artifacts'] if x['role'] == 'panel'))


def gap_frame(manifest):
    rows = {r['code']: r['special_positive_gap_edges'] for r in manifest['stock_proxy_bank_telemetry']}
    if len(rows) != len(manifest['stock_proxy_bank_telemetry']):
        raise ValueError('Z3 gap evidence repeats a stock day')
    # No-evidence stock days have empty raw inputs and therefore zero candidate edges.
    for code in manifest['no_evidence_codes']:
        if code in rows:
            raise ValueError('observed and empty stock-day populations overlap')
        rows[code] = 0
    if set(rows) != set(manifest['expected_codes']):
        raise ValueError('Z3 gap evidence must cover every requested stock day')
    return pd.DataFrame([dict(date=manifest['date'], code=k, special_positive_gap_edges=v) for k, v in rows.items()])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for role in ('b', 'c', 'd', 'hot-root', 'output'):
        p.add_argument('--' + role, type=Path, required=True)
    a = p.parse_args()
    publication = ObjectPublication('/home/wangly/hdd-store', 'sirui-wangly/wangly')
    reference = json.loads((ROOT / 'reports/2026-10/2026-10-26-factor-computation-evidence/z3-r08-artifact-readback.json').read_text())
    reference_artifact = next(r for r in reference['artifacts'] if r['role'] == 'panel')
    if publication.readback_sha256(reference_artifact['path']) != reference_artifact['sha256']:
        raise ValueError('Z3 A retained panel SHA differs')
    panels, details, manifests = {}, {}, {}
    for role, scope in (('B', DEFAULT_SCOPE), ('C', CURRENT_METHOD_SCOPE), ('D', CURRENT_METHOD_SCOPE)):
        panels[role], manifests[role], details[role] = read_day(getattr(a, role.lower()), a.hot_root / role, scope, publication)
    from tempfile import TemporaryDirectory
    a.hot_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='a-panel-', dir=a.hot_root) as temporary:
        local = Path(temporary) / 'panel.parquet'
        publication.stage_verified(reference_artifact['path'], local,
            expected_sha256=reference_artifact['sha256'], maximum_bytes=64 * 1024**2)
        panels['A'] = pd.read_parquet(local)
    runtime_old = publication.read_json('/home/wangly/hdd-store/outputs/sirui/f40-full-period-20261024/calibration/runtime_parameters.json')
    runtime_new = publication.read_json('/home/wangly/hdd-store/outputs/sirui/szse-t1-structural-20261026/structural-601-v8/runtime_parameters.json')
    gaps = gap_frame(manifests['B'])
    result = compare_abcd(panels, gaps, runtime_old['structural_calibration'], runtime_new['structural_calibration'])
    result.update(sources=details, A=reference_artifact,
        positive_gap_stock_days=int(gaps.special_positive_gap_edges.gt(0).sum()),
        positive_gap_edges=int(gaps.special_positive_gap_edges.sum()),
        no_evidence_stock_days=len(manifests['B']['no_evidence_codes']),
        code=dict(path=str(Path(__file__)), sha256=sha256_file(Path(__file__))))
    atomic_write_json(a.output, result)
    print(json.dumps(dict(passed=result['passed'], stock_days=len(panels['D']),
        gates={k: dict(passed=result[k]['passed'], stock_days=result[k]['gate_stock_days'],
            columns=len(result[k]['gate_columns']), violations=len(result[k]['gate_violations'])) for k in ('AB', 'BC', 'CD')})))
    if not result['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
