"""Candidate manifest tests for the 330-factor Open5m LightGBM study."""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_candidates import (
    AXIS_ORDER,
    build_candidate_manifest,
    build_formal_candidates,
    build_tree_candidates,
    generate_pairwise_rows,
    legal_value_pairs,
    manifest_bytes,
)
from algobench.ml.open5m_330_contract import (
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
)


@pytest.fixture(scope="module")
def contract():
    return load_open5m_330_contract(DEFAULT_CONFIG_PATH)


@pytest.fixture(scope="module")
def manifest(contract):
    return build_candidate_manifest(contract)


def test_method_candidates_are_exactly_133(manifest) -> None:
    methods = manifest["method_candidates"]
    assert len(methods) == 133
    assert len({row["method_id"] for row in methods}) == 133
    assert sum(row["family"] == "regression" for row in methods) == 105
    assert sum(row["family"] == "ranking" for row in methods) == 28
    for row in methods:
        assert row["history_mode"] in {"full", "rolling"}
        if row["history_mode"] == "rolling":
            assert row["history_half_life"] is None
            assert row["history_window"] in {120, 252}
        else:
            assert row["history_window"] is None
        if row["family"] == "ranking":
            assert row["date_weight_alpha"] == 0.0
            assert row["side"] in {"long", "short"}
            assert row["quantile"] in {0.10, 0.20}
        else:
            assert row["date_weight_alpha"] in {0.0, 0.5, 1.0}
            assert row["side"] is None


def test_pairwise_rows_cover_every_legal_single_value(contract) -> None:
    rows = generate_pairwise_rows(contract.tree_axes, contract.tree_constraints)
    axes = contract.tree_axes.as_mapping()
    for name in AXIS_ORDER:
        seen = {row[name] for row in rows}
        assert seen == set(axes[name]), f"{name} single-value coverage is incomplete"


def test_pairwise_rows_cover_every_legal_value_pair(contract) -> None:
    rows = generate_pairwise_rows(contract.tree_axes, contract.tree_constraints)
    required = legal_value_pairs(contract.tree_axes, contract.tree_constraints)
    observed = set()
    for row in rows:
        for left, right in itertools.combinations(AXIS_ORDER, 2):
            observed.add((left, right, row[left], row[right]))
    missing = set(required) - observed
    assert not missing, f"uncovered legal pairs: {sorted(missing)[:5]}"


def test_pairwise_rows_respect_the_depth_constraint(contract) -> None:
    rows = generate_pairwise_rows(contract.tree_axes, contract.tree_constraints)
    for row in rows:
        if row["max_depth"] > 0:
            assert row["num_leaves"] <= 2 ** row["max_depth"]


def test_pairwise_generation_is_smaller_than_the_cartesian_product(contract) -> None:
    rows = generate_pairwise_rows(contract.tree_axes, contract.tree_constraints)
    axes = contract.tree_axes.as_mapping()
    cartesian = 1
    for name in AXIS_ORDER:
        cartesian *= len(axes[name])
    assert 16 <= len(rows) < cartesian / 100


def test_tree_candidates_carry_anchors_and_baseline(contract, manifest) -> None:
    trees = manifest["tree_candidates"]
    assert len(trees) == manifest["counts"]["tree_candidate_count"]
    assert len({row["tree_id"] for row in trees}) == len(trees)

    anchors = [row for row in trees if "legacy_anchor" in row["roles"]]
    assert len(anchors) == contract.tree_generation.legacy_anchor_count == 16
    assert {row["legacy_anchor_id"] for row in anchors} == {
        f"L{index:02d}" for index in range(1, 17)
    }
    # The 2026-08-19 anchors keep their original values even when those values
    # are not on the new axes.
    l03 = next(row for row in anchors if row["legacy_anchor_id"] == "L03")
    assert l03["max_depth"] == 10
    assert l03["learning_rate"] == 0.02
    assert l03["min_data_in_leaf"] == 2000
    assert l03["feature_fraction"] == 0.5
    assert set(l03["off_axis_fields"]) >= {
        "max_depth", "learning_rate", "min_data_in_leaf", "feature_fraction",
    }

    baselines = [row for row in trees if "naive_baseline" in row["roles"]]
    assert len(baselines) == 1
    baseline = baselines[0]
    for name, value in contract.tree_generation.naive_baseline.items():
        assert baseline[name] == value
    assert not baseline["off_axis_fields"]


def test_tree_candidates_derive_bagging_freq_and_rounds(manifest) -> None:
    for row in manifest["tree_candidates"]:
        expected_freq = 0 if row["bagging_fraction"] >= 1.0 else 1
        assert row["bagging_freq"] == expected_freq
        assert row["max_boost_round"] in {1000, 2000, 4000, 5000, 10000}
        assert row["max_bin"] in {63, 127, 255}
    by_rate = {
        row["learning_rate"]: row["max_boost_round"]
        for row in manifest["tree_candidates"]
    }
    assert by_rate[0.10] == 1000
    assert by_rate[0.05] == 2000
    assert by_rate[0.03] == 4000
    assert by_rate[0.01] == 10000


def test_tree_candidates_are_deduplicated_by_research_identity(manifest) -> None:
    signatures = [
        tuple(row[name] for name in AXIS_ORDER)
        for row in manifest["tree_candidates"]
    ]
    assert len(set(signatures)) == len(signatures)


def test_formal_candidates_are_the_full_cross_product(contract, manifest) -> None:
    counts = manifest["counts"]
    trees = manifest["tree_candidates"]
    formal = manifest["formal_candidates"]
    assert counts["method_candidate_count"] == 133
    assert counts["tree_candidate_count"] == len(trees)
    assert counts["formal_candidate_count"] == len(trees) * 133 == len(formal)
    assert counts["fold_fit_count"] == counts["formal_candidate_count"] * 15
    # 105 regression methods x 2 lanes + 7 Long-20 + 7 Short-20 + 7 pairs.
    assert counts["strategy_result_count"] == 231
    # A pair result freezes two models, so models outnumber results by seven.
    assert counts["final_refit_count"] == 238
    assert counts["test_prediction_task_count"] == 231
    # Grouping the pairs does not change how many boosters are trained.
    assert counts["method_group_count"] == 126
    assert counts["pair_group_count"] == 7
    assert counts["development_task_count"] == 126 * len(trees) * 15
    assert counts["fold_fit_count"] == counts["formal_candidate_count"] * 15
    assert len({row["candidate_id"] for row in formal}) == len(formal)
    observed = {(row["tree_id"], row["method_id"]) for row in formal}
    assert observed == {
        (tree["tree_id"], method["method_id"])
        for tree in trees
        for method in manifest["method_candidates"]
    }


def test_formal_candidate_ids_exclude_runtime_fields(manifest) -> None:
    for row in manifest["formal_candidates"][:50]:
        assert "num_threads" not in row
        assert "worker" not in json.dumps(row)
        assert row["seed"] == 20260918
        assert row["device_type"] == "cpu"
        assert row["candidate_id"].startswith("c330-")


def test_coverage_receipt_records_rejections_and_proof(contract, manifest) -> None:
    receipt = manifest["coverage_receipt"]
    assert receipt["algorithm"] == "constrained_greedy_pairwise_coverage"
    assert receipt["algorithm_version"] == 1
    assert receipt["seed"] == 20260918
    assert receipt["single_value_coverage_complete"] is True
    assert receipt["pair_coverage_complete"] is True
    assert receipt["legal_pair_count"] > 0
    assert receipt["rejected_pair_count"] > 0
    rejected = {tuple(item) for item in receipt["rejected_pairs"]}
    assert ("num_leaves", "max_depth", 63, 3) in rejected
    assert ("num_leaves", "max_depth", 15, 3) in rejected
    assert ("num_leaves", "max_depth", 7, 3) not in rejected
    assert receipt["generated_row_count"] + receipt["added_named_row_count"] \
        - receipt["deduplicated_row_count"] == manifest["counts"]["tree_candidate_count"]


def test_manifest_is_byte_identical_across_runs(contract) -> None:
    first = manifest_bytes(build_candidate_manifest(contract))
    second = manifest_bytes(build_candidate_manifest(contract))
    assert first == second
    payload = json.loads(first.decode("utf-8"))
    assert payload["contract_hash"] == contract.contract_hash()
    assert len(payload["manifest_sha256"]) == 64


def test_manifest_rejects_a_contract_whose_baseline_is_off_axis(contract) -> None:
    broken = build_tree_candidates(contract)
    assert broken  # sanity: the shipped contract builds
    with pytest.raises(ContractError):
        build_formal_candidates(contract, (), contract.methods.method_candidates())


def test_query_level_bagging_is_required_for_rankers(contract, manifest) -> None:
    assert contract.tree_constraints.ranker_query_level_bagging_required is True
    subsampled = [
        row for row in manifest["formal_candidates"]
        if row["family"] == "ranking" and row["bagging_fraction"] < 1.0
    ]
    assert subsampled
    for row in subsampled[:20]:
        assert row["bagging_by_query"] is True
    unsubsampled = [
        row for row in manifest["formal_candidates"]
        if row["family"] == "ranking" and row["bagging_fraction"] >= 1.0
    ]
    for row in unsubsampled[:20]:
        assert row["bagging_by_query"] is False


def test_manifest_script_writes_the_four_artifacts(contract, tmp_path) -> None:
    from algobench.ml.open5m_330_candidates import write_candidate_manifest

    written = write_candidate_manifest(contract, tmp_path)
    for name in (
        "method_candidates.json", "tree_candidate_manifest.json",
        "formal_candidate_manifest.json", "coverage_receipt.json",
    ):
        assert (tmp_path / name).is_file()
    assert written["counts"]["formal_candidate_count"] > 0
    reloaded = json.loads(
        (tmp_path / "tree_candidate_manifest.json").read_text(encoding="utf-8")
    )
    assert reloaded["counts"]["tree_candidate_count"] == len(reloaded["tree_candidates"])
    assert len(reloaded["sha256"]) == 64
