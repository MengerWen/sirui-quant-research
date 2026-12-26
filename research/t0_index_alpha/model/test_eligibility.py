import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from . import eligibility as e

DAY = e.DAYS[0]


def sample():
    codes = [f"{i:06}" for i in range(1, 23)] + ["300001"]
    return codes, [
        {"code": k, "scores": {"D": float(i), "T": -i}, "inventory": 0} for i, k in enumerate(codes)
    ]


def test_pre_pool_before_inventory_and_cutoff():
    ids, rows = sample()
    basket = pd.DataFrame({"code": ids[:-1], "weight": 1 / 22, "prev_close": 10.0})
    rows[-1]["inventory"] = 100
    basket.loc[0, "prev_close"] = 0
    rows[1]["scores"]["T"] = None
    result = e.picks(basket, rows)
    assert result["D"]["top5"] == ["000022", "000021"]
    assert result["common_D"]["top5"] == ["000022"]
    assert result["common_T"]["top5"] == ["000003"]
    assert len(result["D"]["pool"]) == 21
    for r in rows:
        r["inventory"] = 999
    assert result == e.picks(basket, list(reversed(rows)))
    basket.loc[21, "weight"] = 0
    assert e.picks(basket, rows)["D"]["head"] == ["000021"]


def test_tie_by_exchange_index_and_null():
    ids, rows = sample()
    basket = pd.DataFrame({"code": ids, "weight": 1 / 23, "prev_close": 10.0})
    for r in rows:
        r["scores"]["D"] = 0
    rows[0]["scores"]["D"] = None
    p = e.picks(basket, list(reversed(rows)))["D"]
    assert p["top5"] == ["000002", "000003"]
    assert e.digests(p)["top5_sha256"] == e.sha(b'["000002","000003"]')
    assert e.digests(p)["order_sha256"] == e.sha(b"000002\n000003")


def test_mixed_group_rejected_before_body():
    buf = pa.BufferOutputStream()
    pq.write_table(pa.table({"date": [DAY, "2025-10-01"]}), buf)
    meta = pq.read_metadata(pa.BufferReader(buf.getvalue()))

    class Reader:
        def footer(self, name):
            return {"etag": e.ETAG, "footer_sha256": "abc"}, b"", meta

        def part(self, *args):
            pytest.fail("sealed group read")

    with pytest.raises(ValueError, match="mixed"):
        e.roster(Reader(), {"etag": e.ETAG, "footer_sha256": "abc"})


def test_reentry_with_detached_pin(tmp_path):
    def read():
        return {"days": {d: [] for d in e.DAYS}}

    def deny():
        pytest.fail("source reopened")

    a, pin = e.cache(tmp_path, None, read)
    assert e.cache(tmp_path, pin, deny) == (a, pin)
    (tmp_path / "projection.json").write_bytes(b"{}")
    with pytest.raises(ValueError):
        e.cache(tmp_path, pin, deny)


def test_retirement_and_calendar_isolation():
    data = pd.DataFrame(
        [
            (d, k, 10.0, r)
            for d in e.DAYS
            for k, r in [("000001", "2024-09-24"), ("000002", d), ("000003", None)]
        ],
        columns=["date", "code", "prev_close", "de_listed_date"],
    )
    result = e.local_sources().pool(data, data[["date", "code"]])
    assert set(result.code) == {"000002", "000003"} and result.weight.eq(0.5).all()
    assert e.sources.DAYS != e.DAYS


def test_sparse_roster_to_native_boundary(monkeypatch):
    buf = pa.BufferOutputStream()
    days = [*e.DAYS, "2025-10-01"]
    pq.write_table(
        pa.table({"date": days, "code": ["000001"] * 5, "csi2000": [True] * 5}), buf, row_group_size=4
    )
    raw = buf.getvalue().to_pybytes()
    meta = pq.read_metadata(pa.BufferReader(raw))
    trailer = raw[-(meta.serialized_size + 8) :]
    identity = {"etag": e.ETAG, "footer_sha256": e.sha(trailer), "bytes": len(raw)}

    class Reader:
        def footer(self, name):
            return identity, trailer, meta

        def part(self, obj, start, stop):
            assert stop <= meta.row_group(1).column(0).dictionary_page_offset
            return raw[start:stop]

    members = e.roster(Reader(), identity)
    assert set(members.date) == set(e.DAYS)

    def native(argv, **kw):
        assert list(map(float, kw["input"].split())) == [1.0, 10.0, 2.0]
        return "1 1 0"

    monkeypatch.setattr(e.gate.subprocess, "check_output", native)
    rows = [
        {"code": "000001", "scores": {"D": 2.0, "T": 2.0}},
        {"code": "300001", "scores": {"D": 5.0, "T": 5.0}},
    ]
    report, _ = e.audit(
        DAY,
        {
            "members": members.loc[members.date.eq(DAY), "code"],
            "daily": 2,
            "active": [["000001", 1.0, 10.0]],
            "scores": rows,
            "w9_outside_D": 0,
            "score_sha256": "f" * 64,
        },
        "rank",
    )
    assert report["counts"]["w9_nonmember"] == 1
    assert report["ranks"]["D"]["head"] == 1
