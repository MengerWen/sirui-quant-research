import os

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from .gate import adapt, private_panel, publish, select
from .ledger import DAYS, book, decode, packet, reconcile
from .sources import dev_groups, pool


def test_date_fence_precedes_payload():
    sink = pa.BufferOutputStream()
    pq.write_table(pa.table({"date": [DAYS[0], "2025-10-09"]}), sink)
    meta = pq.read_metadata(pa.BufferReader(sink.getvalue()))
    with pytest.raises(ValueError, match="mixed"):
        dev_groups(meta, [DAYS[0]])
    with pytest.raises(ValueError, match="outside"):
        dev_groups(meta, ["2025-10-09"])


def test_prediction_to_slots_and_future_poison(monkeypatch):
    frame = pd.DataFrame(
        [
            (day, code, value)
            for day in DAYS
            for code, value in [("000001", 1.0), ("000002", 2.0), ("000003", None)]
        ],
        columns=["date", "code", "score"],
    )
    members = frame[["date", "code"]]
    basket = pool(members.assign(de_listed_date="", prev_close=100), members)
    monkeypatch.setattr("subprocess.check_output", lambda *args, **kwargs: "2 1 1")

    def check(f):
        inputs = adapt(f, "D4b", "pin")
        assert not inputs.tradable.any()
        result = select(inputs, basket, DAYS[0], "rank")
        assert result["excluded"] == 1
        with pytest.raises(ValueError, match="slot"):
            select(inputs.assign(decision_ns=0), basket, DAYS[0], "rank")
        return result

    initial = check(frame)
    frame.loc[frame.date > DAYS[0], "score"] = 500.0
    assert initial == check(frame)
    with pytest.raises(ValueError):
        check(pd.concat([frame, frame]))
    with pytest.raises(ValueError):
        check(frame.assign(date="2025-10-09"))


def test_vertical_daily_accounts():
    root = os.environ.get("T0IA_DAILY")
    if not root:
        pytest.skip("signed anonymous export is required")
    from pathlib import Path

    data = packet(Path(root))
    tables = decode(data)
    slots = dict.fromkeys(DAYS, 64)
    assert len(reconcile(tables, slots)) == 4
    with pytest.raises(ValueError):
        reconcile(tables, dict.fromkeys(DAYS, 63))
    for key in (
        "c3_on_cost",
        "c3_on_entry_buy",
        "c3_on_exit_sell",
        "c3_on_basis_bp",
        "c3_on_nav",
    ):
        row = tables["cashbridge"][2]
        with pytest.raises(ValueError):
            book({**row, key: float(row[key]) + 1}, "c3_on", None)
    for field in ("p5_c5_cost_yuan", "eq5_c5_im_basis_bp", "base_c5_entry_buy"):
        row = tables["cashfive"][2]
        with pytest.raises(ValueError):
            book(
                {**row, field: float(row[field]) + 1},
                field.split("_", 2)[0] + "_c5",
                None,
            )
    with pytest.raises(ValueError):
        decode({**data, "headfirst": data["cashbridge"]})


def test_panel_reentry(tmp_path):
    path = tmp_path / "diagnostic.parquet"
    frame = pd.DataFrame(
        {"date": DAYS, "code": "000001", "score": [1.0, None, 0.0, -1.0]}
    )
    adapted = adapt(frame, "B0", "pin")
    assert private_panel(path, adapted) == private_panel(path, adapted)
    with pytest.raises(ValueError):
        private_panel(path, adapted.assign(score=1.0))


def test_atomic_restart(tmp_path, monkeypatch):
    dest = tmp_path / "receipt.json"
    with monkeypatch.context() as m:

        def fail(*args):
            raise OSError("interrupted")

        m.setattr(os, "link", fail)
        with pytest.raises(OSError):
            publish(dest, {"a": 1})
    assert not dest.exists()
    publish(dest, {"a": 1})
    publish(dest, {"a": 1})
    with pytest.raises(ValueError):
        publish(dest, {"a": 2})
