import sys,time,json,tempfile,shutil,statistics,hashlib
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0,str(Path.cwd()/'lv2_snapshot_workspace/src'))
from snapshot.scheduler import _append_jsonl_payload
root=Path.home()/'hdd-store/outputs/sirui/diagnostics/2026-09-06-label-performance'
root.mkdir(parents=True,exist_ok=True)
local=Path(tempfile.mkdtemp(prefix='sirui-label-sized-probe-'))
original=Path.home()/'hdd-store/outputs/sirui/algobench/labels_d1_1030/checkpoints/paused-20260906T015834Z/scheduler_manifest_2024-01-02_2026-06-30_05ad3e357dcb.progress.jsonl'
result={'schema':'progress-sized-probe-v1','synthetic':True,'workers':8,'writes_per_worker':4,'seed_bytes':original.stat().st_size,'cases':[]}
payload={'schema_version':'diagnostic-synthetic-v1','status':'done','padding':'x'*260}
for name,base,seed in [('local_large',local,True),('s3fs_small',root,False),('s3fs_large',root,True)]:
 p=base/(name+'-'+str(time.time_ns())+'.jsonl')
 if seed: shutil.copyfile(original,p)
 def work(i):
  a=[]
  for j in range(4):
   t=time.perf_counter();_append_jsonl_payload(p,dict(payload,i=i,j=j));a.append(time.perf_counter()-t)
  return a
 t=time.perf_counter()
 with ThreadPoolExecutor(max_workers=8) as pool:a=[x for row in pool.map(work,range(8)) for x in row]
 row={'case':name,'wall':time.perf_counter()-t,'median_call':statistics.median(a),'sum_call':sum(a),'max_call':max(a),'path':str(p)}
 result['cases'].append(row);print(json.dumps(row),flush=True)
result['slowdown_large_vs_local']=result['cases'][2]['wall']/result['cases'][0]['wall']
result['regression_detected']=result['cases'][2]['wall']>100*result['cases'][0]['wall']
out=root/('sized-probe-'+str(time.time_ns())+'.json');out.write_text(json.dumps(result,indent=2)+'\n');print('EVIDENCE',out,flush=True)
