"""固定 09:35:05 单帧十档金额结构。只发布事前名单及诊断。"""
import argparse
import json
from collections import Counter
from fractions import Fraction
from itertools import groupby
from math import sqrt
from pathlib import Path

from . import accounting, prior_probes as p, structure_feed
from .direction_contrast import BOARDS
from .structure_feed import CUTOFF, FEED, project, read_anchor
from .prior_probes import D, EXIT, SIDES, check, digest

NAME = "l1_minus_l2_l10_notional_v1"
CUTS = (2, 5)
RULE = dict(feature=NAME, feed=FEED, decision_ns=D, cutoff_ns=CUTOFF,
            levels="1 vs pooled 2..10; integer fen times shares; continuous two-sided depth",
            buy="descending", sell="ascending", ties="code ascending",
            percent=list(CUTS), rounding="ceil per eligible board", roster=p.SCOPE)


def registration():
    source = {path.name: path.read_text(encoding="utf8")
              for path in (Path(__file__), Path(structure_feed.__file__))}
    attempt = dict(source_sha=digest(source), sample="prior_session_reference/"+",".join(sorted(p.PRIOR)),
                   feature=NAME, label="same_side_vs_board_pool", model="fixed_ranking",
                   parameters=RULE, execution=f"active+3s/exit={EXIT}", basket="full_market_probes",
                   attempt_id=NAME)
    return dict(lane="factor", attempt=attempt, fingerprint=accounting.fingerprint(attempt),
                inherited=accounting.INHERITED, state="pending", p=None, q=None,
                counted_in_bh=False, main_delta=0)


def _midranks(scores, common):
    ranks = {}
    for _, members in groupby(sorted(common, key=scores.get), key=scores.get):
        tied = list(members)
        ranks.update(dict.fromkeys(tied, 2*len(ranks)+len(tied)+1))
    return ranks


def _rho(a, b, common):
    # 两倍平均秩，避免代码破同分制造相关性。
    x, y = (_midranks(scores, common) for scores in (a, b))
    center = len(common)+1
    xy = sum((x[c]-center)*(y[c]-center) for c in common)
    den = sqrt(sum((v-center)**2 for v in x.values())*sum((v-center)**2 for v in y.values()))
    return xy/den if den else None


def _order(scores, side):
    sign = -1 if side == "buy" else 1
    return sorted(scores, key=lambda c: (sign*scores[c], c))


def _head(order, pct):
    return order[:(len(order)*pct+99)//100]


def _delta(new, old):
    x, y = set(new), set(old)
    return dict(kept=sorted(x & y), added=sorted(x-y), displaced=sorted(y-x))


def board_ranks(events):
    new = {r["code"]: Fraction(*r["score"]) for r in events if r["score"] is not None}
    flow = {r["code"]: r["strength"] for r in events if r["strength"] is not None}
    common = new.keys() & flow.keys()
    result = dict(roster=len(events), eligible=len(new), flow_eligible=len(flow), common=len(common),
                  structure_only=len(new)-len(common), flow_only=len(flow)-len(common),
                  neither=len(events)-len(new.keys() | flow.keys()), spearman=_rho(new, flow, common),
                  reasons=dict(Counter(r["reason"] for r in events)), sides={})
    for side in SIDES:
        ranked, old = _order(new, side), _order(flow, side)
        positive = [c for c in old if (flow[c] > 0 if side == "buy" else flow[c] < 0)]
        x, y = ([c for c in order if c in common] for order in (ranked, old))
        cuts = {}
        for pct in CUTS:
            top, base = _head(ranked, pct), _head(positive, pct)
            cuts[str(pct)] = dict(selected=top, flow_selected=base,
                                  delta=_delta(top, base),
                                  common_rank_delta=_delta(_head(x, pct), _head(y, pct)))
        result["sides"][side] = dict(order=ranked, flow_order=old, flow_positive=positive, cuts=cuts)
    return result


def freeze(args):
    rows, identity = read_anchor(args)
    events = [project(row) for row in rows]
    boards = {b: board_ranks([r for r in events if r["code"].startswith(b)]) for b in BOARDS}
    mode = identity["mode"]
    out = args.out/NAME/mode/args.day
    check(out.resolve() == args.out.resolve()/NAME/mode/args.day
          and not out.resolve().is_relative_to((args.input/args.day).resolve()), "输出路径")
    trial = registration()
    # 整日压缩摘要还覆盖退出时点，仅放在独立来源回执中。
    lock = dict(rule=RULE, day=args.day, identity=identity, anchor_sha256=digest(rows),
                attempt=trial["fingerprint"], events=events, boards=boards, non_account=True,
                diagnostic_only=True, timezone_proven=False, trading_eligible=False)
    receipt = dict(day=args.day, pre_sha256=args.pre_sha256, roster_sha256=args.roster_sha256,
                   frozen_sha256=digest(lock), mode=mode, attempt=trial["fingerprint"],
                   diagnostic_only=True, factor_completion_proven=False, rows=len(events))
    check(p.file_sha256(args.roster) == args.roster_sha256, "名册漂移")
    pending = args.out/NAME/"pending"
    check(pending.resolve() == args.out.resolve()/NAME/"pending", "登记路径")
    p._publish(pending/(trial["fingerprint"]+".json"), trial)
    p._publish(out/"frozen.json", lock)
    p._publish(out/(args.pre_sha256[:24]+".json"), dict(receipt, seal=digest(receipt)))
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", required=True, choices=p.PRIOR)
    parser.add_argument("--roster", type=Path, required=True)
    parser.add_argument("--roster-sha256", required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--pre-sha256", required=True)
    parser.add_argument("--exec-git")
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--out", required=True, type=Path)
    receipt = freeze(parser.parse_args(argv))
    print(json.dumps(receipt, sort_keys=True))
    return receipt


if __name__ == "__main__":
    main()
