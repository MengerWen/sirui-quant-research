from __future__ import annotations

import inspect
import json
from pathlib import Path

import pandas as pd
import pytest
import yaml

from algobench.attention import (
    ATTENTION_FACTOR_COLUMNS,
    TRACE_NAMES,
    AttentionStockDayResult,
    build_attention_stock_day,
)
from algobench.attention_panel import (
    AttentionPanelConsumer,
    LEGACY_WINDOW_VERSION,
    authoritative_table_columns,
    load_attention_period,
    merge_attention_period,
    run_attention_panel,
)
from algobench.cli import _attention_cli_dates
from algobench.config import load_config
from algobench.paths import (
    attention_panel_path,
    attention_panel_shard_manifest_path,
    attention_panel_shard_path,
    attention_panel_snapshot_path,
)


DATES = ("2025-07-01", "2025-07-02")
CODES = ("000001", "000002", "002962")


@pytest.fixture()
def prepared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repository = Path(__file__).resolve().parents[3]
    monkeypatch.setenv("SIRUI_REPO_ROOT", str(repository))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(tmp_path / "server_outputs"))
    base = load_config("configs/attention13_m202507.yaml")
    raw = yaml.safe_load(base.path.read_text(encoding="utf-8"))
    output_root = tmp_path / "outputs"
    raw["paths"].update(
        {
            "output_root": str(output_root),
            "lowlat_src": str(base.lowlat_src),
            "snapshot_src": str(base.snapshot_src),
        }
    )
    raw["evaluation"]["periods"] = {"m202507": [DATES[0], DATES[1]]}
    config_path = tmp_path / "attention.yaml"
    config_path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    cfg = load_config(config_path)
    _write_reference_cache(output_root)
    object.__setattr__(cfg, "query_plan_calls", _install_doris_reader(monkeypatch))
    return cfg


def test_authoritative_columns_come_only_from_snapshot_io(prepared):
    prepared_cfg = prepared
    actual = authoritative_table_columns(prepared_cfg)
    from snapshot.io import TABLE_COLUMNS

    assert actual == {
        name: tuple(columns) for name, columns in TABLE_COLUMNS.items()
    }
    source = inspect.getsource(__import__("algobench.attention_panel", fromlist=["dummy"]))
    assert "clusterlob" not in source
    assert "DailyScheduler" in source
    assert "QueryPlan.create(day, expected_codes)" in source
    assert "read_table_for_codes" not in source
    assert "scanner.to_batches()" not in source
    assert "pyarrow.dataset" not in source
    assert "dataset.to_table().to_pandas" not in source
    assert f'window_version={LEGACY_WINDOW_VERSION!r}' not in source
    assert "window_version=LEGACY_WINDOW_VERSION" in source


def test_daily_shards_are_sorted_resumable_and_source_fingerprint_aware(prepared):
    cfg = prepared
    first = run_attention_panel(cfg, dates=DATES)
    assert first.processed_dates == DATES
    assert first.skipped_dates == ()
    assert cfg.query_plan_calls == [
        (DATES[0], CODES),
        (DATES[1], CODES),
    ]
    for day in DATES:
        shard = pd.read_parquet(attention_panel_shard_path(cfg.output_root, day))
        assert shard[["code", "date"]].values.tolist() == [[code, day] for code in CODES]
        assert not shard.duplicated(["code", "date"]).any()
        assert set(shard["factor_status"]) == {"ok"}
        assert len(ATTENTION_FACTOR_COLUMNS) == 27
        assert not {
            "vendor_aggressor_side_raw",
            "vendor_cancel_side_raw",
        }.intersection(shard.columns)

    resumed = run_attention_panel(cfg, dates=DATES)
    assert resumed.processed_dates == ()
    assert resumed.skipped_dates == DATES

    changed = attention_panel_shard_manifest_path(cfg.output_root, DATES[1])
    manifest = json.loads(changed.read_text(encoding="utf-8"))
    manifest["fingerprint"] = "stale"
    changed.write_text(json.dumps(manifest), encoding="utf-8")
    rerun = run_attention_panel(cfg, dates=DATES)
    assert rerun.processed_dates == (DATES[1],)
    assert rerun.skipped_dates == (DATES[0],)


def test_one_stock_failure_is_an_error_row_and_does_not_drop_other_tasks(prepared):
    cfg = prepared

    def selective_builder(events, *, code, date, cfg):
        if code == "000002":
            raise RuntimeError("synthetic stock failure")
        return build_attention_stock_day(events, code=code, date=date, cfg=cfg)

    result = run_attention_panel(
        cfg,
        dates=[DATES[0]],
        force=True,
        stock_day_builder=selective_builder,
    )
    shard = pd.read_parquet(result.shard_paths[0]).set_index("code")
    assert len(shard) == 3
    assert shard.loc["000002", "factor_status"] == "error"
    assert "synthetic stock failure" in shard.loc["000002", "factor_error"]
    assert shard.loc["000002", list(ATTENTION_FACTOR_COLUMNS)].isna().all()
    assert (shard.loc["000002", [f"{trace}_order_count" for trace in TRACE_NAMES]] == 0).all()
    assert set(shard.drop(index="000002")["factor_status"]) == {"ok"}
    manifest = json.loads(
        attention_panel_shard_manifest_path(cfg.output_root, DATES[0]).read_text(encoding="utf-8")
    )
    assert manifest["output_rows"] == 3
    assert manifest["error_count"] == 1
    assert manifest["source"]["engine"] == "Apache Doris"
    assert manifest["source"]["query_scope"] == "one exact date and the full eligible universe per table SELECT"
    assert set(manifest["source"]["table_columns"]) == {"order", "trade", "cancel"}


def test_period_loader_reads_only_valid_day_shards_and_fails_loudly(prepared):
    cfg = prepared
    run_attention_panel(cfg, dates=DATES)
    stale_snapshot = attention_panel_snapshot_path(cfg.output_root, "m202507")
    stale_snapshot.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"code": ["999999"], "date": [DATES[0]]}).to_parquet(stale_snapshot, index=False)

    m202507 = load_attention_period(cfg, period="m202507")
    assert m202507[["code", "date"]].values.tolist() == [
        [code, day] for day in DATES for code in CODES
    ]
    assert "999999" not in set(m202507["code"])

    snapshot, period_manifest = merge_attention_period(cfg, period="m202507")
    assert snapshot == attention_panel_snapshot_path(cfg.output_root, "m202507")
    assert period_manifest.exists()
    assert snapshot != attention_panel_path(cfg.output_root)
    assert not attention_panel_path(cfg.output_root).exists()

    manifest_path = attention_panel_shard_manifest_path(cfg.output_root, DATES[1])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["config_hash"] = "tampered"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(RuntimeError, match="stale attention shard fingerprint"):
        load_attention_period(cfg, period="m202507")

    run_attention_panel(cfg, dates=[DATES[1]], force=True)
    shard_path = attention_panel_shard_path(cfg.output_root, DATES[1])
    shard_path.unlink()
    Path(f"{shard_path}.tmp").write_bytes(b"not a completed shard")
    with pytest.raises(FileNotFoundError, match="required attention shard/manifest"):
        load_attention_period(cfg, period="m202507")


def test_cli_requires_an_explicit_complete_scope(prepared):
    cfg = prepared
    with pytest.raises(ValueError, match="exactly one"):
        _attention_cli_dates(cfg, date="", start_date="", end_date="", period="")
    with pytest.raises(ValueError, match="both"):
        _attention_cli_dates(cfg, date="", start_date=DATES[0], end_date="", period="")
    assert _attention_cli_dates(cfg, date=DATES[0], start_date="", end_date="", period="") == [DATES[0]]
    assert _attention_cli_dates(cfg, date="", start_date="", end_date="", period="m202507") == list(DATES)


def _write_reference_cache(output_root: Path) -> None:
    root = output_root / "anchors" / "raw" / "reference"
    instruments = pd.DataFrame(
        {
            "code": list(CODES),
            "exchange": ["XSHE"] * 3,
            "security_type": ["CS"] * 3,
            "board_type": ["MainBoard", "MainBoard", "MainBoard"],
            "listed_date": ["2000-01-01"] * 3,
            "de_listed_date": [""] * 3,
        }
    )
    path = root / "instruments" / "instruments.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    instruments.to_parquet(path, index=False)
    calendar = root / "trading_calendar" / "calendar.parquet"
    calendar.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": list(DATES)}).to_parquet(calendar, index=False)
    for day in DATES:
        availability = root / "doris_l2_availability" / f"date={day}" / "availability.parquet"
        availability.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"code": list(CODES), "date": [day] * 3}).to_parquet(availability, index=False)


def _install_doris_reader(
    monkeypatch: pytest.MonkeyPatch,
    *,
    failing_dates: set[str] | None = None,
) -> list[tuple[str, tuple[str, ...]]]:
    failures = set(failing_dates or ())
    calls: list[tuple[str, tuple[str, ...]]] = []

    def loader(plan, **_kwargs):
        from snapshot.query_plan import RawDaySlice

        codes = tuple(plan.codes or ())
        calls.append((plan.date, codes))
        if plan.date in failures:
            raise RuntimeError(f"synthetic Doris failure for {plan.date}")
        table_frames = {
            table: {
                code: _synthetic_doris_table(plan.date, table, code)
                for code in codes
            }
            for table in ("order", "trade", "cancel")
        }
        return RawDaySlice(plan=plan, table_frames=table_frames)

    monkeypatch.setattr("snapshot.query_plan.load_raw_day", loader)
    from snapshot import scheduler as scheduler_module

    original_scheduler = scheduler_module.DailyScheduler

    class FixtureScheduler(original_scheduler):
        def __init__(self, settings, **kwargs):
            kwargs.setdefault("loader", loader)
            super().__init__(settings, **kwargs)

    monkeypatch.setattr(scheduler_module, "DailyScheduler", FixtureScheduler)
    return calls


def _synthetic_doris_table(day: str, table: str, code: str) -> pd.DataFrame:
    index = CODES.index(code) + 1
    order_id = 10_000 + index
    base_utc = pd.Timestamp(f"{day} 01:30:00", tz="UTC")
    common = {
        "channel_no": index,
        "code": code,
        "qty": 100,
        "data_time": base_utc,
        "received_time": base_utc,
    }
    if table == "order":
        return pd.DataFrame(
            [{
                **common,
                "seq": 1,
                "qty": 1,
                "price": 10.0 + index / 100,
                "side": "S" if index % 2 else "B",
                "order_id": order_id + 10000,
                "ord_type": "L",
            }, {
                **common,
                "seq": 2,
                "price": 10.0 + index / 100,
                "side": "B" if index % 2 else "S",
                "order_id": order_id,
                "ord_type": "L",
            }]
        )
    if table == "trade":
        return pd.DataFrame(
            [{
                **common,
                "seq": 3,
                "qty": 1,
                "price": 10.0 + index / 100,
                "data_time": base_utc + pd.Timedelta(seconds=1),
                "received_time": base_utc + pd.Timedelta(seconds=1),
                "side": "B" if index % 2 else "S",
                "bid_id": order_id if index % 2 else order_id + 10000,
                "ask_id": order_id + 10000 if index % 2 else order_id,
            }]
        )
    if table == "cancel":
        return pd.DataFrame(
            [{
                **common,
                "seq": 4,
                "qty": 99,
                "data_time": base_utc + pd.Timedelta(seconds=2),
                "received_time": base_utc + pd.Timedelta(seconds=2),
                "side": "B" if index % 2 else "S",
                "order_id": order_id,
            }]
        )
    raise ValueError(f"unexpected table: {table}")


def test_attention_consumer_passes_only_evidence_events_to_factor_builder(prepared):
    from types import SimpleNamespace

    from snapshot.io import TABLE_COLUMNS
    from algobench.event_windows import FORMAL_WINDOW_VERSION

    cfg = prepared
    local_times = pd.to_datetime(
        [
            f"{DATES[0]} 09:29:59.999",
            f"{DATES[0]} 09:30:00.000",
            f"{DATES[0]} 10:29:59.999",
            f"{DATES[0]} 10:30:00.000",
        ]
    ).tz_localize("Asia/Shanghai").tz_convert("UTC")
    order = pd.DataFrame(
        {
            "seq": [1, 2, 3, 4],
            "channel_no": [2014] * 4,
            "code": [CODES[0]] * 4,
            "qty": [100] * 4,
            "price": [10.0] * 4,
            "data_time": local_times,
            "received_time": local_times,
            "side": ["B"] * 4,
            "order_id": [1, 2, 3, 4],
            "ord_type": ["L"] * 4,
        }
    )
    seen: dict[str, pd.DataFrame] = {}

    def spy_builder(events, *, code, date, cfg):
        seen["events"] = events.copy()
        return AttentionStockDayResult(
            row=pd.DataFrame([{"code": code, "date": date, "factor_status": "ok"}]),
            order_flags=pd.DataFrame(),
        )

    consumer = AttentionPanelConsumer(
        cfg=cfg,
        metadata={},
        stock_day_builder=spy_builder,
        benchmark_sresp=False,
        window_version=FORMAL_WINDOW_VERSION,
    )
    output = consumer(
        SimpleNamespace(
            date=DATES[0],
            code=CODES[0],
            order=order,
            trade=pd.DataFrame(columns=TABLE_COLUMNS["trade"]),
            cancel=pd.DataFrame(columns=TABLE_COLUMNS["cancel"]),
        )
    )

    assert seen["events"]["order_id"].tolist() == [2, 3]
    assert seen["events"]["ts"].dt.strftime("%H:%M:%S.%f").tolist() == [
        "09:30:00.000000",
        "10:29:59.999000",
    ]
    assert output.payload["event_window_rows"] == {
        "context_events": 1,
        "evidence_events": 2,
        "future_forbidden": 1,
    }


def test_table_event_vendor_side_mapping_is_opt_in_and_keeps_order_side_semantics(prepared):
    from algobench.data import events_from_tables

    cfg = prepared
    day = DATES[0]
    code = CODES[0]
    order = _synthetic_doris_table(day, "order", code)
    trade = _synthetic_doris_table(day, "trade", code)
    cancel = _synthetic_doris_table(day, "cancel", code)

    legacy = events_from_tables(
        order,
        trade,
        cancel,
        cfg,
        continuous_only=False,
    )
    diagnostic = events_from_tables(
        order,
        trade,
        cancel,
        cfg,
        continuous_only=False,
        passthrough_vendor_side=True,
    )

    assert not {
        "vendor_aggressor_side_raw",
        "vendor_cancel_side_raw",
    }.intersection(legacy.columns)
    assert diagnostic["side"].tolist() == ["S", "B", "", ""]
    assert diagnostic["vendor_aggressor_side_raw"].tolist() == [pd.NA, pd.NA, "B", pd.NA]
    assert diagnostic["vendor_cancel_side_raw"].tolist() == [pd.NA, pd.NA, pd.NA, "B"]
