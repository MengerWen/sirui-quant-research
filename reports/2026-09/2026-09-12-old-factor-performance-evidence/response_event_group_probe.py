"""完整响应事件、分组、21 模板分数与获胜审计对照；不计入业务验收。"""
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

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(repo / "因子/algobench/src"), str(repo / "因子/algobench/tests")]
import numpy as np
import pandas as pd
import pyarrow as pa
from test_formal_lifecycle_accel import clean_events
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate
from algobench.formal_lifecycle import build_formal_lifecycle
from algobench.formal_engine import SharedArtifacts
from algobench import formal_response_templates as current
from algobench import formal_bbo_matching as current_bbo

revision = "0b7a8dbda0c3dfcaf2fc054d2a6bacf4492e3f2e"
def pinned(module, name, selected):
    source = subprocess.check_output(["git", "show", revision + ":因子/algobench/src/algobench/" + name + ".py"], cwd=repo).decode()
    output = types.ModuleType("algobench._event_group_reference_" + name)
    output.__dict__.update({key: value for key,value in module.__dict__.items() if key != "__name__"})
    tree = ast.parse(source)
    tree.body = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in selected]
    sys.modules[output.__name__] = output
    exec(compile(tree, revision + "/" + name + ".py", "exec"), output.__dict__)
    return output
reference = pinned(current, "formal_response_templates", {"build_response_event_table", "_prepare_response_event_arrays", "score_response_factor_bank"})
reference_bbo = pinned(current_bbo, "formal_bbo_matching", {"BboResponseInputs"})
def exact_table(left, right):
    assert left.schema.equals(right.schema, check_metadata=True)
    assert left.num_rows == right.num_rows
    for name in left.column_names:
        a,b = left[name],right[name]
        assert a.is_null().equals(b.is_null())
        if pa.types.is_floating(a.type):
            # NaN 与 NaN 的 Arrow 值比较为假；审计同时检查空值掩码和完整浮点位。
            bits = np.uint64 if a.type.bit_width == 64 else np.uint32
            np.testing.assert_array_equal(a.to_numpy().view(bits),b.to_numpy().view(bits))
        else:
            assert a.equals(b), name
raw = clean_events(548, 20000)
raw["price_tick"] *= 100
windows = split_event_windows(canonicalize_event_block(raw))
prestate = build_event_prestate(windows)
prestate["ts"] = prestate["ts"].astype("datetime64[ns]")
life = build_formal_lifecycle(windows, event_prestate=prestate)
orders = prestate.loc[prestate.event_leg.eq("order")].drop_duplicates("action_order_id", keep="last").set_index("action_order_id", drop=False)
artifacts = SharedArtifacts(code=str(life.code.iloc[0]), date=str(life.date.iloc[0]), lifecycle=life,
    event_prestate=prestate, order_prestate=orders, pair_candidates=None)
pair_parts = []
for side in ("B", "S"):
    selected = life.loc[life.side.eq(side) & life.ord_type.eq("L")].reset_index(drop=True)
    old, new = selected.iloc[:-1], selected.iloc[1:]
    pair_parts.append(pd.DataFrame(dict(cancel_order_id=old.order_id.to_numpy(), replacement_order_id=new.order_id.to_numpy(),
        side=side, replacement_submit_seq=new.submit_seq.to_numpy(), replacement_submit_ts=new.submit_ts.to_numpy(),
        abs_delta_t_seconds=np.full(len(old),.001), abs_delta_event_count=np.ones(len(old)),
        replacement_submit_qty=np.full(len(old),100.), cancel_remaining_before=np.full(len(old),100.),
        directed_price_change_ticks=(new.submit_price_tick.to_numpy()-old.submit_price_tick.to_numpy())/100.*(1 if side=="B" else -1),
        abs_log_qty_ratio_residual=np.full(len(old),.03))))
pairs = pd.concat(pair_parts,ignore_index=True)
actions = current.build_response_action_table(life, orders, pairs,
    theta_wall_seconds=1., theta_events=1., theta_qty=1., encoded_only=True)
current.prewarm_response_factor_bank_kernel()
expected, rows = {}, []
for label, module, bbo in (("table_groups", reference, reference_bbo), ("array_groups", current, current_bbo)):
    timings = {name: [] for name in ("event_table", "event_group_arrays", "complete_bank_and_audit", "complete_bbo_inputs")}
    for repeat in range(4):
        gc.collect()
        began = time.perf_counter()
        events = module.build_response_event_table(prestate, encoded_only=True)
        duration = time.perf_counter()-began
        if "events" not in expected:
            expected["events"] = events
        for name in events.__dataclass_fields__:
            a,b = getattr(events,name),getattr(expected["events"],name)
            np.testing.assert_equal(a,b)
        if repeat: timings["event_table"].append(duration)
        began = time.perf_counter()
        groups = module._prepare_response_event_arrays(events)
        duration = time.perf_counter()-began
        if "groups" not in expected: expected["groups"] = groups
        for a,b in zip(groups[:7], expected["groups"][:7]): np.testing.assert_equal(a,b)
        assert groups[7].keys() == expected["groups"][7].keys()
        for key in groups[7]: np.testing.assert_array_equal(groups[7][key], expected["groups"][7][key])
        if repeat: timings["event_group_arrays"].append(duration)
        audit = []
        began = time.perf_counter()
        bank, telemetry = module.score_response_factor_bank(life, events, actions,
            theta_wall_seconds=1., theta_events=1., evidence_sink=audit.append, evidence_as_arrow=True)
        duration = time.perf_counter()-began
        if "bank" not in expected: expected.update(bank=bank, telemetry=telemetry, audit=audit)
        assert bank.keys() == expected["bank"].keys()
        for key in bank: pd.testing.assert_series_equal(bank[key], expected["bank"][key], check_exact=True)
        assert telemetry == expected["telemetry"]
        assert len(audit) == len(expected["audit"])
        for a,b in zip(audit, expected["audit"]):
            assert a.kind == b.kind
            exact_table(a.table,b.table)
            np.testing.assert_equal(a.column_hashes,b.column_hashes)
        if repeat: timings["complete_bank_and_audit"].append(duration)
        began = time.perf_counter()
        inputs = bbo.BboResponseInputs(artifacts)
        duration = time.perf_counter()-began
        if "bbo" not in expected: expected["bbo"] = inputs
        for name in ("order_projection", "ts", "seq", "seq_monotonic", "bid", "ask", "bid_changed", "changed_axes", "delta", "strength", "event_count"):
            np.testing.assert_equal(getattr(inputs,name),getattr(expected["bbo"],name))
        pd.testing.assert_frame_equal(inputs.orders,expected["bbo"].orders,check_exact=True)
        if repeat: timings["complete_bbo_inputs"].append(duration)
    rows.append(dict(mode=label, seconds=timings, median_seconds={k:statistics.median(v) for k,v in timings.items()}))
assert sum(a.table.num_rows for a in audit) > 0
result = dict(scope="synthetic complete event preparation, grouping, 21 response outputs, complete winner audit and BBO input preparation; warmed kernels; no business acceptance",
    reference_revision=revision, prestate_rows=len(prestate), prestate_columns=len(prestate.columns), prestate_time_dtype=str(prestate.ts.dtype),
    event_rows=len(events), action_rows=len(actions), winner_rows=sum(a.table.num_rows for a in audit), exact=True, rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result,indent=2)+"\n")
print(json.dumps(result))
