"""Synthetic, deterministic four-day integration of ordinal pools and native executions."""

import pytest

from . import active
from . import replacement as rp
from . import score_gate as sg
from .agreement_feed import CUTS, DAYS
from .reconcile import read


@pytest.fixture(scope="module")
def engine():
    with active.worker() as worker:
        yield worker


def run(root, engine, src, **kwargs):
    return rp.replay(
        src,
        root,
        engine,
        seal={"days": dict.fromkeys(DAYS), "synthetic": True},
        injected=sg.READERS,
        synthetic_members={key: {"000001", "000002", "300001"} for key in DAYS},
        **kwargs,
    )


def test_selection_uses_membership_before_eligibility():
    rows = {x["code"]: x for x in sg.predictions(DAYS[0], "")["rows"]}
    refs = set(rows)
    rows["000001"]["scores"]["T"] = None
    members = set(rows) - {"000002"}
    pools, info = rp.selection(rows, members, sg.VALID, refs)
    assert (
        info["native_D"] == 23 and info["common"] == 22 and info["venue_common"] == 21
    )
    assert pools["proxy_D"] - pools["venue_D"] == {"000001"}
    assert pools["board_D"] - pools["venue_D"] == {"000002"}
    quotes = {c: {"book_reason": "missing"} for c in rows}
    for k in ("venue_D", "venue_M", "venue_T"):
        audit, codes, stats = rp.ranking(rows, pools[k], k, quotes)
        assert stats[""]["head"] == 1 and stats[""]["slots"] == 2
        assert len(set(codes)) == 2 and all(audit[c]["book_reason"] for c in codes)
    assert rp.ranking(rows, pools["venue_M"], "venue_M", quotes)[1] == [
        "300001",
        "000003",
    ]
    for row in rows.values():
        row["scores"]["D"] = None
    with pytest.raises(ValueError, match="unavailable"):
        rp.selection(rows, members, sg.VALID, refs)


def test_native_paths_and_additivity(tmp_path, engine, monkeypatch):
    src = sg.fixture(tmp_path / "src")
    out = tmp_path / "paired"
    result, computed = run(out, engine, src)
    assert computed == list(DAYS)
    assert not result["trading_eligible"] and result["original_D"] is None
    first, second, _, last = result["days"]
    assert first["accounts"]["venue_D"]["open"]["filled"] == 150
    assert first["accounts"]["venue_D"]["remaining_shares"] == 50
    assert first["accounts"]["board_D"]["open"]["filled"] == 500
    assert first["accounts"]["board_D"]["tick_cost_fen"] == {"open": 500, "close": 200}
    assert second["accounts"]["board_D"]["repair"]["filled"] == 200
    assert first["accounts"]["board_T"]["loss"]["tail"]["reasons"] == {"no_old": 1}
    for day in result["days"]:
        assert day["aliases"] == {"proxy_D": "venue_D"}
        assert day["accounts"]["venue_D"] == day["accounts"]["proxy_D"]
        assert day["comparisons"]["venue_T-original_D"] is None
        for rule in rp.RULES:
            comp = day["comparisons"]
            x = comp[rule + "_T-" + rule + "_D"]
            assert x["net_1e7"] == sum(
                g["left_1e7"] - g["right_1e7"] for g in x["attribution"].values()
            )
            assert (
                x["net_1e7"]
                == comp[rule + "_T-off"]["net_1e7"] - comp[rule + "_D-off"]["net_1e7"]
            )
            assert x["net_fen"] == x["return_effect_fen"] + x["capital_effect_fen"]
    assert (
        last["comparisons"]["venue_T-proxy_D"]["cumulative_1e7"]
        == result["totals"]["venue_T-proxy_D"]["net_1e7"]
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("duplicate execution")

    monkeypatch.setattr(rp.sa, "settle", forbidden)
    assert run(out, engine, src, resume_only=True) == (result, [])
    monkeypatch.setattr(rp.sa, "revision", lambda *a: {"changed": True})
    with pytest.raises(ValueError, match="checkpoint"):
        run(out, engine, src, resume_only=True)


def test_independent_native_pool_and_future(tmp_path, engine):
    def missing(doc):
        doc["rows"][0]["scores"]["T"] = None

    def poison(row, pre):
        if not pre and row["decision_ns"] == CUTS[0] and row["date"] == DAYS[0]:
            row.update(books=[], reason="no_fresh_book")

    a = sg.fixture(tmp_path / "a", mutate=missing)
    b = sg.fixture(tmp_path / "b", mutate=missing, change_feed=poison, final_price=1050)
    x = run(tmp_path / "x", engine, a)[0]["days"][0]
    y = run(tmp_path / "y", engine, b)[0]["days"][0]
    assert x["aliases"] == y["aliases"] == {}
    assert x["accounts"]["proxy_D"]["open"]["filled"] == 150
    assert x["accounts"]["venue_D"]["open"]["filled"] == 200
    assert all(not v["open"]["filled"] for v in y["accounts"].values())

    def plans(folder):
        return read(tmp_path / folder / (DAYS[0] + ".json"))["cuts"][0]["plans"]

    assert plans("x") == plans("y")


def test_commit_boundary(tmp_path, engine, monkeypatch):
    src = sg.fixture(tmp_path / "src")
    path = tmp_path / "out"
    commit = rp.run.publish

    def crash(p, doc):
        if p.stem == DAYS[1]:
            raise OSError("interrupted")
        commit(p, doc)

    with monkeypatch.context() as m:
        m.setattr(rp.run, "publish", crash)
        with pytest.raises(OSError, match="interrupted"):
            run(path, engine, src)
    first = (path / (DAYS[0] + ".json")).stat().st_mtime_ns
    assert run(path, engine, src)[1] == list(DAYS[1:])
    assert (path / (DAYS[0] + ".json")).stat().st_mtime_ns == first


@pytest.mark.parametrize(
    "target", ["_IMPORT_VERIFIED", "TRANSFER_MANIFEST.json", DAYS[0] + ".json", "rogue"]
)
def test_import_seals(tmp_path, target):
    import json

    from scripts import result_transfer_contract as tc

    from . import signed_replacement as sr
    from .agreement_feed import prior

    root = tmp_path / "scores"
    root.mkdir()
    names = [d + ".json" for d in DAYS] + ["summary.json"]
    for name in names:
        (root / name).write_text("{}", encoding="utf8")
    tc.publish(
        root, producer="wangly", producer_host="dataserver-2", git_revision="a" * 40
    )
    proof = tc.verify(root, write_marker=True)
    score = {
        "verified": tc.verify(root),
        "import_marker": proof["target_marker"],
        "day_files": {k: prior.digest(root / k) for k in names},
    }
    assert sr.imported(score)[0] == root.resolve()
    p = root / target
    p.write_text(
        json.dumps(dict(read(p), producer="other"))
        if target == "_IMPORT_VERIFIED"
        else "{}",
        encoding="utf8",
    )
    if target == DAYS[0] + ".json":
        p.write_text("[]", encoding="utf8")
    with pytest.raises((ValueError, tc.ContractError)):
        sr.imported(score)


def test_reserved_head_rounding_and_tail():
    from types import SimpleNamespace

    from . import agreement as am
    from .agreement_gate import market
    from .native_gate import book

    codes = ["000001", "000002", "000003"]

    class Queue:
        def __init__(self):
            self._state = {"nav": 100000000}

        def view(self, c, key):
            return {"free": 5004, "old": 300 if c != "000002" else 0}

        def reserve(self, *args):
            return args

    quotes = {c: book((DAYS[0], market(c), c), CUTS[0]) for c in codes}
    market_day = SimpleNamespace(
        up=dict.fromkeys(codes, 11), down=dict.fromkeys(codes, 9)
    )

    def plan(locked):
        audit = {
            c: {
                "book_reason": "",
                "side": "buy",
                "tier": "head" if c != codes[-1] else "tail",
            }
            for c in codes
        }
        budget, _ = am.opening(
            Queue(),
            market_day,
            audit,
            quotes,
            set(),
            ranked=codes,
            reserve_tiers=locked,
        )
        assert budget["used_fen"] <= 500400
        return audit

    a, b = plan(True), plan(False)
    assert a["000001"]["planned"] == 100 and b["000001"]["planned"] == 300
    assert a["000003"]["tier_budget_fen"] == 500400 - a["000001"]["tier_budget_fen"]
    assert a["000003"]["planned"] == 100


def test_members_use_weights_without_inventory(monkeypatch):
    d = rp.valuation.DECISIONS[0]
    weights = {
        ("XSHE", "000001"): "0",
        ("XSHE", "300114"): "0.01",
        ("XSHG", "600001"): "0.4",
    }

    def load(root, day, pin):
        assert day == d and pin == rp.inventory.TARGETS[d]
        return {
            "asof": rp.prior.previous_day(d),
            "raw_weights": weights,
            "weight_sha256": pin,
        }

    monkeypatch.setattr(rp.prior, "load_for_join", load)
    assert rp.members(d, None)[0] == {"300114"}
    weights["XSHE", "302132"] = "0.01"
    with pytest.raises(ValueError):
        rp.members(d, None)


def test_sealed_ranking_checks_entire_order():
    from . import signed_replacement as sr
    from .score_feed import order

    day = DAYS[-1]
    rows = {r["code"]: r for r in sg.predictions(day, "")["rows"]}
    pools, info = rp.selection(rows, set(rows), sg.VALID, set(rows))
    boards = {}
    for b in ("00", "30"):
        paired = {}
        for a in "DT":
            _, s = order(rows, set(rows), a, b)
            paired[a] = dict(s, n=s["pool"], extension=s["added"], top5=s["slots"])
        boards[b] = {
            "common": s["pool"],
            "common_sha256": s["pool_sha256"],
            "paired": paired,
        }
    original = {
        "day": day,
        "checks": {
            "D": {
                "members": 23,
                "eligible": 23,
                "head": 1,
                "total": 2,
                "order_sha256": rp.sha256(b"000001\n000002").hexdigest(),
            }
        },
    }
    doc = {
        "days": {day: {"rows": len(rows), "boards": boards}},
        "original_selection": original,
    }
    assert all(
        sr.rank_check(doc, day, rows, pools, info, {"positive_xshe": 23})[
            "matches"
        ].values()
    )
    rows["000021"]["scores"]["D"] = 0
    with pytest.raises(ValueError, match="ranking"):
        sr.rank_check(doc, day, rows, pools, info, {"positive_xshe": 23})


def test_external_digest_is_only_a_comparison():
    from . import signed_replacement as sr
    from .score_feed import order

    rows = {r["code"]: r for r in sg.predictions(DAYS[0], "")["rows"]}
    ranked, stats = order(rows, set(rows), "D", "")
    entry = rp.venue_evidence(stats, ranked[:2])
    assert entry["order_sha256"] == rp.sha256(b"000001\n000002").hexdigest()
    assert entry["top5_sha256"] == rp.sha256(b'["000001","000002"]').hexdigest()
    frozen = {DAYS[0]: {"D": entry}}
    expected = {DAYS[0]: {"D": dict(entry, pool_sha256="f" * 64)}}
    result = sr.external_match(frozen, expected)
    assert result[DAYS[0]]["D"]["stage"] == "eligibility_or_membership"
    assert frozen != expected and entry["pool_sha256"] == stats["pool_sha256"]


def test_two_source_roster_receipts_require_full_parent(tmp_path):
    import json
    from dataclasses import replace

    from . import score_feed as sf
    from .agreement_feed import prior

    src = sg.fixture(tmp_path / "source")
    day = DAYS[0]
    parent = read(src.market.roster_root / (day + ".json"))
    score = read(src.score_root / (day + ".json"))

    def bind(codes, source):
        packet = dict(parent, codes=codes, source_sha256=source)
        pin = rp.sha256(
            (json.dumps(packet, indent=2, sort_keys=True) + "\n").encode()
        ).hexdigest()
        return replace(
            src, producer_rosters={day: {"sha256": pin, "source_sha256": source}}
        )

    meta = rp.run.digest("independent source")
    matched = bind(parent["codes"], meta)
    score["roster_sha256"] = sf.score_parent(matched, day)
    assert score["roster_sha256"] != src.market.pins(day)["roster"]
    target = tmp_path / "producer" / (day + ".json")
    pin = sg.save(target, score)
    separate = replace(matched, score_root=target.parent, score_pins={day: pin})
    assert len(sf.load_scores(separate, day, sg.VALID)[0]) == 23
    with pytest.raises(ValueError, match="identity"):
        sf.load_scores(replace(separate, producer_rosters=None), day, sg.VALID)
    for bad in (
        sg.VALID,
        [c for c in parent["codes"] if c != "600001"],
        list(reversed(parent["codes"])),
    ):
        with pytest.raises(ValueError, match="parent"):
            sf.score_parent(bind(bad, meta), day)
    matched.producer_rosters[day]["source_sha256"] = prior.digest(target)
    with pytest.raises(ValueError, match="parent"):
        sf.score_parent(matched, day)
