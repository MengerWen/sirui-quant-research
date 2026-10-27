from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_candidate_gates import CandidateGateConfig
from algobench.formal_panel import (
    FORMAL_PANEL_CONSUMER_NAME,
    FormalPanelConsumer,
    _aggregate_pair_candidate_telemetry,
    _day_fingerprint,
    _engine_phase,
    _formal_stream_priority_codes,
    _frozen_activity_priority_rows,
    _pair_candidate_payload_for_day,
    _resolve_progress_hot_root,
    _universe_identity,
    assert_szse_codes,
    assert_szse_extracted_frame,
    run_formal_panel,
    run_formal_windows,
)
from algobench.formal_artifact_graph import persisted_artifacts
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_derived_fragments import (
    CALIBRATION_KIND,
    GATE_CALIBRATION_KIND,
)
from algobench.formal_pair_execution import plan_pair_execution
from algobench.formal_labels import PriceBatch, prepare_rqdata_price_frame
from algobench.paths import (
    formal_calibration_pair_sufficient_root,
    formal_l2_availability_manifest_path,
    formal_l2_availability_path,
    formal_label_shard_path,
    formal_pair_candidate_root,
    formal_pair_candidate_staging_root,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
    hist_baseline_frozen_path,
    intraday_label_shard_path,
)


DAY1 = "2024-01-02"
DAY2 = "2024-01-03"
FORMAL_COLUMNS = ("formal_a__score_v1__count", "formal_a__score_v1__qty")
SETTINGS_CALLS: list[dict[str, object]] = []


def test_progress_hot_root_defaults_local_and_isolated(
    tmp_path, monkeypatch
) -> None:
    local_tmp = tmp_path / "local-tmp"
    scratch = tmp_path / "durable-scratch"
    output = tmp_path / "output"
    monkeypatch.delenv("SIRUI_PROGRESS_HOT_ROOT", raising=False)
    monkeypatch.setattr(
        "algobench.formal_panel.tempfile.gettempdir", lambda: str(local_tmp)
    )

    resolved = _resolve_progress_hot_root(
        derived_scratch_root=scratch,
        output_root=output,
        run_id="formal-test",
    )

    assert resolved == (local_tmp / "sirui-formal-progress/formal-test").resolve()


def test_progress_hot_root_rejects_derived_scratch_overlap(
    tmp_path, monkeypatch
) -> None:
    scratch = tmp_path / "durable-scratch"
    monkeypatch.setenv("SIRUI_PROGRESS_HOT_ROOT", str(scratch / "progress"))

    with pytest.raises(ValueError, match="disjoint"):
        _resolve_progress_hot_root(
            derived_scratch_root=scratch,
            output_root=tmp_path / "output",
            run_id="formal-test",
        )


def test_formal_stream_priority_uses_only_strict_prior_stock_baselines(
    tmp_path,
) -> None:
    path = hist_baseline_frozen_path(
        tmp_path,
        "activity",
        window_token="win_0930_0935",
    )
    path.parent.mkdir(parents=True)
    pd.DataFrame(
        {
            "code": ["000003", "000001", "000002", "000004"],
            "version_date": [DAY1, DAY1, DAY2, DAY1],
            "fallback_level": [1, 1, 1, 2],
            "activity_rate_median": [10.0, 5.0, 100.0, 100.0],
        }
    ).to_parquet(path, index=False)
    _frozen_activity_priority_rows.cache_clear()

    selected = _formal_stream_priority_codes(
        tmp_path,
        DAY2,
        ("000001", "000002", "000003", "000004"),
        window_tokens=("win_0930_0935",),
        limit=2,
    )

    assert selected == ("000001", "000003")


def test_train_artifact_mode_is_fail_closed_in_day_fingerprint():
    identity = {
        "version": "universe-v1",
        "fingerprint": "universe-hash",
    }
    full = _day_fingerprint(
        date=DAY1,
        phase="train",
        expected_codes=("000001",),
        universe_identity=identity,
        engine=_FakeEngine(),
        formal_columns=FORMAL_COLUMNS,
        train_artifact_mode="full",
    )
    shadow = _day_fingerprint(
        date=DAY1,
        phase="train",
        expected_codes=("000001",),
        universe_identity=identity,
        engine=_FakeEngine(),
        formal_columns=FORMAL_COLUMNS,
        train_artifact_mode="shadow",
        pair_scoring_mode="shadow",
    )

    assert full["fingerprint"] != shadow["fingerprint"]
    assert full["train_artifact_config_hash"] != shadow["train_artifact_config_hash"]
    assert full["train_artifact_approval_status"] == "safe_default_full"
    assert full["pair_scoring_mode"] == "store"
    assert shadow["pair_scoring_mode"] == "shadow"
    assert shadow["pair_sink_contract"]["create_parquet_sink"] is True
    assert shadow["pair_sink_contract"]["create_calibration_sink"] is True


def test_bucket_count_and_sink_contract_are_part_of_day_fingerprint():
    identity = {
        "version": "universe-v1",
        "fingerprint": "universe-hash",
    }


def test_event_replay_mode_is_part_of_day_fingerprint():
    identity = {"version": "universe-v1", "fingerprint": "universe-hash"}
    legacy_engine = _FakeEngine()
    legacy_engine.config = SimpleNamespace(
        config_hash="engine-config", event_replay_mode="legacy"
    )
    fused_engine = _FakeEngine()
    fused_engine.config = SimpleNamespace(
        config_hash="engine-config", event_replay_mode="fused"
    )

    legacy = _day_fingerprint(
        date=DAY1,
        phase="train",
        expected_codes=("000001",),
        universe_identity=identity,
        engine=legacy_engine,
        formal_columns=FORMAL_COLUMNS,
    )
    fused = _day_fingerprint(
        date=DAY1,
        phase="train",
        expected_codes=("000001",),
        universe_identity=identity,
        engine=fused_engine,
        formal_columns=FORMAL_COLUMNS,
    )

    assert legacy["event_replay_mode"] == "legacy"
    assert fused["event_replay_mode"] == "fused"
    assert legacy["fingerprint"] != fused["fingerprint"]
    base = _day_fingerprint(
        date=DAY1,
        phase="train",
        expected_codes=("000001",),
        universe_identity=identity,
        engine=_FakeEngine(),
        formal_columns=FORMAL_COLUMNS,
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
        derived_bucket_count=0,
    )
    bucketed = _day_fingerprint(
        date=DAY1,
        phase="train",
        expected_codes=("000001",),
        universe_identity=identity,
        engine=_FakeEngine(),
        formal_columns=FORMAL_COLUMNS,
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
        derived_bucket_count=64,
    )

    assert base["fingerprint"] != bucketed["fingerprint"]
    assert bucketed["derived_bucket_count"] == 64
    assert bucketed["pair_sink_contract"] == {
        "version": "pair_sink_contract_v1",
        "create_parquet_sink": False,
        "create_calibration_sink": True,
        "create_reducer_sink": False,
            "persist_full_pairs": False,
            "require_exact_shadow_compare": False,
            "required_pair_schema_version": "pair_candidates_v5",
            "failure_reason": None,
        }


def test_response_execution_mode_is_part_of_day_fingerprint():
    identity = {"version": "universe-v1", "fingerprint": "universe-hash"}
    legacy_engine = _FakeEngine()
    legacy_engine.config = SimpleNamespace(
        config_hash="engine-config",
        response_execution_mode="legacy",
    )
    optimized_engine = _FakeEngine()
    optimized_engine.config = SimpleNamespace(
        config_hash="engine-config",
        response_execution_mode="optimized",
    )

    legacy = _day_fingerprint(
        date=DAY1,
        phase="evaluation",
        expected_codes=("000001",),
        universe_identity=identity,
        engine=legacy_engine,
        formal_columns=FORMAL_COLUMNS,
    )
    optimized = _day_fingerprint(
        date=DAY1,
        phase="evaluation",
        expected_codes=("000001",),
        universe_identity=identity,
        engine=optimized_engine,
        formal_columns=FORMAL_COLUMNS,
    )

    assert legacy["response_execution_mode"] == "legacy"
    assert optimized["response_execution_mode"] == "optimized"
    assert legacy["fingerprint"] != optimized["fingerprint"]


def test_candidate_gate_and_frozen_bundle_hash_are_part_of_day_fingerprint():
    identity = {"version": "universe-v1", "fingerprint": "universe-hash"}
    first = _FakeEngine()
    first_gate = CandidateGateConfig(
        quantity_gate_fraction=0.2,
        limit_price_gate_ticks=3,
    )
    first.config = SimpleNamespace(
        config_hash="same-engine-config",
        candidate_gate_config=first_gate,
        frozen_gate_bundle_hash="a" * 64,
        pair_candidate_window_seconds=3.0,
        pair_candidate_window_events=None,
        quantity_gate_fraction=0.2,
        limit_price_gate_ticks=3,
        response_lookback_seconds=1.0,
    )
    second = _FakeEngine()
    second.config = SimpleNamespace(
        **{
            **vars(first.config),
            "frozen_gate_bundle_hash": "b" * 64,
        }
    )

    first_fingerprint = _day_fingerprint(
        date=DAY1,
        phase="evaluation",
        expected_codes=("000001",),
        universe_identity=identity,
        engine=first,
        formal_columns=FORMAL_COLUMNS,
    )
    second_fingerprint = _day_fingerprint(
        date=DAY1,
        phase="evaluation",
        expected_codes=("000001",),
        universe_identity=identity,
        engine=second,
        formal_columns=FORMAL_COLUMNS,
    )

    assert first_fingerprint["pair_candidate_schema_version"] == (
        "pair_candidates_v5"
    )
    assert first_fingerprint["candidate_gate_config_hash"] == (
        first_gate.config_hash
    )
    assert first_fingerprint["response_lookback_seconds"] == 1.0
    assert first_fingerprint["fingerprint"] != second_fingerprint["fingerprint"]


def test_evaluation_phase_is_score_only() -> None:
    assert _engine_phase("calibration") == "train"
    assert _engine_phase("evaluation") == "score"
    assert persisted_artifacts(_engine_phase("evaluation")) == frozenset()

    execution = plan_pair_execution(
        phase=_engine_phase("evaluation"),
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
        has_active_pair_specs=True,
    ).require_valid()

    assert execution.create_parquet_sink is False
    assert execution.create_calibration_sink is False
    assert execution.create_reducer_sink is True
    assert execution.persist_full_pairs is False


@dataclass(frozen=True)
class _FakeConfig:
    output_root: Path


class _FakeEngine:
    formal_columns = FORMAL_COLUMNS
    config = SimpleNamespace(config_hash="engine-config")
    catalog = SimpleNamespace(registry_hash="registry-hash")
    scorer_registry = SimpleNamespace(registry_hash="scorer-hash")

    def empty_stock_day_result(
        self, *, code, date, pair_candidate_staging_path=None
    ):
        return SimpleNamespace(
            row=pd.DataFrame(
                [
                    {
                        "date": date,
                        "code": code,
                        "engine_schema_version": "formal_engine_v1",
                        "config_hash": "engine-config",
                        "registry_hash": "registry-hash",
                        "scorer_registry_hash": "scorer-hash",
                        FORMAL_COLUMNS[0]: np.nan,
                        FORMAL_COLUMNS[1]: np.nan,
                        "diag__f01__coverage_count": np.nan,
                    }
                ]
            ),
            telemetry=(
                SimpleNamespace(
                    specification_id="formal_a",
                    status="skipped",
                ),
            ),
            pair_candidates=pd.DataFrame(),
        )


def test_invalid_pair_plan_fails_before_date_or_universe_load(tmp_path):
    calls: list[str] = []

    class _ActivePairEngine(_FakeEngine):
        def pair_execution_plan(self, **kwargs):
            return plan_pair_execution(
                phase=kwargs["phase"],
                train_artifact_mode=kwargs["train_artifact_mode"],
                pair_scoring_mode=kwargs["pair_scoring_mode"],
                has_active_pair_specs=True,
            )

    def date_loader(*args, **kwargs):
        del args, kwargs
        calls.append("dates")
        return ("2021-01-04",)

    def universe_loader(*args, **kwargs):
        del args, kwargs
        calls.append("universe")
        return pd.DataFrame()

    with pytest.raises(
        ValueError,
        match="store_requires_materialized_pair_source",
    ):
        run_formal_panel(
            _FakeConfig(output_root=tmp_path),
            start="2021-01-04",
            end="2021-01-04",
            phase="train",
            output_root=tmp_path,
            date_loader=date_loader,
            universe_loader=universe_loader,
            engine=_ActivePairEngine(),
            train_artifact_mode="sufficient",
            pair_scoring_mode="store",
        )

    assert calls == []


def test_consumer_sufficient_stream_creates_no_pair_generation(
    tmp_path, monkeypatch
):
    import algobench.data as data_module

    events = pd.DataFrame(
        [
            {
                "channel_no": 2014,
                "seq": 1,
                "ts": pd.Timestamp(f"{DAY1} 09:29:59.990"),
                "etype": "order",
                "code": "000001",
                "side": "S",
                    "price_tick": 10100,
                "qty": 500,
                "order_id": 901,
                "bid_id": 0,
                "ask_id": 0,
                "ord_type": "L",
            },
            {
                "channel_no": 2014,
                "seq": 10,
                "ts": pd.Timestamp(f"{DAY1} 09:30:01.000"),
                "etype": "order",
                "code": "000001",
                "side": "B",
                    "price_tick": 10000,
                "qty": 100,
                "order_id": 1,
                "bid_id": 0,
                "ask_id": 0,
                "ord_type": "L",
            },
            {
                "channel_no": 2014,
                "seq": 11,
                "ts": pd.Timestamp(f"{DAY1} 09:30:01.010"),
                "etype": "cancel",
                "code": "000001",
                "side": "",
                "price_tick": 0,
                "qty": 100,
                "order_id": 1,
                "bid_id": 0,
                "ask_id": 0,
                "ord_type": "",
            },
            {
                "channel_no": 2014,
                "seq": 12,
                "ts": pd.Timestamp(f"{DAY1} 09:30:01.020"),
                "etype": "order",
                "code": "000001",
                "side": "B",
                    "price_tick": 10000,
                "qty": 100,
                "order_id": 2,
                "bid_id": 0,
                "ask_id": 0,
                "ord_type": "L",
            },
        ]
    )
    monkeypatch.setattr(
        data_module,
        "events_from_tables",
        lambda *args, **kwargs: events.copy(),
    )
    consumer = FormalPanelConsumer(
        cfg=SimpleNamespace(),
        output_root=tmp_path,
        phase="all",
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
        derived_scratch_root=tmp_path / "scratch",
        derived_run_id="test-consumer",
    )
    item = SimpleNamespace(
        date=DAY1,
        code="000001",
        input_rows=0,
        order=pd.DataFrame(columns=["code"]),
        trade=pd.DataFrame(columns=["code"]),
        cancel=pd.DataFrame(columns=["code"]),
    )

    output = consumer(item)

    assert not formal_pair_candidate_root(tmp_path, "000001", DAY1).exists()
    assert not formal_pair_candidate_staging_root(tmp_path).exists()
    assert not list(tmp_path.rglob("pair_candidates/**/components.parquet"))
    assert not list(tmp_path.rglob("pair_candidates/**/manifest.json"))
    calibration_root = formal_calibration_pair_sufficient_root(
        tmp_path, "000001", DAY1
    )
    assert not (calibration_root / "manifest.json").exists()
    assert {
        value["kind"] for value in output.payload["derived_fragments"]
    } == {CALIBRATION_KIND, GATE_CALIBRATION_KIND}
    assert all(
        Path(value["path"]).is_file()
        for value in output.payload["derived_fragments"]
    )
    assert all("pair_candidates" not in path for path in output.artifact_paths)
    assert output.payload["pair_candidate_store_mode"] == "summary"
    assert output.payload["pair_candidate_enumerated"] is True
    assert output.payload["pair_candidate_materialized"] is False
    assert output.payload["pair_candidate_logical_fingerprint"]
    assert output.payload["pair_candidate_replacement_order_id_count"] == 1
    assert len(output.payload["pair_candidate_replacement_order_ids_hash"]) == 64
    assert output.payload["pair_sink_telemetry"]["summary"][
        "instance_count"
    ] == 1
    assert output.payload["pair_sink_telemetry"]["gate_calibration"][
        "instance_count"
    ] == 1
    assert "parquet" not in output.payload["pair_sink_telemetry"]
    projected = _pair_candidate_payload_for_day(
        output.payload,
        code="000001",
    )
    aggregated = _aggregate_pair_candidate_telemetry((projected,))
    assert aggregated["pair_candidate_store_mode"] == "summary"
    assert aggregated["pair_candidate_enumerated_stock_count"] == 1
    assert aggregated["pair_candidate_materialized_stock_count"] == 0
    assert aggregated["parquet_sink_instance_count"] == 0
    assert aggregated["pair_candidate_logical_fingerprints"] == {
        "000001": output.payload["pair_candidate_logical_fingerprint"]
    }
    assert aggregated["pair_candidate_replacement_order_ids"] == {
        "000001": {
            "count": 1,
            "hash": output.payload[
                "pair_candidate_replacement_order_ids_hash"
            ],
        }
    }
    for name in (
        "pair_raw_time_window_count",
        "pair_qty_gate_rejected_count",
        "pair_limit_price_gate_rejected_count",
        "pair_special_price_unobservable_rejected_count",
        "pair_gate_accepted_count",
    ):
        assert aggregated[name] == output.payload[name]
    funnel = aggregated["pair_candidate_funnel"]
    assert funnel["schema_version"] == "pair_candidate_funnel_v2"
    assert funnel["contract"] == "fixed_policy_calibration_v1"
    assert funnel["upstream_conserved"] is True
    assert funnel["candidate_conserved"] is True
    assert funnel["all_sink_rows_conserved"] is True


def test_consumer_configuration_does_not_capture_run_date_collections(
    tmp_path,
) -> None:
    consumer = FormalPanelConsumer(
        cfg=SimpleNamespace(),
        output_root=tmp_path,
        phase="train",
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
        derived_scratch_root=tmp_path / "scratch",
        derived_run_id="test-consumer-shape",
    )

    assert not {
        "dates",
        "contexts",
        "generations",
        "date_generations",
    }.intersection(vars(consumer))


class _FakeScheduler:
    calls: list[tuple[object, ...]] = []
    drop_column = ""
    failed_dates: set[str] = set()
    no_data_codes: set[str] = set()
    omitted_telemetry_tables: set[str] = set()

    def __init__(self, settings, **kwargs):
        self.settings = settings
        self.consumers = []
        self.telemetry_sink = kwargs.get("telemetry_sink")

    def register(self, name, consumer, **_kwargs):
        self.consumers.append((name, consumer))

    def run(self, plans, *, manifest_path=None, on_day_complete=None):
        from snapshot.io import data_time_intervals_fingerprint
        from snapshot.query_plan import QueryTelemetry

        type(self).calls.append(tuple(plans))
        tasks = []
        dates = []
        for plan in plans:
            if plan.date in type(self).failed_dates:
                dates.append(
                    SimpleNamespace(
                        date=plan.date,
                        status="failed",
                        code_count=0,
                        elapsed_seconds=0.0,
                        error="synthetic Doris parse failure",
                    )
                )
                continue
            available_codes = [
                code
                for code in (plan.codes or ())
                if code not in type(self).no_data_codes
            ]
            per_code_rows = {"order": 10, "trade": 15, "cancel": 5}
            for table, rows in per_code_rows.items():
                if table in type(self).omitted_telemetry_tables:
                    continue
                self.telemetry_sink(
                    QueryTelemetry(
                        date=plan.date,
                        table=table,
                        code_count=len(available_codes),
                        rows=rows * len(available_codes),
                        bytes_read=100 * len(available_codes),
                        first_row_seconds=0.01,
                        elapsed_seconds=0.1,
                        peak_rss_bytes=1024,
                        data_time_upper_bound=plan.data_time_upper_bound,
                        table_parallelism=plan.table_parallelism,
                    )
                )
            date_record = SimpleNamespace(
                date=plan.date,
                status="done",
                code_count=len(plan.codes or ()),
                elapsed_seconds=1.25,
                compute_seconds=0.4,
                max_compute_tasks_in_flight_observed=len(plan.codes or ()),
                max_busy_workers_observed=len(plan.codes or ()),
            )
            dates.append(date_record)
            day_tasks = []
            for code in plan.codes or ():
                if code in type(self).no_data_codes:
                    day_tasks.append(
                        SimpleNamespace(
                            consumer=FORMAL_PANEL_CONSUMER_NAME,
                            date=plan.date,
                            code=code,
                            status="skipped_no_data",
                            input_rows=0,
                            elapsed_seconds=0.0,
                            error="no rows for the explicit stock-day scope",
                            payload=None,
                        )
                    )
                    continue
                row = {
                    "date": plan.date,
                    "code": code,
                    "engine_schema_version": "formal_engine_v1",
                    "config_hash": "engine-config",
                    "registry_hash": "registry-hash",
                    "scorer_registry_hash": "scorer-hash",
                    FORMAL_COLUMNS[0]: 0.25,
                    FORMAL_COLUMNS[1]: 0.5,
                    "diag__f01__coverage_count": 1.0,
                }
                row.pop(type(self).drop_column, None)
                day_tasks.append(
                    SimpleNamespace(
                        consumer=FORMAL_PANEL_CONSUMER_NAME,
                        date=plan.date,
                        code=code,
                        status="done",
                        input_rows=30,
                        elapsed_seconds=0.2,
                        error="",
                        payload={
                            "row": pd.DataFrame([row]),
                            "factor_telemetry": (),
                            "table_rows": {"order": 10, "trade": 15, "cancel": 5},
                            "event_seconds": 0.05,
                            "factor_seconds": 0.15,
                            "pair_candidate_raw_pair_count": 32,
                            "pair_candidate_basic_rejected_count": 10,
                            "pair_candidate_overlap_checked_count": 18,
                            "pair_candidate_accepted_pair_count": 12,
                            "pair_candidate_rows": 12,
                            "pair_candidate_batches": 2,
                            "pair_candidate_arrow_bytes": 1200,
                            "pair_candidate_max_raw_pairs": 8,
                            "pair_candidate_max_output_batch_rows": 7,
                            "pair_candidate_build_seconds": 0.02,
                            "pair_candidate_store_mode": "parquet",
                            "pair_candidate_schema_version": "pair_candidates_v5",
                            "pair_candidate_persisted_column_count": 15,
                            "pair_candidate_derived_column_count": 6,
                            "pair_candidate_segment_rejected_count": 3,
                            "pair_candidate_missing_segment_rejected_count": 1,
                            "pair_candidate_replace_first_live_count": 2,
                            "pair_candidate_replace_first_traded_count": 1,
                            "pair_candidate_batch_row_bound": 10,
                            "pair_stream_telemetry_enabled": True,
                            "pair_sink_telemetry": {
                                "parquet": {
                                    "instance_count": 1,
                                    "consume_calls": 2,
                                    "consume_rows": 12,
                                    "consume_seconds": 0.01,
                                    "finish_seconds": 0.002,
                                    "retained_bytes": 128,
                                }
                            },
                        },
                    )
                )
            if on_day_complete is not None:
                on_day_complete(date_record, tuple(day_tasks))
                for task in day_tasks:
                    task.payload = None
            tasks.extend(day_tasks)
        return SimpleNamespace(
            settings=self.settings,
            dates=tuple(dates),
            tasks=tuple(tasks),
            retained_task_payload_bytes=0,
            day_callback_seconds=0.0,
            day_commit_seconds=0.0,
        )


@pytest.fixture(autouse=True)
def _reset_scheduler():
    _FakeScheduler.calls = []
    _FakeScheduler.drop_column = ""
    _FakeScheduler.failed_dates = set()
    _FakeScheduler.no_data_codes = set()
    _FakeScheduler.omitted_telemetry_tables = set()
    _MultiWindowScheduler.calls = []
    _MultiWindowScheduler.registration_orders = []
    _MultiWindowScheduler.registration_dependencies = []
    _RecordingWindowConsumer.calls = []
    SETTINGS_CALLS.clear()


def _universe(_cfg, dates):
    return pd.DataFrame(
        [
            {
                "code": code,
                "date": day,
                "exchange": "XSHE",
                "security_type": "CS",
                "board_type": "MainBoard",
                "listed_date": "2000-01-01",
                "de_listed_date": "",
                "listing_age_days": 8000,
                "is_st": False,
                "is_new_listing_60d": False,
                "has_l2": True,
            }
            for day in dates
            for code in ("000001", "300001")
        ]
    )


def _settings_factory(**kwargs):
    SETTINGS_CALLS.append(dict(kwargs))
    return SimpleNamespace(
        extract_workers=kwargs["extract_workers"],
        compute_workers=kwargs["compute_workers"],
        compute_queue_depth=kwargs["compute_queue_depth"],
        parser_threads_per_stream=kwargs["parser_threads_per_stream"],
        materialized_day_limit=kwargs["materialized_day_limit"],
        worker_internal_threads=kwargs["worker_internal_threads"],
    )


class _MultiWindowEngine:
    def __init__(self, window_spec):
        self.formal_columns = (
            f"formal_a__score_v1__{window_spec.output_token}__count",
        )
        self.config = SimpleNamespace(
            config_hash=f"engine-{window_spec.window_id}",
            train_artifact_mode="sufficient",
            pair_scoring_mode="stream",
            event_replay_mode="fused",
            window_spec=window_spec,
        )
        self.catalog = SimpleNamespace(
            registry_hash="registry-hash",
            rendered_catalog_hash=f"catalog-{window_spec.window_id}",
        )
        self.scorer_registry = SimpleNamespace(registry_hash="scorer-hash")


class _RecordingWindowConsumer:
    calls: list[tuple[str, str, str, int, int]] = []

    def __init__(self, **kwargs):
        self.window_spec = kwargs["window_spec"]

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput

        timestamps = pd.to_datetime(item.trade.get("data_time"), errors="coerce")
        end = pd.Timestamp.combine(
            pd.Timestamp(item.date).date(),
            self.window_spec.evidence_end_exclusive,
        )
        type(self).calls.append(
            (
                self.window_spec.window_id,
                str(item.date),
                str(item.code),
                id(item.trade),
                int(timestamps.lt(end).sum()),
            )
        )
        return ConsumerOutput(
            payload={
                "factor_window_id": self.window_spec.window_id,
                "factor_window_token": self.window_spec.output_token,
                "factor_window_spec_hash": self.window_spec.spec_hash,
            }
        )


class _MultiWindowScheduler:
    calls: list[tuple[object, ...]] = []
    registration_orders: list[tuple[str, ...]] = []
    registration_dependencies: list[dict[str, tuple[str, ...]]] = []

    def __init__(self, settings, **kwargs):
        self.settings = settings
        self.telemetry_sink = kwargs["telemetry_sink"]
        self.consumers: list[tuple[str, object]] = []
        self.dependencies: dict[str, tuple[str, ...]] = {}

    def register(self, name, consumer, *, depends_on_success_of=()):
        self.consumers.append((str(name), consumer))
        self.dependencies[str(name)] = tuple(depends_on_success_of)

    def run(self, plans, *, manifest_path=None, on_day_complete=None):
        from snapshot.io import data_time_intervals_fingerprint
        from snapshot.query_plan import QueryTelemetry

        del manifest_path
        plans = tuple(plans)
        type(self).calls.append(plans)
        type(self).registration_orders.append(
            tuple(name for name, _ in self.consumers)
        )
        type(self).registration_dependencies.append(dict(self.dependencies))
        tasks = []
        dates = []
        for plan in plans:
            for spec in plan.specs():
                self.telemetry_sink(
                    QueryTelemetry(
                        date=plan.date,
                        table=spec.table,
                        code_count=len(plan.codes or ()),
                        rows=len(plan.codes or ()),
                        bytes_read=100,
                        first_row_seconds=0.01,
                        elapsed_seconds=0.1,
                        peak_rss_bytes=1024,
                        data_time_upper_bound=spec.data_time_upper_bound,
                        data_time_intervals=spec.data_time_intervals,
                        data_time_intervals_fingerprint=(
                            data_time_intervals_fingerprint(
                                spec.data_time_intervals
                            )
                        ),
                        read_rows=len(plan.codes or ()),
                        retained_rows=len(plan.codes or ()),
                        table_parallelism=plan.table_parallelism,
                    )
                )
            date_record = SimpleNamespace(
                date=plan.date,
                status="done",
                code_count=len(plan.codes or ()),
                elapsed_seconds=0.5,
                compute_seconds=0.2,
            )
            dates.append(date_record)
            day_tasks = []
            for code in plan.codes or ():
                item = SimpleNamespace(
                    date=plan.date,
                    code=code,
                    order=pd.DataFrame({"code": [code]}),
                    trade=pd.DataFrame(
                        {
                            "code": [code] * 5,
                            "channel_no": [1] * 5,
                            "seq": [1, 2, 3, 4, 5],
                            "data_time": pd.to_datetime(
                                [
                                    f"{plan.date} 09:32:59.999",
                                    f"{plan.date} 09:33:00.000",
                                    f"{plan.date} 09:44:00.000",
                                    f"{plan.date} 09:44:30.000",
                                    f"{plan.date} 09:45:00.000",
                                ]
                            ),
                            "price": [10.0, 99.0, 11.0, 13.0, 88.0],
                            "qty": [100.0, 100.0, 100.0, 300.0, 100.0],
                        }
                    ),
                    cancel=pd.DataFrame({"code": [code]}),
                )
                for consumer_name, consumer in self.consumers:
                    output = consumer(item)
                    day_tasks.append(
                        SimpleNamespace(
                            consumer=consumer_name,
                            date=plan.date,
                            code=code,
                            status="done",
                            input_rows=3,
                            elapsed_seconds=0.01,
                            error="",
                            payload=output.payload,
                        )
                    )
            if on_day_complete is not None:
                on_day_complete(date_record, tuple(day_tasks))
            tasks.extend(day_tasks)
        return SimpleNamespace(
            settings=self.settings,
            dates=tuple(dates),
            tasks=tuple(tasks),
            retained_task_payload_bytes=0,
        )


def _multiwindow_finalizer(calls, *, fail_window=""):
    def finalize(**kwargs):
        window = kwargs["window_spec"]
        day = str(kwargs["date_record"].date)
        calls.append((window.window_id, day, kwargs["consumer_name"]))
        if window.window_id == fail_window:
            raise RuntimeError(f"synthetic {window.window_id} finalizer failure")
        tasks = [
            task
            for task in kwargs["day_tasks"]
            if task.consumer == kwargs["consumer_name"]
        ]
        assert [task.code for task in tasks] == list(
            kwargs["context"]["expected_codes"]
        )
        shard = Path(kwargs["context"]["shard"])
        shard.parent.mkdir(parents=True, exist_ok=True)
        shard.write_bytes(window.output_token.encode("utf-8"))
        return {
            **kwargs["context"]["fingerprint"],
            "schema_version": "formal_panel_runner_v2",
            "status": "success",
            "date": day,
            "formal_columns": list(kwargs["formal_columns"]),
            "timing_seconds": {},
        }

    return finalize


def _formal_price_batch() -> PriceBatch:
    calendar = pd.to_datetime(
        [DAY1, "2024-01-03", "2024-01-04", "2024-01-05"]
    )
    adjusted = []
    raw = []
    for code in ("000001", "300001"):
        for offset, day in enumerate(calendar):
            price = 11.0 + offset
            adjusted.append(
                {
                    "code": code,
                    "date": day,
                    "open_adj": price,
                    "close_adj": price + 0.5,
                    "is_suspended": False,
                }
            )
            raw.append(
                {
                    "code": code,
                    "date": day,
                    "close": price + 0.5,
                    "low": price - 1.0,
                    "high": price + 1.0,
                    "total_turnover": (price + 0.25) * 100.0,
                    "volume": 100.0,
                }
            )
    return PriceBatch(
        frame=prepare_rqdata_price_frame(
            pd.DataFrame(adjusted), pd.DataFrame(raw)
        ),
        calendar=tuple(calendar),
        fingerprint="multi-label-price-batch",
        anchor_date=calendar[-1],
    )


def _run_multiwindow(
    tmp_path: Path,
    monkeypatch,
    *,
    evaluation_ids=None,
    resume=False,
    fail_window="",
    build_labels=False,
    retain_full_day_manifests=True,
    compress_day_manifests=False,
    day_finalizer=None,
    day_manifest_ready=None,
    object_publication=None,
):
    import algobench.formal_panel as panel_module

    specs = load_formal_evaluation_specs()
    selected = specs.selected_evaluations(evaluation_ids)
    windows = tuple(
        specs.factor_windows[window_id]
        for window_id in dict.fromkeys(value.factor_window_id for value in selected)
    )
    finalizer_calls = []
    monkeypatch.setattr(panel_module, "FormalPanelConsumer", _RecordingWindowConsumer)
    monkeypatch.setattr(
        panel_module,
        "_finalize_formal_day",
        _multiwindow_finalizer(finalizer_calls, fail_window=fail_window),
    )
    result = run_formal_windows(
        _FakeConfig(output_root=tmp_path),
        evaluation_config=specs,
        evaluation_ids=tuple(value.evaluation_id for value in selected),
        start=DAY1,
        end=DAY1,
        phase="all",
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
        event_replay_mode="fused",
        workers=1,
        resume=resume,
        output_root=tmp_path,
        dates=(DAY1,),
        codes=("000001",),
        universe_loader=_universe,
        scheduler_factory=_MultiWindowScheduler,
        settings_factory=_settings_factory,
        engines={
            window.window_id: _MultiWindowEngine(window) for window in windows
        },
        derived_scratch_root=tmp_path / "derived-scratch",
        build_labels=build_labels,
        retain_full_day_manifests=retain_full_day_manifests,
        compress_day_manifests=compress_day_manifests,
        day_finalizer=day_finalizer,
        day_manifest_ready=day_manifest_ready,
        object_publication=object_publication,
        formal_label_price_batch=(
            _formal_price_batch() if build_labels else None
        ),
        formal_label_audit_report=(
            {
                "passed": True,
                "price_batch_fingerprint": "multi-label-price-batch",
            }
            if build_labels
            else None
        ),
    )
    return result, finalizer_calls


def test_multiwindow_resume_passes_the_configured_publication_backend(tmp_path, monkeypatch):
    import algobench.formal_panel as panel

    publisher = object()

    class BackendReceived(Exception):
        pass

    def check_backend(*args, object_publication=None, **kwargs):
        assert object_publication is publisher
        raise BackendReceived

    monkeypatch.setattr(panel, "_completed_day_matches", check_backend)
    with pytest.raises(BackendReceived):
        _run_multiwindow(tmp_path, monkeypatch, resume=True, object_publication=publisher)


@pytest.mark.parametrize("compressed", [False, True])
def test_committed_manifest_references_support_bounded_retention_and_resume(tmp_path, monkeypatch, compressed):
    from algobench.formal_panel import resolve_day_manifest
    result, _ = _run_multiwindow(tmp_path, monkeypatch, retain_full_day_manifests=False, compress_day_manifests=compressed)
    for run in result.window_runs.values():
        record = run.manifests[0]
        assert set(record) == {"date", "manifest_reference"}
        assert resolve_day_manifest(record)["date"] == DAY1
        assert record["manifest_reference"].get("compression") == ("gzip" if compressed else None)
    monkeypatch.setattr("algobench.formal_panel._completed_day_matches", lambda *args, **kwargs: True)
    resumed, _ = _run_multiwindow(tmp_path, monkeypatch, resume=True, retain_full_day_manifests=False, compress_day_manifests=compressed)
    for run in resumed.window_runs.values():
        assert run.skipped_dates == (DAY1,)
        record = run.manifests[0]
        assert resolve_day_manifest(record)["date"] == DAY1
    path = Path(record["manifest_reference"]["path"])
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="manifest hash differs"):
        resolve_day_manifest(record)


def test_multiwindow_runner_shares_query_and_finalizes_in_config_order(
    tmp_path, monkeypatch
):
    result, finalizer_calls = _run_multiwindow(tmp_path, monkeypatch)

    assert len(_MultiWindowScheduler.calls) == 1
    plans = _MultiWindowScheduler.calls[0]
    assert len(plans) == 1
    assert plans[0].date == DAY1
    assert plans[0].codes == ("000001",)
    assert plans[0].tables == ("order", "trade", "cancel")
    assert plans[0].data_time_upper_bound is None
    assert {
        table: tuple(
            (interval.start_inclusive, interval.end_exclusive)
            for interval in intervals
        )
        for table, intervals in plans[0].data_time_intervals_by_table.items()
    } == {
        "order": ((None, f"{DAY1} 10:30:00"),),
        "trade": ((None, f"{DAY1} 10:30:00"),),
        "cancel": ((None, f"{DAY1} 10:30:00"),),
    }
    assert result.query_data_time_upper_bound == "10:30:00"
    assert result.consumer_order == (
        "formal_panel_win0930_1030",
        "formal_panel_win0930_0933",
    )
    assert _MultiWindowScheduler.registration_orders == [result.consumer_order]
    assert [value[0] for value in _RecordingWindowConsumer.calls] == [
        "open1h_v1",
        "open3m_v1",
    ]
    assert len({value[3] for value in _RecordingWindowConsumer.calls}) == 1
    assert [value[0] for value in finalizer_calls] == [
        "open1h_v1",
        "open3m_v1",
    ]
    assert result.complete_manifest_path is not None
    assert result.complete_manifest_path.is_file()
    for window_id, token in (
        ("open1h_v1", "win_0930_1030"),
        ("open3m_v1", "win_0930_0933"),
    ):
        assert result.window_runs[window_id].processed_dates == (DAY1,)
        assert formal_panel_shard_path(
            tmp_path, DAY1, window_token=token
        ).is_file()
        assert formal_panel_telemetry_path(
            tmp_path, DAY1, window_token=token
        ).is_file()
    assert all(
        "win_0930_1030" in column
        for column in _MultiWindowEngine(
            load_formal_evaluation_specs().factor_windows["open1h_v1"]
        ).formal_columns
    )
    assert all(
        "win_0930_0933" in column
        for column in _MultiWindowEngine(
            load_formal_evaluation_specs().factor_windows["open3m_v1"]
        ).formal_columns
    )
    assert not (tmp_path / "pair_candidates").exists()
    assert not (tmp_path / ".pair-candidate-staging").exists()


def test_day_finalizer_reads_live_payloads_before_scheduler_release(tmp_path, monkeypatch):
    original = _MultiWindowScheduler.run
    observed = []
    def release_after_day(self, plans, *, manifest_path=None, on_day_complete=None):
        run = original(self, plans, manifest_path=manifest_path, on_day_complete=on_day_complete)
        for task in run.tasks:
            task.payload = None
        return run
    monkeypatch.setattr(_MultiWindowScheduler, "run", release_after_day)
    def finalize(date_record, tasks, settings):
        assert date_record.date == DAY1 and all(task.payload is not None for task in tasks)
        assert formal_panel_shard_path(tmp_path, DAY1, window_token="win_0930_1030").is_file()
        observed.append(tuple(task.consumer for task in tasks))
    result, _ = _run_multiwindow(tmp_path, monkeypatch, day_finalizer=finalize)
    assert observed == [result.consumer_order]
    assert all(task.payload is None for task in result.scheduler_run.tasks)


def test_day_finalizer_failure_prevents_complete_run_commit(tmp_path, monkeypatch):
    def finalize(*args):
        raise RuntimeError("auxiliary source validation failed")
    with pytest.raises(RuntimeError, match="auxiliary source validation"):
        _run_multiwindow(tmp_path, monkeypatch, day_finalizer=finalize)
    assert not list(tmp_path.glob("complete_manifest*.json"))


def test_completed_day_manifest_callback_precedes_telemetry_write(tmp_path, monkeypatch):
    observed = []
    def ready(manifest):
        window = manifest["factor_window_token"]
        assert formal_panel_shard_path(tmp_path, DAY1, window_token=window).is_file()
        assert not formal_panel_telemetry_path(tmp_path, DAY1, window_token=window).exists()
        assert manifest["status"] == "success"
        observed.append(window)
    result, _ = _run_multiwindow(tmp_path, monkeypatch, day_manifest_ready=ready)
    assert observed == [run.manifests[0]["factor_window_token"] for run in result.window_runs.values()]
    assert all(formal_panel_telemetry_path(tmp_path, DAY1, window_token=window).is_file() for window in observed)


def test_completed_day_manifest_callback_failure_prevents_telemetry_commit(tmp_path, monkeypatch):
    def ready(manifest):
        raise RuntimeError("day evidence submission failed")
    with pytest.raises(RuntimeError, match="day evidence submission failed"):
        _run_multiwindow(tmp_path, monkeypatch, day_manifest_ready=ready)
    assert not formal_panel_telemetry_path(tmp_path, DAY1, window_token="win_0930_0935").exists()


def test_intraday_only_label_free_query_prunes_target_interval(
    tmp_path, monkeypatch
):
    result, _ = _run_multiwindow(
        tmp_path,
        monkeypatch,
        evaluation_ids=("intraday_open3m_vwap0944_0945_v1",),
    )

    plan = _MultiWindowScheduler.calls[0][0]
    assert plan.data_time_upper_bound is None
    assert all(
        tuple(
            (interval.start_inclusive, interval.end_exclusive)
            for interval in intervals
        )
        == ((None, f"{DAY1} 09:33:00"),)
        for intervals in plan.data_time_intervals_by_table.values()
    )
    assert result.query_data_time_upper_bound == "09:33:00"
    assert result.consumer_order == ("formal_panel_win0930_0933",)


def test_intraday_build_labels_adds_target_interval_only_to_trade(
    tmp_path, monkeypatch
):
    result, _ = _run_multiwindow(
        tmp_path,
        monkeypatch,
        evaluation_ids=("intraday_open3m_vwap0944_0945_v1",),
        build_labels=True,
    )

    plan = _MultiWindowScheduler.calls[0][0]
    assert tuple(
        (value.start_inclusive, value.end_exclusive)
        for value in plan.data_time_intervals_by_table["trade"]
    ) == (
        (None, f"{DAY1} 09:33:00"),
        (f"{DAY1} 09:44:00", f"{DAY1} 09:45:00"),
    )
    assert all(
        tuple(
            (value.start_inclusive, value.end_exclusive)
            for value in plan.data_time_intervals_by_table[table]
        )
        == ((None, f"{DAY1} 09:33:00"),)
        for table in ("order", "cancel")
    )
    assert result.query_data_time_upper_bound == "09:45:00"


def test_multiwindow_failure_writes_no_all_complete_manifest(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="open3m_v1 finalizer failure"):
        _run_multiwindow(
            tmp_path,
            monkeypatch,
            fail_window="open3m_v1",
        )

    assert formal_panel_telemetry_path(
        tmp_path, DAY1, window_token="win_0930_1030"
    ).is_file()
    assert not list(
        (tmp_path / "formal_multiwindow").rglob("complete_*.json")
    )


def test_multiwindow_resume_checks_each_window_independently(tmp_path, monkeypatch):
    import algobench.formal_panel as panel_module

    completed_telemetry = formal_panel_telemetry_path(
        tmp_path, DAY1, window_token="win_0930_1030"
    )
    completed_telemetry.parent.mkdir(parents=True, exist_ok=True)
    completed_telemetry.write_text(
        json.dumps({"date": DAY1, "status": "success"}), encoding="utf-8"
    )
    monkeypatch.setattr(
        panel_module,
        "_completed_day_matches",
        lambda *_args, fingerprint, **_kwargs: (
            fingerprint["factor_window_id"] == "open1h_v1"
        ),
    )
    result, finalizer_calls = _run_multiwindow(
        tmp_path, monkeypatch, resume=True
    )

    assert result.window_runs["open1h_v1"].skipped_dates == (DAY1,)
    assert result.window_runs["open1h_v1"].processed_dates == ()
    assert result.window_runs["open3m_v1"].skipped_dates == ()
    assert result.window_runs["open3m_v1"].processed_dates == (DAY1,)
    assert [value[0] for value in finalizer_calls] == ["open3m_v1"]
    assert [value[0] for value in _RecordingWindowConsumer.calls] == [
        "open3m_v1"
    ]


def test_multiwindow_builds_both_label_families_without_extra_extraction(
    tmp_path, monkeypatch
):
    result, _ = _run_multiwindow(
        tmp_path,
        monkeypatch,
        build_labels=True,
    )

    assert len(_MultiWindowScheduler.calls) == 1
    assert len(_MultiWindowScheduler.calls[0]) == 1
    plan = _MultiWindowScheduler.calls[0][0]
    assert plan.data_time_upper_bound is None
    assert all(
        tuple(
            (value.start_inclusive, value.end_exclusive)
            for value in intervals
        )
        == ((None, f"{DAY1} 10:30:00"),)
        for intervals in plan.data_time_intervals_by_table.values()
    )
    assert result.consumer_order == (
        "formal_panel_win0930_1030",
        "formal_panel_win0930_0933",
        "formal_labels_d1_1030",
        "intraday_label_intraday_vwap_0944_0945_from_0933_v1",
    )
    assert _MultiWindowScheduler.registration_dependencies == [
        {
            "formal_panel_win0930_1030": (),
            "formal_panel_win0930_0933": (),
            "formal_labels_d1_1030": ("formal_panel_win0930_1030",),
            "intraday_label_intraday_vwap_0944_0945_from_0933_v1": (
                "formal_panel_win0930_0933",
            ),
        }
    ]
    assert set(result.label_runs) == {
        "formal9_d1_1030_v1",
        "intraday_vwap_0944_0945_from_0933_v1",
    }
    assert all(
        run.processed_dates == (DAY1,) for run in result.label_runs.values()
    )
    formal9 = pd.read_parquet(formal_label_shard_path(tmp_path, DAY1))
    intraday = pd.read_parquet(
        intraday_label_shard_path(
            tmp_path,
            "intraday_vwap_0944_0945_from_0933_v1",
            DAY1,
        )
    )
    assert formal9["vwap_source"].unique().tolist() == ["rqdata"]
    assert formal9["label_family_id"].unique().tolist() == [
        "formal9_d1_1030_v1"
    ]
    assert intraday.loc[
        0, "ret_intraday_vwap_0944_0945_from_d1_0933_last"
    ] == pytest.approx(0.25)
    assert not formal9.duplicated(["date", "code"]).any()
    assert not intraday.duplicated(["date", "code"]).any()
    specs = load_formal_evaluation_specs()
    for binding in specs.evaluations:
        label = specs.label_families[binding.label_family_id]
        shard = formal9 if binding.label_family_id == "formal9_d1_1030_v1" else intraday
        assert set(label.return_columns).issubset(shard.columns)
        other_returns = {
            column
            for other in specs.label_families.values()
            if other.family_id != label.family_id
            for column in other.return_columns
        }
        assert not other_returns.intersection(shard.columns)
    evidence_counts = {
        window_id: count
        for window_id, _day, _code, _raw_id, count in _RecordingWindowConsumer.calls
    }
    assert evidence_counts == {"open1h_v1": 5, "open3m_v1": 1}


def _run(
    tmp_path: Path,
    *,
    resume: bool,
    compute_workers: int | None = None,
    parser_threads_per_stream: int = 8,
    dates: tuple[str, ...] = (DAY1, DAY2),
    phase: str = "all",
    train_artifact_mode: str = "full",
    pair_scoring_mode: str = "store",
):
    return run_formal_panel(
        _FakeConfig(output_root=tmp_path),
        start=min(dates),
        end=max(dates),
        phase=phase,
        workers=2,
        compute_workers=compute_workers,
        parser_threads_per_stream=parser_threads_per_stream,
        resume=resume,
        output_root=tmp_path,
        dates=dates,
        universe_loader=_universe,
        scheduler_factory=_FakeScheduler,
        settings_factory=_settings_factory,
        engine=_FakeEngine(),
        train_artifact_mode=train_artifact_mode,
        pair_scoring_mode=pair_scoring_mode,
        derived_scratch_root=tmp_path / "derived-scratch",
    )


def test_universe_identity_handles_nullable_boolean_status_deterministically():
    nullable = pd.DataFrame(
        {
            "date": [DAY1, DAY1],
            "code": ["000001", "300001"],
            "exchange": ["XSHE", "XSHE"],
            "security_type": ["CS", "CS"],
            "board_type": ["MainBoard", "GEM"],
            "listed_date": ["1991-04-03", "2009-10-30"],
            "de_listed_date": ["", ""],
            "is_st": pd.Series([pd.NA, True], dtype="boolean"),
            "is_new_listing_60d": pd.Series([False, pd.NA], dtype="boolean"),
        }
    )
    object_backed = nullable.astype(object).where(nullable.notna(), None)

    nullable_identity = _universe_identity(nullable)
    object_identity = _universe_identity(object_backed)

    assert nullable_identity["fingerprint"] == object_identity["fingerprint"]
    assert len(str(nullable_identity["fingerprint"])) == 64
    assert nullable_identity["code_count"] == 2


@pytest.mark.parametrize("contract", ["complete", "missing_kind", "invalid_manifest", "different_fingerprint"])
def test_completed_day_uses_object_audit_manifest_and_preserves_resume_contracts(tmp_path, monkeypatch, contract):
    from copy import deepcopy
    import algobench.formal_panel as panel
    from algobench.artifact_io import ObjectPublication
    from algobench.formal_day_buckets import merge_day_fragments
    from algobench.formal_derived_fragments import write_raw_bank_audit_fragments

    _run(tmp_path, resume=False, dates=(DAY1,), phase="evaluation",
         train_artifact_mode="sufficient", pair_scoring_mode="stream")
    telemetry_path = formal_panel_telemetry_path(tmp_path, DAY1)
    telemetry = json.loads(telemetry_path.read_text())
    telemetry["raw_bank_audit_required"] = True
    telemetry_path.write_text(json.dumps(telemetry))
    fragments = tuple(fragment for code in telemetry["expected_codes"]
        for fragment in write_raw_bank_audit_fragments(
            tmp_path / "audit-hot", run_id="object-resume", date=DAY1, code=code,
            tables={}, metadata={"return_labels_read": False}))
    commit = merge_day_fragments(fragments, output_root=tmp_path,
        scratch_root=tmp_path / "audit-hot", date=DAY1,
        bucket_count=telemetry["derived_bucket_count"])
    published = json.loads(commit.manifest_path.read_text())
    if contract == "missing_kind":
        published["metadata"]["entries"].pop("raw_consensus_orders")
    elif contract == "invalid_manifest":
        published["commit_schema_version"] = "invalid"
    fingerprint = dict(telemetry)
    if contract == "different_fingerprint":
        fingerprint["fingerprint"] = "different"
    publisher = ObjectPublication(str(tmp_path), "company/bucket")

    def read_object(self, path):
        assert self is publisher and Path(path) == commit.manifest_path
        return deepcopy(published)

    original = Path.read_text

    def mounted_read(path, *args, **kwargs):
        if path == commit.manifest_path:
            raise PermissionError("mounted audit manifest is unavailable")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(ObjectPublication, "read_json", read_object)
    monkeypatch.setattr(Path, "read_text", mounted_read)
    paths = (formal_panel_shard_path(tmp_path, DAY1), telemetry_path,
             formal_l2_availability_path(tmp_path, DAY1),
             formal_l2_availability_manifest_path(tmp_path, DAY1))
    kwargs = dict(fingerprint=fingerprint, expected_codes=telemetry["expected_codes"],
                  formal_columns=telemetry["formal_columns"])
    assert not panel._completed_day_matches(*paths, **kwargs)
    assert bool(panel._completed_day_matches(*paths, **kwargs,
        object_publication=publisher)) == (contract == "complete")


def test_runner_uses_one_explicit_szse_plan_per_day_and_resumes_by_day(tmp_path):
    first = _run(tmp_path, resume=True)

    assert first.processed_dates == (DAY1, DAY2)
    assert first.skipped_dates == ()
    assert len(_FakeScheduler.calls) == 1
    plans = _FakeScheduler.calls[0]
    assert [(plan.date, plan.codes) for plan in plans] == [
        (DAY1, ("000001", "300001")),
        (DAY2, ("000001", "300001")),
    ]
    assert all(plan.tables == ("order", "trade", "cancel") for plan in plans)
    assert all(plan.table_parallelism == 3 for plan in plans)
    assert [plan.data_time_upper_bound for plan in plans] == [
        f"{DAY1} 10:30:00",
        f"{DAY2} 10:30:00",
    ]
    for day in (DAY1, DAY2):
        shard = formal_panel_shard_path(tmp_path, day)
        telemetry_path = formal_panel_telemetry_path(tmp_path, day)
        assert shard.exists() and telemetry_path.exists()
        panel = pd.read_parquet(shard)
        assert panel["code"].tolist() == ["000001", "300001"]
        assert list(column for column in panel if column in FORMAL_COLUMNS) == list(
            FORMAL_COLUMNS
        )
        telemetry = json.loads(telemetry_path.read_text(encoding="utf-8"))
        assert telemetry["phase"] == "all"
        assert telemetry["universe"]["version"] == "doris_l1_instruments_szse_cs_pit_v2"
        assert telemetry["universe"]["code_count"] == 2
        assert telemetry["formal_columns"] == list(FORMAL_COLUMNS)
        assert telemetry["l2_query_status"] == "success"
        assert telemetry["l2_queries_per_table"] == {
            "cancel": 1,
            "order": 1,
            "trade": 1,
        }
        assert telemetry["l2_query_count"] == 3
        assert telemetry["l2_data_time_upper_bound"] == f"{day} 10:30:00"
        assert telemetry["l2_table_parallelism"] == 3
        assert telemetry["l2_replay_count"] == 0
        assert telemetry["pair_candidate_rows"] == 24
        assert telemetry["pair_candidate_raw_pair_count"] == 64
        assert telemetry["pair_candidate_basic_rejected_count"] == 20
        assert telemetry["pair_candidate_overlap_checked_count"] == 36
        assert telemetry["pair_candidate_accepted_pair_count"] == 24
        assert telemetry["pair_candidate_batches"] == 4
        assert telemetry["pair_candidate_arrow_bytes"] == 2400
        assert telemetry["pair_candidate_max_stock_rows"] == 12
        assert telemetry["pair_candidate_max_stock_arrow_bytes"] == 1200
        assert telemetry["pair_candidate_max_output_batch_rows"] == 7
        assert telemetry["pair_candidate_batch_bound_respected"] is True
        assert telemetry["pair_candidate_schema_version"] == "pair_candidates_v5"
        assert telemetry["pair_candidate_persisted_column_count"] == 38
        assert telemetry["pair_candidate_derived_column_count"] == 6
        assert telemetry["pair_candidate_segment_rejected_count"] == 6
        assert telemetry["pair_candidate_missing_segment_rejected_count"] == 2
        assert len(telemetry["pair_candidate_top_20_heavy_stocks"]) == 2
        assert {
            "pair_writer_open",
            "pair_batch_encode",
            "pair_batch_write",
            "pair_writer_close",
            "pair_internal_finalize",
            "pair_external_finalize",
            "pair_stream_prepare",
            "pair_window_enumeration",
            "pair_overlap_lookup",
            "pair_arrow_encode",
            "pair_dispatch_total",
            "pair_dispatch_remainder",
            "pair_parquet_consume",
            "pair_summary_consume",
            "pair_calibration_derive",
            "pair_calibration_hash",
            "pair_calibration_reduce",
            "pair_score_derive",
            "pair_score_reduce",
            "pair_sink_finish",
            "pair_fingerprint",
            "shared_artifact_unattributed",
        } <= telemetry["stock_day_phase_timing_seconds"].keys()
        assert telemetry["pair_sink_telemetry"]["parquet"] == {
            "instance_count": 2,
            "consume_calls": 4,
            "consume_rows": 24,
            "consume_seconds": pytest.approx(0.02),
            "finish_seconds": pytest.approx(0.004),
            "retained_bytes": 256,
            "market_impact_index_retained_bytes": 0,
        }
        assert telemetry["parquet_sink_instance_count"] == 2
        assert telemetry["pair_execution_plan"] == {
            "create_parquet_sink": True,
            "create_calibration_sink": False,
            "create_reducer_sink": False,
            "persist_full_pairs": True,
            "require_exact_shadow_compare": False,
            "required_pair_schema_version": "pair_candidates_v5",
            "failure_reason": None,
        }
        assert {
            "day_preflight",
            "day_universe_prepare",
            "day_result_validation",
            "day_manifest_finalize",
            "day_cleanup",
        } <= telemetry["timing_seconds"].keys()
        assert all(
            float(telemetry["timing_seconds"][phase]) >= 0.0
            for phase in (
                "day_preflight",
                "day_universe_prepare",
                "day_result_validation",
                "day_manifest_finalize",
                "day_cleanup",
            )
        )
        worker_timing = telemetry["stock_day_phase_timing_seconds"][
            "worker_total"
        ]
        assert set(
            ("sum", "mean", "p50", "p90", "p95", "max")
        ).issubset(worker_timing)
        assert [
            row["code"] for row in worker_timing["top_slow_stocks"]
        ] == ["000001", "300001"]
        assert [
            row["code"] for row in telemetry["stock_day_phase_rows"]
        ] == ["000001", "300001"]
        assert all(
            {
                "worker_total",
                "raw_pair_count",
                "accepted_pair_count",
            }.issubset(row)
            for row in telemetry["stock_day_phase_rows"]
        )
        availability = pd.read_parquet(formal_l2_availability_path(tmp_path, day))
        assert availability["code"].tolist() == ["000001", "300001"]
        availability_manifest = json.loads(
            formal_l2_availability_manifest_path(tmp_path, day).read_text(
                encoding="utf-8"
            )
        )
        assert availability_manifest["provider"] == "Apache Doris"
        assert (
            availability_manifest["schema_version"]
            == "formal_l2_availability_v1"
        )
        assert (
            availability_manifest["source_gateway"]
            == "lv2_snapshot_workspace/src/snapshot/io.py"
        )
        assert availability_manifest["date"] == day
        assert (
            availability_manifest["code_scope"]
            == "explicit formal L1 eligible universe"
        )
        assert availability_manifest["candidate_code_count"] == 2
        assert availability_manifest["available_code_count"] == 2
        assert len(availability_manifest["candidate_codes_hash"]) == 64
        assert len(availability_manifest["available_codes_hash"]) == 64
        assert availability_manifest["parquet_sha256"] == hashlib.sha256(
            formal_l2_availability_path(tmp_path, day).read_bytes()
        ).hexdigest()
        assert availability_manifest["l2_replay_count"] == 0
        assert availability_manifest["l2_queries_per_table"] == {
            "cancel": 1,
            "order": 1,
            "trade": 1,
        }
        assert not list(
            formal_l2_availability_path(tmp_path, day).parent.glob("*.tmp")
        )

    _FakeScheduler.calls = []
    second = _run(tmp_path, resume=True)

    assert second.processed_dates == ()
    assert second.skipped_dates == (DAY1, DAY2)
    assert _FakeScheduler.calls == []


def test_evaluation_runner_does_not_commit_empty_training_day_bucket(
    tmp_path,
) -> None:
    result = _run(
        tmp_path,
        resume=False,
        dates=(DAY1,),
        phase="evaluation",
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
    )

    assert result.processed_dates == (DAY1,)
    telemetry = json.loads(
        formal_panel_telemetry_path(tmp_path, DAY1).read_text(encoding="utf-8")
    )
    assert telemetry["derived_day_bucket_manifest"] is None
    assert telemetry["derived_day_bucket_component_count"] == 0
    assert telemetry["derived_day_bucket_row_count"] == 0
    assert telemetry["derived_scratch_peak_files"] == 0
    assert telemetry["derived_scratch_peak_bytes"] == 0
    assert not (tmp_path / "derived_day_buckets").exists()


@pytest.mark.parametrize(
    ("compute_workers", "parser_threads_per_stream"),
    [(2, 8), (None, 5)],
)
def test_runner_forwards_compute_and_parser_workers(
    tmp_path, compute_workers, parser_threads_per_stream
):
    _run(
        tmp_path,
        resume=False,
        compute_workers=compute_workers,
        parser_threads_per_stream=parser_threads_per_stream,
    )

    assert SETTINGS_CALLS == [
            {
                "extract_workers": 2,
                "compute_workers": compute_workers,
                "compute_queue_depth": None,
                "parser_threads_per_stream": parser_threads_per_stream,
                "materialized_day_limit": 2,
                "worker_internal_threads": 1,
            }
        ]


def test_runner_refuses_to_write_a_shard_missing_a_yaml_engine_column(tmp_path):
    _FakeScheduler.drop_column = FORMAL_COLUMNS[1]

    with pytest.raises(ValueError, match="formal column contract"):
        _run(tmp_path, resume=False)

    assert not formal_panel_shard_path(tmp_path, DAY1).exists()


def test_no_l2_rows_produce_schema_complete_no_evidence_not_zero(
    tmp_path, monkeypatch
):
    _FakeScheduler.no_data_codes = {"300001"}
    monkeypatch.setattr(
        "algobench.formal_panel.write_pair_candidates", lambda *_args, **_kwargs: None
    )

    result = _run(tmp_path, resume=False, dates=(DAY1,))

    assert result.failed_dates == ()
    panel = pd.read_parquet(formal_panel_shard_path(tmp_path, DAY1))
    empty_row = panel.loc[panel["code"].eq("300001")].iloc[0]
    assert pd.isna(empty_row[FORMAL_COLUMNS[0]])
    assert pd.isna(empty_row[FORMAL_COLUMNS[1]])
    availability = pd.read_parquet(
        formal_l2_availability_path(tmp_path, DAY1)
    )
    assert availability["code"].tolist() == ["000001"]
    telemetry = json.loads(
        formal_panel_telemetry_path(tmp_path, DAY1).read_text(encoding="utf-8")
    )
    assert telemetry["available_codes"] == ["000001"]
    assert telemetry["no_evidence_codes"] == ["300001"]


def test_failed_daily_l2_query_writes_no_success_artifacts(tmp_path):
    _FakeScheduler.failed_dates = {DAY1}

    result = _run(tmp_path, resume=False, dates=(DAY1,))

    assert result.processed_dates == ()
    assert result.failed_dates == (DAY1,)
    assert not formal_panel_shard_path(tmp_path, DAY1).exists()
    assert not formal_panel_telemetry_path(tmp_path, DAY1).exists()
    assert not formal_l2_availability_path(tmp_path, DAY1).exists()
    assert not formal_l2_availability_manifest_path(tmp_path, DAY1).exists()


def test_incomplete_daily_query_telemetry_fails_closed(tmp_path):
    _FakeScheduler.omitted_telemetry_tables = {"cancel"}

    with pytest.raises(
        ValueError,
        match="one aggregate query receipt per table",
    ):
        _run(tmp_path, resume=False, dates=(DAY1,))

    assert not formal_panel_shard_path(tmp_path, DAY1).exists()
    assert not formal_panel_telemetry_path(tmp_path, DAY1).exists()
    assert not formal_l2_availability_path(tmp_path, DAY1).exists()
    assert not formal_l2_availability_manifest_path(tmp_path, DAY1).exists()


def test_day_finalizer_failure_commits_prior_day_only_and_resume_recomputes(
    tmp_path, monkeypatch
):
    import algobench.formal_panel as panel_module

    original = panel_module._finalize_formal_day

    def fail_second_day(**kwargs):
        if str(kwargs["date_record"].date) == DAY2:
            raise RuntimeError("synthetic day finalizer failure")
        return original(**kwargs)

    monkeypatch.setattr(
        panel_module, "_finalize_formal_day", fail_second_day
    )
    days = (DAY1, DAY2, "2024-01-04")
    with pytest.raises(RuntimeError, match="synthetic day finalizer failure"):
        _run(tmp_path, resume=True, dates=days)

    assert formal_panel_shard_path(tmp_path, DAY1).is_file()
    assert not formal_panel_shard_path(tmp_path, DAY2).exists()
    assert not formal_panel_shard_path(tmp_path, "2024-01-04").exists()

    monkeypatch.setattr(panel_module, "_finalize_formal_day", original)
    resumed = _run(tmp_path, resume=True, dates=days)
    assert resumed.skipped_dates == (DAY1,)
    assert resumed.processed_dates == (DAY2, "2024-01-04")


def test_resume_recomputes_when_availability_telemetry_is_tampered(tmp_path):
    first = _run(tmp_path, resume=True, dates=(DAY1,))
    assert first.processed_dates == (DAY1,)
    manifest_path = formal_l2_availability_manifest_path(tmp_path, DAY1)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["available_codes_hash"] = "tampered"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    _FakeScheduler.calls = []

    second = _run(tmp_path, resume=True, dates=(DAY1,))

    assert second.processed_dates == (DAY1,)
    assert second.skipped_dates == ()
    assert len(_FakeScheduler.calls) == 1


def test_resume_recomputes_when_commit_contract_has_no_valid_manifests(tmp_path):
    _run(tmp_path, resume=True, dates=(DAY1,))
    telemetry_path = formal_panel_telemetry_path(tmp_path, DAY1)
    telemetry = json.loads(telemetry_path.read_text(encoding="utf-8"))
    telemetry["artifact_commit_schema"] = "formal_artifact_commit_v1"
    telemetry_path.write_text(json.dumps(telemetry), encoding="utf-8")
    _FakeScheduler.calls = []

    result = _run(tmp_path, resume=True, dates=(DAY1,))

    assert result.processed_dates == (DAY1,)
    assert result.skipped_dates == ()
    assert len(_FakeScheduler.calls) == 1


def test_success_outputs_only_derived_data_and_no_raw_l2_rows(tmp_path):
    _run(tmp_path, resume=False, dates=(DAY1,))

    files = [
        path.relative_to(tmp_path).as_posix()
        for path in tmp_path.rglob("*")
        if path.is_file()
    ]
    assert not any(
        token in path.lower()
        for path in files
        for token in ("/raw/", "orders.parquet", "trades.parquet", "cancels.parquet")
    )
    availability = pd.read_parquet(
        formal_l2_availability_path(tmp_path, DAY1)
    )
    assert list(availability.columns) == [
        "code",
        "date",
        "provider",
        "schema_version",
    ]


def test_runner_defaults_to_formal_l1_loaders_without_availability(
    tmp_path, monkeypatch
):
    day = "2020-01-02"
    called = {"dates": 0, "universe": 0}

    def fake_dates(_cfg, *, start_date, end_date):
        called["dates"] += 1
        assert start_date == end_date == day
        return (day,)

    def fake_universe(_cfg, dates):
        called["universe"] += 1
        return _universe(_cfg, dates)

    monkeypatch.setattr(
        "algobench.formal_reference.load_formal_dates", fake_dates
    )
    monkeypatch.setattr(
        "algobench.formal_reference.load_formal_universe", fake_universe
    )

    result = run_formal_panel(
        _FakeConfig(output_root=tmp_path),
        start=day,
        end=day,
        phase="all",
        workers=1,
        compute_workers=2,
        resume=False,
        output_root=tmp_path,
        scheduler_factory=_FakeScheduler,
        settings_factory=_settings_factory,
        engine=_FakeEngine(),
        derived_scratch_root=tmp_path / "derived-scratch",
    )

    assert result.processed_dates == (day,)
    assert called == {"dates": 1, "universe": 1}


@pytest.mark.parametrize("bad", [["600000"], ["000001", "688001"], ["200001"]])
def test_szse_prefix_assertion_rejects_non_a_share_or_sse_codes(bad):
    with pytest.raises(ValueError, match="SZSE"):
        assert_szse_codes(bad, label="test universe")


def test_post_extraction_assertion_rejects_sse_rows_even_for_szse_task():
    frame = pd.DataFrame({"code": ["000001", "600000"], "seq": [1, 2]})

    with pytest.raises(ValueError, match="post-extraction"):
        assert_szse_extracted_frame(frame, expected_code="000001", table="trade")


def test_post_extraction_assertion_accepts_empty_and_exact_szse_rows():
    assert_szse_extracted_frame(
        pd.DataFrame(columns=["code"]), expected_code="000001", table="cancel"
    )
    assert_szse_extracted_frame(
        pd.DataFrame({"code": ["300001", "300001"]}),
        expected_code="300001",
        table="order",
    )


@pytest.mark.parametrize('mode', ['single', 'windows'])
def test_completed_run_releases_phase_state_before_cyclic_gc(tmp_path, monkeypatch, mode):
    import gc
    import weakref
    from algobench.formal import panel
    cls = panel._PanelExecution if mode == 'single' else panel._WindowExecution
    instances = []
    original = cls.run
    def observe(execution):
        instances.append(weakref.ref(execution))
        return original(execution)
    monkeypatch.setattr(cls, 'run', observe)
    enabled = gc.isenabled()
    gc.disable()
    try:
        if mode == 'single':
            result = _run(tmp_path, resume=False)
            assert result.processed_dates
        else:
            result, _ = _run_multiwindow(tmp_path, monkeypatch)
            assert result.complete_manifest_path.is_file()
        assert instances and all(reference() is None for reference in instances)
    finally:
        if enabled:
            gc.enable()
