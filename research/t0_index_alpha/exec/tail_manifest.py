"""Consume only signed W19 pilot rows. Recompute page unions from frozen indices."""

import ast
import os
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

from .phase_run import commit
from .relay_evidence import checked
from .seal import digest, fingerprint
from .tail_book import HORIZONS, ceiling, quantity
from .tail_gateway import (
    BIN,
    DAYS,
    FACTOR,
    HERE,
    OUT,
    PINS,
    PLAN,
    PROTOCOL,
    SIGNATURE,
    S,
    invoke,
    require,
    sha,
)

PARENT = (
    "74a35a903fc9bef8c88e74a3953d4ec2db723d52b029119839e3cbcb4c8c6ff7",
    "f91156add1b0bb7a357fba9cba9983db45a7256c29fdcacdb33ea18f87d8988f",
    "84ddea08d016ef01e02b4b56ed1ea166620ebde25ac80619f0299545ad104108",
    "7f7aeef9c9e0b228e86b5d004efa9b4d912e587d728747326abf22c1f78ec57c",
)
ROOT = Path("/tmp/wenjie-t0ia-factor-w19/outputs/join")


def planner(path):
    raw = path.read_bytes()
    require(sha(raw) == PLAN, "factor revision")
    tree = ast.parse(raw)
    tree.body = [
        x
        for x in tree.body
        if isinstance(x, ast.FunctionDef) and x.name in ("phase", "pages")
    ]
    env = {
        "S": S,
        "SESSIONS": ((34200 * S, 41400 * S), (46800 * S, 53820 * S)),
        "MAX_BYTES": 4194303,
        "MAX_ROWS": 50000,
        "defaultdict": defaultdict,
        "check": require,
        "H": (3, 4),
        "prev": SimpleNamespace(H=dict(enumerate(HORIZONS, 3))),
    }
    exec(compile(tree, str(path), "exec"), env)  # noqa: S102 - pinned phase and pages only
    return env["pages"]


def pilot(day, z, plan, *, primary=False):
    require(
        z["day"] == day
        and z["eligible"] is False
        and z["queries"] == z["existing_verified_pages"] == 0,
        "day",
    )
    orders = z["orders"]
    refs = z["plans"]["primary" if primary else "pilot"]
    first = {}
    for i, o in enumerate(orders):
        p = o["pre"]
        if p["side"] == "sell" and o["arms"][0][0]:
            first.setdefault((p["market"], p["board"], p["ns"] < 46800 * S), i)
    indices = (
        [i for i, x in enumerate(orders) if x["arms"][0][0]]
        if primary
        else sorted(first.values())
    )
    pages, budget = plan(day, orders, indices)
    require(
        refs == {"pages": pages, "budget": budget}
        and len(pages) == budget[5] == budget[4]
        and budget[12] == 0,
        "page union",
    )
    frozen = []
    for i in indices:
        o = orders[i]
        p = o["pre"]
        q, used, cover, fee, gross, _ = o["arms"][0]
        sell, upper = o["open_limit_fen"], p["upper"]
        require(
            o["open_side"] == "sell"
            and o["exit_side"] == "buy"
            and o["exit_limit_fen"] is None
            and o["feature_ready_ns"]
            is o["confirmed_inventory"]
            is o["receipt_ns"]
            is None
            and 0 < sell == p["bid"] < p["ask"] <= upper
            and 0 < q <= p["q"]
            and q == quantity(p["code"], q)
            and used == cover == ceiling(q * upper * 100009)
            and gross == sell * q
            and fee == ceiling(gross * 59)
            and all(p["ns"] < d for d in o["ends"]),
            "frozen sell",
        )
        frozen.append(
            {
                "idx": i,
                "identity": p["id"],
                "code": p["code"],
                "market": p["market"],
                "board": p["code"][:2],
                "ns": p["ns"],
                "available": p["available"],
                "qty": q,
                "up": upper,
                "cover": cover,
                "sell": sell,
                "ends": dict(zip(HORIZONS, o["ends"], strict=True)),
                "exit_limit": None,
                "feature_ready": None,
                "confirmed_inventory": None,
            }
        )
    require(
        sum(o["cover"] for o in frozen) <= 300000000
        and len({o["identity"] for o in frozen}) == len(frozen),
        "budget",
    )
    return frozen, pages


def signed(day):
    path = ROOT / (day + ".json")
    require(path.resolve() == path, "identity")
    doc = checked(path, PINS[day])
    require(
        doc["sha256"] == fingerprint(doc["body"])
        and doc["body"]["pins"]
        == {"day": day, "protocol": PROTOCOL, "parent": PARENT[DAYS.index(day)]},
        "signature",
    )
    return doc["body"]["result"]


def config():
    path = Path(f"/tmp/sirui-doris-sql-{os.getuid()}.json")
    cfg = checked(path, digest(path))
    require(
        cfg["uid"] == os.getuid()
        and cfg["schema"] == "sirui-account-sql-v1"
        and cfg["limit"] in (1, 2),
        "account",
    )
    return cfg["limit"]


def register(rev, verify):
    src = OUT / "tail_plan.py"
    plan = planner(src)
    files = (
        "tail_gateway.py",
        "tail_manifest.py",
        "tail_book.py",
        "tail_run.py",
        "tail.sh",
        "test_tail.py",
        "TAIL.md",
        "relay_page.cpp",
        "replay.hpp",
        "relay_probe.py",
        "relay_evidence.py",
        "close_audit.py",
        "seal.py",
        "phase_run.py",
    )
    native = HERE.parents[2] / "lv2_snapshot_workspace/native"
    bundle = {
        "revision": rev,
        "signature": SIGNATURE,
        "factor": FACTOR,
        "source": PLAN,
        "protocol": PROTOCOL,
        "pins": PINS,
        "parents": PARENT,
        "sample": "ac84cb0aeead931d80488866ea06f97626914390db96377044c7ee5a0939a44a",
        "scripts": {f: digest(HERE / f) for f in files},
        "binary": digest(BIN),
        "native": {
            f: digest(native / f)
            for f in (
                "doris_research_page.cpp",
                "doris_select.cpp",
                "code_page_groups.cpp",
                "t0_stage0/physics.hpp",
            )
        },
        "days": {},
        "limits": [74, 50000, 4194303, 3700000, 310378422],
        "ns": "Asia/Shanghai",
        "latency_ms": 3000,
        "end_ms": 6000,
        "ack_ms": 50,
        "pre_s": 6,
        "phase_s": 3,
        "earlier": [0, 1, 2],
        "fees_ppm": [90, 590],
        "reserve_fen": 300000000,
        "sql_limit": config(),
        "query_workers": 1,
        "queries": 0,
        "downstream": ["join", "ledger"],
    }
    lock = commit(OUT / "registration.json", bundle, verify)
    stats = Counter()
    days = {}
    for day in DAYS:
        orders, pages = pilot(day, signed(day), plan)
        stats["orders"] += len(orders)
        for page in pages:
            require(page["date"] == day and len(page["decisions"]) == 1, "date")
            stats[page["market"]] += 1
            try:
                packet = invoke(BIN, page, "preflight")
            except (ValueError, subprocess.CalledProcessError):
                packet = None
            page["render"] = sha(packet) if packet else None
            stats["blocked"] += packet is None
        pin = commit(
            OUT / (day + ".orders.json"),
            {"registration": lock, "orders": orders, "pages": pages},
            verify,
        )
        days[day] = {"sha256": pin, "pages": len(pages), "orders": len(orders)}
    require(
        (stats["orders"], stats["XSHE"], stats["XSHG"]) == (25, 38, 36), "population"
    )
    return commit(
        OUT / "plan.json",
        {"registration": lock, "days": days, "counts": stats, "queries": 0},
        verify,
    )
