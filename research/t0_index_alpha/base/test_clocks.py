"""Same parser and projection as the protected gateway. All payloads are synthetic."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from snapshot.page_processing import process_code_range_payload

from . import clocks as c
from . import flow_gate as g
from .test_flow import CODE, DAY, material, payload


def fake(spec, metrics, **kwargs):
    assert spec.date == DAY and kwargs["arrow_threads"] == 4
    if CODE not in spec.codes:
        return {}
    if spec.table == "snapshot":
        rows = [
            ("09:30:00", "09:30:01"),
            ("09:34:00", "09:35:03.005"),
            ("09:34:59", "09:35:03.005"),
            ("09:35:04", "09:35:06"),
        ]
    else:
        assert spec.codes == (CODE,)
        rows = [("09:34:59", "09:35:03.005")]
    raw = "".join(f"{CODE}\t{DAY} {x}\t{DAY} {y}\n" for x, y in rows).encode()
    metrics.retained_rows = metrics.read_rows = len(rows)
    metrics.bytes_read = len(raw)
    metrics.query_count = 1
    return process_code_range_payload(raw, spec, arrow_frames=True).frames


def test_no_offset_and_units():
    s = DAY + " 09:34:59.123456"
    expected = (9 * 3600 + 34 * 60 + 59) * c.NS + 123456000
    raw = pa.chunked_array([[s, None]])
    assert c.times(raw, DAY).tolist() == [expected, np.iinfo("int64").min]
    assert c.times(raw.cast(pa.timestamp("ns")), DAY)[0] == expected
    with pytest.raises(ValueError, match="naive"):
        c.times(pa.chunked_array([[s + "Z"]]), DAY)
    with pytest.raises(ValueError, match="precision"):
        c.times(raw.cast(pa.timestamp("us")), DAY)


def test_stale_equal_and_missing():
    frame = pd.DataFrame(
        {
            "code": list("abcdef"),
            "e": [c.END - 2 * c.NS] * 6,
            "r": [
                c.DECISION + 1,
                c.END - 2 * c.NS,
                c.END - 3 * c.NS,
                c.DECISION,
                np.iinfo("int64").min,
                86400 * c.NS + 1,
            ],
        }
    )
    result = c.compare(frame, pd.Index(list("abcdegh")))
    assert result["visible_codes"] == 1 and result["flow_without_frame"] == 2
    assert result["last_receive_age_ms"]["min"] == 0 and result["fresh_6s"] == 0
    assert [
        result["all"][k] for k in ("equal", "negative", "late", "other_date", "null")
    ] == [1, 1, 2, 1, 1]
    assert c.compare(frame.drop(3), pd.Index(["d"]))["latest_event_age_ms"] is None


def test_boundaries_and_lag():
    lag = c.lag_summary(
        np.zeros(3, dtype=np.int64), np.array([60 * c.NS - 1, 60 * c.NS, 60 * c.NS + 1])
    )
    assert lag["delay_ge_60s"] == 2 and lag["bins"][15] == 2
    with pytest.raises(ValueError, match="isolated"):
        c.run_day("2025-10-01", Path("."), Path("."), "bad", fake)


def prepare(tmp_path, monkeypatch):
    monkeypatch.setitem(c.BOARDS, "main", (0, 3))
    monkeypatch.delitem(c.BOARDS, "growth")
    source = tmp_path / "input" / DAY
    out = tmp_path / "run" / DAY

    def stub(spec, metrics, **kwargs):
        rows = material()[spec.table]
        metrics.retained_rows = metrics.read_rows = len(rows)
        return payload(spec, rows)

    identity = {
        "revision": c.PRIOR,
        "gateway_sha256": c.sha(Path(c.io.__file__).read_bytes()),
    }
    g.run_day(DAY, source, identity, stub, float("inf"))
    monkeypatch.setitem(c.PINS, DAY, c.sha((source / "audit.json").read_bytes()))
    return source, out


def test_board_restart(tmp_path, monkeypatch):
    source, out = prepare(tmp_path, monkeypatch)
    publish = c.publish

    def fail(path, data):
        if path.name == "audit.json":
            raise InterruptedError
        publish(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(c, "publish", fail)
        with pytest.raises(InterruptedError):
            c.run_day(DAY, source, out, "test", fake)
    assert not (out / "audit.json").exists()

    def forbidden(*args, **kwargs):
        pytest.fail("repeated query")

    digest = c.run_day(DAY, source, out, "test", forbidden)
    assert c.run_day(DAY, source, out, "test", forbidden) == digest
    board = json.loads((out / "audit.json").read_bytes())["boards"]["main"]
    snap = board["snapshot"]
    assert snap["latest_event_age_ms"]["min"] == 6000
    assert snap["last_receive_age_ms"]["min"] == 1995
    assert snap["last_receive_worst_event_age_ms"]["min"] == 65000
    assert (
        snap["last_receive_tied_codes"] == snap["same_code_r_multi_event_groups"] == 1
    )
    assert snap["all"]["late"] == 1 and snap["opening"]["late"] == 0
    assert board["flow"]["at_decision"] == 1
    assert board["minute_probe"]["order"]["r_shared_with_other_sources"] == 1
    assert board["gateway"]["query_count"] == 4
    (source / "main" / "0.parquet").write_bytes(b"bad")
    with pytest.raises(ValueError, match="panel digest"):
        c.run_day(DAY, source, out, "test", forbidden)


def test_chain_reject_before_query(tmp_path, monkeypatch):
    source, out = prepare(tmp_path, monkeypatch)
    path = source / "main" / "0.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="flow chain"):
        c.run_day(DAY, source, out, "test", lambda *a, **kw: pytest.fail("query"))
