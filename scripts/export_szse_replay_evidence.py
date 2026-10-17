"""导出可公开的股票日、列级及资源证据，逐笔和逐订单样本留在服务器。"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import gzip
import hashlib
import io
import json
from pathlib import Path


def sha(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def read(path):
    data=Path(path).read_bytes()
    return json.loads(gzip.decompress(data) if str(path).endswith('.gz') else data)


def public_summary(value):
    """显式去掉全部明细轴及样本；保留计数和文件身份。"""
    private={'records','raw_samples','samples','violations','values','conservation_sample'}
    if isinstance(value,dict):return {k:public_summary(v) for k,v in value.items() if k not in private}
    if isinstance(value,list):return [public_summary(v) for v in value]
    return value


def write_json(path,value):
    data=(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,indent=2)+'\n').encode()
    path.write_bytes(data)
    if path.read_bytes()!=data:raise ValueError('public evidence readback differs')


def write_csv(path,rows):
    stream=io.StringIO(newline='')
    fields=list(dict.fromkeys(k for row in rows for k in row))
    writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader();writer.writerows(rows)
    data=stream.getvalue().encode('utf-8-sig')
    path.write_bytes(gzip.compress(data,mtime=0))
    if gzip.decompress(path.read_bytes())!=data:raise ValueError('public CSV readback differs')


def factor_records(receipt):
    for item in receipt['parts']:
        if sha(item['path'])!=item['sha256']:raise ValueError('stock-day shard checksum differs')
        yield from read(item['path'])['records']


def resting_inventory(rows, plans):
    """把订单账本余额分成公开存量和截止时尚未发布的余额。"""
    checks=[]
    for row in rows:
        code=row['code']
        if row['status']!='complete' or code not in plans:continue
        cutoff=plans[code]['cutoff_unpublished_quantity']
        original=row['validation']['original'];fixed=row['validation']['AC']
        checks.append(dict(code=code,cutoff_unpublished_quantity=cutoff,
            original_final_unrested_quantity=original['final_unrested_quantity'],
            AC_final_unrested_quantity=fixed['final_unrested_quantity'],
            AC_unexplained_unrested_quantity=fixed['final_unrested_quantity']-cutoff,
            AC_ledger_conservation_violations=fixed['conservation_violations'],
            AC_aggregate_balance_error=fixed['source_quantity']-fixed['traded_legs_quantity']
                -fixed['cancelled_quantity']-fixed['final_resting_quantity']-cutoff))
    return checks


def export(root,output):
    output.mkdir(parents=True,exist_ok=True)
    stages=('continuity-pilot','continuity-full','validation-pilot','validation-full',
            'baseline-pilot-r02','baseline-full','baseline-full-r02','impact-pilot','B-canary','impact-pilot-r02','impact-pilot-r03','impact-full','impact-full-r02','factor-comparison')
    guards=(*stages,'regression','regression-r02','reuse-tests','evidence-tests','resume-tests','coverage-tests','temporal-tests')
    inputs={};resources={};factor_stats={};validation_rows=[];plans={}
    for name in stages:
        path=root/(name+'.json.gz')
        if not path.exists():continue
        value=read(path)
        inputs[name]=dict(path=str(path),sha256=sha(path))
        summary=public_summary(value)
        if name=='factor-comparison':
            summary.pop('rows',None)
            groups=Counter((r['coverage'],r['comparison'],r['category']) for r in value['rows'])
            summary['groups']=[dict(coverage=k[0],comparison=k[1],category=k[2],columns=n) for k,n in sorted(groups.items())]
        if name.startswith(('baseline','impact')) or name=='B-canary':
            rows=list(factor_records(value))
            parity=[r['original_accelerator_parity'] for r in rows if r.get('original_accelerator_parity')]
            variants=sorted({key for r in rows for key in r['phases']})
            stats=dict(stocks=len(rows),parity_stocks=len(parity),
                parity_passed=all(r['passed'] for r in parity) if parity else None,
                parity_rows=sum(r['rows'] for r in parity),
                f40_calls=sum(r.get('f40_reuse',{}).get('calls',0) for r in rows),
                f40_hits=sum(r.get('f40_reuse',{}).get('hits',0) for r in rows),
                f40_max_retained_bytes=max((r.get('f40_reuse',{}).get('retained_bytes',0) for r in rows),default=0),
                maximum_stock_wall_seconds=max((r['wall_seconds'] for r in rows),default=0),
                variant_wall_seconds_sum={variant:sum(r['phases'].get(variant,{}).get('wall_seconds',0) for r in rows)
                    for variant in variants},
                engine_phase_wall_seconds_sum={variant:{phase:sum(r['phases'].get(variant,{}).get('engine_phases',{}).get(phase,0)
                    for r in rows) for phase in sorted({key for r in rows for key in
                        r['phases'].get(variant,{}).get('engine_phases',{})})} for variant in variants},
                temporal_compatibility={variant:dict(stocks=sum(variant in r.get('temporal_compatibility',{}) for r in rows),
                    passed=all(r.get('temporal_compatibility',{}).get(variant,{}).get('passed',True) for r in rows),
                    protected_columns=sorted({r['temporal_compatibility'][variant]['protected_columns'] for r in rows
                        if variant in r.get('temporal_compatibility',{})})) for variant in ('ACB','B')},
                replay_plan_checks={k:sum(r.get('replay_plan_checks',{}).get(k,0) for r in rows)
                    for k in ('resting_market_price_inference_mismatches','terminal_incomplete','cutoff_unpublished_quantity')})
            summary['stock_day_statistics']=stats;factor_stats[name]=stats
            if name in ('impact-full','impact-full-r02'):plans={r['code']:r['replay_plan_checks'] for r in rows}
        write_json(output/(name+'-summary.json'),summary)
        if name=='validation-full':
            validation_rows=value['records']
            stocks=[]
            for r in value['records']:
                row=dict(code=r['code'],status=r['status'],source_events=r['source_events'],
                    market_best_seconds_sum=r['market_best_seconds_sum'])
                for block in ('comparison','published_price','market','market_labels','snapshots','market_best_seconds_quantiles'):
                    row.update({block+'|'+k:v for k,v in r[block].items()})
                defaults=dict(comparison=('order_A_book_differences','cancel_A_book_differences'),
                    published_price=tuple(kind+'_'+metric for kind in ('M','U') for metric in ('nonzero','equal','different','explained_C')),
                    market=('fully_filled','automatic_remainder','resting_remainder','ambiguous',
                        'resting_remainder_quantity','resting_later_passive_fill','resting_later_cancel','resting_multilevel_contradiction'))
                for block,fields in defaults.items():
                    for key in fields:row.setdefault(block+'|'+key,0)
                count=r['market'].get('resting_remainder',0)
                row['market_best_seconds_mean']=r['market_best_seconds_sum']/count if count else None
                for variant,v in r['validation'].items():
                    row.update({variant+'|'+k:n for k,n in v['counts'].items()})
                    for key in ('passive_not_resting','passive_price','passive_best','passive_fifo',
                                'passive_side_quantity','active_limit_price','crossed_after_closed_event',
                                'unknown_trade_reference','unresolved_residual_price'):
                        row.setdefault(variant+'|'+key,0)
                    row.update({variant+'|'+k:v[k] for k in ('source_orders','source_quantity','traded_legs_quantity',
                        'cancelled_quantity','final_resting_quantity','final_unrested_quantity','conservation_violations','missing_refs')})
                stocks.append(row)
            write_csv(output/'stock-day-replay-audit.csv.gz',stocks)
            write_json(output/'validation-exceptions.json',[
                dict(code=r['code'],status=r['status'],counts={v:s['counts'] for v,s in r['validation'].items()})
                for r in value['records'] if r['status']!='complete'])
        if name=='factor-comparison':
            rows=[];decisions={}
            for r in value['rows']:
                row={k:v for k,v in r.items() if k!='relative_difference'}
                row.update({'relative_q'+k:v for k,v in r['relative_difference'].items()});rows.append(row)
                d=decisions.setdefault((r['coverage'],r['column']),dict(column=r['column'],coverage=r['coverage'],frozen=r['frozen'],
                    logical_factor=r['logical_factor'],direct_source=r['direct_source'],upstream_source=r['upstream_source']))
                for key in ('rho','paired','original_finite','current_finite','missing_changed','category','numeric_changed'):
                    d[r['comparison']+'|'+key]=r[key]
                if r['comparison'] in ('A','C_after_A','B_after_AC','B_original'):
                    d[r['comparison']+'|needs_recompute']=r['missing_changed']>0 or r['numeric_changed']>0
            for d in decisions.values():
                reasons=[name for name in ('A','C_after_A','B_after_AC','B_original') if d.get(name+'|needs_recompute')]
                d['change_sources']=';'.join(reasons)
                d['needs_recompute']=bool(reasons)
            write_csv(output/'factor-comparisons.csv.gz',rows)
            write_csv(output/'factor-recompute-decisions.csv.gz',list(decisions.values()))
    inventory_checks=resting_inventory(validation_rows,plans)
    if inventory_checks:
        write_csv(output/'stock-day-resting-inventory.csv.gz',inventory_checks)
        write_json(output/'resting-inventory-summary.json',dict(stocks=len(inventory_checks),
            totals={key:sum(r[key] for r in inventory_checks) for key in inventory_checks[0] if key!='code'},
            stocks_with_unexplained_inventory=sum(r['AC_unexplained_unrested_quantity']!=0 for r in inventory_checks),
            stocks_with_aggregate_balance_error=sum(r['AC_aggregate_balance_error']!=0 for r in inventory_checks)))
    for name in guards:
        pointer=root/(name+'.guard.json')
        if not pointer.exists():continue
        text=pointer.read_text().strip()
        manifest=pointer if text.startswith('{') else Path(text)
        value=read(manifest)
        resources[name]=dict(path=str(manifest),sha256=sha(manifest),
            **{k:value.get(k) for k in ('git_revision','exit_code','guard_error','killed_by_guard',
                'memory_max','cpu_quota','resource_usage','business_command_timing','trading_window')})
    write_json(output/'resources.json',resources)
    write_json(output/'source-receipts.json',inputs)
    write_json(output/'factor-stage-statistics.json',factor_stats)
    inventory=[dict(file=p.name,bytes=p.stat().st_size,sha256=sha(p)) for p in sorted(output.iterdir()) if p.is_file() and p.name!='inventory.json']
    if sum(r['bytes'] for r in inventory)>32<<20:raise ValueError('public evidence exceeds 32 MiB')
    write_json(output/'inventory.json',dict(files=inventory,bytes=sum(r['bytes'] for r in inventory)))
    return dict(output=str(output),files=len(inventory)+1,
        bytes=sum(r['bytes'] for r in inventory)+(output/'inventory.json').stat().st_size)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();print(json.dumps(export(a.root,a.output)))
