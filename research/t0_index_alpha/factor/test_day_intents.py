"""合成逐帧证明、日切恢复和折内诊断。"""
from datetime import date, timedelta
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from . import day_intents as daily, decay
from .test_window import DAY, SEC, T, sample

CODES = ("000001", "000002", "300001", "600001", "688001")
TAIL = daily.CLOSE-4*SEC


def row(code, t):
    x = sample(code, t, code != "000002")
    if t == TAIL:
        x.update(proof_group="tail_frame", trigger="-2")
    return dict(x, feature_complete_ns=str(t))


def source(base, change=None, *, stats=True, codes=CODES):
    folder = base/DAY
    folder.mkdir(parents=True)
    roster = dict(date=DAY, available_ns=34000*SEC, scope="all_date_valid",
                  source_sha256="e"*64, sigma_bp=dict.fromkeys(codes, 100.0))
    daily.sign(folder/"roster.json", roster)
    spec = dict(date=DAY, version=daily.VERSION, spec=daily.SPEC, producer="1"*40,
                roster=daily.file_sha256(folder/"roster.json"), markets={})
    for m in daily.MARKETS:
        rows = [row(c, t) for t in sorted([*daily.standalone.SLOTS, TAIL]) for c in codes
                if c.startswith("6") == (m == "XSHG")]
        if change and m == "XSHE":
            change(rows)
        path = folder/(m+".pre.parquet")
        pq.write_table(pa.Table.from_pylist(rows).select(daily.FIELDS), path,
                       row_group_size=7 if codes is CODES else 8192, write_statistics=stats)
        spec["markets"][m] = dict(rows=len(rows), sha256=daily.file_sha256(path),
                                  independent_r=True, covered=True, timezone="Asia/Shanghai",
                                  source="a"*64)
    daily.sign(folder/"manifest.json", spec)
    return daily.file_sha256(folder/"manifest.json")


def execute(base, pin):
    return daily.main(["--input", str(base/"in"), "--out", str(base/"out"),
                       "--day", DAY, "--manifest-sha256", pin])


def candidates(base, rule=decay.RULES[0]):
    out = base/"out"
    return list(decay.requests(out, DAY, daily.file_sha256(out/DAY/"receipt.json"), rule))


def test_market_day_reentry(tmp_path, monkeypatch):
    pin = source(tmp_path/"in")
    real = daily._write
    with monkeypatch.context() as m:
        def crash(path, events):
            if path.name.startswith("XSHG"):
                raise InterruptedError
            return real(path, events)
        m.setattr(daily, "_write", crash)
        with pytest.raises(InterruptedError):
            execute(tmp_path, pin)
    folder = tmp_path/"out"/DAY
    assert not (folder/"receipt.json").exists()
    first = folder/"XSHE-00000.parquet"
    stamp = first.stat().st_mtime_ns
    doc = execute(tmp_path, pin)
    assert doc == execute(tmp_path, pin)
    assert first.stat().st_mtime_ns == stamp
    assert doc["events"] == 200
    items = candidates(tmp_path)
    assert len(items) == 100 and {x["session"] for x in items} == {"AM", "PM", "tail"}
    assert len({x["intent_id"] for x in items}) == len(items)
    assert {x["board"] for x in items} == set(range(4))
    assert {x["side"] for x in items} == {"buy", "sell"}
    assert all(len(candidates(tmp_path, rule)) == 160 for rule in decay.RULES[1:])
    assert len(doc["contracts"]["pending"]) == 12
    first.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="漂移"):
        execute(tmp_path, pin)


@pytest.mark.parametrize("bad", ["date", "stats", "market"])
def test_no_data_page_before_boundary(tmp_path, monkeypatch, bad):
    def poison(rows):
        if bad == "date":
            rows[-1]["date"] = "2025-10-01"
        if bad == "market":
            rows[-1]["exchange"] = "XSHG"
    pin = source(tmp_path/"in", poison, stats=bad != "stats")
    monkeypatch.setattr(daily, "file_sha256", lambda *a: pytest.fail("payload hash"))
    monkeypatch.setattr(pq.ParquetFile, "iter_batches", lambda *a, **kw: pytest.fail("read"))
    with pytest.raises(ValueError, match="边界"):
        execute(tmp_path, pin)
    with pytest.raises(ValueError, match="开发期"):
        daily.freeze_day(tmp_path/"in", tmp_path/"out", "2025-10-01", pin)


def test_reject_future_and_uncovered(tmp_path):
    def poison(rows):
        rows[0]["feature_complete_ns"] = str(int(rows[0]["decision_ns"])+1)
        rows[1]["window_sequences"] = ""
        rows[-1]["window_available_ns"] = "1|2|3|"
    pin = source(tmp_path/"in", poison)
    doc = execute(tmp_path, pin)
    assert len(candidates(tmp_path)) == 97
    assert sum(v for k, v in doc["reasons"].items() if k.endswith("/completion")) == 4
    path = tmp_path/"in"/DAY/"manifest.json"
    spec = json.loads(path.read_bytes())
    spec["markets"]["XSHG"]["independent_r"] = False
    daily.sign(path, spec)
    pin = daily.file_sha256(path)
    with pytest.raises(ValueError, match="漂移"):
        execute(tmp_path, pin)
    daily.freeze_day(tmp_path/"in", tmp_path/"other", DAY, pin)
    out = tmp_path/"other"
    rows = list(decay.requests(out, DAY, daily.file_sha256(out/DAY/"receipt.json"), decay.RULES[0]))
    assert len(rows) == 57 and all(r["exchange"] == "XSHE" for r in rows)


def book(d, lag=3*SEC, *, count=60):
    return dict(event_ns=d+1, received_ns=d+lag,
                bids=[[999-i, count] for i in range(10)],
                asks=[[1001+i, count] for i in range(10)])


def post(key):
    d = key["decision_ns"]
    return dict(key, covered=True, independent_r=True,
                books=[book(d+h*SEC) for h in (0, *daily.HOLDS) if d+(h+3)*SEC < daily.CLOSE])


def test_vertical_cost_clock_poison_and_residuals(tmp_path):
    pin = source(tmp_path/"in")
    execute(tmp_path, pin)
    items = candidates(tmp_path)
    opens = [r for r in items if r["decision_ns"] == T]
    for intent in opens:
        packet = post(intent)
        packet["books"][:0] = [book(T, 3*SEC-1), dict(book(T), event_ns=T, received_ns=T+3*SEC-1)]
        z = decay.probe(intent, packet)[15]
        a, b = z["entry"], z["exit"]
        n = 200 if intent["board"] == 1 else 100
        impact = 240 if n == 200 else 40
        assert a["impact"] == b["impact"] == impact
        assert a["ack"] == T+3*SEC+50_000_000
        assert z["net_1e7"] == (-2*n-2*impact)*100000-a["fee"]-b["fee"]
        packet["books"] = [book(T), book(T+15*SEC, count=1)]
        z = decay.probe(intent, packet)[15]
        assert z["pending"] == n-10 and z["net_1e7"] is None
        packet["books"] = []
        assert decay.probe(intent, packet)[15]["status"] == "not_opened"
        with pytest.raises(ValueError):
            decay.probe(intent, dict(packet, date="2025-10-01"))
    late = next(r for r in items if r["decision_ns"] == TAIL)
    assert decay.probe(late, post(late))[15]["exit_reason"] == "session_end"
    assert items == candidates(tmp_path)


def test_pre_only_batches_and_future_mutation(tmp_path, monkeypatch):
    pin = source(tmp_path/"in")
    execute(tmp_path, pin)
    before = candidates(tmp_path)
    other = tmp_path/"poison"

    def change(rows):
        for r in rows:
            if r["code"] in ("000001", "000002") and int(r["decision_ns"]) > T:
                r.update(proof_reason="no_predecessor", window_path="", window_sha256="")

    new_pin = source(other/"in", change)
    monkeypatch.setattr(daily, "BATCH", 7)
    execute(other, new_pin)
    after = candidates(other)
    assert len(after) < len(before)
    assert [x for x in before if x["decision_ns"] <= T] == [x for x in after if x["decision_ns"] <= T]
    # 未参与事前验签的同股、跨股 post 完整性均不能改变当前申请。
    for base in (tmp_path, other):
        (base/"in"/DAY/"post.json").write_text('{"future_fill":true,"labels":[0]}')
    assert candidates(other) == after


@pytest.mark.parametrize("mutate", [
    lambda rows: rows.pop(1),
    lambda rows: rows[1].update(code=rows[0]["code"]),
    lambda rows: rows[0].update(code="000003"),
    lambda rows: rows[0].update(decision_ns=str(TAIL)),
])
def test_grid_full_keys(tmp_path, mutate):
    pin = source(tmp_path/"in", mutate)
    with pytest.raises(ValueError):
        execute(tmp_path, pin)
    assert not (tmp_path/"out"/DAY/"receipt.json").exists()


def test_arrival_edges_no_mid_or_lunch(tmp_path):
    pin = source(tmp_path/"in")
    execute(tmp_path, pin)
    item = next(x for x in candidates(tmp_path) if x["decision_ns"] == T)
    for delta in (3, 6):
        packet = dict(post(item), books=[book(T, delta*SEC)])
        assert decay.probe(item, packet)[15]["entry"]["received"] == T+delta*SEC
    for books in ([book(T), book(T)], [book(T, 6*SEC+1)], [dict(book(T), event_ns=T)]):
        z = decay.probe(item, dict(post(item), books=books))[30]
        assert z["status"] == "not_opened" and z["net_1e7"] is None
    for bad in (dict(book(T), asks=[[123, 100]]), dict(book(T), event_ns=T+3*SEC),
                dict(book(T), bids=[[0, 0]]+book(T)["bids"][1:])):
        with pytest.raises(ValueError):
            decay.probe(item, dict(post(item), books=[bad]))
    midday = dict(item, decision_ns=daily.ws.abi.AM_CLOSE_NS-10*SEC)
    result = decay.probe(midday, post(midday))
    assert all(x["status"] == "pending" and x["exit_reason"] == "session_end"
               for x in result.values())


def test_mature_inner_days_only(monkeypatch, tmp_path):
    from scripts.t0_stage0_contracts import FIRST, LAST, PROBES

    def days(start, end, n):
        all_days = [start+timedelta(days=i) for i in range((end-start).days+1)]
        valid = [x.isoformat() for x in all_days if x.weekday() < 5]
        mandatory = set(PROBES) | {valid[0], valid[-1]}
        return sorted(sorted(valid, key=lambda d: d not in mandatory)[:n])

    cal = (days(date.fromisoformat(FIRST), date(2024, 6, 28), 117)
           + days(date(2024, 7, 1), date.fromisoformat(LAST), 308))
    assert decay.inner_days(cal, cal[117]) == cal[87:117]
    assert decay.inner_days(cal, cal[403]) == cal[373:403]
    rule = decay.RULES[0]
    test = cal[139]
    pins = dict.fromkeys(cal[109:139], "a"*64)
    with pytest.raises(ValueError):
        decay.inner_decay(cal, test, tmp_path, dict(pins, **{test: "a"*64}), post, rule)
    with pytest.raises(ValueError):
        decay.inner_days(cal, cal[140])
    seen = []

    def synthetic(out, day, pin, name):
        seen.append(day)
        yield dict(date=day, exchange="XSHE", code="000001", decision_ns=T, session="AM",
                   event_id="open", side="buy", intent_id="i", evidence_sha256=pin, rule=name,
                   sigma_bp=100, board=2)

    def fading(key):
        packet = post(key)
        for frame, bid in zip(packet["books"][1:], [1021, 1016, 1006, 1000], strict=True):
            frame["bids"] = [[bid-i, 100] for i in range(10)]
            frame["asks"] = [[bid+1+i, 100] for i in range(10)]
        return packet

    monkeypatch.setattr(decay, "requests", synthetic)
    result = decay.inner_decay(cal, test, tmp_path, pins, fading, rule)
    assert seen == cal[109:139]
    z = result["groups"]["XSHE/2/AM/buy"]
    assert z["counts"]["conditional_closed"] == 30 and z["first_half_horizon_s"] == 60
