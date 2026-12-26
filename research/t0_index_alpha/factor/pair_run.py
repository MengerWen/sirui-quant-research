"""四日双表同源签收。所有事前名单冻结后才消费 post 和日终原价。"""
import argparse
from collections import Counter
from datetime import date
from functools import partial
from hashlib import sha256
from pathlib import Path
import re
from types import SimpleNamespace

from . import pair_mark, prior_probes as p, structure, structure_feed
from .prior_probes import D, EXIT, SEC, PRIOR, check, digest, _sha

MARKETS = ("XSHE", "XSHG")
SUMMARIES = {
    "2024-09-25": "db8f47cb81cfcbf59f2df77fea56999ec33ae3bb5b1ea0afc839035437cf2de8",
    "2024-09-26": "8411f1f278d0fbd710d3edaadb7a203b21fea2957119f0ce0f866e22a43b7874",
    "2024-09-27": "c23f8253f901c6df743d42a53afa90463091d940773b170e3a310fad6b88b0f5",
    "2024-09-30": "1a141163a78ecf9c50b4cef5c6c3a6bb78557240ed2f964fa1f11edaa48e03e2",
}
MODEL = "0bdf59a346a0e7d137a4933b72e3fb2118427b48"
ATTEMPT = "dd7cc135e912e97780c9bddafc4bb74b3515ab59c4508991f5fa2e92ad67f533"


def _kernels(marked, feed):
    files = ((marked, "d7a01b6b1adc78789a1d9d295e67606ebf4439cbe3aba91718707b37443d2928"),
             (marked.c, "85d6f42981cf166d709ce95d78f781fe15847b903eeaf745d2c0ed5d6027f27c"),
             (feed, "2f2c97cf525af6a9a8bd2d5ab9f32c035762069ea1105355b554204b6de72c40"))
    for module, expected in files:
        raw = Path(module.__file__).read_bytes().replace(b"\r\n", b"\n")
        check(sha256(raw).hexdigest() == expected, "签收读者或估值算法漂移")
    return {module.__name__: pin for module, pin in files} | {
        path.name: sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for path in (Path(__file__), Path(pair_mark.__file__), Path(p.costs.__file__))}


def _plan(plan):
    check(set(plan) == set(PRIOR), "四日白名单")
    versions = set()
    for day, item in plan.items():
        check(set(item) == {"pair", "codes_sha256", "close"} and set(item["close"]) == set(MARKETS),
              "日签收组成")
        _sha(item["codes_sha256"])
        for pin in item["close"].values():
            _sha(pin)
        pair = item["pair"]
        versions.add(digest({k: pair[k] for k in ("mode", "git", "binary", "sources")}))
        if pair["mode"] == "snapshot":
            check(pair["summary"] == SUMMARIES[day], "四日来源或版本不一致")
        else:
            check(pair["mode"] == "synthetic", "来源")
    check(len(versions) == 1 and structure.registration()["fingerprint"] == ATTEMPT, "试验或版本漂移")


def _blocks(rows, codes):
    # 耗尽迭代器才完成流摘要核验。源读者核查逐行日期、市场、代码及 E/R。
    data = list(rows)
    n = len(codes)
    check(len(data) == 2*n and all(row["code"] == c and row["decision_ns"] == t
          for row, (t, c) in zip(data, ((t, c) for t in (D, EXIT) for c in codes))), "父名册全键")
    return data[:n], data[n:]


def _clock(book):
    return (book["event_ns"], book["received_ns"], digest(book)) if book else None


def _ordered(early, late):
    if early and late:
        check(early == late or (early[0] < late[0] and early[1] < late[1]), "跨时点盘口倒退或同钟冲突")


def _freeze(root, day, item, feed, usable_codes):
    pair = item["pair"]
    path = root/day
    check(path.resolve() == root.resolve()/day, "日片重定向")
    roster = path/(day+".json")
    args = SimpleNamespace(day=day, roster=roster, roster_sha256=pair["roster"])
    codes = tuple(p.roster_codes(args))
    check(digest(codes) == item["codes_sha256"], "父名册代码摘要")
    proof = feed.verify_pair(root, day, pair)
    anchor, later = _blocks(feed.read_pre(root, day, pair["pre"]), codes)
    for r in anchor:
        if r["reason"] in ("ok", "neutral"):
            check(D-16*SEC < r["book"]["received_ns"] <= D-SEC, "原窗口末帧越界")
    boundaries = [_clock(r["book"]) for r in later]
    for row, end in zip(anchor, boundaries, strict=True):
        _ordered(_clock(row["book"]), end)
    legal = tuple(usable_codes(date.fromisoformat(day), codes))
    # 四个许可日都早于换码。回调不得排序、合并、移分或引入名单外证券。
    check(legal == tuple(c for c in codes if c != "302132")
          and ("302132" not in codes or "300114" in legal), "日期有效原码")
    allowed = set(legal)
    events = [structure_feed.project(r) for r in anchor if r["code"] in allowed]
    boards = {b: structure.board_ranks([r for r in events if r["code"].startswith(b)])
              for b in structure.BOARDS}
    check(sum(b["roster"] for b in boards.values()) == len(legal), "有效名册分母")
    lock = dict(day=day, mode=pair["mode"], attempt=ATTEMPT, decision_ns=D, cutoff_ns=D-SEC,
                parent_sha256=pair["roster"], parent_count=len(codes), parent_codes_sha256=digest(codes),
                codes=list(legal), anchor_sha256=digest(anchor), boards=boards, events=events,
                applications=pair_mark.applications(legal, boards), feature_available_ns=None,
                diagnostic_only=True, trading_eligible=False)
    return lock, codes, proof, boundaries


def cached_close(roots, day, market, kind, expected):
    """只用已签收当日原价缓存，不传 fetcher。"""
    from capacity import close_pages
    check(day in PRIOR and market in MARKETS and kind == _kind(day), "收盘分区")
    rows, evidence = close_pages.read_partition(roots[kind], date.fromisoformat(day), market,
                                                kind=kind, expected=_sha(expected))
    check(evidence["sha256"] == expected, "收盘摘要")
    return rows


def _kind(day):
    return "end_close" if day == "2024-09-30" else "close"


def _prices(day, pins, codes, reader):
    from capacity.inventory import _number, _tick
    prices, seen = {}, set()
    for m in MARKETS:
        for row in reader(day, m, _kind(day), pins[m]):
            symbol = row["order_book_id"]
            check(row["date"] == day and re.fullmatch(r"[0-9]{6}\."+m, symbol)
                  and symbol[:6] not in seen and (m == "XSHG") == symbol.startswith("6"), "原价日键")
            code = symbol[:6]
            seen.add(code)
            if code in codes:
                prices[code] = _tick(_number(row["close"]))
    return prices


def _settle(root, day, item, lock, codes, feed, marked, reader, boundaries):
    pair = item["pair"]
    entry, exit_rows = _blocks(feed.read_post(root, day, pair["post"]), codes)
    for row, end in zip(entry, boundaries, strict=True):
        if row["books"]:
            _ordered(_clock(row["books"][0]), end)
    legal = set(lock["codes"])
    trades = {c: pair_mark.probes(c, a, b) for c, a, b in zip(codes, entry, exit_rows, strict=True)
              if c in legal}
    prices = _prices(day, item["close"], legal, reader)
    groups = pair_mark.compare(lock, trades, prices, marked)
    reasons = [dict(Counter(r["reason"] for r in rows if r["code"] in legal))
               for rows in (entry, exit_rows)]
    return dict(day=day, frozen_sha256=digest(lock), groups=groups, post_reasons=reasons,
                source=item, raw_close=True, asof_close_only=True, synthetic_exit=False,
                trading_eligible=False, non_account=True)


def run_four(root, plan, out, close_reader, *, usable_codes=None):
    """plan 须来自外部独立签收。close_reader(day, market, kind, pin) 校验后返回单日原价行。"""
    from exec import account_feed as feed
    from model import marked
    if usable_codes is None:
        from capacity import usable_codes
    _plan(plan)
    check(not out.resolve().is_relative_to(root.resolve()), "输入输出隔离")
    kernels = _kernels(marked, feed)
    frozen, reports, proofs, parents, boundaries = {}, {}, {}, {}, {}
    for day in PRIOR:
        check((out/day).resolve() == out.resolve()/day, "输出重定向")
        lock, parents[day], proofs[day], boundaries[day] = _freeze(root, day, plan[day], feed, usable_codes)
        frozen[day] = digest(lock)
        p._publish(out/day/"frozen.json", lock)
    count = 0
    for day in PRIOR:
        lock = p._pinned(out/day/"frozen.json", frozen[day], sealed=False, limit=32*2**20)
        count += len(lock["codes"])
        report = _settle(root, day, plan[day], lock, parents[day], feed, marked, close_reader,
                         boundaries[day])
        check(feed.verify_pair(root, day, plan[day]["pair"]) == proofs[day], "日片漂移")
        p._publish(out/day/"marked.json", report)
        reports[day] = digest(report)
    summary = dict(frozen=frozen, marked=reports, attempt=ATTEMPT, model=MODEL, proofs=proofs,
                   parent_rows=sum(map(len, parents.values())), usable_rows=count, plan_sha256=digest(plan),
                   kernels=kernels, preopen_verified=False, feature_completion_proven=False, timezone_proven=False,
                   research_only=True, non_account=True, trading_eligible=False)
    p._publish(out/"summary.json", summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("feed", "plan", "close", "end-close", "out"):
        parser.add_argument("--"+key, required=True, type=Path)
    parser.add_argument("--plan-sha256", required=True)
    args = parser.parse_args(argv)
    plan = p._pinned(args.plan, args.plan_sha256, sealed=False)
    roots = {"close": args.close, "end_close": args.end_close}
    check(all(not args.out.resolve().is_relative_to(x.resolve()) for x in roots.values()), "收盘根隔离")
    result = run_four(args.feed, plan, args.out, partial(cached_close, roots))
    print(digest(result))
    return result


if __name__ == "__main__":
    main()
