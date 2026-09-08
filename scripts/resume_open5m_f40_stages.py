#!/usr/bin/env python3
"""复用已核验的单日真实事实，执行当前精确revision的F40阶段。"""

import argparse
import json
from pathlib import Path
import time

import run_open5m_real_data_calibration as day_runner
from calibrate_open5m_f40_stages import calibrate_f40_stages, file_sha256
from algobench.ml.artifacts import atomic_write_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args(argv)
    if day_runner._git_revision() != args.expected_revision:
        raise ValueError("business revision mismatch")
    source = args.source_root.resolve()
    root = args.output_root.resolve()
    if source == root:
        raise ValueError("reuse source and run root must differ")
    started = time.perf_counter()
    result = {"business_revision": args.expected_revision, "source_revision": args.source_revision, "source_root": str(source),
              "date": args.date, "scope": "f40_stages_from_verified_real_facts", "full_factor_bank_benchmark": False}
    try:
        correctness = json.loads((source / "business_correctness.json").read_text())
        summary = json.loads((source / "run_summary.json").read_text())
        if correctness.get("passed") is not True or summary.get("business_revision") != args.source_revision or summary.get("dates") != [args.date]:
            raise ValueError("source raw replay did not pass the requested date/revision contract")
        day = source / "daily_supports" / f"date={args.date}"
        receipt = json.loads((day / "receipt.json").read_text())
        if day_runner.load_reusable_day_pack(day / "day_pack.arrow", day / "receipt.json", expected_identity={k: receipt[k] for k in day_runner.RESUME_IDENTITY_FIELDS}, materialize=False) is None:
            raise ValueError("source day pack failed hash verification")
        atomic_write_json(root / "reuse.json", {"source_day_receipt": str(day / "receipt.json"), "source_day_receipt_sha256": file_sha256(day / "receipt.json"),
            "source_correctness_sha256": file_sha256(source / "business_correctness.json"), "source_summary_sha256": file_sha256(source / "run_summary.json"),
            "reused": ["causal_limit_orders", "passive_trade_events", "quote_tick_metadata"], "recomputed": ["episode_gates", "search_gates", "cost_and_matching_round_1", "cost_and_matching_round_2"]})
        staged = calibrate_f40_stages(output_root=root, source_root=source, source_revision=args.source_revision,
            dates=[args.date], revision=args.expected_revision, dates_sha256="single_day_benchmark_not_formal_200_date_calibration")
        result.update(passed=True, f40_staged_content_sha256=staged["content_sha256"], f40_stages_path=str(root / "f40_stages.json"), formal_parameter_publication=False)
    except Exception as exc:
        result.update(passed=False, error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        result["wall_seconds"] = time.perf_counter()-started
        atomic_write_json(root / "result.json", result)


if __name__ == "__main__":
    main()
