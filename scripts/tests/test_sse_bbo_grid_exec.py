import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

import sse_bbo_grid_exec as execution

pytestmark = pytest.mark.skipif(not hasattr(os, 'memfd_create'), reason='Linux memfd execution contract')


def test_exec_preserves_numerical_pages_same_process_and_releases_source_heap(tmp_path):
    driver = tmp_path/'driver.py'
    driver.write_text('''import argparse,json,os,pathlib,sys
from types import SimpleNamespace
import numpy as np
from sse_bbo_grid import BboTimeGrid
from sse_bbo_grid_exec import MemfdStore,transition,restore
from sse_bbo_grid_match import match_grid
def rss():return int(pathlib.Path('/proc/self/statm').read_text().split()[1])*os.sysconf('SC_PAGE_SIZE')
if sys.argv[1]=='source':
 store=MemfdStore()
 orders=SimpleNamespace(order_id=np.array([10,20,30]),submit_ts_ns=np.array([0,10000000000,10500000000]),submit_seq=np.array([0,100,105]),side_code=np.array([-1,-1,-1]))
 cancels=SimpleNamespace(cancel_ts_ns=np.array([8000000000,8500000000]),cancel_seq=np.array([80,85]))
 grid=BboTimeGrid(orders,cancels,np.array([7000000000,7500000000]),np.array([70,75]),np.zeros(2,bool),own=True,side=1,max_wall_seconds=3.11,allocate=store.allocate)
 grid.append(np.array([0,1]),np.array([1,1]),np.array([20,30]),np.array([.8,.9]),np.array([8000000000,8500000000]),np.array([80,85]),np.array([10,10]),np.array([10000000000,10500000000]),np.array([100,105]))
 source_only=np.ones(16*1024**2,dtype=np.float64)
 metadata=dict(before_rss=rss(),output=sys.argv[3])
 transition(store,grid,np.array([[.1,.2],[.3,.4]]),metadata,pathlib.Path(sys.argv[2]),pathlib.Path(__file__),'test')
else:
 parser=argparse.ArgumentParser();parser.add_argument('stage');parser.add_argument('--manifest');parser.add_argument('--manifest-sha256');parser.add_argument('--helper-revision');args=parser.parse_args()
 record,grid,best,mappings=restore(args.manifest,args.manifest_sha256,args.helper_revision)
 after=rss();matches=match_grid(grid,grid.ts,grid.seq,.2)
 result=dict(pid=os.getpid(),same_process=record['pid']==os.getpid(),released_bytes=record['metadata']['before_rss']-after,replacement=matches.replacement_order_id.tolist(),bits=matches.edge_score.to_numpy().view(np.uint64).tolist(),best=best.tolist())
 pathlib.Path(record['metadata']['output']).write_text(json.dumps(result))
''', encoding='utf-8')
    environment = os.environ.copy()
    environment['PYTHONPATH'] = str(Path(execution.__file__).parent) + os.pathsep + environment.get('PYTHONPATH','')
    result_path = tmp_path/'result.json'
    result = subprocess.run([sys.executable,str(driver),'source',str(tmp_path/'handoff.json'),str(result_path)],
        capture_output=True,text=True,env=environment,timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    value=json.loads(result_path.read_text())
    assert value['same_process'] and value['released_bytes'] >= 64*1024**2
    assert value['replacement']==[20,30]
    assert value['bits']==np.array([.8,.9]).view(np.uint64).tolist()
    assert value['best']==[[.1,.2],[.3,.4]]


def test_handoff_rejects_foreign_process_before_opening_descriptors(tmp_path):
    path=tmp_path/'handoff.json'
    path.write_text(json.dumps(dict(schema_version='sse-bbo-grid-process-handoff-v1',pid=os.getpid()+1,
        start_ticks=execution.process_start(),helper_revision='test')))
    with pytest.raises(ValueError,match='同一执行身份'):
        execution.restore(path,hashlib.sha256(path.read_bytes()).hexdigest(),'test')
