"""在冻结报价诊断中核对复权单位、价格范围和方向覆盖（支持120日或全308日）。"""
import argparse
import json
from pathlib import Path

import numpy as np

from dev_window_inputs import axes, project, require, signed, write
from dev_window_value import decisions, load_day, prior_info


def _empty_stats():
    return dict(
        scored=0, paired=0, incomplete_but_paired=0, carried=0, no_buy=0,
        entry_absent_bid=0, exit_absent_ask=0, upper_missing=0, lower_missing=0,
        above_limit=0, below_limit=0, unmatched_units=0, large_moves=0,
        large_moves_incomplete=0,
    )


def _check_range(work, folder, days, codes, start_idx, end_idx):
    stats = _empty_stats()
    for i in range(start_idx, end_idx):
        day = days[i]
        manifest = json.loads((folder / "days" / (day + ".receipt.json")).read_bytes())
        x = decisions(load_day(folder, day, "features"), prior_info(folder, days[i - 1]))
        idx = np.r_[x["head"], x["other"]]
        result = load_day(folder, day, "outcomes")
        p, _, _, proj, support = project(work, day, len(codes))
        require(manifest["projection"] == proj and manifest["support"] == support, "projection receipts")
        p = p[idx]
        entry, exit_px, complete = (result[k][idx] for k in ("entry", "exit", "complete"))
        both = np.isfinite(entry) & np.isfinite(exit_px)
        stats["scored"] += len(idx)
        stats["paired"] += int(both.sum())
        stats["incomplete_but_paired"] += int((both & ~complete).sum())
        stats["carried"] += int((np.isfinite(entry) & ~both).sum())
        stats["no_buy"] += int((~np.isfinite(entry)).sum())
        stats["entry_absent_bid"] += int((both & (p[:, 21] > 0)).sum())
        stats["exit_absent_ask"] += int((both & (p[:, 30] > 0)).sum())
        big = both & (np.abs(exit_px / entry - 1) > .05)
        stats["large_moves"] += int(big.sum())
        stats["large_moves_incomplete"] += int((big & ~complete).sum())
        for px, col in ((entry, 19), (exit_px, 26)):
            raw = px / p[:, 0]
            ok = np.isfinite(px)
            stats["unmatched_units"] += int((ok & ~np.isclose(raw, p[:, col], rtol=1e-12, atol=1e-10)).sum())
            stats["upper_missing"] += int((ok & ~np.isfinite(p[:, 4])).sum())
            stats["lower_missing"] += int((ok & ~np.isfinite(p[:, 5])).sum())
            stats["above_limit"] += int((ok & (raw > p[:, 4] + 1.e-6)).sum())
            stats["below_limit"] += int((ok & (raw < p[:, 5] - 1.e-6)).sum())
    return stats


def check(work, folder, *, mode="whole"):
    if mode == "legacy120":
        days, codes = axes(work, tail=120)
        report = json.loads((folder / "comparison-120.json").read_bytes())
        stats = _check_range(work, folder, days, codes, 60, 120)
        full = report["eligible"]
        require(stats["scored"] == full["slots"] and stats["no_buy"] == full["no_buy"]
                and stats["carried"] == full["carried"], "frozen counts 120")
        write(folder / "price-check-120.json", stats)
        return stats

    days, codes = axes(work, tail=None)
    report = json.loads((folder / "comparison-308.json").read_bytes())
    require(signed(folder / "source-308.json") == report["source_sha256"], "receipt 308")
    all_307 = _check_range(work, folder, days, codes, 1, len(days))
    eval_248 = _check_range(work, folder, days, codes, 60, len(days))
    old_last60 = _check_range(work, folder, days, codes, len(days) - 60, len(days))
    for label, got, expected in (
        ("all_307", all_307, report["d4b_all_evaluable"]["all_307"]["eligible"]),
        ("eval_248", eval_248, report["eligible"]),
        ("old_last60", old_last60, report["subperiods"]["old_last60"]["eligible"]),
    ):
        require(got["scored"] == expected["slots"] and got["no_buy"] == expected["no_buy"]
                and got["carried"] == expected["carried"], f"frozen counts {label}")
    out = dict(all_307=all_307, eval_248=eval_248, old_last60=old_last60)
    write(folder / "price-check-308.json", out)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--mode", choices=("whole", "legacy120"), default="whole")
    args = parser.parse_args(argv)
    check(args.work, args.folder, mode=args.mode)


if __name__ == "__main__":
    main()
