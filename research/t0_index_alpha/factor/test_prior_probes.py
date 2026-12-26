"""合成日片，独立构造触发、主动成交、退出和多层签收。"""
import gzip
from hashlib import sha256
import json
from pathlib import Path

import pytest

from . import prior_probes as p

DAY = "2024-09-25"
S = 10**9
D = 34505*S
X = 40800*S
CODES = ["000001", "000002", "000003", "300001", "600001", "600002", "688001", "688002"]
GRID = [t*S for t in (34260, 34500, 34505, 34800, 35100, 35700, 36300, 37200, 38100,
                      39000, 39900, 40800, 47100, 48300, 49800, 51300, 52500, 53100, 53400)]
KEY = "experiment,research_only,trading_eligible,date,exchange,code,decision_ns,side,"
HEAD = {
    "signals": "cutoff_ns,reason,frames,first_r_ns,last_r_ns,bid10_rmb,ask10_rmb,depth_bias,"
               "flow_15s,strength,input_digest",
    "probes": "requested,arrival_ns,event_ns,received_ns,price_cents,shares,cash_cents,"
              "impact_cents,fee_1e7,ack_ns,terminal_ack_ns,reason,exit_status,pending",
    "exit1120": "exit_decision_ns,exit_side,entry_shares,entry_ack_ns,entry_fee_1e7,entry_fills,"
                "exit_requested,exit_arrival_ns,exit_event_ns,exit_received_ns,exit_price_cents,"
                "exit_shares,exit_cash_cents,exit_impact_cents,exit_fee_1e7,exit_ack_ns,"
                "exit_terminal_ack_ns,exit_reason,exit_fills,pending,status",
}


def leg(c, d, side):
    n = 200 if c.startswith("688") else 100
    buy = side == "buy"
    t = d+3*S
    if c == "600002":
        return [n, t, 0, 0, 0, 0, 0, 0, 0, 0, d+6050000000, "no_fresh_book"], ""
    if c == "000002" and d == D and buy:
        return [n, t, t-1, t, 0, 0, 0, 0, 0, 0, t+50000000, "no_quote"], ""
    price = (1012 if d == X else 1001) - (0 if buy else 2)
    partial = (c == "000002" and d == D or c == "600001" and d == X and not buy
               or c == "688001" and d == D and buy)
    qty = n-20 if partial else n
    delta = 1 if buy else -1
    charges = 9 if buy else 59
    fills = [(qty-40, price), (40, price+delta)]
    cash = price*qty+40*delta
    prints = "".join(f"{q}:{b}:{q*b*charges}|" for q, b in fills)
    return [n, t, t-1, t, price, qty, cash, 40, cash*charges, t+50000000, t+50000000,
            "partial" if partial else "filled"], prints


def make_rows():
    rows = {name: [] for name in HEAD}
    for c in CODES:
        for d in GRID:
            for side, other in [("buy", "sell"), ("sell", "buy")]:
                key = ["true", "false", DAY, "XSHG" if c.startswith("6") else "XSHE", c, d, side]
                prefix = ["receipt_flow_assumed_1s_v1", *key]
                down = c in {"600001", "000002", "688002"}
                sign = -1 if down else 1
                flow = 0 if c == "300001" else sign*0.25
                if c == "000003":
                    values = ["missing", 0, 0, 0, "", "", "", "", "", ""]
                else:
                    values = ["ok" if flow else "neutral", 6, d-16*S, d-S,
                              1 if down else 3, 3 if down else 1, sign*0.5, flow,
                              flow if side == "buy" else -flow, "a"*64]
                rows["signals"].append([*prefix, d-S, *values])
                entry, prints = leg(c, d, side)
                rows["probes"].append([*prefix, *entry, "pending_rule", entry[5]])
                if d != D:
                    continue
                n = entry[5]
                if n == entry[0]:
                    close, exits = leg(c, X, other)
                else:
                    close, exits = [0]*11+["odd_lot" if n else "no_entry"], ""
                pending = n-close[5]
                rows["exit1120"].append(["receipt_flow_assumed_1s_exit1120_v1", *key, X,
                                         other, n, entry[9], entry[8], prints, *close, exits,
                                         pending, "not_opened" if not n else "pending" if pending else "closed"])
    return rows


def fixture(tmp, mutate=None):
    tmp.mkdir(parents=True, exist_ok=True)
    roster = tmp/(DAY+".json")
    roster.write_text(json.dumps(dict(date=DAY, prior_date="2024-09-24", codes=CODES,
                                      scope="prior_session_reference", source_sha256="1"*64)))
    pin = sha256(roster.read_bytes()).hexdigest()
    i = dict(day=DAY, mode="synthetic", roster_sha256=pin, stocks=len(CODES), binary="2"*64,
             driver=p.DRIVER, prior_driver=p.PRIOR_DRIVER, cutoff_lag_ns=S, research_only=True,
             trading_eligible=False, source_identity_proven=False, coverage_proven=False,
             factor_completion_proven=False, experiment=p.NAME, probe_experiment=p.BASE,
             roster_scope=p.SCOPE, prior_date="2024-09-24", preopen_verified=False,
             roster_assumption="previous_session_known", exit_experiment=p.NAME,
             exit_status="assumed_1120_anchor_only", exit_decision_ns=X)
    root = tmp/p.SCOPE/p.NAME/"synthetic"/DAY
    root.mkdir(parents=True)
    rows = make_rows()
    if mutate:
        mutate(rows)
    doc = dict(identity=i, source=dict(day=DAY, stocks=len(CODES), source="synthetic"))

    def sign(name, data):
        payload = json.dumps(dict(data, seal=p.digest(data)), sort_keys=True).encode()
        (root/(name+".json")).write_bytes(payload)
        return sha256(payload).hexdigest()

    from collections import Counter
    for name, values in rows.items():
        body = (KEY+HEAD[name]+"\n"+"".join(",".join(map(str, row))+"\n" for row in values)).encode()
        raw = gzip.compress(body, mtime=0)
        (root/(name+".csv.gz")).write_bytes(raw)
        k = {"signals": 9, "probes": 19, "exit1120": 25}[name]
        doc[name] = sign(name, dict(identity=i, kind=name, reasons=Counter(r[k] for r in values),
                                    rows=len(values), bytes=len(raw), sha256=sha256(raw).hexdigest(),
                                    stream_sha256=sha256(body).hexdigest()))
    summary = sign("summary", doc)
    return ["--day", DAY, "--roster", str(roster), "--roster-sha256", pin, "--input", str(tmp),
            "--summary-sha256", summary, "--synthetic", "--out", str(tmp/"audit")]


def test_primary(tmp_path):
    out = p.main(fixture(tmp_path))
    assert out["coverage"] == dict(roster=8, buy=3, sell=3, missing=1, neutral=1)
    assert not out["trading_eligible"] and out["research_only"]
    assert all(c not in json.dumps(out) for c in ['"'+code+'"' for code in CODES])
    z = out["groups"]["XSHE/00/buy"]
    assert z["roster"] == 3 and z["aligned"]["opened"] == 1 and z["opposite"]["not_opened"] == 1
    assert z["aligned"]["entry_fee_1e7"] == 100140*9
    assert z["aligned"]["exit_fee_1e7"] == 100960*59
    assert z["aligned"]["matched_shares"] == 100
    pair = z["paired"]
    assert pair["both_closed"] == 1
    assert pair["conditional"]["aligned_net_1e7"] == 820*100000-100140*9-100960*59
    assert pair["conditional"]["opposite_net_1e7"] == (99860-101240)*100000-99860*59-101240*9
    assert out["groups"]["XSHG/68/buy"]["aligned"]["pending_shares"] == 180
    assert out["groups"]["XSHG/60/buy"]["opposite"]["pending_shares"] == 20
    assert out["groups"]["XSHG/60/sell"]["paired"]["conditional"] is None
    assert out["groups"]["XSHG/68/buy"]["aligned"]["pending_by_reason"] == {"odd_lot": 180}
    assert out["groups"]["XSHG/60/buy"]["opposite"]["pending_by_reason"] == {"partial": 20}
    assert z["opposite"]["entry_unfilled_by_reason"] == {"no_quote": 100}


def audit_root(tmp):
    return tmp/"audit"/"synthetic"/DAY


def source_root(tmp):
    return tmp/p.SCOPE/p.NAME/"synthetic"/DAY


def _change_future(rows, code):
    # 仅移除该股 D 后入场报价。两侧原有方向及退出时点的帧保持原样。
    for r in rows["probes"]:
        if r[5] == code and r[6] == D:
            r[8:] = [100, D+3*S, 0, 0, 0, 0, 0, 0, 0, 0, D+6050000000,
                     "no_fresh_book", "pending_rule", 0]
    for r in rows["exit1120"]:
        if r[5] == code:
            r[10:] = [0, 0, 0, "", *([0]*11), "no_entry", "", 0, "not_opened"]


@pytest.mark.parametrize("code", ["000001", "000002", "600001"])
def test_future_poison_does_not_reselect(tmp_path, code):
    base = p.main(fixture(tmp_path/"original"))
    after = p.main(fixture(tmp_path/"poison", lambda r: _change_future(r, code)))
    assert base["input_sha256"] != after["input_sha256"]
    assert base["groups"] != after["groups"]
    assert base["frozen_sha256"] == after["frozen_sha256"]
    assert base["directions_sha256"] == after["directions_sha256"]
    assert base["coverage"] == after["coverage"]
    if code == "000001":
        pair = after["groups"]["XSHE/00/buy"]["paired"]
        assert pair["frozen"] == 1 and pair["both_closed"] == 0 and pair["conditional"] is None


@pytest.mark.parametrize("table,i,col,value", [
    ("signals", 0, 3, "2024-09-26"), ("signals", 4, 8, D), ("signals", 4, 7, "sell"),
    ("signals", 5, 17, "0.25"), ("signals", 5, 18, "b"*64),
    ("signals", 6, 6, D), ("signals", 35, 4, "XSHG"),
    ("probes", 4, 10, D), ("probes", 4, 11, D+6*S+1), ("probes", 4, 12, 1002),
    ("probes", 4, 16, 100140*9+1), ("probes", 4, 17, D+3049999999),
    ("probes", 4, 18, D+3050000001), ("probes", 35, 5, "000002"),
    ("exit1120", 0, 3, "2025-10-01"), ("exit1120", 0, 8, X-1),
    ("exit1120", 0, 9, "buy"), ("exit1120", 0, 11, D+3000000000),
    ("exit1120", 0, 13, "60:1001:540541|40:1002:360719|"),
    ("exit1120", 0, 22, 100960*59+1), ("exit1120", 0, 23, X+3049999999),
    ("exit1120", 0, 27, 1), ("exit1120", 0, 28, "pending"),
    ("exit1120", 0, 26, "60:1009:3571860|40:1010:2383600|"),
])
def test_resealed_invalid_data(tmp_path, table, i, col, value):
    def poison(rows):
        rows[table][i][col] = value
    argv = fixture(tmp_path, poison)
    with pytest.raises(ValueError):
        p.main(argv)
    assert (audit_root(tmp_path)/"frozen.json").exists() == (table != "signals")
    assert not (audit_root(tmp_path)/"audit.json").exists()


def test_conflicting_reference_despite_internal_conservation(tmp_path):
    def mutate(rows):
        # 退出卖出均价、冲击、费用和逐笔彼此一致，但与同刻探针差一分。
        r = rows["exit1120"][0]
        r[18], r[20], r[22] = 1011, 101060, 101060*59
        r[26] = f"60:1011:{60*1011*59}|40:1010:{40*1010*59}|"
    with pytest.raises(ValueError, match="反向主动"):
        p.main(fixture(tmp_path, mutate))


def test_same_receipt_across_directions(tmp_path):
    def mutate(rows):
        r = rows["probes"][4]
        for k in (11, 17, 18):
            r[k] += 1
    with pytest.raises(ValueError, match="双向帧"):
        p.main(fixture(tmp_path, mutate))


def test_freeze_before_payload_restart(tmp_path, monkeypatch):
    argv = fixture(tmp_path)
    marker = audit_root(tmp_path)/"frozen.json"
    report = marker.with_name("audit.json")
    original = Path.open
    seen = []

    def interrupt(path, *a, **kw):
        if path.name.startswith(("probes.", "exit1120.")):
            assert marker.exists()
            seen.append(path.name)
            raise InterruptedError
        return original(path, *a, **kw)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", interrupt)
        with pytest.raises(InterruptedError):
            p.main(argv)
    assert seen == ["probes.json"] and not report.exists()
    frozen = marker.read_bytes()
    result = p.main(argv)
    assert p.main(argv) == result and marker.read_bytes() == frozen
    assert result["frozen_sha256"] == sha256(frozen).hexdigest()
    report.write_bytes(b"{}")
    with pytest.raises(ValueError, match="漂移"):
        p.main(argv)


def test_missing_signal_prevents_future_reads(tmp_path, monkeypatch):
    argv = fixture(tmp_path)
    (source_root(tmp_path)/"signals.csv.gz").write_bytes(b"tamper")
    original = Path.open

    def guard(path, *a, **kw):
        if path.name.startswith(("probes.", "exit1120.")):
            pytest.fail("read before freeze")
        return original(path, *a, **kw)
    monkeypatch.setattr(Path, "open", guard)
    with pytest.raises(ValueError):
        p.main(argv)
    assert not (audit_root(tmp_path)/"frozen.json").exists()


@pytest.mark.parametrize("target", ["--roster-sha256", "--summary-sha256"])
def test_pin_before_table(tmp_path, target, monkeypatch):
    argv = fixture(tmp_path)
    argv[argv.index(target)+1] = "0"*64
    monkeypatch.setattr(p, "_rows", lambda *a: pytest.fail("opened table"))
    with pytest.raises(ValueError):
        p.main(argv)


def test_cross_day_before_io(tmp_path, monkeypatch):
    argv = fixture(tmp_path)
    argv[1] = "2025-10-01"
    monkeypatch.setattr(p, "_pinned", lambda *a, **kw: pytest.fail("opened file"))
    with pytest.raises(SystemExit):
        p.main(argv)


@pytest.mark.parametrize("day", list(p.PRIOR))
def test_exec_compatibility(tmp_path, monkeypatch, day):
    """只读引入上游协议，在本测试目录内签收合成字节，不启动执行程序。"""
    from collections import Counter
    from io import BytesIO
    import os
    import research.t0_index_alpha as pkg
    if "FACTOR_EXEC_PARENT" in os.environ:
        monkeypatch.setattr(pkg, "__path__", [*pkg.__path__, os.environ["FACTOR_EXEC_PARENT"]])
    producer = pytest.importorskip("research.t0_index_alpha.exec.prior_session_reference")
    sim = producer.sim
    assert producer.digest(Path(sim.__file__)) == p.DRIVER
    assert producer.digest(Path(producer.__file__)) == p.PRIOR_DRIVER
    roster = tmp_path/(day+".json")
    roster.write_text(json.dumps(dict(date=day, prior_date=p.PRIOR[day], codes=CODES,
                                      scope=p.SCOPE, source_sha256="1"*64)))
    pin = producer.digest(roster)
    codes, _ = producer.universe(day, roster, pin)
    root = tmp_path/p.SCOPE/p.NAME/"synthetic"/day
    root.mkdir(parents=True)
    i = dict(day=day, mode="synthetic", roster_sha256=pin, stocks=len(codes), binary="2"*64,
             driver=p.DRIVER, cutoff_lag_ns=S, research_only=True, trading_eligible=False,
             source_identity_proven=False, coverage_proven=False, factor_completion_proven=False,
             **producer.identity(day))
    for name, rows in make_rows().items():
        for row in rows:
            row[3] = day
        body = (KEY+HEAD[name]+"\n"+"".join(",".join(map(str, r))+"\n" for r in rows)).encode()
        stream = BytesIO(body+b"END "+sha256(body).hexdigest().encode()+b"\n")
        if name == "exit1120":
            producer.receive(stream, root, i, codes)
        else:
            sim.table(stream, root, name, i, codes)
    boards = {k: dict(stocks=n, empty=0, rows=n*100, causal=n*100, books=n*100, two_sided=n*90,
                      missing_r=0, zero_r=0, outside=0, nonpositive=0)
              for k, n in Counter(c[:2] for c in codes).items()}
    source = dict(day=day, stocks=len(codes), rows=len(codes)*100, clock_by_board=boards,
                  source="synthetic")
    quality = producer.quality(root, i, source, codes)
    summary = dict(identity=i, source=source, quality=quality, wall_s=0,
                   **{k: producer.digest(root/(k+".json")) for k in HEAD})
    marker = root/"summary.json"
    sim.sign(marker, summary)
    sha = producer.digest(marker)
    assert producer.stats(day, roster, pin, tmp_path, sha, synthetic=True)["quality"] == quality
    args = ["--day", day, "--roster", str(roster), "--roster-sha256", pin, "--input", str(tmp_path),
            "--summary-sha256", sha, "--synthetic", "--out", str(tmp_path/"audit")]
    result = p.main(args)
    assert result == p.main(args)
    for key, values in result["groups"].items():
        ref = quality["by_board_side_group"][key.split("/", 1)[1]+"/anchor"]
        for k in ("entry_shares", "exit_shares", "pending_shares", "entry_fee_1e7", "exit_fee_1e7"):
            assert values["all_probes"][k] == ref[k]


def test_later_signal_not_in_frozen_identity(tmp_path):
    def mutate(rows):
        for r in rows["signals"]:
            if r[6] == X and r[5] == "000001":
                r[18] = "e"*64
    first = p.main(fixture(tmp_path/"first"))
    second = p.main(fixture(tmp_path/"second", mutate))
    assert first["frozen_sha256"] == second["frozen_sha256"]
    assert first["input_sha256"] != second["input_sha256"]


def test_anchor_quality_conflict(tmp_path):
    argv = fixture(tmp_path)
    path = source_root(tmp_path)/"summary.json"
    doc = json.loads(path.read_bytes())
    doc.pop("seal")
    doc["quality"] = dict(by_board_side_group={"00/buy/anchor": {"entry_shares": 1}})
    doc["seal"] = p.digest(doc)
    path.write_text(json.dumps(doc))
    argv[argv.index("--summary-sha256")+1] = p.file_sha256(path)
    with pytest.raises(ValueError):
        p.main(argv)
    assert (audit_root(tmp_path)/"frozen.json").exists()
    assert not (audit_root(tmp_path)/"audit.json").exists()
