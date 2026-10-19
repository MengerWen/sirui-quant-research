"""Bind the A-share research scope to reusable superset replay inputs."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import pandas as pd
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import sha, write
from sirui_trading_window import active_monotonic
from sse_original_v2_inputs import ROOT,save_payload,DATES
from sse_original_v2_replay import WORK,strata,feasible_summary,score_v1


def research_stock(market,code):
    code=(code.decode() if isinstance(code,bytes) else str(code)).split('.')[0]
    if len(code)!=6 or not code.isdigit():return False
    if market=='XSHE':return code.startswith(('00','30'))
    if market=='XSHG':return code[:3] in ('600','601','603','605','688','689')
    raise ValueError('unknown exchange')


def selected_receipts(record,work):
    directory=Path(work)/record['market']/record['date']
    included=[];excluded=[]
    for p in sorted(directory.glob('*.json')):
        if len(p.stem)!=6 or not p.stem.isdigit():continue
        row=json.loads(p.read_text())
        if row['input_sha256']!=record['input_sha256']:raise ValueError('stock receipt input identity differs')
        (included if research_stock(record['market'],p.stem) else excluded).append(row)
    if len(included)+len(excluded)!=record['stock_days']:raise ValueError('complete stock receipts required')
    return included,excluded


def run_scope(root=ROOT,work=WORK):
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('research scope admission requires wenjie')
    root,work=Path(root),Path(work);started=active_monotonic()
    original=work/'source-scope-summary.json'
    if not original.exists():shutil.copyfile(work/'summary.json',original)
    source=json.loads(original.read_text());days=source['days']
    if {(r['market'],r['date']) for r in days}!={(m,d) for m in ('XSHE','XSHG') for d in DATES}:raise ValueError('22 source dates required')
    source_archive=save_payload(original,root/'evidence'/('source-scope-'+sha(original)+'.json'),root)
    result=dict(source,schema='original-order-replay-v2-ashare',days=[],scope_source=source_archive)
    for record in days:
        begin=active_monotonic();record=dict(record)
        included,excluded=selected_receipts(record,work)
        scope=dict(version='ashare-v1',implementation_sha256=sha(Path(__file__)),
                   source_stock_days=record['stock_days'],included_stock_days=len(included),excluded_stock_days=len(excluded),
                   excluded_prefix_counts={p:sum(str(r['code']).startswith(p) for r in excluded) for p in sorted({str(r['code'])[:3] for r in excluded})},
                   selected_code_sha256=hashlib.sha256('|'.join(str(r['code']) for r in included).encode()).hexdigest())
        scope_hash=hashlib.sha256(json.dumps(dict(source_input=record['input_sha256'],scope=scope),sort_keys=True).encode()).hexdigest()
        record.update(scope=scope,selection_identity_sha256=scope_hash)
        if excluded:
            pieces=[];payloads=[];directory=work/record['market']/record['date']
            removed_rows=0
            for item in record['payloads']:
                local=directory/Path(item['path']).name
                source_path=local if local.exists() and sha(local)==item['sha256'] else Path(item['path'])
                if sha(source_path)!=item['sha256']:raise ValueError('scope source payload checksum differs')
                frame=pd.read_parquet(source_path)
                keep=frame.code.map(lambda c:research_stock(record['market'],c))
                removed_rows+=int((~keep).sum())
                if keep.all():payloads.append(item);pieces.append(frame)
                elif keep.any():
                    frame=frame.loc[keep].copy();local=directory/('ashare-'+Path(item['path']).name)
                    frame.to_parquet(local,index=False,compression='zstd')
                    payloads.append(save_payload(local,root/'orders-scope'/record['market']/record['date']/scope_hash[:16]/local.name,root));pieces.append(frame)
            frame=pd.concat(pieces,ignore_index=True) if pieces else pd.DataFrame()
            record.update(stock_days=len(included),complete_stock_days=sum(r['status']=='complete' for r in included),
                          failures=[r for r in included if r['status']!='complete'],
                          rule_errors=sum(r.get('rule_errors',0) for r in included),counterexamples=sum(r.get('counterexamples',0) for r in included),
                          counterexample_samples=[s for r in included for s in r.get('counterexample_samples',[])][:30],
                          rule_error_samples=[s for r in included for s in r.get('rule_error_samples',[])][:30],
                          mask={k:sum(r.get('mask',{}).get(k,0) for r in included) for k in ('orders','zero_fill_market','hidden_remainders','own_best','own_best_unrested')},
                          payloads=payloads,order_rows=len(frame),
                          strata=[dict(stratum=s,feasible=feasible_summary(f),v1=score_v1(f)) for s,f in strata(frame)] if len(frame) else [])
            record['scope']['excluded_order_rows']=removed_rows
            del frame,pieces
            __import__('gc').collect()
        record['scope_processing_seconds']=active_monotonic()-begin
        record['replay_seconds']=record['seconds']
        record['seconds']+=record['scope_processing_seconds']
        record['clock']='sum of serial guard active replay and scope-admission clocks'
        write(work/record['market']/record['date']/'summary.json',record)
        result['days'].append(record)
        print(json.dumps({k:record[k] for k in ('market','date','stock_days','complete_stock_days','counterexamples','rule_errors','scope')}),flush=True)
    result['scope_seconds']=active_monotonic()-started
    write(work/'summary.json',result)
    write(work/'scope-summary.json',dict(seconds=result['scope_seconds'],source=source_archive,days=[{k:r[k] for k in ('market','date','scope','selection_identity_sha256','scope_processing_seconds')} for r in result['days']]))
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--root',type=Path,default=ROOT);parser.add_argument('--work',type=Path,default=WORK)
    args=parser.parse_args();run_scope(args.root,args.work)
