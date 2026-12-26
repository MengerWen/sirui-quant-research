"""One bounded primary sample. W25 pages are immutable inputs."""

import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import tail_book as book
from .phase_run import commit
from .relay_evidence import checked
from .seal import digest, fingerprint, require
from .tail_gateway import (
    BIN,
    DAYS,
    HERE,
    PINS,
    PLAN,
    PROTOCOL,
    S,
    invoke,
    sha,
)
from .tail_gateway import OUT as OLD
from .tail_manifest import config, pilot, planner, signed
from .tail_run import request, seal_day

ROOT = Path("/tmp/wenjie-t0ia-exec-w26")
OLD_SHA = "2989abbd3239f54b18563d059dc39ba483d7ba8ae6397ec2f2e2e39844161bda"
BINARY = "358a1b3457da885316abca99b7e0f9ab8164dde2cd734b0e69062a612ef08231"
SIGN = "c2b2d9a391f427789dca20b3f68b35adc288ded0d0458d836dccb98ede6268b3"
GATE = "06f53e156ad714518a7a598ffdcd2a9fa2bfdd393ad19877021d0f6763e768d4"
CAP = 128 << 20
PAGE = 4194303
MAX = 745


def identity(start, j, pin, page):
    return {"orders": start, "page": j, "plan": pin, "spec": fingerprint(page)}


def old_day(day):
    summary = checked(OLD / "summary.json", OLD_SHA)
    daily = checked(OLD / day / "daily.json", summary["hashes"][DAYS.index(day)])
    require(
        daily == summary["days"][day] and summary["plan"] == daily["plan"], "ancestor"
    )
    spec = checked(OLD / (day + ".orders.json"), daily["orders"])
    archive = checked(OLD / day / "archive.json", daily["archive"])
    require(
        archive["orders"] == daily["orders"]
        and len(spec["pages"]) == len(archive["pages"]),
        "archive",
    )
    return daily, spec, archive


def old_packet(day, j, page, old):
    daily, spec, archive = old
    require(spec["pages"][j] == page, "reuse mismatch")
    root = OLD / day / f"{j:02d}"
    require(
        root.resolve() == root and archive["pages"][j] == manifest(root), "old file"
    )
    data, t = request(
        root, page, identity(daily["orders"], j, daily["plan"], page), True
    )
    require(data is not None and t["complete"] == 1, "occupied")
    return data, {"reuse": 1, "reuse_rows": t["rows"], "reuse_size": t["size"]}


def manifest(root):
    return {k: digest(root / k) for k in ("started.json", "receipt.json", "page.raw")}


def key(page):
    return tuple(
        page[k]
        for k in ("date", "market", "code", "start_inclusive_ns", "end_exclusive_ns")
    )


def mapping(pages, previous):
    pool = {key(p): i for i, p in enumerate(previous)}
    keys = {key(p) for p in pages}
    require(
        len(keys) == len(pages) and len(pool) == len(previous) and pool.keys() <= keys,
        "reuse",
    )
    return [pool.get(key(p)) for p in pages]


def register(rev, verify):
    plan = planner(OLD / "tail_plan.py")
    reg = checked(
        OLD / "registration.json",
        checked(OLD / "plan.json", checked(OLD / "summary.json", OLD_SHA)["plan"])[
            "registration"
        ],
    )
    require(
        reg["revision"] == "18234c63abcc6a1ea798b835cfb7bc8ccb6108c1"
        and reg["binary"] == digest(BIN) == BINARY
        and reg["pins"] == PINS
        and reg["source"] == PLAN
        and reg["protocol"] == PROTOCOL,
        "version",
    )
    scripts = {
        k: digest(HERE / k)
        for k in (
            *reg["scripts"],
            "primary_run.py",
            "primary_stats.py",
            "primary.sh",
            "test_primary.py",
            "2026-12-27-primary.md",
        )
    }
    require(
        all(
            scripts[k] == v
            for k, v in reg["scripts"].items()
            if k not in ("tail_manifest.py", "tail_run.py")
        ),
        "dependency",
    )
    settings = dict(
        reg,
        revision=rev,
        scripts=scripts,
        signature=SIGN,
        ancestor=OLD_SHA,
        gate=GATE,
        limits=[MAX, 50000, PAGE, CAP],
        sql_limit=config(),
        selection="primary",
    )
    settings["days"] = list(DAYS)
    lock = commit(ROOT / "registration.json", settings, verify)
    counts = Counter()
    days = {}
    for day in DAYS:
        src = signed(day)
        orders, pages = pilot(day, src, plan, primary=True)
        old = old_day(day)
        subset = old[1]
        lookup = {o["idx"]: o for o in orders}
        require(
            all(lookup[o["idx"]] == o for o in subset["orders"])
            and len({o["code"] for o in orders}) == len(orders),
            "primary",
        )
        refs = mapping(pages, subset["pages"])
        for j, p in enumerate(pages):
            require(
                day == p["date"]
                and len(p["decisions"]) == 1
                and p["start_inclusive_ns"] == p["decisions"][0][0] - 6 * S,
                "range",
            )
            p["render"] = sha(invoke(BIN, p, "preflight"))
            if refs[j] is not None:
                old_packet(day, refs[j], p, old)
                counts["reuse"] += 1
            elif not verify:
                require(not (ROOT / day / f"{j:03d}").exists(), "occupied")
            counts[p["market"]] += 1
        counts.update(
            orders=len(orders),
            pages=len(pages),
            intents=len(src["orders"]),
            pilot=len(subset["orders"]),
        )
        start = commit(
            ROOT / (day + ".orders.json"),
            {"registration": lock, "orders": orders, "pages": pages, "refs": refs},
            verify,
        )
        days[day] = {
            "sha256": start,
            "orders": len(orders),
            "pages": len(pages),
            "reuse": len(subset["pages"]),
        }
    require(
        counts["intents"] == 273
        and counts["pilot"] == 25
        and counts["reuse"] == 74
        and counts["pages"] - 74 <= MAX,
        "scope",
    )
    return commit(
        ROOT / "plan.json",
        {"days": days, "registration": lock, "counts": counts, "queries": 0},
        verify,
    )


def budget(counts):
    require(counts["attempts"] < MAX and counts["size"] + PAGE <= CAP, "page reserve")


def guard(name, rev):
    f = ROOT / (name + ".guard.json")
    z = json.loads(f.read_bytes())
    a = z["resource_usage"]
    b = z["parent_slice"]
    require(
        z["git_revision"] == rev
        and z["lock_name"] == "heavy_task"
        and z["exit_code"] == 0
        and not z["guard_error"]
        and not z["killed_by_guard"]
        and z["cpu_quota"] == "1600%"
        and z["memory_max"] == "100G"
        and z["memory_swap_max"] == "0"
        and a["swap_peak_bytes"] == 0
        and max(a["memory_peak_bytes"], b["peak_bytes"]) <= 85 << 30
        and not b["events_delta"].get("oom", 0)
        and not b["events_delta"].get("oom_kill", 0),
        "resource",
    )
    return {
        "sha": digest(f),
        "seconds": a["wall_seconds"],
        "peak": a["memory_peak_bytes"],
        "parent": b["peak_bytes"],
        "swap": 0,
        "oom": 0,
    }


def ready():
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    require(
        now.strftime("%Y%m%d%H%M") < "202612270311"
        and now.strftime("%Y%m%d") == "20261227",
        "lease",
    )
    group = Path(
        "/sys/fs/cgroup" + Path("/proc/self/cgroup").read_text().strip().split("::")[-1]
    )
    require(
        int((group / "memory.swap.current").read_text()) == 0
        and int((group / "memory.current").read_text()) < 83 << 30,
        "headroom",
    )


def run_day(day, pin, prior, verify):
    plan = checked(ROOT / "plan.json", pin)
    start = plan["days"][day]["sha256"]
    spec = checked(ROOT / (day + ".orders.json"), start)
    require(spec["registration"] == plan["registration"], "registration")
    settings = checked(ROOT / "registration.json", plan["registration"])
    require(digest(BIN) == settings["binary"] == BINARY, "binary")
    old = old_day(day)
    folder = ROOT / day
    if not verify:
        folder.mkdir(exist_ok=True)
    require(folder.resolve() == folder, "directory")
    counts = Counter()
    markets = {}
    packets = []
    files = []
    require(mapping(spec["pages"], old[1]["pages"]) == spec["refs"], "overlap")
    for j, (p, k) in enumerate(zip(spec["pages"], spec["refs"], strict=True)):
        require(p["date"] == day, "date")
        if k is not None:
            data, meta = old_packet(day, k, p, old)
            files.append({"reuse": k, "archive": old[0]["archive"]})
        else:
            root = folder / f"{j:03d}"
            require(root.resolve() == root, "directory")
            budget(prior + counts)
            if not verify:
                ready()
                require(config() == settings["sql_limit"], "account")
            data, meta = request(root, p, identity(start, j, pin, p), verify)
            require(data is not None and meta.get("complete") == 1, "stop incomplete")
            files.append(manifest(root))
        book.parse(p, data)
        packets.append(data)
        counts.update(meta)
        markets.setdefault(p["market"], Counter()).update(meta)
    require(
        len(packets) == counts["complete"] + counts["reuse"]
        and counts["complete"] == counts["attempts"],
        "count",
    )
    return seal_day(folder, spec, start, pin, files, packets, counts, markets, verify)


def main():
    stage, rev, *args = sys.argv[1:]
    require(
        Path.cwd() == ROOT / "repo"
        and ROOT.resolve() == ROOT
        and os.environ["TMPDIR"] == str(ROOT)
        and "exec-w26" in Path("/proc/self/cgroup").read_text()
        and os.environ["SIRUI_DB_NAME"] == "l2",
        "guard",
    )
    if stage in ("register", "precheck"):
        pin = register(rev, stage == "precheck")
        require(stage == "register" or pin == args[0], "plan")
        return
    pin = args[0]
    plan = checked(ROOT / "plan.json", pin)
    require(
        checked(ROOT / "registration.json", plan["registration"])["revision"] == rev,
        "revision",
    )
    for k in ("register", "precheck"):
        guard(k, rev)
    if stage in ("gate", "check"):
        if stage == "check":
            guard("gate", rev)
        result = run_day(DAYS[0], pin, Counter(), stage == "check")
        require(stage == "gate" or result == args[1], "first")
        return
    require(checked(ROOT / "admission.json", args[1])["passed"] is True, "gate")
    timing = {k: guard(k, rev) for k in ("gate", "check")}
    totals = Counter()
    seals = []
    for i, day in enumerate(DAYS):
        if stage == "day" + str(i):
            require(i > 0 and len(args) == i + 2, "scope")
            run_day(day, pin, totals, False)
            return
        if i:
            timing["day" + str(i)] = guard("day" + str(i), rev)
        expected = args[2 + i]
        z = checked(ROOT / day / "daily.json", expected)
        require(z["plan"] == pin, "daily")
        if stage in ("verify", "resume"):
            require(run_day(day, pin, totals, True) == expected, "daily digest")
        totals.update(z["pages"])
        seals.append(expected)
    require(
        stage in ("verify", "resume")
        and totals["size"] <= CAP
        and totals["attempts"] <= MAX
        and totals["reuse"] == 74,
        "scope",
    )
    from .primary_stats import summarize

    result = summarize(pin, seals, totals, timing, stage == "resume")
    require(stage == "verify" or result == args[6], "summary")


if __name__ == "__main__":
    main()
