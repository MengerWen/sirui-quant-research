"""实收压力衰减、同刻同伴、尾损标注的合成穿透。"""
import json

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from . import replenish as r
from . import test_day_intents as fixture
from .test_window import DAY, SEC, T, seal
from .day_intents import file_sha256, sign

CODES = ("000001", "000002", "000003", "300001", "600001", "688001")


def observation(code, t):
    raw = fixture.row(code, t)
    old = t-7*SEC
    new = t-8*SEC
    for key in ("window_path", "window_available_ns"):
        for offset in (-7, 0, 1):
            raw[key] = raw[key].replace(str(old+offset), str(new+offset))
    raw["max_spacing_ns"] = str(8*SEC)
    buy = code == "000002"
    bid, ask = (1000, 3000) if buy else (3000, 1000)
    book = []
    for i, at in enumerate((t-16*SEC, new, t-1)):
        book.append(dict(date=DAY, exchange=raw["exchange"], code=code, event_ns=at-7,
                         source_received_ns=at, feature_available_ns=at+1, independent_r=True,
                         covered=True, bid10=500 if i == 1 and buy else bid,
                         ask10=500 if i == 1 and not buy else ask))
    return seal(raw), book


def source(root, change=None, with_book=True, industry=True, codes=CODES):
    fixture.source(root, codes=codes)
    folder = root/DAY
    spec = json.loads((folder/"manifest.json").read_bytes())
    depth = []
    for m in r.daily.MARKETS:
        raw = []
        for t in sorted([*r.standalone.SLOTS, fixture.TAIL]):
            for code in codes:
                if code.startswith("6") != (m == "XSHG"):
                    continue
                x, q = observation(code, t)
                raw.append(x)
                depth.extend(q)
        path = folder/(m+".pre.parquet")
        pq.write_table(pa.Table.from_pylist(raw).select(r.daily.FIELDS), path,
                       row_group_size=3 if codes is CODES else 8192)
        spec["markets"][m]["sha256"] = file_sha256(path)
    sign(folder/"manifest.json", spec)
    pin = file_sha256(folder/"manifest.json")
    if change:
        change(depth)
    if with_book:
        pq.write_table(pa.Table.from_pylist(depth).select(r.sources.COLUMNS["book"]),
                       folder/"book.parquet", row_group_size=8 if codes is CODES else 8192)
    i = {"000001": "A", "000002": "A", "000003": "B", "300001": "A"} if industry else {}
    sign(folder/"context.json", dict(day=DAY, manifest=pin, industry=i,
         mapping_date="2025-09-29" if i else None,
         book=file_sha256(folder/"book.parquet") if with_book else None))
    return pin, file_sha256(folder/"context.json")


def execute(base, pins):
    return r.main(["--input", str(base/"in"), "--out", str(base/"out"), "--day", DAY,
                   "--manifest-sha256", pins[0], "--context-sha256", pins[1]])


def intents(base):
    out = base/"out"
    return list(r.requests(out, DAY, file_sha256(out/DAY/"receipt.json")))


def test_recovery_equivalence_and_original_flow():
    raw, depth = observation("000002", T)
    book = pd.DataFrame(depth)
    original = pd.DataFrame([dict(code="000002", exchange="XSHE", decision_ns=T)])
    r.sources._lookup(original, book, "recovery", r.STEP)
    frame = pd.DataFrame([raw])
    old = r.ws.verify(frame, DAY, "XSHE", receipt_tail=True).iloc[0]
    computed = r._features(frame, pd.Series([True]), book.set_index(["code", "source_received_ns"]))
    x = computed.iloc[0]
    assert x.recovery == original.recovery.iloc[0] == 1
    assert x.early_rmb+x.late_rmb == pytest.approx(old.signed_rmb)
    assert x.early_rmb == -1998 and x.late_rmb == 1001
    assert x.score == pytest.approx(1998/2999)
    assert old.alignment < 0 < x.score


def test_same_tick_across_batches_and_industry(tmp_path, monkeypatch):
    pins = source(tmp_path/"in")
    doc = execute(tmp_path, pins)
    before = intents(tmp_path)
    assert len(before) == doc["selected"] == 120
    assert doc["events"] == 240
    assert len({x["intent_id"] for x in before}) == 120
    assert {x["session"] for x in before} == {"AM", "PM", "tail"}
    assert len({x["fingerprint"] for x in doc["registration"]["pending"]}) == 8
    assert doc["registration"]["inherited"] == {"main": 20, "factor": 471}
    cut = {x["code"]: x for x in before if x["decision_ns"] == T}
    assert cut["000001"]["rank"] == 1 and cut["000003"]["rank"] == 2
    assert cut["000001"]["side"] == "sell" and cut["000002"]["side"] == "buy"
    assert cut["000002"]["industry_sync_mean"] == pytest.approx(cut["000001"]["score"])
    assert cut["000001"]["board_sync_n"] == 2 and cut["000001"]["industry_sync_n"] == 1
    assert cut["000003"]["industry_sync_mean"] is None
    assert cut["300001"]["board_sync_mean"] is None
    assert cut["000001"]["amplitude_bp"] == pytest.approx(cut["000001"]["score"]*100)
    b = tmp_path/"b"
    monkeypatch.setattr(r.daily, "BATCH", 7)
    execute(b, source(b/"in"))
    assert intents(b) == before


def test_missing_depth_and_mapping(tmp_path):
    doc = execute(tmp_path, source(tmp_path/"in", with_book=False))
    assert doc["events"] == 240 and not intents(tmp_path)
    assert all(k.endswith("missing_depth") for k in doc["reasons"])
    b = tmp_path/"b"
    execute(b, source(b/"in", industry=False))
    values = intents(b)
    assert len(values) == 120 and all(x["industry_sync_mean"] is None for x in values)


@pytest.mark.parametrize("change", ["equal", "late", "units", "same_r", "missing"])
def test_local_missing_proof(tmp_path, change):
    def poison(depth):
        frame = next(q for q in depth if q["code"] == "000001" and q["source_received_ns"] == T-1)
        if change == "equal":
            frame["event_ns"] = frame["source_received_ns"]
        if change == "late":
            frame["feature_available_ns"] = T+1
        if change == "units":
            frame["bid10"] *= 100
        if change == "same_r":
            depth.append(frame.copy())
        if change == "missing":
            depth.remove(frame)
    doc = execute(tmp_path, source(tmp_path/"in", poison))
    assert doc["selected"] == 119
    assert sum(v for k, v in doc["reasons"].items() if k.endswith("missing_depth")) == 2


def test_input_firewall(tmp_path, monkeypatch):
    pins = source(tmp_path/"in", lambda q: q[-1].update(date="2025-10-01"))
    monkeypatch.setattr(r.sources, "read_day", lambda *a: pytest.fail("data page"))
    with pytest.raises(ValueError, match="单日"):
        execute(tmp_path, pins)
    ctx = tmp_path/"in"/DAY/"context.json"
    sign(ctx, dict(json.loads(ctx.read_bytes()), mapping_date=DAY))
    with pytest.raises(ValueError, match="行业"):
        execute(tmp_path, (pins[0], file_sha256(ctx)))


def test_restart_future_poison_and_limit_lock(tmp_path, monkeypatch):
    pins = source(tmp_path/"in")
    write = r.daily._write
    folder = tmp_path/"out"/DAY
    with monkeypatch.context() as m:
        def crash(path, events):
            if path.name.startswith("XSHG"):
                raise InterruptedError
            return write(path, events)
        m.setattr(r.daily, "_write", crash)
        with pytest.raises(InterruptedError):
            execute(tmp_path, pins)
    assert not (folder/"receipt.json").exists()
    checkpoint = folder/"XSHE-00000.parquet"
    stamp = checkpoint.stat().st_mtime_ns
    doc = execute(tmp_path, pins)
    assert execute(tmp_path, pins) == doc and checkpoint.stat().st_mtime_ns == stamp
    before = intents(tmp_path)
    for code in ("000001", "000002"):
        item = next(x for x in before if x["decision_ns"] == T and x["code"] == code)
        sell = item["side"] == "sell"
        packet = dict(fixture.post(item), upper_cents=1100, lower_cents=900)
        ordinary = r.labels(item, packet)[15]
        assert ordinary["status"] == "closed"
        assert ordinary["net_1e7"] == -280*100000-ordinary["entry"]["fee"]-ordinary["exit"]["fee"]
        locked = packet["books"][1]
        locked["bids"] = [[1100, 500]]+[[0, 0]]*9 if sell else [[0, 0]]*10
        locked["asks"] = [[0, 0]]*10 if sell else [[900, 500]]+[[0, 0]]*9
        z = r.labels(item, packet)[15]
        assert z["pending"] == 100 and z["net_1e7"] is None
        flag = "upper_no_repurchase" if sell else "lower_no_sale"
        assert z[flag] is True and z["D_minus_cents" if sell else "D_plus_cents"] == 10140
        assert r.labels(item, dict(packet, books=packet["books"][:1]))[15][flag] is None
        assert r.labels(item, dict(packet, upper_cents=None, lower_cents=None))[15][flag] is None
        packet["books"][1] = fixture.book(T+15*SEC, count=1)
        z = r.labels(item, packet)[15]
        assert z["pending"] == 90 and z[flag] is False and z["net_1e7"] is None
        packet["books"].clear()
        assert r.labels(item, packet)[15]["status"] == "not_opened"
    (tmp_path/"in"/DAY/"post.json").write_text('{"labels":true,"fillable":false}')
    assert intents(tmp_path) == before
    checkpoint.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="漂移"):
        execute(tmp_path, pins)


def test_future_depth_and_half_window_boundary(tmp_path):
    execute(tmp_path, source(tmp_path/"in"))
    baseline = intents(tmp_path)

    def poison(depth):
        for book in depth:
            if book["source_received_ns"] > T and book["code"] in ("000001", "000002"):
                book["bid10"] = 1

    changed = tmp_path/"changed"
    execute(changed, source(changed/"in", poison))
    after = intents(changed)
    assert len(after) < len(baseline)
    assert [x for x in after if x["decision_ns"] <= T] == [
        x for x in baseline if x["decision_ns"] <= T]
    spec = json.loads((tmp_path/"in"/DAY/"manifest.json").read_bytes())
    roster = json.loads((tmp_path/"in"/DAY/"roster.json").read_bytes())
    raw = [fixture.row("000001", T), fixture.row("000002", 46810*SEC)]
    raw[1].update(trigger="-2", proof_group="tail_frame")
    rows = r.freeze_batch(pd.DataFrame(raw), spec, roster, "XSHE", None, {})
    assert set(rows.reason) == {"missing_half", "session"}
    assert not rows.eligible.any()


def test_label_scope_and_maturity(tmp_path, monkeypatch):
    pins = source(tmp_path/"in")
    execute(tmp_path, pins)
    pin = file_sha256(tmp_path/"out"/DAY/"receipt.json")
    monkeypatch.setattr(r.decay, "inner_days", lambda calendar, start: [DAY])
    with pytest.raises(ValueError, match="内折"):
        list(r.inner_labels([], DAY, tmp_path/"out", {DAY: pin, "extra": pin},
                            lambda key: pytest.fail("post before fold check")))
    pairs = list(r.inner_labels([], DAY, tmp_path/"out", {DAY: pin}, fixture.post))
    assert len(pairs) == 120
    for intent, results in pairs:
        assert not intent["signal_completion_proven"]
        assert set(results) == set(r.daily.HOLDS)
        for label in results.values():
            assert label["maturity_day"] == DAY
            if intent["decision_ns"] == fixture.TAIL:
                assert label["exit_reason"] == "session_end"
                assert label["pending"] and label["net_1e7"] is None
                assert label["upper_no_repurchase"] is None
