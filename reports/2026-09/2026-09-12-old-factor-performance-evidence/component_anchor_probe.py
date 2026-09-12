"""测量完整账本上订单链与主动成交簇的全部时间锚构造。"""
import ast
import __future__
import gc
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
from types import SimpleNamespace

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(repo / "因子/algobench/src"), str(repo / "因子/algobench/tests")]
import numpy as np
import pandas as pd
from test_formal_lifecycle_accel import clean_events
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate
from algobench.formal_lifecycle import build_formal_lifecycle
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_scoring_workspace import ScoringWorkspace
from algobench import formal_scorers as scorers

revision = "271be7072466283683abe4296739d24d46d23c28"
source = subprocess.check_output(["git", "show", revision + ":因子/algobench/src/algobench/formal_scorers.py"], cwd=repo).decode("utf-8")
tree = ast.parse(source)
names = ("_chain_horizon_anchors", "_cluster_horizon_anchors")
tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
namespace = dict(vars(scorers))
exec(compile(tree, revision + "/component_anchors", "exec", flags=__future__.annotations.compiler_flag), namespace)
raw = clean_events(548, 60000)
raw["ts"] = raw.ts.astype("datetime64[ns]")
windows = split_event_windows(canonicalize_event_block(raw))
prestate = build_event_prestate(windows)
life = build_formal_lifecycle(windows, event_prestate=prestate)
artifacts = SimpleNamespace(lifecycle=life, pair_stock_context=None)
selected = life.iloc[::7]
members = [(int(a), int(b)) for a,b in zip(selected.order_id.iloc[:-1], selected.order_id.iloc[1:])]
components = pd.DataFrame(dict(order_ids=members, chain_end_ts=selected.terminal_ts.iloc[1:].to_numpy()))
cluster = components.rename(columns={"chain_end_ts": "cluster_end_ts"})
artifact = SimpleNamespace(chains=components, clusters=cluster)
expected = None
rows = []
for mode, functions in (("complete_ledger_rows", [namespace[name] for name in names]),
        ("projected_anchor_arrays", [getattr(scorers, name) for name in names])):
    samples = []
    for repeat in range(4):
        gc.collect()
        workspace = ScoringWorkspace()
        started = time.perf_counter()
        with workspace.activate():
            values = [function(artifacts, artifact) for function in functions]
        elapsed = time.perf_counter() - started
        identities = [frame_exactness_identity(value.to_frame()) for value in values]
        if expected is None:
            expected = identities
        assert expected == identities
        samples.append(elapsed)
    rows.append(dict(mode=mode, samples=samples, median_seconds=statistics.median(samples[1:])))
result = dict(scope="complete chain and cluster horizon vectors on a full synthetic ledger; warmed diagnostic only",
    reference_revision=revision, lifecycle_rows=len(life), lifecycle_columns=len(life.columns),
    chain_count=len(components), cluster_count=len(cluster), rows=rows, exact=True)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result))
