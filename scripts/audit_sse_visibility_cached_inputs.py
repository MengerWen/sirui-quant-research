"""认证保留深市输入与旧实验的逐股身份；只写聚合计数和哈希。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import importlib.util
import json
import multiprocessing
from pathlib import Path
import time

import pandas as pd

from probe_sse_visibility_reuse import DAY, LEGACY, ROOT, matching_input
from sse_stage1_common import OLD, cfg, load_raw, sha, write
from algobench.data import events_from_tables
from algobench.formal_exactness import frame_exactness_identity

TABLES = {}
INDICES = {}
EVIDENCE = {}
MASK = None
CONFIG = None


def zero_fill_ids(order, trade, cancel):
    """返回M/U无成交、同刻足量首撤的ID；不把窗口未成交等同于即撤。"""
    text = order.ord_type.map(lambda v: v.decode() if isinstance(v, bytes) else str(v))
    candidates = order.loc[text.isin(("M", "U"))].copy()
    traded = pd.Index(pd.concat([trade.bid_id, trade.ask_id], ignore_index=True).unique())
    first = cancel.sort_values("seq", kind="stable").drop_duplicates("order_id").set_index("order_id")
    candidates = candidates.loc[~candidates.order_id.isin(traded)]
    hit = candidates.order_id.isin(first.index)
    candidates = candidates.loc[hit]
    rows = first.reindex(candidates.order_id)
    exact = ((candidates.qty.to_numpy() == rows.qty.to_numpy()) &
             (pd.to_datetime(candidates.data_time).to_numpy() == pd.to_datetime(rows.data_time).to_numpy()))
    return candidates.loc[exact, "order_id"].to_numpy()


def audit_stock(code):
    started = time.perf_counter()
    frames, checks = {}, {}
    for table in ("order", "trade", "cancel"):
        selected = TABLES[table].iloc[INDICES[table].get(code, [])]
        frames[table], check = matching_input(selected, EVIDENCE["orig"][code]["input_tables"][table])
        checks[table] = dict(matched=check["matched"], actual_rows=len(selected),
                            expected_rows=EVIDENCE["orig"][code]["input_tables"][table]["rows"])
        if not check["matched"]:
            checks[table]["attempts"] = [dict(representation=a["representation"],
                sha256=__import__("hashlib").sha256(json.dumps(a["identity"], sort_keys=True).encode()).hexdigest())
                for a in check["attempts"]]
    record = dict(code=code, input_checks=checks)
    if all(v["matched"] for v in checks.values()):
        order, trade, cancel = (frames[t] for t in ("order", "trade", "cancel"))
        masked_order, masked_trade, masked_cancel, stats = MASK.mask_tables(order, trade, cancel)
        record["event_checks"] = {}
        for variant, triple in (("orig", (order, trade, cancel)),
                                ("masked", (masked_order, masked_trade, masked_cancel))):
            events = events_from_tables(*triple, CONFIG, continuous_only=False, passthrough_vendor_side=True)
            actual = frame_exactness_identity(events)
            expected = EVIDENCE[variant][code]["factor_events"]
            record["event_checks"][variant] = dict(matched=actual == expected,
                                                   actual_identity=actual if actual != expected else None)
        zero = set(zero_fill_ids(order, trade, cancel))
        ts = pd.to_datetime(order.data_time)
        window = ts.ge(DAY + " 09:30:00") & ts.lt(DAY + " 09:35:00")
        eligible = window & order.order_id.gt(0) & order.qty.gt(0)
        text = order.ord_type.map(lambda v: v.decode() if isinstance(v, bytes) else str(v))
        side = order.side.map(lambda v: v.decode() if isinstance(v, bytes) else str(v))
        zero_mask = order.order_id.isin(zero) & eligible
        record["counts"] = dict(N=int(eligible.sum()), Z=int(zero_mask.sum()),
            Z_M=int((zero_mask & text.eq("M")).sum()), Z_U=int((zero_mask & text.eq("U")).sum()),
            N_buy=int((eligible & side.eq("B")).sum()), N_sell=int((eligible & side.eq("S")).sum()),
            Z_buy=int((zero_mask & side.eq("B")).sum()), Z_sell=int((zero_mask & side.eq("S")).sum()),
            legacy_Z=int(stats["unpublished_zero_fill"]), legacy_R=int(stats["hidden_remainder"]),
            legacy_P_changed=int(stats["execution_only_attribute_changed"]))
    record["wall_seconds"] = time.perf_counter()-started
    return record


def main():
    global TABLES, INDICES, EVIDENCE, MASK, CONFIG
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, choices=(4, 8, 16), default=16)
    args = parser.parse_args()
    start = time.perf_counter()
    manifests = {}
    for variant in ("orig", "masked"):
        result = json.loads((LEGACY / f"{variant}-{DAY}" / "result.json").read_text())
        reference = result["factor_manifests"][0]["manifest_reference"]
        if sha(reference["path"]) != reference["sha256"]:
            raise ValueError("旧运行清单哈希不符")
        document = json.loads(gzip.decompress(Path(reference["path"]).read_bytes()))
        EVIDENCE[variant] = {r["code"]: r for r in document["stock_day_exactness_evidence"]}
        manifests[variant] = reference
    codes = sorted(EVIDENCE["orig"])
    if set(codes) != set(EVIDENCE["masked"]):
        raise ValueError("原始与合并降级股票域不同")
    read_started = time.perf_counter()
    for table in ("order", "trade", "cancel"):
        columns = EVIDENCE["orig"][codes[0]]["input_tables"][table]["columns"]
        TABLES[table] = load_raw(OLD / "szse-input", table, columns=columns)
        INDICES[table] = TABLES[table].groupby("code", sort=False, observed=True).indices
    read_seconds = time.perf_counter()-read_started
    source = ROOT / "reports/2026-10/2026-10-07-old-factor-sse-visibility-evidence/sse_visibility_mask.py"
    spec = importlib.util.spec_from_file_location("legacy_visibility_mask", source)
    MASK = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(MASK)
    CONFIG = cfg()
    compute_started = time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context("fork")) as pool:
        records = list(pool.map(audit_stock, codes, chunksize=8))
    passed = all(all(v["matched"] for v in r["input_checks"].values()) and
                 all(v["matched"] for v in r.get("event_checks", {}).values()) and
                 len(r.get("event_checks", {})) == 2 for r in records)
    write(args.output, dict(schema="sse-visibility-cached-input-audit-v1", date=DAY, passed=passed,
        workers=args.workers, records=records, legacy_manifests=manifests, new_queries=0,
        code_revision=__import__("subprocess").check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        raw_read_seconds=read_seconds, audit_seconds=time.perf_counter()-compute_started,
        wall_seconds=time.perf_counter()-start, script_sha256=sha(__file__), mask_sha256=sha(source)))
    print(json.dumps(dict(passed=passed, stocks=len(records), output=str(args.output),
                          wall_seconds=time.perf_counter()-start)), flush=True)
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
