from __future__ import annotations

from copy import deepcopy
import importlib.util
from pathlib import Path
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "scripts" / "validate_preregister.py"


def _load_validator_module():
    spec = importlib.util.spec_from_file_location("validate_preregister", SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {SCRIPT_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


validator = _load_validator_module()


def _registry():
    return validator.load_registry(REPO_ROOT / "PLAN" / "factor_preregister.yaml")


def _v2_registry():
    return validator.load_registry(
        REPO_ROOT
        / "PLAN"
        / "factor_preregister_2026q2_intraday_feasibility_v2.yaml"
    )


def test_frozen_registry_has_expected_factor_and_column_inventory():
    stats = validator.validate_document(_registry(), repo_root=REPO_ROOT)

    assert stats["main_base_factors"] == 52
    assert stats["ctrl_base_factors"] == 5
    assert stats["specification_variants"] == 71
    assert stats["formal_columns"] == 213
    assert stats["statuses"] == {"blocked": 9, "preregistered": 201, "rejected": 3}
    assert stats["execution_classes"] == {
        "stock_day_scorer": {"specifications": 55, "columns": 165},
        "blocked": {"specifications": 2, "columns": 6},
        "rejected": {"specifications": 1, "columns": 3},
        "unsupported": {"specifications": 13, "columns": 39},
    }
    assert stats["layers"] == {
        "layer1": {"base_factors": 8, "specifications": 14, "columns": 42},
        "layer2": {"base_factors": 12, "specifications": 14, "columns": 42},
        "layer3": {"base_factors": 7, "specifications": 7, "columns": 21},
        "layer4": {"base_factors": 13, "specifications": 13, "columns": 39},
        "layer5": {"base_factors": 6, "specifications": 9, "columns": 27},
        "layer6": {"base_factors": 6, "specifications": 7, "columns": 21},
        "ctrl": {"base_factors": 5, "specifications": 7, "columns": 21},
    }


def test_registry_freezes_server_measured_coverage_and_szse_research_filter():
    document = _registry()

    assert document["research_scope"]["research_start"] == "2020-01-02"
    assert document["dataset_splits"]["train"]["start"] == "2020-01-02"
    assert document["data_coverage"] == validator.EXPECTED_DATA_COVERAGE
    assert all(
        record["train_period"]["start"] == "2020-01-02"
        for record in document["records"]
    )

    document["data_coverage"]["ingest_failures"] = 1
    with pytest.raises(validator.PreregisterValidationError, match="data_coverage"):
        validator.validate_document(document, repo_root=REPO_ROOT)


def test_shared_artifacts_are_ready_and_stage2_registry_is_absent():
    document = _registry()
    factor34 = [record for record in document["records"] if record["base_factor_id"] == "f34"]

    assert document["artifact_registry"] == validator.EXPECTED_ARTIFACT_REGISTRY
    assert document["parameter_sets"]["params_set43"]["shock_normalization_version"] == (
        "queue_ahead_increase_fraction_v1"
    )
    assert document["parameter_sets"]["params_set43_formal_v2"][
        "shock_normalization_version"
    ] == "market_impact_v1"
    factor43_formal = [
        record
        for record in document["records"]
        if record["specification_id"] == "f43_formal_v2"
    ]
    assert len(factor43_formal) == 3
    assert {record["logic"] for record in factor43_formal} == {
        "queue_dilution_response_formal"
    }
    assert all("market_impact" in record["dependencies"] for record in factor43_formal)
    assert {record["supersedes_record_id"] for record in factor43_formal} == {
        "f43_default_v1_count",
        "f43_default_v1_qty",
        "f43_default_v1_amount",
    }
    assert len(factor34) == 3
    assert {record["status"] for record in factor34} == {"preregistered"}
    assert all("chain" in record["dependencies"] for record in factor34)
    assert {record["status_reason"] for record in factor34} == {None}
    assert "stage2_processor_registry" not in document
    assert set(document["artifact_registry"]) == {
        "fifo_queue",
        "chain",
        "market_impact",
    }


def test_validator_classifies_retired_producers_as_unsupported() -> None:
    stats = validator.validate_document(_registry(), repo_root=REPO_ROOT)
    assert stats["execution_classes"]["unsupported"] == {
        "specifications": 13,
        "columns": 39,
    }
    document = _registry()
    assert set(document["unsupported_base_factor_ids"]) == {
        "f39",
        "f48",
        "f49",
        "f50",
        "f53",
        "ctrl05",
    }
    blocked = [record for record in document["records"] if record["status"] == "blocked"]
    assert {record["specification_id"] for record in blocked} == {
        "f03_wall_v1",
        "f03_event_v1",
        "f39_default_v1",
    }


def test_v2_active_inventory_has_no_placebo_or_random_control() -> None:
    from algobench.formal_preregister_loader import select_study_registry

    selection = select_study_registry(_v2_registry())
    active = selection.active_records
    active_base_ids = {str(record["base_factor_id"]) for record in active}

    assert len(active) == 165
    assert all("placebo" not in record["dependencies"] for record in active)
    assert all(record["calibration"] != "calib_placebo" for record in active)
    assert active_base_ids.isdisjoint({"f39", "f48", "f49", "f50"})
    assert "ctrl05" not in active_base_ids
    assert {"f11", "f18", "f51"}.issubset(active_base_ids)
    stats = validator.validate_document(_v2_registry(), repo_root=REPO_ROOT)
    assert stats["valid"] is True
    assert stats["active_placebo_dependencies"] == 0
    assert stats["active_calib_placebo_records"] == 0


def test_validator_accepts_documented_positional_v4_registry_path(capsys) -> None:
    path = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v4.yaml"

    assert validator.main([str(path)]) == 0
    assert "factor_preregister validation passed" in capsys.readouterr().out


def test_validator_rebuilds_every_formal_name_with_formal_naming():
    document = _registry()
    document["records"][0]["formal_column"] += "_tampered"

    with pytest.raises(validator.PreregisterValidationError, match="formal_column mismatch"):
        validator.validate_document(document, repo_root=REPO_ROOT)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda records: records[1].__setitem__("short_alias", records[0]["short_alias"]), "duplicate short_alias"),
        (lambda records: records[0].__setitem__("plan_layer", "layer7"), "illegal plan_layer"),
        (lambda records: records[0].__setitem__("dependencies", ["direct_doris"]), "illegal dependencies"),
    ],
)
def test_validator_rejects_duplicate_alias_illegal_layer_and_dependency(mutation, message):
    document = _registry()
    mutation(document["records"])

    with pytest.raises(validator.PreregisterValidationError, match=message):
        validator.validate_document(document, repo_root=REPO_ROOT)


def test_validator_requires_complete_reciprocal_raw_idio_pairs():
    document = _registry()
    idio = next(record for record in document["records"] if record["decomposition"] == "decomp_idiosyncratic")
    idio["paired_formal_column"] = None

    with pytest.raises(validator.PreregisterValidationError, match="decomposition pair"):
        validator.validate_document(document, repo_root=REPO_ROOT)


def test_validator_requires_three_aggregation_records_per_specification():
    document = _registry()
    specification_id = document["records"][0]["specification_id"]
    document["records"] = [
        record
        for record in document["records"]
        if not (record["specification_id"] == specification_id and record["aggregation"] == "amount")
    ]

    with pytest.raises(validator.PreregisterValidationError, match="aggregation family"):
        validator.validate_document(document, repo_root=REPO_ROOT)


def test_validator_requires_frozen_aggregation_order() -> None:
    document = _registry()
    specification_id = document["records"][0]["specification_id"]
    indexes = [
        index
        for index, record in enumerate(document["records"])
        if record["specification_id"] == specification_id
    ]
    document["records"][indexes[0]], document["records"][indexes[1]] = (
        document["records"][indexes[1]],
        document["records"][indexes[0]],
    )

    with pytest.raises(validator.PreregisterValidationError, match="must be ordered"):
        validator.validate_document(document, repo_root=REPO_ROOT)


def test_validator_rejects_missing_or_cyclic_supersession() -> None:
    document = _registry()
    newest = next(
        record for record in document["records"] if record["record_id"] == "f43_formal_v2_count"
    )
    newest["supersedes_record_id"] = "missing_record"
    with pytest.raises(validator.PreregisterValidationError, match="supersedes missing"):
        validator.validate_document(document, repo_root=REPO_ROOT)

    document = _registry()
    newest = next(
        record for record in document["records"] if record["record_id"] == "f43_formal_v2_count"
    )
    oldest = next(
        record for record in document["records"] if record["record_id"] == "f43_default_v1_count"
    )
    oldest["supersedes_record_id"] = newest["record_id"]
    with pytest.raises(validator.PreregisterValidationError, match="cycle detected"):
        validator.validate_document(document, repo_root=REPO_ROOT)


def test_validator_closes_execution_mappings_and_reference_provenance() -> None:
    document = _registry()
    stats = validator.validate_document(document, repo_root=REPO_ROOT)
    mappings = stats["execution_mappings"]

    assert set(mappings["unsupported"]) == {
        "ctrl01_default_v1",
        "ctrl02_default_v1",
        "ctrl03_default_v1",
        "ctrl04_default_v1",
        "ctrl05_default_v1",
        "ctrl05_pairing_v3",
        "ctrl05_wide_no_same_side_v2",
        "f39_default_v1",
        "f48_default_v1",
        "f49_default_v1",
        "f50_default_v1",
        "f53_idio_v1",
        "f53_raw_v1",
    }
    assert mappings["blocked"] == {
        "f03_event_v1": (
            "event-only cancel urgency scorer is not registered; hybrid is the implemented formal identity"
        ),
        "f03_wall_v1": (
            "wall-only cancel urgency scorer is not registered; hybrid is the implemented formal identity"
        ),
    }
    assert document["reference_data_provenance"] == (
        validator.EXPECTED_REFERENCE_DATA_PROVENANCE
    )

    document["reference_data_provenance"]["cache_root"] = "anchors/raw/rqdata/"
    with pytest.raises(validator.PreregisterValidationError, match="reference_data_provenance"):
        validator.validate_document(document, repo_root=REPO_ROOT)
