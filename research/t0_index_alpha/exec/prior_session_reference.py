"""Preceding-session roster and independent simulated 09:35:05 to 11:20 probes."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys

if __package__:
    from . import assumed as sim
else:
    import assumed as sim

require, digest = sim.require, sim.digest
SCOPE = "prior_session_reference"
NAME = "receipt_flow_assumed_1s_exit1120_v1"
PRIOR = {"2024-09-25": "2024-09-24", "2024-09-26": "2024-09-25",
         "2024-09-27": "2024-09-26", "2024-09-30": "2024-09-27"}
D, EXIT = 34505*sim.SEC, 40800*sim.SEC
FIELDS = ("exit_decision_ns,exit_side,entry_shares,entry_ack_ns,entry_fee_1e7,entry_fills,"
          "exit_requested,exit_arrival_ns,exit_event_ns,exit_received_ns,exit_price_cents,"
          "exit_shares,exit_cash_cents,exit_impact_cents,exit_fee_1e7,exit_ack_ns,"
          "exit_terminal_ack_ns,exit_reason,exit_fills,pending,status")


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "repeated field")
    return dict(pairs)


def universe(day, path, pin):
    require(day in PRIOR, "engineering day")
    require(path.name == day+".json" and not path.is_symlink() and path.stat().st_size <= 256*1024,
            "roster partition")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == pin, "roster digest")
    u = json.loads(data, object_pairs_hook=unique)
    require(set(u) == {"date", "prior_date", "source_sha256", "scope", "codes"}
            and u["date"] == day and u["prior_date"] == PRIOR[day] and u["scope"] == SCOPE
            and isinstance(u["source_sha256"], str) and sim.HEX.fullmatch(u["source_sha256"]),
            "prior session identity")
    codes = u["codes"]
    require(type(codes) is list and 4 <= len(codes) <= 8192 and
            all(type(c) is str and re.fullmatch(r"(?:00[0-3]|30[0-2]|60[0135]|688)[0-9]{3}", c)
                for c in codes) and codes == sorted(set(codes)) and
            {c[:2] for c in codes} == {"00", "30", "60", "68"}, "board coverage")
    request = (f"{PRIOR[day]} {len(codes)}\n"+"\n".join(codes)+"\n").encode("ascii")
    return codes, request


def identity(day):
    return dict(experiment=NAME, probe_experiment=sim.NAME, roster_scope=SCOPE, prior_date=PRIOR[day], preopen_verified=False,
                roster_assumption="previous_session_known", exit_experiment=NAME,
                exit_status="assumed_1120_anchor_only", exit_decision_ns=EXIT,
                prior_driver=digest(Path(__file__)))


def check_prints(text, side, shares, cash, fee):
    qty = money = cost = 0
    parts = text.split("|")
    require(parts[-1] == "" and len(parts) <= 11, "fills")
    previous = None
    for part in parts[:-1]:
        n, price, f = map(int, part.split(":"))
        require(n > 0 and price > 0 and f == n*price*(9 if side == "buy" else 59), "fill fee")
        if previous is not None:
            require(price > previous if side == "buy" else price < previous, "price order")
        qty += n
        money += n*price
        cost += f
        previous = price
    require((qty,money,cost) == (shares,cash,fee), "fill conservation")


def check_exit(row, day, code, side, entry):
    reverse = "sell" if side == "buy" else "buy"
    require(row[:8] == [NAME, "true", "false", day, "XSHG" if code.startswith("6") else "XSHE",
                        code, str(D), side] and row[8:10] == [str(EXIT), reverse] and
            entry[1:8] == row[1:8], "anchor identity")
    n, ack, fee = map(int, row[10:13])
    require((n, ack, fee) == tuple(int(entry[i]) for i in (13,17,16)), "entry binding")
    check_prints(row[13], side, n, int(entry[14]), fee)
    qty, arrival, e, r, price, done, cash, impact, charge, confirm, terminal = map(int,row[14:25])
    reason, prints, pending, status = row[25:]
    lot = 200 if code.startswith("688") else 100
    if not n or not ack or max(ack, int(entry[18])) > EXIT or n < lot:
        expected = ("no_entry" if not n else "ack_pending" if not ack or
                    max(ack, int(entry[18])) > EXIT else "odd_lot")
        require(reason == expected and not any(map(int, row[14:25])), "ineligible exit")
    else:
        require(qty == n == lot and arrival == EXIT+3*sim.SEC, "exit schedule")
        if r:
            require(EXIT < e < r and arrival <= r <= EXIT+6*sim.SEC
                    and terminal == r+50_000_000, "exit clock")
        else:
            require(not e and not done and terminal == EXIT+6*sim.SEC+50_000_000, "expiry")
        if done:
            require(0 < done <= n and price > 0 and r and confirm == r+50_000_000
                    and impact >= 0 and cash == price*done+(impact if reverse == "buy" else -impact)
                    and reason == ("filled" if done == n else "partial"), "exit fill")
        else:
            require(not confirm and not impact and reason in
                    ("no_quote","same_r","no_fresh_book","depth_exhausted"), "empty exit")
    check_prints(prints, reverse, done, cash, charge)
    require(int(pending) == n-done and status ==
            ("not_opened" if not n else "pending" if n != done else "closed"), "position")
    return reason


def receive(stream, root, ident, codes):
    with gzip.open(root/"probes.csv.gz","rt",encoding="ascii",newline="") as f:
        rows = (r for r in csv.reader(f) if r[6] == str(D))

        def check(row, kind, day, code, d, side):
            return check_exit(row, day, code, side, next(rows))
        sim.table(stream,root,"exit1120",ident,codes,grid=(D,),fields=FIELDS,check=check)
        require(next(rows,None) is None, "anchor coverage")


def quality(root, ident, report, codes):
    clocks = report["clock_by_board"]
    require(set(clocks) == {"00","30","60","68"} and sum(c["rows"] for c in clocks.values())
            == report["rows"], "source coverage")
    sizes = Counter(c[:2] for c in codes)
    for board, c in clocks.items():
        require(c["stocks"] == sizes[board] and 0 <= c["empty"] <= c["stocks"]
                and c["rows"] == sum(c[k] for k in ("missing_r","zero_r","outside","nonpositive","causal"))
                and 0 <= c["two_sided"] <= c["books"] <= c["causal"], "clock totals")
    counts = defaultdict(Counter)
    with gzip.open(root/"probes.csv.gz", "rt", encoding="ascii", newline="") as f, \
            gzip.open(root/"exit1120.csv.gz", "rt", encoding="ascii", newline="") as g:
        entries, exits = csv.reader(f), csv.reader(g)
        require(next(entries) == (sim.KEY+","+sim.FIELDS["probes"]).split(",") and
                next(exits) == (sim.KEY+","+FIELDS).split(","), "headers")
        for code in codes:
            for d in sim.GRID:
                for side in ("buy","sell"):
                    entry = next(entries)
                    reason = sim.validate(entry, "probes", ident["day"], code, d, side)
                    bucket = code[:2]+"/"+side+("/anchor" if d==D else "/grid")
                    b = counts[bucket]
                    b["probes"] += 1
                    b["entry_"+reason] += 1
                    b["entry_requested"] += int(entry[8])
                    b["entry_shares"] += int(entry[13])
                    b["entry_fee_1e7"] += int(entry[16])
                    b["entry_impact_cents"] += int(entry[15])
                    if d!=D:
                        continue
                    row = next(exits)
                    why = check_exit(row, ident["day"], code, side, entry)
                    b["exit_"+why] += 1
                    b["exit_requested"] += int(row[14])
                    b["exit_shares"] += int(row[19])
                    b["exit_fee_1e7"] += int(row[22])
                    b["exit_impact_cents"] += int(row[21])
                    b["pending_shares"] += int(row[27])
                    b["pending_"+why+"_shares"] += int(row[27])
                    b["status_"+row[28]] += 1
        require(next(entries,None) is None and next(exits,None) is None, "extra row")
    for k, b in counts.items():
        if k.endswith("/anchor"):
            require(b["entry_shares"] == b["exit_shares"]+b["pending_shares"] and
                    b["probes"] == sum(b["status_"+s] for s in ("closed","not_opened","pending")),
                    "exit totals")
    return dict(clock_by_board=clocks, by_board_side_group=dict(counts),
                signals=json.loads((root/"signals.json").read_bytes())["reasons"])


def run(day, roster, pin, binary, out, synthetic=False):
    codes, request = universe(day, roster, pin)
    return sim._execute(day, pin, binary, out, synthetic, codes, request, sys.modules[__name__])


def stats(day, roster, pin, out, expected, synthetic=False):
    codes, _ = universe(day, roster, pin)
    mode = "synthetic" if synthetic else "snapshot"
    root = out/SCOPE/NAME/mode/day
    marker = root/"summary.json"
    require(not marker.is_symlink() and digest(marker)==expected, "summary pin")
    doc = json.loads(marker.read_bytes())
    i = doc["identity"]
    require(i["experiment"] == NAME and i["roster_scope"] == SCOPE and i["day"] == day
            and i["mode"] == mode and i["roster_sha256"] == pin and i["prior_date"] == PRIOR[day]
            and i["research_only"] is True and i["trading_eligible"] is False
            and i["preopen_verified"] is False and i["stocks"] == len(codes), "identity")
    require(sim.recover(root,i) == doc and quality(root,i,doc["source"],codes) == doc["quality"]
            and digest(marker)==expected, "anonymous readback")
    return dict(experiment=NAME, day=day, mode=mode, research_only=True, trading_eligible=False,
                prior_date=PRIOR[day], summary_sha256=expected, quality=doc["quality"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--day", required=True, choices=tuple(PRIOR))
    p.add_argument("--roster", required=True, type=Path)
    p.add_argument("--roster-sha256", required=True)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--synthetic", action="store_true")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--binary", type=Path)
    group.add_argument("--stats-summary-sha256")
    a = p.parse_args()
    if a.binary:
        run(a.day,a.roster,a.roster_sha256,a.binary,a.out,a.synthetic)
        root = a.out/SCOPE/NAME/("synthetic" if a.synthetic else "snapshot")/a.day
        print(json.dumps(dict(day=a.day, summary_sha256=digest(root/"summary.json"))))
    else:
        print(json.dumps(stats(a.day,a.roster,a.roster_sha256,a.out,a.stats_summary_sha256,a.synthetic)))
