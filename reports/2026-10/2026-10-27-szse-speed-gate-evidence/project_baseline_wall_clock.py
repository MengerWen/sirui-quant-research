from pathlib import Path
from datetime import datetime
import argparse,hashlib,json,numpy as np
parser=argparse.ArgumentParser()
parser.add_argument("--attempt",default="speed-baseline-r02")
args=parser.parse_args()
root=Path('reports/2026-10'); evidence=root/'2026-10-27-szse-speed-gate-evidence'
d=json.loads((evidence/(args.attempt+'-readback.json')).read_text(encoding='utf-8'))
meta=json.loads((evidence/'baseline-metadata.json').read_text(encoding='utf-8'))
history=json.loads((root/'2026-10-26-production-pair-sharding-evidence/r05-longtail.json').read_text(encoding='utf-8'))
workload=json.loads((root/'2026-10-26-production-pair-sharding-evidence/full601-workload.json').read_text(encoding='utf-8'))
by_date={r['date']:r for r in workload['rows']}
if d['definition'].get('overlap_days', 1) > 1:
 from project_overlap_wall_clock import project_overlap
 result=project_overlap(d,meta,history,workload,attempt=args.attempt,evidence=evidence)
 (evidence/(args.attempt+'-projection.json')).write_text(json.dumps(result,indent=2),encoding='utf-8')
 print(json.dumps({k:result[k] for k in ('forecast_hours','forecast_upper_hours','compute_floor_hours','gap_from_compute_floor_hours','measured','components','cpu_accounting')}))
 raise SystemExit(0)
bin_for=lambda b:int(np.searchsorted([18*1024**2,24*1024**2],b,side='right'))
extreme='2024-12-30'; chosen=d['definition']['dates']; measured=d['result']; before=measured['counters_before']['cpu_seconds']
cpus=[]
for row in measured['completed']:
 cpus.append(row['cpu_seconds']-before);before=row['cpu_seconds']
weights=[];full_weights=[];dates=[]
for i,day in enumerate(chosen):
 selected=by_date[day]['bytes']; ordinary=[r for r in workload['rows'] if r['date']!=extreme and bin_for(r['bytes'])==i]
 weights.append(sum(r['bytes'] for r in ordinary)/selected)
 full_weights.append(sum(r['bytes'] for r in workload['rows'] if bin_for(r['bytes'])==i)/selected)
 dates.append(dict(date=day,stratum=i,proxy_bytes=selected,ordinary_dates=len(ordinary),ordinary_bytes=sum(r['bytes'] for r in ordinary),weight=weights[-1],cpu_seconds=cpus[i],wall_seconds=measured['completed'][i]['business_wall_seconds']))
steady_cpu=steady_wall=0.
for a,b in zip(measured['samples'],measured['samples'][1:]):
 if len(a['active_dates'])==1 and len(b['active_dates'])==1:
  steady_cpu+=b['cpu_seconds']-a['cpu_seconds'];steady_wall+=b['clock']-a['clock']
cores=steady_cpu/steady_wall
ordinary_cpu=float(np.dot(weights,cpus));ext=next(r for r in history['days'] if r['date']==extreme)
lower=(ordinary_cpu+ext['cpu_seconds'])/16
weighted_wall=float(np.dot(weights,[r['business_wall_seconds'] for r in measured['completed']]))
ordinary_pipeline=max(ordinary_cpu/cores,weighted_wall)
tails=[];tail_cost=0.
for i in range(3):
 hist=[r for r in history['days'] if r['date']!=extreme and bin_for(by_date[r['date']]['bytes'])==i]
 excess=sum(max(0.,r['slowest_seconds']-r['cpu_seconds']/cores) for r in hist)
 multiplier=sum(r['bytes'] for r in workload['rows'] if r['date']!=extreme and bin_for(r['bytes'])==i)/sum(by_date[r['date']]['bytes'] for r in hist)
 tail_cost+=excess*multiplier
 tails.append(dict(stratum=i,observed_days=len(hist),idle_excess_seconds=excess,workload_multiplier=multiplier))
query_costs=[sum(q['elapsed_seconds'] for q in day['query_numeric']) for day in d['days']]
query_costs[1]=max(query_costs[1],sum(q['elapsed_seconds'] for q in meta['first_p75_extraction']['query']))
query=float(np.dot(full_weights,query_costs))
serial_callback=float(np.dot(full_weights,[day['timing_seconds']['day_callback'] for day in d['days']]))
serial_upper=float(np.dot(full_weights,[max(0.,r['business_wall_seconds']-day['timing_seconds']['daily_compute']) for r,day in zip(measured['completed'],d['days'])]))
probe=d.get('inventory_probe',meta['inventory_probe']);initial_inventory=601*probe.get('initial_seconds',probe.get('initial_inventory_seconds'));full_counts=[*range(50,601,50),601];periodic=sum(full_counts)*probe.get('reconciliation_seconds',probe.get('reconcile_seconds'))
guard_for=lambda name: (d['guard'] if name==args.attempt else d['preparation_guard']) if 'guard' in d else meta['guards'][name]['times']
elapsed=lambda name:(datetime.fromisoformat(guard_for(name)['end_ts'].replace('Z','+00:00'))-datetime.fromisoformat(guard_for(name)['start_ts'].replace('Z','+00:00'))).total_seconds()
startup=elapsed(args.attempt)-measured['wall_seconds']+(elapsed('preparation') if 'guard' in d else elapsed('speed-baseline-prepare-r02'))
preparation=meta['full601_preparation']
startup+=(datetime.fromisoformat(preparation['end_ts'].replace('Z','+00:00'))-datetime.fromisoformat(preparation['start_ts'].replace('Z','+00:00'))).total_seconds()
forecast=ordinary_pipeline+ext['wall_seconds']+tail_cost+initial_inventory+periodic+startup
result=dict(comparison_work_included=measured.get('comparison_work_included',False),comparison_wall_seconds=sum(r.get('comparison_seconds',0) for r in measured.get('finalizations',{}).values()),schema_version='szse-full601-speed-forecast-v1',attempt=d['definition']['attempt'],revision=d['definition']['revision'],status='over_target',target_hours=32.,forecast_hours=forecast/3600,compute_floor_hours=lower/3600,gap_from_compute_floor_hours=(forecast-lower)/3600,days=dates,measured=dict(wall_seconds=measured['wall_seconds'],cpu_seconds=measured['cpu_seconds'],effective_cores=measured['effective_cores'],full_inflight_steady_seconds=steady_wall,full_inflight_steady_cores=cores,scope_peak_bytes=guard_for(args.attempt)['scope_memory_peak_bytes']),components=dict(ordinary_cpu_seconds=ordinary_cpu,extreme_historical_cpu_seconds=ext['cpu_seconds'],sql_service_hours=query/3600,sql_two_slot_lower_hours=query/7200,serial_callback_hours=serial_callback/3600,noncompute_stage_upper_hours=serial_upper/3600,ordinary_pipeline_hours=ordinary_pipeline/3600,extreme_historical_day_hours=ext['wall_seconds']/3600,ordinary_historical_tail_idle_hours=tail_cost/3600,initial_inventory_hours=initial_inventory/3600,periodic_full_reconciliation_hours=periodic/3600,startup_closing_seconds=startup),tail_extrapolation=tails,full_reconciliation=dict(checkpoints=full_counts,date_checks=sum(full_counts),per_date_seconds=probe.get('reconciliation_seconds',probe.get('reconcile_seconds')),probe_source=(args.attempt+'-readback.json') if 'inventory_probe' in d else 'baseline-metadata.json'),uncertainty=dict(proxy_cpu_pearson=.9453990129140845,historical_cpu_resampling_p95_absolute_error_percent=9.285351508429336,extreme_day_not_recomputed=True,tail_cost_transferred_from_r05=True),z3_d_bit_comparison=d.get('z3_d_bits',next((r['days'][0]['outputs']['panel'] for r in d.get('comparisons',[]) if r['days'][0]['date']=='2026-03-19'),None)),sources=[dict(path=str(p),sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in (evidence/(args.attempt+'-readback.json'),evidence/'baseline-metadata.json',root/'2026-10-26-production-pair-sharding-evidence/r05-longtail.json',root/'2026-10-26-production-pair-sharding-evidence/full601-workload.json')])
(evidence/(args.attempt+'-projection.json')).write_text(json.dumps(result,indent=2),encoding='utf-8')
print(json.dumps({k:result[k] for k in ('forecast_hours','compute_floor_hours','gap_from_compute_floor_hours','measured','components')}))
