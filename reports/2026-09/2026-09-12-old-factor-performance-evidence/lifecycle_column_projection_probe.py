"""完整撤单分量和扫单分数对照；局部测量不计入业务验收。"""
import ast
import gc
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
import types
from dataclasses import fields, replace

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
from algobench.formal_response_engine import build_pair_stock_context
from algobench.formal_engine import SharedArtifacts, ScoreParameters
from algobench.formal_price_units import resolve_quote_tick_metadata
from algobench.formal_scoring_workspace import ScoringWorkspace
from algobench import formal_scorers, formal_cancel_primitives, formal_chains

revision = "b53b25cead60abd9e154af919fed908c56b2224f"
def reference(name):
    source = subprocess.check_output(["git", "show", revision + ":因子/algobench/src/algobench/" + name + ".py"], cwd=repo).decode()
    module = types.ModuleType("algobench._projection_reference_" + name)
    if name == "formal_scorers":
        module.__dict__.update({key: value for key, value in formal_scorers.__dict__.items()
                                if key != "__name__"})
        tree = ast.parse(source)
        source = ast.Module(body=[node for node in tree.body if isinstance(node, ast.FunctionDef)
                                 and node.name in {"score_multi_level_sweep", "_causal_trade_prints"}], type_ignores=[])
    sys.modules[module.__name__] = module
    exec(compile(source, revision + "/" + name + ".py", "exec"), module.__dict__)
    return module
old_cancel, old_scorers = reference("formal_cancel_primitives"), reference("formal_scorers")
old_chains = reference("formal_chains")
events = clean_events(483, 50000)
events["price_tick"] *= 100
windows = split_event_windows(canonicalize_event_block(events))
prestate = build_event_prestate(windows)
life = build_formal_lifecycle(windows, event_prestate=prestate)
orders = prestate.loc[prestate.event_leg.eq("order")].drop_duplicates("action_order_id", keep="last").set_index("action_order_id")
day, code = str(life.date.iloc[0]), str(life.code.iloc[0])
artifacts = SharedArtifacts(code=code, date=day, lifecycle=life,
    event_prestate=prestate, order_prestate=orders, pair_candidates=None,
    quote_tick_metadata=resolve_quote_tick_metadata(date=day, code=code))
artifacts = replace(artifacts, pair_stock_context=build_pair_stock_context(artifacts))
params = ScoreParameters(theta_wall_seconds=1., theta_events=1., p=1.)
bids = life.loc[life.side.eq("B")].reset_index(drop=True)
left = np.arange(0, len(bids)-1, 20)
right = left + 1
edges = pd.DataFrame(dict(cancel_order_id=bids.order_id.iloc[left].to_numpy(),
    cancel_seq=bids.submit_seq.iloc[left].to_numpy()+1, cancel_ts=bids.submit_ts.iloc[left].to_numpy(),
    replacement_order_id=bids.order_id.iloc[right].to_numpy(),
    replacement_submit_seq=bids.submit_seq.iloc[right].to_numpy(),
    replacement_submit_ts=bids.submit_ts.iloc[right].to_numpy(), abs_delta_t_seconds=np.zeros(len(left)),
    side="B", edge_score=.9, quantity_similarity=.8, directed_price_change_ticks=1.))
edges.attrs["formal_matching_mode"] = "match_local_best"
rows = []
expected = {}
for label, cancel, scorers, chains in (("full_ledger_rows", old_cancel, old_scorers, old_chains),
                              ("required_columns", formal_cancel_primitives, formal_scorers, formal_chains)):
    times = {"complete_cancel_scores": [], "sweep_score": [], "causal_trade_prints": [], "complete_chain_artifact": []}
    for repeat in range(4):
        gc.collect()
        began = time.perf_counter()
        primitives = cancel.build_cancel_primitives(life)
        scores = {kind: cancel.score_cancel_primitives(primitives, theta_wall=1., theta_events=1., p=1., kind=kind)
                  for kind in ("urgency", "fast", "fleeting", "post_fill")}
        elapsed = time.perf_counter() - began
        if not expected:
            expected = dict(primitives=primitives, scores=scores)
        for field in fields(primitives):
            np.testing.assert_array_equal(getattr(primitives, field.name), getattr(expected["primitives"], field.name))
        for kind, values in scores.items():
            np.testing.assert_array_equal(values.view(np.uint64), expected["scores"][kind].view(np.uint64))
        if repeat:
            times["complete_cancel_scores"].append(elapsed)
        with ScoringWorkspace().activate():
            scorers._marketability_by_order(artifacts, params)
            scorers._execution_speed_by_order(artifacts, params)
            began = time.perf_counter()
            sweep = scorers.score_multi_level_sweep(artifacts, params)
            elapsed = time.perf_counter() - began
        if "sweep" not in expected:
            expected["sweep"] = sweep
        pd.testing.assert_series_equal(sweep, expected["sweep"], check_exact=True)
        if repeat:
            times["sweep_score"].append(elapsed)
        began = time.perf_counter()
        prints = scorers._causal_trade_prints(life, window_spec=artifacts.factor_window_spec)
        elapsed = time.perf_counter() - began
        if "prints" not in expected:
            expected["prints"] = prints
        assert prints == expected["prints"]
        if repeat:
            times["causal_trade_prints"].append(elapsed)
        began = time.perf_counter()
        chain = chains.build_order_chains(life, prestate, edges, matching="match_local_best",
            order_prestate_by_id=artifacts.pair_stock_context.order_prestate)
        elapsed = time.perf_counter() - began
        if "chain" not in expected:
            expected["chain"] = chain
        for name in ("edges", "chains"):
            pd.testing.assert_frame_equal(getattr(chain, name), getattr(expected["chain"], name), check_exact=True)
            assert getattr(chain, name).attrs == getattr(expected["chain"], name).attrs
        if repeat:
            times["complete_chain_artifact"].append(elapsed)
    rows.append(dict(mode=label, seconds=times, median_seconds={k: statistics.median(v) for k,v in times.items()}))
result = dict(scope="complete synthetic cancel preparation and four scores; complete sweep score with previously prepared marketability and execution projections; complete causal trade print preparation and chain artifacts; not business acceptance",
              reference_revision=revision, lifecycle_rows=len(life), lifecycle_columns=len(life.columns),
              cancel_rows=len(primitives.parent), matched_chain_edges=len(edges), chain_rows=len(chain.chains), exact=True, rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result))
