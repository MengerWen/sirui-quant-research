"""固定原头部名额，分别核对跨账户的申报差异和当窗扰动下的申报差异。"""
from collections import Counter
from itertools import groupby
import json
from pathlib import Path
import sys

from lot_grid import ARMS, CAP
from lot_report import EPS, FEE, slices
from verify import key, nums, read, require, sha


def compare(folder):
    source = folder/"audit"/"daily.csv.lots.csv"
    proof = json.loads((folder/"lots.json").read_bytes())["proof_sha256"]["daily.csv.lots.csv"]
    require(sha(source)==proof, "certified observations")
    batches = {}
    for (date,arm,capital),rows in groupby(read(source),key=key):
        require(capital==CAP and arm in ARMS and (date,arm) not in batches, "account date")
        batches[date,arm] = [nums(r) for r in rows if r["head"]=="1"]
    dates = sorted(set(d for d,_ in batches))
    require(len(dates)==308 and len(batches)==616, "coverage")
    days = []
    for date in dates:
        c = Counter()
        for v,u in zip(*(batches[date,a] for a in ARMS),strict=True):
            require(v["id"]==u["id"] and v["reference"]==u["reference"] and v["upper"]==u["upper"],
                    "same frozen prefix")
            c["head_slots"] += 1
            c["cross_sent_changed"] += (v["submitted"]!=u["submitted"])
            c["cross_filled_changed"] += (v["filled"]!=u["filled"])
            c["cross_order_lost"] += (v["submitted"]>0 and u["submitted"]==0)
            c["cross_fill_lost"] += (v["filled"]>0 and u["filled"]==0)
            c["cross_abs_submitted_delta"] += abs(v["submitted"]-u["submitted"])
            c["cross_abs_paid_delta"] += abs(v["paid"]-u["paid"])
            a = u["allocation"]
            c["head_paid"] += u["paid"]
            c["head_alloc"] += a
            c["upper_cost"] += u["submitted"]*(u["upper"]+EPS)*FEE
            c["over_even_without_tolerance"] += u["submitted"]*u["upper"]*FEE>a+.01
            for probe in ("price","volume"):
                same = abs(a-u[probe+"_allocation"])<=EPS
                changed = u["submitted"]!=u[probe+"_order"]
                c[probe+"_fixed"] += same
                c[probe+"_fixed_order_changes"] += same and changed
                c[probe+"_variable_order_changes"] += not same and changed
        c["head_net_excess"] = max(0.,c["upper_cost"]-c["head_alloc"])
        c["head_net_surplus"] = max(0.,c["head_alloc"]-c["upper_cost"])
        c["count_cross_order_days"] = int(c["cross_sent_changed"]>0)
        for probe in ("price","volume"):
            c[probe+"_fixed_days_with_changes"] = int(c[probe+"_fixed_order_changes"]>0)
        days.append(dict(date=date, totals=c))
    return dict(source_sha256=proof, periods={tag:{k:sum(r["totals"][k] for r in part)
                for k in days[0]["totals"]} for tag,part in slices(days).items()})


if __name__ == "__main__":
    root = Path(sys.argv[1])
    out = compare(root)
    with (root/"head.json").open("x",encoding="utf8") as f:
        json.dump(out, f, allow_nan=False)
