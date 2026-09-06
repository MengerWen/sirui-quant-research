import sys,time,json,tempfile,hashlib
from pathlib import Path
repo=Path.cwd()
sys.path.insert(0,str(repo/'lv2_snapshot_workspace/src'))
from snapshot.scheduler import _append_jsonl_payload
root=Path.home()/'hdd-store/outputs/sirui/diagnostics/2026-09-06-label-performance'
root.mkdir(parents=True,exist_ok=True)
local=Path(tempfile.mkdtemp(prefix='sirui-label-io-probe-'))
payload={'schema_version':'diagnostic-synthetic-v1','event_type':'consumer_complete','code':'000001','date':'2024-01-02','status':'done','details':{},'padding':'x'*200}
result={'host':__import__('socket').gethostname(),'source_sha256':hashlib.sha256((repo/'lv2_snapshot_workspace/src/snapshot/scheduler.py').read_bytes()).hexdigest(),'n':12,'synthetic':True,'results':{}}
for name,p in [('local',local/'progress.jsonl'),('s3fs',root/('probe-'+str(time.time_ns())+'.jsonl'))]:
 times=[]
 for i in range(12):
  t=time.perf_counter();_append_jsonl_payload(p,dict(payload,i=i));times.append(time.perf_counter()-t)
 result['results'][name]={'seconds':times,'total':sum(times),'path':str(p)}
print(json.dumps(result),flush=True)
(root/('io-probe-'+str(time.time_ns())+'.json')).write_text(json.dumps(result,indent=2)+'\n')
