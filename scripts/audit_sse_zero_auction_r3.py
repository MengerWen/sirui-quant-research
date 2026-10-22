"""Complete post-auction zero-turnover coverage without repeating other layers."""
from concurrent.futures import ProcessPoolExecutor,as_completed
import gzip
import json
import multiprocessing
import os
from pathlib import Path
import runpy
import subprocess

for name in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS','ARROW_NUM_THREADS'):
    os.environ[name]='1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
from algobench.audits.server_inputs import write,sha
from snapshot.sse_orderbook import SSEOrderBook
from audit_sse_native_certification_inputs import DATES
from scan_sse_matching_timestamps_r3 import ROOT,HOT,REPO,canonical_tables
from sse_certification_r2_external import ExternalAudit
from run_sse_certification_r3_power import signature
import certify_sse_native_replay_r2 as r2
from certify_sse_native_replay_r3 import read_projection,merge_projection,R2

Q1={}

def zero_rows(frame):
    return [dict(r,external_last_price=True) for r in frame.to_dict('records')
        if 92500000<=int(r['mdtime'])<93000000 and str(r.get('tradingphasecode')) not in ('1','None','NULL','nan')
        and int(r['numtrades'])==int(r['totalvolumetrade'])==0]

def stock(code):
    frames=tuple(r2.TABLES[t].iloc[r2.INDICES[t].get(code,[])].copy() for t in ('order','trade','cancel'))
    events=canonical_tables(frames,r2.DAY)
    cached=r2.AUCTIONS.get(code,pd.DataFrame()).drop_duplicates()
    if cached.empty or code not in Q1:
        return dict(date=r2.DAY,code=code,counts={},samples=[],blocked='missing_opening_projection')
    cached,alignment=merge_projection(cached,Q1[code],r2.DAY)
    rows=zero_rows(cached)
    audit=ExternalAudit(events,rows,pd.DataFrame(),r2.DAY)
    book=SSEOrderBook()
    audit.consume(-1,signature(book))
    failure=None
    processed=0
    for pos,event in enumerate(events.itertuples(index=False)):
        try:
            book.apply_source_event(event)
        except (ValueError,KeyError) as error:
            failure=f'{type(error).__name__}: {error}'
            break
        processed+=1
        if audit.needs_signature(pos):
            audit.consume(pos,signature(book))
    value=audit.result(processed=processed)
    matched_times=sorted({int(rows[p['index']]['mdtime']) for p in audit.probes if p['kind']=='existence' and p['matched']})
    return dict(date=r2.DAY,code=code,counts=value['counts'],samples=value['samples'][:3],
        matched_mdtimes=matched_times,alignment=alignment,failure=failure)

def main():
    global Q1
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('zero-auction audit requires wenjie')
    audit_path=REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
    audit=json.loads(audit_path.read_text())
    write(ROOT/'opening-zero/identity.json',dict(revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        audit_sha256=sha(audit_path),source_sha256=sha(__file__),selection='native stock-days with zero pre-09:30 trades in completed r3 receipts',
        scope='only normal-phase post-09:25 zero cumulative frames absent from the positive-turnover audit'))
    for day in DATES:
        with gzip.open(ROOT/'receipts'/f'{day}.jsonl.gz','rt') as stream:
            records=[json.loads(line) for line in stream]
        selected=[r['code'] for r in records if not r['snapshot_only'] and r['w4']['forensic']['opening']['actual']['trades']==0]
        if not selected:
            continue
        paths=r2.stage_day(day,audit,HOT)
        r2.load_day(day,paths,R2)
        projection,errors=read_projection(ROOT,'q1',day)
        Q1={c:f for c,f in projection.groupby('code',sort=False)}
        rows=[]
        with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
            for future in as_completed([pool.submit(stock,c) for c in selected]):
                rows.append(future.result())
        r2.save_day(ROOT/'opening-zero'/f'{day}.jsonl.gz',rows)
        r2.remove_day(HOT/day,paths,ROOT/'opening-zero')
        print(json.dumps(dict(event='opening_zero_complete',date=day,stocks=len(rows),projection_errors=errors)),flush=True)

if __name__=='__main__':
    main()
