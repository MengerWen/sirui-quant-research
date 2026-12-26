"""One private narrow page per signed, representable relay window."""
import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

from . import relay_evidence as ev
from .close_audit import sweep
from .seal import digest, fingerprint, require

PF = "df485763f96496acdaa381c9ad8194aa2e3d09edc8a19ae14f932b669ea430ac"
ROOT, S = ev.OUT, ev.S
BINARY = ROOT/"relay_page"
COLUMNS = ["source_event_time", "source_receive_time", "source_time_basis"] + [
    f"{s}_{k}_{n}" for s in ("ask", "bid") for k in ("price", "qty") for n in range(1, 11)
]


def invoke(binary, code, d, mode, payload=b""):
    require(ev.gate_reason(d) == "whole_second", "unaligned clock")
    proc = subprocess.run([binary, code, str(d), mode], input=payload, capture_output=True)
    require(proc.returncode == 0, "native stop")
    return proc.stdout


def render(binary, code, d):
    raw = invoke(binary, code, d, "plan")
    projection, table, bounds = raw.decode("ascii").splitlines()
    require(projection.split(maxsplit=1)[1].split(", ") == COLUMNS and
            table.split()[-1] == "snapshot" and bounds.count(ev.DAY) == 3 and
            bounds.count("'"+code+"'") == 2 and bounds.count("source_event_time") == 2,
            "gateway projection")
    for t in (d//S, d//S+6):
        require(f"{ev.DAY} {t//3600:02}:{t//60%60:02}:{t%60:02}" in bounds, "clock range")
    return raw


def synthetic(binary):
    d = 48000*S

    def row(e, r, q=100, basis="OFFICIAL_MDDATE_MDTIME"):
        stamp = ev.DAY+" 13:20:"
        levels = [v for s in (1, -1) for v in (
            [f"{10+s*(i+1)/100:.2f}" for i in range(10)] + [str(q)]*10)]
        return ("\t".join([stamp+e, stamp+r, basis]+levels)+"\n").encode()

    for code in ("000001", "600000"):
        render(binary, code, d)

        def check(raw):
            return json.loads(invoke(binary, code, d, "offline", raw))

        first, last = row("03", "03.123"), row("05.999", "06")
        assert check(last)["r"] == d+6*S
        assert check(row("05", "06.001"))["reason"] == "no_frame"
        assert check(first+first+last)["reason"] == "same_r"
        assert check(first+row("03", "03.123", 200)+last)["reason"] == "same_r"
        assert check(row("02", "03", basis="unknown")+first)["reason"] == "basis"
        assert check(row("03", "03")+last)["r"] == d+6*S
        assert check(row("02", "03", 0)+last)["reason"] == "invalid_depth"
        assert check(row("02","03")+row("01","02.999"))["e"] == d+2*S
        page = check(last+first)
        assert page["r"] == d+3123000000
        before = match(page, "buy", 1002, 100)
        after = match(page, "buy", 1002, 300)
        assert before["filled"] == 100 and after["filled"] == 200
        assert after["gross_fen"] == 200300 and after["fee_1e7"] == 1802700
        assert match(page, "sell", 999, 200)["fee_1e7"] == 99900*59
    return True


def eligible(o, t):
    i = o["idea"]
    require(i["side"] in ("buy", "sell") and i["exchange"] in ("XSHE", "XSHG")
            and i["code"].isdigit() and len(i["code"]) == 6
            and (i["code"].startswith("6") == (i["exchange"] == "XSHG")), "venue")
    if ev.gate_reason(i["ns"]) == "whole_second":
        yield "entry", i["ns"]
    if (t["tag"] == "60m" and t["planned"] == i["exit_ns"] == i["ns"]+3600*S
            and ev.gate_reason(i["exit_ns"]) == "whole_second"):
        yield "scheduled", i["exit_ns"]


def prepare():
    pf = ev.checked(ROOT/"preflight.json", PF)
    require(pf["probe"] == digest(Path(ev.__file__)) and pf["day"] == ev.DAY, "frozen program")
    f = ev.checked(ROOT/"frozen.json", pf["frozen"])
    trace = ev.checked(ROOT/"trace.json", pf["trace"])
    rc, _, day, ref = ev.original()
    require(pf["configs"] == ev.verify_source(rc.source) and
            f["comparison"] == ref["board_T"]["tests"]["quote_round"] and
            f["first"] == ref["first"] and pf["audit"] == ev.classify(f, trace), "origin")
    doc = rc.morning.valuation.load_reference(rc.morning.ROOT, date.fromisoformat(ev.DAY),
                                              day["reference"])
    refs = rc.morning.feed.by_code(doc["rows"])
    plans = {}
    for j, o in enumerate(f["orders"]):
        c = o["idea"]["code"]
        require(refs[c]["limit_up_fen"] == o["up"] and
                0 < refs[c]["limit_down_fen"] <= o["limit"] <= o["up"], "band")
        for leg, d in eligible(o, trace[c]):
            raw = render(BINARY, c, d)
            plans[j, leg] = (c, d, raw)
    require(len(plans) == 16 and len({(c, d) for c, d, _ in plans.values()}) == len(plans)
            and len(plans)*4194304 <= 64*1024**2 and len(plans)*50000 <= 1000000, "page budget")
    gate = dict(frozen=pf["frozen"], trace=pf["trace"], reference=day["reference"],
                preflight=PF, binary=digest(BINARY), probe=digest(Path(__file__)),
                sweep=digest(Path(__file__).with_name("close_audit.py")),
                plans=fingerprint([[j, leg, sha256(raw).hexdigest()]
                                   for (j, leg), (_, _, raw) in plans.items()]),
                entry=sum(leg=="entry" for _, leg in plans), scheduled=sum(leg=="scheduled"
                          for _, leg in plans), columns=COLUMNS, queries=0)
    return gate, f["orders"], refs, plans


def once(path, get):
    # A crash between dispatch and publication must not silently retry.
    marker = path.with_suffix(".started")
    with marker.open("xb") as m:
        m.write(b"single attempt\n")
        m.flush()
        os.fsync(m.fileno())
    payload = get()
    with path.open("xb") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    return payload


def page(path, c, d, rendered, pin):
    if pin:
        raw = path.read_bytes()
        require(sha256(raw).hexdigest() == pin, "page pin")
    else:
        raw = once(path, lambda: invoke(BINARY, c, d, "page", rendered))
    header, payload = raw.split(b"\n", 1)
    m = json.loads(header)
    require(m["queries"] == 1 and m["bytes"] == len(payload) < 4194304 and
            m["rows"] == payload.count(b"\n") <= 50000, "incomplete page")
    result = json.loads(invoke(BINARY, c, d, "offline", payload))
    require(result["rows"] == m["rows"], "row count")
    result.update(bytes=m["bytes"], sha=sha256(raw).hexdigest(), plan=sha256(rendered).hexdigest())
    if result["reason"] == "ok":
        require(d < result["e"] < result["r"] <= d+6*S and d+3*S <= result["r"], "clock")
    return result


def match(book, side, limit, shares):
    if book is None or book["reason"] != "ok":
        return dict(reason=book["reason"] if book else "unaligned", filled=None)
    levels = book["ask" if side == "buy" else "bid"]
    fills = sweep({}, "one", levels, side, limit, shares)
    filled = sum(n for _, n in fills)
    gross = sum(p*n for p, n in fills)
    reason = ("full" if filled == shares else "partial" if filled else
              "no_quote" if not levels[0][0] else "outside_limit")
    return dict(filled=filled, gross_fen=gross, fee_1e7=gross*(9 if side == "buy" else 59),
                reason=reason, ack=book["r"]+50000000, levels=len(fills))


def scenario(o, books, lo, lot, arm):
    qty = o["quantities"][arm]
    i = o["idea"]
    stats = Counter(requested=qty, funding_fen=o["funding_fen"][arm])
    if not qty:
        return stats
    sell = i["side"] == "sell"
    stats["orders"] += 1
    stats["sell_requested" if sell else "buy_requested"] += qty
    entry = match(books.get("entry"), i["side"], o["limit"], qty)
    stats["entry_"+entry["reason"]+"_orders"] += 1
    n = entry["filled"]
    if n is None:
        stats["entry_unknown"] += qty
        return stats
    stats.update(opened=n, unfilled=qty-n, entry_gross_fen=entry["gross_fen"],
                 entry_fee_1e7=entry["fee_1e7"], entry_levels=entry["levels"])
    stats["sell_opened" if sell else "buy_opened"] += n
    if sell:
        stats["repurchase_reserve_1e7"] += n*o["up"]*100009
        stats["repurchase_reserve_fen_ceil"] += n*o["up"]+(n*o["up"]*9+99999)//100000
    if not n:
        return stats
    if "scheduled" not in books or entry["ack"] > i["exit_ns"]:
        stats["exit_unknown"] += n
        return stats
    # The source states IOC but supplies no independent exit price limit.
    # Report a separate visible-depth test bounded by the signed daily band.
    m = lot(n)
    require(0 <= m <= n, "close lot")
    stats["lot_residual"] += n-m
    stats["open_remaining_known"] += n-m
    if not m:
        return stats
    side = "buy" if sell else "sell"
    out = match(books["scheduled"], side, o["up"] if sell else lo, m)
    stats["exit_"+out["reason"]+"_orders"] += 1
    if out["filled"] is None:
        stats["exit_unknown"] += m
    else:
        stats.update(conditional_closed=out["filled"], open_remaining_known=m-out["filled"],
                     exit_gross_fen=out["gross_fen"], exit_fee_1e7=out["fee_1e7"],
                     exit_levels=out["levels"])
    return stats


def evaluate(orders, refs, pages):
    from research.t0_index_alpha import capacity as cap
    arms = [Counter(), Counter()]
    for j, o in enumerate(orders):
        i = o["idea"]
        stock = cap._exchange_stock((i["exchange"], i["code"]), date.fromisoformat(ev.DAY))
        books = {leg: p for (k, leg), p in pages.items() if k == j}
        for k, arm in enumerate(arms):
            arm.update(scenario(o, books, refs[i["code"]]["limit_down_fen"],
                                lambda n: cap._lot(stock, n), k))
    for a in arms:
        require(a["requested"] == a["opened"]+a["entry_unknown"]+a["unfilled"] and
                a["opened"] == a["conditional_closed"]+a["open_remaining_known"]+a["exit_unknown"],
                "conservation")
    diff = arms[1].copy()
    diff.subtract(arms[0])
    return dict(without=arms[0], with_receipts=arms[1], delta=diff)


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("mode", choices=("synthetic", "ready", "collect", "verify"))
    cli.add_argument("--gate")
    cli.add_argument("--receipt")
    args = cli.parse_args()
    if args.mode == "synthetic":
        require(__debug__ and synthetic(Path(os.environ["TMPDIR"])/"relay_page"), "fixture")
        return
    require(Path(os.environ["TMPDIR"]) == ROOT == ROOT.resolve() and
            "guard-t0ia-exec-w21-" in Path("/proc/self/cgroup").read_text(), "guard")
    gate, orders, refs, plans = prepare()
    if args.mode == "ready":
        print(ev.publish(ROOT/"ready.json", gate))
        return
    require(args.gate and ev.checked(ROOT/"ready.json", args.gate) == gate, "plan binding")
    check = args.mode == "verify"
    if check:
        require(args.receipt, "receipt")
        old = ev.checked(ROOT/"summary.json", args.receipt)
        pins = ev.checked(ROOT/"page_pins.json", old["pages_sha256"])
    else:
        require(not args.receipt, "mode")
        (ROOT/"pages").mkdir(mode=0o700)
    pages = {}
    audit = {"entry": Counter(), "scheduled": Counter()}
    venue = Counter()
    for idx, (key, spec) in enumerate(plans.items()):
        pin = pins[idx] if check else None
        require(not check or pin, "offline only")
        p = pages[key] = page(ROOT/"pages"/f"{idx}.raw", *spec, pin)
        s = audit[key[1]]
        venue[orders[key[0]]["idea"]["exchange"]+"_"+key[1]+"_"+p["reason"]] += 1
        s.update(pages=1, rows=p["rows"], bytes=p["bytes"], late=p["late"],
                 missing_r=p["missing_r"], reverse=p["reverse"], unofficial=p["unofficial"])
        s["reason_"+p["reason"]] += 1
        if p["reason"] == "ok":
            a = spec[1]+3*S
            s["event_"+("after" if p["e"] > a else "at" if p["e"] == a else "before")] += 1
            s["receipt_last_boundary"] += int(p["r"] == a+3*S)
    if not check:
        ev.publish(ROOT/"page_pins.json", [p["sha"] for p in pages.values()])
    result = dict(gate=args.gate, pages_sha256=digest(ROOT/"page_pins.json"), audit=audit, venue=venue,
                  scenarios=evaluate(orders, refs, pages), date=ev.DAY, research_only=True,
                  trading_eligible=False, true_proceeds=None, original_close_limit=None,
                  historical_ready=None, formal_days=0)
    if check:
        require(result == old, "offline mismatch")
    else:
        ev.publish(ROOT/"summary.json", result)
    print(fingerprint(result))


if __name__ == "__main__":
    main()
