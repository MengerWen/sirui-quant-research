from __future__ import annotations

import json
from pathlib import Path
import pytest

from research.t0_eval_fixture.wave_spec_schema import (
    WaveSpecValidationError,
    load_and_validate_wave_spec,
    validate_wave_spec,
)


def _valid_xshe_spec() -> dict:
    return {
        "wave_id": "wave1_xshe_sell_decouple",
        "hypothesis_family": "fam_sell_impulse_vs_cancel_v1",
        "market": "XSHE",
        "boards": ["00", "300"],
        "decision_grid_rule": {
            "mode": "grid_plus_wakeup",
            "cutoffs": ["09:31", "09:35", "10:00", "13:05", "14:30"],
            "wakeup_rule": "3s_turnover_or_cancel_gt_2x_hist20d_median",
        },
        "features_added": [
            {"name": "sell_active_dump_3s", "available_offset_ns": 0},
            {"name": "ask_cancel_notional_delta_3s", "available_offset_ns": 0},
        ],
        "max_feature_available_rule": {
            "clock_basis": "R_clock",
            "max_offset_ns": 0,
            "rule": "max_feature_available_at_ns <= decision_at_ns",
        },
        "baseline_ref": {
            "id": "xshe_raw344_stage1b",
            "commit": "0154e2157",
        },
        "kill_condition": {
            "metric": "neutral_vwap_delta.ci95_low_bp",
            "operator": "<=",
            "threshold": 0.0,
            "max_consecutive_waves": 2,
        },
        "inherited_trial_count": 3,
    }


def test_valid_wave_spec_roundtrip(tmp_path: Path):
    spec = validate_wave_spec(_valid_xshe_spec())
    assert spec.market == "XSHE"
    assert spec.boards == ("00", "300")
    assert spec.inherited_trial_count == 3

    p = tmp_path / "wave_spec.json"
    p.write_text(json.dumps(_valid_xshe_spec()), encoding="utf-8")
    loaded = load_and_validate_wave_spec(p, min_expected_trials=3)
    assert loaded == spec


@pytest.mark.parametrize(
    "missing_key",
    [
        "hypothesis_family",
        "market",
        "boards",
        "decision_grid_rule",
        "features_added",
        "max_feature_available_rule",
        "baseline_ref",
        "kill_condition",
        "inherited_trial_count",
    ],
)
def test_missing_any_required_field_rejected(missing_key: str):
    doc = _valid_xshe_spec()
    doc.pop(missing_key)
    with pytest.raises(WaveSpecValidationError, match="缺少必填契约字段"):
        validate_wave_spec(doc)


def test_market_board_mismatch_and_auction_clock_and_lookahead_rejected():
    # 深市混入沪市 688 板块
    bad_board = {**_valid_xshe_spec(), "boards": ["00", "688"]}
    with pytest.raises(WaveSpecValidationError, match="仅允许板块"):
        validate_wave_spec(bad_board)

    # 决策时点落在 09:28 (集合竞价结束静默期) 或 14:58 (收盘集合竞价不可撤单期)
    for bad_clock in ("09:28", "12:00", "14:58"):
        bad_grid = {
            **_valid_xshe_spec(),
            "decision_grid_rule": {"mode": "single_cutoff", "cutoffs": [bad_clock]},
        }
        with pytest.raises(WaveSpecValidationError, match="连续竞价时段"):
            validate_wave_spec(bad_grid)

    # 特征可用时点正偏移 (>0 前视)
    bad_avail = {
        **_valid_xshe_spec(),
        "max_feature_available_rule": {
            "clock_basis": "R_clock",
            "max_offset_ns": 1,
            "rule": "max_feature_available_at_ns <= decision_at_ns",
        },
    }
    with pytest.raises(WaveSpecValidationError, match="max_offset_ns"):
        validate_wave_spec(bad_avail)

    # 深市瞒报前序试跑次数 (< 3)
    bad_trials = {**_valid_xshe_spec(), "inherited_trial_count": 2}
    with pytest.raises(WaveSpecValidationError, match="低于诚实台账下限 3"):
        validate_wave_spec(bad_trials)

    # 已触发熔断的假说族被代码前校验直接拦截
    with pytest.raises(WaveSpecValidationError, match="stagnation_circuit_breaker"):
        validate_wave_spec(
            _valid_xshe_spec(),
            tripped_families=frozenset({"fam_sell_impulse_vs_cancel_v1"}),
        )

    # 规格卡夹带证券代码字面量被拦截
    bad_sec = {**_valid_xshe_spec(), "description": "针对 300750 单票特调"}
    with pytest.raises(WaveSpecValidationError, match="零证券代码"):
        validate_wave_spec(bad_sec)
