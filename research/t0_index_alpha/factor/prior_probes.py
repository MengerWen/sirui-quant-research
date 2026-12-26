"""前日名册固定探针的独立日切复算。只读已签收工程分片。"""
import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from . import adapter, probe_costs as costs
from .probe_costs import SEC, SIDES, EXIT
from .run_adapter import SPEC, file_sha256, sign
from .run_window import _require as check, _sha, digest

NAME = "receipt_flow_assumed_1s_exit1120_v1"
BASE = "receipt_flow_assumed_1s_v1"
SCOPE = "prior_session_reference"
PRIOR = {"2024-09-25": "2024-09-24", "2024-09-26": "2024-09-25",
         "2024-09-27": "2024-09-26", "2024-09-30": "2024-09-27"}
DRIVER = "f34e59c2bedf29f56f588916bda64942f9ee31e15696847eddf4de4272f7fc67"
PRIOR_DRIVER = "c597fce4ee418716dc7f3e10c849d9de9e5e8a0b764f1d77368c3dd2bcc8a926"
D = adapter.abi.OPEN5M_TIMELY_CUTOFF_NS
GRID = tuple(sorted([*adapter.GRID.tolist(), D]))
RULE = dict(experiment=NAME, decision_ns=D, cutoff_ns=D-SEC, exit_ns=EXIT,
            threshold=0, comparison="positive_strength_vs_same_stock_reverse",
            mutually_exclusive=True, research_only=True, trading_eligible=False,
            preopen_verified=False, roster_assumption="previous_session_known")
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


def _unique(pairs):
    check(len(dict(pairs)) == len(pairs), "重复字段")
    return dict(pairs)


def _pinned(path, pin, *, sealed=True, limit=2**20):
    check(not path.is_symlink() and path.is_file() and path.stat().st_size <= limit, "签收路径")
    raw = path.read_bytes()
    check(sha256(raw).hexdigest() == _sha(pin), "外部摘要")
    doc = json.loads(raw, object_pairs_hook=_unique)
    if sealed:
        check(doc.pop("seal") == digest(doc), "签收指纹")
    return doc


def roster_codes(args):
    day = adapter.dev(args.day)
    check(day in PRIOR and args.roster.name == day+".json", "开发分区")
    u = _pinned(args.roster, args.roster_sha256, sealed=False)
    check(set(u) == {"date", "prior_date", "scope", "codes", "source_sha256"}
          and u["date"] == day and u["prior_date"] == PRIOR[day] and u["scope"] == SCOPE,
          "前日名册身份")
    _sha(u["source_sha256"])
    codes = u["codes"]
    check(type(codes) is list and 4 <= len(codes) <= 8192
          and all(re.fullmatch(r"(?:00[0-3]|30[0-2]|60[0135]|688)[0-9]{3}", c) for c in codes)
          and codes == sorted(set(codes)) and {c[:2] for c in codes} == {"00", "30", "60", "68"},
          "四板名册")
    return codes


def _inputs(args):
    codes = roster_codes(args)
    day = args.day
    mode = "synthetic" if args.synthetic else "snapshot"
    root = args.input/SCOPE/NAME/mode/day
    check(root.resolve() == args.input.resolve()/SCOPE/NAME/mode/day, "分区重定向")
    summary = _pinned(root/"summary.json", args.summary_sha256)
    identity = summary["identity"]
    expected = dict(day=day, prior_date=PRIOR[day], mode=mode, experiment=NAME, exit_experiment=NAME,
                    probe_experiment=BASE, roster_sha256=args.roster_sha256, stocks=len(codes),
                    driver=DRIVER, prior_driver=PRIOR_DRIVER, cutoff_lag_ns=SEC, research_only=True,
                    source_identity_proven=False, coverage_proven=False, factor_completion_proven=False,
                    trading_eligible=False, preopen_verified=False, roster_scope=SCOPE,
                    roster_assumption="previous_session_known", exit_status="assumed_1120_anchor_only",
                    exit_decision_ns=EXIT)
    source = summary["source"]
    if not args.synthetic:
        check(args.exec_git and re.fullmatch("[0-9a-f]{40}", args.exec_git)
              and source["queries"] > 0, "执行版本或快照来源")
        expected["git"] = args.exec_git
        _sha(source["source_sha256"])
    expected["binary"] = _sha(identity["binary"])
    check(digest(identity) == digest(expected) and source["day"] == day and source["stocks"] == len(codes)
          and source["source"] == ("synthetic" if args.synthetic else "l2.snapshot"), "执行身份")
    return root, summary, codes


def _rows(root, summary, codes, kind):
    """按名册顺序流式核对全键。消费者须耗尽迭代器后才能签收。"""
    identity = summary["identity"]
    day = identity["day"]
    doc = _pinned(root/(kind+".json"), summary[kind])
    path = root/(kind+".csv.gz")
    grid = (D,) if kind == "exit1120" else GRID
    check(doc["kind"] == kind and digest(doc["identity"]) == digest(identity)
          and doc["rows"] == len(codes)*len(grid)*2 and not path.is_symlink()
          and path.stat().st_size == doc["bytes"] and file_sha256(path) == doc["sha256"], "表身份")
    stream = sha256()
    reasons = Counter()
    label = NAME if kind == "exit1120" else BASE
    reason = {"signals": 9, "probes": 19, "exit1120": 25}[kind]
    with gzip.open(path, "rb") as source:
        def line():
            raw = source.readline(1025)
            check(len(raw) <= 1024 and raw.endswith(b"\n"), "行长度或截断")
            stream.update(raw)
            return raw[:-1].decode("ascii")
        header = KEY+HEAD[kind]
        check(line() == header, "模式")
        width = header.count(",")+1
        for code in codes:
            market = "XSHG" if code.startswith("6") else "XSHE"
            for d in grid:
                pair = []
                for side in SIDES:
                    row = line().split(",")
                    check(len(row) == width and row[:8] ==
                          [label, "true", "false", day, market, code, str(d), side], "全键覆盖")
                    reasons[row[reason]] += 1
                    pair.append(row)
                yield code, d, pair
        check(not source.read(1) and stream.hexdigest() == doc["stream_sha256"]
              and reasons == doc["reasons"], "流摘要、行数或原因")


def _direction(pair, d):
    buy, sell = pair
    check(buy[8:17] == sell[8:17] and buy[18] == sell[18] and buy[8] == str(d-SEC)
          and buy[9], "双向信号或截点不一致")
    if buy[9] not in ("ok", "neutral"):
        check(not any(buy[13:]) and not sell[17], "缺证带值")
        return "missing"
    first, last = map(costs.integer, buy[11:13])
    check(costs.integer(buy[10]) >= 2 and (34200 if d < 43200*SEC else 46800)*SEC
          <= first <= d-16*SEC < last <= d-SEC, "前序与截止时钟")
    _sha(buy[18])
    bid, ask, depth, flow, strength = map(float, buy[13:18])
    check(min(bid, ask) > 0 and math.isfinite(bid+ask) and abs(flow) <= 1
          and math.isclose(depth, (bid-ask)/(bid+ask), rel_tol=1e-14, abs_tol=1e-14), "深度或方向流")
    expected = math.copysign(min(abs(depth), abs(flow)), depth) if depth*flow > 0 else 0.
    check(strength == expected == -float(sell[17]) and (expected == 0) == (buy[9] == "neutral"),
          "方向强度")
    return "buy" if expected > 0 else "sell" if expected < 0 else "neutral"


def _publish(path, record):
    if path.exists():
        check(not path.is_symlink() and json.loads(path.read_bytes(), object_pairs_hook=_unique) == record,
              "重入签收漂移")
    else:
        check(not path.is_symlink(), "重入路径")
        sign(path, record)


def freeze(root, summary, codes, out):
    choices = {}
    anchors = sha256()
    for code, d, pair in _rows(root, summary, codes, "signals"):
        side = _direction(pair, d)
        if d == D:
            choices[code] = side
            anchors.update(bytes.fromhex(digest(pair)))
    i = summary["identity"]
    coverage = dict(roster=len(codes), **{s: list(choices.values()).count(s)
                                         for s in (*SIDES, "neutral", "missing")})
    lock = dict(**RULE, day=i["day"], prior_date=i["prior_date"], roster_sha256=i["roster_sha256"],
                mode=i["mode"], spec=SPEC, coverage=coverage, anchors_sha256=anchors.hexdigest(),
                directions_sha256=digest([[c, choices[c]] for c in codes]))
    _publish(out/"frozen.json", lock)
    return choices, lock


def _execution(root, summary, codes):
    reference = {}
    for code, d, pair in _rows(root, summary, codes, "probes"):
        lot = 200 if code.startswith("688") else 100
        legs = []
        for row in pair:
            a = costs.leg(row[8:20], row[7], d, lot)
            check(row[20:] == ["pending_rule", str(a.shares)], "原入场状态")
            legs.append(a)
        costs.check_book(*legs)
        if d in (D, EXIT):
            reference[code, d] = legs
    result = {}
    for code, _, pair in _rows(root, summary, codes, "exit1120"):
        result[code] = {side: costs.reconcile(pair[i], side, reference[code, D][i],
                                              reference[code, EXIT][1-i])
                        for i, side in enumerate(SIDES)}
    return result


def _groups(codes, choices, trades):
    result = {}
    for board in ("00", "30", "60", "68"):
        market = "XSHG" if board in ("60", "68") else "XSHE"
        block = [c for c in codes if c.startswith(board)]
        for side, other in (SIDES, SIDES[::-1]):
            aligned = [c for c in block if choices[c] == side]
            opposite = [c for c in block if choices[c] == other]
            result[f"{market}/{board}/{side}"] = dict(
                roster=len(block), missing=sum(choices[c] == "missing" for c in block),
                neutral=sum(choices[c] == "neutral" for c in block),
                all_probes=costs.aggregate(trades[c][side] for c in block),
                aligned=costs.aggregate(trades[c][side] for c in aligned),
                opposite=costs.aggregate(trades[c][side] for c in opposite),
                paired=costs.paired([(trades[c][side], trades[c][other]) for c in aligned]))
    return result


def _quality(summary, groups):
    # 只在逐笔复算完成后比对执行侧匿名总量，不用成交覆盖定义信号池。
    if "quality" not in summary and summary["identity"]["mode"] == "synthetic":
        return
    ref = summary.get("quality", {}).get("by_board_side_group", {})
    for key, group in groups.items():
        raw = ref.get(key.split("/", 1)[1]+"/anchor", {})
        totals = group["all_probes"]
        check(raw.get("probes") == group["roster"] == totals["requests"]
              and all(raw.get(field) == totals[field] for field in (
                  "entry_requested", "exit_requested", "entry_shares", "exit_shares",
                  "entry_fee_1e7", "exit_fee_1e7", "entry_impact_cents", "exit_impact_cents",
                  "pending_shares")), "执行汇总与独立复算不符")
        for phase in ("entry", "exit"):
            check(all(raw.get(phase+"_"+k) == n for k, n in totals[phase+"_reasons"].items()),
                  "未成原因不一致")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", required=True, choices=PRIOR)
    parser.add_argument("--roster", required=True, type=Path)
    parser.add_argument("--roster-sha256", required=True)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--summary-sha256", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--exec-git")
    parser.add_argument("--synthetic", action="store_true")
    args = parser.parse_args(argv)
    root, summary, codes = _inputs(args)
    out = args.out/summary["identity"]["mode"]/args.day
    check(out.resolve() == args.out.resolve()/summary["identity"]["mode"]/args.day
          and not out.resolve().is_relative_to(root.resolve()), "输出分区")
    choices, lock = freeze(root, summary, codes, out)
    trades = _execution(root, summary, codes)
    check(file_sha256(root/"summary.json") == args.summary_sha256
          and file_sha256(args.roster) == args.roster_sha256, "源签收漂移")
    report = dict(**lock, frozen_sha256=digest(lock), input_sha256=args.summary_sha256,
                  kernel=[file_sha256(Path(p)) for p in (__file__, costs.__file__, adapter.__file__)],
                  units=dict(quantity="shares", cents_per_yuan=100, fee_units_per_yuan=10**7,
                             ack_delay_ns=costs.ACK, impact="included_in_cash"),
                  non_account=True, pending_valued=False, groups=_groups(codes, choices, trades))
    _quality(summary, report["groups"])
    report["seal"] = digest(report)
    _publish(out/"audit.json", report)
    print(json.dumps(dict(day=args.day, seal=report["seal"], coverage=report["coverage"],
                          frozen_sha256=report["frozen_sha256"], research_only=True)))
    return report


if __name__ == "__main__":
    main()
