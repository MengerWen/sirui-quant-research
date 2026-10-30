import sys,json,time,os,hashlib,subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
root=Path('/tmp/wenjie-sse-formal-17e9a303-20261029-01a1885a')
c=Path('/home/wenjie/.local/state/sirui/sse-public340-calibration-20261029-17e9a303-01a1885a')
out=Path('/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261029-17e9a303-01a1885a')
sys.path[:0]=[str(root/'scripts'),str(root/'因子/algobench/src')]
import pyarrow as pa,pyarrow.ipc as ipc
from algobench.artifact_io import ObjectPublication
from algobench.formal_sse_calibration_records import read_day_receipt
from algobench.formal_sse_structural_reduction import support_memory_admission
from algobench.formal_calibration_lineage import scientific_code_identity
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_f40_stages import _archive_reader
from run_sse_public340_calibration import signed,check_signed
from algobench.formal_object_inventory import measure_registered_artifacts
from cleanup_s3_retired_trials import client
from _storage_reads import storage_read
from run_sse_adapter_acceptance import scope_sample
assert os.getuid()==1005
resources=observe_scope_resources()
assert resources['cpu_cores']==16 and resources['memory_max_bytes']==100*1024**3
pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
identity=check_signed(pub.read_json(out/'run_identity.json'))
assert identity['content_sha256']=='ebaeabbbbff1bc1e8bc5eca537e2631965b7e132f6edd5be94f29f0a59df0efa'
assert scientific_code_identity()['content_sha256']==identity['scientific_code']['content_sha256']=='b9d1dbf73ece562681f1ffada6ee2fef3effd4da3aa7355dd7b89cda5bc8c854'
def receipt(day):
 doc=check_signed(read_day_receipt(pub,out,'structural',day))
 assert doc['identity_sha256']==identity['content_sha256']
 ref=doc['artifacts']['supports']
 return dict(date=day,pack_path=ref['path'],sha256=ref['sha256'],bytes=ref['bytes'])
with ThreadPoolExecutor(max_workers=16) as pool:rows=list(pool.map(receipt,identity['dates']))
paths={Path(row['pack_path']) for row in rows}
heads=measure_registered_artifacts(client('wenjie'),out,paths,set(),{},mount=Path('/home/wenjie/hdd-store'),uid=1005,read=storage_read,workers=8,include_identity=True)
assert len(heads)==601
largest=sum(sorted((row['bytes'] for row in heads),reverse=True)[:16])
assert largest<8*1024**3,largest
names=('f16.queue_improvement_ratio','f16.price_priority_ticks','f31.bottleneck_quality','lambda42.best_R','f85.two_sided_best_depth','lambda_RV.v32','p03.depletion','lambda42_px','lambda42_act')
hot=Path('/tmp/wenjie-sse-public340-calibration-20261029-17e9a303-01a1885a')/'struct-admission-r01'
hot.mkdir(exist_ok=False)
os.environ['SIRUI_F40_TEMP_ROOT']=str(hot)
pa.set_cpu_count(1);pa.set_io_thread_count(1)
day_stats=[]
def descriptors(row):
 with _archive_reader(Path(row['pack_path']),expected_sha256=row['sha256']) as handle:
  with pa.memory_map(handle.name,'r') as source:
   metadata=ipc.open_file(source).schema.metadata
   stocks=json.loads(metadata[b'day_pack_metadata'])['stock_metadata']
   assert all(v['exchange']=='XSHG' and v['liquidity']=='global' and v['board'] in ('Main','STAR') for v in stocks.values())
   return row['date'],json.loads(metadata[b'support_descriptors'])
def stream(pool):
 for index,(day,entries) in enumerate(pool.map(descriptors,rows),1):
  totals={v['name']:int(v['length']) for v in entries if v['kind']=='support'}
  depth=[v for v in entries if v['kind']=='stock' and v['name']=='f85.two_sided_best_depth']
  day_stats.append(dict(date=day,support_counts={n:totals[n] for n in names},stock_depth_items=sum(int(v['length']) for v in depth),stock_depth_runs=len(depth)))
  if index%50==0:print(json.dumps(dict(stage='descriptor_probe',dates=index,total=601,date=day)),flush=True)
  yield entries
before=scope_sample();started=time.monotonic()
with ThreadPoolExecutor(max_workers=16) as pool:admitted=support_memory_admission(stream(pool),names,include_depth=True)
r=signed(dict(schema_version='sse-structural-admission-diagnostic-v1',revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True).strip(),source_run_identity_sha256=identity['content_sha256'],dates=identity['dates'],largest_sixteen_input_bytes=largest,original_admitted_bytes=admitted,original_admitted_GiB={k:v/1024**3 for k,v in admitted.items()},shared_budget_bytes=72*1024**3,day_descriptor_counts=day_stats,source_rows=rows,seconds=time.monotonic()-started,cpu_seconds=scope_sample()['cpu_seconds']-before['cpu_seconds']))
p=c/'structural-admission-probe-r01.json';p.write_text(json.dumps(r,indent=2)+'\n')
pub.upload(p,out/p.name);assert pub.readback_sha256(out/p.name)==hashlib.sha256(p.read_bytes()).hexdigest()
print(json.dumps(dict(stage='structural_admission_probe_complete',result_path=str(p),admitted_GiB=r['original_admitted_GiB'],seconds=r['seconds'])),flush=True)
