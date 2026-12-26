"""Stream a sealed CSV independently. The audit returns counts only."""
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path
import sys

SEC = 1_000_000_000
ANCHOR = 34505*SEC


def demand(condition, label):
    if not condition:
        raise ValueError(label)


def check_window(row, d, start):
    path, levels = row["window_path"], row["window_levels"]
    digest = hashlib.sha256((path+"#"+levels).encode("ascii")).hexdigest()
    demand(row["window_sha256"] == digest, "digest")
    frames = [tuple(map(int, p.split(":"))) for p in path.rstrip("|").split("|")]
    boundary = d-15*SEC
    demand(len(frames) == int(row["input_frames"]) >= 2 and start <= boundary
           and frames[0][1] <= boundary < frames[1][1], "predecessor")
    demand(tuple(map(int, (row["first_e_ns"], row["first_r_ns"], row["last_e_ns"],
                           row["last_r_ns"]))) == frames[0][:2]+frames[-1][:2], "endpoints")
    demand(row["excluded_frames"] == row["same_r_conflicts"] == "0", "conflict")
    signed = amount = spacing = 0
    for i, (e, r, t, v, b, a) in enumerate(frames):
        demand(start <= e < r <= d and a > b > 0 and min(t, v) >= 0, "frame clock or data")
        if not i:
            continue
        pe, pr, pt, pv, pb, pa = frames[i-1]
        dt, dv = t-pt, v-pv
        demand(pe < e and pr < r and dt >= 0 and dv >= 0 and bool(dt) == bool(dv), "sequence")
        spacing = max(spacing, r-pr)
        if dv:
            mid, half = (pb/100+pa/100)/2, (pa/100-pb/100)/2
            signed += dt/1e6 * min(1., max(-1., (dt/dv-mid)/half))
            amount += dt/1e6
    demand(spacing == int(row["max_spacing_ns"]), "spacing")
    totals = []
    five = 0
    for side, ladder in enumerate(levels.split("/")):
        pairs = [tuple(map(int, p.split(":"))) for p in ladder.rstrip("|").split("|")]
        demand(1 <= len(pairs) <= 10 and pairs[0][0] == frames[-1][4+side], "top")
        for i, (price, qty) in enumerate(pairs):
            demand(min(price, qty) > 0 and (not i or
                   (price-pairs[i-1][0])*(1 if side else -1) > 0), "ladder")
        totals.append(sum(p*q for p, q in pairs)/100)
        five += sum(p*q for p, q in pairs[:5])/100
    bid, ask = totals
    depth = (bid-ask)/(bid+ask)
    flow = signed/(amount+five/2+10000)
    aligned = math.copysign(min(abs(depth), abs(flow)), depth) if depth*flow > 0 else 0
    for field, value in (("bid10_rmb", bid), ("ask10_rmb", ask), ("depth5_rmb", five),
                         ("signed_rmb", signed), ("unsigned_rmb", amount), ("depth_bias", depth),
                         ("flow_15s", flow), ("alignment", aligned)):
        demand(math.isclose(float(row["window_"+field]), value, rel_tol=1e-10, abs_tol=1e-9), field)
    return len(frames)


def check_leg(row, prefix, decision, side, end):
    qty = cash = fee = last = 0
    items = row[prefix+"fills"].split("|")[:-1]
    demand(len(items) == int(row[prefix+"prints"]), "prints")
    if items:
        event = int(row[prefix+"event_ns"])
        receipt = int(row[prefix+"received_ns"])
        demand(decision < event < receipt < end and 3*SEC <= receipt-decision <= 6*SEC
               and int(row[prefix+"arrival_ns"]) == decision+3*SEC, "arrival")
    for item in items:
        e, r, ack, n, price, f = map(int, item.split(":"))
        demand(e < r < end and r >= last and ack == r+50_000_000, "fill clock")
        if prefix == "passive_open_":
            demand(receipt < e and r <= receipt+3*SEC and int(row[prefix+"ahead"]) > 0, "posting")
        else:
            demand(event == e and receipt == r, "sweep")
        demand(n > 0 and price > 0 and f == n*price*(59 if side else 9), "fee")
        qty += n
        cash += n*price
        fee += f
        last = r
    demand((qty, cash, fee, last, last+50_000_000 if last else 0) ==
           tuple(int(row[prefix+k]) for k in ("shares", "cash_cents", "fee_1e7", "fill_ns", "ack_ns")),
           "leg")
    return qty, len(items)


def audit(path, day, market):
    counts = Counter()
    previous = ("", 0)
    with path.open(encoding="ascii", newline="") as stream:
        for row in csv.DictReader(stream):
            demand(None not in row and None not in row.values(), "CSV layout")
            d, exit_ns = int(row["decision_ns"]), int(row["exit_ns"])
            start, end = (34200*SEC, 41400*SEC) if d < 43200*SEC else (46800*SEC, 53820*SEC)
            key = (row["code"], d)
            demand(previous < key and start <= d < end and row["date"] == day
                   and row["exchange"] == market, "unique sorted partition")
            previous = key
            counts["intents"] += 1
            group = row["proof_group"]
            demand((d == ANCHOR) == (group == "anchor"), "anchor")
            ok = row["proof_reason"] == "ok"
            proven = ok and group in ("grid", "anchor")
            demand(row["window_proven"] == str(int(proven)), "admission")
            demand(row["window_source_received_ns"] == (row["last_r_ns"] if proven else "") and
                   row["window_asof_ns"] == (str(d) if proven else ""), "asof")
            if ok:
                counts["frame_dependencies"] += check_window(row, d, start)
                counts["windows"] += 1
                counts["proven"] += proven
                counts[group+"_aligned"] += float(row["window_alignment"]) != 0
            else:
                demand(not any(row[k] for k in ("window_sha256", "window_levels", "window_path",
                                                "window_flow_15s", "window_alignment")), "missing")
            counts["legacy_candidates"] += int(row["legacy_candidate"])
            counts["legacy_matches"] += int(row["legacy_values_match"])
            boundary = d >= end-17*SEC
            demand(boundary == (row["active_open_reason"] == "no_exit_window"), "cutoff")
            counts["no_exit_window"] += boundary
            if exit_ns:
                demand(d+10*SEC < exit_ns <= end-7*SEC, "exit")
            for arm in ("active", "passive"):
                side = int(row["side"])
                opened, n = check_leg(row, arm+"_open_", d, side, end)
                closed, m = check_leg(row, arm+"_close_", exit_ns, 1-side, end)
                if opened:
                    demand(0 < int(row[arm+"_open_ack_ns"]) <= exit_ns, "ack")
                    demand(arm == "active" or market == "XSHE", "passive clock")
                demand(opened-closed == int(row[arm+"_pending"]) >= 0, "quantity")
                counts[arm+"_open_shares"] += opened
                counts[arm+"_close_shares"] += closed
                counts[arm+"_prints"] += n+m
    return counts


def run(root):
    from seal import recover
    from gate import DAYS
    docs = json.loads((root/"summary.json").read_bytes())
    total = Counter()
    keys = [(day, market) for day in DAYS for market in ("XSHE", "XSHG")]
    for (day, market), doc in zip(keys, docs, strict=True):
        path = root/f"{day}-{market}.csv"
        demand(recover(path, doc["identity"]) == doc, "seal")
        result = audit(path, day, market)
        boards = list(doc["report"]["boards"].values())
        for k in ("intents", "no_exit_window", "active_open_shares", "active_close_shares",
                  "passive_open_shares", "passive_close_shares"):
            demand(result[k] == sum(b[k] for b in boards), k)
        total.update(result)
    print(json.dumps(dict(total, shards=len(docs), status="passed"), sort_keys=True))


if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).resolve().parents[3])]
    run(Path(sys.argv[1]))
