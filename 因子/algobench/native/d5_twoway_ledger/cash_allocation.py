"""按原账户先验等额分配，再接入仅改变前 2% 预留顺序的账户。"""
from collections import defaultdict
import json
from pathlib import Path
from statistics import fmean
import sys

from allocation_grid import grid
from allocation_report import load, pair, profile
from verify import key, period_rows, read, require, sha

CAP = 100_000_000
CASH = (3, 5)
ARMS = ("equal_2", "equal_5", "priority2_5")
COMPONENTS = ("base_bp", "direct_bp", "carry_bp", "cash_bp", "im_beta_bp", "basis_bp")
FUNDS = ("cash_target", "opening_cash", "opening_margin", "prior_buys", "buffer_available",
         "unavailable", "buy_requested", "head_alloc", "tail_alloc", "head_paid", "tail_paid",
         "head_unspent", "tail_unspent", "outside_budget", "unused")


def configs(priority):
    for c in CASH:
        for row in grid():
            arm, cap = row[:2]
            if cap == CAP and arm in [x+"_am" for x in ARMS] and (row[-1] == "priority2") == priority:
                row[0], row[5] = arm[:-2]+f"c{c}", (100-c)/100
                yield row


def design(root, priority):
    root.mkdir()
    arms = list(configs(priority))
    require(len(arms) == (2 if priority else 4), "frozen matrix")
    (root/"grid.cfg").write_text("".join(" ".join(map(str, row))+"\n" for row in arms))
    (root/"trial-design.json").write_text(json.dumps(dict(configs=arms, max_date="2025-09-30",
                                                        risk_trial_count=0, model_fits=0))+"\n")


def payments(folders):
    paid = defaultdict(float)
    for folder in folders:
        for event in read(folder/"daily.csv.cash.csv"):
            if event["window"] == "0" and event["buy"] == "1":
                paid[key(event)] += float(event["value"])+float(event["fee"])
    return paid


def confirm(r, prev, cash, total, *, base_reserve=None):
    target = prev*cash/100
    spent = r["buy_spent"]
    before = total-spent
    free = r["opening_cash"]-r["opening_margin"]
    # 只扣窗口内所有买入与买费，任何同窗卖出均不得垫款。
    committed = before if base_reserve is None else base_reserve
    require(before<=committed+1.e-6 and committed<=free+1.e-6, "base commitment")
    available = max(0., min(target, free-committed))
    require(r["reverse_released"] == 0 and before >= -1e-6 and total <= free+1e-6, "prefunded buys")
    budget = min(available, r["buy_requested"])
    err = max(abs(r["buffer_available"]-available), abs(budget-r["buy_budget"]),
              abs(r["entry_buy"]*1.00009-spent))
    require(err < 1e-6, "cash reconciliation")
    r.update(cash_target=target, prior_buys=before, unavailable=target-available,
             outside_budget=available-budget, head_unspent=r["head_alloc"]-r["head_paid"],
             tail_unspent=r["tail_alloc"]-r["tail_paid"], confirm_error=err)
    require(abs(r["head_unspent"]+r["tail_unspent"]+r["outside_budget"]-r["unused"])<1e-6,
            "idle funds")
    index = r["index2000"]
    ratio = r["opening_cash"]/prev
    r.update(cash_bp=-ratio*index*1e4, base_bp=(r["base_pnl"]/prev-(1-ratio)*index)*1e4,
             im_beta_bp=(r["future_pnl"]-r["future_basis"])/prev*1e4,
             buffer_pct=r["buffer_available"]/prev*100)
    require(abs(sum(r[k] for k in COMPONENTS)-r["net"]*1e4)<1e-8, "attribution")


def metrics(arr):
    out = profile(arr)
    out.update({k:fmean(r[k] for r in arr) for k in (*FUNDS, *COMPONENTS, "buffer_pct")})
    out.update(tail_slots=int(sum(r["selected_top"] for r in arr)-sum(r["head_count"] for r in arr)),
               cash_short_days=sum(r["unavailable"]>1e-6 for r in arr),
               max_confirm_error=max(r["confirm_error"] for r in arr))
    return out


def report(root, priority):
    folders = [root/"baseline"] + ([root/"priority"] if priority else [])
    matrix = list(configs(False)) + (list(configs(True)) if priority else [])
    accounts, audit = load(folders[0], configs=matrix, extra=folders[1:])
    paid = payments(folders)
    profiles, paired = {}, {}
    for c in CASH:
        slices = {}
        for name in ARMS[:3 if priority else 2]:
            arm = name+f"_c{c}"
            arr = accounts[arm, CAP]
            ref = accounts[f"equal_2_c{c}", CAP]
            prev = CAP
            for r, head in zip(arr, ref, strict=True):
                require(r["date"] == head["date"], "reference day")
                r["head_count"] = head["selected_top"]
                confirm(r, prev, c, paid[r["date"], arm, CAP])
                prev = r["nav"]
            slices[name] = period_rows(arr)
            for tag, data in slices[name].items():
                profiles[arm+":"+tag] = metrics(data)
        for left, right in (("equal_5", "equal_2"), ("priority2_5", "equal_2"), ("priority2_5", "equal_5")):
            if left not in slices:
                continue
            for tag, a in slices[left].items():
                b = slices[right][tag]
                delta = pair(a, b)
                for k in (*COMPONENTS, *FUNDS):
                    delta[k] = fmean(x[k]-y[k] for x,y in zip(a,b,strict=True))
                paired[f"{left}-{right}_c{c}:{tag}"] = delta
    proofs = {p.relative_to(root).as_posix():sha(p) for folder in folders
              for p in folder.iterdir() if p.is_file()}
    out = dict(audit=audit, proof_sha256=proofs, profiles=profiles, paired=paired)
    target = root/("cash.json" if priority else "equal.json")
    with target.open("x", encoding="utf8") as f:
        json.dump(out, f, allow_nan=False)


if __name__ == "__main__":
    action, path = sys.argv[1:]
    require(action in ("baseline", "priority", "equal", "cash"), "operation")
    if action in ("baseline", "priority"):
        design(Path(path)/action, action == "priority")
    else:
        report(Path(path), action == "cash")
