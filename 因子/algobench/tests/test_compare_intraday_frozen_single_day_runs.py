from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "compare_intraday_frozen_single_day_runs.py"


def _module():
    spec = importlib.util.spec_from_file_location("task16_compare", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_run(root: Path, *, factor_value: float = 1.5) -> None:
    panel_root = (
        root
        / "algobench"
        / "panel_win0930_0933"
        / "shards"
    )
    panel_root.mkdir(parents=True)
    panel_path = panel_root / "date=2026-03-25.parquet"
    pd.DataFrame(
        [
            {
                "date": "2026-03-25",
                "code": "000001",
                "factor": factor_value,
            }
        ]
    ).to_parquet(panel_path, index=False)
    sha = hashlib.sha256(panel_path.read_bytes()).hexdigest()
    telemetry = {
        "status": "success",
        "date": "2026-03-25",
        "factor_window_token": "win_0930_0933",
        "panel_parquet_sha256": sha,
        "expected_codes": ["000001"],
        "available_codes": ["000001"],
        "no_evidence_codes": [],
        "formal_columns": ["factor"],
        "formal_columns_hash": "a" * 64,
        "pair_candidate_logical_fingerprints": {"000001": "b" * 64},
        "pair_candidate_logical_fingerprints_hash": "c" * 64,
        "pair_candidate_replacement_order_ids": {
            "000001": {"count": 1, "hash": "d" * 64}
        },
        "pair_candidate_replacement_order_ids_hash": "e" * 64,
        "stock_response_telemetry": [
            {"code": "000001", "response_execution_mode": "optimized"}
        ],
        "stock_day_exactness_evidence": [
            {
                "code": "000001",
                "response_winners_sha256": "f" * 64,
            }
        ],
    }
    (panel_root / "date=2026-03-25.telemetry.json").write_text(
        json.dumps(telemetry),
        encoding="utf-8",
    )
    funnel = {
        name: value
        for name, value in {
            "raw_enumerated_pair_count": 4,
            "basic_rejected_count": 0,
            "segment_rejected_count": 0,
            "missing_segment_rejected_count": 0,
            "quantity_gate_rejected_count": 1,
            "limit_price_gate_rejected_count": 1,
            "special_price_unobservable_rejected_count": 0,
            "gate_accepted_count": 2,
            "overlap_checked_count": 2,
            "overlap_rejected_count": 0,
            "candidate_accepted_count": 2,
            "candidate_rows": 2,
            "upstream_conserved": True,
            "candidate_conserved": True,
            "all_sink_rows_conserved": True,
        }.items()
    }
    result = {
        "task": "frozen_single_day",
        "status": "completed",
        "business_status": "completed",
        "acceptance_status": "passed",
        "start": "2026-03-25",
        "end": "2026-03-25",
        "business_revision": "1" * 40,
        "study_config_sha256": "2" * 64,
        "frozen_parameters_sha256": "3" * 64,
        "frozen_parameter_identity": {
            "candidate_hash": "4" * 64,
            "quote_metadata_hashes": ["5" * 64],
        },
        "pair_schema": "pair_candidates_v4",
        "candidate_gate": {
            "quantity_gate_fraction": 0.2,
            "limit_price_gate_ticks": 1,
        },
        "universe_reconciliation": {
            "expected_stock_count": 1,
            "available_stock_count": 1,
            "no_evidence_stock_count": 0,
            "stock_day_progress_count": 1,
            "stock_day_progress_unique_count": 1,
        },
        "funnel_reconciliation": funnel,
        "sink_reconciliation": {
            "candidate_rows": 2,
            "all_sink_rows_conserved": True,
        },
        "quote_tick_contract": {
            "status": "passed",
            "quote_metadata_hashes": ["4" * 64],
        },
        "quote_tick_daily_validation": {
            "2026-03-25": {"status": "passed", "validation_hash": "5" * 64}
        },
        "price_distance_histograms": {
            "2026-03-25": {"ordinary": {"1": 2}}
        },
        "resource_usage": {"wall_seconds": 3.0},
        "wall_seconds": 3.0,
    }
    (root / "INTRADAY_FEASIBILITY_RESULT.json").write_text(
        json.dumps(result),
        encoding="utf-8",
    )


def test_task16_comparison_requires_exact_business_outputs(
    tmp_path: Path,
) -> None:
    module = _module()
    left = tmp_path / "left"
    right = tmp_path / "right"
    _write_run(left)
    _write_run(right)

    payload = module.compare_runs(left, right, date="2026-03-25")

    assert payload["status"] == "passed"
    assert payload["mismatches"] == []
    assert payload["performance_observations"]["exactness_required"] is False


def test_task16_comparison_fails_on_one_factor_value(
    tmp_path: Path,
) -> None:
    module = _module()
    left = tmp_path / "left"
    right = tmp_path / "right"
    _write_run(left)
    _write_run(right, factor_value=1.6)

    payload = module.compare_runs(left, right, date="2026-03-25")

    assert payload["status"] == "failed"
    assert payload["mismatches"] == ["panel_exactness"]
