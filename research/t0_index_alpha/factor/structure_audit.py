"""签收冻结名单后，按实际开仓侧与同日同板全池逐组核对。"""
import argparse
import json
from pathlib import Path

from . import prior_probes as p, probe_costs as costs
from .prior_probes import SIDES, check, digest
from .structure import BOARDS, CUTS, NAME, RULE, board_ranks, registration


def _group(codes, trades, side):
    records = [trades[c][side] for c in codes]
    all_rows = costs.aggregate(records)
    closed = costs.aggregate(t for t in records if t.status == "closed")
    conditional = None
    if closed["requests"]:
        net = (closed["matched_gross_cents"]*costs.CENT
               - closed["entry_fee_1e7"]-closed["exit_fee_1e7"])
        conditional = dict(n=closed["requests"], net_1e7=net, entry_fen=closed["entry_cash_cents"])
    return dict(all_requests=all_rows, conditional_closed_only=conditional)


def compare(lock, trades):
    codes = [r["code"] for r in lock["events"]]
    check(set(trades) == set(codes) and len(codes) == len(trades)
          and all(set(v) == set(SIDES) for v in trades.values()), "全池两侧不可缺键")
    groups = {}
    for board in BOARDS:
        pool = [c for c in codes if c.startswith(board)]
        for side in SIDES:
            rank = lock["boards"][board]["sides"][side]
            buckets = dict(full_pool=pool, ranked=rank["order"], flow_positive=rank["flow_positive"])
            for pct in CUTS:
                cut = rank["cuts"][str(pct)]
                buckets[f"top_{pct}"] = cut["selected"]
                buckets[f"flow_{pct}"] = cut["flow_selected"]
            groups[f"{board}/{side}"] = {k: _group(v, trades, side) for k, v in buckets.items()}
    return groups


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", required=True, choices=p.PRIOR)
    parser.add_argument("--roster", type=Path, required=True)
    parser.add_argument("--roster-sha256", required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--summary-sha256", required=True)
    parser.add_argument("--exec-git")
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--frozen", required=True, type=Path)
    parser.add_argument("--frozen-sha256", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    codes = p.roster_codes(args)
    lock = p._pinned(args.frozen, args.frozen_sha256, sealed=False, limit=32*2**20)
    mode = "synthetic" if args.synthetic else "snapshot"
    check(lock["day"] == args.day and lock["identity"]["mode"] == mode
          and lock["identity"]["roster_sha256"] == args.roster_sha256
          and lock["rule"] == RULE and lock["attempt"] == registration()["fingerprint"]
          and [r["code"] for r in lock["events"]] == codes, "冻结身份")
    expected = {b: board_ranks([r for r in lock["events"] if r["code"].startswith(b)]) for b in BOARDS}
    check(digest(expected) == digest(lock["boards"]), "冻结排名漂移")
    root, summary, probe_codes = p._inputs(args)
    check(probe_codes == codes, "执行名册漂移")
    trades = p._execution(root, summary, codes)
    check(p.file_sha256(root/"summary.json") == args.summary_sha256
          and p.file_sha256(args.roster) == args.roster_sha256, "执行签收漂移")
    groups = compare(lock, trades)
    quality = {("XSHG/" if k.startswith("6") else "XSHE/")+k:
               dict(roster=v["full_pool"]["all_requests"]["requests"],
                    all_probes=v["full_pool"]["all_requests"]) for k, v in groups.items()}
    p._quality(summary, quality)
    result = dict(groups=groups, day=args.day, mode=mode, frozen_sha256=args.frozen_sha256,
                  execution_sha256=args.summary_sha256, non_account=True, pending_valued=False,
                  same_source_proven=False, diagnostic_only=True, trading_eligible=False)
    result["seal"] = digest(result)
    target = args.out/NAME/mode/args.day/"probes.json"
    check(target.resolve() == args.out.resolve()/NAME/mode/args.day/"probes.json"
          and not target.resolve().is_relative_to(root.resolve()), "输出路径")
    p._publish(target, result)
    print(json.dumps(dict(day=args.day, seal=result["seal"])))
    return result


if __name__ == "__main__":
    main()
