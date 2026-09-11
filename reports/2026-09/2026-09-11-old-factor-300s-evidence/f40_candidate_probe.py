"""合成完整候选构造对照；不作为真实单日计时。"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import types

for key in ('NUMBA_NUM_THREADS', 'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS'):
    os.environ[key] = '1'
ROOT = Path(os.environ.get('SIRUI_REPO_ROOT', Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(ROOT / '因子/algobench/src'))
import numpy as np
import pandas as pd
from algobench import formal_structural_calibration as current

revision = sys.argv[1]
source = subprocess.check_output(['git', 'show', revision + ':因子/algobench/src/algobench/formal_structural_calibration.py'], cwd=ROOT).decode('utf-8')
reference = types.ModuleType('algobench._candidate_reference')
reference.__package__ = 'algobench'
sys.modules[reference.__name__] = reference
# 内存载入的基准没有磁盘缓存位置，算法与数值表达式保持原源码。
exec(compile(source.replace('njit(cache=True', 'njit(cache=False'), 'candidate_reference', 'exec'), reference.__dict__)
rng = np.random.default_rng(233)
n, e = 10000, 1000
start = pd.Timestamp('2026-01-13 09:30:00')
orders = pd.DataFrame(dict(order_id=np.arange(n), side='B', ord_type='L', submit_seq=np.arange(n)*2,
    submit_ts=start+pd.to_timedelta(np.arange(n)*100000, unit='ns'), submit_price_tick=rng.integers(80,121,n).astype(float), submit_qty=np.ones(n)))
episodes = pd.DataFrame(dict(episode_id=np.arange(e), side='B', end_seq=np.arange(e)*2,
    end_ts=start+pd.to_timedelta(np.arange(e)*100000, unit='ns'), price_tick=rng.integers(80,121,e).astype(float), consumed_qty=np.ones(e)))
parameters = current.StructuralCalibrationParameters()
minimum = .034539461103939885
for module in (reference, current):
    module.build_f40_candidates(episodes.iloc[:1], orders.iloc[:2], parameters, minimum_weight=minimum)
results = []
for distribution in ('uniform', 'log_uniform', 'equal'):
    values = lambda size: (rng.integers(1,1000,size).astype(float) if distribution == 'uniform'
        else np.exp(rng.uniform(-10,10,size)) if distribution == 'log_uniform' else np.full(size,100.))
    orders['submit_qty'], episodes['consumed_qty'] = values(n), values(e)
    frames = []
    for name, module in (('reference', reference), ('current', current)):
        started = time.perf_counter()
        frame, anchors = module.build_f40_candidates(episodes, orders, parameters, minimum_weight=minimum)
        seconds = time.perf_counter() - started
        results.append(dict(method=name, distribution=distribution, seconds=seconds, rows=len(frame),
            full_candidates=frame.attrs['full_candidate_count'],
            values_sha256=hashlib.sha256(pd.util.hash_pandas_object(frame,index=False).to_numpy().tobytes()).hexdigest()))
        frames.append((frame, anchors))
    pd.testing.assert_frame_equal(frames[0][0], frames[1][0], check_exact=True)
    assert frames[0][0].attrs == frames[1][0].attrs
    for key in frames[0][1]:
        np.testing.assert_array_equal(frames[0][1][key], frames[1][1][key])
    print(json.dumps(results[-2:]), flush=True)
    del frames
Path(sys.argv[2]).write_text(json.dumps(dict(scope='synthetic full candidate construction; JIT prepared; not business gate',
    reference_revision=revision, exact_frames_attrs_anchors=True, results=results), indent=2))
