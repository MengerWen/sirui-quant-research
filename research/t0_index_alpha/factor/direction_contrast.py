"""匿名双闭合金额的日板同执行方向对照。"""
import argparse
from fractions import Fraction
from pathlib import Path

from . import prior_probes as prior
from .probe_costs import CENT, RATE, SIDES
from .run_window import _require as check, digest

BOARDS = ("00", "30", "60", "68")


def _ratio(row, arm, side):
    entry = row[arm+"_entry_fen"]
    gross = row[arm+"_gross_fen"]
    net = row[arm+"_net"]
    exit_cash = entry + (gross if side == "buy" else -gross)
    fee = entry*RATE[side] + exit_cash*RATE["sell" if side == "buy" else "buy"]
    check(net == gross*CENT-fee and min(entry, exit_cash) >= 0
          and (min(entry, exit_cash) > 0 if row["n"] else not (entry or exit_cash)),
          "开仓本金或双端费用量纲")
    return Fraction(net*10_000, entry*CENT) if entry else None


def _mean(values):
    if not values or None in values:
        return None
    return float(sum(values)/len(values))


def _per_share(left, right, lot):
    # prior_probes._execution 固定每股日一手，reconcile 只允许开满的一手完整闭合。
    n, m = left["n"]*lot, right["n"]*lot
    a = Fraction(left["aligned_net"], n*10**7) if n else None
    b = Fraction(right["opposite_net"], m*10**7) if m else None
    return dict(same_sign_shares=n, other_sign_shares=m,
                spread_yuan_per_share=None if not n or not m else float(a-b))


def contrast(blocks, days):
    """每组输入按事前信号方向分桶。仅对照同一开仓方向下的两组条件金额。"""
    check(days and len(set(days)) == len(days) and set(days) <= prior.PRIOR.keys()
          and set(blocks) == {f"{d}/{b}/{s}" for d in days for b in BOARDS for s in SIDES},
          "日板键不全")
    daily, spread = {}, {s: [] for s in SIDES}
    shares = 0
    for day in sorted(days):
        groups = {}
        for board in BOARDS:
            pair = {s: blocks[f"{day}/{board}/{s}"] for s in SIDES}
            check(all(type(x) is int for r in pair.values() for x in r.values())
                  and all(0 <= r["n"] <= r["requests"] for r in pair.values()), "分母")
            lot = 200 if board == "68" else 100
            shares += sum(r["n"]*lot for r in pair.values())
            group = {}
            for side, other in (SIDES, SIDES[::-1]):
                a = _ratio(pair[side], "aligned", side)
                b = _ratio(pair[other], "opposite", side)
                delta = None if a is None or b is None else a-b
                spread[side].append(delta)
                group[side] = dict(
                    **_per_share(pair[side], pair[other], lot),
                    same_sign_n=pair[side]["n"], other_sign_n=pair[other]["n"],
                    same_sign_entry_fen=pair[side]["aligned_entry_fen"],
                    other_sign_entry_fen=pair[other]["opposite_entry_fen"],
                    same_sign_bp=None if a is None else float(a),
                    other_sign_bp=None if b is None else float(b),
                    spread_bp=None if delta is None else float(delta))
            groups[board] = group
        daily[day] = dict(boards=groups, equal_board_bp={s: _mean(v[-4:]) for s, v in spread.items()})
    return dict(daily=daily, equal_day_board_bp={s: _mean(v) for s, v in spread.items()},
                positive_blocks={s: sum(x is not None and x > 0 for x in v) for s, v in spread.items()},
                both_closed=sum(r["n"] for r in blocks.values()),
                requests=sum(r["requests"] for r in blocks.values()),
                selection="conditional_both_closed_only", denominator="one_side_gross_entry_fen",
                both_closed_shares=shares, per_stock_return_identified=False,
                share_weighted_return_identified=False, non_account=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    doc = prior._pinned(args.input, args.sha256, sealed=False)
    check(doc["sha"] == "fd98625d0b896101d9e04edfeefd60a1fbe23fe5"
          and doc["net_scale"] == 10**7 and doc["selection"] == "both_closed_only"
          and doc["full"] is False, "签收身份")
    result = contrast(doc["byblock"], prior.PRIOR)
    for col, value in doc["sums"]["total"].items():
        check(sum(r[col] for r in doc["byblock"].values()) == value, "金额或数量汇总")
    result.update(input_sha256=args.sha256, coverage=doc["coverage"])
    result["seal"] = digest(result)
    prior._publish(args.out, result)
    print(result["seal"])
    return result


if __name__ == "__main__":
    main()
