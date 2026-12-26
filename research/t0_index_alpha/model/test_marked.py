import pytest
from factor import probe_costs as costs
from factor import test_prior_probes as f

from . import marked as m


def trade(code):
    e, _ = f.leg(code, f.D, "buy")
    x, _ = f.leg(code, f.X, "sell")
    row = next(r for r in f.make_rows()["exit1120"] if r[5] == code and r[7] == "buy")
    return costs.reconcile(
        list(map(str, row)),
        "buy",
        costs.leg(list(map(str, e)), "buy", f.D, 100),
        costs.leg(list(map(str, x)), "sell", f.X, 100),
    )


def test_realized_and_carry():
    partial, miss, closed = map(trade, ["600001", "000002", "000001"])
    trades = {"a": partial, "b": miss, "c": closed}
    s = m.mark(trades, {"a": 1100})
    cash = partial.entry.cash + closed.entry.cash
    sales = partial.exit.cash + closed.exit.cash
    expected = (sales + 22000 - cash) * 100000 - cash * 9 - sales * 59
    assert s["net_1e7"] == expected == s["realized_net_1e7"] + s["unrealized_net_1e7"]
    assert s["unrealized_net_1e7"] == (22000 - 20040) * 100000 - 20040 * 9
    assert s["net_bp"] == pytest.approx(expected / (cash * 10))
    assert s["yuan_per_request"] == pytest.approx(expected / 3e7)
    assert s["open_rate"] == pytest.approx(2 / 3) and s["carry_share_ratio"] == 0.1
    missing = m.mark(trades, {})
    assert missing["unpriced_shares"] == 20 and missing["unpriced_entry_cents"] == 20040
    assert missing["net_bp"] is missing["net_1e7"] is missing["yuan_per_request"] is None
    assert missing["realized_net_1e7"] == s["realized_net_1e7"]
    zero = m.mark({"b": miss}, {})
    assert zero["net_bp"] is None and zero["yuan_per_request"] == 0 and zero["net_1e7"] == 0
    assert m.mark({}, {})["yuan_per_request"] is None


def fake(day):
    pages = []
    records = []
    for lo, hi in m.close_pages.RANGES["XSHE"]:
        sql = m.l1_io.sql_l1_day_page(
            "daily_bar", day=day, exchange="XSHE", lower=lo, upper=hi, columns=m.COLUMNS
        )
        pages.append(
            {
                "lower": lo,
                "upper": hi,
                "date": day,
                "table": "daily_bar",
                "exchange": "XSHE",
                "read_rows": 1,
                "retained_rows": 1,
                "status": "complete",
                "bytes_read": 20,
                "sql_sha256": m.sha256(sql.encode()).hexdigest(),
            }
        )
        records.append({"date": day, "order_book_id": lo + ".XSHE", "close": 12.34})
    return records, pages


def test_sealed_only_and_no_refetch(tmp_path, monkeypatch):
    calls = []

    def fetch(day):
        calls.append(day)
        return fake(day)

    monkeypatch.setattr(m, "fetch_day", fetch)
    pin = m.acquire(tmp_path)
    assert calls == list(m.c.PINS)
    assert m.acquire(tmp_path) == pin and calls == list(m.c.PINS)
    data = m.load_closes(tmp_path, pin)
    assert data[f.DAY][0]["000000"] == 1234
    with pytest.raises(ValueError):
        m.load_closes(tmp_path, "0" * 64)
    folder = tmp_path / f.DAY
    (file,) = folder.glob("*.json")
    file.write_bytes(b"{}")
    with pytest.raises(ValueError):
        m.acquire(tmp_path)
    assert calls == list(m.c.PINS)


def test_date_identity_and_page_budget():
    day = f.DAY
    old, new = m._OLD[1], m._NEW[1]
    assert m.valid_codes(day, [old, new]) == {old}
    assert not m.valid_codes(day, [new])
    with pytest.raises(ValueError):
        m.fetch_day("2024-09-24")
    rec, pages = fake(day)
    with pytest.raises(ValueError):
        m.validate(day, rec, pages[:1])
    rec[0]["date"] = "2025-10-01"
    with pytest.raises(ValueError):
        m.validate(day, rec, pages)
    rec[0].update(date=day, order_book_id="000000.XSHG")
    with pytest.raises(ValueError):
        m.validate(day, rec, pages)


def test_equal_cells_keep_unknown():
    assert m.describe([0, 2])["mean"] == 1 and m.describe([0, 2])["sd"] == 1
    assert m.describe([2, None])["mean"] is None


def test_unverified_baseline_cannot_fetch(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "BASE", tmp_path)
    (tmp_path / "summary.json").write_bytes(b"{}")
    monkeypatch.setattr(m, "fetch_day", lambda day: pytest.fail("提前访问"))
    with pytest.raises(ValueError, match="摘要"):
        m.rebuild(tmp_path / "result")


def test_future_mark_preserves_selection_and_closed_totals(tmp_path):
    from .test_cached import fixture_args, scores

    args = fixture_args(tmp_path)
    raw = scores(f.CODES[:4])
    plan = m.c.freeze(raw, f.CODES)
    digest = m.digest(plan)
    m.c.lock_day(tmp_path / "out", args, raw, f.CODES, plan)
    old = m.c.settle(tmp_path / "out", args, plan)["groups"]
    trades = m.c.read_trades(args)
    for price in (1, 10**6):
        rows = m.reconcile(plan, old, trades, dict.fromkeys(trades, price))
        assert digest == m.digest(plan)
        assert rows["00/absolute_bp"]["pool"]["net_bp"] == pytest.approx(
            old["00/absolute_bp"]["pool"]["conditional_bp"]
        )
    old["00/absolute_bp"]["pool"]["exit_fee_1e7"] += 1
    with pytest.raises(ValueError, match="原版"):
        m.reconcile(plan, old, trades, {})


def test_date_split_and_offsets():
    cells = {}
    for i, d in enumerate(m.c.PINS):
        cells[d] = {
            prefix + "/absolute_bp": {"R/head": {"delta_bp": i + j}} for j, prefix in enumerate(m.c.BOARDS)
        }
    values = m.summarize(cells, ["delta_bp"])["absolute_bp"]["R/head"]
    assert values["eight"]["delta_bp"]["mean"] == 2
    assert values["last"]["delta_bp"]["mean"] == 3.5
    assert values["first_three"]["delta_bp"]["mean"] == 1.5


def test_duplicate_period_alias_excluded_only_from_counterfactual():
    from .test_cached import scores

    codes = [f"300{i:03}" for i in range(100)] + [m._NEW[1], m._OLD[1]]
    raw = scores(codes)
    plan = m.c.freeze(raw, codes)
    sig = m.digest(plan)
    d = m.alias_check(f.DAY, raw, codes, plan)
    b = d["groups"]["30/absolute_bp"]
    assert b["pool"]["before"] == 102 and b["pool"]["after"] == 101
    assert b["T/head"]["out"] == 1 and b["T/head"]["in"] == 1
    assert m.digest(plan) == sig
    raw.loc[raw.code.eq(m._NEW[1]), "diagnostic_score_bp"] = None
    d = m.alias_check(f.DAY, raw, codes, m.c.freeze(raw, codes))
    z = d["groups"]["30/absolute_bp"]["pool"]
    assert z["before"] == z["after"] == 101 and z["out"] == 0


def test_day_publication_recovery(tmp_path, monkeypatch):
    from .test_cached import fixture_args, scores

    args = fixture_args(tmp_path)
    raw = scores(f.CODES[:4])
    plan = m.c.freeze(raw, f.CODES)
    out = tmp_path / "out"
    cache = tmp_path / "cache"
    m.c.lock_day(out / f.DAY, args, raw, f.CODES, plan)
    old = m.c.settle(out / f.DAY, args, plan)["groups"]
    trades = m.c.read_trades(args)
    jobs = {}
    for day in m.c.PINS:
        m.p._publish(out / day / "frozen.json", m.json.loads((out / f.DAY / "frozen.json").read_bytes()))
        jobs[day] = (args, plan, m.alias_check(day, raw, f.CODES, plan), old)
    monkeypatch.setattr(m, "fetch_day", fake)
    pin = m.acquire(cache)
    monkeypatch.setattr(m, "fetch_day", lambda d: pytest.fail("估值访问网关"))
    monkeypatch.setattr(m.c, "read_trades", lambda args: trades)
    report = m.value(out, jobs, cache, pin)
    (out / "summary.json").rename(tmp_path / "unpublished")
    assert m.value(out, jobs, cache, pin) == report
    assert report["equal_cells"]["relative_bp"]["pool"]["eight"]["delta_net_bp"]["mean"] == 0
