from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.formal_calibration_scratch import (
    OBSERVED_ZERO_CODE,
    UNOBSERVABLE_CODE,
    ScorerCodebook,
    encode_stage_a_stock,
    merge_stage_a_marginal_histograms,
    read_stage_a_fragment,
    reduce_stage_b,
    write_stage_a_fragment,
    write_stage_a_day_pack,
)
from algobench.formal_consensus import DependencyGroup


def _identity() -> dict[str, object]:
    return {
        "business_revision": "a" * 40,
        "calculation_contract_hash": "b" * 64,
        "config_hash": "c" * 64,
        "universe_hash": "d" * 64,
        "kernel_bundle_hash": "e" * 64,
        "scorer_member_set_hash": "f" * 64,
    }


def test_codebook_distinguishes_unobservable_zero_and_positive_with_bounded_error() -> None:
    codebook = ScorerCodebook(16_384, ("f01",))
    values = np.asarray([np.nan, 0.0, 1e-8, 0.25, 1.0])

    codes = codebook.encode(values)
    decoded = codebook.decode(codes)

    assert codes[0] == UNOBSERVABLE_CODE
    assert codes[1] == OBSERVED_ZERO_CODE
    assert np.isnan(decoded[0])
    assert decoded[1] == 0.0
    assert np.max(np.abs(decoded[2:] - values[2:])) <= 1.0 / codebook.bins

    high_resolution = ScorerCodebook(65_536, ("f01",))
    high_codes = high_resolution.encode([0.0, 0.5, 1.0])
    assert high_codes.dtype == np.uint32
    assert high_codes[-1] == 65_537
    np.testing.assert_array_equal(
        high_resolution.decode(high_codes),
        np.asarray([0.0, 0.5, 1.0]),
    )


def test_stage_a_fragment_roundtrip_hashes_schema_and_marginals(tmp_path: Path) -> None:
    codebook = ScorerCodebook(8, ("f01", "f02"))
    manifest = write_stage_a_fragment(
        tmp_path / "date=2026-04-22" / "code=000001.parquet",
        date="2026-04-22",
        code="000001",
        order_ids=[10, 11, 12],
        scorer_values={
            "f01": [0.0, 0.5, np.nan],
            "f02": [1.0, 0.25, 0.0],
        },
        codebook=codebook,
        primitives=pd.DataFrame({"primitive__f16_queue_ratio": [0.0, 0.1, np.nan]}),
        identity=_identity(),
        primitive_samples={"f31.bottleneck_quality": [0.1, 0.5, 0.9]},
    )

    restored, table = read_stage_a_fragment(manifest.path, codebook=codebook)

    assert restored.manifest_sha256 == manifest.manifest_sha256
    assert table.num_rows == 3
    assert restored.payload["physical_sha256"]
    assert restored.payload["logical_sha256"]
    assert restored.payload["marginal_histograms"]["f01"]["unobservable"] == 1
    assert restored.payload["marginal_histograms"]["f01"]["zero"] == 1
    assert restored.payload["marginal_histograms"]["f01"][
        "positive_bin_indices"
    ] == [3]
    assert restored.payload["marginal_histograms"]["f01"]["positive_counts"] == [1]
    assert restored.payload["primitive_sample_counts"] == {
        "f31.bottleneck_quality": 3
    }

    marginal = merge_stage_a_marginal_histograms(
        {"2026-04-22": (restored,)}, codebook=codebook
    )
    assert marginal["f01"].zero_weight == pytest.approx(1 / 3)
    assert marginal["f01"].positive_weight == pytest.approx(1 / 3)
    assert marginal["f02"].total_weight == pytest.approx(1.0)


def test_sparse_marginals_do_not_scale_manifest_with_empty_bins(tmp_path: Path) -> None:
    members = tuple(f"f{index:02d}" for index in range(63))
    codebook = ScorerCodebook(16_384, members)
    manifest = write_stage_a_fragment(
        tmp_path / "fragment.parquet",
        date="2026-04-22",
        code="000001",
        order_ids=[1, 2, 3],
        scorer_values={member: [0.0, 0.5, 1.0] for member in members},
        codebook=codebook,
        primitives=None,
        identity=_identity(),
    )

    assert manifest.path.stat().st_size < 100_000


def test_stage_a_day_pack_keeps_stock_day_logical_fragments(tmp_path: Path) -> None:
    codebook = ScorerCodebook(8, ("f01", "f02"))
    stocks = tuple(
        encode_stage_a_stock(
            date="2026-04-22",
            code=code,
            order_ids=[base, base + 1],
            scorer_scores={"f01": [0.0, 0.5], "f02": [1.0, 0.25]},
            scorer_observable={"f01": [True, False], "f02": [True, True]},
            codebook=codebook,
            primitive_samples={"f31.bottleneck_quality": [0.1, 0.5]},
            identity=_identity(),
        )
        for code, base in (("000002", 20), ("000001", 10))
    )

    manifests = write_stage_a_day_pack(
        tmp_path / "stage_a" / "date=2026-04-22" / "scorer-code.parquet",
        date="2026-04-22",
        stocks=stocks,
        codebook=codebook,
    )

    assert [item.payload["code"] for item in manifests] == ["000001", "000002"]
    assert len({item.payload["fragment_path"] for item in manifests}) == 1
    assert len({item.path for item in manifests}) == 1
    restored, table = read_stage_a_fragment(manifests[1], codebook=codebook)
    assert restored.payload["pack_row_offset"] == 2
    np.testing.assert_array_equal(table["order_id"].to_numpy(), [20, 21])
    assert table["f01"].to_numpy().tolist() == [1, 0]
    marginal = merge_stage_a_marginal_histograms(
        {"2026-04-22": manifests}, codebook=codebook
    )
    assert marginal["f01"].zero_weight == pytest.approx(0.5)
    assert marginal["f01"].positive_weight == 0.0
    assert manifests[0].path.stat().st_size < 20_000


def test_stage_a_rejects_labels_and_detects_physical_tampering(tmp_path: Path) -> None:
    codebook = ScorerCodebook(8, ("f01",))
    with pytest.raises(ValueError, match="forbidden"):
        write_stage_a_fragment(
            tmp_path / "bad.parquet",
            date="2026-04-22",
            code="000001",
            order_ids=[1],
            scorer_values={"f01": [0.0]},
            codebook=codebook,
            primitives=pd.DataFrame({"primitive__forward_return": [1.0]}),
            identity=_identity(),
        )

    manifest = write_stage_a_fragment(
        tmp_path / "good.parquet",
        date="2026-04-22",
        code="000001",
        order_ids=[1],
        scorer_values={"f01": [0.5]},
        codebook=codebook,
        primitives=None,
        identity=_identity(),
    )
    payload = json.loads(manifest.path.read_text(encoding="utf-8"))
    fragment = Path(payload["fragment_path"])
    fragment.write_bytes(fragment.read_bytes() + b"tamper")
    with pytest.raises(ValueError, match="physical hash"):
        read_stage_a_fragment(manifest.path, codebook=codebook)


def test_stage_b_uses_global_cdfs_and_only_derived_code_scans(tmp_path: Path) -> None:
    groups = {
        "L": (DependencyGroup("l", ("l1", "l2")),),
        "P": (DependencyGroup("p", ("p1",)),),
        "C": (DependencyGroup("c", ("c1",)),),
        "R": (DependencyGroup("r", ("r1",)),),
    }
    codebook = ScorerCodebook(128, ("l1", "l2", "p1", "c1", "r1"))
    by_date: dict[str, tuple[object, ...]] = {}
    for date, shift in (("2026-04-21", 0.0), ("2026-04-22", 0.1)):
        scorer_values = {
                "l1": [0.0, 0.2 + shift, 0.8, 1.0],
                "l2": [0.0, 0.4, 0.7 + shift, 0.9],
                "p1": [0.0, 0.3, 0.6, 1.0],
                "c1": [0.0, 0.25, 0.75, 1.0],
                "r1": [0.0, 0.5, 0.8, 1.0],
        }
        if date == "2026-04-22":
            stock = encode_stage_a_stock(
                date=date,
                code="000001",
                order_ids=[1, 2, 3, 4],
                scorer_scores=scorer_values,
                scorer_observable={name: [True] * 4 for name in scorer_values},
                codebook=codebook,
                primitive_samples={"f16.queue_improvement": [0.0, 1.0, 2.0, 3.0]},
                identity=_identity(),
            )
            by_date[date] = write_stage_a_day_pack(
                tmp_path / "stage_a" / f"date={date}" / "scorer-code.parquet",
                date=date,
                stocks=(stock,),
                codebook=codebook,
            )
        else:
            manifest = write_stage_a_fragment(
                tmp_path / "stage_a" / f"date={date}" / "code=000001.parquet",
                date=date,
                code="000001",
                order_ids=[1, 2, 3, 4],
                scorer_values=scorer_values,
                codebook=codebook,
                primitives=pd.DataFrame({"primitive__f16.queue_improvement": [0.0, 1.0, 2.0, 3.0]}),
                identity=_identity(),
            )
            by_date[date] = (manifest,)

    result = reduce_stage_b(
        by_date,
        scorer_codebook=codebook,
        family_groups=groups,
        scratch_root=tmp_path / "stage_b",
        identity=_identity(),
    )

    assert set(result.daily_distributions) == {"2026-04-21", "2026-04-22"}
    assert set(result.daily_tail_moments["2026-04-21"]) == {
        "within_family.L",
        "within_family.P",
        "within_family.C",
        "within_family.R",
        "cross_family",
    }
    assert result.within_family_beta["L"] == 0.0
    assert 0.0 <= result.cross_family_alpha <= 1.0
    assert result.stage_a_manifest_hash and result.marginal_cdf_hash
    assert len(result.group_manifests_by_date["2026-04-21"]) == 1
    assert len(result.family_manifests_by_date["2026-04-21"]) == 1
    assert "family.L" in result.daily_distributions["2026-04-21"]
    assert "f16.queue_improvement" in result.daily_distributions["2026-04-21"]


def test_contiguous_stage_b_matches_legacy_fragment_reduction(tmp_path: Path) -> None:
    groups = {
        family: (DependencyGroup(family.lower(), (member,)),)
        for family, member in zip(("L", "P", "C", "R"), ("l1", "p1", "c1", "r1"))
    }
    values = {
        "l1": [0.0, 0.2, 0.8, 1.0],
        "p1": [0.0, 0.3, 0.7, 1.0],
        "c1": [0.0, 0.4, 0.6, 1.0],
        "r1": [0.0, 0.5, 0.9, 1.0],
    }
    codebook = ScorerCodebook(128, tuple(values))
    stock = encode_stage_a_stock(
        date="2026-04-22",
        code="000001",
        order_ids=[1, 2, 3, 4],
        scorer_scores=values,
        scorer_observable={name: [True] * 4 for name in values},
        codebook=codebook,
        primitive_samples={"f16.queue_improvement": [0.0, 1.0, 2.0, 3.0]},
        identity=_identity(),
    )
    packed = write_stage_a_day_pack(
        tmp_path / "packed" / "scorer-code.parquet",
        date="2026-04-22",
        stocks=(stock,),
        codebook=codebook,
    )
    legacy = write_stage_a_fragment(
        tmp_path / "legacy" / "code=000001.parquet",
        date="2026-04-22",
        code="000001",
        order_ids=[1, 2, 3, 4],
        scorer_values=values,
        codebook=codebook,
        primitives=pd.DataFrame(
            {"primitive__f16.queue_improvement": [0.0, 1.0, 2.0, 3.0]}
        ),
        identity=_identity(),
    )

    packed_result = reduce_stage_b(
        {"2026-04-22": packed},
        scorer_codebook=codebook,
        family_groups=groups,
        scratch_root=tmp_path / "packed_stage_b",
        identity=_identity(),
    )
    legacy_result = reduce_stage_b(
        {"2026-04-22": (legacy,)},
        scorer_codebook=codebook,
        family_groups=groups,
        scratch_root=tmp_path / "legacy_stage_b",
        identity=_identity(),
    )

    assert packed_result.within_family_beta == legacy_result.within_family_beta
    assert packed_result.cross_family_alpha == legacy_result.cross_family_alpha
    assert {
        key: value.to_artifact()
        for key, value in packed_result.daily_distributions["2026-04-22"].items()
    } == {
        key: value.to_artifact()
        for key, value in legacy_result.daily_distributions["2026-04-22"].items()
    }
    assert {
        key: value.to_artifact()
        for key, value in packed_result.daily_tail_moments["2026-04-22"].items()
    } == {
        key: value.to_artifact()
        for key, value in legacy_result.daily_tail_moments["2026-04-22"].items()
    }
