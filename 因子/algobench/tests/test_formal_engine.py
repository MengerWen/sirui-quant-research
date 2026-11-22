from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from algobench.formal_engine import (
    EngineConfig,
    FormalFactorEngine,
    FormalStockDayResult,
    PreregisterCatalog,
    ScorerRegistration,
    ScorerRegistry,
    SHARED_ARTIFACT_EXCLUSIVE_PHASES,
    SHARED_ARTIFACT_PHASES,
    ScoreParameters,
    _aligned_capture_scores,
    build_shared_artifacts,
    diagnostic_column,
    make_open5m_kernel_calibration_sink,
)
from algobench.formal_artifact_graph import Artifact, persisted_artifacts
from algobench.formal_calibration_sufficient import CalibrationSufficientSink
from algobench.formal_pairing import PairCandidateStore, pair_candidate_fingerprint
from algobench.formal_pair_stream import ReducedPairCandidateSource
from algobench.formal_scorers import FORMAL_SCORER_LOGICS, build_formal_scorer_registry
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.event_windows import canonicalize_event_block
from algobench.formal_naming import FORMAL_NAME_DIMENSIONS, parse_formal_column_name
from algobench.historical_baselines import HIST_BASELINE_SCHEMA_VERSION


@pytest.mark.parametrize("canonical_input", [False, True])
@pytest.mark.parametrize("include_order_prestate", [False, True])
def test_shared_row_identities_match_each_independent_artifact(canonical_input, include_order_prestate):
    from algobench.formal_exactness import frame_exactness_identity
    events = _synthetic_events()
    source = canonicalize_event_block(events) if canonical_input else events
    required = {Artifact.LIFECYCLE, Artifact.PRESTATE}
    if include_order_prestate:
        required.add(Artifact.ORDER_PRESTATE)
    artifacts = build_shared_artifacts(source, required_artifacts=required,
        capture_exactness_evidence=True, build_pair_stock_context_on_return=False)
    identities = artifacts.exactness_evidence["artifacts"]
    assert identities["input_events"] == frame_exactness_identity(source.frame if canonical_input else source)
    for key in ("event_prestate", "order_prestate", "lifecycle", "market_impacts"):
        assert identities[key] == frame_exactness_identity(getattr(artifacts, key))
    from algobench.event_windows import split_event_windows
    windows = split_event_windows(canonicalize_event_block(events))
    from snapshot.replay.visible import project_observable_frame
    observable = project_observable_frame(windows.evidence_events, artifacts.event_prestate.attrs["szse_observable_projection"])
    assert identities["evidence_events"] == frame_exactness_identity(observable)
    canonical = dict(identities["canonical_events"])
    for key in ("context_rows", "evidence_rows", "future_rows"):
        canonical.pop(key)
    assert canonical == frame_exactness_identity(artifacts.canonical_events)
    assert artifacts.phase_seconds["shared_exactness_identity"] > 0


REPO_ROOT = Path(__file__).resolve().parents[3]
PREREGISTER_PATH = REPO_ROOT / "PLAN" / "factor_preregister.yaml"
Q2_PREREGISTER_PATH = (
    REPO_ROOT / "PLAN" / "factor_preregister_2026q2_logic.yaml"
)
DAY = "2024-01-02"
CHANNEL = 2014


def test_capture_score_alignment_reuses_exact_order_vector_without_copy() -> None:
    scores = pd.Series(
        np.asarray([0.1, 0.7], dtype=np.float64),
        index=pd.Index([11, 22], name="order_id"),
    )

    aligned = _aligned_capture_scores(
        scores,
        np.asarray([11, 22], dtype=np.int64),
    )

    np.testing.assert_array_equal(aligned, [0.1, 0.7])
    assert np.shares_memory(aligned, scores.to_numpy(copy=False))
    assert not aligned.flags.writeable


def test_capture_score_alignment_preserves_sparse_order_semantics() -> None:
    scores = pd.Series(
        [0.7, 0.1],
        index=pd.Index([22, 11], name="order_id"),
        dtype="float64",
    )

    aligned = _aligned_capture_scores(
        scores,
        np.asarray([11, 22, 33], dtype=np.int64),
    )

    np.testing.assert_allclose(aligned[:2], [0.1, 0.7])
    assert np.isnan(aligned[2])
    assert not aligned.flags.writeable


def test_phase_persistence_matrix_is_explicit() -> None:
    assert persisted_artifacts("train") == {Artifact.PAIRS}
    assert persisted_artifacts("score") == frozenset()
    assert persisted_artifacts("all") == {Artifact.PAIRS}
    assert "PLACEBO" not in Artifact.__members__
    assert (
        "placebo_sufficient"
        not in FormalStockDayResult.__dataclass_fields__
    )


def _event(
    seq: int,
    wall_time: str,
    etype: str,
    *,
    code: str = "000001",
    order_id: int = 0,
    bid_id: int = 0,
    ask_id: int = 0,
    qty: int = 0,
    price_tick: int = 0,
    side: str = "",
    ord_type: str = "",
) -> dict[str, object]:
    return {
        "channel_no": CHANNEL,
        "seq": seq,
        "ts": pd.Timestamp(f"{DAY} {wall_time}"),
        "etype": etype,
        "code": code,
        "side": side,
        "price_tick": price_tick * 100,
        "qty": qty,
        "order_id": order_id,
        "bid_id": bid_id,
        "ask_id": ask_id,
        "ord_type": ord_type,
    }


def _synthetic_events(code: str = "000001") -> pd.DataFrame:
    return pd.DataFrame(
        [
            _event(1, "09:29:59.980", "order", code=code, order_id=901, qty=500, price_tick=100, side="B", ord_type="L"),
            _event(2, "09:29:59.990", "order", code=code, order_id=902, qty=300, price_tick=101, side="S", ord_type="L"),
            _event(3, "09:29:59.995", "order", code=code, order_id=903, qty=300, price_tick=102, side="S", ord_type="L"),
            # Partial two-level fill, then exit of the remainder.
            _event(10, "09:30:01.000", "order", code=code, order_id=1, qty=100, price_tick=102, side="B", ord_type="L"),
            _event(11, "09:30:01.010", "trade", code=code, bid_id=1, ask_id=902, qty=40, price_tick=101),
            _event(12, "09:30:01.020", "trade", code=code, bid_id=1, ask_id=903, qty=20, price_tick=102),
            _event(13, "09:30:01.030", "cancel", code=code, order_id=1, qty=40),
            # Near-touch unfilled cancellation.
            _event(20, "09:31:00.000", "order", code=code, order_id=2, qty=200, price_tick=100, side="B", ord_type="L"),
            _event(21, "09:31:00.010", "cancel", code=code, order_id=2, qty=200),
            # Clear the remaining asks before a market buy: opponent BBO is unavailable.
            _event(30, "09:32:00.000", "cancel", code=code, order_id=902, qty=260),
            _event(31, "09:32:00.010", "cancel", code=code, order_id=903, qty=280),
            _event(32, "09:32:01.000", "order", code=code, order_id=3, qty=300, price_tick=0, side="B", ord_type="M"),
            _event(33, "09:32:01.000", "cancel", code=code, order_id=3, qty=300),
            # Right-censored order.
            _event(90, "10:29:59.999", "order", code=code, order_id=4, qty=400, price_tick=99, side="B", ord_type="L"),
        ]
    )


def _load_document() -> dict[str, object]:
    return yaml.safe_load(PREREGISTER_PATH.read_text(encoding="utf-8"))


def _synthetically_calibrated_document() -> dict[str, object]:
    document = deepcopy(_load_document())
    wanted = set(FORMAL_SCORER_LOGICS)
    selected_params = {
        record["params_set_id"]
        for record in document["records"]
        if record["base_logic"] in wanted
    }
    for params_id in selected_params:
        values = document["parameter_sets"][params_id]
        for key, value in list(values.items()):
            if value == "pending_calibration":
                values[key] = 1.0
        values.update(
            {
                "theta_wall_seconds": 1.0,
                "theta_events": 1.0,
                "p": 1.0,
                "theta_bbo_ticks": 1.0,
                "theta_marketability_ticks": 1.0,
                "c_depth_consumption": 1.0,
                "c_quantity_reduction": 1.0,
                "c_level_span": 1.0,
                "c_queue_improvement": 1.0,
                "theta_incident_strength": 1.0,
                "theta_chain_length": 1.0,
                "c_marketability_gain": 1.0,
                "c_state_response_ratio": 1.0,
                "c_z": 1.0,
            }
        )
    return document


def test_score_parameters_require_canonical_independent_scales():
    params = ScoreParameters.from_mapping(
        {
            "theta_wall_seconds": 2.0,
            "theta_events": 3.0,
            "c_depth_consumption": 0.2,
            "c_quantity_reduction": 0.4,
            "c_queue_improvement": 0.6,
            "c_level_span": 2.0,
            "theta_incident_strength": 4.0,
            "theta_chain_length": 5.0,
            "c_marketability_gain": 0.8,
            "c_state_response_ratio": 1.2,
            "c_z": 1.0,
        }
    )

    assert params.c_depth_consumption == 0.2
    assert params.c_quantity_reduction == 0.4
    assert params.c_queue_improvement == 0.6
    assert params.c_level_span == 2.0
    assert params.theta_incident_strength == 4.0
    assert params.theta_chain_length == 5.0
    assert params.c_marketability_gain == 0.8
    assert params.c_state_response_ratio == 1.2
    assert not hasattr(params, "c_x")
    assert not hasattr(params, "c_group")


@pytest.mark.parametrize(
    ("registered_scale", "expected_seconds"),
    [("scale_1s", 1.0), ("scale_3s", 3.0), ("scale_50ms", 0.05)],
)
def test_score_parameters_parse_registered_wall_clock_scales(
    registered_scale: str, expected_seconds: float
) -> None:
    params = ScoreParameters.from_mapping(
        {},
        registered_scale=registered_scale,
    )

    assert params.theta_wall_seconds == expected_seconds


def test_ambiguous_legacy_scales_require_an_explicit_v1_artifact_reader():
    with pytest.raises(ValueError, match="legacy parameter alias"):
        ScoreParameters.from_mapping({"c_x": 2.0, "c_group": 3.0})

    params = ScoreParameters.from_mapping(
        {
            "__artifact_schema_version": "formal_kernel_params_v1",
            "c_x": 2.0,
            "c_group": 3.0,
            "c_depth": 4.0,
            "c_queue": 5.0,
            "c_levels": 6.0,
        }
    )
    assert params.c_marketability_gain == 2.0
    assert params.c_state_response_ratio == 2.0
    assert params.theta_incident_strength == 2.0
    assert params.theta_chain_length == 3.0
    assert params.c_depth_consumption == 4.0
    assert params.c_quantity_reduction == 4.0
    assert params.c_queue_improvement == 5.0
    assert params.c_level_span == 6.0


def test_catalog_groups_yaml_aggregation_families_and_pending_parameters():
    catalog = PreregisterCatalog.from_document(_load_document())
    registry = build_formal_scorer_registry()
    supported = catalog.supported_specifications(registry)

    assert {spec.base_logic for spec in supported} == set(FORMAL_SCORER_LOGICS).difference(
        {"queue_priority_component", "response_template"}
    )
    assert all(tuple(spec.formal_columns) == ("count", "qty", "amount") for spec in supported)
    assert all(spec.pending_calibration for spec in supported)
    assert catalog.registry_hash == PreregisterCatalog.from_path(PREREGISTER_PATH).registry_hash


def test_catalog_derives_open3m_columns_by_validated_window_dimension_only():
    base = PreregisterCatalog.from_document(_load_document())
    window = load_formal_evaluation_specs().factor_windows["open3m_v1"]

    rendered = base.for_window(window)
    base_columns = [
        column
        for specification in base.specifications
        for column in specification.formal_columns.values()
    ]
    rendered_columns = [
        column
        for specification in rendered.specifications
        for column in specification.formal_columns.values()
    ]

    assert rendered.registry_hash == base.registry_hash
    assert rendered.rendered_catalog_hash != base.rendered_catalog_hash
    assert len(rendered_columns) == len(set(rendered_columns)) == len(base_columns)
    for original, derived in zip(base_columns, rendered_columns, strict=True):
        original_spec = parse_formal_column_name(original)
        derived_spec = parse_formal_column_name(derived)
        assert derived_spec.window == "win_0930_0933"
        for dimension in FORMAL_NAME_DIMENSIONS:
            if dimension != "window":
                assert getattr(derived_spec, dimension) == getattr(original_spec, dimension)


def test_engine_config_and_catalog_identity_include_factor_window() -> None:
    windows = load_formal_evaluation_specs().factor_windows
    open1h = EngineConfig(window_spec=windows["open1h_v1"])
    open3m = EngineConfig(window_spec=windows["open3m_v1"])

    assert open1h.config_hash != open3m.config_hash
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(_load_document()),
        scorer_registry=build_formal_scorer_registry(),
        config=open3m,
    )
    assert engine.catalog.window_spec is windows["open3m_v1"]
    assert all("__win_0930_0933__" in column for column in engine.formal_columns)


def test_engine_candidate_and_response_windows_are_frozen_and_hashed() -> None:
    config = EngineConfig()

    assert config.pair_candidate_window_seconds == 3.0
    assert config.pair_candidate_window_events is None
    assert config.response_lookback_seconds == 1.0
    assert config.config_hash != EngineConfig(
        pair_candidate_window_events=100_000
    ).config_hash
    assert config.config_hash != EngineConfig(
        response_lookback_seconds=2.0
    ).config_hash


def test_engine_carries_exact_calibration_candidate_window_in_nanoseconds() -> None:
    config = EngineConfig(
        pair_candidate_window_seconds=3.11,
        pair_candidate_window_events=None,
    )

    assert config.pair_candidate_window_nanoseconds == 3_110_000_000
    assert config.candidate_gate_config.pair_horizon_nanoseconds == 3_110_000_000
    assert config.candidate_gate_config.event_horizon is None


def test_engine_builds_observable_unscored_calibration_sink(tmp_path) -> None:
    sink = make_open5m_kernel_calibration_sink(
        tmp_path,
        run_id="engine-open5m-calibration",
        date=DAY,
        code="000001",
        candidate_window_nanoseconds=3_110_000_000,
    )

    assert sink._pair_sink_kind == "calibration"
    assert sink.result is None


def test_open3m_shared_artifacts_ignore_events_at_or_after_0933() -> None:
    window = load_formal_evaluation_specs().factor_windows["open3m_v1"]
    base = _synthetic_events().loc[
        lambda frame: frame["ts"].lt(pd.Timestamp(f"{DAY} 09:33:00"))
    ].copy()
    perturbed = pd.concat(
        [
            base,
            pd.DataFrame(
                [
                    _event(100, "09:33:00.000", "cancel", order_id=2, qty=200),
                    _event(101, "09:44:00.000", "order", order_id=99, qty=999, price_tick=1, side="S", ord_type="L"),
                ]
            ),
        ],
        ignore_index=True,
    )

    first = build_shared_artifacts(base, window_spec=window)
    second = build_shared_artifacts(perturbed, window_spec=window)
    try:
        pd.testing.assert_frame_equal(first.lifecycle, second.lifecycle)
        pd.testing.assert_frame_equal(first.event_prestate, second.event_prestate)
        assert pair_candidate_fingerprint(first.pair_candidates) == pair_candidate_fingerprint(
            second.pair_candidates
        )
        assert first.factor_window_token == "win_0930_0933"
        assert first.lifecycle.attrs["factor_window_spec_hash"] == window.spec_hash
    finally:
        if first.pair_candidates is not None:
            first.pair_candidates.close(remove_owned_staging=True)
        if second.pair_candidates is not None:
            second.pair_candidates.close(remove_owned_staging=True)


def test_catalog_resolves_only_sets_present_in_valid_frozen_overlay(tmp_path):
    overlay = {
        "schema_version": "formal_kernel_params_v1",
        "params_version": "params_set01_frozen",
        "calibration": {
            "train_start": "2020-01-02",
            "train_end": "2022-12-31",
            "return_labels_read": False,
        },
        "parameter_sets": {
            "params_set10": {
                "theta_time": 2.0,
                "theta_wall_seconds": 2.0,
                "theta_events": 20.0,
                "theta_qty": 0.5,
                "theta_price": 1.0,
                "theta_other": 1.0,
            }
        },
    }
    frozen = tmp_path / "params_set01_frozen.yaml"
    frozen.write_text(yaml.safe_dump(overlay), encoding="utf-8")

    catalog = PreregisterCatalog.from_path(
        PREREGISTER_PATH, frozen_parameters_path=frozen
    )
    soft = [spec for spec in catalog.specifications if spec.base_logic == "soft_repost"]
    urgent = next(
        spec for spec in catalog.specifications if spec.base_logic == "urgent_repost"
    )

    assert len(soft) == 3 and not any(spec.pending_calibration for spec in soft)
    assert all(spec.parameters["theta_wall_seconds"] == 2.0 for spec in soft)
    assert urgent.pending_calibration


def test_catalog_rejects_frozen_theta_from_another_window(tmp_path):
    specs = load_formal_evaluation_specs()
    open1h = specs.factor_windows["open1h_v1"]
    open3m = specs.factor_windows["open3m_v1"]
    overlay = {
        "schema_version": "formal_kernel_params_v1",
        "params_version": "params_set01_frozen",
        "calibration": {
            "train_start": "2026-03-23",
            "train_end": "2026-03-27",
            "return_labels_read": False,
            "factor_window_id": open1h.window_id,
            "factor_window_token": open1h.output_token,
            "factor_window_spec_hash": open1h.spec_hash,
        },
        "parameter_sets": {},
    }
    frozen = tmp_path / "params.yaml"
    frozen.write_text(yaml.safe_dump(overlay), encoding="utf-8")

    with pytest.raises(ValueError, match="frozen parameter window identity mismatch"):
        PreregisterCatalog.from_path(
            PREREGISTER_PATH,
            frozen_parameters_path=frozen,
            window_spec=open3m,
        )


def test_shared_artifacts_build_lifecycle_and_prestate_once(monkeypatch):
    import algobench.formal_engine as module
    import lowlat.events as lowlat_events

    calls = {"standardize": 0, "prestate": 0, "lifecycle": 0}
    original_standardize = lowlat_events.standardize_events
    original_prestate = module.build_event_prestate
    original_lifecycle = module.build_formal_lifecycle

    def counted_standardize(*args, **kwargs):
        calls["standardize"] += 1
        return original_standardize(*args, **kwargs)

    def counted_prestate(*args, **kwargs):
        calls["prestate"] += 1
        return original_prestate(*args, **kwargs)

    def counted_lifecycle(*args, **kwargs):
        calls["lifecycle"] += 1
        return original_lifecycle(*args, **kwargs)

    monkeypatch.setattr(
        lowlat_events,
        "standardize_events",
        counted_standardize,
    )
    monkeypatch.setattr(module, "build_event_prestate", counted_prestate)
    monkeypatch.setattr(module, "build_formal_lifecycle", counted_lifecycle)
    artifacts = build_shared_artifacts(
        _synthetic_events(),
        pair_candidate_window_seconds=300.0,
        pair_candidate_window_events=100_000,
    )

    assert calls == {"standardize": 1, "prestate": 1, "lifecycle": 1}
    assert artifacts.lifecycle.attrs["lifecycle_schema_version"] == "lifecycle_v1"
    assert artifacts.event_prestate.attrs["event_prestate_schema_version"] == "event_prestate_v1"
    assert artifacts.pair_candidates.schema_version == "pair_candidates_v5"
    assert artifacts.pair_candidates.stats.candidate_row_count > 0
    assert set(artifacts.phase_seconds) == set(SHARED_ARTIFACT_PHASES)
    assert all(value >= 0 for value in artifacts.phase_seconds.values())
    # Order 3 and its immediate full residual cancel have no public add.
    assert artifacts.lifecycle["order_id"].tolist() == [1, 2, 4]
    artifacts.pair_candidates.close()


def test_impact_replay_uses_hour_boundary_and_excludes_future_events():
    events = _synthetic_events()
    future = _event(91, "10:30:00.000", "order", order_id=99, qty=30, price_tick=101, side="S", ord_type="L")
    required = {Artifact.LIFECYCLE, Artifact.PRESTATE, Artifact.IMPACTS}
    expected = build_shared_artifacts(events, required_artifacts=required)
    extended = build_shared_artifacts(pd.concat([events, pd.DataFrame([future])], ignore_index=True),
                                      required_artifacts=required)
    pd.testing.assert_frame_equal(extended.market_impacts, expected.market_impacts, check_exact=True)
    assert 99 not in extended.lifecycle.order_id.values


def test_pair_lifecycle_projection_preserves_exact_candidates():
    events = _synthetic_events()
    full = build_shared_artifacts(
        events,
        pair_candidate_window_seconds=300.0,
        pair_candidate_window_events=100_000,
        build_pair_stock_context_on_return=False,
    )
    projected = build_shared_artifacts(
        canonicalize_event_block(events),
        pair_candidate_window_seconds=300.0,
        pair_candidate_window_events=100_000,
        build_pair_stock_context_on_return=False,
        pair_lifecycle_projection=True,
    )
    try:
        pd.testing.assert_frame_equal(
            full.pair_candidates.to_frame(),
            projected.pair_candidates.to_frame(),
            check_exact=True,
        )
        assert (
            projected.lifecycle.attrs["lifecycle_projection"]
            == "pair_candidate_v1"
        )
    finally:
        full.pair_candidates.close(remove_owned_staging=True)
        projected.pair_candidates.close(remove_owned_staging=True)


def test_prepared_pair_lifecycle_preserves_exact_candidates(monkeypatch):
    import algobench.formal_engine as module

    events = canonicalize_event_block(_synthetic_events())
    prepared = build_shared_artifacts(
        events,
        required_artifacts={Artifact.LIFECYCLE},
        build_pair_stock_context_on_return=False,
        pair_lifecycle_projection=True,
    )
    reference = build_shared_artifacts(
        events,
        pair_candidate_window_seconds=300.0,
        pair_candidate_window_events=100_000,
        build_pair_stock_context_on_return=False,
        pair_lifecycle_projection=True,
    )

    def unexpected_build(*args, **kwargs):
        raise AssertionError("prepared artifacts must bypass replay construction")

    monkeypatch.setattr(module, "build_event_prestate", unexpected_build)
    monkeypatch.setattr(module, "build_pair_lifecycle", unexpected_build)
    reused = build_shared_artifacts(
        events,
        pair_candidate_window_seconds=300.0,
        pair_candidate_window_events=100_000,
        prepared_event_prestate=prepared.event_prestate,
        prepared_pair_lifecycle=prepared.lifecycle,
        build_pair_stock_context_on_return=False,
        pair_lifecycle_projection=True,
    )
    try:
        pd.testing.assert_frame_equal(
            reference.pair_candidates.to_frame(),
            reused.pair_candidates.to_frame(),
            check_exact=True,
        )
        assert reused.phase_seconds["event_prestate_build"] == 0.0
        assert reused.phase_seconds["lifecycle_build"] == 0.0
    finally:
        reference.pair_candidates.close(remove_owned_staging=True)
        reused.pair_candidates.close(remove_owned_staging=True)


def test_direct_pair_preparation_preserves_exact_candidates(monkeypatch):
    from algobench.formal_engine import PreparedPairCandidateInputs

    def reject_copy(self, memo):
        raise AssertionError("prepared arrays must remain owned by the artifact graph")

    monkeypatch.setattr(PreparedPairCandidateInputs, "__deepcopy__", reject_copy, raising=False)
    events = canonicalize_event_block(_synthetic_events())
    reference = build_shared_artifacts(
        events,
        required_artifacts={Artifact.PRESTATE, Artifact.LIFECYCLE, Artifact.ORDER_PRESTATE, Artifact.PAIRS},
        pair_candidate_window_seconds=300.0,
        pair_candidate_window_events=100_000,
        build_pair_stock_context_on_return=False,
        pair_lifecycle_projection=True,
    )
    direct = build_shared_artifacts(
        events,
        required_artifacts={Artifact.PRESTATE, Artifact.LIFECYCLE, Artifact.ORDER_PRESTATE, Artifact.PAIRS},
        pair_candidate_window_seconds=300.0,
        pair_candidate_window_events=100_000,
        build_pair_stock_context_on_return=False,
        pair_lifecycle_projection=True,
        pair_direct_preparation=True,
    )
    try:
        pd.testing.assert_frame_equal(
            reference.lifecycle.drop(columns=["trade_events", "cancel_events"]),
            direct.lifecycle.drop(columns=["trade_events", "cancel_events", "terminal_ts", "terminal_seq"]),
            check_exact=True,
        )
        from algobench.formal_lifecycle import build_formal_lifecycle
        from algobench.event_windows import split_event_windows
        full = build_formal_lifecycle(split_event_windows(events))
        pd.testing.assert_series_equal(pd.to_datetime(direct.lifecycle.terminal_ts).astype("datetime64[ns]"),
            pd.to_datetime(full.terminal_ts).astype("datetime64[ns]"), check_exact=True)
        assert direct.lifecycle["trade_events"].isna().all()
        assert direct.lifecycle["cancel_events"].isna().all()
        pd.testing.assert_frame_equal(
            reference.pair_candidates.to_frame(),
            direct.pair_candidates.to_frame(),
            check_exact=True,
        )
    finally:
        reference.pair_candidates.close(remove_owned_staging=True)
        direct.pair_candidates.close(remove_owned_staging=True)


def test_direct_pair_preparation_aligns_canonical_and_permuted_prestate_by_order_identity():
    from algobench.formal_engine import _prepare_direct_pair_inputs
    from algobench.event_prestate import build_event_prestate
    from algobench.event_windows import split_event_windows
    windows = split_event_windows(canonicalize_event_block(_synthetic_events()))
    prestate = build_event_prestate(windows)
    expected, prepared = _prepare_direct_pair_inputs(windows, prestate)
    actual, _ = _prepare_direct_pair_inputs(windows, prestate.sample(frac=1., random_state=17))
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    frame,compact=_prepare_direct_pair_inputs(windows,prestate,materialize_lifecycle=False)
    assert frame is None
    from dataclasses import fields
    for name in ('orders','cancels','child_csr'):
        left,right=getattr(prepared,name),getattr(compact,name)
        for field in fields(left):
            a,b=getattr(left,field.name),getattr(right,field.name)
            if isinstance(a,np.ndarray):
                assert a.dtype==b.dtype
                np.testing.assert_equal(a,b)
            else:
                assert a==b


def test_direct_pair_preparation_supports_structural_reducer():
    from algobench.formal_real_data_calibration import (
        _structural_pair_execution_plan,
        _structural_pair_reducer_sink,
    )
    from algobench.formal_structural_calibration import (
        StructuralCalibrationParameters,
    )

    sink = _structural_pair_reducer_sink(StructuralCalibrationParameters())
    artifacts = build_shared_artifacts(
        canonicalize_event_block(_synthetic_events()),
        pair_candidate_window_seconds=300.0,
        pair_candidate_window_events=100_000,
        pair_candidate_sinks=(sink,),
        pair_execution_plan=_structural_pair_execution_plan(),
        pair_scoring_mode="stream",
        required_artifacts={
            Artifact.PRESTATE,
            Artifact.LIFECYCLE,
            Artifact.ORDER_PRESTATE,
            Artifact.PAIRS,
        },
        build_pair_stock_context_on_return=False,
        pair_lifecycle_projection=True,
        pair_direct_preparation=True,
    )
    try:
        reduction = artifacts.pair_candidates._pair_reduction_result
        assert reduction is not None
        assert len(reduction.local_best) == 2
        assert len(reduction.bbo_results) == 2
        assert not next(iter(reduction.local_best.values())).empty
    finally:
        artifacts.pair_candidates.close(remove_owned_staging=True)


@pytest.mark.parametrize("whole_day_actions", [False, True])
@pytest.mark.parametrize("pair_workers", [1, 2])
def test_direct_pair_preparation_preserves_structural_supports(whole_day_actions, pair_workers):
    import multiprocessing as mp
    if pair_workers > 1 and "fork" not in mp.get_all_start_methods():
        pytest.skip("structural fork workers require Linux")
    from dataclasses import replace

    from algobench.formal_impacts import build_market_impacts
    from algobench.formal_real_data_calibration import (
        _structural_pair_execution_plan,
        _structural_pair_reducer_sink,
    )
    from algobench.formal_structural_calibration import (
        StockMetadata,
        StructuralCalibrationParameters,
        collect_structural_calibration_observations,
    )

    parameters = StructuralCalibrationParameters()
    from algobench.formal_pair_reducers import PAIR_REDUCER_STREAM_COLUMNS
    from snapshot.replay.options import DEFAULT_REPLAY_OPTIONS
    from snapshot.replay.szse import ReplayPlan
    block = canonicalize_event_block(_synthetic_events())
    plan = ReplayPlan.from_events(block.frame, cutoff=pd.Timestamp(f"{DAY} 10:30:00"),
                                  cancel_classification=DEFAULT_REPLAY_OPTIONS.cancel_classification,
                                  terminal_closure=DEFAULT_REPLAY_OPTIONS.terminal_closure)

    def collect(*, direct: bool, skip_r19_only_supports: bool = False):
        sink = _structural_pair_reducer_sink(parameters, whole_day_actions=whole_day_actions)
        artifacts = build_shared_artifacts(
            block,
            event_replay_mode="legacy",
            pair_candidate_window_seconds=300.0,
            pair_candidate_window_events=100_000,
            pair_candidate_sinks=(sink,),
            pair_execution_plan=_structural_pair_execution_plan(),
            pair_scoring_mode="stream",
            required_artifacts={
                Artifact.PRESTATE,
                Artifact.LIFECYCLE,
                Artifact.ORDER_PRESTATE,
                Artifact.PAIRS,
            },
            build_pair_stock_context_on_return=False,
            pair_lifecycle_projection=True,
            pair_direct_preparation=direct,
            pair_candidate_projected_columns=PAIR_REDUCER_STREAM_COLUMNS if direct else None,
            pair_cancel_workers=pair_workers if direct else 1,
            replay_plan=plan,
            compute_pair_logical_fingerprint=False,
            collect_pair_replacement_order_ids=False,
        )
        artifacts = replace(
            artifacts,
            market_impacts=build_market_impacts(artifacts.event_prestate, replay_plan=plan),
        )
        try:
            return collect_structural_calibration_observations(
                block.frame,
                artifacts,
                StockMetadata("XSHE", "MainBoard", "L3"),
                parameters=parameters,
                skip_r19_only_supports=skip_r19_only_supports,
            )
        finally:
            artifacts.pair_candidates.close(remove_owned_staging=True)

    expected = collect(direct=False)
    actual = collect(direct=True)

    assert actual.coverage == expected.coverage
    assert actual.grouped_supports.keys() == expected.grouped_supports.keys()
    assert actual.supports.keys() == expected.supports.keys()
    for name, expected_run in expected.supports.items():
        actual_run = actual.supports[name]
        assert actual_run.eligible_observations == expected_run.eligible_observations
        np.testing.assert_array_equal(actual_run.values, expected_run.values)
        np.testing.assert_array_equal(actual_run.weights, expected_run.weights)

    retained = collect(direct=True, skip_r19_only_supports=True)
    skipped = {"z12.bid_top5_depth", "z12.ask_top5_depth", "lambda_RV.v32"}
    assert set(retained.supports) == set(actual.supports) - skipped
    assert "f85.two_sided_best_depth" in retained.supports
    for name, run in retained.supports.items():
        np.testing.assert_array_equal(run.values.view(np.uint64), actual.supports[name].values.view(np.uint64))
        np.testing.assert_array_equal(run.weights.view(np.uint64), actual.supports[name].weights.view(np.uint64))
        assert retained.coverage[name] == actual.coverage[name]


def test_stock_day_shared_phase_telemetry_is_attributable():
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(_load_document()),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(),
    )

    result = engine.run_stock_day(_synthetic_events())

    assert set(SHARED_ARTIFACT_PHASES).issubset(result.phase_seconds)
    exclusive_total = sum(
        result.phase_seconds[name]
        for name in SHARED_ARTIFACT_EXCLUSIVE_PHASES
    )
    assert exclusive_total == pytest.approx(
        result.phase_seconds["shared_artifact_build_total"], abs=0.05
    )
    assert result.phase_seconds["shared_artifact_unattributed"] >= 0.0
    stats = result.pair_candidates.stats
    assert stats.raw_pair_count == (
        stats.basic_rejected_count
        + stats.segment_rejected_count
        + stats.missing_segment_rejected_count
        + stats.overlap_checked_count
    )
    assert stats.accepted_pair_count == stats.candidate_row_count
    result.pair_candidates.close()


@pytest.mark.parametrize("index", [pd.Index([7, 3], dtype="int64"), pd.RangeIndex(2),
    pd.Index([7, 3], dtype="int32"), pd.Index(["7", "3"]), pd.Index([7., 3.])])
def test_horizon_anchor_validation_preserves_integer_axis_and_datetime_values(index):
    from algobench.formal_engine import _validated_horizon_anchors
    values = pd.Series([pd.Timestamp("2024-01-02 09:30:01"), pd.NaT], index=index)
    expected = pd.to_datetime(values, errors="coerce")
    expected.index = pd.Index([int(value) for value in index], name="order_id")
    pd.testing.assert_series_equal(_validated_horizon_anchors(values), expected)


def test_pending_and_blocked_specs_are_not_scored_and_are_telemetried():
    document = _synthetically_calibrated_document()
    supported = PreregisterCatalog.from_document(document).supported_specifications(
        build_formal_scorer_registry()
    )
    pending_id = supported[0].params_set_id
    document["parameter_sets"][pending_id]["theta_time"] = "pending_calibration"
    blocked_id = supported[1].specification_id
    for record in document["records"]:
        if record["specification_id"] == blocked_id:
            record["status"] = "blocked"
            record["status_reason"] = "synthetic blocked test"

    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(document),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(),
    )
    result = engine.run_stock_day(_synthetic_events())
    by_id = {item.specification_id: item for item in result.telemetry}

    pending_spec = next(spec for spec in supported if spec.params_set_id == pending_id)
    assert by_id[pending_spec.specification_id].status == "skipped"
    assert by_id[pending_spec.specification_id].reason == "pending_calibration"
    assert by_id[blocked_id].status == "skipped"
    assert by_id[blocked_id].reason == "blocked: synthetic blocked test"
    for column in pending_spec.formal_columns.values():
        assert pd.isna(result.row.iloc[0][column])


def test_train_pending_builds_observations_and_persisted_artifacts_not_aggregation(
    monkeypatch,
):
    import algobench.formal_engine as module

    calls = {"impacts": 0}
    original_impacts = module.build_market_impacts

    def forbidden(*args, **kwargs):
        raise AssertionError("unused train-phase artifact was built")

    def counted_impacts(*args, **kwargs):
        calls["impacts"] += 1
        return original_impacts(*args, **kwargs)

    monkeypatch.setattr(module, "build_market_impacts", counted_impacts)
    monkeypatch.setattr(
        module.AggregationContext,
        "from_lifecycle",
        classmethod(forbidden),
    )
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(_load_document()),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(phase="train"),
    )

    result = engine.run_stock_day(_synthetic_events())

    assert result.pair_candidates is not None
    assert calls == {"impacts": 0}
    assert result.phase_seconds["market_impacts_build"] == 0.0
    assert result.historical_observation_primitives is not None
    observation_frames = result.historical_observation_primitives.frames()
    assert set(observation_frames) == {
        "cancel_intensity",
        "lifetime",
    }
    assert not observation_frames["cancel_intensity"].empty
    assert not observation_frames["lifetime"].empty
    assert {item.status for item in result.telemetry} == {"skipped"}
    result.pair_candidates.close()


def test_q2_train_omits_unused_history_while_response_scorers_keep_impacts(
    monkeypatch,
):
    import algobench.formal_engine as engine_module
    import algobench.historical_baselines as baseline_module

    calls = {"impacts": 0}
    original_impacts = engine_module.build_market_impacts

    def counted_impacts(*args, **kwargs):
        calls["impacts"] += 1
        return original_impacts(*args, **kwargs)

    monkeypatch.setattr(engine_module, "build_market_impacts", counted_impacts)
    for name in (
        "_build_cancel_observations",
        "_build_lifetime_observations",
        "_build_response_observations",
    ):
        monkeypatch.setattr(
            baseline_module,
            name,
            lambda *args, _name=name, **kwargs: (_ for _ in ()).throw(
                AssertionError(f"{_name} must not run")
            ),
        )
    window = load_formal_evaluation_specs(
        REPO_ROOT
        / "因子"
        / "algobench"
        / "configs"
        / "formal_evaluation_windows_v1.yaml"
    ).factor_windows["open3m_v1"]
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_path(
            Q2_PREREGISTER_PATH,
            frozen_parameters_path=None,
            window_spec=window,
        ),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            phase="train",
            train_artifact_mode="sufficient",
            pair_scoring_mode="stream",
            event_replay_mode="fused",
            window_spec=window,
        ),
    )

    result = engine.run_stock_day(_synthetic_events())

    assert engine.historical_baseline_kinds == ()
    assert calls == {"impacts": 0}
    assert result.historical_observation_primitives is None
    assert "unexpected_response" not in {
        specification.base_logic for specification in engine.specifications
    }
    assert {
        "cancel_urgency",
        "soft_repost",
        "best_quote_response",
        "queue_dilution_response",
        "depletion_or_large_trade_response",
        "spread_regime_response",
        "imbalance_flip_response",
        "volatility_jump_response",
    }.issubset(
        {specification.base_logic for specification in engine.specifications}
    )
    scorer_registry = build_formal_scorer_registry()
    impact_response_logics = (
        "best_quote_response",
        "depletion_or_large_trade_response",
        "spread_regime_response",
        "imbalance_flip_response",
        "volatility_jump_response",
    )
    for logic in impact_response_logics:
        assert Artifact.IMPACTS in scorer_registry[logic].artifacts
    assert Artifact.PAIRS in scorer_registry["queue_dilution_response"].artifacts
    if result.pair_candidates is not None:
        result.pair_candidates.close()


def _single_logic_engine(
    *,
    artifacts: frozenset[Artifact],
    pair_scoring_mode: str = "store",
) -> FormalFactorEngine:
    def scorer(shared, params):
        return pd.Series(
            0.5,
            index=pd.Index(
                shared.lifecycle["order_id"].astype("int64"), name="order_id"
            ),
            dtype="float64",
        )

    return FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(
            _synthetically_calibrated_document()
        ),
        scorer_registry=ScorerRegistry(
            (
                ScorerRegistration(
                    "cancel_fraction",
                    scorer,
                    clocks=("clock_na",),
                    artifacts=artifacts,
                ),
            )
        ),
        config=EngineConfig(
            phase="score",
            pair_scoring_mode=pair_scoring_mode,
        ),
    )


def test_score_impact_dependency_builds_impacts_without_pairs(monkeypatch):
    import algobench.formal_engine as module

    calls = {"impacts": 0, "pairs": 0}
    original_impacts = module.build_market_impacts
    original_pairs = module._produce_pair_candidate_source

    def counted_impacts(*args, **kwargs):
        calls["impacts"] += 1
        return original_impacts(*args, **kwargs)

    def counted_pairs(*args, **kwargs):
        calls["pairs"] += 1
        return original_pairs(*args, **kwargs)

    monkeypatch.setattr(module, "build_market_impacts", counted_impacts)
    monkeypatch.setattr(module, "_produce_pair_candidate_source", counted_pairs)
    engine = _single_logic_engine(artifacts=frozenset({Artifact.IMPACTS}))

    result = engine.run_stock_day(_synthetic_events())

    assert calls == {"impacts": 1, "pairs": 0}
    assert result.pair_candidates is None


def test_score_pair_dependency_builds_pairs_without_impacts(monkeypatch):
    import algobench.formal_engine as module

    calls = {"impacts": 0, "pairs": 0}
    original_pairs = module._produce_pair_candidate_source

    def forbidden_impacts(*args, **kwargs):
        calls["impacts"] += 1
        raise AssertionError("pair-only scorer built market impacts")

    def counted_pairs(*args, **kwargs):
        calls["pairs"] += 1
        return original_pairs(*args, **kwargs)

    monkeypatch.setattr(module, "build_market_impacts", forbidden_impacts)
    monkeypatch.setattr(module, "_produce_pair_candidate_source", counted_pairs)
    engine = _single_logic_engine(artifacts=frozenset({Artifact.PAIRS}))

    result = engine.run_stock_day(_synthetic_events())

    assert calls == {"impacts": 0, "pairs": 1}
    assert result.pair_candidates is not None
    result.pair_candidates.close()


def test_factor_phase_progress_updates_heartbeat_state_without_sync_appends(
    monkeypatch,
):
    import snapshot.scheduler as scheduler_module

    calls = []

    def capture_progress(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(
        scheduler_module,
        "update_worker_progress",
        capture_progress,
    )
    engine = _single_logic_engine(artifacts=frozenset())

    engine.run_stock_day(_synthetic_events())

    factor_phases = [
        call
        for call in calls
        if call.get("phase")
        in {
            "formal_scorer_start",
            "formal_scorer_complete",
            "formal_aggregation_complete",
        }
    ]
    assert {call["phase"] for call in factor_phases} == {
        "formal_scorer_start",
        "formal_scorer_complete",
        "formal_aggregation_complete",
    }
    assert all(call["immediate"] is False for call in factor_phases)


def test_stream_mode_rejects_uncovered_active_pair_scorer_before_artifacts(
    monkeypatch,
):
    import algobench.formal_engine as module

    def forbidden(*args, **kwargs):
        del args, kwargs
        raise AssertionError("uncovered stream scorer started artifact creation")

    monkeypatch.setattr(module, "build_shared_artifacts", forbidden)
    engine = _single_logic_engine(
        artifacts=frozenset({Artifact.PAIRS}),
        pair_scoring_mode="stream",
    )

    with pytest.raises(
        ValueError,
        match="stream_reducer_coverage_incomplete",
    ):
        engine.run_stock_day(_synthetic_events())


def test_score_all_static_skip_builds_no_shared_artifacts(monkeypatch):
    import algobench.formal_engine as module

    def forbidden(*args, **kwargs):
        raise AssertionError("static-skipped score phase built shared artifacts")

    monkeypatch.setattr(module, "build_shared_artifacts", forbidden)
    monkeypatch.setattr(
        module.AggregationContext,
        "from_lifecycle",
        classmethod(forbidden),
    )
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(_load_document()),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(phase="score"),
    )

    result = engine.run_stock_day(_synthetic_events())

    assert result.pair_candidates is None
    assert {item.status for item in result.telemetry} == {"skipped"}


def test_stock_day_without_evidence_orders_keeps_the_daily_row():
    catalog = PreregisterCatalog.from_document(_synthetically_calibrated_document())
    engine = FormalFactorEngine(
        catalog=catalog,
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(),
    )
    future_only = pd.DataFrame([_event(100, "10:30:00.000", "cancel", order_id=999, qty=1)])

    result = engine.run_stock_day(future_only)

    assert result.row.loc[0, ["date", "code"]].tolist() == [DAY, "000001"]
    assert result.row.loc[0, list(result.formal_columns)].isna().all()
    assert len(result.telemetry) == 55
    assert {item.reason for item in result.telemetry} == {"no_evidence_orders"}


def test_one_synthetic_stock_day_runs_all_supported_stock_scorer_specs_and_uses_yaml_columns():
    catalog = PreregisterCatalog.from_document(_synthetically_calibrated_document())
    registry = build_formal_scorer_registry()
    engine = FormalFactorEngine(catalog=catalog, scorer_registry=registry, config=EngineConfig())

    result = engine.run_stock_day(_synthetic_events())
    supported = catalog.supported_specifications(registry)
    yaml_columns = [column for spec in supported for column in spec.formal_columns.values()]

    assert len(supported) == 55
    assert len(yaml_columns) == 165
    assert result.formal_columns == tuple(yaml_columns)
    assert [column for column in result.row.columns if column in yaml_columns] == yaml_columns
    assert {item.status for item in result.telemetry} == {"computed", "skipped"}
    queue_run = next(
        item for item in result.telemetry if item.base_logic == "queue_optimizing_run"
    )
    assert queue_run.status == "computed"
    assert queue_run.reason == ""
    assert result.row.iloc[0]["config_hash"] == engine.config.config_hash
    assert result.row.iloc[0]["registry_hash"] == catalog.registry_hash

    # The observable order axis contains orders 1, 2 and 4; the last lacks a usable opponent BBO.
    marketable = next(spec for spec in supported if spec.base_logic == "marketable_fill")
    item = next(item for item in result.telemetry if item.specification_id == marketable.specification_id)
    assert item.score_na_count >= 1
    # Order 4 is too close to 10:30 for every positive H_k.
    assert item.right_censored_count >= 1
    assert result.row.iloc[0][
        diagnostic_column(marketable.specification_id, "coverage_count")
    ] == pytest.approx(2 / 3)

    historical = {
        item.reason
        for item in result.telemetry
        if item.base_logic in {
            "cancel_burst_membership",
            "conditional_lifetime_surprise",
        }
    }
    assert historical == {
        "blocked: missing_hist_baseline:cancel_intensity",
        "blocked: missing_hist_baseline:lifetime",
    }
    assert all(
        item.base_logic != "unexpected_response"
        for item in result.telemetry
    )
    # Scored candidate batches are intentionally never retained; reuse starts
    # only after bounded matching/chain/cluster reduction.
    assert result.cache_counts["pair_score_cache_hit"] == 0
    assert result.cache_counts["pair_score_cache_miss"] > 0
    assert result.cache_counts["matching_cache_hit"] > 0
    assert result.cache_counts["chain_cache_hit"] > 0
    assert result.cache_counts["cluster_cache_hit"] > 0
    assert result.cache_counts["aggregation_cache_hit"] > 0
    computed_count = sum(
        item.status == "computed" for item in result.telemetry
    )
    assert (
        result.cache_counts["aggregation_position_map_build_count"]
        == 1
    )
    assert (
        result.cache_counts["aggregation_score_alignment_count"]
        == computed_count
    )
    assert (
        result.cache_counts["aggregation_aligned_vector_reuse_count"]
        == computed_count
    )
    assert (
        result.cache_counts["horizon_mask_cache_miss"]
        + result.cache_counts["horizon_mask_cache_hit"]
        == computed_count
    )
    assert result.cache_counts["horizon_mask_cache_hit"] > 0
    # This synthetic inventory has no duplicate scorer-output key: its
    # outputs must bypass cache lookup/storage and therefore avoid cloning.
    assert (
        result.cache_counts[
            "scorer_output_cache_bypass_request_count"
        ]
        > 0
    )
    assert (
        result.cache_counts[
            "scorer_output_cache_eligible_request_count"
        ]
        == 0
    )
    assert result.cache_counts["scorer_output_cache_miss"] == 0
    assert result.cache_counts["scorer_output_cache_hit"] == 0
    assert result.cache_counts["scorer_output_clone_count"] == 0
    assert result.retained_bytes_by_cache["scorer_output"] == 0
    assert set(result.scorer_phase_seconds) == {
        "pair_batch_read",
        "pair_column_derive",
        "pair_score",
        "local_best",
        "chain",
        "cluster",
            "response",
            "response_query",
            "response_template_event_table",
            "response_template_action_table",
            "response_template_bank",
            "other_scorer",
        "aggregation",
    }
    scorer_breakdown = sum(
        seconds
        for phase, seconds in result.scorer_phase_seconds.items()
        if phase != "aggregation"
    )
    assert scorer_breakdown <= result.phase_seconds["scorer_total"] * 1.01


def test_pair_scoring_store_shadow_and_stream_are_output_equivalent(tmp_path):
    catalog = PreregisterCatalog.from_document(_synthetically_calibrated_document())
    registry = build_formal_scorer_registry()
    results = {}
    for mode in ("store", "shadow", "stream"):
        engine = FormalFactorEngine(
            catalog=catalog,
            scorer_registry=registry,
            config=EngineConfig(
                output_root=tmp_path / mode,
                pair_scoring_mode=mode,
                pair_candidate_window_seconds=300.0,
                pair_candidate_window_events=100_000,
            ),
        )
        results[mode] = engine.run_stock_day(
            _synthetic_events(),
            pair_candidate_staging_path=tmp_path / f"pairs-{mode}.parquet",
        )

    comparable_columns = [
        column for column in results["store"].row.columns if column != "config_hash"
    ]
    for mode in ("shadow", "stream"):
        pd.testing.assert_frame_equal(
            results[mode].row.loc[:, comparable_columns],
            results["store"].row.loc[:, comparable_columns],
            check_exact=True,
        )
        assert results[mode].telemetry == results["store"].telemetry
        assert results[mode].pair_reduction_counts[
            "pair_reduction_signature_count"
        ] > 0
    assert results["store"].pair_reduction_counts[
        "pair_reduction_signature_count"
    ] == 0
    assert EngineConfig(pair_scoring_mode="store").config_hash != EngineConfig(
        pair_scoring_mode="stream"
    ).config_hash
    assert EngineConfig(train_artifact_mode="full").config_hash != EngineConfig(
        train_artifact_mode="sufficient"
    ).config_hash
    assert EngineConfig(event_replay_mode="legacy").config_hash != EngineConfig(
        event_replay_mode="fused"
    ).config_hash
    with pytest.raises(ValueError, match="event_replay_mode"):
        EngineConfig(event_replay_mode="invalid")
    for result in results.values():
        if result.pair_candidates is not None:
            result.pair_candidates.close(remove_owned_staging=True)


def test_sufficient_stream_never_constructs_parquet_sink(
    tmp_path, monkeypatch
):
    import algobench.formal_pair_stream as stream_module

    def forbidden(*args, **kwargs):
        del args, kwargs
        raise AssertionError("Parquet sink must not be constructed")

    monkeypatch.setattr(stream_module, "ParquetPairCandidateSink", forbidden)
    calibration = CalibrationSufficientSink()
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(
            _synthetically_calibrated_document()
        ),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=tmp_path,
            phase="all",
            train_artifact_mode="sufficient",
            pair_scoring_mode="stream",
            pair_candidate_window_seconds=300.0,
            pair_candidate_window_events=100_000,
        ),
    )

    result = engine.run_stock_day(
        _synthetic_events(),
        pair_candidate_sinks=(calibration,),
    )

    assert isinstance(result.pair_candidates, ReducedPairCandidateSource)
    assert result.pair_candidates.stats.accepted_pair_count > 0
    assert result.pair_candidates.logical_fingerprint
    assert calibration.result is not None
    assert result.pair_reduction_counts["pair_reduction_signature_count"] > 0
    assert {item.status for item in result.telemetry} == {"computed", "skipped"}
    assert not list(tmp_path.rglob("*.parquet"))
    assert not (tmp_path / ".pair-candidate-staging").exists()


def test_empty_sufficient_stream_never_constructs_parquet_sink(
    tmp_path, monkeypatch
):
    import algobench.formal_pair_stream as stream_module

    def forbidden(*args, **kwargs):
        del args, kwargs
        raise AssertionError("Parquet sink must not be constructed")

    monkeypatch.setattr(stream_module, "ParquetPairCandidateSink", forbidden)
    calibration = CalibrationSufficientSink()
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(
            _synthetically_calibrated_document()
        ),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=tmp_path,
            phase="all",
            train_artifact_mode="sufficient",
            pair_scoring_mode="stream",
        ),
    )
    no_evidence = pd.DataFrame(
        [_event(100, "10:30:00.000", "cancel", order_id=999, qty=1)]
    )

    result = engine.run_stock_day(
        no_evidence,
        pair_candidate_sinks=(calibration,),
    )

    assert isinstance(result.pair_candidates, ReducedPairCandidateSource)
    assert result.pair_candidates.empty
    assert result.pair_candidates.replacement_order_ids().size == 0
    assert calibration.result is not None
    assert not list(tmp_path.rglob("*.parquet"))


def test_empty_score_stream_retains_quote_tick_identity_without_parquet(
    tmp_path, monkeypatch
):
    import algobench.formal_pair_stream as stream_module

    def forbidden(*args, **kwargs):
        del args, kwargs
        raise AssertionError("Parquet sink must not be constructed")

    monkeypatch.setattr(stream_module, "ParquetPairCandidateSink", forbidden)
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(
            _synthetically_calibrated_document()
        ),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=tmp_path,
            phase="score",
            train_artifact_mode="sufficient",
            pair_scoring_mode="stream",
        ),
    )
    no_evidence = pd.DataFrame(
        [_event(100, "10:30:00.000", "cancel", order_id=999, qty=1)]
    )

    result = engine.run_stock_day(no_evidence)

    assert isinstance(result.pair_candidates, ReducedPairCandidateSource)
    assert result.pair_candidates.empty
    price_tick = result.pair_candidates.stream_telemetry["price_tick_telemetry"]
    assert len(price_tick["quote_metadata_hash"]) == 64
    assert len(price_tick["quote_rule_sha256"]) == 64
    assert price_tick["raw_units_per_tick"] == 100
    assert not list(tmp_path.rglob("*.parquet"))
    assert not (tmp_path / ".pair-candidate-staging").exists()


def test_invalid_sufficient_store_plan_fails_before_artifact_creation(
    tmp_path, monkeypatch
):
    import algobench.formal_engine as module

    def forbidden(*args, **kwargs):
        del args, kwargs
        raise AssertionError("invalid pair plan started artifact creation")

    monkeypatch.setattr(module, "build_shared_artifacts", forbidden)
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(
            _synthetically_calibrated_document()
        ),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=tmp_path,
            phase="train",
            train_artifact_mode="sufficient",
            pair_scoring_mode="store",
        ),
    )

    with pytest.raises(
        ValueError,
        match="store_requires_materialized_pair_source",
    ):
        engine.run_stock_day(_synthetic_events())

    assert tuple(tmp_path.iterdir()) == ()


def test_pair_scoring_stream_does_not_reopen_candidate_parquet(
    tmp_path, monkeypatch
):
    from snapshot import scheduler as scheduler_module

    progress_events = []
    monkeypatch.setattr(
        scheduler_module,
        "update_worker_progress",
        lambda **payload: progress_events.append(payload),
    )

    def reject_reopen(*args, **kwargs):
        del args, kwargs
        raise AssertionError("stream mode reopened the pair candidate parquet")

    monkeypatch.setattr(PairCandidateStore, "iter_record_batches", reject_reopen)
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(_synthetically_calibrated_document()),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=tmp_path / "stream",
            pair_scoring_mode="stream",
            response_execution_mode="optimized",
            capture_exactness_evidence=True,
            pair_candidate_window_seconds=300.0,
            pair_candidate_window_events=100_000,
        ),
    )
    result = engine.run_stock_day(
        _synthetic_events(),
        pair_candidate_staging_path=tmp_path / "pairs-stream.parquet",
    )

    assert result.pair_reduction_counts["pair_reduction_transform_count"] > 0
    assert result.pair_reduction_counts[
        "pair_reduction_accepted_batch_count"
    ] > 0
    assert result.pair_reduction_counts[
        "pair_reduction_arrow_to_pandas_count"
    ] == 0
    assert result.pair_reduction_telemetry["arrow_to_pandas_count"] == 0
    assert result.pair_reduction_counts[
        "pair_reduction_accepted_pair_rows"
    ] == result.pair_reduction_telemetry["accepted_pair_rows"]
    assert result.pair_reduction_counts[
        "pair_reduction_pandas_dataframe_build_count"
    ] == 0
    assert result.pair_reduction_telemetry[
        "local_array_reduction_count"
    ] > 0
    assert result.pair_reduction_counts[
        "pair_reduction_pandas_dataframe_build_count"
    ] < (
        result.pair_reduction_counts[
            "pair_reduction_accepted_batch_count"
        ]
        * result.pair_reduction_counts[
            "pair_reduction_signature_count"
        ]
    )
    assert result.pair_reduction_counts[
        "pair_reduction_pandas_dataframe_copy_count"
    ] == 0
    assert result.pair_reduction_counts[
        "pair_reduction_pandas_dataframe_copy_estimated_bytes"
    ] == 0
    assert result.pair_reduction_telemetry["signatures"]
    assert (
        result.pair_reduction_telemetry["response_execution_mode"]
        == "optimized"
    )
    assert result.pair_reduction_telemetry["response_evaluator"][
        "response_adaptive_prelookup_enabled"
    ] is True
    assert result.pair_reduction_telemetry["response_evaluator"][
        "response_adaptive_prelookup_min_edges"
    ] == 262_144
    assert result.pair_reduction_telemetry[
        "response_dataframe_build_count"
    ] == 0
    assert result.pair_reduction_telemetry[
        "response_dataframe_copy_count"
    ] == 0
    assert result.pair_reduction_telemetry[
        "response_candidate_dict_count"
    ] == 0
    assert result.pair_reduction_telemetry[
        "response_candidate_list_count"
    ] == 0
    assert result.pair_reduction_telemetry[
        "market_impacts_dataframe_retained_bytes"
    ] == 0
    assert result.pair_reduction_telemetry[
        "pair_response_simultaneous_retained_bytes"
    ] == result.pair_reduction_telemetry[
        "pair_stock_context_retained_bytes"
    ]
    assert result.exactness_evidence["schema_version"] == (
        "formal-shared-artifact-exactness-v1"
    )
    assert result.exactness_evidence["artifacts_sha256"]
    canonical = result.exactness_evidence["artifacts"][
        "canonical_events"
    ]
    raw = _synthetic_events()
    assert result.exactness_evidence["artifacts"]["input_events"]["rows"] == len(raw)
    assert canonical["rows"] == len(raw.loc[~raw.seq.isin([32, 33])])
    assert canonical["context_rows"] + canonical["evidence_rows"] + canonical[
        "future_rows"
    ] == canonical["rows"]
    assert result.pair_reduction_telemetry[
        "response_winner_exactness_sha256"
    ]
    assert result.pair_reduction_telemetry[
        "response_winner_exactness_evidence"
    ]
    transform_metrics = result.pair_reduction_telemetry["transforms"]
    assert transform_metrics
    assert any(metrics["response"] for metrics in transform_metrics.values())
    assert all(
        {
            "base_logic",
            "response",
            "array_reduction",
            "array_transform",
            "calls",
            "edges",
            "seconds",
            "errors",
        }
        == set(metrics)
        for metrics in transform_metrics.values()
    )
    assert all(metrics["seconds"] >= 0.0 for metrics in transform_metrics.values())
    response_progress = [
        event
        for event in progress_events
        if event["event_type"] == "response_progress"
    ]
    assert response_progress
    assert any(
        event.get("accepted_pairs_total", 0) > 0
        for event in response_progress
    )
    assert any(
        event.get("response_output_identities")
        or event.get("transform_output_identity")
        for event in response_progress
    )
    completion_progress = [
        event
        for event in progress_events
        if event.get("phase") == "formal_stock_day_complete"
    ]
    assert len(completion_progress) == 1
    assert completion_progress[0]["immediate"] is False
    assert completion_progress[0]["phase_seconds"][
        "shared_artifact_build_total"
    ] > 0.0
    assert completion_progress[0]["scorer_phase_seconds"]
    if result.pair_candidates is not None:
        result.pair_candidates.close(remove_owned_staging=True)


@pytest.mark.parametrize("version_date", [DAY, "2024-01-03"])
def test_engine_rejects_nonprior_historical_baseline_versions(version_date):
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(_synthetically_calibrated_document()),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(),
    )
    invalid = pd.DataFrame(
        [
            {
                "baseline_schema_version": HIST_BASELINE_SCHEMA_VERSION,
                "effective_date": DAY,
                "version_date": version_date,
                "code": "000001",
                "calibration": "calib_histmed_stock",
            }
        ]
    )

    with pytest.raises(ValueError, match="version_date < current date"):
        engine.run_stock_day(
            _synthetic_events(),
            historical_baselines={"cancel_intensity": invalid},
        )


def test_vendor_trade_side_never_changes_score_v1_outputs():
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(_synthetically_calibrated_document()),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(),
    )
    agrees = _synthetic_events()
    disagrees = _synthetic_events()
    agrees["vendor_aggressor_side_raw"] = pd.NA
    disagrees["vendor_aggressor_side_raw"] = pd.NA
    agrees.loc[agrees["etype"].eq("trade"), "vendor_aggressor_side_raw"] = "B"
    disagrees.loc[disagrees["etype"].eq("trade"), "vendor_aggressor_side_raw"] = "S"

    agrees_result = engine.run_stock_day(agrees)
    disagrees_result = engine.run_stock_day(disagrees)

    pd.testing.assert_frame_equal(agrees_result.row, disagrees_result.row)
    assert agrees_result.telemetry == disagrees_result.telemetry


def test_daily_shard_contains_all_stocks_hashes_and_telemetry(tmp_path):
    catalog = PreregisterCatalog.from_document(_synthetically_calibrated_document())
    engine = FormalFactorEngine(
        catalog=catalog,
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(output_root=tmp_path),
    )
    second = _synthetic_events("000002")
    run = engine.run_day(
        date=DAY,
        stock_day_events={"000002": second, "000001": _synthetic_events("000001")},
    )

    assert run.panel["code"].tolist() == ["000001", "000002"]
    assert run.shard_path == tmp_path / "panel_win0930_1030" / "shards" / f"date={DAY}.parquet"
    assert run.telemetry_path == tmp_path / "panel_win0930_1030" / "shards" / f"date={DAY}.telemetry.json"
    restored = pd.read_parquet(run.shard_path)
    assert restored["registry_hash"].unique().tolist() == [catalog.registry_hash]
    telemetry = json.loads(run.telemetry_path.read_text(encoding="utf-8"))
    assert telemetry["output_rows"] == 2
    assert telemetry["computed_count"] == 102
    assert telemetry["skipped_count"] == 8
    assert telemetry["config_hash"] == engine.config.config_hash
    assert telemetry["pair_candidate_window_seconds"] == 3.0
    assert telemetry["pair_candidate_window_events"] is None
    assert telemetry["response_lookback_seconds"] == 1.0
    assert telemetry["registry_hash"] == catalog.registry_hash
    for code in ("000001", "000002"):
        assert (
            tmp_path
            / "pair_candidates"
            / "win_0930_1030"
            / f"code={code}"
            / f"date={DAY}"
            / "components.parquet"
        ).exists()


def test_daily_shard_with_formal_pending_catalog_writes_skip_telemetry(tmp_path):
    catalog = PreregisterCatalog.from_document(_load_document())
    engine = FormalFactorEngine(
        catalog=catalog,
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(output_root=tmp_path),
    )

    run = engine.run_day(date=DAY, stock_day_events={"000001": _synthetic_events()})
    telemetry = json.loads(run.telemetry_path.read_text(encoding="utf-8"))

    assert telemetry["computed_count"] == 0
    assert telemetry["skipped_count"] == 55
    assert {item["reason"] for item in telemetry["factors"]} == {
        "pending_calibration",
        "blocked: missing_hist_baseline:cancel_intensity",
        "blocked: missing_hist_baseline:lifetime",
    }
    assert {item["horizon_seconds"] for item in telemetry["factors"]} == {None}
