from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from algobench.formal_panel import (
    FORMAL_PANEL_CONSUMER_NAME,
    assert_szse_codes,
    assert_szse_extracted_frame,
    run_formal_panel,
)
from algobench.paths import formal_panel_shard_path, formal_panel_telemetry_path


DAY1 = "2024-01-02"
DAY2 = "2024-01-03"
FORMAL_COLUMNS = ("formal_a__score_v1__count", "formal_a__score_v1__qty")
SETTINGS_CALLS: list[dict[str, object]] = []


@dataclass(frozen=True)
class _FakeConfig:
    output_root: Path


class _FakeEngine:
    formal_columns = FORMAL_COLUMNS
    config = SimpleNamespace(config_hash="engine-config")
    catalog = SimpleNamespace(registry_hash="registry-hash")
    scorer_registry = SimpleNamespace(registry_hash="scorer-hash")


class _FakeScheduler:
    calls: list[tuple[object, ...]] = []
    drop_column = ""

    def __init__(self, settings, **kwargs):
        self.settings = settings
        self.consumers = []

    def register(self, name, consumer):
        self.consumers.append((name, consumer))

    def run(self, plans, *, manifest_path=None):
        type(self).calls.append(tuple(plans))
        tasks = []
        dates = []
        for plan in plans:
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
                tasks.append(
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
    SETTINGS_CALLS.clear()


def _universe(_cfg, dates):
    return pd.DataFrame(
        [
            {
                "code": code,
                "date": day,
                "exchange": "XSHE",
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
    )


def _run(
    tmp_path: Path,
    *,
    resume: bool,
    compute_workers: int | None = None,
):
    return run_formal_panel(
        _FakeConfig(output_root=tmp_path),
        start=DAY1,
        end=DAY2,
        phase="all",
        workers=2,
        compute_workers=compute_workers,
        resume=resume,
        output_root=tmp_path,
        dates=(DAY1, DAY2),
        universe_loader=_universe,
        scheduler_factory=_FakeScheduler,
        settings_factory=_settings_factory,
        engine=_FakeEngine(),
    )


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
        assert telemetry["universe"]["version"] == "rqdata_instruments_szse_cs_l2_v1"
        assert telemetry["universe"]["code_count"] == 2
        assert telemetry["formal_columns"] == list(FORMAL_COLUMNS)

    _FakeScheduler.calls = []
    second = _run(tmp_path, resume=True)

    assert second.processed_dates == ()
    assert second.skipped_dates == (DAY1, DAY2)
    assert _FakeScheduler.calls == []


@pytest.mark.parametrize("compute_workers", [2, None])
def test_runner_forwards_compute_workers_without_changing_default(
    tmp_path, compute_workers
):
    _run(tmp_path, resume=False, compute_workers=compute_workers)

    assert SETTINGS_CALLS == [
        {"extract_workers": 2, "compute_workers": compute_workers}
    ]


def test_runner_refuses_to_write_a_shard_missing_a_yaml_engine_column(tmp_path):
    _FakeScheduler.drop_column = FORMAL_COLUMNS[1]

    with pytest.raises(ValueError, match="formal column contract"):
        _run(tmp_path, resume=False)

    assert not formal_panel_shard_path(tmp_path, DAY1).exists()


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
