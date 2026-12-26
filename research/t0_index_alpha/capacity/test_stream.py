import struct
from datetime import date
from hashlib import sha256

import pytest

from . import compare, projection
from . import stream as s
from .day_source import INDEX, encode
from .prior import NAV

A, B = ("XSHE", "000001"), ("XSHG", "688001")
NS = 34500 * 10**9


def digest(raw):
    return sha256(raw).hexdigest()


def opening(day):
    prev = s.PREV[day]
    rows = [
        {
            "stock": k,
            "listed_date": "2019-01-01",
            "de_listed_date": None,
            "halted": False,
            "action": "none",
            "reference": 10,
            "previous_close": 10,
            "factor": 1,
            "limit_up": 11,
            "limit_down": 9,
            "sellable": 1000 if k == A else 0,
            "lot": [200, 1] if k == B else [100, 100],
        }
        for k in (A, B)
    ]
    proof = {k: digest(k.encode()) for k in s.PROOFS}
    ledger = (
        {"cash_fen": NAV - 1000000, "shares": [[A, 1000]]}
        if day == s.DAYS[0]
        else {
            "changes": [],
            "cash_delta_fen": 0,
            "parent_sha256": s.Carry(prev, NAV - 1000000, {A: 1000}).digest,
        }
    )
    return {
        "day": str(day),
        "previous": str(prev),
        "received": [str(day), NS - 1],
        "proofs": proof,
        "rows": rows,
        "ledger": ledger,
        "release": {
            "index": INDEX,
            "published": [str(prev), NS],
            "received": [str(prev), NS],
            "effective": [str(day), 0],
            "valid_through": str(day),
            "members": [A, B],
            "weights_ppb": [[A, 600000000], [B, 400000000]],
        },
    }


def inputs(day, packet, state=None):
    return s.adapt(day, NS, packet, {A: (1.0, 10.0, 0.0, 1.0, 1.0)}, state)


def test_axis_account_and_settled_change():
    assert len(s.DAYS) == 308 and s.PREV[s.DAYS[0]] == date(2024, 6, 28)
    assert s.PREV[date(2024, 10, 8)] == date(2024, 9, 30)
    assert s.PREV[date(2025, 2, 5)] == date(2025, 1, 27)
    assert s.DAYS[-1] == date(2025, 9, 30)
    d, e, f = s.DAYS[:3]
    a = inputs(d, opening(d))
    assert not a.issues and a.seed()["shares"] == {"000001": 1000}
    assert a.delta == {A: 1000000, B: 100000}
    out = compare(
        a.account.at, [], [a.account], [a.release], a.marks, buy_ppm=200, sell_ppm=500
    )[INDEX]
    assert out["free_left_fen"] == a.seed()["cash"] * 100
    b = opening(e)
    b["ledger"].update(changes=[[A, -100]], cash_delta_fen=99900)
    b["rows"][0]["sellable"] = 900
    v = inputs(e, b, a.state)
    assert v.account.held == {A: 900} and v.account.nav_fen == NAV - 100
    with pytest.raises(ValueError):
        v.seed()
    c = opening(f)
    c["rows"][0]["sellable"] = 800
    c["release"]["weights_ppb"] = [[A, 1000], [B, 999999000]]
    with pytest.raises(ValueError):
        inputs(f, c, v.state)
    c["ledger"]["parent_sha256"] = v.state.digest
    end = inputs(f, c, v.state)
    assert end.account.held == v.account.held and end.delta[A] == -800
    assert end.account.free_fen == NAV - 900100
    with pytest.raises(ValueError):
        inputs(f, c, a.state)
    c["ledger"] = opening(d)["ledger"]
    with pytest.raises(ValueError):
        inputs(f, c, v.state)


@pytest.mark.parametrize(
    "field,value,issue",
    [
        ("halted", None, "halt"),
        ("action", "split", "action"),
        ("listed_date", "2024-07-01", "listing"),
        ("de_listed_date", "2024-06-28", "listing"),
        ("reference", None, "reference"),
        ("previous_close", 9, "reference"),
        ("factor", 0, "factor"),
        ("sellable", None, "sellable"),
        ("sellable", 1001, "sellable"),
        ("lot", [1, 1], "lot"),
    ],
)
def test_evidence(field, value, issue):
    d = s.DAYS[0]
    x = opening(d)
    x["rows"][0][field] = value
    v = inputs(d, x)
    assert issue in v.issues and not v.delta and v.account is None
    with pytest.raises(ValueError):
        v.seed()


def test_no_inference_or_future():
    d = s.DAYS[0]
    for key in s.PROOFS:
        x = opening(d)
        del x["proofs"][key]
        assert key in inputs(d, x).issues
    for w in (0, -1, 1, True):
        x = opening(d)
        x["release"]["weights_ppb"][0][1] = w
        assert "weights" in inputs(d, x).issues
    x = opening(d)
    x["release"]["received"] = [str(d), NS + 1]
    assert "weights" in inputs(d, x).issues
    x = opening(d)
    x["received"] = [str(d), NS + 1]
    assert inputs(d, x).state is None
    x = opening(d)
    x["rows"][0]["stock"] = ("XSHE", "302132")
    with pytest.raises(ValueError):
        inputs(d, x)
    x = opening(d)
    x["rows"].append(x["rows"][0])
    with pytest.raises(ValueError):
        inputs(d, x)
    x = opening(d)
    x["rows"][0]["close"] = 123
    with pytest.raises(ValueError):
        inputs(d, x)


def fixture(root, monkeypatch, n=3):
    raw = b"000001\n"
    monkeypatch.setattr(projection, "AXIS", digest(raw))
    (root / "codes.txt").write_bytes(raw)
    (root / "joint-codes.txt").write_bytes(raw)
    (root / "projection").mkdir()
    (root / "opening").mkdir()
    proof = {
        "history": s.HISTORY,
        "calendar_sha256": s.CALENDAR,
        "codes_sha256": projection.AXIS,
        "days": {str(d): None for d in s.DAYS},
    }
    for day in s.DAYS[:n]:
        stamp = str(day)
        panel = [0.0] * 52
        panel[0], panel[2], panel[8], panel[9] = 1.0, 10.0, 1.0, 1.0
        raw = encode(opening(day))
        record = {
            "day": stamp,
            "previous": str(s.PREV[day]),
            "key_sha": digest(b"000001"),
            "rows": 1,
            "column_sha": [digest(struct.pack("<d", x)) for x in panel],
            "opening_sha256": digest(raw),
        }
        proof["days"][stamp] = record
        (root / "projection" / (stamp + ".bin")).write_bytes(
            struct.pack("<10sII7dI52d", stamp.encode(), 1, 52, *([0] * 7), 0, *panel)
        )
        (root / "opening" / (stamp + ".json")).write_bytes(raw)
    return proof


def run(root, proof, days=3):
    raw = encode(proof)
    (root / "manifest.json").write_bytes(raw)
    return s.run(root, digest(raw), root / "audit", days, NS)


def test_reentry_and_temporal_firewall(tmp_path, monkeypatch):
    root = tmp_path
    proof = fixture(root, monkeypatch)
    last = root / "projection" / (str(s.DAYS[2]) + ".bin")
    raw = last.read_bytes()
    last.write_bytes(raw[:-1])
    with pytest.raises(ValueError):
        run(root, proof)
    first = root / "audit" / (str(s.DAYS[0]) + ".json")
    before = first.read_bytes()
    last.write_bytes(raw)
    result = run(root, proof)
    assert result["ready"] == 3 and before == first.read_bytes()
    last.write_bytes(raw[:-8] + b"x" * 8)
    assert run(root, proof) == result
    bad = bytearray(raw)
    bad[-52 * 8 + 16] ^= 1
    last.write_bytes(bad)
    with pytest.raises(ValueError):
        run(root, proof)
    first.write_bytes(b"corrupt")
    last.write_bytes(raw)
    with pytest.raises(ValueError):
        run(root, proof)


def test_manifest_bound_before_source(tmp_path, monkeypatch):
    proof = fixture(tmp_path, monkeypatch, 0)
    assert run(tmp_path, proof, 308)["ready"] == 0
    proof["days"]["2025-10-01"] = None
    with pytest.raises(ValueError):
        run(tmp_path, proof)
    with pytest.raises(ValueError):
        s.projected(tmp_path, date(2025, 10, 1), None, ())


def test_incomplete_chain(tmp_path, monkeypatch):
    proof = fixture(tmp_path, monkeypatch)
    proof["days"][str(s.DAYS[0])]["opening_sha256"] = None
    out = run(tmp_path, proof)
    assert out["ready"] == 0 and out["missing_days"]["carry"] == 2


@pytest.mark.parametrize("first_halted", [False, True])
def test_relay_rollover_and_halt(first_halted):
    from research.t0_relay_ledger.dynamic_t1_ledger import DynamicT1RelayLedger

    d, e = s.DAYS[:2]
    packet = opening(d)
    packet["rows"][0]["halted"] = first_halted
    first = inputs(d, packet)
    assert not first.issues
    init = first.seed()
    assert init["shares"] == {A[1]: 1000} and init["marks"][A[1]] == 10
    assert init["cash"] * 100 == NAV - 1000000
    if first_halted:
        assert first.account.sellable[A] == first.delta[A] == 0
    up, down = first.price_limits()
    ledger = DynamicT1RelayLedger(
        current_date=str(d),
        initial_free_cash_rmb=init["cash"],
        initial_settled_shares=init["shares"],
        initial_marks=init["marks"],
        limit_up_prices=up,
        limit_down_prices=down,
    )
    ledger.assert_exact_spot_mv_audit()
    x = opening(e)
    x["rows"][0]["halted"] = True
    tomorrow = inputs(e, x, first.state)
    assert tomorrow.suspended == {A}
    assert tomorrow.delta[A] == tomorrow.account.sellable[A] == 0
    up, down = tomorrow.price_limits()
    ledger.end_of_day_rollover(str(e), next_limit_ups=up, next_limit_downs=down)
    ledger.assert_exact_spot_mv_audit()
    assert ledger.settled_live_shares == init["shares"]
    assert ledger.free_cash_rmb * 100 == tomorrow.account.free_fen
    assert ledger.total_equity_net_rmb * 100 == tomorrow.account.nav_fen == NAV


def test_complete_development_axis_and_late_poison(tmp_path, monkeypatch):
    proof = fixture(tmp_path, monkeypatch, 308)
    raw = encode(proof)
    (tmp_path / "manifest.json").write_bytes(raw)
    packets = s.iter_inputs(tmp_path, digest(raw), 308, NS)
    first, report = next(packets)
    assert first.seed()["shares"] and report["day"] == "2024-07-01"
    assert sum(r["ready"] for _, r in packets) == 307
    (tmp_path / "opening" / "2025-09-30.json").write_bytes(b"poison")
    packets = s.iter_inputs(tmp_path, digest(raw), 308, NS)
    assert next(packets)[1] == report
    assert all(next(packets)[1]["ready"] for _ in range(306))
    with pytest.raises(ValueError):
        next(packets)


def test_market_receipts_and_conservation():
    d = s.DAYS[0]
    x = opening(d)
    x["rows"][0]["stock"] = ("XSHG", A[1])
    with pytest.raises(ValueError):
        inputs(d, x)
    x = opening(d)
    x["previous"] = "2024-06-27"
    with pytest.raises(ValueError):
        inputs(d, x)
    x = opening(d)
    x["ledger"]["cash_fen"] += 1
    with pytest.raises(ValueError):
        inputs(d, x)
    x = opening(d)
    x["rows"][0]["sellable"] = 900
    assert "seed_settlement" in inputs(d, x).issues
    x = opening(d)
    x["proofs"]["members"] = x["proofs"]["weights"]
    assert "weights" in inputs(d, x).issues
    x = opening(d)
    del x["rows"][0]
    assert inputs(d, x).issues["missing_rows"] == 1


def test_synthetic_stream_budget(tmp_path, monkeypatch):
    """完整单日文件布局。合成轴仅在测试进程替换，外部生产入口不开放改轴。"""
    import time

    import psutil

    proof = fixture(tmp_path, monkeypatch, 0)
    sz = [("XSHE", f"{i:06d}") for i in range(1, 3001)]
    sh = [("XSHG", str(i)) for i in range(600000, 602000)]
    members = sz[:1200] + sh[:800]
    keys = "\n".join(k[1] for k in sz).encode()
    axis = keys + b"\n" + b"".join(k[1].encode() + b"\n" for k in sh)
    monkeypatch.setattr(projection, "AXIS", digest(axis))
    proof["codes_sha256"] = projection.AXIS
    for filename in ("codes.txt", "joint-codes.txt"):
        (tmp_path / filename).write_bytes(axis)
    n = len(sz)
    panel = [0.0] * 52
    panel[0], panel[2], panel[8] = 1.0, 10.0, 1.0
    body = struct.pack(f"<{n}I", *range(n))
    weights = [1.0 / 1200] * 1200 + [0.0] * (n - 1200)
    idx = 9
    columns = [digest(struct.pack("<d", v) * n) for v in panel]
    columns[idx] = digest(struct.pack(f"<{n}d", *weights))
    body += b"".join(
        struct.pack("<52d", *panel[:idx], w, *panel[idx + 1 :]) for w in weights
    )
    cash = NAV - 2000 * 1000 * 1000
    shares = dict.fromkeys(members, 1000)
    for i, day in enumerate(s.DAYS[:16]):
        packet = opening(day)
        row = packet["rows"][0]
        packet["rows"] = [dict(row, stock=k) for k in members]
        packet["release"].update(
            members=members,
            weights_ppb=[[k, 499999 + j % 3 + (j == 0)] for j, k in enumerate(members)],
        )
        if i == 0:
            packet["ledger"] = {"cash_fen": cash, "shares": list(shares.items())}
        else:
            packet["ledger"]["parent_sha256"] = s.Carry(
                s.PREV[day], cash, shares
            ).digest
        raw = encode(packet)
        proof["days"][str(day)] = {
            "day": str(day),
            "previous": str(s.PREV[day]),
            "rows": n,
            "column_sha": columns,
            "key_sha": digest(keys),
            "opening_sha256": digest(raw),
        }
        (tmp_path / "opening" / f"{day}.json").write_bytes(raw)
        (tmp_path / "projection" / f"{day}.bin").write_bytes(
            projection.HEADER.pack(str(day).encode(), n, 52, *([0.0] * 7)) + body
        )
    raw = encode(proof)
    (tmp_path / "manifest.json").write_bytes(raw)
    start = time.perf_counter()
    summary = s.run(tmp_path, digest(raw), tmp_path / "audit", 16, NS)
    elapsed = time.perf_counter() - start
    assert summary["ready"] == 16
    mem = psutil.Process().memory_info()
    evidence = {
        "synthetic": True,
        "days": 16,
        "members": len(members),
        "axis": 5000,
        "projected_rows": n,
        "seconds": elapsed,
        "rss_bytes": mem.rss,
        "peak_working_set_bytes": getattr(mem, "peak_wset", None),
        "diagnostic_only": True,
        "summary": summary,
    }
    (tmp_path / "synthetic-budget.json").write_bytes(encode(evidence))


def test_cli_audit_status(tmp_path, monkeypatch, capsys):
    import json
    import sys

    proof = fixture(tmp_path, monkeypatch)
    for complete in [True, False]:
        if not complete:
            proof["days"][str(s.DAYS[2])]["opening_sha256"] = None
        raw = encode(proof)
        (tmp_path / "manifest.json").write_bytes(raw)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "stream",
                "--root",
                str(tmp_path),
                "--manifest-sha256",
                digest(raw),
                "--output",
                str(tmp_path / str(complete)),
                "--days",
                "3",
                "--decision-ns",
                str(NS),
            ],
        )
        assert s.main() == (0 if complete else 2)
        report = json.loads(capsys.readouterr().out)
        assert report["ready"] == (3 if complete else 2)
        if not complete:
            assert report["missing_days"]["sellable"] == 1
    with pytest.raises(ValueError):
        s.run(tmp_path, "b" * 64, tmp_path / "bad", 3, NS)
    with pytest.raises(ValueError):
        s.run(tmp_path, digest(raw), tmp_path / "invalid", 60, NS)


def test_initial_suspension_resume_and_receipt(tmp_path, monkeypatch):
    import json
    from dataclasses import replace

    proof = fixture(tmp_path, monkeypatch)
    d, e = s.DAYS[:2]
    for day in (d, e):
        x = opening(day)
        if day == d:
            x["rows"][0]["halted"] = True
        else:
            x["rows"][0]["sellable"] = 400
            x["release"]["weights_ppb"] = [[A, 1000], [B, 999999000]]
        raw = encode(x)
        (tmp_path / "opening" / f"{day}.json").write_bytes(raw)
        proof["days"][str(day)]["opening_sha256"] = digest(raw)
    report = run(tmp_path, proof)
    assert report["missing_days"] == {} and report["ready"] == 3
    (first, a), (second, b), (third, c) = s.iter_inputs(
        tmp_path, report["manifest_sha256"], 3, NS
    )
    assert first.seed()["shares"] == {A[1]: 1000}
    assert first.certified_sellable[A] == 1000
    assert first.account.sellable[A] == first.delta[A] == 0
    assert first.target_shares[A] == 5820000
    assert a["suspended"] == 1 and b["suspended"] == c["suspended"] == 0
    assert second.account.sellable[A] == 400 and second.delta[A] == -400
    assert third.account.sellable[A] == 1000 and third.delta[A] == 1000000
    assert third.target_shares[A] == 5820000
    for v in (first, second, third):
        assert v.state.held == {A: 1000} and v.account.nav_fen == NAV
        assert v.state.cash == NAV - 1000000 and v.marks[A][0] == 1000
    with pytest.raises(ValueError):
        replace(first, certified_sellable={A: 900}).seed()
    assert run(tmp_path, proof) == report
    forged = json.loads((tmp_path / "audit" / f"{d}.json").read_bytes())
    forged["suspended"] = 0
    altered = tmp_path / "altered"
    altered.mkdir()
    (altered / f"{d}.json").write_bytes(encode(forged))
    with pytest.raises(ValueError, match="回读不符"):
        s.run(tmp_path, report["manifest_sha256"], altered, 3, NS)
    missing = opening(e)
    del missing["proofs"]["sellable"]
    assert inputs(e, missing, first.state).state is None
    evidence = {
        "synthetic": True,
        "summary": report,
        "reentry_identical": True,
        "tamper_rejected": True,
        "resume_missing_proof_rejected": True,
        "days": [
            {
                "day": str(v.state.day),
                "held": v.state.held[A],
                "cash_fen": v.state.cash,
                "nav_fen": v.account.nav_fen,
                "mark_fen": v.marks[A][0],
                "certified_sellable": v.certified_sellable[A],
                "suspended": A in v.suspended,
                "sellable": v.account.sellable[A],
                "target_shares": v.target_shares[A],
                "single_order_shares": v.delta[A],
            }
            for v in (first, second, third)
        ],
    }
    (tmp_path / "suspension-receipt.json").write_bytes(encode(evidence))


@pytest.mark.parametrize(
    "field,value,issue",
    [
        ("sellable", 900, "seed_settlement"),
        ("sellable", 0, "seed_settlement"),
        ("sellable", None, "sellable"),
        ("action", "split", "action"),
        ("settlement", None, "settlement"),
        ("halt", None, "halt"),
        ("action", None, "action"),
    ],
)
def test_initial_suspension_requires_proof(field, value, issue):
    d = s.DAYS[0]
    x = opening(d)
    x["rows"][0]["halted"] = True
    if value is None:
        del x["proofs"][field]
    else:
        x["rows"][0][field] = value
    v = inputs(d, x)
    assert v.issues[issue] and v.state is None
    with pytest.raises(ValueError):
        v.seed()


@pytest.mark.parametrize(
    "key", ["pending_orders", "open_positions", "frozen_cash_fen", "margin"]
)
def test_unsettled_snapshot_rejected(key):
    d, e = s.DAYS[:2]
    first = inputs(d, opening(d))
    for day, state in [(d, None), (e, first.state)]:
        x = opening(day)
        x["ledger"][key] = 1
        with pytest.raises(ValueError):
            inputs(day, x, state)
