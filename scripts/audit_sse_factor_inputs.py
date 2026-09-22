"""Run the SSE adapters on company L2 and save aggregate acceptance evidence.

Raw events remain in memory. This command does not publish factor panels or
turn partially observable scores into certified factor values.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
for variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[variable] = "1"
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))

import numpy as np
import pandas as pd
from algobench.cancel_phase_panel import WINDOW, compute_cancel_phase_directions_stock_day
from algobench.cancel_phase_registry import expand_cancel_phase_specs, cancel_phase_columns
from algobench.depth_match_panel import project_depth_match_events
from algobench.depth_match_factors import aggregate_depth_match, score_depth_match
from algobench.exchange_observability import require_original_submissions, OriginalSubmissionUnavailable
from algobench.formal_preregister_loader import load_count_proxy_registry
from algobench.sse_reconstruction import reconstruct_sse_orders
from snapshot.events import build_event_stream
from snapshot.io import iter_table_by_code, TABLE_COLUMNS, validate_date
from snapshot.query_plan import QueryPlan


def snapshots_for(day, code):
    """Read company snapshots into RAM; callers only persist match counts."""
    validate_date(day)
    if len(code) != 6 or not code.isdigit() or not code.startswith("6"):
        raise ValueError("SSE stock code required")
    columns = ["mdtime", "numtrades", "totalvolumetrade", "totalvaluetrade", "totalbuyqty", "totalsellqty",
               "buypricequeue", "buyorderqtyqueue", "sellpricequeue", "sellorderqtyqueue"]
    sql = (f"SELECT {','.join(columns)} FROM l2.official_snapshot_history_raw "
           f"WHERE trade_date='{day}' AND nescsecurityid='{code}.SH' "
           "AND mdtime>=93000000 AND mdtime<93500000 ORDER BY mdtime;")
    result = subprocess.run(["mysql", "--login-path=l2", "-N", "--batch", "--raw"],
                            input=sql, text=True, capture_output=True, check=True, timeout=60)
    if not result.stdout.strip():
        return []
    frame = pd.read_csv(io.StringIO(result.stdout), sep="\t", names=columns, dtype=str)
    snapshots = []
    for row in frame.itertuples(index=False):
        stamp = f"{int(row.mdtime):09d}"
        ns = pd.Timestamp(day+" "+stamp[:2]+":"+stamp[2:4]+":"+stamp[4:6]+"."+stamp[6:]).value
        levels = tuple(tuple(([int(v) for v in str(getattr(row, name)).split("|")]+[0]*10)[:10])
                       for name in columns[6:])
        key = (int(row.numtrades), int(row.totalvolumetrade), int(row.totalvaluetrade),
               int(row.totalbuyqty), int(row.totalsellqty), levels)
        snapshots.append((ns, key))
    return snapshots


class SnapshotCutAudit:
    """Match state fingerprints at actual native message cuts, within 3 seconds."""

    def __init__(self, snapshots):
        self.snapshots = snapshots
        self.targets = {}
        for index, (ns, key) in enumerate(snapshots):
            self.targets.setdefault(key[0], []).append(index)
        self.matches = [0] * len(snapshots)
        self.trades = self.volume = self.amount = 0

    def consume(self, row, book):
        if row.etype == "trade":
            self.trades += 1
            self.volume += int(row.qty)
            self.amount += int(row.qty) * int(row.price_tick)
        candidates = [index for index in self.targets.get(self.trades, ())
                      if abs(pd.Timestamp(row.ts).value-self.snapshots[index][0]) <= 3_000_000_000]
        if not candidates:
            return
        levels = []
        for side in ("B", "S"):
            prices, quantities = book.depth(side, 10)
            levels.extend((tuple((prices+[0]*10)[:10]), tuple((quantities+[0]*10)[:10])))
        key = (self.trades, self.volume, self.amount, *book.totals(), tuple(levels))
        for index in candidates:
            self.matches[index] += key == self.snapshots[index][1]

    def diagnostics(self):
        return dict(snapshots=len(self.snapshots), matching_snapshots=sum(n > 0 for n in self.matches),
                    unique_event_cuts=sum(n == 1 for n in self.matches),
                    unmatched_snapshots=sum(n == 0 for n in self.matches),
                    matching_event_cuts_max=max(self.matches, default=0), tolerance_seconds=3,
                    fields="cumulative_trade_count_volume_amount_top10_and_full_depth_totals")


def summarize(events, *, day, code, snapshots=()):
    started = time.perf_counter()
    snapshot_audit = SnapshotCutAudit(snapshots)
    replay = reconstruct_sse_orders(events, window_spec=WINDOW, source_checkpoint=snapshot_audit.consume)
    phase = compute_cancel_phase_directions_stock_day(events,day=day,code=code)
    projection = project_depth_match_events(events)
    depth, depth_diag = aggregate_depth_match(projection)
    scores, reasons = score_depth_match(projection)
    try:
        require_original_submissions(replay.events)
        raw = dict(status="input_contract_passed")
    except OriginalSubmissionUnavailable as error:
        raw = dict(status="input_contract_unresolved",
                   missing_by_field={name:len(ids) for name,ids in error.missing_by_field.items()})
    phase_columns = {}
    for side, data in phase.items():
        diag = data[1]
        phase_columns[side] = {
            column: ("input_unresolved" if diag.get("unidentified_cancel_origin_orders", 0) or
                     (diag.get("unidentified_origin_orders", 0) and spec.family_id.startswith("cph04_"))
                     else "computed" if np.isfinite(data[0][column]) else "formula_undefined")
            for column, spec in zip(cancel_phase_columns(), expand_cancel_phase_specs(), strict=True)}
    return dict(date=day,code=code,reconstruction=replay.diagnostics(),
                snapshots=snapshot_audit.diagnostics(), phase_column_status=phase_columns,
                depth_column_status={column:("computed" if np.isfinite(value) else "input_unresolved")
                                     for column,value in depth.items()},
                phase={side:dict(finite_columns=sum(np.isfinite(value) for key,value in data[0].items()
                                                     if key not in ("date","code")),
                                 total_columns=24,all_columns_identified=data[1].get("all_columns_identified",False),
                                 unidentified_origin_orders=data[1].get("unidentified_origin_orders",0),
                                 unidentified_cancel_origin_orders=data[1].get("unidentified_cancel_origin_orders",0))
                       for side,data in phase.items()},
                depth=dict(total_columns=len(depth),finite_columns=sum(np.isfinite(v) for v in depth.values()),
                           projected_orders=len(projection),identified_order_scores=int(np.isfinite(scores).sum()),
                           order_score_cells=int(scores.size),
                           unknown_reasons={str(reason):int(np.sum(reasons==reason))
                                            for reason in np.unique(reasons[np.isnan(scores)])},
                           population_observable=depth_diag.get("population_observable",False)),
                raw_bank=raw,wall_seconds=time.perf_counter()-started)


def target_registry():
    """Load the same expanded raw-bank contract as the production runner."""
    return load_count_proxy_registry(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date",action="append",required=True)
    parser.add_argument("--codes",nargs="+",required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():
        parser.error("output must be new")
    dates=[validate_date(day) for day in args.date]
    codes=tuple(args.codes)
    if len(set(codes))!=len(codes) or any(len(code)!=6 or not code.isdigit() or not code.startswith('6') for code in codes):
        parser.error("unique SSE stock codes required")
    revision=subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()
    registry=target_registry()
    raw_columns=[dict(factor_id=column,status="not_accepted") for column in registry.formal_factor_ids]
    started=time.perf_counter();cases=[];source_queries=[]
    for day in dates:
        for code in codes:
            plan=QueryPlan.create(day,(code,),data_time_upper_bound=day+" 09:35:00")
            tables={}
            for spec in plan.specs():
                frames=[frame for stock,frame in iter_table_by_code(spec) if stock==code]
                tables[spec.table]=pd.concat(frames,ignore_index=True) if frames else pd.DataFrame(columns=TABLE_COLUMNS[spec.table])
                source_queries.append(dict(date=day,code=code,table=spec.table,rows=len(tables[spec.table])))
            if not any(len(table) for table in tables.values()):
                cases.append(dict(date=day,code=code,status="no_source_rows"));continue
            events=build_event_stream(*(tables[name] for name in ("order","trade","cancel")))
            case=summarize(events.rename(columns={"evtype":"etype","price_i":"price_tick"}),day=day,code=code,
                           snapshots=snapshots_for(day,code))
            cases.append(case)
            progress = {key:value for key,value in case.items() if not key.endswith("column_status")}
            print(json.dumps(progress,ensure_ascii=True,default=lambda v:v.item() if hasattr(v,"item") else str(v)),flush=True)
    result=dict(revision=revision,source="company_Doris_L2_via_snapshot_gateway",raw_rows_written=0,
                cases=cases,source_queries=source_queries,raw_bank_registry=raw_columns,
                raw_bank_registry_hash=registry.registry_hash,
                all_three_banks_accepted=False,elapsed_seconds=time.perf_counter()-started)
    result["script_sha256"]=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open("x",encoding="utf-8") as handle:
        json.dump(result,handle,ensure_ascii=False,indent=2,default=lambda v:v.item() if hasattr(v,"item") else str(v))
        handle.write("\n")


if __name__=="__main__":
    main()
