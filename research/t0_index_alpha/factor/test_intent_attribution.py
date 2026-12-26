from collections import Counter
from copy import deepcopy

import pytest

from . import intent_attribution as job
from . import intent_slices as x
from .test_grid_horizons import DAY, sample


def example(monkeypatch, side="sell", gap=None, extra=0, unfunded=False):
    p, _, raw = sample(monkeypatch, "XSHE", side, unfunded=unfunded)
    p["unpriced"] = False
    doc = {"plans": [p], "free_fen": x.rule.BUDGET - p["cash_need_fen"]}
    frozen = x.freeze(DAY, doc, "b" * 64)
    item = frozen["requests"][0]
    r = x.base.project(raw, [p])[p["code"], p["ns"]]
    r["entry_" + side + "_sweep_extra_bp"] = extra
    if gap == "entry":
        r["entry_next_snap_ask1"] = 0
    if gap in x.H:
        r["exit_" + gap + "_next_bid1"] = 0
    label, ok = x.base.entry(p, r)
    values = {}
    for h in x.H:
        base = Counter()
        x.hz._cost(base, r, side, h)
        values[h] = dict(x.base.measure(p, r, h, label, ok, base))
    row = {
        "id": item["id"],
        "metrics": values,
        "ns": item["ns"],
        "direct": True,
        "dims": ("XSHE", "chinext", side, "am"),
        "cell": "control" if side == "buy" else "decay_rise",
        "limit": label,
        "clock": "possible",
    }
    return frozen, row, x.join_day(frozen, [row])[0]


def test_same_key_pairs_and_censored_days(monkeypatch):
    rows = [
        example(monkeypatch, gap=k)[2] for k in (None, "entry", "3m", "session_end")
    ]
    days = ["2025-09-29", DAY]
    data = x.Evidence(days, {days[0]: [], DAY: rows})
    left, right = data.horizon(0, data.scope), data.horizon(4, data.scope)
    assert left[0][:6] == right[0][:6] == [4, 400, 2, 200, 1, 1]
    pair = data.pair(0, 4, data.scope)
    assert pair[0][:5] == [4, 1, 1, 1, 1]
    assert pair[3][-1] == pytest.approx(pair[2][-1] - pair[1][-1])
    assert pair[4] and pair[5]
    assert left[1][-1] - left[2] == pytest.approx(2 * 1.00009)
    assert left[1][-1] - left[3] == pytest.approx(2 * 1.9995)
    report = data.summary()
    assert report["cash_curve"]["max_used_fen"] == int(data.cash[:, 14].sum())
    assert report["time_series"][0][1][0][0][0][0] == [0, 0, None, None]
    assert report["time_series"][0][1][0][0][1][:3] == [2, 1, 2]


def test_freeze_then_attribute(monkeypatch):
    f, row, packed = example(monkeypatch)
    for opts in ({"gap": "3m"}, {"extra": 10}, {"gap": "entry"}):
        g, _, other = example(monkeypatch, **opts)
        assert f == g and packed != other
    with pytest.raises(ValueError):
        x.join_day(f, [row, row])
    corrupt = deepcopy(row)
    corrupt["metrics"]["3m"]["entry_fee_yuan"] += 1
    with pytest.raises(ValueError):
        x.join_day(f, [corrupt])
    corrupt = deepcopy(row)
    corrupt["cell"] = "control"
    with pytest.raises(ValueError):
        x.join_day(f, [corrupt])
    assert not any(k in f["requests"][0] for k in ("limit", "metrics", "cell", "clock"))
    assert len(x.RECOVERY) == 7


def test_no_recycling_or_fabricated_net(monkeypatch):
    sell, _, s = example(monkeypatch)
    buy, _, b = example(monkeypatch, side="buy")
    _, _, z = example(monkeypatch, side="buy", unfunded=True)
    data = x.Evidence([DAY], {DAY: [s, b, z]})
    c = dict(zip(x.CASH, data.cash.sum(axis=0), strict=True))
    assert c["buy_old"] == c["sell_old"] == c["unallocated"] == 100
    assert c["unfunded_need_fen"] == buy["requests"][0]["cash_need_fen"]
    assert c["sell_cover_fen"] == 110000 + 10
    assert c["used_fen"] == c["sell_cover_fen"] - 100000 + 59 + c["buy_cash_fen"]
    assert c["without_sell_credit_fen"] == c["buy_cash_fen"] + c["sell_cover_fen"]
    assert sell["confirmed_credit"] is None
    assert data.horizon(0, ~data.funded)[1] is None


def test_resume_without_parent_reload(tmp_path):
    f = tmp_path / "day.json"
    f.with_suffix(".tmp").write_bytes(b"short")
    pins = {"day": DAY, "details": "d" * 64}
    body, seal = job.parent.checkpoint(f, pins, job.read, None, list)
    assert job.parent.checkpoint(
        f, pins, job.read, seal, lambda: pytest.fail("reload")
    ) == (body, seal)
    with pytest.raises(ValueError):
        job.parent.checkpoint(f, {**pins, "details": "a" * 64}, job.read, seal, list)


def test_timing_and_mixed_day_denominators(monkeypatch):
    _, _, one = example(monkeypatch)
    one[0] = x.DIMS.index(("XSHG", "main", "sell", "pm"))
    one[1] = x.TIMES.index(890 * x.hz.M)
    two = deepcopy(one)
    two[3] = x.LIMITS.index("outside")
    ev = x.Evidence([DAY], {DAY: [one, two]})
    assert ev.mixed()["all"] == [2, 1, 1, 2, 1, 1, 0, 0]
    assert ev.pair(3, 4, ev.scope)[0][5:7] == [1, 1]
    assert ev.horizon(4, ev.scope)[4][-1] == 600
    assert x.schedule(680 * x.hz.M, "30m")[2]
    assert all(x.schedule(t, "15m")[0] == t + 15 * x.hz.M for t in x.RECOVERY)
