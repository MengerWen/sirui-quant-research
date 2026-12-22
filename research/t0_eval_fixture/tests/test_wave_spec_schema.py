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
            "cutoffs": ["09:31", "09:35", "10:00", "13:05", "14:45"],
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
            "metric": "causal_next_snap_taker_total_delta.ci95_low_bp",
            "operator": "<=",
            "threshold": 0.0,
            "max_consecutive_waves": 2,
        },
        "primary_anchor": "causal_next_snap_taker",
        "primary_horizon": "5m",
        "horizons_evaluated": ["3m", "5m", "15m", "30m"],
        "arm_gating_contract": {
            "varied_dimension": "features",
            "baseline_gating": {"require_positive_edge": True, "min_net_edge_bp": 0.0},
            "candidate_gating": {"require_positive_edge": True, "min_net_edge_bp": 0.0},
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
    bad_board = {**_valid_xshe_spec(), "boards": ["00", "688"]}
    with pytest.raises(WaveSpecValidationError, match="仅允许板块"):
        validate_wave_spec(bad_board)

    for bad_clock in ("09:28", "12:00", "14:58"):
        bad_grid = {
            **_valid_xshe_spec(),
            "decision_grid_rule": {"mode": "single_cutoff", "cutoffs": [bad_clock]},
        }
        with pytest.raises(WaveSpecValidationError, match="连续竞价时段"):
            validate_wave_spec(bad_grid)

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

    bad_trials = {**_valid_xshe_spec(), "inherited_trial_count": 2}
    with pytest.raises(WaveSpecValidationError, match="低于诚实台账下限 3"):
        validate_wave_spec(bad_trials)

    with pytest.raises(WaveSpecValidationError, match="stagnation_circuit_breaker"):
        validate_wave_spec(
            _valid_xshe_spec(),
            tripped_families=frozenset({"fam_sell_impulse_vs_cancel_v1"}),
        )

    bad_sec = {**_valid_xshe_spec(), "description": "针对 300750 单票特调"}
    with pytest.raises(WaveSpecValidationError, match="零证券代码"):
        validate_wave_spec(bad_sec)


def test_first_principles_mechanism_and_anti_cage_gates():
    # 1. 扩时点/扩覆盖实验误用单笔均值 (per_trade_mean) 作淘汰指标 -> 写码前直接拦截边际稀释悖论
    bad_dilution = {
        **_valid_xshe_spec(),
        "position_mode": "stage2_unit",
        "kill_condition": {
            "metric": "causal_next_snap_taker_delta.ci95_low_bp",
            "operator": "<=",
            "threshold": 0.0,
            "max_consecutive_waves": 2,
        },
    }
    with pytest.raises(WaveSpecValidationError, match="边际稀释悖论拦截"):
        validate_wave_spec(bad_dilution)

    # 2. 亚分钟快特征 (3s/15s/l10_imb) 误用 60s 延迟 neutral_vwap 作主淘汰尺 -> 直接拦截
    bad_fast_vwap = {
        **_valid_xshe_spec(),
        "kill_condition": {
            "metric": "neutral_vwap_total_delta.ci95_low_bp",
            "operator": "<=",
            "threshold": 0.0,
            "max_consecutive_waves": 2,
        },
    }
    with pytest.raises(WaveSpecValidationError, match="成交尺与信号半衰期错配拦截"):
        validate_wave_spec(bad_fast_vwap)

    # 3. 亚分钟快特征单绑 >=30m 长持有期而不覆盖 <=10m 短持有期 -> 直接拦截
    bad_long_only = {
        **_valid_xshe_spec(),
        "primary_horizon": "session_end",
        "horizons_evaluated": ["30m", "session_end"],
    }
    with pytest.raises(WaveSpecValidationError, match="持有期与信号半衰期错配拦截"):
        validate_wave_spec(bad_long_only)

    # 4. 稻草人基线双标：基线 require_positive_edge=False 而实验臂 True -> 直接拦截
    bad_strawman = {
        **_valid_xshe_spec(),
        "arm_gating_contract": {
            "varied_dimension": "features",
            "baseline_gating": {"require_positive_edge": False},
            "candidate_gating": {"require_positive_edge": True},
        },
    }
    with pytest.raises(WaveSpecValidationError, match="稻草人基线双标"):
        validate_wave_spec(bad_strawman)

    # 5. 全天正式波次 (fullday_*) 无豁免降级为 E_clock_proxy 分钟线 -> 直接拦截数据源画地为牢
    bad_downgrade = {
        **_valid_xshe_spec(),
        "hypothesis_family": "fullday_multiclock_xshe_v2",
        "max_feature_available_rule": {
            "clock_basis": "E_clock_proxy",
            "max_offset_ns": 0,
            "rule": "max_feature_available_at_ns <= decision_at_ns",
        },
    }
    with pytest.raises(WaveSpecValidationError, match="数据源画地为牢拦截"):
        validate_wave_spec(bad_downgrade)

    # 6. 全天正式波次 (fullday_*) 在 14:35 提前收工，遗漏 14:36..14:55 尾盘高流动性窗口 -> 直接拦截
    bad_no_close_window = {
        **_valid_xshe_spec(),
        "hypothesis_family": "fullday_multiclock_xshe_v2",
        "decision_grid_rule": {
            "mode": "grid_plus_wakeup",
            "cutoffs": ["09:35", "10:30", "13:30", "14:35"],
            "wakeup_rule": "3s_turnover_or_cancel_gt_2x_hist20d_median",
        },
    }
    with pytest.raises(WaveSpecValidationError, match="时段画地为牢拦截"):
        validate_wave_spec(bad_no_close_window)

    # 7. 单股单日设置 2 次死唤醒上限导致盘中失明 -> 直接拦截
    bad_wakeup_cap = {
        **_valid_xshe_spec(),
        "decision_grid_rule": {
            "mode": "grid_plus_wakeup",
            "cutoffs": ["09:35", "10:30", "13:30", "14:45"],
            "wakeup_rule": "3s_turnover_or_cancel_gt_2x_hist20d_median",
            "max_wakeups_per_stock_day": 2,
        },
    }
    with pytest.raises(WaveSpecValidationError, match="max_wakeups_per_stock_day"):
        validate_wave_spec(bad_wakeup_cap)
