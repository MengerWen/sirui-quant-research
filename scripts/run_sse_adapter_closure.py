"""wenjie 认证深市缓存上的公开适配器收尾；不取数、不生产。"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path

import run_sse_adapter_acceptance as a
from run_sse_visible_substitution_acceptance import native_worker, read_acceptance_receipt

np, pd, common = a.np, a.pd, a.common
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-adapter-closure-20261023')
R2 = Path('/home/wenjie/hdd-store/outputs/sirui/open5m-queue-f16-dm-20261021/market/full.json.gz')
V5 = Path('/home/wenjie/hdd-store/outputs/sirui/sse-priorityworse-union-attribution-20261022/market-final/full.json.gz')


def exact(x, y):
    x, y = np.asarray(x, float), np.asarray(y, float)
    return (x.view(np.uint64) == y.view(np.uint64)) | (np.isnan(x) & np.isnan(y))


def references():
    result = {}
    for label, path, expected in (
        ('r2', R2, '620cbf9350f04c0aa59dc1f67e981ae55f18a82d8891ca72480fab458d06e05d'),
        ('v5', V5, '310bdec02e09e6f50d874022341424f62f5d8ca1eb11ac020bf605ec0642ffa0')):
        a.checked_path(path, expected)
        value = read_acceptance_receipt(path)
        columns = value['identity']['columns']
        vectors = {}
        for row in value['records']:
            if 'values' not in row:
                continue
            data = row['values']
            if row.get('variant'):
                vectors[(row['code'], row['variant'])] = dict(zip(columns, data)) if not isinstance(data, dict) else data
            elif 'native' in data:
                for variant, vector in data.items():
                    vectors[(row['code'], variant)] = dict(zip(columns, vector))
        result[label] = dict(path=str(path), sha256=expected, columns=columns, vectors=vectors)
    return result


def regression(args):
    identity = common.prepare(codes=list(a.source.NATIVE_CODES))
    refs = references()
    rows, timing = a.pool_run(native_worker, a.source.NATIVE_CODES, budget=args.budget)
    for row in rows:
        if row['status'] != 'completed':
            continue
        values = row.pop('values')
        row['comparisons'] = {}
        for label, ref in refs.items():
            expected = ref['vectors'][(row['code'], 'native')]
            columns = ref['columns']
            missing = sorted(set(columns)-set(values))
            if missing:
                raise ValueError('原生输出缺少参考列: '+str(missing))
            x, y = ([expected[c] for c in columns], [values[c] for c in columns])
            ok = exact(x, y)
            row['comparisons'][label] = dict(columns=len(columns), changed=int((~ok).sum()),
                changed_columns=[c for c, good in zip(columns, ok) if not good],
                reference_sha256=a.digest(np.asarray(x,float)), current_sha256=a.digest(np.asarray(y,float)))
        print(json.dumps(dict(code=row['code'], comparisons=row['comparisons'])), flush=True)
    old = a.read_receipt(a.ROOT/'regression.json.gz')
    impacts = pd.read_csv(a.REPO/'reports/2026-10/2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/native-reference-comparisons.csv')
    affected = set(impacts.loc[impacts.bitwise_changed_stock_days.gt(0), 'column'])
    mapping = [dict(code=r['code'], column=c, in_decision_impact=c in affected)
        for r in old['records'] for c in r.get('changed_columns', [])]
    pd.DataFrame(mapping).to_csv(ROOT/'old-472-mapping.csv',index=False)
    a.write(ROOT/f'regression-{args.label}.json',dict(revision=a.revision(),identity=identity,
        references={k:{n:v for n,v in r.items() if n!='vectors'} for k,r in refs.items()},
        records=rows,timing=timing,old_mapping=dict(total=len(mapping),
            inside=sum(r['in_decision_impact'] for r in mapping),outside=sum(not r['in_decision_impact'] for r in mapping))))


def diagnose(args):
    common.prepare(codes=args.codes)
    common.ENGINE.config = replace(common.ENGINE.config,replay_options=a.source.REPLAY)
    a.FAKE = {c:str(600000+i) for i,c in enumerate(args.codes)}
    records = []
    for code in args.codes:
        raw = a.szse_raw(code)
        a.Q[int(raw[0].channel_no.iloc[0])] = a.TruthClock(raw, a.publication(code)['frames'])
        s,h,*rest = a.loop_inputs(code)
        samples = []
        for table,x,y in [('pre',s.event_prestate,h.event_prestate),
            ('post',s.event_prestate.attrs['szse_post_state_frame'].frame,h.event_prestate.attrs['szse_post_state_frame'].frame)]:
            for col in ('price_level_qty_pre','price_tick','qty_ahead_pre'):
                xx,yy=x.reset_index(drop=True),y.reset_index(drop=True)
                if len(xx)!=len(yy): continue
                mask=xx[col].astype('string').fillna('NA').ne(yy[col].astype('string').fillna('NA'))
                cols=[c for c in ('seq','event_leg','action_order_id','action_side','price_tick',
                    'trade_price_tick','price_level_qty_pre','qty_ahead_pre','best_bid_tick_pre','best_ask_tick_pre',
                    'bid_prices_topn_pre','bid_qty_topn_pre','ask_prices_topn_pre','ask_qty_topn_pre') if c in xx]
                for i in np.flatnonzero(mask)[:2]:
                    samples.append(dict(table=table,column=col,S=xx.loc[i,cols].to_dict(),H=yy.loc[i,cols].to_dict()))
        records.append(dict(code=code,comparison=a.compare_input(s,h),samples=samples))
    a.write(ROOT/f'diagnose-{args.label}.json',dict(revision=a.revision(),records=records))
    print(json.dumps(records,default=str,ensure_ascii=False),flush=True)


def independent(args):
    """用已留存的分歧行、公开成交及盘口逐行独立核对定义。"""
    before=json.loads((ROOT/'diagnose-before.json').read_text())['records']
    codes=[r['code'] for r in before]
    common.prepare(codes=codes)
    common.ENGINE.config=replace(common.ENGINE.config,replay_options=a.source.REPLAY)
    a.FAKE={code:str(600000+i) for i,code in enumerate(codes)}
    rows=[]
    for record in before:
        code=record['code'];raw=a.szse_raw(code)
        a.Q[int(raw[0].channel_no.iloc[0])]=a.TruthClock(raw,a.publication(code)['frames'])
        s,h,_,_,_,facts,*_=a.loop_inputs(code)
        for sample in record['samples']:
            old=sample['S'];seq=int(old['seq']);oid=int(old['action_order_id']);leg=old['event_leg']
            pre=s.event_prestate.loc[s.event_prestate.seq.eq(seq)&s.event_prestate.event_leg.eq(leg)
                &s.event_prestate.action_order_id.eq(oid)].iloc[0]
            source=s.events.loc[s.events.seq.eq(seq)].iloc[0]
            column=sample['column']
            if column=='price_level_qty_pre':
                price=float(source.price_tick) if leg.startswith('trade') else float(
                    facts.loc[oid,'display_price'] if facts.loc[oid,'has_add'] else facts.loc[oid,'execution_price'])
                prefix='bid' if pre.action_side=='B' else 'ask'
                prices=list(pre[prefix+'_prices_topn_pre']);qty=list(pre[prefix+'_qty_topn_pre'])
                at_level=dict(zip(prices,qty))
                best=pre['best_'+prefix+'_tick_pre']
                outside=price>best if prefix=='bid' else price<best
                expected=int(at_level[price]) if price in at_level else 0 if outside else None
                basis=dict(public_price=price,side=pre.action_side,best=best,top_prices=prices,top_quantities=qty)
            elif column=='price_tick':
                expected=float(source.price_tick)
                basis=dict(public_trade_seq=seq,public_execution_price=expected)
            else:
                expected=0 if facts.loc[oid,'initial_quantity']>0 else None
                basis=dict(initial_quantity=int(facts.loc[oid,'initial_quantity']),
                    quantity=int(facts.loc[oid,'quantity']),has_add=bool(facts.loc[oid,'has_add']))
            table='event_prestate' if sample['table']=='pre' else 'poststate'
            current=[]
            for value in (s,h):
                frame=value.event_prestate if table=='event_prestate' else value.event_prestate.attrs['szse_post_state_frame'].frame
                row=frame.loc[frame.seq.eq(seq)&frame.event_leg.eq(leg)&frame.action_order_id.eq(oid)].iloc[0]
                current.append(row[column])
            rows.append(dict(code=code,seq=seq,order_id=oid,event_leg=leg,table=table,column=column,
                S_before=old[column],H_before=sample['H'][column],independent_expected=expected,basis=basis,
                S_after=current[0],H_after=current[1],both_match=expected is not None and all(x==expected for x in current)))
    a.write(ROOT/'independent-field-checks.json',dict(revision=a.revision(),rows=rows))
    print(json.dumps(dict(rows=len(rows),matched=sum(r['both_match'] for r in rows))),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=('regression','diagnose','independent'),required=True)
    p.add_argument('--label',default='before')
    p.add_argument('--codes',nargs='+',default=['000001','000333'])
    p.add_argument('--budget',type=float,default=1100)
    args=p.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        p.error('只能在 wenjie 执行')
    ROOT.mkdir(exist_ok=True)
    globals()[args.mode](args)


if __name__=='__main__':
    main()
