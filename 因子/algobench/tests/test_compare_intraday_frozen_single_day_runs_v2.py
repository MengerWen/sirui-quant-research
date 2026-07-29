from __future__ import annotations

import importlib.util
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = (
    REPO_ROOT / "scripts" / "compare_intraday_frozen_single_day_runs_v2.py"
)


def _module():
    spec = importlib.util.spec_from_file_location("task16_compare_v2", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _result() -> dict[str, object]:
    funnel = {
        name: 0
        for name in (
            "raw_enumerated_pair_count",
            "basic_rejected_count",
            "segment_rejected_count",
            "missing_segment_rejected_count",
            "quantity_unobservable_rejected_count",
            "quantity_distance_rejected_count",
            "ordinary_price_unobservable_rejected_count",
            "ordinary_price_distance_rejected_count",
            "special_price_unobservable_rejected_count",
            "gate_accepted_count",
            "overlap_checked_count",
            "overlap_rejected_count",
            "candidate_accepted_count",
            "candidate_rows",
        )
    }
    funnel.update(
        {
            "upstream_conserved": True,
            "candidate_conserved": True,
            "all_sink_rows_conserved": True,
        }
    )
    return {
        "pair_schema": "pair_candidates_v5",
        "candidate_policy": {
            "schema_version": "fixed_candidate_policy_v1",
            "policy_hash": "1" * 64,
            "quantity_gate_fraction": 0.10,
            "ordinary_price_hard_gate": False,
            "price_semantics_version": (
                "continuous_price_no_hard_gate_v1"
            ),
        },
        "frozen_parameter_identity": {
            "schema_version": (
                "formal_kernel_params_intraday_fixed_policy_v1"
            ),
            "candidate_hash": "2" * 64,
            "bundle_content_sha256": "3" * 64,
        },
        "funnel_reconciliation": funnel,
        "sink_reconciliation": {"all_sink_rows_conserved": True},
        "candidate_hash": "4" * 64,
        "replacement_ids_hash": "5" * 64,
        "pair_fingerprint": "6" * 64,
        "actual_argv": ["server-task", "--no-resume"],
    }


def test_fixed_snapshot_accepts_only_v5_policy_contract() -> None:
    snapshot = _module()._fixed_snapshot(_result())

    assert snapshot["fixed_policy_contract_failures"] == []
    assert (
        snapshot["funnel"]["ordinary_price_distance_rejected_count"]
        == 0
    )


def test_fixed_snapshot_rejects_price_gate_and_resume() -> None:
    result = _result()
    result["candidate_policy"]["ordinary_price_hard_gate"] = True
    result["actual_argv"] = ["server-task", "--resume"]

    failures = _module()._fixed_snapshot(result)[
        "fixed_policy_contract_failures"
    ]

    assert "ordinary_price_hard_gate_mismatch" in failures
    assert "resume_contract_failed" in failures
