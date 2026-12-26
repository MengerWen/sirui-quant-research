"""事前单帧排名、签收、方向分母及独立探针联测。"""
from collections import Counter
from fractions import Fraction
import gzip
import json
import os

import pytest

from . import structure as s, structure_feed as feed, structure_audit as audit
from . import test_prior_probes as fixture
from .direction_contrast import contrast
from .prior_probes import D, EXIT, SEC, digest, file_sha256

DAY = fixture.DAY
CODES = fixture.CODES


def book(n=100, stamp=D):
    return dict(event_ns=stamp-SEC-1, received_ns=stamp-SEC, official=True,
                bids=[[1000-i, n if i == 0 else 100] for i in range(10)],
                asks=[[1001+i, 100] for i in range(10)], bid_total=900+n, ask_total=1000)


def prepare(root, mutate=None):
    argv = fixture.fixture(root)
    folder = root/DAY
    folder.mkdir()
    roster = root/(DAY+".json")
    pin = file_sha256(roster)
    i = dict(experiment=feed.FEED, day=DAY, prior_date="2024-09-24", mode="synthetic",
             research_only=True, trading_eligible=False, preopen_verified=False, git=None,
             factor_completion_proven=False, coverage_proven=False, suspension_verified=False,
             roster_assumption="previous_session_known", roster_scope=s.p.SCOPE, cutoff_lag_ns=SEC,
             stocks=len(CODES), roster_sha256=pin, binary="a"*64, sources=dict.fromkeys(feed.SOURCES, "b"*64))
    rows = []
    for t in (D, EXIT):
        for j, code in enumerate(CODES):
            rows.append(dict(date=DAY, code=code, exchange="XSHG" if code.startswith("6") else "XSHE",
                             decision_ns=t, book=book([50, 200, 200, 50, 200, 50, 200, 50][j], t),
                             strength=None if t == EXIT else (0.25 if j % 2 == 0 else -0.25),
                             window_sha256=None if t == EXIT else "d"*64, reason="ok"))
    if mutate:
        mutate(i, rows)
    data = b"".join(json.dumps(r).encode()+b"\n" for r in rows)
    compressed = gzip.compress(data, mtime=0)
    (folder/"pre.jsonl.gz").write_bytes(compressed)
    doc = dict(kind="pre", identity=i, rows=len(rows), reasons=Counter(r["reason"] for r in rows),
               bytes=len(compressed), sha256=feed.sha256(compressed).hexdigest(),
               stream_sha256=feed.sha256(data).hexdigest())
    marker = folder/"pre.json"
    marker.write_text(json.dumps(dict(doc, seal=digest(doc))))
    return [*argv[:8], "--pre-sha256", file_sha256(marker), *argv[10:]], argv


def frozen(root):
    return root/"audit"/s.NAME/"synthetic"/DAY/"frozen.json"


def run(root, mutate=None):
    args, probes = prepare(root, mutate)
    r = s.main(args)
    assert r == s.main(args)
    f = frozen(root)
    assert file_sha256(f) == r["frozen_sha256"]
    return json.loads(f.read_bytes()), [*probes, "--frozen", str(f), "--frozen-sha256", file_sha256(f)]


def test_fixed_rank_and_pool(tmp_path):
    lock, argv = run(tmp_path)
    assert lock["diagnostic_only"] and not lock["trading_eligible"]
    first, second = lock["events"][:2]
    for event, qty in [(first, 50), (second, 200)]:
        b, a = 1000*qty, 100100
        db, da = 995*900, 1006*900
        assert event["amounts_fen"] == [b, a, db, da]
        assert Fraction(*event["score"]) == Fraction(b-a,b+a)-Fraction(db-da,db+da)
    board = lock["boards"]["00"]
    assert board["common"] == 3 and board["spearman"] == pytest.approx(-0.5)
    buy, sell = (board["sides"][x] for x in s.SIDES)
    assert buy["order"] == ["000002","000003","000001"]
    assert sell["order"] == ["000001","000002","000003"]
    assert buy["cuts"]["2"]["delta"] == dict(kept=[], added=["000002"], displaced=["000001"])
    result = audit.main(argv)
    assert audit.main(argv) == result
    groups = result["groups"]
    assert len(groups) == 8
    pool = groups["00/buy"]
    assert pool["full_pool"]["all_requests"]["requests"] == 3
    for key in ("top_2","top_5"):
        assert pool[key]["all_requests"]["not_opened"] == 1
        assert pool[key]["conditional_closed_only"] is None
        assert groups["60/buy"][key]["all_requests"]["pending_shares"] == 20
        assert groups["68/buy"][key]["all_requests"]["pending_shares"] == 180
    assert groups["00/sell"]["top_2"]["conditional_closed_only"]["n"] == 1
    trial, = (tmp_path/"audit"/s.NAME/"pending").glob("*.json")
    assert json.loads(trial.read_bytes()) == s.registration()
    assert trial.stem == s.accounting.fingerprint(s.registration()["attempt"])


@pytest.mark.parametrize("code", ["000001", "000002", "600001"])
def test_post_changes_leave_full_rank_unchanged(tmp_path, code):
    a, args = run(tmp_path/"a")
    before = audit.main(args)

    def change(i, rows):
        rows[len(CODES)+CODES.index(code)]["book"] = None
        rows[len(CODES)+CODES.index(code)]["reason"] = "no_reference"

    b, after = run(tmp_path/"b", change)
    assert a == b
    probes = fixture.fixture(tmp_path/"c", lambda rows: fixture._change_future(rows, code))
    new = audit.main(probes+after[-4:])
    assert before["groups"] != new["groups"] and before["frozen_sha256"] == new["frozen_sha256"]


def test_external_feed_compatibility(tmp_path, monkeypatch):
    import research.t0_index_alpha as pkg
    if "FACTOR_JOIN" in os.environ:
        monkeypatch.setattr(pkg, "__path__", [*pkg.__path__, os.environ["FACTOR_JOIN"]])
    upstream = pytest.importorskip("research.t0_index_alpha.exec.account_feed")
    args, _ = prepare(tmp_path)
    (tmp_path/DAY/(DAY+".json")).write_bytes((tmp_path/(DAY+".json")).read_bytes())
    marker = tmp_path/DAY/"summary.json"
    obj = dict(pre=args[9], identity=json.loads((tmp_path/DAY/"pre.json").read_bytes())["identity"])
    marker.write_text(json.dumps(dict(obj, seal=digest(obj))))
    upstream_rows = list(upstream.read_pre(tmp_path, DAY, args[9]))
    assert len(upstream_rows) == 2*len(CODES)
    assert s.main(args)["rows"] == len(CODES)
    assert json.loads(frozen(tmp_path).read_bytes())["anchor_sha256"] == digest(upstream_rows[:len(CODES)])


@pytest.mark.parametrize("case", ["same_r","invalid_clock","missing_book","clock_after","clock_equal",
                                  "one_sided","empty_deep","one_sided_deep","depth_hole","crossed","units"])
def test_rejections_stay_in_roster(tmp_path, case):
    def mutate(i, rows):
        r = rows[0]
        b = r["book"]
        if case in ("same_r","invalid_clock","missing_book"):
            r.update(reason=case, strength=None, window_sha256=None)
            if case == "missing_book":
                r["book"] = None
        elif case == "clock_after":
            b["received_ns"] += 1
        elif case == "clock_equal":
            b["event_ns"] = b["received_ns"]
        elif case == "one_sided":
            b["asks"] = [[0,0]]*10
        elif case in ("empty_deep","one_sided_deep"):
            b["asks"][1:] = [[0,0]]*9
            if case == "empty_deep":
                b["bids"][1:] = [[0,0]]*9
        elif case == "depth_hole":
            b["bids"][2] = [0,0]
        elif case == "crossed":
            b["bids"][0][0] = 1001
        else:
            b["asks"][0][1] = 100.0
    lock, _ = run(tmp_path, mutate)
    r = lock["events"][0]
    assert r["reason"] == ("invalid_clock" if case.startswith("clock") else case)
    assert r["score"] is None and lock["boards"]["00"]["eligible"] == 2
    assert len(lock["events"]) == len(CODES)


def test_independent_flow_and_quantile_ties():
    events = [dict(code=f"{n:06}", score=[1,3], reason="ok", strength=None if n == 0 else 0.25)
              for n in reversed(range(101))]
    g = s.board_ranks(events)
    assert g["common"] == 100 and g["structure_only"] == 1 and g["spearman"] is None
    for arm in g["sides"].values():
        assert arm["cuts"]["2"]["selected"] == ["000000", "000001", "000002"]
        assert len(arm["cuts"]["5"]["selected"]) == 6


@pytest.mark.parametrize("which", ["roster","pre","payload","duplicate","day","lag","leak","incomplete","mode"])
def test_identity_and_poison(tmp_path, which):
    def mutate(i, rows):
        if which == "duplicate":
            rows[1] = rows[0]
        if which == "day":
            rows[1]["date"] = "2025-10-08"
        if which == "lag":
            i["cutoff_lag_ns"] = 0
        if which == "mode":
            i["mode"] = "snapshot"
        if which == "leak":
            rows[1]["future_filled"] = True
        if which == "incomplete":
            rows.pop()
    args, _ = prepare(tmp_path, mutate)
    if which in ("roster","pre"):
        args[5 if which == "roster" else 9] = "0"*64
    if which == "payload":
        (tmp_path/DAY/"pre.jsonl.gz").write_bytes(b"bad")
    with pytest.raises(ValueError):
        s.main(args)
    assert not frozen(tmp_path).exists()


def test_day_board_direction_contrast():
    def sample(buy, sell, notional):
        return dict(n=1, requests=3, aligned_entry_fen=notional, opposite_entry_fen=notional,
                    aligned_gross_fen=buy, opposite_gross_fen=sell,
                    aligned_net=buy*100000-notional*9-(notional+buy)*59,
                    opposite_net=sell*100000-notional*59-(notional-sell)*9)
    blocks = {}
    for board in s.BOARDS:
        blocks[f"{DAY}/{board}/buy"] = sample(100, -50, 10000)
        r = sample(-100, 50, 20000)
        blocks[f"{DAY}/{board}/sell"] = {k.replace("aligned","tmp").replace("opposite","aligned")
                                        .replace("tmp","opposite"):v for k,v in r.items()}
    result = contrast(blocks,[DAY])
    assert result["both_closed_shares"] == 1000
    assert result["daily"][DAY]["boards"]["68"]["buy"]["same_sign_shares"] == 200
    assert result["equal_day_board_bp"] == pytest.approx(dict(buy=149.9115, sell=75.00675))
    blocks[f"{DAY}/00/buy"]["aligned_net"] += 1
    with pytest.raises(ValueError):
        contrast(blocks,[DAY])


def test_restart_between_frozen_and_receipt(tmp_path, monkeypatch):
    args, _ = prepare(tmp_path)
    original = s.p._publish

    def interrupt(path, doc):
        if "frozen_sha256" in doc:
            raise InterruptedError
        original(path, doc)

    with monkeypatch.context() as patch:
        patch.setattr(s.p, "_publish", interrupt)
        with pytest.raises(InterruptedError):
            s.main(args)
    before = frozen(tmp_path).read_bytes()
    assert s.main(args)["frozen_sha256"] == feed.sha256(before).hexdigest()
    assert frozen(tmp_path).read_bytes() == before
    assert len(list((tmp_path/"audit"/s.NAME/"pending").glob("*.json"))) == 1


def test_early_projection_without_old_window(tmp_path, monkeypatch):
    def missing(i, rows):
        rows[0].update(reason="no_predecessor", strength=None, window_sha256=None)
        rows[1].update(reason="unrecognized", strength=None, window_sha256=None)

    args, _ = prepare(tmp_path, missing)
    original = feed.project

    def project(row):
        assert row["decision_ns"] == D
        return original(row)

    monkeypatch.setattr(s, "project", project)
    s.main(args)
    lock = json.loads(frozen(tmp_path).read_bytes())
    assert lock["boards"]["00"]["structure_only"] == 1
    assert lock["events"][0]["score"] and lock["events"][0]["strength"] is None
    assert lock["events"][1]["score"] is None


def test_replay_checks_ranks_before_execution(tmp_path, monkeypatch):
    lock, args = run(tmp_path)
    lock["boards"]["00"]["sides"]["buy"]["cuts"]["2"]["selected"] = ["000001"]
    frozen(tmp_path).write_text(json.dumps(lock))
    args[-1] = file_sha256(frozen(tmp_path))
    monkeypatch.setattr(s.p, "_inputs", lambda *a: pytest.fail("execution reached"))
    with pytest.raises(ValueError, match="冻结排名"):
        audit.main(args)


def test_exact_large_scores_and_both_tails():
    huge = 10**22
    events = [dict(code=c, score=[huge+j, huge], strength=float(j)/10, reason="ok")
              for j, c in enumerate(CODES[:3])]
    g = s.board_ranks(events)
    assert g["spearman"] == 1 and g["sides"]["buy"]["order"] == CODES[:3][::-1]
    assert g["sides"]["sell"]["order"] == CODES[:3]


def test_zero_closed_unidentified():
    empty = dict(n=0, requests=1, aligned_entry_fen=0, opposite_entry_fen=0,
                 aligned_gross_fen=0, opposite_gross_fen=0, aligned_net=0, opposite_net=0)
    result = contrast({f"{DAY}/{b}/{side}": empty for b in s.BOARDS for side in s.SIDES}, [DAY])
    assert result["equal_day_board_bp"] == dict(buy=None, sell=None)
    assert result["daily"][DAY]["boards"]["00"]["buy"]["spread_yuan_per_share"] is None
