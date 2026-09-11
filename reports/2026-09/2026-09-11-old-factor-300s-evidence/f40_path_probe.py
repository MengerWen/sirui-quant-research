"""Synthetic complete-path diagnostic; no market data or acceptance shortcut."""
import cProfile
import ast
import io
import json
import math
import pstats
from pathlib import Path
import sys
import subprocess
import time

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / '因子/algobench/src'))
from algobench.formal_f40_stages import score_f40_paths, f40_path_components

count = 30000
source = np.arange(count, dtype=np.int64) * 2
episodes = pd.DataFrame({'episode_id': np.arange(count), 'order_id': source})
matches = pd.DataFrame({'episode_id': np.arange(count), 'replacement_order_id': source + 1,
    'W': np.random.default_rng(401).uniform(.1, 1., count)})
profiler = cProfile.Profile()
started = time.perf_counter()
profiler.enable()
scores, evidence = score_f40_paths(matches, episodes, np.arange(count * 2), theta_length=1.)
profiler.disable()
seconds = time.perf_counter() - started
stream = io.StringIO()
pstats.Stats(profiler, stream=stream).sort_stats('cumulative').print_stats(25)
result = {'edges': count, 'nonzero_scores': int(np.count_nonzero(scores)),
    'evidence_rows': len(evidence), 'profiled_seconds': seconds, 'profile': stream.getvalue()}
code = subprocess.check_output(['git', 'show',
    '6482b8a2:因子/algobench/src/algobench/formal_f40_stages.py'], text=True, encoding='utf-8')
functions = [node for node in ast.parse(code).body if isinstance(node, ast.FunctionDef)
    and node.name in ('score_f40_paths', 'f40_path_components')]
namespace = dict(np=np, pd=pd, math=math)
exec(compile(ast.Module(body=functions, type_ignores=[]), '<reference>', 'exec'), namespace)
timings = {}
for name, compute in [('reference', namespace['score_f40_paths']), ('current', score_f40_paths)]:
    repetitions = []
    for _ in range(3):
        started = time.perf_counter()
        actual, frame = compute(matches, episodes, np.arange(count * 2), theta_length=1.)
        repetitions.append(time.perf_counter() - started)
        np.testing.assert_array_equal(actual.view(np.uint64), scores.view(np.uint64))
        pd.testing.assert_frame_equal(frame, evidence, check_exact=True)
    timings[name] = repetitions
result.update(timings=timings, exact=True)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2))
print(json.dumps(result))
