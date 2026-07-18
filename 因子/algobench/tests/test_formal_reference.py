from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from algobench.formal_reference import (
    FORMAL_L1_DATASET_COLUMNS,
    FORMAL_UNIVERSE_COLUMNS,
    load_formal_dates,
    load_formal_universe,
)


DAY1 = "2020-01-02"
DAY2 = "2020-01-03"
FETCHED_AT = "2026-07-17T01:00:00+00:00"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _write_dataset(
    output_root: Path,
    dataset: str,
    rows: list[dict[str, object]],
) -> dict[str, object]:
    columns = list(FORMAL_L1_DATASET_COLUMNS[dataset])
    prepared: list[dict[str, object]] = []
    for values in rows:
        row = {column: pd.NA for column in columns}
        row.update(
            {
                "source": dataset,
                "provider": "DorisL1",
                "schema_version": "l1-v1",
                "fetched_at": FETCHED_AT,
                **values,
            }
        )
        prepared.append(row)
    frame = pd.DataFrame(prepared, columns=columns)
    path = (
        output_root
        / "anchors"
        / "raw"
        / "reference"
        / dataset
        / f"{dataset}.parquet"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False)
    dates = pd.to_datetime(frame.get("date", pd.Series(dtype=str)), errors="coerce")
    return {
        "abnormal_values": 0,
        "batch_key": f"{dataset}__synthetic",
        "content_sha256": _sha256(path),
        "dataset": dataset,
        "date_max": dates.max().date().isoformat() if dates.notna().any() else "",
        "date_min": dates.min().date().isoformat() if dates.notna().any() else "",
        "duplicate_primary_keys": 0,
        "error": "",
        "fetched_at": FETCHED_AT,
        "path": str(path.resolve()),
        "provider": "DorisL1",
        "rows": len(frame),
        "schema_version": "l1-v1",
        "status": "fetched",
    }


def _write_reference_cache(
    output_root: Path,
    *,
    instruments: list[dict[str, object]] | None = None,
    st_status: list[dict[str, object]] | None = None,
) -> None:
    records = [
        _write_dataset(
            output_root,
            "trading_calendar",
            [{"date": DAY1}, {"date": DAY2}, {"date": "2020-02-03"}],
        )
    ]
    if instruments is not None:
        records.append(_write_dataset(output_root, "instruments", instruments))
    if st_status is not None:
        records.append(_write_dataset(output_root, "st_status", st_status))
    manifest = (
        output_root
        / "anchors"
        / "raw"
        / "reference"
        / "batch_manifest.jsonl"
    )
    manifest.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )


def _instrument(
    code: str,
    *,
    listed: str = "2010-01-01",
    delisted: str = "",
    exchange: str = "XSHE",
    security_type: str = "CS",
) -> dict[str, object]:
    suffix = "XSHE" if exchange == "XSHE" else "XSHG"
    return {
        "code": code,
        "rq_code": f"{code}.{suffix}",
        "symbol": code,
        "exchange": exchange,
        "security_type": security_type,
        "board_type": "GEM" if code.startswith("3") else "MainBoard",
        "special_type": "Normal",
        "status": "Active",
        "listed_date": listed,
        "de_listed_date": delisted,
    }


def test_formal_dates_use_l1_calendar_without_any_availability_directory(
    tmp_path: Path,
) -> None:
    output_root = tmp_path / "algobench"
    _write_reference_cache(output_root)
    cfg = SimpleNamespace(output_root=output_root)

    dates = load_formal_dates(
        cfg,
        start_date="2020-01-01",
        end_date="2020-01-31",
    )

    assert dates == [DAY1, DAY2]
    assert not (
        output_root
        / "anchors"
        / "raw"
        / "reference"
        / "doris_l2_availability"
    ).exists()


def test_formal_universe_applies_daily_l1_eligibility_and_st_rules(
    tmp_path: Path,
) -> None:
    output_root = tmp_path / "algobench"
    instruments = [
        _instrument("000001"),
        _instrument("000002", listed=DAY2),
        _instrument("000003", delisted=DAY1),
        _instrument("000005"),
        _instrument("300001"),
        _instrument("600000", exchange="XSHG"),
        _instrument("159001", security_type="ETF"),
        _instrument("200001"),
        _instrument("12345"),
        _instrument("300002", listed="2020-01-04"),
        _instrument("000004", delisted="2020-01-01"),
    ]
    st_status = [
        {"code": "000001", "date": DAY1, "is_st": False},
        {"code": "000001", "date": DAY2, "is_st": True},
        {"code": "000002", "date": DAY2, "is_st": False},
        {"code": "000003", "date": DAY1, "is_st": False},
        {"code": "300001", "date": DAY1, "is_st": False},
        {"code": "300001", "date": DAY2, "is_st": False},
    ]
    _write_reference_cache(
        output_root,
        instruments=instruments,
        st_status=st_status,
    )
    cfg = SimpleNamespace(output_root=output_root)

    universe = load_formal_universe(cfg, [DAY1, DAY2])

    assert list(universe.columns) == list(FORMAL_UNIVERSE_COLUMNS)
    assert universe[["date", "code"]].values.tolist() == [
        [DAY1, "000001"],
        [DAY1, "000003"],
        [DAY1, "000005"],
        [DAY1, "300001"],
        [DAY2, "000001"],
        [DAY2, "000002"],
        [DAY2, "000005"],
        [DAY2, "300001"],
    ]
    assert universe["exchange"].eq("XSHE").all()
    assert universe["security_type"].eq("CS").all()
    assert universe["code"].str.fullmatch(r"[03]\d{5}").all()
    by_key = universe.set_index(["date", "code"])
    assert bool(by_key.loc[(DAY2, "000001"), "is_st"]) is True
    assert pd.isna(by_key.loc[(DAY1, "000005"), "is_st"])
    assert not universe.duplicated(["date", "code"]).any()
