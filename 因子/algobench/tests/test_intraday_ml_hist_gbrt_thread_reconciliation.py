from __future__ import annotations

import json
from pathlib import Path


CONFIG = (
    Path(__file__).resolve().parents[1]
    / "configs"
    / "intraday_ml_hist_gbrt_thread_reconciliation_v1.json"
)


def test_hist_gbrt_thread_reconciliation_preserves_scientific_identity() -> None:
    payload = json.loads(CONFIG.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "intraday_ml_hist_gbrt_thread_reconciliation_v1"
    assert payload["source_business_revision"] == (
        "9145ecaef84290bb1af4b4c3aaa7992daaf72d28"
    )
    assert payload["effective_runtime_contract"] == {
        "training_threads": 1,
        "attribution_inference_threads": 8,
        "basis": (
            "formal_attribution_cpu_lane_capacity_and_all_six_"
            "hist_gbrt_outer_unit_result_records"
        ),
        "result_order": "frozen",
    }
    assert {row["declared_threads"] for row in payload["stale_declarations"]} == {14}
    assert all(row["effective"] is False for row in payload["stale_declarations"])
    assert payload["evidence_requirements"]["outer_unit_count"] == 6
    assert payload["evidence_requirements"]["all_outer_units_must_record_threads"] == 8
    assert payload["evidence_requirements"]["runtime_cpu_lane_capacity"] == 8
    assert payload["evidence_requirements"]["restricted_label_roles_opened"] == []
    assert payload["scientific_effect"] == {
        "candidate_selection_changed": False,
        "development_oof_changed": False,
        "champion_selection_changed": False,
        "freeze_pipeline_selection_changed": False,
        "attribution_selection_eligible": False,
        "historical_hash_bound_contract_bytes_modified": False,
        "development_rerun_required": False,
    }
