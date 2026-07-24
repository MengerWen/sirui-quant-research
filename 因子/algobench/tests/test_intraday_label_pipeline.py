from __future__ import annotations

import json
import pickle
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from algobench.formal_evaluation_specs import (
    IntradayLabelSpec,
    load_formal_evaluation_specs,
)
from algobench.intraday_label_pipeline import (
    IntradayLabelPriceConsumer,
    finalize_intraday_label_day,
    intraday_label_code_revision,
    intraday_label_consumer_name,
    run_intraday_label_build,
)
from algobench.paths import (
    intraday_label_shard_manifest_path,
    intraday_label_shard_path,
)


DAY = "2026-04-01"


def _spec() -> IntradayLabelSpec:
    value = load_formal_evaluation_specs().label_families[
        "intraday_vwap_0944_0945_from_0933_v1"
    ]
    assert isinstance(value, IntradayLabelSpec)
    return value


def _trades(code="000001") -> pd.DataFrame:
    return pd.DataFrame(
        {
            "code": [code] * 5,
            "channel_no": [1] * 5,
            "seq": [1, 2, 3, 4, 5],
            "data_time": pd.to_datetime(
                [
                    f"{DAY} 09:32:59.999",
                    f"{DAY} 09:33:00.000",
                    f"{DAY} 09:44:00.000",
                    f"{DAY} 09:44:30.000",
                    f"{DAY} 09:45:00.000",
                ]
            ),
            "price": [10.0, 99.0, 11.0, 13.0, 88.0],
            "qty": [100.0, 100.0, 100.0, 300.0, 100.0],
        }
    )


def test_consumer_reads_trade_only_and_emits_raw_prices_and_audit():
    spec = _spec()
    item = SimpleNamespace(date=DAY, code="000001", trade=_trades())

    output = IntradayLabelPriceConsumer(spec)(item)

    assert output.payload[spec.price_columns[0]] == 10.0
    assert output.payload[spec.price_columns[1]] == 12.5
    assert output.payload["anchor_valid_trade_count"] == 1
    assert output.payload["target_valid_trade_count"] == 2
    assert output.payload["target_valid_qty"] == 400.0
    assert output.payload["label_spec_hash"] == spec.spec_hash
    assert output.payload["trade_rows"] == 5


def test_consumer_is_picklable_for_process_pool_workers():
    spec = _spec()

    restored = pickle.loads(pickle.dumps(IntradayLabelPriceConsumer(spec)))

    assert restored.spec == spec
    assert restored.spec.nw_lags == spec.nw_lags
    assert isinstance(restored.spec.nw_lags, dict)


def test_label_consumer_cannot_read_or_mutate_factor_event_inputs():
    spec = _spec()

    class TradeOnlyItem:
        date = DAY
        code = "000001"
        trade = _trades()

        @property
        def order(self):
            raise AssertionError("intraday label consumer must not read order events")

        @property
        def cancel(self):
            raise AssertionError("intraday label consumer must not read cancel events")

    before = TradeOnlyItem.trade.copy(deep=True)
    output = IntradayLabelPriceConsumer(spec)(TradeOnlyItem())

    pd.testing.assert_frame_equal(TradeOnlyItem.trade, before)
    assert output.payload[spec.price_columns[0]] == 10.0
    assert output.payload[spec.price_columns[1]] == 12.5


def test_finalizer_writes_schema_spec_revision_and_one_row_per_key(tmp_path):
    spec = _spec()
    payload = IntradayLabelPriceConsumer(spec)(
        SimpleNamespace(date=DAY, code="000001", trade=_trades())
    ).payload

    labels, manifest = finalize_intraday_label_day(
        output_root=tmp_path,
        date=DAY,
        expected_codes=("000001", "000002"),
        payloads={"000001": payload},
        spec=spec,
        query_data_time_upper_bound=f"{DAY} 09:45:00",
    )

    assert labels[["date", "code"]].duplicated().sum() == 0
    assert labels["code"].tolist() == ["000001", "000002"]
    assert labels.loc[0, spec.return_columns[0]] == 0.25
    assert np.isnan(labels.loc[1, spec.return_columns[0]])
    assert labels["label_schema_version"].unique().tolist() == [
        spec.schema_version
    ]
    assert labels["label_spec_hash"].unique().tolist() == [spec.spec_hash]
    assert labels["code_revision"].unique().tolist() == [
        intraday_label_code_revision()
    ]
    assert manifest["label_spec_hash"] == spec.spec_hash
    assert manifest["code_revision"] == intraday_label_code_revision()
    assert manifest["query_data_time_upper_bound"] == f"{DAY} 09:45:00"
    assert manifest["trade_audit_totals"]["target_valid_qty"] == 400.0
    assert intraday_label_shard_path(tmp_path, spec.family_id, DAY).is_file()
    manifest_path = intraday_label_shard_manifest_path(
        tmp_path, spec.family_id, DAY
    )
    assert json.loads(manifest_path.read_text(encoding="utf-8"))[
        "parquet_sha256"
    ] == manifest["parquet_sha256"]


class _FakeScheduler:
    calls: list[tuple[object, ...]] = []

    def __init__(self, settings, **kwargs):
        self.settings = settings
        self.consumer = None
        self.consumer_name = ""

    def register(self, name, consumer, **_kwargs):
        self.consumer_name = str(name)
        self.consumer = consumer

    def run(self, plans, *, manifest_path=None):
        del manifest_path
        plans = tuple(plans)
        type(self).calls.append(plans)
        tasks = []
        dates = []
        for plan in plans:
            dates.append(
                SimpleNamespace(
                    date=plan.date,
                    status="done",
                    error="",
                )
            )
            for code in plan.codes or ():
                output = self.consumer(
                    SimpleNamespace(date=plan.date, code=code, trade=_trades(code))
                )
                tasks.append(
                    SimpleNamespace(
                        consumer=self.consumer_name,
                        date=plan.date,
                        code=code,
                        status="done",
                        error="",
                        payload=output.payload,
                    )
                )
        return SimpleNamespace(
            settings=self.settings,
            dates=tuple(dates),
            tasks=tuple(tasks),
        )


def _settings_factory(**kwargs):
    return SimpleNamespace(**kwargs)


def test_standalone_build_uses_one_bounded_trade_plan_and_resumes(tmp_path):
    _FakeScheduler.calls = []
    spec = _spec()
    first = run_intraday_label_build(
        output_root=tmp_path,
        start=DAY,
        end=DAY,
        dates=(DAY,),
        codes=("000001", "000002"),
        spec=spec,
        resume=True,
        scheduler_factory=_FakeScheduler,
        settings_factory=_settings_factory,
    )

    assert first.processed_dates == (DAY,)
    assert first.failed_dates == ()
    assert len(_FakeScheduler.calls) == 1
    plan = _FakeScheduler.calls[0][0]
    assert plan.tables == ("trade",)
    assert plan.data_time_upper_bound is None
    assert tuple(
        (value.start_inclusive, value.end_exclusive)
        for value in plan.data_time_intervals_by_table["trade"]
    ) == (
        (None, f"{DAY} 09:33:00"),
        (f"{DAY} 09:44:00", f"{DAY} 09:45:00"),
    )
    assert plan.codes == ("000001", "000002")
    assert first.scheduler_run.tasks[0].consumer == intraday_label_consumer_name(spec)
    shard = pd.read_parquet(first.shard_paths[0])
    assert shard[spec.return_columns[0]].tolist() == [0.25, 0.25]
    assert first.manifests[0]["query_data_time_intervals"]["trade"] == [
        {
            "start_inclusive": None,
            "end_exclusive": f"{DAY} 09:33:00",
        },
        {
            "start_inclusive": f"{DAY} 09:44:00",
            "end_exclusive": f"{DAY} 09:45:00",
        },
    ]

    _FakeScheduler.calls = []
    second = run_intraday_label_build(
        output_root=tmp_path,
        start=DAY,
        end=DAY,
        dates=(DAY,),
        codes=("000001", "000002"),
        spec=spec,
        resume=True,
        scheduler_factory=_FakeScheduler,
        settings_factory=_settings_factory,
    )
    assert second.processed_dates == ()
    assert second.skipped_dates == (DAY,)
    assert _FakeScheduler.calls == []
