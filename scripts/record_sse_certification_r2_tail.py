"""Observe a continuous five-minute tail and verify two-day result identity."""
from __future__ import annotations
from collections import deque
import gzip
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from sirui_trading_window import active_monotonic
from algobench.audits.server_inputs import write,sha
from fetch_sse_certification_r2_snapshots import ROOT


def usage(path):
    return int(dict(line.split() for line in path.read_text().splitlines())['usage_usec'])/1e6


def scientific_records(path):
    with gzip.open(path,'rt') as stream:
        rows=[json.loads(line) for line in stream]
    for row in rows:
        row.pop('wall_seconds',None);row.pop('cpu_seconds',None)
    return sorted(rows,key=lambda r:r['code'])


def run():
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('resource evidence requires wenjie')
    target=ROOT/'resource-tail'
    (target/'supplement').mkdir(parents=True,exist_ok=True)
    catalog=ROOT/'supplement/catalog.json'
    copied=target/'supplement/catalog.json'
    if copied.exists() and sha(copied)!=sha(catalog):
        raise ValueError('resource-tail input catalog differs')
    copied.write_bytes(catalog.read_bytes())
    reused=0
    saved=target/'resume-receipt.json'
    if saved.exists():
        receipt=json.loads(saved.read_text())
        data=Path(receipt['path']).read_bytes()
        if hashlib.sha256(data).hexdigest()!=receipt['sha256']:
            raise ValueError('resource resume receipt hash differs')
        accepted=[json.loads(line) for line in gzip.decompress(data).decode().splitlines()]
        primary={r['code']:r for r in scientific_records(ROOT/'receipts/2026-06-01.jsonl.gz')}
        for record in accepted:
            scientific=dict(record);scientific.pop('wall_seconds',None);scientific.pop('cpu_seconds',None)
            if scientific!=primary[record['code']]:
                raise ValueError('resource resume scientific fields differ')
        checkpoint=target/'checkpoints/2026-06-01.jsonl.gz'
        if not checkpoint.exists():checkpoint.write_bytes(data)
        reused=len(accepted)
    control=next(line.split(':',2)[2].strip() for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0:'))
    cpu_file=Path('/sys/fs/cgroup')/control.lstrip('/')/'cpu.stat'
    samples=deque(maxlen=620)
    started=active_monotonic()
    samples.append((started,usage(cpu_file)))
    command=[sys.executable,str(Path(__file__).with_name('certify_sse_native_replay_r2.py')),
        '--root',str(target),'--dates','2026-06-01','2026-06-30','--workers','16']
    child=subprocess.Popen(command)
    while child.poll() is None:
        samples.append((active_monotonic(),usage(cpu_file)))
        try:
            child.wait(timeout=.5)
        except subprocess.TimeoutExpired:
            pass
    samples.append((active_monotonic(),usage(cpu_file)))
    if child.returncode:
        raise RuntimeError('resource-tail replay failed: '+str(child.returncode))
    end=samples[-1]
    begin=next((row for row in samples if row[0]>=end[0]-300),samples[0])
    duration=end[0]-begin[0]
    if duration<299:
        raise ValueError('continuous tail observation does not cover five minutes')
    matches=[]
    for day in ('2026-06-01','2026-06-30'):
        original=scientific_records(ROOT/'receipts'/f'{day}.jsonl.gz')
        repeated=scientific_records(target/'receipts'/f'{day}.jsonl.gz')
        if original!=repeated:
            raise ValueError('resource-tail scientific result differs: '+day)
        matches.append(dict(date=day,stock_days=len(original),exact_equal=True,
            scientific_sha256=hashlib.sha256(json.dumps(original,sort_keys=True).encode()).hexdigest()))
    result=dict(scope='two-day same-input certification replay; separate from primary denominators',
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        wall_seconds=end[0]-started,tail_window_seconds=duration,tail_cpu_seconds=end[1]-begin[1],
        tail_average_cores=(end[1]-begin[1])/duration,tail_utilization_of_16=(end[1]-begin[1])/duration/16,
        sample_interval_seconds=.5,comparisons=matches,
        primary_scope_unchanged=True,new_doris_queries=0,reused_signed_stock_receipts=reused,
        hot_root_absent=not Path('/tmp/wenjie-sse-native-certification-r2-20261022').exists())
    write(ROOT/'delivery/resource-tail.json',result)
    write(target/'resource-tail.json',result)
    print(json.dumps(result),flush=True)


if __name__=='__main__':
    run()
