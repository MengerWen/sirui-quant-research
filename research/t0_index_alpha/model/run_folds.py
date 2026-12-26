"""深市早盘同折入口。只读签收源，分折原子提交预测和匿名摘要。"""

import argparse
import io
import json
import sys
import time
from hashlib import sha256
from pathlib import Path

import lightgbm
import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.ml.artifacts import atomic_write_bytes, sha256_file
from threadpoolctl import threadpool_limits

from research.t0_modular import contracts, m2_pure_prediction, track_a_factor_factory
from research.t0_wave3_synth import split_regime_lgbm
from research.t0_wave4_joint_oof import decay_curve_engine

from . import comparison, shards
from .comparison import CLOCK, KEY, TARGETS
from .shards import Source, require, track


def encode(doc):
    return json.dumps(doc, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def fingerprint(doc):
    return sha256(encode(doc)).hexdigest()


def _events(source, fold_id, dates, threads, run_id, meter):
    start = time.monotonic()
    stop = source.days.index(dates[-1]) + 1
    panel = source.panel(fold_id, stop)
    loaded = time.monotonic()
    if meter:
        meter.mark("validate_sort")
    predictions, audit = comparison.compare_fold(
        source.days,
        fold_id,
        panel,
        source.features,
        source_sha256=fingerprint(source.pins),
        threads=threads,
        diagnostic=source.diagnostic,
        meter=meter,
    )
    trained = time.monotonic()
    if meter:
        meter.mark("events")
    fields = KEY + CLOCK + ["board", "sigma_bp"] + TARGETS
    intents = panel[fields].loc[panel.date.isin(dates)].copy()
    positions = intents.index.to_numpy()
    has_feature = np.zeros(len(intents), dtype=bool)
    for name in source.features:
        has_feature |= np.isfinite(panel[name].to_numpy(copy=False)[positions])
    intents["has_feature"] = has_feature
    events = predictions.loc[predictions.date.isin(dates)].merge(
        intents[KEY + ["sigma_bp"]], on=KEY, validate="m:1"
    )
    require(
        len(events) == len(intents) * 6
        and set(events.date) == set(dates)
        and not events.duplicated(KEY + ["model_id"]).any(),
        "事件覆盖缺口",
    )
    events["fold"] = f"f{fold_id}"
    events["mode"] = "diagnostic" if source.diagnostic else "strict"
    # 两种离线来源都没有逐模型的历史预测完成回执。保留分值供诊断。
    events["prediction_completed_ns"] = pd.Series(pd.NA, index=events.index, dtype="Int64")
    events.loc[events.status.eq("ok"), "status"] = "diagnostic"
    events["diagnostic_score_bp"] = events.score_bp
    events["score_bp"] = np.nan
    events["usable"] = False
    summaries = []
    for item in audit:
        board = item["board"]
        mask = events.board.eq(board)
        selected = intents.loc[intents.board.eq(board)]
        item["oof_intents"] = len(selected)
        item["missing_clock"] = int((~comparison.clock_proven(selected)).sum())
        item["missing_features"] = int((~selected.has_feature).sum())
        item["missing_label"] = (
            int(selected[TARGETS].isna().any(axis=1).sum()) if source.diagnostic else None
        )
        item["usable_events"] = int(events.loc[mask, "usable"].sum())
        item["coverage"] = (
            events.loc[mask].groupby(["status", "model_id"]).size().unstack(fill_value=0).to_dict()
        )
        info = {"board": board}
        for role, key in (("train", "core"), ("calibration", "val")):
            history = item[key]
            info[role + "_mature_date"] = history.get("mature_max")
            for col in shards.LABEL_CLOCK:
                info[role + "_" + col] = history.get(col)
        for name in events.loc[mask, "model_id"].unique():
            summaries.append(
                {
                    **info,
                    "model_id": name,
                    "model_sha256": fingerprint([run_id, fold_id, name, board, item["core"], item["val"]]),
                }
            )
    metadata = pd.DataFrame(summaries)
    for col in metadata.columns:
        if col.endswith("_ns"):
            metadata[col] = metadata[col].astype("Int64")
    events = events.merge(metadata, on=["board", "model_id"], validate="m:1")
    return events, {
        "boards": audit,
        "panel_rows": len(panel),
        "event_rows": len(events),
        "load_seconds": loaded - start,
        "fit_seconds": trained - loaded,
    }


def _fold(source, fold_id, dates, threads, root, run_id, meter):
    path = root / f"f{fold_id}.parquet"
    receipt = root / f"f{fold_id}.json"
    resumed = receipt.exists()
    if meter:
        meter.fold = f"f{fold_id}"
        meter.mark("resume" if resumed else "load")
    if not resumed:
        start = time.monotonic()
        events, report = _events(source, fold_id, dates, threads, run_id, meter)
        if meter:
            meter.mark("publish")
        buf = io.BytesIO()
        events.to_parquet(buf, engine="pyarrow", index=False, compression="zstd")
        atomic_write_bytes(path, buf.getvalue())
        pin = sha256(buf.getvalue()).hexdigest()
        require(sha256_file(path) == pin, "事件签收失败")
        report.update(
            run_id=run_id,
            fold=f"f{fold_id}",
            dates=dates,
            event_sha256=pin,
            wall_seconds=time.monotonic() - start,
        )
        atomic_write_bytes(receipt, encode({"report": report, "sha256": fingerprint(report)}))
    doc = json.loads(receipt.read_bytes())
    report = doc["report"]
    require(
        fingerprint(report) == doc["sha256"]
        and report["run_id"] == run_id
        and report["dates"] == dates
        and report["fold"] == f"f{fold_id}"
        and path.is_file()
        and sha256_file(path) == report["event_sha256"],
        "断点身份或事件内容不符",
    )
    return {
        "fold": report["fold"],
        "event_rows": report["event_rows"],
        "receipt_sha256": doc["sha256"],
        "reused": resumed,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["diagnostic", "strict"], required=True)
    parser.add_argument("--proof-dir", type=Path)
    parser.add_argument("--proof-sha256")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--threads", type=int, choices=range(1, 17), default=1)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--gate-days", choices=[3, 4], type=int)
    scope.add_argument("--full", action="store_true")
    parser.add_argument("--gate-end")
    parser.add_argument("--phase-trace", action="store_true", help="另存匿名 CPU 与线程池分段回执")
    args = parser.parse_args(argv)
    meter = None
    if args.phase_trace:
        from . import phases

        meter = phases.PhaseMeter()
        meter.mark("source_identity")
    source = Source(track.WanglyNativeMinIO(), args.mode, args.proof_dir, args.proof_sha256)
    days = source.days[117:]
    if args.full:
        require(not args.gate_end, "全期不能指定工程门截止日")
    else:
        end = days.index(args.gate_end or "2024-09-30") + 1
        require(end >= args.gate_days, "工程门交易日不足")
        days = days[end - args.gate_days : end]
    modules = [
        comparison,
        shards,
        contracts,
        track,
        track_a_factor_factory,
        m2_pure_prediction,
        decay_curve_engine,
        split_regime_lgbm,
    ]
    identity = {
        "mode": args.mode,
        "sources": source.pins,
        "factor_collection": track.SZSE344_COLL_REL,
        "label_collection": track.QUOTES_V3_COLL_REL if source.diagnostic else "xshe344.pit.v1",
        "decision_ns": shards.DECISION,
        "exchange": "XSHE",
        "side": "buy",
        "days": days,
        "threads": args.threads,
        "synthetic": getattr(source.reader, "synthetic", False),
        "code": [sha256_file(Path(f)) for f in [__file__, *(m.__file__ for m in modules)]],
        "versions": [sys.version, lightgbm.__version__, np.__version__, pd.__version__, pa.__version__],
        "memory_scaling": "resident_linear",
        "max_core_rows": None,
        "max_val_rows": None,
        "features": len(source.features),
        "trial_count_ledger_base": 20,
        "bh_fdr_screening_ledger_base": 471,
    }
    run_id = fingerprint(identity)
    root = args.output / args.mode
    manifest = root / "identity.json"
    if not manifest.exists():
        atomic_write_bytes(manifest, encode(identity))
    require(manifest.read_bytes() == encode(identity), "断点配置变化，请使用独立输出目录")
    completed = []
    with threadpool_limits(limits=args.threads):
        for i, (_, _, c, d) in enumerate(source.windows):
            selected = [day for day in source.days[c:d] if day in days]
            if selected:
                completed.append(_fold(source, i, selected, args.threads, root, run_id, meter))
        if meter:
            meter.fold = None
            meter.mark("summary")
    report = {"run_id": run_id, "mode": args.mode, "days": len(days), "folds": completed}
    atomic_write_bytes(root / "summary.json", encode(report))
    if meter:
        from uuid import uuid4

        meter.mark(None)
        trace = {
            "summary": report,
            "threads": args.threads,
            "meter_sha256": sha256_file(Path(phases.__file__)),
            "cgroup": "self_v2" if meter.scope is not None else None,
            "stages": meter.rows,
        }
        path = args.output / "phases" / f"{args.mode}-{uuid4().hex}.json"
        atomic_write_bytes(path, encode({"report": trace, "sha256": fingerprint(trace)}))
    print(json.dumps(report))
    return report


if __name__ == "__main__":
    main()
