from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_artifact_commit import (
    COMMIT_SCHEMA_VERSION,
    close_artifact_component,
)
from algobench.formal_panel import (
    FORMAL_PANEL_CONSUMER_NAME,
    FormalPanelConsumer,
    _day_fingerprint,
    _universe_identity,
    assert_szse_codes,
    assert_szse_extracted_frame,
    run_formal_panel,
)
from algobench.paths import (
    formal_day_artifact_manifest_path,
    formal_l2_availability_manifest_path,
    formal_l2_availability_path,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
)


DAY1 = "2024-01-02"
DAY2 = "2024-01-03"
FORMAL_COLUMNS = ("formal_a__score_v1__count", "formal_a__score_v1__qty")
SETTINGS_CALLS: list[dict[str, object]] = []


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
    approved = _day_fingerprint(
        date=DAY1,
        phase="train",
        expected_codes=("000001",),
        universe_identity=identity,
        engine=_FakeEngine(),
        formal_columns=FORMAL_COLUMNS,
        train_artifact_mode="sufficient",
        train_artifact_approval_id="gate-c-20260721-owner",
        pair_scoring_mode="stream",
    )

    assert full["fingerprint"] != shadow["fingerprint"]
    assert full["train_artifact_config_hash"] != shadow["train_artifact_config_hash"]
    assert full["train_artifact_approval_status"] == "safe_default_full"
    assert full["pair_scoring_mode"] == "store"
    assert shadow["pair_scoring_mode"] == "shadow"
    assert shadow["train_artifact_approval_status"] == (
        "explicit_nondefault_pending_default_approval"
    )
    assert approved["train_artifact_approval_status"] == (
        "explicit_nondefault_approved"
    )
    assert approved["train_artifact_approval_id"] == "gate-c-20260721-owner"
    assert approved["train_artifact_config_hash"] != shadow[
        "train_artifact_config_hash"
    ]


def test_worker_failure_injection_is_explicit_and_prepublication(tmp_path: Path):
    consumer = FormalPanelConsumer(
        cfg=_FakeConfig(output_root=tmp_path),
        output_root=tmp_path,
        inject_worker_failure_code="000001",
    )

    with pytest.raises(RuntimeError, match="intentional worker failure injection"):
        consumer(SimpleNamespace(code="000001", date=DAY1))

    assert not any(tmp_path.rglob("manifest.json"))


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
            pair_summary=SimpleNamespace(
                logical_fingerprint=f"empty:pair_candidates:{code}"
            ),
            pair_sink_results=(),
            pair_reduction_result=None,
            placebo_sufficient=SimpleNamespace(),
        )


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

    def register(self, name, consumer):
        self.consumers.append((name, consumer))

    def run(self, plans, *, manifest_path=None):
        from snapshot.query_plan import QueryTelemetry

        type(self).calls.append(tuple(plans))
        formal_consumer = dict(self.consumers)[FORMAL_PANEL_CONSUMER_NAME]
        generations = {
            generation.date: generation
            for generation in formal_consumer.day_artifact_generations
        }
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
                    )
                )
            dates.append(
                SimpleNamespace(
                    date=plan.date,
                    status="done",
                    code_count=len(plan.codes or ()),
                    elapsed_seconds=1.25,
                    error="",
                )
            )
            for code in plan.codes or ():
                if code in type(self).no_data_codes:
                    generation = generations[plan.date]
                    pending = []
                    for artifact, path in (
                        ("pair_candidates", generation.pair_path(code)),
                        ("placebo_anchors", generation.placebo_anchor_path(code)),
                        ("placebo_orders", generation.placebo_order_path(code)),
                    ):
                        is_scratch = artifact != "pair_candidates"
                        if is_scratch:
                            pd.DataFrame(
                                {
                                    "date": pd.Series(dtype="string"),
                                    "code": pd.Series(dtype="string"),
                                    "value": pd.Series(dtype="int64"),
                                }
                            ).to_parquet(path, index=False)
                        else:
                            path.write_bytes(f"{artifact}:{code}".encode("ascii"))
                        receipt = close_artifact_component(
                            path,
                            name=artifact,
                            relative_path=path.relative_to(
                                generation.scratch_root
                                if is_scratch
                                else generation.generation_root
                            ).as_posix(),
                            row_count=0,
                            logical_fingerprint=f"empty:{artifact}:{code}",
                            schema_version="test_component_v1",
                            footer_validator=lambda source: None,
                        )
                        pending.append(
                            generation.pending(
                                artifact=artifact,
                                code=code,
                                receipt=receipt,
                                is_scratch=is_scratch,
                            )
                        )
                    tasks.append(
                        SimpleNamespace(
                            consumer=FORMAL_PANEL_CONSUMER_NAME,
                            date=plan.date,
                            code=code,
                            status="skipped_no_data",
                            input_rows=0,
                            elapsed_seconds=0.0,
                            error="no rows for the explicit stock-day scope",
                            pending_artifacts=tuple(pending),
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
                generation = generations[plan.date]
                pending = []
                for artifact, path in (
                    ("pair_candidates", generation.pair_path(code)),
                    ("placebo_anchors", generation.placebo_anchor_path(code)),
                    ("placebo_orders", generation.placebo_order_path(code)),
                ):
                    is_scratch = artifact != "pair_candidates"
                    if is_scratch:
                        pd.DataFrame(
                            {"date": [plan.date], "code": [code], "value": [1]}
                        ).to_parquet(path, index=False)
                    else:
                        path.write_bytes(f"{artifact}:{code}".encode("ascii"))
                    receipt = close_artifact_component(
                        path,
                        name=artifact,
                        relative_path=path.relative_to(
                            generation.scratch_root
                            if is_scratch
                            else generation.generation_root
                        ).as_posix(),
                        row_count=1,
                        logical_fingerprint=f"fp:{artifact}:{code}",
                        schema_version="test_component_v1",
                        footer_validator=lambda source: None,
                    )
                    pending.append(
                        generation.pending(
                            artifact=artifact,
                            code=code,
                            receipt=receipt,
                            is_scratch=is_scratch,
                        )
                    )
                tasks.append(
                    SimpleNamespace(
                        consumer=FORMAL_PANEL_CONSUMER_NAME,
                        date=plan.date,
                        code=code,
                        status="done",
                        input_rows=30,
                        elapsed_seconds=0.2,
                        error="",
                        pending_artifacts=tuple(pending),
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
                            "pair_candidate_schema_version": "pair_candidates_v2",
                            "pair_candidate_persisted_column_count": 15,
                            "pair_candidate_derived_column_count": 6,
                            "pair_candidate_segment_rejected_count": 3,
                            "pair_candidate_missing_segment_rejected_count": 1,
                            "pair_candidate_replace_first_live_count": 2,
                            "pair_candidate_replace_first_traded_count": 1,
                            "pair_candidate_batch_row_bound": 10,
                            "pair_candidate_fingerprint": (
                                f"fp:pair_candidates:{code}"
                            ),
                            "p1_artifact_equivalence_pass": True,
                            "artifact_commit_schema": COMMIT_SCHEMA_VERSION,
                            "pending_artifacts": tuple(pending),
                        },
                    )
                )
        return SimpleNamespace(
            settings=self.settings,
            dates=tuple(dates),
            tasks=tuple(tasks),
        )


@pytest.fixture(autouse=True)
def _reset_scheduler():
    _FakeScheduler.calls = []
    _FakeScheduler.drop_column = ""
    _FakeScheduler.failed_dates = set()
    _FakeScheduler.no_data_codes = set()
    _FakeScheduler.omitted_telemetry_tables = set()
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


def _run(
    tmp_path: Path,
    *,
    resume: bool,
    compute_workers: int | None = None,
    parser_threads_per_stream: int = 8,
    dates: tuple[str, ...] = (DAY1, DAY2),
):
    return run_formal_panel(
        _FakeConfig(output_root=tmp_path),
        start=min(dates),
        end=max(dates),
        phase="all",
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
        day_artifact_manifest = json.loads(
            formal_day_artifact_manifest_path(tmp_path, day).read_text(
                encoding="utf-8"
            )
        )
        assert day_artifact_manifest["metadata"]["date"] == day
        assert day_artifact_manifest["metadata"]["expected_code_count"] == 2
        assert len(day_artifact_manifest["components"]) == 6
        assert day_artifact_manifest["metadata"]["contains_raw_l2_rows"] is False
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
        assert telemetry["pair_candidate_schema_version"] == "pair_candidates_v2"
        assert telemetry["pair_candidate_persisted_column_count"] == 15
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
            "placebo_anchor_encode",
            "placebo_anchor_write",
            "placebo_order_encode",
            "placebo_order_write",
            "placebo_manifest_write",
            "placebo_data_finalize",
            "pair_replacement_id_collect",
            "pair_commit_component_stat_seconds",
            "pair_commit_manifest_publish_seconds",
            "pair_commit_resolve_after_commit_seconds",
            "pair_commit_footer_validation_seconds",
            "placebo_identity_build",
            "placebo_generation_prepare",
            "placebo_post_write_cleanup",
            "placebo_manifest_commit_component_stat_seconds",
            "placebo_manifest_commit_manifest_publish_seconds",
            "pair_external_finalize_residual_ratio",
            "placebo_manifest_write_residual_ratio",
            "placebo_write_residual_ratio",
        } <= telemetry["stock_day_phase_timing_seconds"].keys()
        assert telemetry["exclusive_phase_residual_top_20"] == []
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
                "compute_queue_depth": 32,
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
    monkeypatch.setattr(
        "algobench.formal_panel.write_placebo_sufficient",
        lambda *_args, **_kwargs: (),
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

    result = _run(tmp_path, resume=False, dates=(DAY1,))

    assert result.failed_dates == (DAY1,)
    assert not formal_panel_shard_path(tmp_path, DAY1).exists()
    assert not formal_panel_telemetry_path(tmp_path, DAY1).exists()
    assert not formal_l2_availability_path(tmp_path, DAY1).exists()
    assert not formal_l2_availability_manifest_path(tmp_path, DAY1).exists()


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
