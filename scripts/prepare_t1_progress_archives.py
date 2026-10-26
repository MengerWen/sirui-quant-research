"""为已签收的五日进度生成可恢复压缩件；保留全部原日志。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / '因子/algobench/src')]
from _structural_progress_archive import publish_progress_archive, open_progress_trace, receipt_path
from _open5m_t1_storage import capacity
from cleanup_calibration_storage import no_references
from cleanup_wangly_s3 import Objects
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.formal_factor_resources import observe_scope_resources
import run_open5m_selected_date_calibration as selected
import run_open5m_real_data_calibration as daily

OUTPUT = Path('/home/wangly/hdd-store/outputs/sirui/szse-t1-structural-20261026/structural-601-v8-r01')
CONTROL = Path('/home/wangly/.local/state/sirui/szse-t1-structural-20261026/z2-progress-archive-r01')
EVIDENCE = ROOT / 'reports/2026-10/2026-10-26-factor-computation-evidence/z2-601-r01-capacity-stop.json'
DATES = ('2024-01-02', '2024-01-03', '2024-01-04', '2024-01-05', '2024-01-08')


def prepare_one(accepted):
    day = accepted['date']
    objects = Objects(timeout=30)
    base = OUTPUT / 'daily_supports' / ('date=' + day)
    inputs = daily.read_artifact_json(base / 'input_receipt.json')
    identity = {name: inputs[name] for name in ('business_revision', 'date', 'universe_hash',
        'input_fingerprint', 'calculation_contract_hash', 'config_hash', 'statistics_schema_version')}
    row = selected._validate_completed_day(output_root=OUTPUT, day=day, expected_identity=identity,
        selected_dates_sha256=inputs['selected_dates_sha256'], read_only=True)
    if (row is None or row['sha256'] != accepted['pack_sha256']
            or daily._sha256_file(base / 'input_receipt.json') != accepted['input_receipt_sha256']):
        raise ValueError('签收日包或输入与容量停止现场不同')
    trace = OUTPUT / 'daily_evidence' / ('date=' + day) / 'scheduler_progress.jsonl'
    key = trace.relative_to('/home/wangly/hdd-store').as_posix()
    original = objects.head(key)
    if not 0 < original['bytes'] <= 128 * 1024**2:
        raise ValueError('五日预备压缩超出有界读取范围')
    expected = objects.hash(original)
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix='wangly-z2-progress-archive-') as work:
        source = Path(work) / trace.name
        ObjectPublication.for_path(trace).stage_verified(trace, source, expected_sha256=expected,
            maximum_bytes=128 * 1024**2)
        proof = publish_progress_archive(source, trace)
        if proof['original_sha256'] != expected:
            raise ValueError('压缩原字节与停止现场不同')
        with open_progress_trace(trace) as stream:
            records = sum(1 for _ in stream)
    if objects.head(key) != original or objects.hash(original) != expected:
        raise ValueError('预备压缩期间原日志改变')
    return dict(date=day, original=original, original_retained=True, proof=proof,
        archive_receipt_sha256=daily._sha256_file(receipt_path(trace)),
        records=records, wall_seconds=time.perf_counter()-started, accepted=accepted,
        resume_validation='passed_under_original_identity')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    args = parser.parse_args()
    if os.name != 'posix' or os.getuid() != 1007 or Path.home() != Path('/home/wangly'):
        raise ValueError('只能在wangly运行')
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    resources = observe_scope_resources()
    if (revision != args.expected_revision or resources['cpu_cores'] != 16
            or resources['memory_max_bytes'] != 100*1024**3):
        raise ValueError('执行版本或guard资源不同')
    no_references([OUTPUT])
    evidence_bytes = EVIDENCE.read_bytes()
    evidence = json.loads(evidence_bytes)
    accepted = evidence['accepted_days']
    if tuple(row['date'] for row in accepted) != DATES:
        raise ValueError('停止现场日期清单不同')
    from run_open5m_t1_structural_check import wangly_storage_admission
    CONTROL.mkdir(parents=True, exist_ok=True)
    wangly_storage_admission(CONTROL)
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=5) as workers:
        rows = list(workers.map(prepare_one, accepted))
    removed = sum(row['proof']['original_bytes'] for row in rows)
    archived = sum(row['proof']['compressed_bytes'] for row in rows)
    sidecars = sum(ObjectPublication.for_path(OUTPUT).object_size(
        receipt_path(OUTPUT/'daily_evidence'/('date='+row['date'])/'scheduler_progress.jsonl')) for row in rows)
    post_task = evidence['task_bytes'] - removed + archived + sidecars
    post_production = evidence['production_bytes'] - removed + archived + sidecars
    projected = capacity(Objects().account(), baseline=407_181_086_695+20_122_985_327,
        task_bytes=post_task, production_bytes=post_production, completed=5)
    result = dict(schema_version='t1-progress-archive-preparation-v1', revision=revision,
        time=datetime.now(timezone.utc).isoformat(), status='prepared', deletion_performed=False,
        original_evidence_sha256=hashlib.sha256(evidence_bytes).hexdigest(), output_root=str(OUTPUT),
        rows=rows, original_bytes=removed, archived_bytes=archived, archive_receipt_bytes=sidecars,
        projected_after_original_removal=projected, projection_basis='停止清单加本次压缩件与凭证；恢复前重做完整准入',
        wall_seconds=time.perf_counter()-started, resources=resources)
    CONTROL.mkdir(parents=True, exist_ok=True)
    durable_json(CONTROL/'prepared.json', result)
    daily.atomic_write_json(OUTPUT/'progress-archive-prepared.json', result)
    if daily.read_artifact_json(OUTPUT/'progress-archive-prepared.json') != result:
        raise ValueError('预备压缩报告持久回读不同')
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
