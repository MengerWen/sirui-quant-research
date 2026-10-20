from copy import deepcopy
import hashlib
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

from algobench.formal_calibration_lineage import (
    observed_replay_lineage, reduce_worker_replay_lineages, scientific_code_identity, validate_date_replay_lineage,
)
from algobench.formal_model328_manifest import content_hash
from algobench.formal_runtime_corrected344 import scope_identity
from algobench.replay_options import DEFAULT_REPLAY_OPTIONS

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import calibrate_kernel_scales as scales
import run_open5m_kernel_calibration_szse_history as runner


def test_corrected_kernel_configuration_preserves_all_estimators_and_lanes():
    old = scales.load_full_period_calibration_config(ROOT / "因子/algobench/configs/formal_kernel_calibration_open5m_2024_2026q2_v1.yaml")
    current = scales.load_full_period_calibration_config(ROOT / "因子/algobench/configs/formal_kernel_calibration_open5m_corrected_344_v1.yaml")
    for field in old.__dataclass_fields__:
        if field not in {"schema_version", "study_id", "config_hash", "provenance"}:
            assert getattr(old, field) == getattr(current, field)
    assert old.provenance is None and current.provenance["candidate_retention_policy"] == "none"
    assert current.config_hash != old.config_hash


def preopen_case():
    day = "2026-04-22"
    order = pd.DataFrame(dict(seq=[1, 2, 4], channel_no=[2014] * 3, code=["000001"] * 3,
        qty=[100] * 3, price=[10., 10.01, 10.], side=["B", "S", "B"], order_id=[1, 2, 3], ord_type=["L"] * 3,
        data_time=[f"{day} 09:20:00.000", f"{day} 09:20:01.000", f"{day} 09:30:00.060"]))
    cancel = pd.DataFrame(dict(seq=[3], channel_no=[2014], code=["000001"], qty=[100], order_id=[1],
                               data_time=[f"{day} 09:30:00.050"]))
    trade = pd.DataFrame(columns=runner.REQUIRED_COLUMNS_BY_TABLE["trade"])
    return day, order, trade, cancel


def test_corrected_kernel_reuses_public_preopen_context_and_actual_book():
    from algobench.formal_artifact_graph import Artifact
    from algobench.formal_engine import build_shared_artifacts
    from algobench.event_windows import canonicalize_event_block
    day, order, trade, cancel = preopen_case()
    block = runner.build_calibration_event_block(order, trade, cancel, date=day, code="000001", include_preopen_context=True)
    reference = canonicalize_event_block(runner.build_event_stream(order, trade, cancel), window_spec=runner._load_open5m_window_cached())
    pd.testing.assert_frame_equal(block.frame, reference.frame)
    assert len(block.context_positions) == 2 and len(block.evidence_positions) == 2
    result = build_shared_artifacts(block, required_artifacts={Artifact.PRESTATE, Artifact.LIFECYCLE},
        window_spec=runner._load_open5m_window_cached(), event_replay_mode="fused")
    pre = result.event_prestate
    cancel_row = pre.loc[pre.event_leg.eq("cancel")].iloc[0]
    assert cancel_row.best_bid_tick_pre == 100000
    assert cancel_row.best_ask_tick_pre == 100100
    assert observed_replay_lineage(pre)["replay_options"] == DEFAULT_REPLAY_OPTIONS.metadata()
    plan = runner.build_calibration_query_plan(day, ("000001",), include_preopen_context=True)
    assert plan.data_time_upper_bound == f"{day} 09:35:00"
    assert not plan.data_time_intervals_by_table
    assert plan.table_parallelism == 1 and plan.code_range_page_size == 80


def test_corrected_kernel_does_not_admit_cutoff_closure_evidence():
    day, order, trade, cancel = preopen_case()
    order.loc[2, "data_time"] = f"{day} 09:35:00.000"
    with pytest.raises(ValueError, match="strict evidence cutoff"):
        runner.build_calibration_event_block(order, trade, cancel, date=day, code="000001", include_preopen_context=True)


def test_actual_replay_lineage_rejects_metadata_without_an_observed_contract():
    frame = pd.DataFrame()
    with pytest.raises(ValueError, match="did not execute"):
        observed_replay_lineage(frame)
    frame.attrs.update(replay_options=DEFAULT_REPLAY_OPTIONS.metadata(), trade_price_source="execution-v1")
    with pytest.raises(ValueError, match="did not execute"):
        observed_replay_lineage(frame)
    frame.attrs["replay_options"] = DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata()
    actual = observed_replay_lineage(frame)
    assert actual["scientific_code_sha256"] == scientific_code_identity()["content_sha256"]


def test_scientific_manifest_binds_current_source_bytes():
    result = scientific_code_identity()
    assert result["content_sha256"] == content_hash({k: v for k, v in result.items() if k != "content_sha256"})
    name = "lv2_snapshot_workspace/src/snapshot/replay/options.py"
    assert result["files"][name] == hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
    assert not any("/ml/" in name for name in result["files"])


def test_worker_reduction_keeps_no_evidence_separate_and_rejects_source_drift():
    frame = pd.DataFrame()
    frame.attrs.update(replay_options=DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata(), trade_price_source="execution-v1")
    identity = scope_identity()
    rows = [dict(code="000001", status="observed", feature_scope_identity=identity, **observed_replay_lineage(frame)),
            dict(code="000002", status="no_evidence", feature_scope_identity=identity,
                 scientific_code_sha256=scientific_code_identity()["content_sha256"])]
    result = reduce_worker_replay_lineages(rows, feature_scope_identity=identity)
    assert result == reduce_worker_replay_lineages(list(reversed(rows)), feature_scope_identity=identity)
    assert result["worker_count"] == 2 and result["observed_worker_count"] == 1
    assert result["no_evidence_codes"] == ["000002"]
    validate_date_replay_lineage(result, feature_scope_identity=identity)
    broken = deepcopy(rows)
    broken[0]["scientific_code_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="scientific code"):
        reduce_worker_replay_lineages(broken, feature_scope_identity=identity)
