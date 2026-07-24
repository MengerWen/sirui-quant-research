from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import nbformat
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest
import yaml

from algobench.event_windows import split_event_windows
from algobench.formal_aggregation import CoverageThresholds
from algobench.formal_calibration_sufficient import CalibrationSufficientSink
from algobench.formal_calibration_sufficient import calibration_sufficient_from_store
from algobench.formal_engine import (
    EngineConfig,
    FormalFactorEngine,
    PreregisterCatalog,
    build_shared_artifacts,
)
from algobench.formal_labels import (
    FORMAL_PRICE_COLUMNS,
    FORMAL_RETURN_COLUMNS,
    PriceBatch,
    assemble_formal9_labels,
    extract_d1_1030_close_raw,
)
from algobench.formal_pairing import pair_candidate_fingerprint, write_pair_candidates
from algobench.formal_pair_stream import ReducedPairCandidateSource
from algobench.formal_panel import (
    FORMAL_PANEL_CONSUMER_NAME,
    _pair_candidate_telemetry,
    run_formal_panel,
)
from algobench.formal_placebo import write_placebo_sufficient
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_scorers import build_formal_scorer_registry
from algobench.idio_decomposition import (
    EVENT_COLUMNS,
    IDIO_PROCESSOR_ID,
    IdioDecompositionConfig,
    decompose_idiosyncratic_events,
    run_idio_decomposition_date,
)
from algobench.intraday_labels import (
    assemble_intraday_labels,
    build_intraday_price_primitives,
)
from algobench.paths import (
    formal_label_shard_path,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
    formal_pair_candidate_path,
    formal_placebo_sufficient_root,
    formal_stage2_root,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
PREREGISTER_PATH = REPO_ROOT / "PLAN" / "factor_preregister.yaml"
Q2_PREREGISTER_PATH = (
    REPO_ROOT / "PLAN" / "factor_preregister_2026q2_logic.yaml"
)
NOTEBOOK_SCRIPT = REPO_ROOT / "scripts" / "build_formal_notebooks.py"
DAYS = ("2024-01-02", "2024-01-03")
CODES = ("000001", "300001")
OPEN1H_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "formal_open1h_equivalence_fixture_v1.json"
)


def _event(
    day: str,
    code: str,
    seq: int,
    wall_time: str,
    etype: str,
    *,
    order_id: int = 0,
    bid_id: int = 0,
    ask_id: int = 0,
    qty: int = 0,
    price_tick: int = 0,
    side: str = "",
    ord_type: str = "",
) -> dict[str, object]:
    return {
        "channel_no": 2014 if code == "000001" else 2015,
        "seq": seq,
        "ts": pd.Timestamp(f"{day} {wall_time}"),
        "etype": etype,
        "code": code,
        "side": side,
        "price_tick": price_tick,
        "qty": qty,
        "order_id": order_id,
        "bid_id": bid_id,
        "ask_id": ask_id,
        "ord_type": ord_type,
    }


def _synthetic_events(day: str, code: str) -> pd.DataFrame:
    """One dense stock-day with every assembly mechanism, not a research sample."""

    e = lambda seq, time, kind, **kw: _event(day, code, seq, time, kind, **kw)
    rows = [
        # Context reconstructs the opening book and is never scoring evidence.
        e(1, "09:29:59.900", "order", order_id=900, qty=1000, price_tick=100, side="B", ord_type="L"),
        e(2, "09:29:59.910", "order", order_id=901, qty=600, price_tick=99, side="B", ord_type="L"),
        e(3, "09:29:59.920", "order", order_id=902, qty=500, price_tick=101, side="S", ord_type="L"),
        e(4, "09:29:59.930", "order", order_id=903, qty=500, price_tick=102, side="S", ord_type="L"),
        # Exact 09:30 boundary; cancel_first repost and a replace_first case.
        e(10, "09:30:00.000", "order", order_id=10, qty=200, price_tick=99, side="B", ord_type="L"),
        e(11, "09:30:00.100", "cancel", order_id=10, qty=200),
        e(12, "09:30:00.200", "order", order_id=11, qty=200, price_tick=100, side="B", ord_type="L"),
        e(13, "09:30:01.000", "order", order_id=20, qty=180, price_tick=103, side="S", ord_type="L"),
        e(14, "09:30:01.100", "order", order_id=21, qty=180, price_tick=102, side="S", ord_type="L"),
        e(15, "09:30:01.200", "cancel", order_id=20, qty=180),
        # Multi-step chain, plus split and merge quantity-conservation patterns.
        e(20, "09:31:00.000", "order", order_id=30, qty=300, price_tick=98, side="B", ord_type="L"),
        e(21, "09:31:00.100", "cancel", order_id=30, qty=300),
        e(22, "09:31:00.200", "order", order_id=31, qty=300, price_tick=99, side="B", ord_type="L"),
        e(23, "09:31:00.300", "cancel", order_id=31, qty=300),
        e(24, "09:31:00.400", "order", order_id=32, qty=300, price_tick=100, side="B", ord_type="L"),
        e(30, "09:32:00.000", "order", order_id=40, qty=300, price_tick=104, side="S", ord_type="L"),
        e(31, "09:32:00.100", "cancel", order_id=40, qty=300),
        e(32, "09:32:00.200", "order", order_id=41, qty=100, price_tick=103, side="S", ord_type="L"),
        e(33, "09:32:00.210", "order", order_id=42, qty=200, price_tick=103, side="S", ord_type="L"),
        e(34, "09:33:00.000", "order", order_id=43, qty=100, price_tick=97, side="B", ord_type="L"),
        e(35, "09:33:00.010", "order", order_id=44, qty=200, price_tick=97, side="B", ord_type="L"),
        e(36, "09:33:00.100", "cancel", order_id=43, qty=100),
        e(37, "09:33:00.110", "cancel", order_id=44, qty=200),
        e(38, "09:33:00.200", "order", order_id=45, qty=300, price_tick=98, side="B", ord_type="L"),
        # Active sweep over two price levels; partial fill followed by cancel.
        e(40, "09:34:00.000", "order", order_id=50, qty=300, price_tick=0, side="B", ord_type="M"),
        e(41, "09:34:00.010", "trade", bid_id=50, ask_id=902, qty=150, price_tick=101),
        e(42, "09:34:00.020", "trade", bid_id=50, ask_id=903, qty=150, price_tick=102),
        e(43, "09:35:00.000", "order", order_id=60, qty=200, price_tick=100, side="B", ord_type="L"),
        e(44, "09:35:00.010", "order", order_id=61, qty=100, price_tick=100, side="S", ord_type="L"),
        e(45, "09:35:00.020", "trade", bid_id=60, ask_id=61, qty=100, price_tick=100),
        e(46, "09:35:00.030", "cancel", order_id=60, qty=100),
        # Queue-position improvement/degradation and iceberg-like replenishment.
        e(50, "09:36:00.000", "order", order_id=70, qty=100, price_tick=99, side="B", ord_type="L"),
        e(51, "09:36:00.010", "order", order_id=71, qty=100, price_tick=99, side="B", ord_type="L"),
        e(52, "09:36:00.020", "cancel", order_id=70, qty=100),
        e(53, "09:36:00.030", "order", order_id=72, qty=100, price_tick=99, side="B", ord_type="L"),
        e(60, "09:37:00.000", "order", order_id=80, qty=100, price_tick=103, side="S", ord_type="L"),
        e(61, "09:37:00.010", "order", order_id=81, qty=100, price_tick=0, side="B", ord_type="M"),
        e(62, "09:37:00.020", "trade", bid_id=81, ask_id=80, qty=100, price_tick=103),
        e(63, "09:37:00.030", "order", order_id=82, qty=100, price_tick=103, side="S", ord_type="L"),
        e(64, "09:37:00.040", "order", order_id=83, qty=100, price_tick=0, side="B", ord_type="M"),
        e(65, "09:37:00.050", "trade", bid_id=83, ask_id=82, qty=100, price_tick=103),
        e(66, "09:37:00.060", "order", order_id=84, qty=100, price_tick=103, side="S", ord_type="L"),
        # Periodic ctrl slices and impact responses: aligned, absent, contradictory.
        e(70, "09:40:00.000", "order", order_id=90, qty=120, price_tick=100, side="B", ord_type="L"),
        e(71, "09:50:00.000", "order", order_id=91, qty=120, price_tick=100, side="B", ord_type="L"),
        e(72, "10:00:00.000", "order", order_id=92, qty=120, price_tick=100, side="B", ord_type="L"),
        e(73, "10:10:00.000", "order", order_id=93, qty=120, price_tick=100, side="B", ord_type="L"),
        e(74, "10:20:00.000", "order", order_id=94, qty=120, price_tick=100, side="B", ord_type="L"),
        e(75, "10:20:00.100", "order", order_id=95, qty=120, price_tick=104, side="S", ord_type="L"),
        # Two-sided quote maintenance positive and one-sided/locked negative boundary.
        e(80, "10:25:00.000", "cancel", order_id=94, qty=120),
        e(81, "10:25:00.010", "cancel", order_id=95, qty=120),
        e(82, "10:25:00.020", "order", order_id=96, qty=120, price_tick=101, side="B", ord_type="L"),
        e(83, "10:25:00.030", "order", order_id=97, qty=120, price_tick=103, side="S", ord_type="L"),
        e(84, "10:26:00.000", "order", order_id=98, qty=120, price_tick=103, side="B", ord_type="L"),
        e(85, "10:26:00.010", "order", order_id=99, qty=120, price_tick=103, side="S", ord_type="L"),
        # H_k right censoring and exact/future 10:30 boundary.
        e(90, "10:29:59.999", "order", order_id=110, qty=400, price_tick=98, side="B", ord_type="L"),
        e(100, "10:30:00.000", "cancel", order_id=110, qty=400),
        e(101, "10:31:00.000", "order", order_id=999, qty=999999, price_tick=120, side="B", ord_type="L"),
    ]
    return pd.DataFrame(rows)


def _calibrated_document() -> dict[str, object]:
    document = deepcopy(yaml.safe_load(PREREGISTER_PATH.read_text(encoding="utf-8")))
    for values in document["parameter_sets"].values():
        for key, value in list(values.items()):
            if value == "pending_calibration":
                values[key] = 1.0
        values.update(
            {
                "theta_wall_seconds": 1.0,
                "theta_events": 10.0,
                "p": 1.0,
                "theta_bbo_ticks": 1.0,
                "theta_marketability_ticks": 1.0,
                "c_depth_consumption": 1.0,
                "c_quantity_reduction": 1.0,
                "c_level_span": 1.0,
            }
        )
    return document


@dataclass(frozen=True)
class _Config:
    output_root: Path


class _SyntheticScheduler:
    engine: FormalFactorEngine
    events: dict[tuple[str, str], pd.DataFrame]
    output_root: Path

    def __init__(self, settings, **kwargs):
        self.settings = settings
        self.telemetry_sink = kwargs["telemetry_sink"]
        self.consumer_name = FORMAL_PANEL_CONSUMER_NAME

    def register(self, name, _consumer, **_kwargs):
        self.consumer_name = str(name)

    def run(self, plans, *, manifest_path=None, on_day_complete=None):
        tasks = []
        dates = []
        for plan in plans:
            from snapshot.query_plan import QueryTelemetry

            date_record = SimpleNamespace(
                date=plan.date,
                status="done",
                code_count=len(plan.codes),
                elapsed_seconds=0.01,
                compute_seconds=0.01,
                max_compute_tasks_in_flight_observed=len(plan.codes),
                max_busy_workers_observed=len(plan.codes),
            )
            dates.append(date_record)
            day_tasks = []
            day_rows = sum(
                len(type(self).events[(plan.date, code)]) for code in plan.codes
            )
            for table, code_count, rows in (
                ("order", len(plan.codes), day_rows),
                ("trade", 0, 0),
                ("cancel", 0, 0),
            ):
                self.telemetry_sink(
                    QueryTelemetry(
                        date=plan.date,
                        table=table,
                        code_count=code_count,
                        rows=rows,
                        bytes_read=0,
                        first_row_seconds=0.0,
                        elapsed_seconds=0.0,
                        peak_rss_bytes=0,
                        data_time_upper_bound=plan.data_time_upper_bound,
                        table_parallelism=plan.table_parallelism,
                    )
                )
            for code in plan.codes:
                events = type(self).events[(plan.date, code)]
                result = type(self).engine.run_stock_day(events, code=code, date=plan.date)
                window_token = type(self).engine.config.window_spec.output_token
                pair_path = formal_pair_candidate_path(
                    type(self).output_root,
                    code,
                    plan.date,
                    window_token=window_token,
                )
                write_pair_candidates(result.pair_candidates, pair_path)
                placebo_paths = write_placebo_sufficient(
                    result.placebo_sufficient,
                    formal_placebo_sufficient_root(
                        type(self).output_root,
                        code,
                        plan.date,
                        window_token=window_token,
                    ),
                    artifact_metadata={
                        "factor_window_id": type(self).engine.config.window_spec.window_id,
                        "factor_window_token": window_token,
                        "factor_window_spec_hash": type(self).engine.config.window_spec.spec_hash,
                    },
                )
                day_tasks.append(
                    SimpleNamespace(
                        consumer=self.consumer_name,
                        date=plan.date,
                        code=code,
                        status="done",
                        input_rows=len(events),
                        elapsed_seconds=0.01,
                        error="",
                        payload={
                            "row": result.row,
                            "factor_telemetry": tuple(asdict(item) for item in result.telemetry),
                            "table_rows": {
                                "order": len(events),
                                "trade": 0,
                                "cancel": 0,
                            },
                            "event_seconds": 0.001,
                            "factor_seconds": 0.009,
                            **_pair_candidate_telemetry(result.pair_candidates),
                            "artifact_paths": (str(pair_path), *(str(path) for path in placebo_paths)),
                        },
                    )
                )
            if on_day_complete is not None:
                on_day_complete(date_record, tuple(day_tasks))
                for task in day_tasks:
                    task.payload = None
            tasks.extend(day_tasks)
        return SimpleNamespace(settings=self.settings, dates=tuple(dates), tasks=tuple(tasks))


def _universe(_cfg, dates):
    return pd.DataFrame(
        [
            {
                "date": day,
                "code": code,
                "exchange": "XSHE",
                "security_type": "CS",
                "board_type": "MainBoard" if code.startswith("0") else "GEM",
                "listed_date": "2010-01-01",
                "de_listed_date": "",
                "listing_age_days": 5000,
                "is_st": False,
                "is_new_listing_60d": False,
                "has_l2": True,
            }
            for day in dates
            for code in CODES
        ]
    )


def _settings_factory(**kwargs):
    return SimpleNamespace(**kwargs)


def _price_batch() -> PriceBatch:
    calendar = pd.to_datetime(
        ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"]
    )
    rows = []
    for code_offset, code in enumerate(CODES):
        reference_code = f"{code}.XSHE"
        for day_offset, day in enumerate(calendar):
            raw = 10.0 + code_offset + day_offset * 0.1
            suspended = code == "300001" and day == pd.Timestamp("2024-01-05")
            rows.append(
                {
                    "code": reference_code,
                    "date": day,
                    "open_adj": raw,
                    "close_adj": raw + 0.05,
                    "close_raw": raw + 0.05,
                    "low_raw": raw - 0.1,
                    "high_raw": raw + 0.1,
                    "total_turnover": raw * 1000.0,
                    "volume": 1000.0,
                    "is_suspended": suspended,
                    "adjustment_factor": 1.0,
                    "vwap_raw": raw,
                    "vwap_adj": raw,
                }
            )
    return PriceBatch(
        frame=pd.DataFrame(rows),
        calendar=tuple(calendar),
        fingerprint="synthetic-reference-v1",
        anchor_date=pd.Timestamp("2026-07-17"),
    )


def _load_notebook_module():
    spec = importlib.util.spec_from_file_location("build_formal_notebooks_e2e", NOTEBOOK_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _assert_score_domain(frame: pd.DataFrame, columns: list[str] | tuple[str, ...]) -> None:
    for column in columns:
        values = pd.to_numeric(frame[column], errors="coerce")
        assert not (values.notna() & ~values.between(0.0, 1.0, inclusive="both")).any(), column


def _open1h_equivalence_evidence(result) -> dict[str, object]:
    values = {
        column: (
            None
            if pd.isna(result.row.iloc[0][column])
            else float(result.row.iloc[0][column])
        )
        for column in result.formal_columns
    }
    values_payload = json.dumps(
        values, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    telemetry_payload = json.dumps(
        [asdict(item) for item in result.telemetry],
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    store = result.pair_candidates
    assert store is not None
    calibration = calibration_sufficient_from_store(store)
    placebo = result.placebo_sufficient
    assert placebo is not None
    return {
        "schema_version": "formal_open1h_equivalence_fixture_v1",
        "date": DAYS[0],
        "code": CODES[0],
        "formal_column_count": len(result.formal_columns),
        "formal_columns_hash": hashlib.sha256(
            "\n".join(result.formal_columns).encode("utf-8")
        ).hexdigest(),
        "panel_business_values_hash": hashlib.sha256(values_payload).hexdigest(),
        "factor_telemetry_hash": hashlib.sha256(telemetry_payload).hexdigest(),
        "computed_specification_ids": [
            item.specification_id
            for item in result.telemetry
            if item.status == "computed"
        ],
        "skipped_specification_ids": [
            item.specification_id
            for item in result.telemetry
            if item.status == "skipped"
        ],
        "pair_candidate_fingerprint": pair_candidate_fingerprint(store),
        "replacement_order_ids": store.replacement_order_ids().astype(int).tolist(),
        "calibration_candidate_hash": calibration.candidate_hash,
        "calibration_rows": calibration.rows.num_rows,
        "calibration_training_rows_before_qty": calibration.training_rows_before_qty,
        "calibration_training_rows_after_qty": calibration.training_rows_after_qty,
        "calibration_dropped_nontraining_rows": calibration.dropped_nontraining_rows,
        "placebo_fingerprint": placebo.fingerprint,
        "placebo_anchor_rows": len(placebo.anchors),
        "placebo_order_rows": len(placebo.orders),
    }


def test_explicit_open1h_matches_the_frozen_implicit_default(tmp_path):
    document = _calibrated_document()
    scorer_registry = build_formal_scorer_registry()
    coverage = CoverageThresholds(count=0.0, qty=0.0, amount=0.0)
    implicit = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(document),
        scorer_registry=scorer_registry,
        config=EngineConfig(output_root=tmp_path / "implicit", coverage_thresholds=coverage),
    )
    window = load_formal_evaluation_specs().factor_windows["open1h_v1"]
    explicit = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(document).for_window(window),
        scorer_registry=scorer_registry,
        config=EngineConfig(
            output_root=tmp_path / "explicit",
            coverage_thresholds=coverage,
            window_spec=window,
        ),
    )
    events = _synthetic_events(DAYS[0], CODES[0])
    implicit_result = implicit.run_stock_day(
        events,
        code=CODES[0],
        date=DAYS[0],
        pair_candidate_staging_path=tmp_path / "implicit-pairs.parquet",
    )
    explicit_result = explicit.run_stock_day(
        events,
        code=CODES[0],
        date=DAYS[0],
        pair_candidate_staging_path=tmp_path / "explicit-pairs.parquet",
    )
    expected = json.loads(OPEN1H_FIXTURE.read_text(encoding="utf-8"))
    try:
        assert _open1h_equivalence_evidence(implicit_result) == expected
        assert _open1h_equivalence_evidence(explicit_result) == expected
    finally:
        implicit_result.pair_candidates.close()
        explicit_result.pair_candidates.close()


def test_open3m_factor_and_intraday_target_obey_independent_boundaries(tmp_path):
    specs = load_formal_evaluation_specs()
    window = specs.factor_windows["open3m_v1"]
    label_spec = specs.label_families[
        "intraday_vwap_0944_0945_from_0933_v1"
    ]
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(_calibrated_document()).for_window(
            window
        ),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=tmp_path,
            coverage_thresholds=CoverageThresholds(
                count=0.0, qty=0.0, amount=0.0
            ),
            window_spec=window,
        ),
    )
    source = _synthetic_events(DAYS[0], CODES[0])
    perturbation = pd.DataFrame(
        [
            _event(
                DAYS[0],
                CODES[0],
                999,
                "09:44:30.000",
                "order",
                order_id=9999,
                qty=999999,
                price_tick=999,
                side="B",
                ord_type="L",
            )
        ]
    )
    base = engine.run_stock_day(
        source,
        code=CODES[0],
        date=DAYS[0],
        pair_candidate_staging_path=tmp_path / "open3m-base.parquet",
    )
    changed = engine.run_stock_day(
        pd.concat([source, perturbation], ignore_index=True),
        code=CODES[0],
        date=DAYS[0],
        pair_candidate_staging_path=tmp_path / "open3m-changed.parquet",
    )
    try:
        pd.testing.assert_frame_equal(base.row, changed.row)
        assert pair_candidate_fingerprint(base.pair_candidates) == (
            pair_candidate_fingerprint(changed.pair_candidates)
        )
        assert base.placebo_sufficient.fingerprint == changed.placebo_sufficient.fingerprint
        assert all("__win_0930_0933__" in column for column in base.formal_columns)
        assert not any("__win_0930_1030__" in column for column in base.formal_columns)
    finally:
        base.pair_candidates.close()
        changed.pair_candidates.close()

    trades = pd.DataFrame(
        {
            "channel_no": [1, 1, 1, 1, 1],
            "seq": [1, 2, 3, 4, 5],
            "data_time": pd.to_datetime(
                [
                    f"{DAYS[0]} 09:32:59.999",
                    f"{DAYS[0]} 09:33:00.000",
                    f"{DAYS[0]} 09:44:00.000",
                    f"{DAYS[0]} 09:44:30.000",
                    f"{DAYS[0]} 09:45:00.000",
                ]
            ),
            "price": [10.0, 99.0, 11.0, 13.0, 88.0],
            "qty": [100.0, 100.0, 100.0, 300.0, 100.0],
        }
    )
    primitive = build_intraday_price_primitives(trades, DAYS[0], label_spec)
    mutated_trades = trades.copy()
    mutated_trades.loc[mutated_trades["seq"].eq(4), "price"] = 23.0
    mutated = build_intraday_price_primitives(
        mutated_trades, DAYS[0], label_spec
    )
    label = assemble_intraday_labels(
        {"code": CODES[0], "date": DAYS[0], **primitive}, label_spec
    )
    changed_label = assemble_intraday_labels(
        {"code": CODES[0], "date": DAYS[0], **mutated}, label_spec
    )
    return_column = label_spec.return_columns[0]
    assert label.loc[0, return_column] != changed_label.loc[0, return_column]
    assert primitive["boundary_audit"]["anchor"]["anchor_at_cutoff_count"] == 1
    assert primitive["boundary_audit"]["target"]["target_at_start_count"] == 1
    assert primitive["boundary_audit"]["target"]["target_at_end_count"] == 1
    assert primitive["target_valid_trade_count"] == 2


def test_dense_stock_day_sufficient_stream_is_fully_non_materialized(
    tmp_path, monkeypatch
):
    import algobench.formal_pair_stream as stream_module

    def forbidden(*args, **kwargs):
        del args, kwargs
        raise AssertionError("Parquet sink must not be constructed")

    monkeypatch.setattr(stream_module, "ParquetPairCandidateSink", forbidden)
    engine = FormalFactorEngine(
        catalog=PreregisterCatalog.from_document(_calibrated_document()),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=tmp_path,
            phase="all",
            train_artifact_mode="sufficient",
            pair_scoring_mode="stream",
            coverage_thresholds=CoverageThresholds(
                count=0.0,
                qty=0.0,
                amount=0.0,
            ),
        ),
    )
    calibration = CalibrationSufficientSink()

    result = engine.run_stock_day(
        _synthetic_events(DAYS[0], CODES[0]),
        pair_candidate_sinks=(calibration,),
    )

    assert isinstance(result.pair_candidates, ReducedPairCandidateSource)
    assert calibration.result is not None
    assert result.pair_candidates.stats.accepted_pair_count > 0
    assert result.pair_reduction_counts["pair_reduction_signature_count"] > 0
    assert any(item.status == "computed" for item in result.telemetry)
    assert not list(tmp_path.rglob("*.parquet"))


def test_two_stock_two_day_offline_formal_assembly(tmp_path, monkeypatch):
    document = _calibrated_document()
    catalog = PreregisterCatalog.from_document(document)
    engine = FormalFactorEngine(
        catalog=catalog,
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=tmp_path,
            coverage_thresholds=CoverageThresholds(count=0.0, qty=0.0, amount=0.0),
        ),
    )
    events = {(day, code): _synthetic_events(day, code) for day in DAYS for code in CODES}

    # The three logical views are exhaustive; exact 09:30 is evidence and 10:30 is forbidden.
    windows = split_event_windows(events[(DAYS[0], CODES[0])])
    assert windows.row_counts == {"context_events": 4, "evidence_events": 51, "future_forbidden": 2}
    assert windows.evidence_events["ts"].min() == pd.Timestamp(f"{DAYS[0]} 09:30:00")
    assert windows.future_forbidden["ts"].min() == pd.Timestamp(f"{DAYS[0]} 10:30:00")
    shared = build_shared_artifacts(events[(DAYS[0], CODES[0])])
    assert not shared.event_prestate.empty and not shared.lifecycle.empty
    assert not shared.pair_candidates.empty and not shared.market_impacts.empty
    assert not shared.placebo_sufficient.orders.empty
    assert shared.lifecycle["order_id"].nunique() >= 30

    # Input order and >=10:30 rows cannot alter formal factors or artifacts.
    source = events[(DAYS[0], CODES[0])]
    ordered = engine.run_stock_day(source)
    shuffled = engine.run_stock_day(source.sample(frac=1.0, random_state=417))
    no_future = engine.run_stock_day(source.loc[source["ts"].dt.time < pd.Timestamp("10:30").time()])
    pd.testing.assert_frame_equal(ordered.row, shuffled.row)
    pd.testing.assert_frame_equal(ordered.row, no_future.row)
    pd.testing.assert_frame_equal(
        ordered.pair_candidates.to_frame(
            include_derived=True,
            include_file_metadata=True,
        ),
        shuffled.pair_candidates.to_frame(
            include_derived=True,
            include_file_metadata=True,
        ),
    )
    assert ordered.placebo_sufficient.fingerprint == shuffled.placebo_sufficient.fingerprint
    assert any(item.right_censored_count > 0 for item in ordered.telemetry)
    shared.pair_candidates.close()
    ordered.pair_candidates.close()
    shuffled.pair_candidates.close()
    no_future.pair_candidates.close()

    _SyntheticScheduler.engine = engine
    _SyntheticScheduler.events = events
    _SyntheticScheduler.output_root = tmp_path
    panel_run = run_formal_panel(
        _Config(output_root=tmp_path),
        start=DAYS[0],
        end=DAYS[-1],
        phase="all",
        workers=1,
        resume=False,
        output_root=tmp_path,
        dates=DAYS,
        universe_loader=_universe,
        scheduler_factory=_SyntheticScheduler,
        settings_factory=_settings_factory,
        engine=engine,
        derived_scratch_root=tmp_path / "derived-scratch",
    )
    assert panel_run.processed_dates == DAYS and not panel_run.failed_dates
    raw_frames = [pd.read_parquet(formal_panel_shard_path(tmp_path, day)) for day in DAYS]
    raw_panel = pd.concat(raw_frames, ignore_index=True)
    assert len(raw_panel) == 4
    assert not raw_panel.duplicated(["date", "code"]).any()
    assert len(raw_panel.columns) == len(set(raw_panel.columns))
    assert [column for column in raw_panel if column in engine.formal_columns] == list(engine.formal_columns)
    _assert_score_domain(raw_panel, engine.formal_columns)
    assert any(column.startswith("diag__") and column.endswith("coverage_count") for column in raw_panel)
    for day in DAYS:
        telemetry = json.loads(formal_panel_telemetry_path(tmp_path, day).read_text(encoding="utf-8"))
        parquet = pq.ParquetFile(formal_panel_shard_path(tmp_path, day))
        assert telemetry["output_rows"] == parquet.metadata.num_rows == 2
        assert telemetry["formal_columns"] == list(engine.formal_columns)
        assert telemetry["expected_codes"] == list(CODES)
        assert telemetry["factor_status_counts"]

    specs = load_formal_evaluation_specs()
    open1h_window = specs.factor_windows["open1h_v1"]
    open3m_window = specs.factor_windows["open3m_v1"]
    open3m_engine = FormalFactorEngine(
        catalog=catalog.for_window(open3m_window),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=tmp_path,
            coverage_thresholds=CoverageThresholds(
                count=0.0, qty=0.0, amount=0.0
            ),
            window_spec=open3m_window,
        ),
    )
    _SyntheticScheduler.engine = open3m_engine
    open3m_run = run_formal_panel(
        _Config(output_root=tmp_path),
        start=DAYS[0],
        end=DAYS[-1],
        phase="all",
        workers=1,
        resume=False,
        output_root=tmp_path,
        dates=DAYS,
        universe_loader=_universe,
        scheduler_factory=_SyntheticScheduler,
        settings_factory=_settings_factory,
        engine=open3m_engine,
        derived_scratch_root=tmp_path / "derived-scratch-open3m",
    )
    assert open3m_run.processed_dates == DAYS
    assert all(
        formal_panel_shard_path(
            tmp_path, day, window_token=open3m_window.output_token
        ).is_file()
        for day in DAYS
    )

    idio = IdioDecompositionConfig(
        time_bucket_seconds=300,
        min_cross_section=2,
        residual_scale=1.0,
        scale_epsilon=1e-3,
        coverage_thresholds=CoverageThresholds(count=0.0, qty=0.0, amount=0.0),
        price_tick_scale=100.0,
    )
    groups_path = tmp_path / "liquidity_groups.parquet"
    pd.DataFrame(
        [{"date": day, "code": code, "liquidity_group": "synthetic_liquid"} for day in DAYS for code in CODES]
    ).to_parquet(groups_path, index=False)
    membership_hash = "d" * 64
    (groups_path.parent / "MANIFEST.json").write_text(
        json.dumps(
            {
                "membership_hash": membership_hash,
                "evaluation_mapping_file": groups_path.name,
                "evaluation_mapping_file_sha256": hashlib.sha256(
                    groups_path.read_bytes()
                ).hexdigest(),
            }
        ),
        encoding="utf-8",
    )
    stage2_paths = {}
    for day in DAYS:
        for window, window_catalog in (
            (open1h_window, catalog.for_window(open1h_window)),
            (open3m_window, catalog.for_window(open3m_window)),
        ):
            id_first = run_idio_decomposition_date(
                tmp_path,
                day,
                liquidity_group_path=groups_path,
                catalog=window_catalog,
                config=idio,
                resume=True,
                window_spec=window,
                liquidity_membership_hash=membership_hash,
            )
            id_second = run_idio_decomposition_date(
                tmp_path,
                day,
                liquidity_group_path=groups_path,
                catalog=window_catalog,
                config=idio,
                resume=True,
                window_spec=window,
                liquidity_membership_hash=membership_hash,
            )
            assert id_first[2] is False and id_second[2] is True
            id_manifest = json.loads(id_first[1].read_text(encoding="utf-8"))
            assert id_manifest["return_labels_read"] is False
            assert id_manifest["l2_replay_count"] == 0
            assert id_manifest["factor_window_id"] == window.window_id
            stage2_paths[(day, window.window_id)] = id_first[0]
    assert len(set(stage2_paths.values())) == len(DAYS) * 2
    assert not formal_stage2_root(tmp_path, "nonrandom_placebo_v1").exists()

    # A declared input change invalidates an old stage-2 result; no false resume occurs.
    changed_groups = pd.read_parquet(groups_path)
    changed_groups.loc[changed_groups.index[0], "liquidity_group"] = "changed_group"
    changed_groups.to_parquet(groups_path, index=False)
    liquidity_manifest_path = groups_path.parent / "MANIFEST.json"
    liquidity_manifest = json.loads(
        liquidity_manifest_path.read_text(encoding="utf-8")
    )
    liquidity_manifest["evaluation_mapping_file_sha256"] = hashlib.sha256(
        groups_path.read_bytes()
    ).hexdigest()
    liquidity_manifest_path.write_text(
        json.dumps(liquidity_manifest), encoding="utf-8"
    )
    rerun = run_idio_decomposition_date(
        tmp_path,
        DAYS[0],
        liquidity_group_path=groups_path,
        catalog=catalog.for_window(open1h_window),
        config=idio,
        resume=True,
        window_spec=open1h_window,
        liquidity_membership_hash=membership_hash,
    )
    assert rerun[2] is False

    # Two-stock mechanics explicitly cover raw-high/idio-low and raw-high/idio-high.
    event_rows = []
    for bucket, scores in ((0, (0.9, 0.9)), (1, (0.9, 0.1))):
        for code, score in zip(CODES, scores, strict=True):
            event_rows.append(
                {
                    "date": DAYS[0],
                    "code": code,
                    "channel_no": 1,
                    "cancel_order_id": 1000 + bucket,
                    "cancel_seq": 100 + bucket,
                    "event_ts": pd.Timestamp(DAYS[0]) + pd.Timedelta(hours=9, minutes=30 + bucket * 5),
                    "market_time_bucket": bucket,
                    "liquidity_group": "synthetic_liquid",
                    "state_key": "same_state",
                    "source_logic": "soft_repost",
                    "raw_score": score,
                    "count_weight": 1.0,
                    "qty_weight": 100.0,
                    "amount_weight": 1000.0,
                }
            )
    decomposed = decompose_idiosyncratic_events(pd.DataFrame(event_rows, columns=EVENT_COLUMNS), config=idio)
    low = decomposed.loc[(decomposed["market_time_bucket"] == 0) & decomposed["code"].eq(CODES[0]), "idio_score"].iloc[0]
    high = decomposed.loc[(decomposed["market_time_bucket"] == 1) & decomposed["code"].eq(CODES[0]), "idio_score"].iloc[0]
    assert low == pytest.approx(0.0) and high > 0.99

    # Load the complete stage-1 + stage-2 inventory in preregister order.
    factor_lab_path = REPO_ROOT / "因子" / "algobench" / "research" / "factor_lab.py"
    spec = importlib.util.spec_from_file_location("factor_lab_e2e", factor_lab_path)
    assert spec and spec.loader
    factor_lab = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(factor_lab)
    monkeypatch.setattr(factor_lab, "DEFAULT_OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(factor_lab, "FORMAL_PANEL_SHARD_DIR", tmp_path / "panel_win0930_1030" / "shards")
    monkeypatch.setattr(factor_lab, "FORMAL_PREREGISTER_PATH", PREREGISTER_PATH)
    merged = factor_lab.load_formal_panel()
    active = [r["formal_column"] for r in document["records"] if r["status"] in {"preregistered", "running", "retained"}]
    blocked = [r["formal_column"] for r in document["records"] if r["status"] == "blocked"]
    assert [column for column in merged if column in active] == active
    assert merged[blocked].isna().all().all()
    assert all("status_reason" in r and r["status_reason"] for r in document["records"] if r["status"] == "blocked")
    _assert_score_domain(merged, active)
    f53 = [r["formal_column"] for r in document["records"] if r["base_factor_id"] == "f53"]
    assert len(f53) == 6 and set(f53).issubset(merged.columns)

    # Formal D1 10:30 and D2/D3/D4 label assembly follows factors and sees no factor inputs.
    d1_rows = []
    for day in DAYS:
        for code in CODES:
            price = 10.0 if code == "000001" else 11.0
            naive = pd.DataFrame(
                {
                    "seq": [1, 2, 3],
                    "data_time": pd.to_datetime(
                        [f"{day} 09:30:00", f"{day} 10:29:59.999", f"{day} 10:30:00"],
                        format="mixed",
                    ),
                    "price": [price - 0.1, price, price + 9.0],
                    "qty": [10, 10, 10],
                }
            )
            aware = naive.copy()
            aware["data_time"] = naive["data_time"].dt.tz_localize("Asia/Shanghai").dt.tz_convert("UTC")
            assert extract_d1_1030_close_raw(naive, day) == extract_d1_1030_close_raw(aware, day) == price
            d1_rows.append({"code": f"{code}.XSHE", "date": pd.Timestamp(day), "price_d1_1030_close_raw": price})
    labels = assemble_formal9_labels(
        pd.DataFrame(d1_rows), _price_batch(), d1_dates=pd.to_datetime(DAYS), vwap_source="rqdata"
    )
    assert len(labels) == 4 and not labels.duplicated(["date", "code"]).any()
    assert set(FORMAL_PRICE_COLUMNS).issubset(labels) and set(FORMAL_RETURN_COLUMNS).issubset(labels)
    assert labels.loc[labels["code"].eq("300001.XSHE"), FORMAL_RETURN_COLUMNS].isna().any().any()
    for day in DAYS:
        shard = formal_label_shard_path(tmp_path, day)
        shard.parent.mkdir(parents=True, exist_ok=True)
        labels.loc[labels["date"].eq(pd.Timestamp(day))].to_parquet(shard, index=False)

    # Full-inventory dry-run writes only notebooks; it does not execute a kernel or read output data.
    notebook_module = _load_notebook_module()
    notebook_root = tmp_path / "notebook_dry_run"
    built = notebook_module.generate_notebooks(
        registry_path=Q2_PREREGISTER_PATH,
        repo_root=REPO_ROOT,
        output_root=notebook_root,
        execute=False,
    )
    assert built.generated == 174 and built.executed == 0 and not built.failed
    assert len(built.excluded_record_ids) == 27
    sample = nbformat.read(built.paths[0], as_version=4)
    assert len(sample.cells) == 6
    source_text = "\n".join(cell.source for cell in sample.cells)
    assert "interday_open1h_formal9_v1" in source_text
    assert "intraday_open3m_vwap0944_0945_v1" in source_text
    assert "outputs/attention" not in source_text
