"""Historical producer differential on isolated synthetic input tables."""

import ast
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from types import CodeType, FunctionType

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from . import factor_check as f


def original(frame):
    # Compile only the unmodified function at its pinned Git object. The module
    # entry point and its production I/O are never imported.
    file = f"{f.e.HISTORY}:因子/algobench/native/d5_twoway_ledger/sz_native/prepare_sz.py"
    root = Path(__file__).resolve().parents[3]
    assert subprocess.check_output(["git", "rev-parse", file], cwd=root, text=True).strip() == f.BLOB
    tree = ast.parse(subprocess.check_output(["git", "show", file], cwd=root))
    (func,) = [x for x in tree.body if isinstance(x, ast.FunctionDef) and x.name == "stock_days"]
    dates = list(f.e.DAYS)
    cal = sorted(frame.date.unique())
    daily = frame.assign(
        market="szse",
        open=1.0,
        volume=1.0,
        limit_up=11.0,
        limit_down=9.0,
        circulation_a=10.0,
        total_turnover=frame.code.astype(float) + 100,
        de_listed_date=None,
    )
    roster = frame.loc[frame.date.isin(dates), ["date", "code"]].assign(
        csi2000=True, industry="", industry_asof=""
    )
    inds = pd.DataFrame(
        {
            "code": [f"{i:06}" for i in range(1, 32)],
            "industry": list(map(str, range(31))),
            "mode": "historical",
        }
    )
    blobs = {"roster.parquet": roster, "ref/industry": inds}
    for m in f.MONTHS:
        blobs[m] = daily[daily.date.str.startswith(m)]
    blobs["empty"] = daily.iloc[:0]
    # The original asserts exactly 17 manifest slots. Empty fixtures add no observations.
    files = [{"month": m, "path": m, "bytes": 1, "sha256": ""} for m in f.MONTHS] + [
        {"month": f.MONTHS[0], "path": "empty", "bytes": 1, "sha256": ""}
    ] * 12
    docs = {
        "n05/summary.json": {
            "objects": [
                {
                    "path": "roster.parquet",
                    "sha256": "c09bb633bf91d95d7f7ef64c121e592ca4c46cb869886880701e4aad7dde347b",
                }
            ]
        },
        "daily/manifest.json": {"files": files},
        "ref/manifest.json": {
            "files": [{"kind": "industry", "snapshot_date": "2024-05-01", "path": "industry", "sha256": ""}]
        },
    }
    ns = {
        "pd": pd,
        "np": np,
        "N05": "n05/",
        "DAILY": "daily/",
        "REF": "ref/",
        "FIRST": dates[0],
        "LAST": dates[-1],
        "PurePosixPath": PurePosixPath,
        "ThreadPoolExecutor": ThreadPoolExecutor,
        "require": f.require,
        "doc": lambda key, pin: docs[key],
        "fetch": lambda key, pin: [key],
        "table": lambda b, cols, **kw: pa.Table.from_pandas(
            blobs[b[0]][cols], preserve_index=False, nthreads=1
        ),
        "read_g2": lambda *args: [],
    }
    compiled = compile(ast.Module(body=[func], type_ignores=[]), file, "exec")
    (code,) = [c for c in compiled.co_consts if isinstance(c, CodeType) and c.co_name == "stock_days"]
    stock_days = FunctionType(code, ns)
    risk = pd.DataFrame({"old_settle": 1.0, "settle": 1.0, "is_roll_day": False}, index=cal)
    return stock_days(cal, dates, risk, 1, risk_flags=False)[0].set_index(["date", "code"]).sort_index()


def sample():
    dates = pd.bdate_range("2024-05-01", "2024-09-30").strftime("%Y-%m-%d")
    rows = []
    for i, d in enumerate(dates):
        for j in range(1, 6):
            if j == 5 and d < "2024-09-26":
                continue
            ex = {1: 1.0 if i < 25 else 2.0, 2: 0.0 if i < 40 else 1.0, 3: np.nan, 4: -1.0, 5: 4.0}[j]
            rows.append((d, f"{j:06}", 10.0, 8.0, ex, "2024-09-26" if j == 5 else "2024-04-01"))
    return pd.DataFrame(
        rows, columns=["date", "code", "close", "prev_close", "ex_cum_factor", "listed_date"]
    ).sample(frac=1, random_state=1)


def test_stock_days_exact_and_listing():
    frame = sample()
    frame.loc[frame.date.eq("2024-09-26") & frame.code.eq("000001"), "prev_close"] = 0
    actual = f.calculate(frame)
    expected = original(frame)
    pd.testing.assert_frame_equal(
        actual, expected[["factor", "reference"]], check_exact=True, check_dtype=False
    )
    assert actual.loc[("2024-09-25", "000002"), "factor"] == 1.25
    assert actual.loc[("2024-09-25", "000001"), "factor"] == 2
    assert actual.loc[("2024-09-26", "000005"), "factor"] == 1
    assert not expected.loc[("2024-09-26", "000005"), "executable"]
    assert pd.isna(actual.loc[("2024-09-26", "000001"), "reference"])


def test_prefix_and_nonfinite():
    frame = sample()
    first = f.calculate(frame)
    frame.loc[frame.date.ge("2024-09-27"), ["close", "prev_close", "ex_cum_factor"]] = [12.0, 2.0, 90.0]
    changed = f.calculate(frame)
    pd.testing.assert_frame_equal(first.loc[:"2024-09-26"], changed.loc[:"2024-09-26"])
    assert f.positive(np.array([np.inf, np.nan, -1.0, 0.0, 1.0])).tolist() == [
        False,
        False,
        False,
        False,
        True,
    ]
    with pytest.raises(ValueError):
        f.calculate(pd.concat([frame, frame.iloc[:1]]))
    with pytest.raises(ValueError):
        f.calculate(frame.assign(date="2024-10-01"))
    with pytest.raises(ValueError):
        f.calculate(frame.assign(close=np.inf))


def test_month_gate():
    class Reader:
        def signed(self, name, pin):
            if name != f.e.MANIFEST:
                pytest.fail("payload read before month gate")
            return f.e.encode(
                {
                    "files": [
                        {
                            "month": m,
                            "path": f.e.MANIFEST.replace("manifest.json", m + ".parquet"),
                            "bytes": 1,
                            "sha256": "a" * 64,
                        }
                        for m in f.MONTHS
                    ]
                }
            )

        def footer(self, name):
            buf = pa.BufferOutputStream()
            day = name[-15:-8] + "-01"
            pq.write_table(pa.table({"date": [day, "2024-10-01" if day == "2024-09-01" else day]}), buf)
            return {"bytes": 1}, None, pq.read_metadata(pa.BufferReader(buf.getvalue()))

    with pytest.raises(ValueError, match="month fence"):
        f.warmup(Reader())


def binary_fixture(root, table):
    root.mkdir()
    (root / "projection").mkdir()
    codes = sorted(set(table.index.get_level_values("code")))
    raw = "\n".join(codes).encode()
    (root / "codes.txt").write_bytes(raw)
    proof = {"history": f.e.HISTORY, "codes_sha256": f.sha(raw), "days": {}}
    for day in f.DAYS:
        data = table.loc[day]
        panel = np.zeros((len(data), 52), dtype="<f8")
        panel[:, 0] = data.factor
        panel[:, 2] = data.reference
        raw = f.HEADER.pack(day.encode(), len(data), 52, *([0] * 7))
        ids = np.array([codes.index(k) for k in data.index], dtype="<u4")
        (root / "projection" / (day + ".bin")).write_bytes(raw + ids.tobytes() + panel.tobytes())
        proof["days"][day] = {
            "day": day,
            "rows": len(data),
            "key_sha": f.sha("\n".join(data.index).encode()),
            "column_sha": [f.column_hash(panel[:, i]) for i in range(52)],
        }
    return f.e.publish(root / "factor-proof.json", proof)


def parents(table):
    days, old = {}, {}
    for day in f.DAYS:
        frame = table.loc[day]
        basket = pd.DataFrame(
            {"code": frame.index, "weight": 1 / len(frame), "prev_close": frame.reference.values}
        )
        rows = [{"code": k, "scores": {"D": -i, "T": i}} for i, k in enumerate(frame.index)]
        days[day] = {
            "daily": len(frame),
            "w9_outside_D": 0,
            "active": basket.values.tolist(),
            "scores": rows,
            "score_sha256": "b" * 64,
        }
        old[day] = {k: f.e.digests(v) for k, v in f.e.picks(basket, rows).items()}
    return old, days


def test_daily_binding_and_reentry(tmp_path, monkeypatch):
    table = f.calculate(sample())
    root = tmp_path.resolve() / "signed"
    proof = binary_fixture(root, table)
    old, days = parents(table)
    axis = (root / "codes.txt").read_bytes()
    monkeypatch.setattr(f, "AXIS", f.sha(axis))
    joint = root / "joint-codes.txt"
    joint.write_bytes(axis[::-1])
    with pytest.raises(ValueError, match="axis pin"):
        f.projected(root, proof)
    joint.write_bytes(axis)
    parent = root.parent / "w11"
    parent.mkdir()
    monkeypatch.setattr(f.e, "ROOT", parent)
    summary = {
        "history": f.e.HISTORY,
        "score_summary_sha256": f.e.PARENT,
        "evidence": {"month_sha256": f.SEPTEMBER},
        "digests_sha256": f.e.publish(parent / "digests.json", old),
        "projection_sha256": f.e.publish(parent / "projection.json", {"days": days}),
    }
    monkeypatch.setattr(
        f,
        "RECEIPT",
        f.e.publish(parent / "model-w11-receipt.json", {"revision": f.HEAD, "summary": summary}),
    )

    def load():
        return f.projected(root, proof)

    pd.testing.assert_frame_equal(load()[0], table, check_dtype=False)
    out = root.parent / "verified"

    def interrupted():
        raise RuntimeError("interruption")

    with pytest.raises(RuntimeError):
        f.run(out, interrupted)
    monkeypatch.setattr(
        sys, "argv", ["factor_check", "--daily", str(root), "--daily-pin", proof, "--out", str(out)]
    )
    f.main()
    pin = f.sha((out / "factor-check.json").read_bytes())
    monkeypatch.setattr(sys, "argv", ["factor_check", "--verify", pin, "--out", str(out)])
    f.main()
    assert f.run(out, load) == f.run(out, interrupted, pin) == pin
    path = root / "projection" / (f.DAYS[0] + ".bin")
    data = bytearray(path.read_bytes())
    data[f.HEADER.size + 4 * len(table.loc[f.DAYS[0]])] ^= 1
    path.write_bytes(data)
    with pytest.raises(ValueError, match="column pin"):
        load()
    path.write_bytes(b"2024-10-01" + data[10:])
    with pytest.raises(ValueError, match="header"):
        load()
    (out / "factor-check.json").write_bytes(b"{}")
    with pytest.raises(ValueError):
        f.run(out, interrupted, pin)


def test_rank_qualification_and_reference():
    table = f.calculate(sample())
    old, days = parents(table)
    day = f.DAYS[0]
    table.loc[(day, "000001"), "factor"] = np.inf
    table.loc[(day, "000002"), "factor"] = 0.0
    result = f.report(old, days, table, {})["days"][day]
    assert result["invalid_factor"] == 2 and result["ranks"]["D"]["excluded"] == 2
    assert result["ranks"]["D"]["head"]["new"] == 1
    assert result["ranks"]["common_T"]["head"]["unchanged"]
    table.loc[(day, "000002"), "reference"] = 7.0
    with pytest.raises(ValueError, match="reference"):
        f.report(old, days, table, {})


def test_signed_warmup_exact(monkeypatch):
    frame = sample().assign(market="szse")
    docs = {}
    records = []
    for m in f.MONTHS:
        part = frame[frame.date.str.startswith(m)]
        key = f.e.MANIFEST.replace("manifest.json", m + ".parquet")
        sink = pa.BufferOutputStream()
        pq.write_table(pa.Table.from_pandas(part, preserve_index=False), sink)
        docs[key] = sink.getvalue().to_pybytes()
        records.append(
            {
                "month": m,
                "path": key,
                "bytes": len(docs[key]),
                "sha256": f.sha(docs[key]),
            }
        )

    monkeypatch.setattr(f, "SEPTEMBER", records[-1]["sha256"])

    class Reader:
        def signed(self, name, pin):
            if name == f.e.MANIFEST:
                assert pin == f.MANIFEST_PIN
                return f.e.encode({"files": records})
            assert f.sha(docs[name]) == pin
            return docs[name]

        def footer(self, name):
            return {"bytes": len(docs[name])}, None, pq.read_metadata(pa.BufferReader(docs[name]))

    expected = original(frame)
    result, proof = f.warmup(Reader())
    pd.testing.assert_frame_equal(
        result, expected[["factor", "reference"]], check_exact=True, check_dtype=False
    )
    assert len(proof["months"]) == 5


def test_missing_previous_price_and_underflow_fallback():
    frame = sample()
    dates = sorted(frame.date.unique())
    code = frame.code.eq("000003")
    frame.loc[code & frame.date.eq(dates[0]), "ex_cum_factor"] = 1e308
    frame.loc[code & frame.date.eq("2024-09-25"), "ex_cum_factor"] = 1e-308
    frame.loc[code & frame.date.eq("2024-09-24"), "close"] = np.nan
    frame.loc[code & frame.date.eq("2024-09-23"), "close"] = 16.0
    frame.loc[code & frame.date.eq("2024-09-26"), "ex_cum_factor"] = 0.0
    frame.loc[code & frame.date.eq("2024-09-27"), "ex_cum_factor"] = 2e-308
    actual = f.calculate(frame)
    assert actual.loc[("2024-09-25", "000003"), "factor"] == 2.0
    assert actual.loc[("2024-09-26", "000003"), "factor"] == 2.0
    assert actual.loc[("2024-09-27", "000003"), "factor"] == 4.0
    pd.testing.assert_frame_equal(
        actual, original(frame)[["factor", "reference"]], check_exact=True, check_dtype=False
    )
