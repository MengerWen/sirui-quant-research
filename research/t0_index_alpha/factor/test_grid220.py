from decimal import Decimal

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from research.t0_index_alpha.join.reconcile import read

from . import grid220 as g
from . import grid_run as job

DAY = "2024-08-07"
T = 580 * g.MIN


def fixture(m="XSHE"):
    rows = []
    table = {}
    for i, ret in enumerate([230, 10, -210]):
        code = ("000" if m == "XSHE" else "600") + f"{i + 1:03}"
        table[m, code] = Decimal("0.02")
        for minute in (571, 575, 580, 585, 785, 805):
            ns = minute * g.MIN
            rows.append(
                {
                    "code": code,
                    "market_board": 2 if m == "XSHE" else 0,
                    "decision_at_ns": ns,
                    "trigger_kind": 0,
                    "slot_id": list(g.GRID).index(ns),
                    "max_feature_available_at_ns": ns - 1,
                    "state_flags": 1,
                    "pre_bid1": 10,
                    "pre_ask1": 10.01,
                    "ret_5m_bp": ret,
                    "turnover_1m_rmb": 1.0,
                    "ret_1m_bp": 1.0,
                    "dist_to_limit_up_bp": float(
                        np.float32((11 - 10.005) / 10.005 * 10000)
                    ),
                }
            )
    return pd.DataFrame(rows), table


def quote():
    return {
        "entry_next_snap_avail_ns": T + 4 * g.NS,
        "state_flags": 1,
        "exit_lock_flags": 0,
        "entry_next_snap_ask1": 10.01,
        "entry_next_snap_bid1": 10.0,
        "entry_next_d10_ask_rmb": 60000,
        "entry_next_d10_bid_rmb": 90000,
        "entry_buy_sweep_extra_bp": 2.0,
        "entry_sell_sweep_extra_bp": 1.0,
        "exit_5m_bid1": 10.11,
        "exit_5m_ask1": 10.12,
        "exit_5m_next_bid1": 10.10,
        "exit_5m_next_ask1": 10.13,
        "exit_5m_next_buy_sweep_extra_bp": 1.0,
        "exit_5m_next_sell_sweep_extra_bp": 2.0,
    }


def test_scope_first_and_future_poison():
    data, table = fixture()
    prior = [("000001", T, "sell"), ("000003", T, "sell")]
    plans, a = g.freeze(data, "XSHE", DAY, table, prior)
    assert [(p["side"], p["ns"]) for p in plans] == [("sell", T), ("buy", T)]
    assert a["w17"]["am/sell"] == {
        "w17": 2,
        "w17_common_scope": 2,
        "new": 1,
        "intersection": 1,
        "union": 2,
        "code_day_intersection": 1,
    }
    assert a["counts"]["missing_baseline"] == 6
    assert a["slots"][str(805 * g.MIN)]["hit"] == 2
    assert a["slots"][str(785 * g.MIN)]["hit"] == 0
    data["entry_next_snap_avail_ns"] = 0
    data["exit_5m_next_ask1"] = np.nan
    data.loc[data.code == "000003", "state_flags"] |= 254
    data.loc[data.decision_at_ns > T, "ret_5m_bp"] = 0
    assert g.freeze(data, "XSHE", DAY, table, prior)[0] == plans
    data.loc[data.decision_at_ns == T, "max_feature_available_at_ns"] = T + 1
    assert g.freeze(data, "XSHE", DAY, table, prior)[1]["counts"]["clock_future"] == 3


def test_conflict_and_missing_witness():
    data, weights = fixture()
    repeat = data.loc[(data.decision_at_ns == T) & (data.code == "000001")]
    dup = pd.concat([data, repeat], ignore_index=True)
    plan, a = g.freeze(dup, "XSHE", DAY, weights, [])
    assert a["counts"]["conflict_rows"] == 2
    assert all(p["code"] != "000001" for p in plan)
    data[["turnover_1m_rmb", "ret_1m_bp"]] = 0
    assert not g.freeze(data, "XSHE", DAY, weights, [])[0]


def test_vertical_cash_and_cost():
    orders = []
    for m in job.MARKETS:
        data, w = fixture(m)
        orders.extend(g.freeze(data, m, DAY, w, [])[0])
    left = g.allocate(orders)
    assert (
        0 <= left < 500000
        and left + sum(p["cash_need_fen"] for p in orders) == g.BUDGET
    )
    assert all(p["q"] % 100 == 0 and 0 < p["q"] < p["demand"] for p in orders)
    assert orders[0]["q"] == orders[2]["q"] and orders[0]["upper"] == 1100
    for p in orders:
        sell = p["side"] == "sell"
        if sell:
            assert (
                p["sell_cover_fen"]
                == 1100 * p["q"] + (1100 * p["q"] * 90 + 999999) // 1000000
            )
        c = g.diagnose(p, quote())
        assert c["paired"] == c["entry_thin"] == c["entry_max_clock_gt_3s"] == 1
        entry, exit_ = (
            (10 * 0.9999, 10.13 * 1.0001) if sell else (10.01 * 1.0002, 10.10 * 0.9998)
        )
        net = (
            (entry * 0.99941 - exit_ * 1.00009)
            if sell
            else (exit_ * 0.99941 - entry * 1.00009)
        )
        assert c["proxy_net_yuan"] == pytest.approx(net * p["q"], abs=1e-7)
        assert c["proxy_net_sum_bp"] == pytest.approx(net / 10.005 * 10000)
        missing = g.diagnose(
            p, dict(quote(), exit_lock_flags=1 << (16 if sell else 17))
        )
        assert missing["entry_ok_no_exit"] == 1 and "proxy_net_yuan" not in missing
        assert (
            g.diagnose(p, dict(quote(), entry_next_snap_avail_ns=T))["entry_missing"]
            == 1
        )


def test_prior_guard_and_footer(monkeypatch):
    m = "XSHE"
    d, _w = fixture()
    frame = d.assign(**{k: v for k, v in quote().items() if k != "state_flags"})
    frame["date"] = DAY
    frame.loc[0, "date"] = "2025-10-01"

    def build():
        buf = pa.BufferOutputStream()
        pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), buf)
        blob = buf.getvalue().to_pybytes()
        length = int.from_bytes(blob[-8:-4], "little") + 8
        head = {"key": job.source.PREFIX[m][0] + DAY + ".parquet", "bytes": len(blob)}
        cache = {
            "key": head,
            "day": DAY,
            "market": m,
            "tags": {},
            "rows": len(frame),
            "rg": 1,
            "footer_sha": job.sha(blob[-length:]),
            "footer_bytes": length,
        }
        reads = []

        def part(store, header, start, end):
            reads.append(start)
            return blob[start:end]

        monkeypatch.setattr(job.source, "read_range", part)
        return cache, {"parquet_sha256": job.sha(blob)}, reads

    cache, proof, reads = build()
    with pytest.raises(ValueError, match="mixed group"):
        job.partition(None, DAY, m, proof, cache)
    assert len(reads) == 1 and min(reads) > 0
    with pytest.raises(ValueError):
        job.partition(None, "2025-10-01", m, proof, cache)
    assert len(reads) == 1
    frame["date"] = DAY
    cache, proof, reads = build()
    assert job.partition(None, DAY, m, proof, cache).metadata.num_rows == len(d)
    with pytest.raises(ValueError, match="payload"):
        job.partition(None, DAY, m, {"parquet_sha256": "0" * 64}, cache)


def test_day_freeze_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "OUT", tmp_path)
    (tmp_path / "frozen").mkdir()
    tables = {}
    old = {DAY: {}}

    class Book:
        def __init__(self, data):
            self.data = data

        def read(self, columns, use_threads):
            if columns == g.POST:
                assert (tmp_path / "frozen" / (DAY + ".json")).exists()
            return pa.Table.from_pandas(self.data[columns], preserve_index=False)

    files = {}
    for m in job.MARKETS:
        data, w = fixture(m)
        files[m] = Book(
            data.assign(**{k: v for k, v in quote().items() if k != "state_flags"})
        )
        tables.update(w)
        old[DAY][m] = []
    monkeypatch.setattr(job, "partition", lambda client, d, m: files[m])
    pins = {"day": DAY}
    path = tmp_path / "result.json"

    def compute():
        return job.one(
            DAY,
            {DAY: ("2024-08-06", tables)},
            {(DAY, m): () for m in job.MARKETS},
            old,
            None,
            read,
            pins,
        )

    def interrupt():
        compute()
        raise InterruptedError

    with pytest.raises(InterruptedError):
        job.day_result(path, pins, read, interrupt, False)
    x = job.day_result(path, pins, read, compute, False)
    assert x == job.day_result(path, pins, read, interrupt, True)
    assert job.aggregate({DAY: x})["legs"]["XSHE/sell"]["first"] == 1
    with pytest.raises(ValueError):
        job.day_result(path, dict(pins, trial="changed"), read, interrupt, True)
    frozen = tmp_path / "frozen" / (DAY + ".json")
    frozen.write_bytes(b"{}")
    with pytest.raises(ValueError):
        job.day_result(path, pins, read, interrupt, True)
