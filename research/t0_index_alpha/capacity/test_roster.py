from datetime import date

import pytest

from . import usable_codes

OLD, NEW = "300114", "302132"
BEFORE = date(2025, 2, 14)
AFTER = date(2025, 2, 17)
RAW = ["000001", OLD, NEW, "600001", "688001"]


@pytest.mark.parametrize("day,active,stale", [(BEFORE, OLD, NEW), (AFTER, NEW, OLD)])
def test_effective_day(day, active, stale):
    codes = RAW.copy()
    kept = usable_codes(day, codes)
    assert codes == RAW
    assert kept == ("000001", active, "600001", "688001")
    assert usable_codes(day, kept) == kept
    for bad in (
        [stale],
        [active, active],
        [stale, stale, active],
        [active, stale, active],
    ):
        with pytest.raises(ValueError):
            usable_codes(day, bad)


@pytest.mark.parametrize(
    "bad",
    [
        [],
        ["000001"] * 2,
        ["600001.XSHE"],
        ["600001", "000001"],
        ["00001"],
        ["300１１４"],
        ["900000"],
        [True],
        ["303001"],
        ["300114", "302132", "??"],
    ],
)
def test_reject_unknown_or_unordered(bad):
    with pytest.raises(ValueError):
        usable_codes(BEFORE, bad)


@pytest.mark.parametrize(
    "day", [date(2025, 10, 1), date(2025, 2, 16), date(2023, 12, 29), None]
)
def test_reject_date(day):
    with pytest.raises(ValueError):
        usable_codes(day, RAW)


def _fixture(tmp_path, monkeypatch):
    from hashlib import sha256

    from . import roster as r
    from .day_source import encode

    root = tmp_path / "parent"
    root.mkdir()
    for day in r.DECISIONS:
        body = encode(
            {
                "date": str(day),
                "prior_date": str(r.previous_day(day)),
                "scope": "prior_session_reference",
                "source_sha256": "a" * 64,
                "codes": RAW,
            }
        )
        (root / (str(day) + ".json")).write_bytes(body)
        monkeypatch.setitem(
            r.PINS,
            str(day),
            (sha256(body).hexdigest(), "a" * 64, r.codes_digest(RAW), len(RAW)),
        )
    return r, root


def test_parent_and_child_daily_identity(tmp_path, monkeypatch):
    from hashlib import sha256

    from .day_source import encode

    r, root = _fixture(tmp_path, monkeypatch)
    d, e, *_ = r.DECISIONS
    path = root / (str(d) + ".json")
    a = r.derive(root, d)
    assert a["codes"] == [c for c in RAW if c != NEW]
    b = r.derive(root, e)
    assert a["codes_sha256"] == b["codes_sha256"]
    assert a["dated_sha256"] != b["dated_sha256"]
    original = path.read_bytes()
    for raw in [
        (root / (str(e) + ".json")).read_bytes(),
        original.replace(b"600001", b"600002"),
        original.replace(b"600001", b"000001"),
    ]:
        path.write_bytes(raw)
        with pytest.raises(ValueError):
            r.derive(root, d)
    path.write_bytes(original)
    with pytest.raises(ValueError):
        r.derive(root, date(2025, 10, 1))
    out = tmp_path / "out"
    seed = [
        {"code": OLD, "exchange": "XSHE", "shares": 100},
        {"code": "600001", "exchange": "XSHG", "shares": 0},
    ]
    for bad in (
        [{**seed[0], "exchange": "XSHG"}],
        [{**seed[0], "code": NEW}],
        [{**seed[0], "code": "600002", "exchange": "XSHG"}],
        seed * 2,
    ):
        with pytest.raises(ValueError):
            r.coverage(d, a["codes"], bad)
    monkeypatch.setattr(r, "load_initial", lambda *_: {"rows": seed})
    monkeypatch.setattr(r, "COUNTS", (2, 1))
    later = root / (str(e) + ".json")
    future = later.read_bytes()
    later.write_bytes(b"poison")
    with pytest.raises(ValueError):
        r.publish(root, tmp_path / "init", out)
    first = out / (str(d) + ".json")
    assert first.read_bytes() == encode(a)
    pin = sha256(first.read_bytes()).hexdigest()
    assert r.load_usable(root, out, d, pin) == tuple(a["codes"])
    later.write_bytes(future)
    stat = first.stat().st_mtime_ns
    report = r.publish(root, tmp_path / "init", out).read_bytes()
    assert r.publish(root, tmp_path / "init", out).read_bytes() == report
    assert first.stat().st_mtime_ns == stat and b'"codes"' not in report
    first.write_bytes(encode(b))
    with pytest.raises(ValueError):
        r.load_usable(root, out, d, pin)
    with pytest.raises(ValueError):
        r.load_usable(root, out, d, sha256(encode(b)).hexdigest())


def test_whole_raw_stream_before_filter(tmp_path, monkeypatch):
    r, _ = _fixture(tmp_path, monkeypatch)
    d = r.DECISIONS[0]
    rows = [
        {
            "date": str(d),
            "code": c,
            "exchange": "XSHG" if c.startswith("6") else "XSHE",
            "decision_ns": 32,
            "score": i,
        }
        for i, c in enumerate(RAW)
    ]
    assert r.bind_batch(d, RAW, 32, iter(rows)) == (rows[0], rows[1], rows[3], rows[4])
    for bad in (
        rows[:-1],
        rows + [rows[-1]],
        rows[:2] + rows[3:],
        list(reversed(rows)),
    ):
        with pytest.raises(ValueError):
            r.bind_batch(d, RAW, 32, bad)
    for key, value in [
        ("date", "2024-09-26"),
        ("exchange", "XSHG"),
        ("code", OLD),
        ("decision_ns", 31),
    ]:
        with pytest.raises(ValueError):
            r.bind_batch(d, RAW, 32, [*rows[:2], {**rows[2], key: value}, *rows[3:]])
    with pytest.raises(ValueError):
        r.bind_batch(d, RAW[:-1], 32, rows[:-1])
    with pytest.raises(ValueError):
        r.bind_batch(d, ["000002", *RAW[1:]], 32, rows)
