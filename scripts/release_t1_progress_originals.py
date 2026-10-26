"""按已验证的无损压缩凭证，条件释放五份原始编码日志。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'scripts'), str(ROOT/'因子/algobench/src')]
from prepare_t1_progress_archives import OUTPUT, CONTROL, DATES
from _structural_progress_archive import open_progress_trace, receipt_path
from cleanup_calibration_storage import no_references
from cleanup_wangly_s3 import Objects, apply, validate_target_identity
from algobench.durable_control import durable_json
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_calibration_compatibility import load_compatibility_declaration
from _open5m_t1_storage import T1StorageBudget
import run_open5m_real_data_calibration as daily
import run_open5m_selected_date_calibration as selected

PREFIX = OUTPUT.relative_to('/home/wangly/hdd-store').as_posix()+'/'


def validate_release_entry(row, plan):
    validate_target_identity(row, plan)
    day, proof = row['proof']['date'], row['proof']['archive']
    key = PREFIX+'daily_evidence/date='+day+'/scheduler_progress.jsonl'
    if (day not in DATES or plan['allowed_prefixes'] != [PREFIX]
            or row['target']['key'] != key or row['classification'] != 'obsolete'
            or row['retained_source']['key'] != key+'.gz'
            or row['sha256'] != proof['original_sha256']
            or row['target']['bytes'] != proof['original_bytes']
            or row['retained_source']['bytes'] != proof['compressed_bytes']):
        raise ValueError('释放清单越出五日原日志或与恢复凭证不符')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--expected-plan-sha256', required=True)
    args = parser.parse_args()
    if os.name != 'posix' or os.getuid() != 1007 or Path.home() != Path('/home/wangly'):
        raise ValueError('只允许wangly执行')
    revision = subprocess.check_output(['git','rev-parse','HEAD'], cwd=ROOT,text=True).strip()
    resources = observe_scope_resources()
    if (revision != args.expected_revision or resources['cpu_cores'] != 16
            or resources['memory_max_bytes'] != 100*1024**3):
        raise ValueError('执行版本或guard资源不符')
    source_path = CONTROL/'originals-release-plan.json'
    raw = source_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != args.expected_plan_sha256:
        raise ValueError('获准的释放清单SHA改变')
    source = json.loads(raw)
    if (source['schema_version'] != 't1-progress-originals-release-plan-v1'
            or source['output_root'] != str(OUTPUT)
            or tuple(row['date'] for row in source['entries']) != DATES):
        raise ValueError('获准的释放清单范围不同')
    no_references([OUTPUT])
    objects, entries = Objects(timeout=20), []
    for row in source['entries']:
        target = row['original']
        entries.append(dict(target=target, sha256=row['proof']['original_sha256'],
            retained_source=objects.head(target['key']+'.gz'), classification='obsolete',
            reason='无压缩编码已由原字节SHA一致的gzip编码替代，完整内容仍可恢复',
            proof=dict(date=row['date'], archive=row['proof'], archive_receipt_sha256=row['archive_receipt_sha256'])))
    plan = dict(schema='wangly-s3-cleanup-v1', bucket='wangly', allowed_prefixes=[PREFIX],
        source_plan_sha256=args.expected_plan_sha256, max_delete_bytes=sum(row['target']['bytes'] for row in entries), entries=entries)

    def checked_entry(row, document):
        validate_release_entry(row, document)
        trace = Path('/home/wangly/hdd-store')/row['target']['key']
        if daily._sha256_file(receipt_path(trace)) != row['proof']['archive_receipt_sha256']:
            raise ValueError('压缩恢复凭证SHA改变')
        if objects.head(row['retained_source']['key']) != row['retained_source']:
            raise ValueError('压缩对象身份改变')
        with open_progress_trace(trace, proof=row['proof']['archive']):
            pass

    plan_path = CONTROL/'conditional-release-plan.json'
    if plan_path.exists() and json.loads(plan_path.read_text()) != plan:
        raise ValueError('条件释放清单与已有恢复现场不同')
    durable_json(plan_path, plan)
    daily.atomic_write_json(OUTPUT/'progress-conditional-release-plan.json', plan)
    receipt = apply(objects, plan_path, CONTROL/'conditional-release-receipt.json',
        hashlib.sha256(plan_path.read_bytes()).hexdigest(), entry_validator=checked_entry, receipt_writer=durable_json)
    for row in entries:
        checked_entry(row, plan)
        if not objects.absent(row['target']['key']):
            raise ValueError('原日志对象仍存在')
    declaration = load_compatibility_declaration(source['compatibility']['path'], source['compatibility']['sha256'])
    contract = declaration['document']['pairs'][0]['target_calculation_contract_hash']
    rows = {}
    for day in DATES:
        day_receipt = daily.read_artifact_json(OUTPUT/'daily_supports'/('date='+day)/'receipt.json')
        identity = {name:day_receipt[name] for name in daily.RESUME_IDENTITY_FIELDS}
        identity.update(business_revision=revision, calculation_contract_hash=contract)
        rows[day] = selected._validate_completed_day(output_root=OUTPUT, day=day, expected_identity=identity,
            selected_dates_sha256=day_receipt['selected_dates_sha256'], read_only=True, compatibility_declaration=declaration)
        if rows[day] is None:
            raise ValueError('释放后的签收日续跑核验失败')
    receipt.update(revision=revision, compressed_readback_passed=True, resume_dates=list(rows))
    daily.atomic_write_json(OUTPUT/'progress-originals-release-receipt.json', receipt)
    budget = T1StorageBudget(output_root=OUTPUT,
        scratch_root=Path('/tmp/wangly-szse-t1-structural-20261026/z2-r01'), progress_path=CONTROL/'progress.json')
    admission = budget.checkpoint(rows)
    result = dict(status='released_and_admitted', revision=revision, release=receipt, admission=admission,
        previous_projection_bytes=source['after_release']['projected_retained_bytes'],
        projection_change_bytes=admission['projected_retained_bytes']-source['after_release']['projected_retained_bytes'],
        difference_reason='释放计划、回执和容量凭证的实际新增写入已纳入重新盘点', new_dates_dispatched=False)
    durable_json(CONTROL/'released-and-admitted.json', result)
    daily.atomic_write_json(OUTPUT/'progress-released-and-admitted.json', result)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
