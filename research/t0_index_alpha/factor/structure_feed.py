"""独立签收双时点 pre。只投影开盘决策的全名册。"""
from collections import Counter
import gzip
from hashlib import sha256
from io import BytesIO
import json
import math
import re

from . import prior_probes as p
from .prior_probes import D, EXIT, SEC, check, digest, _sha

FEED = "agreement_flow_account_am_v1"
SOURCES = ("account_feed.cpp", "account_feed.py", "build_feed.sh", "snapshot_source.hpp",
           "assumed.hpp", "prior.hpp", "evidence.hpp", "replay.hpp", "digest.hpp",
           "assumed.py", "prior_session_reference.py", "seal.py")
FIELDS = {"date", "exchange", "code", "decision_ns", "reason", "book", "strength", "window_sha256"}
CUTOFF = D-SEC
OPEN = 34200*SEC
MAX_QTY = (2**63-1)//1_000_000


def _identity(args, i, n):
    git = args.exec_git
    check(git is None if args.synthetic else isinstance(git, str) and re.fullmatch("[a-f0-9]{40}", git),
          "执行提交")
    expected = dict(experiment=FEED, day=args.day, prior_date=p.PRIOR[args.day],
                    mode="synthetic" if args.synthetic else "snapshot",
                    research_only=True, trading_eligible=False, preopen_verified=False,
                    factor_completion_proven=False, coverage_proven=False, suspension_verified=False,
                    roster_assumption="previous_session_known", roster_scope=p.SCOPE,
                    cutoff_lag_ns=SEC, stocks=n, roster_sha256=args.roster_sha256,
                    binary=_sha(i["binary"]), sources={k: _sha(i["sources"][k]) for k in SOURCES},
                    git=git)
    check(digest(i) == digest(expected), "来源、时点或名册身份")


def read_anchor(args):
    codes = p.roster_codes(args)
    day = args.day
    root = args.input/day
    check(not root.is_symlink() and root.resolve() == args.input.resolve()/day, "日分区")
    doc = p._pinned(root/"pre.json", args.pre_sha256)
    _identity(args, doc["identity"], len(codes))
    check(doc["kind"] == "pre" and doc["rows"] == 2*len(codes), "事前表覆盖")
    path = root/"pre.jsonl.gz"
    check(not path.is_symlink() and path.is_file()
          and 0 < path.stat().st_size == doc["bytes"] <= 40*1024**2, "压缩表")
    data = path.read_bytes()
    check(sha256(data).hexdigest() == doc["sha256"], "压缩摘要")
    h, counts, anchor = sha256(), Counter(), []
    with gzip.GzipFile(fileobj=BytesIO(data)) as stream:
        for stamp in (D, EXIT):
            for code in codes:
                line = stream.readline(2049)
                check(len(line) <= 2048 and line.endswith(b"\n"), "行边界")
                h.update(line)
                row = json.loads(line, object_pairs_hook=p._unique)
                check(set(row) == FIELDS and row["date"] == day and row["code"] == code
                      and type(row["decision_ns"]) is int and row["decision_ns"] == stamp
                      and row["exchange"] == ("XSHG" if code.startswith("6") else "XSHE")
                      and isinstance(row["reason"], str) and row["reason"], "有序全键")
                counts[row["reason"]] += 1
                if stamp == D:
                    anchor.append(row)
        check(not stream.read(1) and h.hexdigest() == doc["stream_sha256"]
              and counts == doc["reasons"], "全表签收")
    return anchor, doc["identity"]


def _ladder(levels, total, ascending):
    check(type(levels) is list and len(levels) == 10 and type(total) is int
          and 0 <= total <= MAX_QTY, "depth_shape")
    last, hole, amount = None, False, []
    for pair in levels:
        check(type(pair) is list and len(pair) == 2 and all(type(x) is int for x in pair), "units")
        price, qty = pair
        if price == qty == 0:
            hole = True
        else:
            check(not hole, "depth_hole")
            check(0 < price <= 10_000_000 and 0 < qty <= total, "units")
            check(last is None or (price > last if ascending else price < last), "order")
            total -= qty
            last = price
        amount.append(price*qty)
    return amount[0], sum(amount[1:])


def _amounts(book):
    check(type(book) is dict and set(book) == {"event_ns", "received_ns", "official", "bids",
          "asks", "bid_total", "ask_total"} and book["official"] is True, "book_basis")
    e, r = book["event_ns"], book["received_ns"]
    check(type(e) is type(r) is int and OPEN <= e < r <= CUTOFF, "invalid_clock")
    bid, deep_bid = _ladder(book["bids"], book["bid_total"], False)
    ask, deep_ask = _ladder(book["asks"], book["ask_total"], True)
    check(bid+ask > 0, "empty_top")
    check(bid and ask, "one_sided")
    check(book["bids"][0][0] < book["asks"][0][0], "crossed")
    return bid, ask, deep_bid, deep_ask


def project(row):
    reason, book = row["reason"], row["book"]
    old, window = row["strength"], row["window_sha256"]
    if reason in ("ok", "neutral"):
        check(book is not None and type(old) is float and math.isfinite(old)
              and abs(old) <= 1 and (old == 0) == (reason == "neutral"), "原强度")
        _sha(window)
    else:
        check(old is None and window is None, "无证强度")
    event = dict(code=row["code"], exchange=row["exchange"], source_reason=reason,
                 reason="missing_book", strength=None, window_sha256=None, amounts_fen=None,
                 event_ns=None, received_ns=None, book_sha256=None, score=None)
    # 只有明确属于旧窗口的缺口可以与完整的单帧盘口共存。
    if reason not in {"ok", "neutral", "no_predecessor", "empty_window", "missing_counter",
                      "counter_break", "counter_units", "price_units", "missing_bbo", "missing_book"}:
        event["reason"] = reason
        return event
    if book is None or reason == "missing_book":
        return event
    try:
        b, a, db, da = _amounts(book)
    except ValueError as exc:
        event["reason"] = str(exc)
        return event
    event.update(event_ns=book["event_ns"], received_ns=book["received_ns"],
                 book_sha256=digest(book), amounts_fen=[b, a, db, da], strength=old, window_sha256=window)
    if not db+da:
        event["reason"] = "empty_deep"
    elif not db or not da:
        event["reason"] = "one_sided_deep"
    else:
        # 两个分数通分，保留未舍入的分子和正分母。
        event.update(reason="ok", score=[(b-a)*(db+da)-(db-da)*(b+a), (b+a)*(db+da)])
    return event
