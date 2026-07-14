from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pandas as pd

from algobench.config import load_config
from algobench.litepanel import LITE_PANEL_COLUMNS, build_lite_stock_day, build_litepanel


def test_lite_stock_day_from_synthetic_events():
    ev = _synthetic_events("000001", "2024-01-02")
    row = build_lite_stock_day(ev, code="000001", date="2024-01-02")

    assert len(row) == 1
    assert list(row[["code", "date"]].iloc[0]) == ["000001", "2024-01-02"]
    assert set(["kx__otr_day", "kx__short_cancel_lt_1s", "ccp__mess", "ccp__can", "lite__avg_order_size"]).issubset(row.columns)
    assert float(row["kx__otr_day"].iloc[0]) > 0
    assert float(row["kx__short_cancel_lt_1s"].iloc[0]) > 0
    assert float(row["lite__message_count"].iloc[0]) > 0


def test_litepanel_skips_existing_output_by_default():
    with _tmp_root() as root:
        cfg = _cfg(root, stocks=["000001"], dates=["2024-01-02"])
        calls = {"n": 0}

        def loader(code: str, date: str, _cfg):
            calls["n"] += 1
            return _synthetic_events(code, date)

        first = build_litepanel(cfg, event_loader=loader)
        second = build_litepanel(cfg, event_loader=loader)

        assert calls["n"] == 1
        assert first.output_path.exists()
        assert second.run_notes[0]["status"] == "skipped"
        assert list(pd.read_parquet(first.output_path).columns) == LITE_PANEL_COLUMNS


def test_litepanel_records_errors_without_stopping_batch():
    with _tmp_root() as root:
        cfg = _cfg(root, stocks=["000001", "000002"], dates=["2024-01-02"])

        def loader(code: str, date: str, _cfg):
            if code == "000001":
                raise FileNotFoundError(f"missing {code} {date}")
            return _synthetic_events(code, date)

        result = build_litepanel(cfg, event_loader=loader, force=True)
        by_code = result.panel.set_index("code")

        assert by_code.loc["000001", "litepanel_status"] == "error"
        assert by_code.loc["000002", "litepanel_status"] == "ok"
        assert result.output_path.exists()
        assert result.manifest_path.exists()


@contextmanager
def _tmp_root():
    root = Path(__file__).with_name("_tmp_litepanel")
    if root.exists():
        _remove_tree(root)
    root.mkdir()
    try:
        yield root
    finally:
        _remove_tree(root)


def _cfg(root: Path, *, stocks: list[str], dates: list[str]):
    rows = "\n".join(f'    - {{code: "{code}", stratum: test, board: "00"}}' for code in stocks)
    days = "\n".join(f'    - "{date}"' for date in dates)
    config = root / "wide.yaml"
    config.write_text(
        f"""
paths:
  dataset_root: E:/rql2_tick_20240102_20260622
  output_root: {root.as_posix()}/outputs
  lowlat_src: ../lowlat/src
  snapshot_src: ../../lv2_snapshot_workspace/src
runtime:
  price_scale: 10000
  time_bucket_s: 1
  continuous_only: true
  skip_existing: true
  max_stock_day_seconds: 120
universe:
  stocks:
{rows}
  dates:
{days}
litepanel:
  skip_existing: true
  max_stock_day_seconds: 120
  continuous_only: true
methods:
  enabled: [m1_ee, m2_kx, m3_ccp]
  m1_ee:
    fast_window_s: 1
    link_window_s: 1
    require_same_channel: true
  m2_kx:
    otr_bucket_s: 600
    short_life_thresholds_s: [1, 10]
    burst_window_s: 5
    burst_min_moves: 30
    fade_window_s: 1
  m3_ccp:
    bucket_s: 60
    near_bbo_ticks: 10
    fast_window_s: 1
    resp_window_s: 1
    sruns_link_window_ms: 1000
    sruns_qty_tol: 0.0
    sruns_abs_qty_tol_lots: 0
    sruns_abs_qty_tol_min_lots: 0
    sruns_price_band_ticks:
    sruns_require_same_channel: false
    run_min_len_msg: 2
    flick_sub_bucket_s: 1
eval:
  physics: {{}}
  stability: {{}}
  scorecard: {{}}
""".lstrip(),
        encoding="utf-8",
    )
    return load_config(config)


def _remove_tree(path: Path) -> None:
    if not path.exists():
        return
    for child in sorted(path.rglob("*"), reverse=True):
        if child.is_file():
            child.unlink()
        else:
            child.rmdir()
    path.rmdir()


def _synthetic_events(code: str, date: str) -> pd.DataFrame:
    rows = [
        _row(1, "09:30:00.000", "order", "B", 10000, 1000, 1, code),
        _row(2, "09:30:00.100", "order", "S", 10010, 1000, 2, code),
        _row(3, "09:30:00.200", "cancel", "", 0, 1000, 1, code),
        _row(4, "09:30:00.250", "order", "B", 10000, 1000, 3, code),
        _row(5, "09:30:00.400", "cancel", "", 0, 1000, 3, code),
        _row(6, "09:30:01.000", "order", "B", 10010, 1000, 4, code),
        _trade(7, "09:30:01.020", 4, 2, 500, 10010, code),
        _row(8, "09:30:02.000", "order", "S", 10020, 1000, 5, code),
        _row(9, "09:30:02.200", "cancel", "", 0, 1000, 5, code),
        _row(10, "09:30:02.300", "order", "S", 10020, 1000, 6, code),
        _row(11, "09:30:02.500", "cancel", "", 0, 1000, 6, code),
    ]
    ev = pd.DataFrame(rows)
    ev["ts"] = pd.to_datetime(date + " " + ev["time"])
    ev = ev.drop(columns=["time"])
    ev["phase"] = "cont"
    ev["event_pos"] = range(len(ev))
    return ev


def _row(seq: int, time: str, etype: str, side: str, price: int, qty: int, order_id: int, code: str) -> dict[str, object]:
    return {
        "channel_no": 1,
        "seq": seq,
        "time": time,
        "etype": etype,
        "code": code,
        "side": side,
        "price_tick": price,
        "qty": qty,
        "order_id": order_id if etype != "trade" else 0,
        "bid_id": 0,
        "ask_id": 0,
        "ord_type": "L" if etype == "order" else "",
    }


def _trade(seq: int, time: str, bid_id: int, ask_id: int, qty: int, price: int, code: str) -> dict[str, object]:
    row = _row(seq, time, "trade", "", price, qty, 0, code)
    row["bid_id"] = bid_id
    row["ask_id"] = ask_id
    return row
