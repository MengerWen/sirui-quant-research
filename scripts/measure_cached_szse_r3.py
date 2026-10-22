"""Same-host prestate control using only an already complete XSHE raw cache."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
from algobench.audits.server_inputs import write,sha
from audit_sse_native_certification_inputs import read_verified,CacheIntegrityError
from scan_sse_matching_timestamps_r3 import ROOT,HOT,canonical_tables
from certify_sse_native_replay_r2 import remove_day
import measure_sse_production_r3 as speed

def main():
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('cached SZSE control requires wenjie')
    source=Path('/home/wenjie/hdd-store/outputs/sirui/sse-reconstructed-seq-20261010/szse-input')
    manifests={t:source/(t+'-complete.json') for t in ('order','trade','cancel')}
    output=ROOT/'speed/szse-comparison.json'
    if not all(p.exists() for p in manifests.values()):
        write(output,dict(status='no_complete_cached_three_tables',queries=0));return
    values={t:json.loads(p.read_text()) for t,p in manifests.items()}
    if any(v['date']!='2026-06-30' or v['market']!='XSHE' for v in values.values()):raise ValueError('cached control date/market differs')
    if not all(Path(p['path']).exists() for v in values.values() for p in v['files']):
        write(output,dict(status='incomplete_cached_three_tables',queries=0));return
    directory=HOT/'szse-control';directory.mkdir(parents=True,exist_ok=False)
    paths={t:[] for t in manifests}
    first=speed.scope_sample()
    for table,value in values.items():
        for item in value['files']:
            original,method=read_verified(item,HOT)
            target=directory/(table+'-'+Path(item['path']).name)
            shutil.copyfile(original,target)
            if sha(target)!=item['sha256']:raise CacheIntegrityError('SZSE staged page identity differs')
            paths[table].append(target)
    staged=speed.scope_sample()
    frames=[pd.concat([pd.read_parquet(p) for p in paths[t]],ignore_index=True) for t in ('order','trade','cancel')]
    speed.EVENTS=canonical_tables(frames,'2026-06-30')
    speed.EVENTS=speed.EVENTS.loc[speed.EVENTS.code.str.startswith(('00','30'))].reset_index(drop=True)
    del frames
    speed.INDICES=speed.EVENTS.groupby('code',sort=False).indices
    codes=sorted(speed.INDICES,key=lambda c:(-len(speed.INDICES[c]),c))
    prepared=speed.scope_sample()
    speed.EXPECT_SSE=False
    result=speed.measured_phase('2026-06-30',codes,'prestate',ROOT/'speed/szse-control')
    write(output,dict(status='measured',date='2026-06-30',queries=0,scope='build_event_prestate accelerated=True only',
        sources={t:dict(path=str(p),sha256=sha(p),files=len(values[t]['files'])) for t,p in manifests.items()},
        staging_wall_seconds=staged['wall']-first['wall'],staging_cpu_seconds=staged['cpu']-first['cpu'],
        preparation_wall_seconds=prepared['wall']-staged['wall'],preparation_cpu_seconds=prepared['cpu']-staged['cpu'],
        scheduling='descending event count proxy; no SSE historical stock costs apply to XSHE',
        jit_cache='existing runtime cache retained; no claim of cold compilation',
        actual_accelerated_stock_days=sum(r['actual_accelerated'] is True for r in result['stocks']),
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        result={k:v for k,v in result.items() if k!='stocks'}))
    speed.EVENTS=speed.INDICES=None
    remove_day(directory,paths,ROOT/'speed/szse-control')

if __name__=='__main__':main()
