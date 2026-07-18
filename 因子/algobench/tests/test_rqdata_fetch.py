from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from algobench.anchors.rqdata_fetch import (
    BatchManifest,
    RQDataSchemaError,
    _conform_frame,
    _explicit_doris_scope,
    fetch_daily_price,
    fetch_daily_price_adjusted,
    merge_adjusted_price_suspension,
    month_chunks,
    normalize_daily_price,
    normalize_daily_price_adjusted,
    normalize_suspension_status,
    normalize_instruments,
    normalize_st_status,
    normalize_turnover,
    partition_date_chunks,
    run_rqdata_preflight,
    scan_doris_l2_availability,
    to_rq_code,
)


@pytest.fixture
def local_tmp():
    path = Path(__file__).with_name("_tmp_rqdata_fetch")
    if path.exists():
        shutil.rmtree(path)
    path.mkdir()
    try:
        yield path
    finally:
        if path.exists():
            shutil.rmtree(path)


class PriceClient:
    def __init__(self, response: pd.DataFrame) -> None:
        self.response = response
        self.calls: list[dict[str, object]] = []

    def get_price(self, codes, start, end, **kwargs):
        self.calls.append({"codes": list(codes), "start": start, "end": end, **kwargs})
        return self.response.copy()


class AdjustedPriceClient:
    def __init__(self, price_response: pd.DataFrame, suspension_response: pd.DataFrame) -> None:
        self.price_response = price_response
        self.suspension_response = suspension_response
        self.price_calls: list[dict[str, object]] = []
        self.suspension_calls: list[dict[str, object]] = []

    def get_price(self, codes, start_date, end_date, **kwargs):
        self.price_calls.append(
            {"codes": list(codes), "start_date": start_date, "end_date": end_date, **kwargs}
        )
        return self.price_response.copy()

    def is_suspended(self, codes, start_date, end_date):
        self.suspension_calls.append(
            {"codes": list(codes), "start_date": start_date, "end_date": end_date}
        )
        return self.suspension_response.copy()


def _price_response(*, duplicate: bool = False) -> pd.DataFrame:
    index = pd.MultiIndex.from_tuples(
        [("000001.XSHE", pd.Timestamp("2024-01-02"))],
        names=["order_book_id", "date"],
    )
    frame = pd.DataFrame(
        {
            "close": [9.2],
            "high": [9.4],
            "low": [9.1],
            "total_turnover": [1000.0],
            "volume": [100.0],
            "num_trades": [10.0],
        },
        index=index,
    )
    return pd.concat([frame, frame]) if duplicate else frame


def _adjusted_price_response(*, duplicate: bool = False, missing_close: bool = False) -> pd.DataFrame:
    dates = pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"])
    index = pd.MultiIndex.from_product(
        [["000001.XSHE", "000002.XSHE"], dates],
        names=["order_book_id", "date"],
    )
    frame = pd.DataFrame(
        {
            "open": [10.0, 10.1, 10.2, 20.0, 20.0, 20.2],
            "close": [10.1, 10.2, 10.3, 20.1, 20.1, 20.3],
        },
        index=index,
    )
    if missing_close:
        frame = frame.drop(columns="close")
    return pd.concat([frame, frame.iloc[[0]]]) if duplicate else frame


def _suspension_response() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "000001.XSHE": [False, False, False],
            "000002.XSHE": [False, True, False],
        },
        index=pd.Index(pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]), name="date"),
    )


def test_price_fetch_uses_unadjusted_skip_suspended_and_resumes(local_tmp):
    root = local_tmp / "rqdata"
    manifest = BatchManifest(root / "batch_manifest.jsonl")
    client = PriceClient(_price_response())

    kwargs = dict(
        client=client,
        manifest=manifest,
        root=root,
        code_batches=[["000001.XSHE"]],
        date_chunks=[("2024-01-01", "2024-01-31")],
    )
    fetch_daily_price(**kwargs, force=False)
    fetch_daily_price(**kwargs, force=False)

    assert len(client.calls) == 1
    assert client.calls[0]["adjust_type"] == "none"
    assert client.calls[0]["skip_suspended"] is True
    cached = next((root / "daily_price").rglob("*.parquet"))
    saved = pd.read_parquet(cached)
    assert len(saved) == 1  # no synthetic suspended/missing stock-day row
    assert saved.loc[0, "code"] == "000001"
    assert saved.loc[0, "provider"] == "RQData"

    fetch_daily_price(**kwargs, force=True)
    assert len(client.calls) == 2


def test_adjusted_price_fetch_contract_merges_real_suspension_flag_and_resumes(local_tmp):
    price_root = local_tmp / "prices"
    root = price_root / "adjusted_daily"
    manifest_path = price_root / "adjusted_price_manifest.jsonl"
    manifest = BatchManifest(manifest_path)
    client = AdjustedPriceClient(_adjusted_price_response(), _suspension_response())
    kwargs = dict(
        client=client,
        manifest=manifest,
        root=root,
        code_batches=[["000001.XSHE", "000002.XSHE"]],
        date_chunks=[("2024-01-02", "2024-01-04")],
    )

    fetch_daily_price_adjusted(**kwargs, force=False)
    fetch_daily_price_adjusted(**kwargs, force=False)

    assert len(client.price_calls) == 1
    assert len(client.suspension_calls) == 1
    assert client.price_calls[0] == {
        "codes": ["000001.XSHE", "000002.XSHE"],
        "start_date": "2024-01-02",
        "end_date": "2024-01-04",
        "frequency": "1d",
        "fields": ["open", "close"],
        "adjust_type": "pre",
        "skip_suspended": False,
    }
    assert client.suspension_calls[0] == {
        "codes": ["000001.XSHE", "000002.XSHE"],
        "start_date": "2024-01-02",
        "end_date": "2024-01-04",
    }
    cached = next(root.rglob("*.parquet"))
    saved = pd.read_parquet(cached)
    assert list(saved.columns) == [
        "code",
        "date",
        "open_adj",
        "close_adj",
        "is_suspended",
        "source",
        "provider",
        "schema_version",
        "fetched_at",
    ]
    suspended = saved.loc[(saved["code"] == "000002") & (saved["date"] == "2024-01-03")]
    assert len(suspended) == 1
    assert bool(suspended["is_suspended"].iloc[0])
    assert suspended["close_adj"].iloc[0] == pytest.approx(20.1)  # interpolated price stays auditable
    assert not list(root.rglob("*.tmp"))

    reloaded_manifest = BatchManifest(manifest_path)
    assert reloaded_manifest.records == manifest.records
    assert reloaded_manifest.records[0].duplicate_primary_keys == 0


def test_adjusted_price_normalizers_fail_on_schema_drift_and_duplicate_keys():
    with pytest.raises(RQDataSchemaError, match="close"):
        normalize_daily_price_adjusted(_adjusted_price_response(missing_close=True))

    prices = normalize_daily_price_adjusted(_adjusted_price_response(duplicate=True))
    suspension = normalize_suspension_status(_suspension_response())
    with pytest.raises(RQDataSchemaError, match="duplicate"):
        merge_adjusted_price_suspension(prices, suspension)


def test_adjusted_price_failed_refresh_does_not_replace_completed_shard(local_tmp):
    price_root = local_tmp / "prices"
    root = price_root / "adjusted_daily"
    manifest = BatchManifest(price_root / "adjusted_price_manifest.jsonl")
    kwargs = dict(
        manifest=manifest,
        root=root,
        code_batches=[["000001.XSHE", "000002.XSHE"]],
        date_chunks=[("2024-01-02", "2024-01-04")],
    )
    good = AdjustedPriceClient(_adjusted_price_response(), _suspension_response())
    fetch_daily_price_adjusted(client=good, **kwargs, force=False)
    cached = next(root.rglob("*.parquet"))
    before = cached.read_bytes()

    bad = AdjustedPriceClient(_adjusted_price_response(missing_close=True), _suspension_response())
    fetch_daily_price_adjusted(client=bad, **kwargs, force=True)

    assert cached.read_bytes() == before
    assert BatchManifest(manifest.path).records[0].status == "failed"


def test_manifest_records_failure_and_continues(local_tmp):
    manifest = BatchManifest(local_tmp / "batch_manifest.jsonl")
    failed = manifest.run(
        dataset="turnover",
        batch_key="failed",
        path=local_tmp / "failed.parquet",
        fetcher=lambda: (_ for _ in ()).throw(RuntimeError("network down")),
        force=False,
    )
    succeeded = manifest.run(
        dataset="turnover",
        batch_key="ok",
        path=local_tmp / "ok.parquet",
        fetcher=lambda: pd.DataFrame([{"code": "000001", "date": "2024-01-02", "turnover_rate": 0.01}]),
        force=False,
    )

    assert failed.status == "failed"
    assert "network down" in failed.error
    assert succeeded.status == "fetched"
    assert (local_tmp / "ok.parquet").exists()


def test_duplicate_primary_keys_are_not_silently_hidden(local_tmp):
    manifest = BatchManifest(local_tmp / "batch_manifest.jsonl")
    record = manifest.run(
        dataset="daily_price",
        batch_key="duplicate",
        path=local_tmp / "duplicate.parquet",
        fetcher=lambda: normalize_daily_price(_price_response(duplicate=True)),
        force=False,
    )
    assert record.duplicate_primary_keys == 2


def test_schema_drift_fails_loudly():
    drifted = _price_response().drop(columns="num_trades")
    with pytest.raises(RQDataSchemaError, match="num_trades"):
        normalize_daily_price(drifted)


def test_turnover_is_standardized_from_percent_to_fraction():
    index = pd.MultiIndex.from_tuples(
        [("000001.XSHE", pd.Timestamp("2024-01-02"))],
        names=["order_book_id", "tradedate"],
    )
    raw = pd.DataFrame({"today": [0.5969]}, index=index)
    result = normalize_turnover(raw)
    assert result.loc[0, "turnover_rate"] == pytest.approx(0.005969)


def test_st_wide_response_becomes_unique_code_date_rows():
    raw = pd.DataFrame(
        {"000001.XSHE": [False, True], "000002.XSHE": [False, False]},
        index=pd.Index(pd.to_datetime(["2024-01-02", "2024-01-03"]), name="date"),
    )
    result = _conform_frame("st_status", normalize_st_status(raw), provider="RQData", schema_version="rqdata-v1")
    assert len(result) == 4
    assert result.duplicated(["code", "date"]).sum() == 0
    assert bool(result.loc[(result["code"] == "000001") & (result["date"] == "2024-01-03"), "is_st"].iloc[0])


def test_instrument_filter_keeps_only_overlapping_shenzhen_common_stocks():
    raw = pd.DataFrame(
        [
            {"order_book_id": "000001.XSHE", "exchange": "XSHE", "type": "CS", "listed_date": "1991-04-03", "de_listed_date": "0000-00-00", "board_type": "MainBoard"},
            {"order_book_id": "300001.XSHE", "exchange": "XSHE", "type": "CS", "listed_date": "2024-02-01", "de_listed_date": "0000-00-00", "board_type": "GEM"},
            {"order_book_id": "200001.XSHE", "exchange": "XSHE", "type": "CS", "listed_date": "1991-01-01", "de_listed_date": "0000-00-00", "board_type": "MainBoard"},
            {"order_book_id": "600000.XSHG", "exchange": "XSHG", "type": "CS", "listed_date": "1999-01-01", "de_listed_date": "0000-00-00", "board_type": "MainBoard"},
            {"order_book_id": "000999.XSHE", "exchange": "XSHE", "type": "CS", "listed_date": "1999-01-01", "de_listed_date": "2023-12-31", "board_type": "MainBoard"},
        ]
    )
    result = normalize_instruments(raw, start="2024-01-01", end="2026-07-09")
    assert set(result["code"]) == {"000001", "300001"}


def test_doris_l2_availability_checks_each_exact_stock_date(monkeypatch, local_tmp):
    """The legacy 2x2 pilot artifact is derived data, not formal-period coverage."""

    repository = Path(__file__).resolve().parents[3]
    cfg = SimpleNamespace(
        lowlat_src=repository / "因子" / "lowlat" / "src",
        snapshot_src=repository / "lv2_snapshot_workspace" / "src",
    )
    from algobench.paths import ensure_reuse_paths

    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    import snapshot.io as snapshot_io

    calls: list[tuple[str, tuple[str, ...]]] = []

    def iter_orders(spec, **_kwargs):
        calls.append((spec.date, tuple(spec.codes or ())))
        for code in spec.codes or ():
            if (spec.date, code) in {("2024-01-02", "000001"), ("2024-01-03", "300001")}:
                yield code, pd.DataFrame({"code": [code]})

    monkeypatch.setattr(snapshot_io, "iter_table_by_code", iter_orders)
    root = local_tmp / "rqdata"
    manifest = BatchManifest(local_tmp / "batch_manifest.jsonl")
    dates = scan_doris_l2_availability(
        cfg,
        instruments=pd.DataFrame({"code": ["000001", "300001"]}),
        manifest=manifest,
        root=root,
        dates=["2024-01-02", "2024-01-03"],
        force=False,
    )

    assert dates == ["2024-01-02", "2024-01-03"]
    assert calls == [
        ("2024-01-02", ("000001", "300001")),
        ("2024-01-03", ("000001", "300001")),
    ]
    saved = pd.concat(
        [pd.read_parquet(path) for path in sorted((root / "doris_l2_availability").rglob("*.parquet"))],
        ignore_index=True,
    )
    assert saved[["code", "date"]].to_dict("records") == [
        {"code": "000001", "date": "2024-01-02"},
        {"code": "300001", "date": "2024-01-03"},
    ]


def test_doris_scope_must_be_an_explicit_subset():
    instruments = pd.DataFrame({"code": ["000001", "000002", "300001"]})
    cfg = SimpleNamespace(
        raw={
            "universe": {
                "stocks": [{"code": "000001"}, {"code": "300001"}],
                "dates": ["2024-01-02"],
            }
        }
    )

    scoped, dates = _explicit_doris_scope(
        cfg,
        instruments=instruments,
        trading_dates=["2024-01-02", "2024-01-03"],
    )

    assert scoped["code"].tolist() == ["000001", "300001"]
    assert dates == ["2024-01-02"]


def test_doris_scope_rejects_implicit_full_market_discovery():
    cfg = SimpleNamespace(raw={"universe": {"exchange": "XSHE"}})
    with pytest.raises(ValueError, match="explicit universe.stocks and universe.dates"):
        _explicit_doris_scope(
            cfg,
            instruments=pd.DataFrame({"code": ["000001"]}),
            trading_dates=["2024-01-02"],
        )


def test_preflight_coverage_uses_l2_pit_core_denominator(local_tmp):
    output_root = local_tmp / "outputs"
    root = output_root / "anchors" / "raw" / "reference"
    for dataset, frame in {
        "doris_l2_availability": pd.DataFrame({"code": ["000001", "000002"], "date": ["2024-04-01", "2024-04-01"]}),
        "st_status": pd.DataFrame({"code": ["000001", "000002"], "date": ["2024-04-01", "2024-04-01"], "is_st": [False, True]}),
        "daily_price": pd.DataFrame({"code": ["000001"], "date": ["2024-04-01"], "total_turnover": [100.0], "volume": [10.0]}),
        "turnover": pd.DataFrame({"code": ["000001"], "date": ["2024-04-01"], "turnover_rate": [0.01]}),
        "market_cap": pd.DataFrame({"code": ["000001"], "date": ["2024-04-01"], "market_cap": [1e9]}),
    }.items():
        folder = root / dataset
        folder.mkdir(parents=True, exist_ok=True)
        frame.to_parquet(folder / "part.parquet", index=False)
    instruments = pd.DataFrame(
        {
            "code": ["000001", "000002"],
            "listed_date": ["1991-01-01", "1991-01-01"],
            "de_listed_date": ["", ""],
        }
    )
    cfg = SimpleNamespace(output_root=output_root, raw={"rqdata": {"min_listing_age_days": 60}})
    result = run_rqdata_preflight(cfg, records=[], instruments=instruments, min_coverage=0.95)
    coverage = result[result["gate"].str.startswith("coverage:")]
    assert coverage["passed"].all()
    assert set(coverage["value"]) == {1.0}


def test_date_chunking_and_code_conversion():
    assert month_chunks("2024-01-15", "2024-03-02") == [
        ("2024-01-15", "2024-01-31"),
        ("2024-02-01", "2024-02-29"),
        ("2024-03-01", "2024-03-02"),
    ]
    assert partition_date_chunks("2024-01-15", "2024-07-02", frequency="quarter") == [
        ("2024-01-15", "2024-03-31"),
        ("2024-04-01", "2024-06-30"),
        ("2024-07-01", "2024-07-02"),
    ]
    assert to_rq_code("000001") == "000001.XSHE"
    with pytest.raises(ValueError):
        to_rq_code("600000")
