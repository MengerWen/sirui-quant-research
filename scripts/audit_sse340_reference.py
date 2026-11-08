"""L1：完整核对沪市已签收参考覆盖，不查询 Doris。"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess

import sse340_sources as source
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_contract import immutable_json
from cleanup_s3_retired_trials import client
from release_factor_computation_h0 import quota
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES

TASK = 'sse340-20261108-01a1bb92'
CONTROL = Path('/home/wenjie/.local/state/sirui') / TASK
OUTPUT = source.ROOT / TASK


def admission():
    account = client('wenjie').account()
    system = quota()
    envelope, other, failure = 6 << 30, 110_000_000_000, 20_000_000_000
    projected = account['size'] + envelope + other + failure
    hot = os.statvfs('/tmp')
    available = hot.f_bavail * hot.f_frsize
    passed = (projected <= account['details']['quota']['quota']
        and system['available_bytes'] >= SYSTEM_FREE_RESERVE_BYTES + (128 << 20)
        and available >= 8 << 30)
    value = dict(passed=passed, account=account, system=system,
        baseline_bytes=account['size'], own_envelope_bytes=envelope,
        other_pending_bytes=other, failure_reserve_bytes=failure,
        projected_bytes=projected, hot_available_bytes=available)
    if not passed:
        raise ContractError('沪市容量准入未通过：' + json.dumps(value))
    return value


def main():
    capacity = admission()
    audit = source.Sources().audit()
    audit.update(revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        utc=datetime.now(timezone.utc).isoformat(), capacity=capacity)
    local = CONTROL / ('reference-audit-' + audit['revision'][:12] + '.json')
    immutable_json(local, audit)
    target = OUTPUT / local.name
    pub = source.ObjectPublication.for_path(target)
    if client('wenjie').absent(target.relative_to(source.MOUNT).as_posix()):
        pub.upload(local, target)
    digest = source.hashlib.sha256(local.read_bytes()).hexdigest()
    if pub.readback_sha256(target) != digest:
        raise ContractError('沪市参考审计完整回读不同')
    print(json.dumps(dict(passed=audit['passed'], path=str(target), sha256=digest,
        days=len(audit['days']), stock_days=audit['stock_days'], gaps=len(audit['gaps']),
        examples=audit['gaps'][:10]), ensure_ascii=False), flush=True)
    return 0 if audit['passed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
