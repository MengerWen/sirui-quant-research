"""Immutable day artifacts, exact identities, gates and approval validation."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

import numpy as np
import pandas as pd

from .depth_match_registry import depth_match_columns, depth_match_registry_hash, stable_hash
from .exchange_observability import require_identified_sse_panel

ROOT=Path(__file__).resolve().parents[4]


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def file_hash(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def json_safe(value):
    if isinstance(value,dict): return {str(k):json_safe(v) for k,v in value.items()}
    if isinstance(value,(tuple,list)): return [json_safe(v) for v in value]
    if isinstance(value,(float,np.floating)) and not math.isfinite(value): return None
    if isinstance(value,np.generic): return value.item()
    if isinstance(value,Path): return str(value)
    return value


def atomic_json(path,value):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(f'.{path.name}.{uuid4().hex}.tmp')
    tmp.write_text(json.dumps(json_safe(value),ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    os.replace(tmp,path)


def read_json(path): return json.loads(Path(path).read_text(encoding='utf-8'))


def exact_checkout(revision,root=ROOT):
    if not re.fullmatch('[0-9a-f]{40}',revision): raise ValueError('full revision required')
    head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True).strip()
    dirty=subprocess.check_output(['git','status','--porcelain=v1'],cwd=root,text=True).strip()
    if head!=revision or dirty: raise ValueError('exact revision and clean checkout required')
    return head


def validate_dates(dates,*,benchmark):
    dates=tuple(dates)
    if benchmark:
        if dates!=('2026-04-01',): raise ValueError('benchmark date must be 2026-04-01')
    elif (len(dates)!=601 or dates!=tuple(sorted(set(dates))) or dates[0]!='2024-01-02'
          or dates[-1]!='2026-06-30' or [sum(d.startswith(y) for d in dates) for y in ('2024','2025','2026')]!=[242,243,116]):
        raise ValueError('full history requires the accepted 601-day calendar')
    return dates


def validate_panel(panel,diagnostics,identity):
    columns=depth_match_columns(); codes=tuple(identity['codes']); day=identity['date']
    if not codes or codes!=tuple(sorted(set(codes))): raise ValueError('invalid universe')
    if tuple(panel.columns)!=('date','code',*columns): raise ValueError('24-column contract differs')
    if panel.duplicated(['date','code']).any() or set(panel.date)!={day} or tuple(panel.code)!=codes:
        raise ValueError('incomplete or duplicate stock keys')
    if panel[['date','code']].to_dict('records')!=diagnostics[['date','code']].to_dict('records'):
        raise ValueError('diagnostic keys differ')
    require_identified_sse_panel(diagnostics)
    x=panel[list(columns)].to_numpy(float)
    if np.isinf(x).any() or np.any(x[np.isfinite(x)]<0) or np.any(x[np.isfinite(x)]>1+1e-14):
        raise ValueError('factor range violation')
    d=diagnostics
    if not np.array_equal(d.N,d.buy_orders+d.sell_orders) or (d.N<0).any():
        raise ValueError('denominator conservation failure')
    for c in columns:
        side=c.rsplit('_',1)[1]; observable=d[c+'__observable'].to_numpy(float)
        unknown=d[c+'__unknown'].to_numpy(float); count=d[side+'_orders'].to_numpy(float)
        num=d[c+'__numerator'].to_numpy(float); N=d.N.to_numpy(float)
        if np.any(observable<0) or np.any(unknown<0) or not np.array_equal(observable+unknown,count):
            raise ValueError('observability conservation failure')
        if np.any(num<0) or np.any(num>observable+1e-12): raise ValueError('numerator range violation')
        expected=np.divide(num,N,out=np.full(len(N),np.nan),where=N>0)
        expected[(count>0)&(observable==0)]=np.nan
        if not np.allclose(panel[c],expected,rtol=1e-12,atol=1e-14,equal_nan=True):
            raise ValueError('factor numerator/denominator mismatch')
    for side in ('buy','sell'):
        exact=panel[f'dm01_exact_{side}'].to_numpy(float)
        for name in ('dm02_confirmed','dm03_price_room','dm04_price_cap','dm07_fresh_match','dm08_adaptive_repeat','dm11_recent','dm12_persistent'):
            if np.any(panel[f'{name}_{side}'].to_numpy(float)>exact+1e-14): raise ValueError('factor inclusion failure')
        room=f'dm03_price_room_{side}';cap=f'dm04_price_cap_{side}'
        known=(d[room+'__unknown']==0)&(d[cap+'__unknown']==0)
        if not np.allclose((panel[room]+panel[cap])[known],panel[f'dm01_exact_{side}'][known],atol=1e-14,rtol=1e-12,equal_nan=True):
            raise ValueError('price room/cap partition differs')


def commit_day(root,identity,panel,diagnostics,telemetry):
    root=Path(root)
    if root.exists(): raise FileExistsError(root)
    validate_panel(panel,diagnostics,identity)
    if telemetry.get('failed_stocks',0)!=0: raise ValueError('failed workers')
    staging=root.with_name(f'.{root.name}.{uuid4().hex}.pending'); staging.mkdir(parents=True)
    panel.to_parquet(staging/'factors.parquet',index=False)
    diagnostics.to_parquet(staging/'diagnostics.parquet',index=False)
    atomic_json(staging/'telemetry.json',telemetry)
    components={name:file_hash(staging/name) for name in ('factors.parquet','diagnostics.parquet','telemetry.json')}
    manifest=dict(status='complete',identity=identity,rows=len(panel),components=components)
    atomic_json(staging/'manifest.json',manifest)
    validate_day(staging,identity)
    atomic_json(staging/'COMPLETE.json',{'manifest_sha256':file_hash(staging/'manifest.json')})
    os.replace(staging,root)
    return manifest


def validate_day(root,expected_identity=None):
    root=Path(root); m=read_json(root/'manifest.json')
    if m['status']!='complete' or (expected_identity is not None and m['identity']!=expected_identity):
        raise ValueError('day identity differs')
    if m['identity']['registry_hash']!=depth_match_registry_hash(): raise ValueError('registry hash differs')
    if set(m['components'])!={'factors.parquet','diagnostics.parquet','telemetry.json'}: raise ValueError('missing components')
    for name,h in m['components'].items():
        if file_hash(root/name)!=h: raise ValueError('artifact hash mismatch')
    panel=pd.read_parquet(root/'factors.parquet'); d=pd.read_parquet(root/'diagnostics.parquet')
    validate_panel(panel,d,m['identity'])
    if len(panel)!=m['rows']: raise ValueError('row count differs')
    return m


def validate_run(root,revision=None,config_hash=None):
    root=Path(root); m=read_json(root/'run_manifest.json')
    validate_dates(m['dates'],benchmark=m['benchmark'])
    if m['status']!='complete' or m['columns']!=list(depth_match_columns()): raise ValueError('incomplete panel run')
    if revision is not None and revision!=m['revision']: raise ValueError('revision differs')
    if config_hash is not None and config_hash!=m['config_hash']: raise ValueError('config hash differs')
    if set(m['day_manifests'])!=set(m['dates']): raise ValueError('day inventory differs')
    for day in m['dates']:
        path=root/'days'/day
        if file_hash(path/'manifest.json')!=m['day_manifests'][day]: raise ValueError('day manifest hash mismatch')
        d=validate_day(path)
        if d['identity']['date']!=day or d['identity']['revision']!=m['revision'] or d['identity']['config_hash']!=m['config_hash']:
            raise ValueError('day source identity differs')
        if read_json(path/'COMPLETE.json')!={'manifest_sha256':file_hash(path/'manifest.json')}:
            raise ValueError('completion marker differs')
    return m


def gate_state(*,business,correctness,wall):
    if not business: return 'business_failed'
    if not correctness or wall is None or not math.isfinite(wall) or wall<0: return 'correctness_failed'
    return 'awaiting_human_approval' if wall<=30. else 'performance_failed'


def require_approval(gate_path,record_path,*,revision,config):
    if not gate_path or not record_path: raise ValueError('explicit human approval record and gate required')
    gate=read_json(gate_path); record=read_json(record_path)
    expected=dict(revision=revision,registry_hash=depth_match_registry_hash(),resource_hash=stable_hash(config['runtime']),
                  gate_sha256=file_hash(gate_path),date_range=config['date_range'])
    if (gate.get('status')!='awaiting_human_approval' or gate.get('revision')!=revision or
        gate.get('registry_hash')!=expected['registry_hash'] or gate.get('resource_hash')!=expected['resource_hash']):
        raise ValueError('approved gate identity differs')
    if (gate.get('business_complete') is not True or gate.get('correctness_passed') is not True
        or gate.get('performance_passed') is not True or gate_state(business=True,correctness=True,
            wall=gate.get('panel_command_wall_seconds'))!='awaiting_human_approval'):
        raise ValueError('gate has not passed complete correctness and performance')
    sealed=read_json(Path(gate_path).parent/'RUN_SEAL.json')
    if sealed.get('status')!='awaiting_human_approval' or sealed.get('result_hash')!=file_hash(Path(gate_path).parent/'DM_RESULT.json'):
        raise ValueError('approved gate is not sealed')
    if not record.get('approved') or not record.get('source') or not record.get('approved_at') or not record.get('approved_by'):
        raise ValueError('human approval provenance required')
    if any(record.get(k)!=v for k,v in expected.items()): raise ValueError('approval binding differs')
    if datetime.fromisoformat(record['approved_at']).tzinfo is None: raise ValueError('approval timestamp requires timezone')
    return record
