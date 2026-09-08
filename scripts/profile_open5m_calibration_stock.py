#!/usr/bin/env python3
"""Profile the formal collector on one authorized stock-day (diagnostic only)."""

from __future__ import annotations

import argparse
import cProfile
import hashlib
import io
import json
from pathlib import Path
import pstats
import subprocess
import time
from types import SimpleNamespace

import run_open5m_selected_date_calibration as selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "dates-file", "kernel-bundle", "reuse-depth-root", "output-root", "scratch-root", "hot-root"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("date", "code", "expected-revision", "expected-dates-sha256"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=selected.REPO_ROOT, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("diagnostic revision mismatch")
    dates = selected.read_selected_dates(args.dates_file, expected_sha256=args.expected_dates_sha256, expected_count=200)
    if args.date not in dates:
        raise ValueError("diagnostic date is not authorized")
    from algobench.config import load_config
    from algobench.paths import ensure_reuse_paths
    cfg = load_config(args.config)
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    from algobench.formal_reference import load_formal_universe
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE
    from algobench.formal_real_data_calibration import StructuralCalibrationConsumer
    from algobench.event_prestate_accel import prepare_event_prestate_kernel
    from snapshot.io import make_query_spec, iter_table_by_code
    from algobench.ml.artifacts import atomic_write_json
    universe = load_formal_universe(cfg, (args.date,))
    metadata = selected.day_runner._metadata(universe)
    if args.code not in metadata:
        raise ValueError("diagnostic stock is outside the authorized universe")
    parameters, kernel_identity = selected.day_runner.load_calibration_kernels(args.kernel_bundle)
    selected.day_runner.validate_depth_reuse_source(args.reuse_depth_root)
    args.scratch_root.mkdir(parents=True, exist_ok=False)
    args.hot_root.mkdir(parents=True, exist_ok=False)
    args.output_root.mkdir(parents=True, exist_ok=True)
    if (args.output_root / "profile.prof").exists():
        raise ValueError("diagnostic profile already exists")
    progress = args.output_root / "progress.json"
    started = time.perf_counter()
    atomic_write_json(progress, {"phase": "read", "diagnostic_only": True})
    tables = {}
    for table, columns in FORMAL_L2_COLUMNS_BY_TABLE.items():
        query = make_query_spec(args.date, table, (args.code,), columns=columns,
            data_time_upper_bound=f"{args.date} 09:35:00", order_by_code_only=True)
        frames = list(iter_table_by_code(query, arrow_threads=2))
        if len(frames) != 1 or frames[0][0] != args.code:
            raise ValueError(f"diagnostic {table} identity mismatch")
        tables[table] = frames[0][1]
    read_seconds = time.perf_counter() - started
    spec = load_formal_evaluation_specs(selected.REPO_ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    collector = StructuralCalibrationConsumer(cfg=cfg, window_spec=spec, metadata_by_code=metadata,
        parameters=parameters, reuse_depth_supports=True, f40_source_root=args.hot_root)
    prepare_event_prestate_kernel()
    atomic_write_json(progress, {"phase": "profile", "diagnostic_only": True})
    profile = cProfile.Profile()
    output = profile.runcall(collector, SimpleNamespace(date=args.date, code=args.code, **tables))
    profile.dump_stats(args.output_root / "profile.prof")
    for sort in ("cumulative", "tottime"):
        stream = io.StringIO()
        pstats.Stats(profile, stream=stream).strip_dirs().sort_stats(sort).print_stats(65)
        (args.output_root / f"profile-{sort}.txt").write_text(stream.getvalue())
    from algobench.formal_f40_stages import archive_f40_sources
    archive_f40_sources(args.hot_root, args.output_root / "f40_sources.tar", [output.payload["f40_source"]])
    if args.hot_root.exists():
        if any(args.hot_root.iterdir()):
            raise RuntimeError("diagnostic left hot sources")
        args.hot_root.rmdir()
    result = {"diagnostic_only": True, "performance_acceptance_eligible": False,
        "business_revision": revision, "date": args.date, "code": args.code,
        "authorized_dates_sha256": args.expected_dates_sha256,
        "kernel_identity": kernel_identity, "rows": output.payload["rows"],
        "read_seconds": read_seconds, "profiled_worker_seconds": output.payload["worker_seconds"],
        "diagnostic_total_seconds": time.perf_counter() - started,
        "profile_sha256": hashlib.sha256((args.output_root / "profile.prof").read_bytes()).hexdigest()}
    atomic_write_json(args.output_root / "diagnostic_result.json", result)
    atomic_write_json(progress, {"phase": "complete", **result})
    print(json.dumps(result))


if __name__ == "__main__":
    main()
