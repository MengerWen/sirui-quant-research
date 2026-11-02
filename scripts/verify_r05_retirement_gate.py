"""按原签收面板及权威日审计执行 r05 的完整 Z5 对照。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.formal_model328_manifest import content_hash
from algobench.formal_model328_sources import source_panel_frame
from algobench.formal_production_audit import validate_daily_audit
from algobench.formal_runtime_v2 import current_replay_parameter_binding
from compare_factor_computation_panels import compare_overlap, frozen_contract, aggregate_column_statistics

MOUNT = Path('/home/wangly/hdd-store')
BANK = MOUNT/'outputs/sirui/published/szse-model328-factor-bank'
REFERENCE = BANK/'corrected344-production-20261024T1547Z/factor-bank'
CURRENT = BANK/'corrected344-v3-production-20261029T160636Z/factor-bank'
RUNTIMES = (
    MOUNT/'outputs/sirui/f40-full-period-20261024/calibration/runtime_parameters.json',
    MOUNT/'outputs/sirui/szse-t1-structural-20261026/structural-601-v8/runtime_parameters.json',
)


def signed_receipt(receipt, digest, inventory, identity, day, source):
    if (inventory['date'] != day or inventory['run_identity_sha256'] != content_hash(identity)
            or inventory['source_receipts'][source] != digest
            or receipt.get('run_identity_sha256') != content_hash(identity)
            or receipt.get('date') != day or receipt.get('source') != source
            or receipt.get('status') != 'accepted' or receipt.get('business_correctness_passed') is not True
            or receipt.get('resource_passed') is not True):
        raise ValueError('Z5 source receipt differs from its signed daily inventory')
    return receipt


def checked_runtime(runtime, identity):
    science = identity['scientific_identity']
    if (runtime.get('bundle_content_sha256') != science['runtime_content_sha256']
            or current_replay_parameter_binding(runtime) != science['replay_parameter_binding']):
        raise ValueError('Z5 frozen runtime differs from its accepted bundle identity')
    return runtime['structural_calibration']


def load_bank(root, runtime_path, hot):
    pub = ObjectPublication.for_path(root/'run_identity.json')
    identity, identity_sha = pub.read_json(root/'run_identity.json', with_sha256=True)
    progress, progress_sha = pub.read_json(root/'production_progress.json', with_sha256=True)
    runtime, runtime_sha = pub.read_json(runtime_path, with_sha256=True)
    structural = checked_runtime(runtime, identity)
    if (progress['columns'] != 344 or progress['completed_dates'] != len(progress['accepted_dates'])
            or progress['accepted_dates'] != sorted(set(progress['accepted_dates']))):
        raise ValueError('Z5 frozen runtime, scope or coverage differs')
    return SimpleNamespace(root=root, publisher=pub, identity=identity, progress=progress,
        hot_root=hot, structural=structural, references=dict(
            identity_sha256=identity_sha, progress_sha256=progress_sha,
            runtime_path=str(runtime_path), runtime_sha256=runtime_sha))


def compare_day(day, reference, current):
    import pandas as pd
    panels, receipts, hashes = [], [], []
    for bank in (reference, current):
        inv, inv_sha = bank.publisher.read_json(bank.root/'production_days'/day/'inventory.json', with_sha256=True)
        receipt, receipt_sha = bank.publisher.read_json(bank.root/'day_receipts'/day/'model328/receipt.json', with_sha256=True)
        signed_receipt(receipt, receipt_sha, inv, bank.identity, day, 'model328')
        selected = [v for v in receipt['artifacts'] if v['role'] == 'panel']
        if len(selected) != 1 or Path(selected[0]['path']).parent != bank.root/'model328/shards':
            raise ValueError('Z5 requires the one accepted merged panel')
        frame = source_panel_frame(bank, selected[0])
        if (set(frame.date.astype(str)) != {day}
                or content_hash(sorted(frame.code.astype(str).str.zfill(6))) != bank.identity['stock_keys_sha256'][day]
                or receipt['stock_keys_sha256'] != bank.identity['stock_keys_sha256'][day]):
            raise ValueError('Z5 panel date or stock population differs')
        panels.append(frame)
        receipts.append((receipt, inv))
        hashes.append(dict(inventory_sha256=inv_sha, receipt_sha256=receipt_sha, panel=selected[0]))
    receipt, sha = current.publisher.read_json(current.root/'day_receipts'/day/'old/receipt.json', with_sha256=True)
    signed_receipt(receipt, sha, receipts[1][1], current.identity, day, 'old')
    if receipts[1][0]['source_receipts']['old'] != sha:
        raise ValueError('Z5 merged source receipt differs')
    selected = [v for v in receipt['artifacts'] if Path(v['path']).name == 'acceptance.json']
    if len(selected) != 1 or current.root not in Path(selected[0]['path']).parents:
        raise ValueError('Z5 requires one accepted production audit')
    acceptance, digest = current.publisher.read_json(selected[0]['path'], with_sha256=True)
    if digest != selected[0]['sha256'] or len(acceptance.get('production_audits', [])) != 1:
        raise ValueError('Z5 production audit SHA or coverage differs')
    audit = validate_daily_audit(acceptance['production_audits'][0])
    if audit['date'] != day or audit['stock_keys_sha256'] != current.identity['stock_keys_sha256'][day]:
        raise ValueError('Z5 audit scope differs')
    gaps = pd.DataFrame([dict(date=day, **{k: row[k] for k in
        ('code', 'special_positive_gap_edges', 'availability_reason')}) for row in audit['stocks']], dtype=object)
    result = compare_overlap(*panels, gaps, reference.structural, current.structural)
    result['source_proofs'] = dict(reference=hashes[0], current=hashes[1], audit=selected[0],
        unavailable_stock_days=audit['unavailable_stock_days'])
    return result


def run(output, hot, *, workers=16):
    if not 1 <= workers <= 16 or output.exists() and (output/'COMPLETE.json').exists():
        raise ValueError('Z5 worker bound or completed output differs')
    output.mkdir(parents=True, exist_ok=True)
    hot.mkdir(parents=True, exist_ok=True)
    reference, current = [load_bank(root, runtime, hot) for root, runtime in zip((REFERENCE, CURRENT), RUNTIMES)]
    dates = reference.progress['accepted_dates']
    if (len(dates) != 323 or not set(dates) <= set(current.progress['accepted_dates'])
            or current.progress.get('status') != 'complete' or len(current.progress['accepted_dates']) != 601):
        raise ValueError('Z5 requires all 323 common dates and the complete current bank')
    start, cpu = time.monotonic(), time.process_time()
    summaries, violations = [], []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        def results():
            for result in pool.map(lambda day: compare_day(day, reference, current), dates):
                day = result['dates'][0]
                saved = {k: v for k, v in result.items() if k != 'column_statistics'}
                saved['column_statistics_sha256'] = content_hash(result['column_statistics'])
                durable_json(output/'days'/(day+'.json'), saved)
                summaries.append(dict(date=day, stock_days=result['stock_days'], gate_stock_days=result['gate_stock_days'],
                    passed=result['passed'], proof_sha256=content_hash(saved)))
                violations.extend(dict(date=day, **v) for v in result['gate_violations'])
                durable_json(output/'progress.json', dict(completed=len(summaries), total=len(dates),
                    last_date=day, violations=len(violations), wall_seconds=time.monotonic()-start))
                yield result
        columns = aggregate_column_statistics(results())
    body = dict(schema_version='r05-retirement-z5-acceptance-v1', passed=not violations,
        dates=dates, days=summaries, stock_days=sum(v['stock_days'] for v in summaries),
        gate_stock_days=sum(v['gate_stock_days'] for v in summaries), columns=columns,
        gate_violations=violations, sources=dict(reference=reference.references, current=current.references),
        frozen_contract=frozen_contract(), raw_factor_values_written=False, workers=workers,
        wall_seconds=time.monotonic()-start, cpu_seconds=time.process_time()-cpu,
        execution_revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip())
    body['average_effective_cores'] = body['cpu_seconds']/body['wall_seconds']
    body['content_sha256'] = content_hash(body)
    if len(json.dumps(body).encode()) > 64*1024**2:
        raise ValueError('Z5 diagnostics exceed the approved bound')
    durable_json(output/'COMPLETE.json', body)
    return body


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--hot', type=Path, required=True)
    p.add_argument('--workers', type=int, default=16)
    args = p.parse_args()
    result = run(args.output, args.hot, workers=args.workers)
    print(json.dumps({k: result[k] for k in ('passed', 'stock_days', 'gate_stock_days', 'wall_seconds', 'cpu_seconds')}), flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
