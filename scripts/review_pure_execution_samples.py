"""Read-only, bounded pure-execution diagnostics on wenjie's certified v6 input."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import time

import run_sse_visible_substitution_acceptance as prior
from algobench.audits.server_inputs import sha, write
from algobench.audits.visible_factors import read_receipt

common = prior.common
REFERENCE = Path('/home/wenjie/hdd-store/outputs/sirui/open5m-queue-f16-dm-20261021/market/full.json.gz')
MEMBERS = ('f40_iceberg_c', 'f13_refresh_c', 'f33_bbofollow_c',
    'f42_bq_own_targetrepair_c', 'f42_bq_opp_targetrepair_c',
    'f16_priorityworse_c', 'f16_queueimp_same_c', 'f36_escalate_c',
    'f42_bq_own_c', 'f45_spread_wid_c', 'f47_voljump_c')


def inspect(output):
    import numpy as np
    import pandas as pd
    from algobench.audits.server_inputs import OLD
    started = time.perf_counter()
    certified = read_receipt(Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-factor-contract-20261016/G0-sample.json.gz'))
    if certified['status'] != 'passed':
        raise ValueError('STOP_CERTIFIED_CACHE_MANIFEST_NOT_PASSED')
    manifests = {}
    for table in ('order', 'trade', 'cancel'):
        path = OLD/'szse-input'/(table+'-complete.json')
        if sha(path) != certified['sources'][table]['sha256']:
            raise ValueError('STOP_CERTIFIED_CACHE_MANIFEST_HASH_MISMATCH: '+str(path))
        manifests[table] = json.loads(path.read_text())
    items = [item for manifest in manifests.values() for item in manifest['files']]
    def verify(item):
        if sha(item['path']) != item['sha256']:
            raise ValueError('STOP_CERTIFIED_CACHE_SHARD_HASH_MISMATCH: '+item['path'])
        return dict(path=item['path'], sha256=item['sha256'], bytes=Path(item['path']).stat().st_size)
    with ThreadPoolExecutor(max_workers=16) as pool:
        checked = list(pool.map(verify, items))
    reference = prior.read_acceptance_receipt(REFERENCE)
    columns = reference['identity']['columns']
    rows = [r for r in reference['records'] if r['status']=='completed' and r['code']!='000725']
    values = {v: np.array([r['values'][v] for r in rows], float) for v in ('native','px','act')}
    codes = np.array([r['code'] for r in rows])
    reasons = {code:['fixed'] for code in ('000001','300750','002407','300577')}
    ranks = []
    for member in MEMBERS:
        for side in ('buy','sell'):
            column = next(c for c in columns if c.startswith(member+'__side_'+side+'__'))
            j = columns.index(column)
            native, public = values['native'][:,j], values['px'][:,j]
            finite = np.isfinite(native) & np.isfinite(public)
            scale = np.median(np.abs(native[finite]))
            if not scale:
                positive = np.abs(native[finite & (native!=0)])
                scale = np.median(positive) if len(positive) else 1.
            relative = np.where(finite, np.abs(public-native)/np.maximum(np.abs(native),scale), -1.)
            order = np.lexsort((codes,-relative))
            candidates = [dict(code=str(codes[k]),relative=float(relative[k])) for k in order[:20]]
            code = candidates[0]['code']
            reasons.setdefault(code,[]).append(column+': maximum relative difference')
            ranks.append(dict(column=column,candidates=candidates))
    activity = pd.read_csv(common.ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv',dtype={'code':str}).set_index('code').N
    for member in ('f40_iceberg_c','f45_spread_wid_c','f47_voljump_c'):
        js = [columns.index(c) for c in columns if c.startswith(member+'__side_')]
        diffs = []
        for j in js:
            native, public = values['native'][:,j],values['px'][:,j]
            scale = np.nanmedian(np.abs(native))
            if not scale:
                positive = np.abs(native[np.isfinite(native)&(native!=0)])
                scale = np.median(positive) if len(positive) else 1.
            diffs.append(np.abs(public-native)/np.maximum(np.abs(native),scale))
        diff = np.nanmean(diffs,axis=0)
        n = activity.reindex(codes).to_numpy(float)
        eligible = np.isfinite(diff)&np.isfinite(n)&(n>=np.nanquantile(n,.75))&~np.isin(codes,list(reasons))
        center = np.nanmedian(diff[eligible])
        k = min(np.flatnonzero(eligible),key=lambda k:(abs(diff[k]-center),str(codes[k])))
        reasons[str(codes[k])] = [member+': activity >= market P75; nearest median difference among eligible stocks']
    selected = [dict(code=code,reasons=why,orders=int(activity.loc[code])) for code,why in sorted(reasons.items())]
    result = dict(reference=str(REFERENCE),reference_sha256=sha(REFERENCE),columns=columns,
        selected=selected,replacement_ranks=ranks,certified_shards=checked,
        fields={k:v.get('fields') for k,v in manifests.items()},
        inspection_seconds=time.perf_counter()-started,
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip())
    write(output/'selection.json',result)
    print(json.dumps(dict(selected=selected,shards=len(checked),bytes=sum(r['bytes'] for r in checked)),ensure_ascii=False),flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--mode',choices=('inspect',),default='inspect')
    args = parser.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        parser.error('Only the wenjie account is authorized')
    args.output.mkdir(parents=True,exist_ok=True)
    inspect(args.output)


if __name__=='__main__':
    main()
