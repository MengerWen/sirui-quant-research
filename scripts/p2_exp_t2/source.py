from __future__ import annotations
import sys,json,hashlib,gzip,io,re,threading,time
from pathlib import Path
import pandas as pd
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
sys.path.insert(0,'/home/wenjie/src/sirui-quant-research/scripts')
import storage_lifecycle_cli as sl
T=Path('/tmp/wenjie-p2-exp-t2')
ROOT='outputs/sirui/published/'
BASE=ROOT+'rqdata-orthogonal-pit-20261207/'
RESCUE=ROOT+'barra-pit-rescued-20261207/'
CUTOFF='2025-09-30'; START='2024-01-02'
sl.MAX_CONTROL=64<<20
local=threading.local()
def sha(b):return hashlib.sha256(b).hexdigest()
def check(c,msg):
 if not c:raise RuntimeError(msg)
def s3():
 if not hasattr(local,'s'):local.s=sl.NativeS3('wenjie')
 return local.s
def get(key,n=None,expected=None):
 if n is not None:check(0<=n<=sl.MAX_CONTROL,'object exceeds 64 MiB bound')
 for attempt in range(2):
  try:b=s3().get(key);break
  except (OSError,__import__('http.client',fromlist=['HTTPException']).HTTPException):
   s3().connection.close()
   if attempt:raise
 check(b is not None,'signed object missing')
 if n is not None:check(len(b)==n,'signed length mismatch')
 if expected is not None:check(sha(b)==expected,'signed SHA mismatch')
 return b
def leaf(prefix,ldsha,prsha=None):
 b=get(prefix+'_ledger.json',expected=ldsha); d=sl.validate_ledger(json.loads(b),'wenjie',prefix)
 k=get(prefix+'_keys.jsonl.gz',expected=d['keys_sha256']); keys={r['key']:r for r in map(json.loads,gzip.decompress(k).splitlines())}
 p=json.loads(get(prefix+'provenance.json',expected=prsha))
 check(p['dev_cutoff']==CUTOFF,'leaf cutoff mismatch')
 parts=p.get('parts')
 if parts is None:parts=[dict(x,key=prefix+Path(x['path']).name) for x in p['files']]
 check({x['key'] for x in parts}|{prefix+'provenance.json'}==set(keys),'leaf signed inventory differs')
 for x in parts:check(x['bytes']==keys[x['key']]['bytes'],'leaf object size mismatch')
 return parts
def catalog(family,sub,expected,months):
 prefix=BASE+'catalog/'+family+'/'
 d=sl.validate_ledger(json.loads(get(prefix+'_ledger.json',expected=expected)),'wenjie',prefix)
 k=get(prefix+'_keys.jsonl.gz',expected=d['keys_sha256'])
 keys={r['key']:r for r in map(json.loads,gzip.decompress(k).splitlines())}
 index=json.loads(get(prefix+'index.json',n=keys[prefix+'index.json']['bytes']))
 check(index['cutoff']==CUTOFF and index['family']==family,'catalog clock/identity')
 parts=[]
 for row in index['subfamilies'][sub]['leaves']:
  # Select only relevant monthly partition or fine date. (Single broad signed leaf permitted for metadata.)
  match=re.findall(r'20[0-9]{2}-[01][0-9]',row['prefix'])
  if match and not any(m in months for m in match):continue
  items=leaf(row['prefix'],row['ledger_sha256'],row['provenance_sha256'])
  check(sum(x['rows'] for x in items)==row['rows'] and sum(x['bytes'] for x in items)==row['bytes'],'catalog leaf counts')
  parts.extend(x for x in items if any(m in x['key'] for m in months) or not re.search(r'20[0-9]{2}-[01][0-9]',x['key']))
 return parts
def payload(x,columns=None):
 b=get(x['key'],x['bytes'],x['sha256']); f=pq.ParquetFile(pa.BufferReader(b))
 check(f.metadata.num_rows==x['rows'],'signed parquet count mismatch')
 return f.read(columns=columns,use_threads=False).to_pandas()
def unwrap(x):
 if isinstance(x,dict) and set(x)=={'value','sha256'}:
  check(sha(json.dumps(x['value'],ensure_ascii=False,separators=(',',':'),sort_keys=True).encode())==x['sha256'],'metadata digest mismatch')
  return x['value']
 return x
class Sealed:
 def __init__(self,run,expected):
  self.run=run;self.prefix=ROOT+'rqdata-1m/'+run+'/'
  b=get(self.prefix+'TRANSFER_MANIFEST.json',expected=expected)
  m=json.loads(b); success=json.loads(get(self.prefix+'_SUCCESS'))
  check(m['producer']=='wenjie' and m['producer_host']=='dataserver-1' and m['run_id']==run and success['manifest_sha256']==expected,'source marker mismatch')
  self.files={r['path']:r for r in m['files']};check(len(self.files)==len(m['files']),'duplicate source items')
  self.expected=expected
 def blob(self,p):
  check(p in self.files and not p.startswith('/') and '..' not in Path(p).parts,'unsigned source path')
  r=self.files[p];return get(self.prefix+p,r['bytes'],r['sha256'])
 def json(self,p):return unwrap(json.loads(self.blob(p)))
 def table(self,p,cols=None):
  f=pq.ParquetFile(pa.BufferReader(self.blob(p)))
  return f.read(columns=cols,use_threads=False).to_pandas(),[(a.name,str(a.type)) for a in f.schema_arrow]
def init_minutes():
 full=Sealed('rq1m-full-20261031-r01','1fdbbf7df987e24e99b07b9eafec37125f2d88bdb9a4aa518232fe56ccc8bc4f')
 prior=Sealed('rq1m-szse-signal-20261029-r01','51bea75412779bda89d2752ceeaae7729a0a20969da188b45845f6939c7da3d2')
 d=[x for x in full.json('dates.json') if START<=x<=CUTOFF]
 check(len(d)==425 and d==sorted(set(d)) and d[0]==START and d[-1]==CUTOFF,'425-day source scope mismatch')
 cov=full.json('coverage_index.json')
 paths={Path(r['path']).stem:r['path'] for r in cov['files'] if Path(r['path']).stem in d}
 check(set(paths)==set(d),'daily signed coverage index incomplete')
 return d,paths,{full.run:full,prior.run:prior}
def get_day(day,paths,src):
 full=src['rq1m-full-20261031-r01']
 cv,cs=full.table(paths[day])
 check(not cv.rq_code.duplicated().any() and cv.rq_code.str.endswith(('.XSHE','.XSHG')).all(),'coverage roster key mismatch')
 out=[];schemas={};nbytes=0;objects=0
 for (run,p),group in cv.loc[cv.status.isin(['returned','prior'])].groupby(['run_id','path'],sort=False):
  check(run in src and day in p,'minute file has different date/run')
  sr=src[run]; f,sc=sr.table(p)
  schemas[run]=sc;nbytes+=sr.files[p]['bytes'];objects+=1
  f=f.loc[f.rq_code.isin(group.rq_code)]
  expected=group.set_index('rq_code')['rows'].dropna().astype(int)
  observed=f.groupby('rq_code').size().reindex(expected.index,fill_value=0)
  check(observed.eq(expected).all(),'signed coverage row count differs')
  check(pd.to_datetime(f.timestamp).dt.strftime('%Y-%m-%d').eq(day).all(),'minute date mismatch')
  out.append(f)
 check(bool(out),'empty minute day')
 f=pd.concat(out,ignore_index=True)
 check(not f.duplicated(['rq_code','timestamp']).any(),'duplicate minute endpoints')
 return cv,f,schemas,dict(objects=objects,bytes=nbytes,rows=len(f),coverage_rows=len(cv),status={str(k):int(v) for k,v in cv.status.value_counts().items()})
def probe():
 d,p,ss=init_minutes()
 a=s3().account()
 out={'calendar':d,'source':{k:{'prefix':v.prefix,'manifest_sha256':v.expected} for k,v in ss.items()},'account':{'size':a['size'],'quota':a['details']['quota']['quota']},'days':{}}
 for day in [d[0],d[150],d[-1]]:
  cv,f,sch,r=get_day(day,p,ss)
  ts=pd.to_datetime(f.timestamp); clocks=ts.dt.strftime('%H:%M:%S')
  r.update(schema=sch,coverage_schema=list(cv.columns),first_clock=clocks.min(),last_clock=clocks.max(),clock_count=int(clocks.nunique()),stock_count=int(f.rq_code.nunique()),has_1400=int((clocks=='14:00:00').sum()),has_1401=int((clocks=='14:01:00').sum()))
  out['days'][day]=r
 (T/'probe.json').write_text(json.dumps(out,sort_keys=True))
 print(json.dumps({k:v for k,v in out.items() if k!='calendar'},ensure_ascii=True),flush=True)
if __name__=='__main__':
 try:probe()
 except Exception as e:
  import traceback
  print(json.dumps(dict(error=type(e).__name__,detail=str(e) if isinstance(e,RuntimeError) else None,loc=[(Path(x.filename).name,x.lineno,x.name) for x in traceback.extract_tb(e.__traceback__)])),flush=True)
  raise SystemExit(2)
