import sys,time,json,tempfile,shutil,statistics
from pathlib import Path
import pandas as pd, numpy as np
repo=Path.cwd()
sys.path.insert(0,str(repo/'lv2_snapshot_workspace/src'))
sys.path.insert(0,str(repo/'因子/algobench/src'))
import snapshot.scheduler as s
from algobench.formal_label_pipeline import FormalLabelPriceConsumer
root=Path.home()/'hdd-store/outputs/sirui/diagnostics/2026-09-06-label-performance'
local=Path(tempfile.mkdtemp(prefix='sirui-consumer-probe-'))
seed=Path.home()/'hdd-store/outputs/sirui/algobench/labels_d1_1030/checkpoints/paused-20260906T015834Z/scheduler_manifest_2024-01-02_2026-06-30_05ad3e357dcb.progress.jsonl'
p=root/('consumer-progress-'+str(time.time_ns())+'.jsonl');shutil.copyfile(seed,p)
n=20000
trades=pd.DataFrame({'data_time':pd.date_range('2024-01-02 09:30',periods=n,freq='500ms'),'price':np.full(n,10.),'qty':np.full(n,100),'channel_no':np.ones(n,dtype=int),'seq':np.arange(n)})
item=s.CodeDayInput(date='2024-01-02',code='000001',order=pd.DataFrame(),trade=trades,cancel=pd.DataFrame())
handler=FormalLabelPriceConsumer(emit_progress=False)
inner=[];write=[]
def timed(item):
 t=time.perf_counter()
 try:return handler(item)
 finally:inner.append(time.perf_counter()-t)
original=s._append_jsonl_bytes
def timed_write(*a,**kw):
 t=time.perf_counter()
 try:return original(*a,**kw)
 finally:write.append(time.perf_counter()-t)
s._append_jsonl_bytes=timed_write
results=[]
for name,path in [('none',None),('local',local/'progress.jsonl'),('s3fs_large',p)]:
 inner.clear();write.clear()
 t=time.perf_counter()
 outcome=s._run_code_consumers(item,(s.RegisteredConsumer('formal_labels_d1_1030',timed),),time.time(),None,path)
 results.append({'case':name,'wall':time.perf_counter()-t,'handler_seconds':sum(inner),'progress_write_seconds':sum(write),'progress_writes':len(write),'status':outcome.records[0].status})
out={'synthetic':True,'rows':n,'results':results,'purpose':'Separate actual price consumer from scheduler progress time; no DB query.'}
dest=root/('consumer-probe-'+str(time.time_ns())+'.json');dest.write_text(json.dumps(out,indent=2)+'\n');print(json.dumps(out));print('EVIDENCE',dest)
