import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from . import evidence as e
from .test_frozen_rank import fixture
from .test_marked import trade


def quotes(index):
    return pd.DataFrame(
        {
            "horizon": "morning",
            "label_valid": True,
            "missing_reference": False,
            "quote_review_required": False,
            "entry_mid": 10.0,
            "exit_mid": 11.0,
            "entry_ask": 10.01,
            "exit_bid": 10.99,
            "no_long": False,
        },
        index=index,
    )


def test_window_cost_and_missing():
    df = quotes(["000001", "000002"])
    df.loc["000002", "quote_review_required"] = True
    a = e.window_stats(list(df.index), *e.windows(df))
    assert a["n"] == 2 and a["seen"] == 1
    assert a["net_sum"] == pytest.approx(
        1e4 * ((10.99 * (1 - 0.00059) / 10.01) - (1 + 0.00009))
    )
    df.loc["000001", "entry_ask"] = 10.05
    b = e.window_stats(list(df.index), *e.windows(df))
    assert e.gap(a, b)["residual_bp"] > 0 and not e.gap(a, b)["complete"]
    assert e.gap(a, dict(b, seen=0)) is None
    df.loc["000001", "entry_ask"] = np.inf
    with pytest.raises(ValueError):
        e.windows(df)


def test_raw_order_conservation_and_no_replacement():
    x = fixture()
    x.loc["000004", e.T] = 5.0
    plan = e.f.freeze(x)["00"]
    ref = plan["common"]
    probe = {"000001": trade("000001"), "000004": trade("000002")}
    old = {"pool": ref["D"]["pool"], "D": ref["D"], "T": ref[e.T]}

    def compute(df):
        window, no_long = e.windows(df)
        labels = {k: window[k][0] if k in window else np.nan for k in x.index}
        stats = {
            f"{s}/{b}/{e.T}-{m}": e.f.pair(arms[e.T][b], arms[m][b], labels)
            for s, arms in plan.items()
            for b in e.BANDS
            for m in ("B", "D")
        }
        return e.cell(plan, stats, window, no_long, old, (probe, {}))

    df = quotes(x.index)
    a = compute(df)
    df.loc["000004", "label_valid"] = False
    df.loc["000002", "exit_mid"] = 100.0
    b = compute(df)
    key = f"common/head/{e.T}-D"
    assert a["rows"][key]["hash"] == b["rows"][key]["hash"]
    z = b["rows"][key]
    assert z["probe"]["in"]["not_opened"] == 1 and z["window"]["in"]["seen"] == 0
    assert z["probe"]["shared"]["net_yuan"] is None
    assert z["probe"]["shared"]["missing_record"] == 1
    assert z["probe"]["out"]["closed"] == 1
    s = e.summarize([(e.f.GATE[0], {"00": b})])
    assert s["probes"][key]["in"]["net_yuan"] == 0
    assert s["probes"][key]["shared"]["net_yuan"] is None


def test_probes_missing_mark_and_impact():
    p = trade("600001")
    assert e.fixed(["x"], {"x": p}, {})["net_1e7"] is None
    a = e.fixed(["x"], {"x": p}, {"x": 1100})
    assert a["pending_shares"] == 20 and a["pending"] == 1
    assert a["tick_net_yuan"] == pytest.approx(a["net_yuan"] - 1.8)
    assert a["entry_received"] == a["exit_received"] == 1
    assert a["exit_fee_1e7"] == p.exit.cash * 59


def test_signed_day_reentry(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    day = e.f.GATE[0]
    prefix = (
        "outputs/sirui/"
        + Path(e.shards.track.QUOTES_V3_COLL_REL).parent.as_posix()
        + "/days/prod/"
    )
    dates = e.f.GATE[:2]
    inv = [
        {
            "kind": "quotes",
            "date": d,
            "key": prefix + d + "/morning.parquet",
            "sha256": "a" * 64,
        }
        for d in dates
    ]
    with pytest.raises(ValueError):
        e.quote_object(day, [dict(inv[0], key=inv[1]["key"])])
    with pytest.raises(ValueError):
        e.quote_object("2025-10-01", [])
    x = fixture()
    plan = e.f.freeze(x)
    frames = quotes(x.index)
    labels = dict.fromkeys(x.index, 1000.0)
    calls = []

    class Reader:
        def __init__(self, *args):
            pass

        def get_bytes(self, key, **kw):
            calls.append(key)
            if len(calls) == 2:
                raise RuntimeError("interrupted")

    summary = {"ranking": {}, "results": {}}
    keys = {}
    for d in dates:
        keys[d] = {"keys_sha256": e.fingerprint(sorted(x.index))}
        stats = {
            board: {
                f"{s}/{b}/{e.T}-{m}": e.f.pair(arms[e.T][b], arms[m][b], labels)
                for s, arms in p.items()
                for b in e.BANDS
                for m in ("B", "D")
            }
            for board, p in plan.items()
        }
        e.seal(root / "full/plans" / f"{d}.json", "r", lambda: plan)
        summary["ranking"][d] = e.fingerprint(plan)
        path = root / "full/results" / f"{d}.json"
        e.seal(path, "q", lambda data=stats: {"boards": data})
        summary["results"][d] = e.f.sha256_file(path)
    monkeypatch.setattr(e, "ROOT", root / "out")
    monkeypatch.setattr(e.f, "ROOT", root)
    monkeypatch.setattr(e.f, "SignedReader", Reader)
    monkeypatch.setattr(e.shards, "_day_table", lambda *args: frames)
    monkeypatch.setattr(e, "parents", lambda full: (summary, "r", dates, inv, keys))
    monkeypatch.setattr(e, "reference", lambda: ({}, {}))
    with pytest.raises(RuntimeError):
        e.run(False)
    e.run(False)
    e.run(False)
    assert len(calls) == 3 and calls[1] == calls[2]
    path = e.ROOT / "gate/days" / f"{day}.json"
    obj = json.loads(path.read_bytes())
    obj["data"]["00"]["unique_changes"] += 1
    path.write_bytes(e.f.encode(obj))
    with pytest.raises(ValueError, match="checkpoint"):
        e.run(False)
