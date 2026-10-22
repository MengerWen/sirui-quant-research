"""Reduce bounded certification receipts into report tables and identities."""
from collections import Counter,defaultdict
import gzip
import hashlib
import json
import os
from pathlib import Path
import runpy

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.audits.server_inputs import write,sha
from audit_sse_native_certification_inputs import DATES
from scan_sse_matching_timestamps_r3 import ROOT,KNOWN
from certify_sse_native_replay_r3 import R2
from sse_certification_r3_policy import report_state

def load(path):
    with gzip.open(path,'rt') as stream:
        return [json.loads(line) for line in stream]

def add(rows,key):
    return dict(sum((Counter(r.get(key,{})) for r in rows),Counter()))

def layers(rows,*,r3):
    native=[r for r in rows if not r['snapshot_only']]
    if r3:native=[dict(r,**report_state(r)) for r in native]
    result=dict(stock_days=len(rows),native_stock_days=len(native),snapshot_only_stock_days=len(rows)-len(native),
        events=sum(r['canonical_events'] for r in native),
        w1_differing_stock_days=sum(any(r['w1_differences'].values()) for r in native),
        w1_unavailable_stock_days=sum('w1_full_comparison_unavailable_orders' in r for r in native),
        w2_violating_stock_days=sum(any(r['w2'].values()) for r in native),
        w3_differing_stock_days=sum(any(r['w3_differences'].values()) for r in native),
        w5_differing_stock_days=sum(any(r['w5_differences'].values()) for r in native),
        w5_unavailable_stock_days=sum('w5_full_comparison_unavailable_orders' in r for r in native),
        external=dict(sum((Counter(r['w4']['counts']) for r in native),Counter())),
        clock_fits=dict(Counter(r['w4']['fixed_fit']['status'] for r in native)),
        w1_compared=add(native,'w1_compared'),w1_differences=add(native,'w1_differences'),
        w2=add(native,'w2'),w3_compared=add(native,'w3_compared'),w3_differences=add(native,'w3_differences'),
        w5_compared=add(native,'w5_compared'),w5_differences=add(native,'w5_differences'))
    result['existence_failed_stock_days']=sum(r['w4']['counts'].get('existence_equal',0)<r['w4']['counts'].get('existence_compared',0) for r in native)
    result['complete_existence_failed_stock_days']=sum(r['production_replayed_events']==r['canonical_events'] and
        r['w4']['counts'].get('existence_equal',0)<r['w4']['counts'].get('existence_compared',0) for r in native)
    if r3:
        result.update(unusable_stock_days=sum(r['unusable'] for r in native),
            strict_rule_rejected_stock_days=sum(r['strict_rule_rejected'] for r in native),
            unusable_reasons=dict(Counter(reason for r in native for reason in r['unusable_reasons'])),
            monotone_path_stock_days=sum(r['w4']['monotone']['path_exists'] for r in native),
            monotone_failed_stock_days=sum(not r['w4']['monotone']['path_exists'] for r in native),
            cutoff_closure={k:sum(r['cutoff_closure'].get(k,0) for r in native) for k in
                ('closed_orders','complete_changes','E_flag_changes','incomplete_episodes_changes')},
            queue=dict(sum((Counter({k:v for k,v in r['w4']['queue'].items() if isinstance(v,(int,float))})
                for r in native if 'status' not in r['w4']['queue']),Counter())),
            queue_diagnostic=dict(sum((Counter(r['w4']['queue_candidate_matches']) for r in native),Counter())))
    return result

def tv(a,b):
    sa,sb=sum(a.values()),sum(b.values())
    return sum(abs(a[k]/sa-b[k]/sb) for k in set(a)|set(b))/2 if sa and sb else None

def cancellation(days):
    counts=Counter();seconds=Counter();continuous=Counter();samples=defaultdict(list)
    for r in days:
        counts.update(r['cancellation_counts']);seconds.update(r['cancellation_first_minute'])
        continuous.update(r['cancellation_continuous_second'])
        for k,v in r['samples'].items():
            if k!='queue_mismatch': samples[k].extend(v)
    total=sum(v for k,v in counts.items() if k.startswith('same_timestamp_adjacent|'))
    early=sum(seconds.get('same_timestamp_adjacent|'+str(i),0) for i in range(20))
    forbidden=sum(v for k,v in counts.items() if k.startswith('same_timestamp_adjacent|0920_0925|'))
    pos={};bins={}
    for group in ('same_timestamp_adjacent','same_timestamp_nonadjacent','within_one_second'):
        pos[group]=Counter()
        for k,v in counts.items():
            g,period,kind,side,position=k.split('|')
            if g==group and period=='0930_0935':pos[group][position]+=v
        bins[group]=Counter()
        for k,v in continuous.items():
            g,sec=k.split('|')
            if g==group:bins[group][int(sec)//5]+=v
    distances={g:tv(pos['same_timestamp_adjacent'],pos[g]) for g in ('same_timestamp_nonadjacent','within_one_second')}
    sizes={g:sum(p.values()) for g,p in pos.items()}
    peak=max(bins['same_timestamp_adjacent'].values(),default=0)/max(sizes['same_timestamp_adjacent'],1)
    h2='无法判断' if min(sizes.values())<100 else ('成立' if peak<=.1 and all(v<=.1 for v in distances.values()) else '不成立')
    return dict(counts=dict(counts),first_minute=dict(seconds),continuous_second=dict(continuous),
        h1=dict(total=total,first_twenty_seconds=early,fraction=early/max(total,1),forbidden_0920_0925=forbidden,
            verdict='成立' if early>=.9*total and forbidden==0 else '不成立'),
        h2=dict(continuous_group_sizes=sizes,adjacent_max_five_second_fraction=peak,price_position_tv=distances,
            price_positions={g:dict(p) for g,p in pos.items()},verdict=h2),
        samples={k:sorted(v,key=lambda x:hashlib.sha256(json.dumps(x,sort_keys=True).encode()).hexdigest())[:20] for k,v in samples.items()})

def power():
    table=defaultdict(Counter);exposures=defaultdict(Counter);details=[]
    for day in ('2024-01-02','2026-06-30'):
        for row in load(ROOT/'power'/f'{day}.jsonl.gz'):
            for error in row['injections']:
                kind=error['kind']
                if 'detected' not in error:
                    exposures[day+'|'+kind]['no_eligible']+=1;continue
                exposure=('depth' if error['top10_depth_changed'] else 'queue_only' if error['top10_queue_identity_or_order_changed'] else
                    'unexposed' if error['exposure_known'] else 'unknown')
                exposures[day+'|'+kind][exposure]+=1
                if kind=='M3':
                    quantities=error.get('source_quantities',[])
                    if len(quantities)==2:exposures[day+'|'+kind]['equal_quantities' if quantities[0]==quantities[1] else 'different_quantities']+=1
                internal=error['internal_error'] is not None
                exposures[day+'|'+kind]['internal_detection']+=internal and row['baseline']['internal_error'] is None
                for check,value in error['detected'].items():
                    key='|'.join((day,kind,check))
                    table[key]['attempted']+=1
                    table[key]['internal']+=internal
                    table[key]['baseline_failed']+=row['baseline']['checks'][check] is False
                    table[key]['blocked_or_inapplicable']+=value is None and not internal and row['baseline']['checks'][check] is not False
                    if value is not None:
                        table[key]['compared']+=1;table[key]['detected']+=value
                        table[key][exposure+'_compared']+=1;table[key][exposure+'_detected']+=value
                details.append(dict(date=day,code=row['code'],kind=kind,exposure=exposure,internal_error=error['internal_error'],
                    detected=error['detected'],source_quantities=error.get('source_quantities')))
    return dict(table={k:dict(v) for k,v in table.items()},exposures={k:dict(v) for k,v in exposures.items()},
        samples=sorted(details,key=lambda x:hashlib.sha256(json.dumps(x,sort_keys=True).encode()).hexdigest())[:30])

def main():
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('receipt reduction requires wenjie')
    new=[];old=[];days=[];old_days=[];summaries=[];stable_differences=[];failures=[];opening=Counter();after=Counter();zero=Counter()
    opening_legacy=Counter();opening_examples=defaultdict(list)
    stable=('source_rows','canonical_events','independent_events','repeated_source_messages','source_channels','source_trade_count',
        'canonical_field_differences','w1_compared','w2','w3_compared','w3_differences','w5_compared','failures','production_replayed_events',
        'independent_orders','independent_negative_remaining','independent_quantity_conservation_failures','independent_totals',
        'production_observed_orders','order_identity_set_differences','grid','w6','w3_formula_branches')
    for day in DATES:
        rows=[dict(r,**report_state(r)) for r in load(ROOT/'receipts'/f'{day}.jsonl.gz')];prior=load(R2/'receipts'/f'{day}.jsonl.gz')
        new.extend(rows);old.extend(prior);lookup={r['code']:r for r in prior}
        days.append(dict(date=day,**layers(rows,r3=True)));old_days.append(dict(date=day,**layers(prior,r3=False)))
        summary=json.loads((ROOT/'days'/f'{day}.json').read_text());summaries.append(summary)
        opening.update(summary['opening']);after.update(summary['opening_after_cumulative'])
        overlay=ROOT/'opening-zero'/f'{day}.jsonl.gz'
        zero_rows=load(overlay) if overlay.exists() else []
        zero_lookup={r['code']:r for r in zero_rows}
        for r in zero_rows:zero.update(r['counts'])
        for r in rows:
            before=lookup[r['code']]
            mismatch=before['w4']['counts'].get('auction_book_compared',0)-before['w4']['counts'].get('auction_book_equal',0)
            if mismatch:
                category=r['w4']['forensic']['opening']['legacy_comparison']
                if before['w4']['counts'].get('auction_first_after_0925_ambiguous_stock_days',0):category='first_timestamp_multiple_variants'
                elif category=='first_frame_no_cumulative_interval_match' and zero_lookup.get(r['code'],{}).get('matched_mdtimes'):
                    category='zero_cumulative_frame_has_matching_state'
                opening_legacy[category]+=mismatch
                if len(opening_examples[category])<10:
                    opening_examples[category].append(dict(date=day,code=r['code'],mismatches=mismatch,
                        actual=r['w4']['forensic']['opening']['actual'],calculated=r['w4']['forensic']['opening']['calculated'],
                        category=category))
            differing=[k for k in stable if r.get(k)!=before.get(k)]
            for k,allowed in (('w1_differences',{'initial_episode_end_seq'}),('w5_differences',{'initial_end_seq','complete'})):
                if {a:b for a,b in r[k].items() if a not in allowed}!={a:b for a,b in before[k].items() if a not in allowed}:differing.append(k)
            if differing:stable_differences.append(dict(date=day,code=r['code'],fields=differing))
            if not r['snapshot_only'] and (r['unusable'] or not r['w4']['monotone']['path_exists'] or any(r['w2'].values())):
                failures.append(dict(date=day,code=r['code'],unusable=r['unusable'],reasons=r['unusable_reasons'],failures=r['failures'],
                    strict_rule_rejected=r['strict_rule_rejected'],
                    production_events=r['production_replayed_events'],events=r['canonical_events'],w2=r['w2'],external=r['w4']['counts'],
                    monotone=r['w4']['monotone'],samples=r['samples'],external_samples=r['w4']['samples']))
    write(ROOT/'layered-analysis.json',dict(total=layers(new,r3=True),days=days,r2_total=layers(old,r3=False),r2_days=old_days,
        cross_version=dict(compared_stock_days=len(new),stable_fields=list(stable),differing_stock_days=len(stable_differences),samples=stable_differences[:50],
            closure_difference_fields=['initial_episode_end_seq','initial_end_seq','complete'],
            source_receipts=[dict(date=d,r2_sha256=sha(R2/'receipts'/f'{d}.jsonl.gz'),r3_sha256=sha(ROOT/'receipts'/f'{d}.jsonl.gz')) for d in DATES]),
        failed_stock_days=failures,opening=dict(opening),opening_positive_counts=dict(after),opening_zero_additional_counts=dict(zero),
        opening_all_counts=dict(after+zero),r2_opening_mismatch_classification=dict(opening_legacy),
        r2_opening_mismatch_examples=dict(opening_examples),cancellation=cancellation(summaries),power=power()))
    print(json.dumps(dict(event='layered_reduction_complete',native_stock_days=layers(new,r3=True)['native_stock_days'],stable_differences=stable_differences[:10])),flush=True)

if __name__=='__main__':main()
