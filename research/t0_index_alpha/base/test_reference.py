"""Synthetic daily master and raw gateway payloads. No client or credentials needed."""

import pandas as pd
import pytest
from snapshot.page_processing import process_code_range_payload

from . import reference as ref

DAY = ref.DAYS[0]


def master(table, *, day, lower, upper, exchange, columns, timeout_s, telemetry):
    assert (
        day in ref.PRIOR.values()
        and table == "instrument_daily"
        and columns == ref.MASTER
    )
    assert (lower, upper) in ref.RANGES[exchange] and timeout_s == 20
    candidates = {
        "600000": ["600001"],
        "688000": ["688001"],
        "000000": ["000001", "000002", "000003", "000004"],
        "300000": ["301001"],
    }[lower]
    rows = [
        (
            c + "." + exchange,
            day,
            exchange,
            "Suspended" if c == "000002" else "Active",
            "2024-09-30" if c == "000003" else "2010-02-02",
            "2024-09-23" if c == "000004" else "0000-00-00",
        )
        for c in candidates
    ]
    telemetry(
        {
            "status": "complete",
            "retained_rows": len(rows),
            "bytes_read": 10,
            "seconds": 0.2,
        }
    )
    return pd.DataFrame(rows, columns=columns)


def fail(*args, **kwargs):
    pytest.fail("unexpected read")


def load(spec, metrics, **kwargs):
    assert (
        spec.date in ref.DAYS
        and spec.table == "snapshot"
        and tuple(spec.columns) == ref.FIELDS
    )
    assert kwargs["arrow_threads"] == 4 and kwargs["query_timeout_seconds"] == 20
    assert not {"000003", "000004", "600001", "688001"}.intersection(spec.codes)
    metrics.query_count = 1
    if "000001" not in spec.codes:
        return {}
    rows = [
        ("09:34:48", "09:34:49", 10),
        ("09:35:02", "09:35:04", 10),
        ("09:35:04", "09:35:05", 10.01),
    ]
    data = "".join(
        f"000001\t{spec.date} {e}\t{spec.date} {r}\t{b}\t10.02\t100\t200\n"
        for e, r, b in rows
    ).encode()
    metrics.retained_rows = metrics.read_rows = len(rows)
    metrics.bytes_read = len(data)
    return process_code_range_payload(data, spec, arrow_frames=True).frames


def test_four_days_and_reentry(tmp_path):
    pin = ref.freeze(tmp_path, "rev", master)
    assert ref.freeze(tmp_path, "rev", fail) == pin
    lists = ref.frozen(tmp_path, "rev", pin)
    assert list(lists) == list(ref.DAYS)
    for day, codes in lists.items():
        assert codes == ["000001", "000002", "301001", "600001", "688001"]
        u = ref.read(tmp_path / "universe" / (day + ".json"))
        assert set(u) == {"scope", "date", "prior_date", "source_sha256", "codes"}
        assert (
            u["scope"] == "prior_session_reference"
            and u["prior_date"] == ref.PRIOR[day]
        )
    digest = ref.audit(tmp_path, "rev", pin, load)
    assert ref.audit(tmp_path, "rev", pin, fail) == digest
    for boards in ref.read(tmp_path / "audit.json")["days"].values():
        b = boards["sz_main"]
        assert b["total"] == 2 and b["raw_absent"] == 1 and b["04"]["no_frame"] == 1
        assert b["04"]["path_valid3"] == b["05"]["path_valid3"] == 1
        assert (
            b["bbo_changed"] == b["price_changed"] == b["new_frame"] == 1
            and not b["size_changed"]
        )
        assert boards["growth"]["05"]["no_frame"] == 1
    path = tmp_path / "bbo" / DAY / "sz_main.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="mismatch"):
        ref.audit(tmp_path, "rev", pin, fail)


def test_strict_contract(tmp_path):
    assumed = pytest.importorskip("research.t0_index_alpha.exec.assumed")
    ref.freeze(tmp_path, "rev", master)
    path = tmp_path / "universe" / (DAY + ".json")
    with pytest.raises(ValueError, match="universe identity"):
        assumed.universe(DAY, path, ref.digest(path))


def test_last_day_tamper_prevents_first_quote(tmp_path):
    pin = ref.freeze(tmp_path, "rev", master)
    path = tmp_path / "universe" / (ref.DAYS[-1] + ".json")
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="partition pin"):
        ref.audit(tmp_path, "rev", pin, fail)
    with pytest.raises(ValueError, match="isolated"):
        ref.fetch_quotes("2025-10-01", ("000001",), fail)
    with pytest.raises(ValueError, match="reference day"):
        ref.fetch_master("2024-09-30", {}, fail)


def test_crash_after_first_day(tmp_path):
    def stop(table, **kw):
        if kw["day"] == DAY:
            raise RuntimeError
        return master(table, **kw)

    with pytest.raises(RuntimeError):
        ref.freeze(tmp_path, "rev", stop)
    assert not (tmp_path / "roster.json").exists()

    def resume(table, **kw):
        assert kw["day"] != ref.PRIOR[DAY]
        return master(table, **kw)

    assert ref.freeze(tmp_path, "rev", resume) == ref.freeze(tmp_path, "rev", fail)


def sample(rows):
    data = [
        dict(
            zip(
                ref.FIELDS,
                ["000001", DAY + " " + e, DAY + " " + r, str(b), "11", str(q), "1"],
                strict=True,
            )
        )
        for e, r, b, q in rows
    ]
    return ref.decode(
        {"date": DAY, "rows": data, "gateway": {"retained_rows": len(rows)}},
        DAY,
        ["000001"],
    )


def test_poison_and_boundaries():
    codes = ["000001", "000002"]
    base = [("09:34:48", "09:34:49", 10, 1), ("09:34:59", "09:35:04", 10, 2)]
    x = ref.compare(sample(base), codes)
    assert x["04"]["path_valid6"] == 1 and not x["04"]["fresh3"]
    later = base + [
        ("09:35:03", "09:35:04.000000001", 10, 0),
        ("09:35:04", "09:35:05.000000001", 10, 5),
    ]
    y = ref.compare(sample(later), codes)
    assert (
        x["04"] == y["04"]
        and not y["05"]["valid"]
        and y["lost_valid"] == 1
        and y["late_rows"] == 1
    )
    for bid, qty in [(0, 1), (11, 1), (10.001, 1), (10, 0.5)]:
        assert not ref.compare(sample([("09:35:02", "09:35:03", bid, qty)]), codes)[
            "04"
        ]["valid"]
    with pytest.raises(ValueError, match="bounds"):
        sample([("09:35:05", "09:35:06", 10, 1)])


def test_predecessor_conflicts_and_missing():
    codes = ["000001"]
    rows = [("09:34:48", "09:34:49.001", 10, 1), ("09:35:02", "09:35:03", 10, 1)]
    result = ref.compare(sample(rows), codes)
    assert not result["04"]["predecessor"] and result["05"]["ordered_valid_path"] == 1
    duplicate = ref.compare(sample(rows + rows[-1:]), codes)["04"]
    assert (
        duplicate["latest_same"] == 1
        and not duplicate["latest_conflict"]
        and not duplicate["valid"]
    )
    conflict = ref.compare(sample(rows + [("09:35:02", "09:35:03", 10, 3)]), codes)[
        "05"
    ]
    assert (
        conflict["conflict_groups"] == 1
        and conflict["latest_conflict"] == 1
        and not conflict["fresh3"]
    )
    assert not ref.compare(sample(rows + [("09:34:59", "09:35:04", 10, 1)]), codes)[
        "05"
    ]["ordered_valid_path"]
    assert (
        ref.compare(sample([("09:35:02", "09:35:02", 10, 1)]), codes)["05"]["no_frame"]
        == 1
    )
