"""重验原3%与5%保额账户的同窗敏感性，先核逐笔字节，再按名额汇总。"""
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

from lot_report import EPS, assess
from verify import key, nums, period_rows, read, require, sha


def legacy(base, root):
    proofs = {p.name:sha(p) for p in sorted(base.glob("daily.csv*"))}
    require(len(proofs)==5 and all(sha(root/k)==v for k,v in proofs.items()), "original ledger parity")
    path = root/"daily.csv.lots.csv"
    proofs[path.name] = sha(path)
    groups = defaultdict(lambda:defaultdict(Counter))
    for row in read(path):
        day,arm,cap = key(row)
        require(arm in ("priority2_5_c3","priority2_5_c5") and cap==100000000, "fixed accounts")
        v = nums(row)
        card = assess(v)
        for tag in ("price","volume"):
            card[tag+"_same_alloc_changed"] = int(abs(v[tag+"_allocation"]-v["allocation"])<=EPS
                                                 and v[tag+"_order"]!=v["submitted"])
        groups[(arm,"head" if v["head"] else "tail")][day].update(card)
    require(len(groups)==4, "both groups")
    summary = {}
    for (arm,group),days in groups.items():
        require(len(days)==308, "full path")
        series = [{"date":d,"row":r} for d,r in sorted(days.items())]
        for tag,part in period_rows(series).items():
            total = Counter()
            for item in part:
                r = item["row"]
                total.update(r)
                total["order_changed_days"] += int(r["price_order_changed"]+r["volume_order_changed"]>0)
                total["over_days"] += int(r["submitted_limit"]>r["allocation"]+EPS)
            summary[f"{arm}:{group}:{tag}"] = dict(days=len(part), **total)
    return dict(proofs=proofs,profiles=summary)


if __name__=="__main__":
    original, output = map(Path,sys.argv[1:])
    result = legacy(original,output)
    with (output/"legacy.json").open("x") as f:
        json.dump(result,f,allow_nan=False)
