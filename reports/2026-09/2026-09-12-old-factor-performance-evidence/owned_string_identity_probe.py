"""连同列构造测量完整预状态和获胜审计的 v1 身份成本。"""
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
from algobench.formal_exactness import frame_exactness_identity, frame_exactness_identities
from algobench.formal_derived_fragments import prepare_raw_bank_audit
from algobench import event_prestate_accel as prestate_module
from algobench import formal_response_audit as audit_module
from algobench import formal_response_templates as response

revision = "271be7072466283683abe4296739d24d46d23c28"
def pinned(module, name):
    source = subprocess.check_output(["git", "show", revision + ":因子/algobench/src/algobench/" + Path(module.__file__).name],cwd=repo).decode("utf-8")
    tree = ast.parse(source)
    tree.body = [node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name == name]
    namespace = dict(vars(module))
    exec(compile(tree,revision+"/"+name,"exec",flags=__future__.annotations.compiler_flag),namespace)
    return namespace[name]

reference_materialize = pinned(prestate_module,"_materialize")
current_materialize = prestate_module._materialize
reference_gather = pinned(audit_module,"gather_response_winners")
current_gather = audit_module.gather_response_winners
raw = clean_events(548,60000)
raw["price_tick"] *= 100
raw["ts"] = raw.ts.astype("datetime64[ns]")
windows = split_event_windows(canonicalize_event_block(raw))
expected = None
rows = []
for label,materialize in (("canonical_strings",reference_materialize),("owned_dictionary",current_materialize)):
    prestate_module._materialize = materialize
    samples=[]
    for repeat in range(4):
        gc.collect()
        hashes={}
        started=time.perf_counter()
        prestate=build_event_prestate(windows,_column_hashes=hashes)
        identity=frame_exactness_identities(prestate,{"full":tuple(prestate.columns)},_column_hashes=hashes)["full"]
        samples.append(time.perf_counter()-started)
        if expected is None:expected=identity
        assert identity==expected
    rows.append(dict(artifact="complete_prestate_and_identity",mode=label,samples=samples,median_seconds=statistics.median(samples[1:])))
prestate_module._materialize=current_materialize
life=build_formal_lifecycle(windows,event_prestate=prestate)
orders=prestate.loc[prestate.event_leg.eq("order")].drop_duplicates("action_order_id",keep="last").set_index("action_order_id",drop=False)
parts=[]
for side in ("B","S"):
    selected=life.loc[life.side.eq(side)&life.ord_type.eq("L")].reset_index(drop=True)
    old,new=selected.iloc[:-1],selected.iloc[1:]
    parts.append(pd.DataFrame(dict(cancel_order_id=old.order_id.to_numpy(),replacement_order_id=new.order_id.to_numpy(),side=side,
        replacement_submit_seq=new.submit_seq.to_numpy(),replacement_submit_ts=new.submit_ts.to_numpy(),
        abs_delta_t_seconds=np.full(len(old),.001),abs_delta_event_count=np.ones(len(old)),
        replacement_submit_qty=np.full(len(old),100.),cancel_remaining_before=np.full(len(old),100.),
        directed_price_change_ticks=(new.submit_price_tick.to_numpy()-old.submit_price_tick.to_numpy())/100.*(1 if side=="B" else -1),
        abs_log_qty_ratio_residual=np.full(len(old),.03))))
actions=response.build_response_action_table(life,orders,pd.concat(parts,ignore_index=True),theta_wall_seconds=1.,theta_events=1.,theta_qty=1.,encoded_only=True)
events=response.build_response_event_table(prestate,encoded_only=True)
captured=[]
def capture(*args,**kwargs):
    captured.append((args,kwargs))
    return current_gather(*args,**kwargs)
response.prewarm_response_factor_bank_kernel()
audit_module.gather_response_winners=capture
response.score_response_factor_bank(life,events,actions,theta_wall_seconds=1.,theta_events=1.,evidence_sink=lambda value:None,evidence_as_arrow=True)
audit_module.gather_response_winners=current_gather
assert len(captured)==1
expected=None
for label,gather in (("canonical_strings",reference_gather),("owned_dictionary",current_gather)):
    samples=[]
    for repeat in range(4):
        gc.collect()
        started=time.perf_counter()
        value=gather(*captured[0][0],**captured[0][1])
        prepared,canonical,identity=prepare_raw_bank_audit(value.kind,value,date=str(life.date.iloc[0]),code=str(life.code.iloc[0]))
        samples.append(time.perf_counter()-started)
        if expected is None:expected=identity
        assert identity==expected
        assert value.table.num_rows>0
        if repeat==0:assert frame_exactness_identity(canonical)==identity
    rows.append(dict(artifact="complete_winner_audit_and_identity",mode=label,samples=samples,median_seconds=statistics.median(samples[1:])))
result=dict(scope="complete synthetic prestate construction and winner audit construction with all-column identities; warmed local diagnostic only",
    reference_revision=revision,prestate_rows=len(prestate),prestate_columns=len(prestate.columns),winner_rows=value.table.num_rows,rows=rows,exact=True)
Path(sys.argv[1]).write_text(json.dumps(result,indent=2)+"\n")
print(json.dumps(result))
