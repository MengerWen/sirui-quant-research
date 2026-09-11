#!/usr/bin/env python3
"""构建与已验收因子面板严格对齐、可按日恢复的独立日内标签。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from run_open5m_cancel_phase_panel import LABEL, atomic_json, file_hash, validate_dates
from algobench.paths import ensure_reuse_paths, intraday_label_shard_path
from algobench.intraday_label_pipeline import (
    IntradayLabelPriceConsumer, finalize_intraday_label_day,
    load_default_intraday_label_spec, intraday_label_code_revision,
    intraday_label_consumer_name,
)

ROOT = Path(__file__).resolve().parents[1]
SPEC_CONFIG = ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"


def load_spec():
    spec = load_default_intraday_label_spec(SPEC_CONFIG)
    if (spec.return_columns != (LABEL,) or str(spec.anchor_time) != "09:35:00"
            or str(spec.target_start_inclusive) != "09:44:00"
            or str(spec.target_end_exclusive) != "09:45:00"):
        raise ValueError("intraday label contract mismatch")
    return spec


def validate_label(shard, *, day, codes, spec, source_identity=None):
    import numpy as np
    import pandas as pd
    shard = Path(shard)
    meta = json.loads(shard.with_suffix(".manifest.json").read_text())
    marker = json.loads(shard.with_suffix(".complete.json").read_text())
    if marker != {"manifest_sha256": file_hash(shard.with_suffix(".manifest.json"))}:
        raise ValueError("label completion marker mismatch")
    if (meta["status"] != "success" or meta["date"] != day
            or meta["label_spec_hash"] != spec.spec_hash
            or meta["return_columns"] != [LABEL]
            or meta["parquet_sha256"] != file_hash(shard)
            or tuple(meta["expected_codes"]) != tuple(codes)):
        raise ValueError("label manifest/hash/universe mismatch")
    if source_identity is not None and meta.get("source_identity") != source_identity:
        raise ValueError("label source identity mismatch")
    frame = pd.read_parquet(shard)
    if (frame.duplicated(["date", "code"]).any() or set(frame["date"]) != {day}
            or tuple(frame["code"]) != tuple(codes) or len(frame) != meta["output_rows"]
            or frame["label_spec_hash"].nunique() != 1
            or frame["label_spec_hash"].iloc[0] != spec.spec_hash):
        raise ValueError("label rows/identity mismatch")
    a, b = (frame[c].to_numpy(float) for c in spec.price_columns)
    valid = np.isfinite(a) & np.isfinite(b) & (a > 0) & (b > 0)
    expected = np.full(len(frame), np.nan)
    expected[valid] = b[valid] / a[valid] - 1
    np.testing.assert_allclose(frame[LABEL], expected, rtol=1e-13, atol=1e-15, equal_nan=True)
    return frame, meta


def raw_bank_label_source(panel_root, *, only_date=None):
    import pandas as pd
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_raw_bank_startup import list_identity
    from algobench.paths import formal_panel_shard_path

    root = Path(panel_root).resolve()
    paths = {name: root/name for name in ("FACTOR_BANK_RESULT.json", "run_identity.json", "effective_config.json")}
    accepted, identity, effective = (json.loads(paths[name].read_text()) for name in paths)
    dates = tuple(accepted["dates"])
    calendar = effective["formal_dates"]["dates"]
    if (not accepted.get("passed") or not accepted.get("full_universe")
            or identity["business_revision"] != accepted["business_revision"]
            or identity["dates"] != list(dates) or effective["selected_dates"]["dates"] != list(dates)
            or dates != tuple(sorted(set(dates))) or not dates
            or len(calendar) != 601 or calendar != sorted(set(calendar))
            or (calendar[0], calendar[-1]) != ("2024-01-02", "2026-06-30")
            or effective["formal_dates"]["list_sha256"] != list_identity(calendar)
            or not effective["formal_dates"]["accepted_l1_equal"]
            or effective["selected_dates"]["list_sha256"] != list_identity(dates)
            or not set(dates).issubset(calendar)):
        raise ValueError("raw-bank labels require an accepted complete universe and matching source dates")
    if identity["labels_built"]:
        raise ValueError("raw-bank source already includes labels; reuse its accepted label shards")
    window = load_formal_evaluation_specs(SPEC_CONFIG).factor_windows["open5m_v1"]
    if (effective["window_config"]["factor_window_id"] != window.window_id
            or effective["window_config"]["label_family_id"] != load_spec().family_id
            or effective["window_config"]["file_sha256"] != file_hash(SPEC_CONFIG)):
        raise ValueError("raw-bank factor and label window identities differ")
    selected = dates if only_date is None else (only_date,)
    if not set(selected).issubset(dates):
        raise ValueError("label date outside factor contract")
    files = {str(Path(row["path"]).resolve()): row for row in accepted["factor_files"]}
    expected_paths = {day: formal_panel_shard_path(root, day, window_token=window.output_token).resolve()
                      for day in dates}
    if len(accepted["factor_files"]) != len(dates) or set(files) != {str(p) for p in expected_paths.values()}:
        raise ValueError("raw-bank source has missing or duplicate factor shards")
    codes_by_date = {}
    for day in selected:
        path = expected_paths[day]
        record = files.get(str(path))
        if record is None or file_hash(path) != record["sha256"]:
            raise ValueError("raw-bank source factor shard is missing or changed")
        keys = pd.read_parquet(path, columns=["date", "code"])
        if (keys.empty or keys.duplicated(["date", "code"]).any()
                or set(keys.date.astype(str)) != {day}):
            raise ValueError("raw-bank factor shard keys differ from its accepted date")
        codes = tuple(sorted(keys.code.astype(str)))
        if any(len(code) != 6 or not code.isdigit() for code in codes):
            raise ValueError("raw-bank factor codes are not canonical")
        codes_by_date[day] = codes
    run = dict(dates=list(dates), dates_hash=list_identity(dates), revision=accepted["business_revision"])
    provenance = dict(panel_format="raw_bank", factor_source_files={name: file_hash(path) for name, path in paths.items()},
        factor_shards={day: {"path": str(path), "sha256": files[str(path)]["sha256"]}
                       for day, path in expected_paths.items()},
        runtime_content_sha256=effective["runtime"]["content_sha256"])
    return run, codes_by_date, provenance


def build_labels(panel_root, output_root, *, revision, only_date=None, loader=None,
                 scheduler_factory=None, hot_root=None, extract_workers=2,
                 compute_workers=12, parser_threads=2, preserve_workdir=False,
                 panel_format="cancel_phase"):
    ensure_reuse_paths()
    from snapshot.scheduler import DailyScheduler, SchedulerSettings
    from snapshot.query_plan import QueryPlan, append_query_telemetry
    from snapshot.io import DataTimeInterval
    panel_root, output_root = Path(panel_root), Path(output_root)
    provenance = {}
    if panel_format == "raw_bank":
        if output_root.resolve() == panel_root.resolve() or panel_root.resolve() in output_root.resolve().parents:
            raise ValueError("independent raw-bank labels require a separate output directory")
        run, codes_by_date, provenance = raw_bank_label_source(panel_root, only_date=only_date)
        dates = tuple(run["dates"])
    elif panel_format == "cancel_phase":
        run = json.loads((panel_root / "run_manifest.json").read_text())
        full_history = bool(run.get("full_history")) or len(run["dates"]) == 601
        dates = validate_dates(run["dates"], full_history=full_history)
        if run["status"] != "complete" or run["benchmark"]:
            raise ValueError("labels require a complete factor run")
        codes_by_date = {day: tuple(json.loads((panel_root/"days"/day/"manifest.json").read_text())["identity"]["codes"])
            for day in dates if only_date is None or day == only_date}
    else:
        raise ValueError("unknown factor panel format")
    if only_date is not None:
        if only_date not in dates:
            raise ValueError("label date outside factor contract")
        dates = (only_date,)
    spec = load_spec()
    source_identity = {
        "database": os.environ.get("SIRUI_DB_NAME", "l2"),
        "source": "Doris", "label_spec_hash": spec.spec_hash,
        "implementation_hash": intraday_label_code_revision(),
        "entrypoint_hash": file_hash(Path(__file__)),
        "factor_dates_hash": run["dates_hash"],
        "factor_revision": run["revision"],
        **provenance,
    }
    pending, completed = [], []
    for day in dates:
        codes = codes_by_date[day]
        shard = intraday_label_shard_path(output_root, spec.family_id, day)
        if shard.exists() and shard.with_suffix(".complete.json").exists():
            validate_label(shard, day=day, codes=codes, spec=spec, source_identity=source_identity)
            completed.append(day)
        else:
            pending.append(day)
    started = time.perf_counter()
    progress = output_root / "label_progress.json"
    def publish(day=None):
        atomic_json(progress, dict(status="running", completed_days=len(completed),
                    total_days=len(dates), last_completed_date=day,
                    elapsed_seconds=time.perf_counter()-started))
    publish()
    if pending:
        from contextlib import nullcontext
        temporary = (nullcontext(tempfile.mkdtemp(prefix="sirui-intraday-", dir=hot_root))
                     if preserve_workdir else tempfile.TemporaryDirectory(prefix="sirui-intraday-", dir=hot_root))
        with temporary as temp:
            hot = Path(temp)
            if os.name != "nt":
                fs = subprocess.check_output(["findmnt", "-n", "-T", str(hot), "-o", "FSTYPE"], text=True).strip()
                if "fuse" in fs or fs in {"nfs", "nfs4", "cifs"}:
                    raise ValueError("high-frequency progress requires local storage")
            plans = [QueryPlan.create(day, codes_by_date[day], tables=("trade",),
                columns_by_table={"trade": ("code", "channel_no", "seq", "data_time", "price", "qty")},
                data_time_intervals_by_table={"trade": (
                    DataTimeInterval(None, f"{day} 09:35:00"),
                    DataTimeInterval(f"{day} 09:44:00", f"{day} 09:45:00"),
                )}) for day in pending]
            name = intraday_label_consumer_name(spec)
            def commit_day(record, tasks):
                day = str(record.date)
                selected = [t for t in tasks if t.consumer == name]
                if record.status == "failed" or any(t.status not in {"done", "skipped_no_data"} for t in selected):
                    raise ValueError(f"failed label day: {day}")
                payloads = {str(t.code): t.payload if t.status == "done" else {} for t in selected}
                if set(payloads) != set(codes_by_date[day]):
                    raise ValueError(f"incomplete label payloads: {day}")
                _, meta = finalize_intraday_label_day(output_root=output_root, date=day,
                    expected_codes=codes_by_date[day], payloads=payloads, spec=spec,
                    code_revision=source_identity["implementation_hash"],
                    query_data_time_upper_bound=f"{day} 09:45:00")
                shard = intraday_label_shard_path(output_root, spec.family_id, day)
                meta.update(source_identity=source_identity, business_revision=revision,
                            extraction_seconds=float(getattr(record, "elapsed_seconds", 0)),
                            compute_seconds=float(getattr(record, "compute_seconds", 0)),
                            query_intervals=[[None, f"{day} 09:35:00"],
                                             [f"{day} 09:44:00", f"{day} 09:45:00"]])
                atomic_json(shard.with_suffix(".manifest.json"), meta)
                atomic_json(shard.with_suffix(".complete.json"),
                            {"manifest_sha256": file_hash(shard.with_suffix(".manifest.json"))})
                completed.append(day)
                publish(day)
                print(f"label_day={day} completed={len(completed)}/{len(dates)} "
                      f"extract={meta['extraction_seconds']:.3f}s compute={meta['compute_seconds']:.3f}s", flush=True)
            settings = SchedulerSettings.from_env(extract_workers=extract_workers,
                compute_workers=compute_workers, parser_threads_per_stream=parser_threads)
            kwargs = {} if loader is None else {"loader": loader}
            scheduler = (scheduler_factory or DailyScheduler)(settings,
                telemetry_sink=lambda row: append_query_telemetry(row, output_root=hot), **kwargs)
            scheduler.register(name, IntradayLabelPriceConsumer(spec))
            manifest_path = output_root / "scheduler" / f"labels-{dates[0]}-{dates[-1]}.jsonl"
            import shutil
            try:
                scheduler_run = scheduler.run(plans, manifest_path=manifest_path,
                    progress_hot_path=hot / "progress.jsonl",
                    progress_checkpoint_interval_seconds=300, on_day_complete=commit_day)
            finally:
                telemetry_dir = hot / "performance"
                if telemetry_dir.exists():
                    shutil.copytree(telemetry_dir, output_root / "performance", dirs_exist_ok=True)
                if (hot / "progress.jsonl").exists():
                    saved = output_root / "scheduler" / f"progress-{time.time_ns()}.jsonl"
                    saved.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(hot / "progress.jsonl", saved)
            if any(r.status == "failed" for r in scheduler_run.dates) or set(completed) != set(dates):
                raise RuntimeError("label build incomplete; committed days remain resumable")
    result = dict(status="complete", dates=list(dates), label=LABEL,
        factor_revision=run["revision"], business_revision=revision,
        label_spec_hash=spec.spec_hash, source_identity=source_identity,
        processed_days=len(pending), reused_days=len(dates)-len(pending),
        wall_seconds=time.perf_counter()-started,
        shard_root=str(intraday_label_shard_path(output_root, spec.family_id, dates[0]).parent))
    atomic_json(output_root / ("label_canary_result.json" if only_date else "label_result.json"), result)
    atomic_json(progress, dict(status="complete", completed_days=len(dates), total_days=len(dates)))
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--panel-root", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--revision", required=True)
    p.add_argument("--only-date")
    p.add_argument("--panel-format", choices=("cancel_phase", "raw_bank"), default="cancel_phase")
    p.add_argument("--hot-root")
    p.add_argument("--extract-workers", type=int, default=2)
    p.add_argument("--compute-workers", type=int, default=12)
    p.add_argument("--parser-threads", type=int, default=2)
    args = vars(p.parse_args())
    print(json.dumps(build_labels(**args)), flush=True)
