"""用Z/R/A三个公开来源的八种组合拆分单日定义差。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import itertools
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
import algobench.audits.visible_g1 as B
from visible_g1_audit_common import prepare, evaluate
from algobench.audits.visible_factors import read_receipt, save_receipt, reference_values
from algobench.audits.comparison import error_summary
from algobench.audits.server_inputs import ROOT

OUTPUT = MODE = V2_RESULTS = None
COLUMNS = ()
IDENTITY = V2_IDENTITY = None


def source_tables(raw, visible, switches):
    """每个开关只改其公开来源；纯成交原属性保留用于来源对照。"""
    order, trade, cancel = raw
    order, cancel = order.copy(), cancel.copy()
    facts = visible.classifications.set_index('order_id')
    if 'Z' in switches:
        ids = facts.index[facts.label.eq('Z') & facts.automatic]
        order = order.loc[~order.order_id.isin(ids)].copy()
        cancel = cancel.loc[~cancel.order_id.isin(ids)].copy()
    if 'R' in switches:
        remainder = facts.loc[facts.label.str.startswith('R') & facts.automatic]
        selected = order.order_id.isin(remainder.index)
        order.loc[selected, 'qty'] = order.loc[selected, 'order_id'].map(remainder.visible_quantity).to_numpy(np.int64)
        removed = remainder.removed_cancel_seq.dropna().astype('int64')
        cancel = cancel.loc[~cancel.seq.isin(removed)].copy()
    if 'A' in switches:
        published = facts.loc[facts.has_visible_add]
        selected = order.order_id.isin(published.index)
        order.loc[selected, 'ord_type'] = 'L'
        order.loc[selected, 'price'] = order.loc[selected, 'order_id'].map(published.resting_price_tick).to_numpy(float)/10000
    return order, trade, cancel


def native_depth(tables):
    events = B.events_from_tables(*tables, B.CONFIG, continuous_only=False, passthrough_vendor_side=True)
    from algobench.depth_match_panel import project_depth_match_events
    from algobench.depth_match_factors import aggregate_depth_match
    values, _ = aggregate_depth_match(project_depth_match_events(events))
    return {c:float(values[c]) for c in COLUMNS}


def worker(code):
    start, cpu = time.perf_counter(), time.process_time()
    raw = [B.TABLES[t].iloc[B.INDICES[t].get(code, [])] for t in ('order','trade','cancel')]
    begin = time.perf_counter()
    visible = B.szse_visible_tables(*raw, day=B.DAY, capture_price_context=True)
    transform_seconds = time.perf_counter()-begin
    outputs, phases = {}, {}
    for bits in itertools.product((0,1), repeat=3):
        name = ''.join(map(str,bits))
        switches = {s for s,b in zip('ZRA', bits) if b}
        tables = source_tables(raw, visible, switches)
        begin = time.perf_counter()
        if MODE == 'depth':
            output = native_depth(tables)
        else:
            output = dict(zip(B.COLUMNS, evaluate(code, 'original', tables_override=tables)['values']))
        outputs[name] = [float(output[c]) for c in COLUMNS]
        phases[name] = time.perf_counter()-begin
        if MODE == 'g1':
            print(json.dumps(dict(code=code,mode=MODE,combination=name,seconds=phases[name])),flush=True)
    if MODE == 'depth':
        policy = B.VisibleCandidatePolicy(visible, day=B.DAY, code=code, metadata=B.METADATA[code])
        tables = policy.replay_order(visible.order), visible.trade, visible.cancel
        final = native_depth(tables)
        events = B.events_from_tables(*tables, B.CONFIG, continuous_only=False, passthrough_vendor_side=True)
        depth, _ = B.visible_depth_values(events, visible)
        final.update(depth)
        outputs['v2'] = [float(final[c]) for c in COLUMNS]
    else:
        final = read_receipt(V2_RESULTS/f'{code}.json.gz')
        if final['code'] != code or final['status'] != 'complete' or final['identity_sha256'] != V2_IDENTITY:
            raise ValueError('requires completed v2 stock receipt')
        outputs['v2'] = final['values']
    result = dict(code=code, status='complete', identity_sha256=IDENTITY, values=outputs, phases=phases,
                  transform_seconds=transform_seconds, wall_seconds=time.perf_counter()-start,
                  cpu_seconds=time.process_time()-cpu, new_queries=0, persisted_detail_rows=0)
    save_receipt(OUTPUT/f'{code}.json.gz', result)
    print(json.dumps(dict(code=code, mode=MODE, seconds=result['wall_seconds'])), flush=True)
    return result


def attribution_summary(records, reference):
    codes = [r['code'] for r in records]
    values = {name:np.array([r['values'][name] for r in records],float) for name in records[0]['values']}
    contributions = {s:np.zeros_like(values['000']) for s in 'ZRA'}
    for permutation in itertools.permutations(range(3)):
        bits = [0,0,0]
        old = '000'
        for position in permutation:
            bits[position] = 1
            new = ''.join(map(str,bits))
            contributions['ZRA'[position]] += (values[new]-values[old])/6
            old = new
    residual = values['v2']-values['111']
    output = []
    for i,column in enumerate(COLUMNS):
        original = reference.loc[codes,column].to_numpy(float)
        base = error_summary(original,values['v2'][:,i],scale_reference=reference[column])
        scale = base['scale']
        baseline_bridge = values['000']-reference.loc[codes,list(COLUMNS)].to_numpy(float)
        for source, matrix in {**contributions,'P_and_public_entry_residual':residual,
                               'native_implementation_baseline_residual':baseline_bridge}.items():
            delta = matrix[:,i]
            finite = np.isfinite(original) & np.isfinite(delta)
            error = np.abs(delta[finite])/np.maximum(np.abs(original[finite]),scale)
            positions = np.flatnonzero(finite)
            maximum = int(positions[np.argmax(error)]) if len(error) else None
            output.append(dict(column=column, source=source, stocks=len(codes), finite=int(finite.sum()),
                affected_fraction=float(np.mean(finite & (delta != 0))) if finite.any() else None, scale=scale,
                p99=float(np.quantile(error,.99)) if len(error) else None,
                maximum=float(error.max()) if len(error) else None,
                maximum_code=codes[maximum] if maximum is not None else None,
                unattributable_stock_days=int(np.count_nonzero(~finite)),
                total_missing_changes_000_to_v2=int(np.count_nonzero(np.isfinite(values['000'][:,i]) != np.isfinite(values['v2'][:,i])))))
    return output


def main():
    global OUTPUT, MODE, V2_RESULTS, COLUMNS, IDENTITY, V2_IDENTITY
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode', choices=('depth','g1'), required=True)
    p.add_argument('--workers', type=int, choices=(4,8,16), default=16)
    p.add_argument('--v2-results', type=Path)
    p.add_argument('--price-reference', type=Path, required=True)
    p.add_argument('--sample', type=Path, required=True)
    p.add_argument('--runtime-cache', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        p.error('requires wenjie')
    MODE, OUTPUT, V2_RESULTS = args.mode, args.output, args.v2_results
    if MODE == 'g1' and V2_RESULTS is None:
        p.error('G1 attribution requires the accepted v2 stock receipts')
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if MODE == 'depth':
        table = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-decisions-v4.csv')
        COLUMNS = tuple(c for c in table.column if c.startswith('dm') and not c.startswith(('dm03','dm04')))
    else:
        COLUMNS = tuple(pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-visible-g1-v2-definitions.csv').column)
    reference, sources = reference_values(COLUMNS)
    activity = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv', dtype={'code':str})
    price_ref = json.loads(args.price_reference.read_text())
    price = pd.read_parquet(price_ref['reference']['path']).set_index('code')
    available = sorted((set(activity.code) & set(price.index[price.band_status.eq('known')]) & set(reference.index))-{'302132'})
    codes = available if MODE == 'depth' else [r['code'] for r in read_receipt(args.sample)['records']]
    identity = prepare(codes,price_reference=args.price_reference,sample=args.sample,runtime_cache=args.runtime_cache)
    identity.update(mode=MODE,columns=COLUMNS,codes=sorted(codes),reference_sources=sources,
                    script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    identity['algorithm_tree_sha256'] = subprocess.check_output(['git','rev-parse','HEAD:因子/algobench/src/algobench'],text=True).strip()
    if MODE == 'g1':
        accepted = read_receipt(V2_RESULTS/'complete.json.gz')
        if accepted['status'] != 'passed' or accepted['mode'] != 'v2' or tuple(accepted['identity']['columns']) != COLUMNS:
            raise ValueError('requires accepted 270-column v2 results')
        for key in ('sources','parameters_sha256','price_reference_sha256','runtime_cache_sha256','algorithm_tree_sha256'):
            if accepted['identity'][key] != identity[key]:
                raise ValueError('v2 and source attribution identities differ: '+key)
        V2_IDENTITY = identity['v2_identity_sha256'] = accepted['identity_sha256']
    stable = {key:value for key,value in identity.items() if key not in ('read_seconds','code_revision')}
    IDENTITY = hashlib.sha256(json.dumps(stable,sort_keys=True).encode()).hexdigest()
    save_receipt(OUTPUT/'inputs.json.gz',dict(identity_sha256=IDENTITY,**identity))
    counts = activity.set_index('code').N
    codes.sort(key=lambda c:int(counts[c]),reverse=True)
    pending = []
    for code in codes:
        path = OUTPUT/f'{code}.json.gz'
        if path.exists():
            prior = read_receipt(path)
            if prior.get('identity_sha256') != IDENTITY or prior['status'] != 'complete':
                raise ValueError('source attribution resume identity differs: '+code)
        else:
            pending.append(code)
    start = time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers,mp_context=multiprocessing.get_context('fork')) as pool:
        futures = {pool.submit(worker,code):code for code in pending}
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as error:
                print(json.dumps(dict(code=futures[future],status='runtime_error',error_type=type(error).__name__,error=str(error))),flush=True)
                for task in futures:
                    task.cancel()
                raise
    records = [read_receipt(OUTPUT/f'{code}.json.gz') for code in codes]
    summary = dict(status='complete',mode=MODE,identity=identity,stock_days=len(codes),columns=COLUMNS,
        identity_sha256=IDENTITY,resumed_stock_days=len(codes)-len(pending),
        attribution=attribution_summary(records,reference),compute_seconds=time.perf_counter()-start,
        cpu_seconds=sum(r['cpu_seconds'] for r in records),new_queries=0,persisted_detail_rows=0,
        method='Z/R/A八种组合；三个来源的有符号Shapley增量取六个开关顺序的均值；纯成交定义和公开进场时点记入单独残差；原值截面尺度沿用G0')
    save_receipt(OUTPUT/'complete.json.gz',summary)
    print(json.dumps({k:summary[k] for k in ('status','mode','stock_days','compute_seconds','cpu_seconds')}),flush=True)


if __name__ == '__main__':
    main()
