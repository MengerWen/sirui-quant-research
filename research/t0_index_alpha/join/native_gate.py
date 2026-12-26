"""Two synthetic sessions using only ledger-admitted single legs and native active depth."""

import argparse
import hashlib
import json
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.ledger import account, events, run

from . import Quote, Session, active, paired
from . import __main__ as sim

D0, D1 = sim.DAYS[:2]
SEED = replace(sim.SEED, buy_fee=0.00009, sell_fee=0.00059)
LIMIT = {"buy": 1001, "sell": 999}
BUDGET_FEN = 4_200_000
SOURCE = run.digest("synthetic active ten-level books")


def request(group):
    # Constant notional at the prior limit. Capacity and the live ledger
    # determine the actual request sent to the execution service.
    return [
        (s, cap._lot((s.exchange, s.code), BUDGET_FEN // LIMIT[s.side])) for s in group
    ]


def book(key, ns, *, ask=1000, bid=999, first=200, second=300):
    t = ns + events.LAG
    amounts = (first, second) + 8 * (100,)
    asks = tuple((ask + j, n) for j, n in enumerate(amounts))
    bids = tuple((bid - j, n) for j, n in enumerate(amounts))
    return active.Book(*key, t - 1, t, True, asks, bids, sum(amounts), sum(amounts))


def feed(day, exchange, code):
    key = (day, exchange, code)
    if day == D0:
        if code == sim.A:
            yield book(key, sim.OPEN)
            yield book(key, sim.EXIT, ask=1001, bid=1000, first=300, second=400)
        elif code == sim.B:
            yield book(key, sim.OPEN, ask=1001, bid=1000)
            yield book(key, sim.EXIT, first=100, second=200)
        elif code == sim.C:
            yield book(key, sim.OPEN)
        elif code == sim.D:
            yield book(key, sim.OPEN, ask=1002)
    elif day == D1:
        if code in (sim.A, sim.B):
            yield book(key, sim.OPEN, first=100, second=100)
        elif code == sim.C:
            yield book(key, sim.OPEN, ask=1001, bid=1000)


def session(engine, day, items, loader=feed):
    factory = engine.day(day, loader)
    d = date.fromisoformat(day)
    release_time = (d, sim.OPEN - sim.S)
    names = tuple(s for s in sim.STOCKS if s[1] != sim.E)
    release = cap.Release(
        "CSI2000",
        release_time,
        release_time,
        release_time,
        d,
        SOURCE,
        names,
        tuple((s, cap.PPB // len(names)) for s in names),
    )
    quotes = {
        ns: {
            stock: Quote(
                1000, ns - 2, ns - 1, True, SOURCE, LIMIT["buy"], LIMIT["sell"]
            )
            for stock in sim.STOCKS
        }
        for ns in (sim.OPEN, sim.EXIT)
    }
    market = account.Day(
        day, dict.fromkeys(SEED.shares, 11), dict.fromkeys(SEED.shares, 9), SEED.marks
    )
    return Session(
        market,
        items,
        quotes,
        (release,),
        factory,
        (sim.EXIT if day == D0 else sim.OPEN,),
    )


def manifest():
    """Record the checked out bytes as well as newline-independent source identities."""
    repo = active.REPO
    base = active.HERE.parent
    files = {
        active.HERE / "active.cpp",
        repo / "scripts/verify_guard_efficiency.py",
        repo / "scripts/result_transfer_contract.py",
        *(active.HERE / "extension").glob("*.py"),
        repo / "requirements/server-py314.lock",
    }
    for mod in ("join", "ledger", "capacity", "factor", "model", "exec"):
        files.update((base / mod).glob("*.py"))
    for folder in (base / "exec", repo / "lv2_snapshot_workspace/native/t0_stage0"):
        files.update(folder.glob("*.hpp"))
    for mod in (
        "t0_eval_fixture",
        "t0_relay_ledger",
        "t0_wave4_joint_oof",
        "t0_wave3_joint_oof",
        "t0_wave3_synth",
        "t0_wave2",
        "t0_wave1_xshg",
        "t0_track_b",
        "t0_modular",
    ):
        files.update((repo / "research" / mod).glob("*.py"))
    folder = repo / "因子/algobench/src/algobench"
    files.update(folder.glob("*.py"))
    for child in ("formal", "ml"):
        files.update((folder / child).glob("*.py"))
    for parent in (repo / "research", base, repo / "scripts"):
        if (parent / "__init__.py").is_file():
            files.add(parent / "__init__.py")
    for fun in (
        events.legal_close_quantity,
        account.relay.infer_board,
        account.validate_iso_date,
    ):
        if Path(fun.__code__.co_filename).resolve() not in files:
            raise ValueError("unbound ledger implementation")
    raw, canonical = {}, {}
    for p in sorted(files):
        if p.is_symlink() or not p.resolve().is_relative_to(repo):
            raise ValueError("indirect source")
        key = p.relative_to(repo).as_posix()
        data = p.read_bytes()
        raw[key] = hashlib.sha256(data).hexdigest()
        canonical[key] = hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()
    return {
        "files": raw,
        "canonical": canonical,
        "canonical_sha256": run.digest(canonical),
        "flags": list(active.FLAGS),
    }


def revision():
    return run.digest(manifest())


def check(account):
    for row in account["orders"]:
        if row["reject"]:
            if row["gross"] or row["fee"] or row["confirmed_qty"]:
                raise ArithmeticError("rejected order filled")
            continue
        t = row["report"]
        prints = t["fills"]
        rate = 9 if row["side"] == "buy" else 59
        gross = sum(f["qty"] * f["cents"] for f in prints)
        if (
            t["order_id"] != row["order_id"]
            or t["qty"] != row["confirmed_qty"]
            or row["release_ns"] != t["terminal_ack_ns"]
            or sum(f["qty"] for f in prints) != row["confirmed_qty"]
            or t["arrival_ns"] != row["decision_ns"] + events.LAG
            or sum(f["qty"] for f in prints) + row["cancelled"] != row["qty"]
            or gross * rate != row["fee_1e7"]
            or abs(row["gross"] - gross / 100) > 1e-7
            or row["fee"] != row["fee_1e7"] / 10_000_000
            or any(
                not (
                    row["decision_ns"] < f["event_ns"] < f["received_ns"]
                    and t["arrival_ns"]
                    <= f["received_ns"]
                    <= t["arrival_ns"] + events.LAG
                    and f["ack_ns"] == f["received_ns"] + 50_000_000
                    and (f["cents"] / 100 - row["limit"]) * (1 if rate == 9 else -1)
                    <= 0
                )
                for f in prints
            )
        ):
            raise ArithmeticError("native settlement bridge")


def probe(root, engine):
    root = Path(root)
    data = sim.signals()
    rev = run.digest([revision(), engine.binary_sha256])
    hashes = {
        d: run.digest([SOURCE, rev, [asdict(s) for s in data[d]]]) for d in (D0, D1)
    }

    def execute(loader):
        return paired(
            SEED,
            [D0, D1],
            loader,
            request,
            root=root,
            revision=rev,
            source_hashes=hashes,
            attempt={
                "feature": "synthetic",
                "label": "absolute_bp",
                "execution": "native_active",
                "attempt_id": "join.w5.engineering",
            },
        )

    start, loads = engine.requests, engine.loads
    replayed = set()

    def load(d):
        replayed.add(d)
        return session(engine, d, data[d])

    daily = execute(load)
    count = engine.requests - start
    if execute(lambda _: None) != daily or engine.requests - start != count:
        raise ValueError("native restart")
    days = []
    checkpoints = []
    for d in (D0, D1):
        doc = json.loads((root / (d + ".json")).read_bytes())
        if doc["sha256"] != run.digest(doc["body"]):
            raise ValueError("checkpoint")
        checkpoints.append(doc["sha256"])
        accounts = doc["body"]["accounts"]
        for acc in accounts.values():
            check(acc)
        days.append(accounts)
    first, last = (day["T"] for day in days)
    same = [
        r
        for r in first["orders"]
        if r["decision_ns"] == sim.EXIT and r["code"] == sim.A
    ]
    if (
        [(r["kind"], r["side"], r["confirmed_qty"]) for r in same]
        != [("close", "sell", 500), ("open", "sell", 200)]
        or sum(r["confirmed_qty"] for r in last["orders"] if r["kind"] == "repair")
        != 900
        or last["state"]["legs"]
        or last["state"]["shares"] != SEED.shares
    ):
        raise ValueError("shared depth or repair")
    sent = sum(
        not row["reject"] for d in days for a in d.values() for row in a["orders"]
    )
    if count != sum(
        not row["reject"]
        for d, day in zip((D0, D1), days, strict=True)
        if d in replayed
        for a in day.values()
        for row in a["orders"]
    ):
        raise ValueError("native dispatch count")
    receipt = {
        "synthetic": True,
        "revision": rev,
        "stage": "partial-kernel",
        "reentry": True,
        "binary_sha256": engine.binary_sha256,
        "flags": active.FLAGS,
        "admitted": sent,
        "new_native_calls": count,
        "new_tape_loads": engine.loads - loads,
        "checkpoints": checkpoints,
        "shared_depth": [r["confirmed_qty"] for r in same],
        "replayed": sorted(replayed),
        "t_account": [
            {
                "orders": len(t["orders"]),
                "fees": t["metrics"]["stock_fees"],
                "free": t["metrics"]["free"],
                "reserve": t["metrics"]["reserve"],
                "cancelled": sum(o["cancelled"] for o in t["orders"]),
                "reasons": [o["reason"] for o in t["orders"]],
                "rejected": [i["reject"] for i in t["intents"] if i["reject"]],
            }
            for t in (first, last)
        ],
        "repairs": {r["code"]: r["confirmed_qty"] for r in last["orders"]},
        "max_error": max(a["metrics"]["max_error"] for d in days for a in d.values()),
    }
    run.publish(root / "receipt.json", receipt)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    with active.worker() as engine:
        print(json.dumps(probe(parser.parse_args().root, engine)))
