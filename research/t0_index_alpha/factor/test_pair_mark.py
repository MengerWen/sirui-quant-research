"""四日同源合成反例，交易所换码与双侧原价盯市。"""
from collections import Counter
from datetime import date
import gzip
import json
from hashlib import sha256

import pytest

from . import pair_run as run
from .prior_probes import PRIOR, D, EXIT, SEC, digest, file_sha256, SIDES
from .test_structure import book

CODES = ("000001", "000002", "300114", "300121", "302132", "600001", "688001")
DAY = next(iter(PRIOR))


def signed(folder, name, obj):
    path = folder/(name+".json")
    path.write_text(json.dumps(dict(obj, seal=digest(obj))))
    return file_sha256(path)


def fixture(root, change=None):
    from exec import account_feed as feed
    plan = {}
    for day, previous in PRIOR.items():
        folder = root/day
        folder.mkdir(parents=True)
        roster = folder/(day+".json")
        roster.write_text(json.dumps(dict(codes=CODES, date=day, prior_date=previous,
                                          scope="prior_session_reference", source_sha256="c"*64)))
        source = dict(git=None, binary="b"*64, mode="synthetic", roster=file_sha256(roster),
                      sources=dict.fromkeys(feed.SOURCES, "d"*64))
        identity = feed._identity(day, len(CODES), **source)
        tables = {"pre": [], "post": []}
        for t in (D, EXIT):
            for c in CODES:
                base = dict(date=day, exchange="XSHG" if c.startswith("6") else "XSHE",
                            code=c, decision_ns=t, reason="ok")
                n = {"300114": 5, "300121": 180, "302132": 900}.get(c, 100)
                strength = (0.99 if c == "302132" else -0.5 if c == "300114" else 0.1)
                tables["pre"].append(dict(base, book=book(n, t), strength=strength if t == D else None,
                                          window_sha256="a"*64 if t == D else None))
                b = book(100, t+4*SEC)
                if t == EXIT and c == "300121":
                    b["bids"] = [[1000, 40]] + [[0,0]]*9
                    b["asks"] = [[1001, 30]] + [[0,0]]*9
                absent = c == "000002" or (c == "688001" and t == EXIT)
                tables["post"].append(dict(base, books=[] if absent else [b]))
                if absent:
                    tables["post"][-1]["reason"] = "no_fresh_book"
        if change:
            change(day, tables)
        for name, rows in tables.items():
            body = b"".join(json.dumps(r).encode()+b"\n" for r in rows)
            data = gzip.compress(body, mtime=0)
            (folder/(name+".jsonl.gz")).write_bytes(data)
            source[name] = signed(folder, name, dict(identity=identity, kind=name, rows=len(rows),
                bytes=len(data), reasons=Counter(r["reason"] for r in rows),
                sha256=sha256(data).hexdigest(), stream_sha256=sha256(body).hexdigest()))
        clocks = {}
        for board, count in Counter(c[:2] for c in CODES).items():
            clocks[board] = dict(stocks=count, empty=0, rows=4*count, missing_r=0, zero_r=0,
                                outside=0, nonpositive=0, causal=4*count, bundled=0, conflicts=0,
                                books=4*count, two_sided=4*count, no_depth=0)
        audit = dict(day=day, mode="synthetic", clock_by_board=clocks, rows=len(CODES)*4,
                     source="synthetic", prefix_comparisons=len(CODES)*4, queries=0,
                     start_ns=34200*SEC, end_exclusive_ns=EXIT+6*SEC, max_rows=0,
                     max_bytes=0, max_stock_rows=4)
        request = signed(folder, "request", dict(identity=identity, mode="synthetic"))
        proof = signed(folder, "audit", dict(identity=identity, audit=audit))
        source["summary"] = signed(folder, "summary", dict(identity=identity, pre=source["pre"],
            post=source["post"], request_sha256=request, audit_sha256=proof, audit=audit))
        plan[day] = dict(pair=source, codes_sha256=digest(CODES), close={m: digest([day,m]) for m in run.MARKETS})
    return plan


def prices(day, market, kind, expected):
    assert day in PRIOR and expected == digest([day,market])
    assert kind == ("end_close" if day == "2024-09-30" else "close")
    return [dict(date=day, order_book_id=c+"."+market, close="11.00")
            for c in CODES if c.startswith("6") == (market == "XSHG")]


def check_run(tmp, change=None, **kwargs):
    root = tmp/"feed"
    plan = fixture(root, change)
    return run.run_four(root, plan, tmp/"out", prices, **kwargs)


def test_signed_all_requests(tmp_path):
    from capacity import usable_codes
    from model import marked
    root = tmp_path/"feed"
    plan = fixture(root)
    seen = []

    def active(d, codes):
        assert type(d) is date and tuple(codes) == CODES
        seen.append(d.isoformat())
        return usable_codes(d, codes)

    report = run.run_four(root, plan, tmp_path/"out", prices, usable_codes=active)
    assert seen == list(PRIOR)
    assert run.run_four(root, plan, tmp_path/"out", prices) == report
    assert report["parent_rows"] == 28 and report["usable_rows"] == 24
    assert report["attempt"] == "dd7cc135e912e97780c9bddafc4bb74b3515ab59c4508991f5fa2e92ad67f533"
    frozen = json.loads((tmp_path/"out"/DAY/"frozen.json").read_bytes())
    assert "302132" not in str(frozen["boards"])
    buy = frozen["boards"]["30"]["sides"]["buy"]
    assert buy["order"] == buy["flow_order"] == ["300121", "300114"]
    assert frozen["boards"]["30"]["sides"]["sell"]["order"][0] == "300114"
    cells = json.loads((tmp_path/"out"/DAY/"marked.json").read_bytes())["groups"]
    for side in SIDES:
        all_rows = cells["00/"+side]["full_pool"]
        assert all_rows["requests"] == 2 and all_rows["not_opened"] == 1
        assert all_rows["yuan_per_request"] == all_rows["net_1e7"]/2e7
        assert cells["30/"+side]["common_pool"]["requests"] == 2
    a = cells["30/buy"]["common_structure_2"]
    assert a["net_1e7"] == (40*1000+60*1100-100*1001)*100000-100100*9-40000*59
    assert a["exit_shares"] == 40 and a["pending_shares"] == 60
    assert a["net_1e7"] == a["realized_net_1e7"]+a["unrealized_net_1e7"]
    b = cells["30/sell"]["common_pool"]
    assert b["pending_shares"] == 70 and b["pending"] == 1
    assert b["net_1e7"] == (200000-130130-70*1100)*100000-200000*59-130130*9
    assert b["net_1e7"] == b["realized_net_1e7"]+b["unrealized_net_1e7"]
    assert cells["68/sell"]["full_pool"]["exit_fee_1e7"] == 0
    assert marked.mark({}, {})["net_1e7"] == 0


@pytest.mark.parametrize("case", ["stale","remove","map","shuffle"])
def test_no_score_transfer(tmp_path, case):
    def bad(day, codes):
        return dict(stale=CODES, remove=CODES[1:], map=CODES+("300122",), shuffle=CODES[::-1])[case]
    with pytest.raises(ValueError):
        check_run(tmp_path, usable_codes=bad)


@pytest.mark.parametrize("case", ["cross_day","same_r","pre_late","post_early","drop_stale","wrong_key"])
def test_resealed_clock_and_parent_poison(tmp_path, case):
    def change(day, t):
        if day != DAY:
            return
        if case == "cross_day":
            t["post"][0]["date"] = "2024-09-26"
        elif case == "same_r":
            t["pre"][0]["book"]["event_ns"] = D-SEC
        elif case == "pre_late":
            t["pre"][0]["book"]["received_ns"] += 1
        elif case == "post_early":
            t["post"][0]["books"][0]["received_ns"] -= 1
        elif case == "drop_stale":
            t["pre"].pop(4)
        else:
            t["post"][4]["code"] = "300114"
    with pytest.raises(ValueError):
        check_run(tmp_path, change)
    assert not (tmp_path/"out"/"summary.json").exists()


def test_missing_price_never_becomes_flat(tmp_path):
    root = tmp_path/"feed"
    plan = fixture(root)
    def absent(*args):
        return [r for r in prices(*args) if not r["order_book_id"].startswith("300121")]
    run.run_four(root, plan, tmp_path/"out", absent)
    cells = json.loads((tmp_path/"out"/DAY/"marked.json").read_bytes())["groups"]
    for side in SIDES:
        cell = cells["30/"+side]
        assert cell["full_pool"]["net_1e7"] is None and not cell["full_pool"]["comparable"]
        assert cell["common_pool"]["unpriced_requests"] == 1
        assert cell["common_structure_2"]["delta_pool_bp"] is None
        assert cells["00/"+side]["full_pool"]["comparable"]


def test_four_days_before_io_and_pair_binding(tmp_path):
    root = tmp_path/"feed"
    plan = fixture(root)
    with pytest.raises(ValueError):
        run.run_four(root, dict(plan, **{"2025-10-08":plan[DAY]}), tmp_path/"out", prices)
    plan[DAY]["pair"]["post"] = plan["2024-09-26"]["pair"]["post"]
    with pytest.raises(ValueError):
        run.run_four(root, plan, tmp_path/"out", prices)


def test_future_book_changes_marks_only(tmp_path):
    def change(day, t):
        t["post"][3].update(books=[], reason="no_fresh_book")
    a = check_run(tmp_path/"a")
    b = check_run(tmp_path/"b", change)
    assert a["frozen"] == b["frozen"] and a["marked"] != b["marked"]


def test_restart_before_price_and_bad_close(tmp_path):
    root = tmp_path/"feed"
    plan = fixture(root)
    def stop(*a):
        raise InterruptedError
    with pytest.raises(InterruptedError):
        run.run_four(root, plan, tmp_path/"out", stop)
    pin = file_sha256(tmp_path/"out"/DAY/"frozen.json")
    assert run.run_four(root, plan, tmp_path/"out", prices)["frozen"][DAY] == pin
    def wrong(*args):
        return [dict(r, date="2024-09-24") for r in prices(*args)]
    with pytest.raises(ValueError):
        run.run_four(root, plan, tmp_path/"bad", wrong)


def test_signed_cache_cli(tmp_path):
    from capacity import close_pages as cp
    root = tmp_path/"feed"
    plan = fixture(root)
    cache = tmp_path/"cache"

    def synthetic(d, m, *, kind="close"):
        day = d.isoformat()
        rows = prices(day, m, kind, digest([day, m]))
        if kind == "close":
            for row in rows:
                row.update(volume=100, total_turnover=1100)
        pages = []
        for lo, hi in cp.RANGES[m]:
            count = sum(lo <= r["order_book_id"][:6] <= hi for r in rows)
            pages.append(dict(lower=lo, upper=hi, table="daily_bar", status="complete",
                              date=day, exchange=m, sql_sha256=digest(["fixture", lo, hi]),
                              read_rows=count, retained_rows=count))
        return rows, pages

    for day, item in plan.items():
        for m in run.MARKETS:
            _, proof = cp.read_partition(cache, date.fromisoformat(day), m, synthetic, kind=run._kind(day))
            item["close"][m] = proof["sha256"]
    path = tmp_path/"plan.json"
    path.write_text(json.dumps(plan))
    args = ["--feed", str(root), "--out", str(tmp_path/"out"), "--plan", str(path),
            "--plan-sha256", file_sha256(path), "--close", str(cache), "--end-close", str(cache)]
    summary = run.main(args)
    assert summary == run.main(args)
    assert summary["usable_rows"] == 24
    bad = tmp_path/"bad.json"
    bad.write_text("{}")
    args[5] = str(bad)
    with pytest.raises(ValueError):
        run.main(args)


def test_unusable_code_cannot_affect_any_ranking(tmp_path):
    def stale(day, t):
        t["pre"][4]["strength"] = -1.0
        t["pre"][4]["book"] = book(1)
    check_run(tmp_path/"a")
    check_run(tmp_path/"b", stale)
    for day in PRIOR:
        x, y = [json.loads((tmp_path/k/"out"/day/"frozen.json").read_bytes()) for k in ("a", "b")]
        assert x["boards"] == y["boards"] and x["events"] == y["events"]
        assert x["anchor_sha256"] != y["anchor_sha256"]


@pytest.mark.parametrize("case", ["stale_window", "backwards", "overlap"])
def test_ordered_receipts(tmp_path, case):
    def change(day, rows):
        if case == "stale_window":
            rows["pre"][0]["book"] = book(stamp=D-15*SEC)
        elif case == "backwards":
            rows["pre"][len(CODES)]["book"] = book(stamp=D-SEC)
        else:
            rows["pre"][len(CODES)]["book"] = book(stamp=D+2*SEC)
    with pytest.raises(ValueError):
        check_run(tmp_path, change)


def test_odd_lot_and_unopened_sell(tmp_path):
    def partial(day, rows):
        rows["post"][0]["books"][0]["bids"] = [[1000, 35]] + [[0, 0]]*9
    check_run(tmp_path, partial)
    cell = json.loads((tmp_path/"out"/DAY/"marked.json").read_bytes())["groups"]["00/sell"]["full_pool"]
    assert cell["requests"] == 2 and cell["pending_shares"] == 35 and cell["not_opened"] == 1
    assert cell["exit_requested"] == cell["exit_shares"] == cell["exit_fee_1e7"] == 0
    assert cell["net_1e7"] == (35000-38500)*100000-35000*59
    assert cell["yuan_per_request"] == cell["net_1e7"]/2e7


def test_common_pool_is_frozen_for_each_side(tmp_path):
    def missing(day, rows):
        rows["pre"][0].update(strength=None, reason="no_predecessor", window_sha256=None)
    check_run(tmp_path, missing)
    folder = tmp_path/"out"/DAY
    applications = json.loads((folder/"frozen.json").read_bytes())["applications"]
    cells = json.loads((folder/"marked.json").read_bytes())["groups"]
    for side in SIDES:
        key = "00/"+side
        assert applications[key]["full_pool"] == ["000001", "000002"]
        assert applications[key]["common_pool"] == ["000002"]
        for arm in ("common_structure_2", "common_flow_2", "common_structure_5", "common_flow_5"):
            cell = cells[key][arm]
            assert applications[key][arm] == ["000002"]
            assert cell["not_opened"] == cell["requests"] == 1
            assert cell["net_1e7"] == cell["yuan_per_request"] == 0
            assert cell["net_bp"] is None
