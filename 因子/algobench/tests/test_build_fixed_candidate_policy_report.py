from __future__ import annotations

import importlib.util
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "build_fixed_candidate_policy_report.py"


def _module():
    spec = importlib.util.spec_from_file_location("fixed_policy_report", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _day() -> dict[str, object]:
    candidate_rows = 4
    return {
        "date": "2026-03-25",
        "pair_candidate_schema_version": "pair_candidates_v5",
        "candidate_policy_schema_version": "fixed_candidate_policy_v1",
        "candidate_policy_hash": "a" * 64,
        "quantity_gate_fraction": 0.10,
        "ordinary_price_hard_gate": False,
        "price_semantics_version": "continuous_price_no_hard_gate_v1",
        "pair_candidate_funnel": {
            "raw_enumerated_pair_count": 10,
            "basic_rejected_count": 1,
            "segment_rejected_count": 1,
            "missing_segment_rejected_count": 0,
            "quantity_unobservable_rejected_count": 1,
            "quantity_distance_rejected_count": 1,
            "ordinary_price_unobservable_rejected_count": 1,
            "ordinary_price_distance_rejected_count": 0,
            "special_price_unobservable_rejected_count": 1,
            "overlap_checked_count": 4,
            "overlap_rejected_count": 0,
            "candidate_accepted_count": candidate_rows,
            "candidate_rows": candidate_rows,
            "price_hard_gate_applied": False,
            "upstream_conserved": True,
            "candidate_conserved": True,
            "all_sink_rows_conserved": True,
        },
        "pair_sink_telemetry": {
            name: {"consume_rows": candidate_rows}
            for name in ("calibration", "gate_calibration", "summary")
        },
        "expected_codes": ["000001", "000002"],
        "available_codes": ["000001"],
        "no_evidence_codes": ["000002"],
        "stock_day_phase_rows": [
            {"code": "000001", "evidence_status": "available"},
            {"code": "000002", "evidence_status": "no_evidence"},
        ],
        "quote_tick_contract": {"status": "passed"},
        "pair_candidate_logical_fingerprints": {"000001": "v5:abc"},
        "price_distance_histograms": {
            "ordinary": {
                "normalized_tick_distance_histogram": {
                    "0": 1,
                    "1": 1,
                    "11+": 2,
                }
            }
        },
    }


def test_report_accepts_conserved_fixed_policy_evidence():
    module = _module()
    report = module.build_fixed_candidate_policy_report(
        [_day()],
        resource_evidence={"guard": "passed"},
    )

    assert report["schema_version"] == "fixed_candidate_policy_report_v1"
    assert report["ordinary_price_hard_gate"] is False
    assert report["ordinary_price_distance_over_10_retained_count"] == 2
    assert report["acceptance_status"] == "passed"


def test_report_fails_closed_on_price_rejection_or_missing_resources():
    module = _module()
    day = _day()
    day["pair_candidate_funnel"]["ordinary_price_distance_rejected_count"] = 1

    report = module.build_fixed_candidate_policy_report([day])

    assert report["acceptance_status"] == "failed"
    assert "resource_evidence_missing" in report["acceptance_failures"]
    assert any(
        "ordinary_price_distance_rejection_nonzero" in failure
        for failure in report["acceptance_failures"]
    )
