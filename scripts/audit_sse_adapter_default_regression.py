"""核对深市历史参考差异的默认解析来源，不改深市数值实现。"""
from __future__ import annotations

import ast
from dataclasses import replace
import hashlib
import json
import os
import subprocess
from unittest.mock import patch

import run_sse_adapter_acceptance as acceptance
from run_sse_visible_substitution_acceptance import native_worker
import snapshot.replay.options as options

BASE = 'bf545f95e57f21c188cedc38ef0916ac4b2247b0'


def main():
    if os.environ.get('USER')!='wenjie':
        raise ValueError('只能在 wenjie 执行')
    common = acceptance.common
    identity = common.prepare(codes=['000001'])
    prior = acceptance.read_receipt(acceptance.ROOT/'regression.json.gz')
    original = next(r for r in prior['records'] if r['code']=='000001')
    scope = json.loads((acceptance.REPO/'因子/algobench/configs/open5m_corrected_344_scope_v1.json').read_text())
    columns = [r['original_column']+('__side_'+r['source'][7:] if r['source'].startswith('cancel_') else '') for r in scope['features']]
    path = 'lv2_snapshot_workspace/src/snapshot/replay/options.py'
    historical = subprocess.check_output(['git','show',BASE+':'+path],text=True)
    cls = next(n for n in ast.parse(historical).body if isinstance(n,ast.ClassDef) and n.name=='ReplayOptions')
    method = next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='resolve')
    method.name = 'historical_resolve'
    namespace = vars(options).copy()
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method],type_ignores=[])),'historical_options.resolve','exec'),namespace)
    records = []
    for label in ('explicit_v6','historical_default_resolve'):
        common.ENGINE.config = replace(common.ENGINE.config,replay_options=
            acceptance.source.REPLAY if label=='explicit_v6' else options.DEFAULT_REPLAY_OPTIONS)
        with patch.object(options.ReplayOptions,'resolve',namespace['historical_resolve'] if label=='historical_default_resolve' else options.ReplayOptions.resolve):
            row = native_worker('000001')
        if row['status']!='completed':
            raise ValueError(row)
        vector = acceptance.np.asarray([row['values'][c] for c in columns],float)
        digest = acceptance.digest(vector)
        records.append(dict(label=label,sha256=digest,
            equals_current_default=digest==original['current_sha256'],
            equals_saved_reference=digest==original['reference_sha256'],
            wall_seconds=row['wall_seconds'],cpu_seconds=row['cpu_seconds']))
    paths = ['因子/algobench/src/algobench/'+n+'.py' for n in
        ('formal_engine','formal_scorers','event_prestate','event_prestate_accel','szse_replay','formal_event_replay')]
    shared = []
    for path in paths:
        before = subprocess.check_output(['git','show',BASE+':'+path])
        after = (acceptance.REPO/path).read_bytes()
        shared.append(dict(path=path,unchanged=before==after,before_sha256=hashlib.sha256(before).hexdigest(),after_sha256=hashlib.sha256(after).hexdigest()))
    acceptance.write(acceptance.ROOT/'default-resolution-audit.json',dict(revision=acceptance.revision(),baseline_revision=BASE,
        identity=identity,compared_columns=len(columns),current_default_revision=prior['revision'],
        current_default_sha256=original['current_sha256'],reference_sha256=original['reference_sha256'],
        variants=records,shared_source=shared))
    print(json.dumps(records),flush=True)


if __name__=='__main__':
    main()
