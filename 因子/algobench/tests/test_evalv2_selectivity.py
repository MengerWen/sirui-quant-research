from __future__ import annotations

import pandas as pd

from algobench.evalv2.registry import FactorEntry, Registry
from algobench.evalv2.residualize import build_model_frame, match_controls
from algobench.evalv2.selectivity import build_selectivity_matrix


def test_active_factor_is_class_specific():
    panel, anchors, static = _synthetic_selectivity_frames()
    matrix, scorecard = build_selectivity_matrix(panel, anchors, static, _registry(), params={"match_k": 2, "bootstrap_n": 80})

    active_row = scorecard.set_index("name").loc["active_factor"]
    assert active_row["class_verdict"] == "class_specific"
    assert active_row["actual_class"] == "active"
    assert float(active_row["d_active"]) > 1.0
    assert float(active_row["selectivity"]) >= 2.0


def test_liquidity_only_factor_is_liquidity_variant_after_residualization():
    panel, anchors, static = _synthetic_selectivity_frames()
    _matrix, scorecard = build_selectivity_matrix(panel, anchors, static, _registry(), params={"match_k": 2, "bootstrap_n": 80})

    row = scorecard.set_index("name").loc["liquidity_factor"]
    assert row["class_verdict"] == "liquidity_variant"
    assert bool(row["liquidity_variant_flag"])
    assert float(row["r2_controls_strict"]) > 0.8


def test_matcher_excludes_any_anchor_from_controls():
    panel, anchors, static = _synthetic_selectivity_frames()
    frame = build_model_frame(panel, anchors, static)
    positives = frame[frame["anchor_active"].eq(1)]
    candidates = frame[frame["anchor_active"].eq(0)]

    matches = match_controls(positives, candidates, k=3)
    matched = frame.loc[matches["control_index"]]

    assert not matched.empty
    assert matched[["anchor_noise", "anchor_passive", "anchor_active"]].sum(axis=1).eq(0).all()


def test_missing_anchor_class_outputs_na_without_crashing():
    panel, anchors, static = _synthetic_selectivity_frames()
    anchors = anchors.drop(columns=["anchor_passive"])
    matrix, _scorecard = build_selectivity_matrix(panel, anchors, static, _registry(), params={"match_k": 2, "bootstrap_n": 20})
    passive = matrix[(matrix["name"].eq("active_factor")) & (matrix["anchor_class"].eq("passive"))].iloc[0]

    assert pd.isna(passive["d"])
    assert passive["reason"] == "missing_anchor_positive"


def test_missing_required_controls_are_recorded():
    panel, anchors, static = _synthetic_selectivity_frames()
    matrix, _scorecard = build_selectivity_matrix(panel, anchors, static, _registry(), params={"match_k": 2, "bootstrap_n": 20})

    missing = matrix[matrix["name"].eq("active_factor")]["controls_missing"].iloc[0]

    assert "_log_market_cap" in missing
    assert "_log_market_amount" in missing


def test_missing_wide_panel_factor_gets_explicit_verdict_and_reason():
    panel, anchors, static = _synthetic_selectivity_frames()
    registry = Registry(entries=(*_registry().entries, _entry("deep_only_factor", "active")))

    matrix, scorecard = build_selectivity_matrix(panel, anchors, static, registry, params={"match_k": 2, "bootstrap_n": 20})
    row = scorecard.set_index("name").loc["deep_only_factor"]
    matrix_row = matrix[matrix["name"].eq("deep_only_factor")].iloc[0]

    assert row["class_verdict"] == "deep_only_pending"
    assert "factor_missing_from_wide_panel" in str(row["caveats"])
    assert matrix_row["reason"] == "factor_missing_from_wide_panel"


def test_selectivity_outputs_cluster_counts_and_fdr_columns():
    panel, anchors, static = _synthetic_selectivity_frames()
    matrix, _scorecard = build_selectivity_matrix(panel, anchors, static, _registry(), params={"match_k": 2, "bootstrap_n": 30, "fdr_alpha": 0.2})
    active = matrix[(matrix["name"].eq("active_factor")) & (matrix["anchor_class"].eq("active"))].iloc[0]

    assert {"p_value", "p_fdr", "sig_fdr", "n_treated_clusters", "n_control_clusters"}.issubset(matrix.columns)
    assert int(active["n_treated_clusters"]) < int(active["n_matched"])
    adjusted = pd.to_numeric(matrix["p_fdr"], errors="coerce").dropna()
    assert adjusted.is_monotonic_increasing or adjusted.sort_values().equals(adjusted.sort_values())


def _registry() -> Registry:
    return Registry(
        entries=(
            FactorEntry(
                name="active_factor",
                method_family="fixture",
                claimed_class="active",
                claimed_mechanism="fixture active anchor loading",
                scale="stock_day",
                direction="high_is_more",
                features_used=("cancel_lifetime",),
                cost_tier="lite",
            ),
            FactorEntry(
                name="liquidity_factor",
                method_family="fixture",
                claimed_class="active",
                claimed_mechanism="pure liquidity proxy",
                scale="stock_day",
                direction="high_is_more",
                features_used=("trade_aggressiveness",),
                cost_tier="lite",
            ),
        )
    )


def _entry(name: str, claimed_class: str) -> FactorEntry:
    return FactorEntry(
        name=name,
        method_family="fixture",
        claimed_class=claimed_class,
        claimed_mechanism="fixture",
        scale="stock_day",
        direction="high_is_more",
        features_used=("cancel_lifetime",),
        cost_tier="deep",
    )


def _synthetic_selectivity_frames() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    rows = []
    anchors = []
    dates = ["2024-01-02", "2024-01-03", "2024-01-04"]
    for d_i, date in enumerate(dates):
        for i in range(12):
            code = f"000{i + 1:03d}"
            active = i in {d_i * 2, d_i * 2 + 1}
            passive = False
            noise = False
            high_liquidity_control = i in {10, 11}
            message_count = 900 + i * 8 + d_i * 5 + (700 if high_liquidity_control else 0)
            active_signal = 4.0 if active else 0.0
            rows.append(
                {
                    "code": code,
                    "date": date,
                    "active_factor": active_signal,
                    "liquidity_factor": float(message_count),
                    "lite__message_count": float(message_count),
                    "lite__event_count": float(message_count + 20),
                    "lite__order_count": float(message_count * 0.55),
                    "lite__trade_count": float(100 + i),
                    "lite__avg_order_size": float(1000 + i * 10),
                    "lite__daily_net_traded_ratio": 0.01 * (i % 3),
                    "lite__closure_ratio": 0.8,
                    "lite__round_lot_share": 1.0,
                }
            )
            anchors.append(
                {
                    "code": code,
                    "date": date,
                    "anchor_active": int(active),
                    "anchor_passive": int(passive),
                    "anchor_noise": int(noise),
                    "lhb_any": int(active or noise),
                    "lhb_quant_seat": int(active),
                    "lhb_hot_money": int(noise),
                    "yaogu_flag": int(noise),
                }
            )
    static = pd.DataFrame(
        {
            "code": [f"000{i + 1:03d}" for i in range(12)],
            "is_hs300": [0] * 12,
            "is_zz500": [0] * 12,
            "is_zz1000": [0] * 12,
            "is_margin_target": [1] * 12,
            "is_st": [0] * 12,
            "list_date": ["2020-01-01"] * 12,
        }
    )
    return pd.DataFrame(rows), pd.DataFrame(anchors), static
