from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

from algobench.formal_calibration_statistics import (
    PARAMETER_GROUP_IDS,
    STATISTICS_SCHEMA_VERSION,
    build_daily_calibration_statistics,
)
from algobench.formal_consensus import FORMAL_SCORER_MEMBER_ORDER


REPO_ROOT = Path(__file__).resolve().parents[3]
RUNNER_SCRIPT = REPO_ROOT / "scripts/run_open5m_real_data_calibration.py"
BUILDER_SCRIPT = REPO_ROOT / "scripts/build_open5m_real_data_calibration_result.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _complete_shard(date: str = "2026-01-02"):
    positive = ([0.1, 0.3, 0.7, 1.0], [0.25] * 4)
    scale = ([1.0, 2.0, 3.0, 4.0], [0.25] * 4)
    distributions = {
        **{
            name: scale
            for name in (
                "f16.queue_improvement",
                "f16.price_priority_ticks",
                "f31.bottleneck_quality",
                "f40.episode_gap_seconds",
                "f40.episode_gap_events",
                "f40.search_gap_seconds",
                "f40.search_gap_events",
                "f40.price_distance_ticks",
                "f40.path_transitions",
                "f85.best_opponent_depth.global",
                "z09.v32",
                "z12.bid_depth.global",
                "z12.ask_depth.global",
                "p03.depletion",
            )
        },
        "f40.best_candidate_weight": positive,
        "f42.best_candidate_response": positive,
        **{f"scorer.{name}": positive for name in FORMAL_SCORER_MEMBER_ORDER},
        **{f"family.{name}": positive for name in "LPCR"},
    }
    tail = {
        f"within_family.{family}": {
            "member_names": [f"{family}1", f"{family}2"],
            "values": [[0.0, 0.0], [0.0, 1.0], [1.0, 0.0], [1.0, 1.0]],
            "weights": [0.25] * 4,
            "threshold": 0.8,
        }
        for family in "LPCR"
    }
    tail["cross_family"] = {
        "member_names": list("LPCR"),
        "values": [[(row >> column) & 1 for column in range(4)] for row in range(16)],
        "weights": [1.0 / 16.0] * 16,
        "threshold": 0.8,
    }
    return build_daily_calibration_statistics(
        schema_version=STATISTICS_SCHEMA_VERSION,
        business_revision="a" * 40,
        calculation_contract_hash="b" * 64,
        config_hash="c" * 64,
        date=date,
        universe_hash="d" * 64,
        input_fingerprints={"real_panel": "e" * 64},
        scorer_member_set_hash="f" * 64,
        kernel_bundle_hash="1" * 64,
        distributions=distributions,
        tail_moments=tail,
        coverage={"stock_days": 10, "orders": 40, "return_labels_read": 0},
        fallback_counts={},
        right_censored_counts={"f40": 0},
        stage_telemetry={"statistics_seconds": 0.01},
    )


def test_builder_requires_complete_dates_receipts_and_recomputed_hashes(
    tmp_path: Path,
) -> None:
    runner = _load(RUNNER_SCRIPT, "calibration_runner_for_builder")
    builder = _load(BUILDER_SCRIPT, "calibration_builder")
    shard = _complete_shard()
    paths = runner.commit_daily_shard(
        shard, output_root=tmp_path, scratch_root=tmp_path / "scratch"
    )

    with pytest.raises(ValueError, match="missing daily shard"):
        builder.build_result(
            output_root=tmp_path,
            expected_dates=("2026-01-02", "2026-01-05"),
            calibration_status="candidate",
        )

    receipt = json.loads(paths.receipt_path.read_text(encoding="utf-8"))
    paths.receipt_path.write_text(
        json.dumps({**receipt, "shard_sha256": "0" * 64}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="hash"):
        builder.build_result(
            output_root=tmp_path,
            expected_dates=("2026-01-02",),
            calibration_status="candidate",
        )


def test_builder_emits_fourteen_groups_bundle_and_result_without_formal_link(
    tmp_path: Path,
) -> None:
    runner = _load(RUNNER_SCRIPT, "calibration_runner_complete")
    builder = _load(BUILDER_SCRIPT, "calibration_builder_complete")
    shard = _complete_shard()
    runner.commit_daily_shard(
        shard, output_root=tmp_path, scratch_root=tmp_path / "scratch"
    )

    result = builder.build_result(
        output_root=tmp_path,
        expected_dates=(shard.date,),
        calibration_status="candidate",
    )

    assert tuple(result["parameter_groups"]) == PARAMETER_GROUP_IDS
    assert (tmp_path / "result.json").is_file()
    bundle = json.loads((tmp_path / "calibration_bundle.json").read_text("utf-8"))
    assert bundle["schema_version"] == "open5m-real-data-consensus-calibration-v2"
    assert bundle["calibration_status"] == "candidate"
    assert tuple(bundle["scorer_member_order"]) == FORMAL_SCORER_MEMBER_ORDER
    assert set(bundle["scorer_cdfs"]) == set(FORMAL_SCORER_MEMBER_ORDER)
    assert set(bundle["family_cdfs"]) == set("LPCR")
    assert np.isfinite(np.asarray(list(bundle["family_threshold"].values()))).all()
    assert not (tmp_path / "formal-results").exists()

