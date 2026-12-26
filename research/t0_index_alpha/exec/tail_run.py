"""Dispatch sealed singleton pages once. Reentry never calls the data endpoint."""

import json
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from . import tail_book as book
from .phase_run import commit
from .relay_evidence import checked
from .seal import digest, fingerprint
from .tail_gateway import BIN, DAYS, OUT, invoke, require, sha
from .tail_manifest import config, register


def validate(raw):
    header, packet = raw.split(b"\n", 1)
    meta = json.loads(header)
    require(
        meta["queries"] == 1
        and len(packet) == meta["bytes"] <= 4194303
        and packet.count(b"\n") == meta["rows"] <= 50000
        and (not packet or packet.endswith(b"\n")),
        "budget",
    )
    return meta, packet


def request(root, page, identity, verify, binary=BIN):
    marker = root / "started.json"
    raw = root / "page.raw"
    done = root / "receipt.json"
    if not page["render"]:
        return None, {"blocked": 1}
    if marker.exists():
        require(digest(marker) == fingerprint(identity), "attempt")
        if not done.exists():
            return None, {"attempts": 1, "incomplete": 1}
        record = json.loads(done.read_bytes())
        require(record["identity"] == identity and digest(raw) == record["sha256"], "binding")
        meta, packet = validate(raw.read_bytes())
        require(record["meta"] == meta, "header")
    else:
        require(not verify and not raw.exists() and not done.exists(), "no retry")
        rendered = invoke(binary, page, "plan")
        require(sha(rendered) == page["render"], "render")
        root.mkdir(exist_ok=True)
        with marker.open("xb") as f:
            f.write(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode())
            f.flush()
            os.fsync(f.fileno())
        fd = os.open(root, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        started = monotonic()
        try:
            payload = invoke(binary, page, "page", rendered)
            meta, packet = validate(payload)
        except (ValueError, subprocess.SubprocessError):
            return None, {"attempts": 1, "incomplete": 1}
        with raw.open("xb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        record = {
            "identity": identity,
            "sha256": sha(payload),
            "meta": meta,
            "elapsed_us": round((monotonic() - started) * 1e6),
        }
        commit(done, record)
    return packet, {
        "attempts": 1,
        "complete": 1,
        "rows": meta["rows"],
        "size": meta["bytes"],
        "empty": int(not packet),
        "wait_us": round(meta["wait_s"] * 1e6),
        "drain_us": round(meta["drain_s"] * 1e6),
        "elapsed_us": record["elapsed_us"],
    }


def run_day(day, pin, verify):
    plan = checked(OUT / "plan.json", pin)
    start = plan["days"][day]["sha256"]
    spec = checked(OUT / (day + ".orders.json"), start)
    require(spec["registration"] == plan["registration"], "orders")
    pages = spec["pages"]
    folder = OUT / day
    folder.mkdir(exist_ok=True)
    packets = []
    manifest = []
    counts = Counter()
    by_market = {}
    for j, p in enumerate(pages):
        require(
            p["date"] == day
            and config() == checked(OUT / "registration.json", plan["registration"])["sql_limit"],
            "gate",
        )
        root = folder / f"{j:02d}"
        if not verify:
            now = datetime.now(ZoneInfo("Asia/Shanghai"))
            require(now.strftime("%Y%m%d") == "20261227" and now.hour * 60 + now.minute < 121, "lease")
        data, meta = request(
            root, p, {"orders": start, "page": j, "plan": pin, "spec": fingerprint(p)}, verify
        )
        counts.update(meta)
        by_market.setdefault(p["market"], Counter()).update(meta)
        try:
            book.parse(p, data)
        except (ValueError, ArithmeticError):
            data = None
            counts["invalid"] += 1
        packets.append(data)
        manifest.append(
            {
                k: digest(root / k)
                for k in ("started.json", "receipt.json", "page.raw")
                if (root / k).is_file()
            }
        )
    require(
        counts["attempts"] + counts["blocked"] == len(pages)
        and counts["complete"] + counts["incomplete"] == counts["attempts"],
        "account",
    )
    return seal_day(folder, spec, start, pin, manifest, packets, counts, by_market, verify)


def seal_day(folder, spec, start, pin, manifest, packets, counts, by_market, verify):
    pages = spec["pages"]
    capture = commit(folder / "archive.json", {"orders": start, "pages": manifest}, verify)

    def save(name, body):
        return commit(folder / (name + ".json"), body, verify)

    pre = book.quotes(pages, packets)
    limits = save("limits", {"orders": start, "quotes": pre})
    data, clocks = book.books(BIN, pages, packets, pre)
    rows, stats = book.report(spec["orders"], pre, data)
    frames = save(
        "frames",
        {
            "capture": capture,
            "quotes": limits,
            "books": [[list(k), b] for k, b in sorted(data.items())],
        },
    )
    receipts = save(
        "receipts",
        {"frames": frames, "limits": limits, "orders": start, "rows": rows, "eligible": False},
    )
    return save(
        "daily",
        {
            "plan": pin,
            "orders": start,
            "archive": capture,
            "limits": limits,
            "frames": frames,
            "receipts": receipts,
            "pages": counts,
            "market": by_market,
            "clocks": clocks,
            "results": stats,
            "account_net": None,
            "actual_unclosed": None,
        },
    )


def consolidate(pin, previous):
    days = {}
    totals = {}
    pages = Counter()
    for day, expected in zip(DAYS, previous, strict=True):
        require(run_day(day, pin, True) == expected, "immutable day")
        x = days[day] = checked(OUT / day / "daily.json", expected)
        pages.update(x["pages"])
        for k, group in x["results"].items():
            for g, values in group.items():
                totals.setdefault(k, {}).setdefault(g, Counter()).update(values)
    require(
        pages["attempts"] + pages["blocked"] == 74
        and pages["size"] <= 310378422
        and pages["rows"] <= 3700000,
        "cap",
    )
    for groups in totals.values():
        require(groups["all"]["orders"] == 25, "orders")
        for t in groups.values():
            book.audit(t)
    doc = {
        "plan": pin,
        "days": days,
        "hashes": previous,
        "totals": totals,
        "pages": pages,
        "reentry_queries": 0,
        "account_net": None,
        "terminal": None,
        "trading_eligible": False,
        "formal_days": 0,
    }
    return commit(OUT / "summary.json", doc, (OUT / "summary.json").exists())


def main():
    stage, rev, *args = sys.argv[1:]
    require(
        OUT.resolve() == OUT
        and Path.cwd() == OUT / "repo"
        and os.environ["TMPDIR"] == str(OUT)
        and "exec-w25" in Path("/proc/self/cgroup").read_text()
        and os.environ["SIRUI_DB_NAME"] == "l2",
        "guard",
    )
    require(
        stage in ("register", "precheck", "gate", "check", "day1", "day2", "day3", "verify", "resume"),
        "stage",
    )
    pin = register(rev, stage != "register")
    if stage == "register":
        return
    require(pin == args[0], "pin")
    if stage == "precheck":
        return
    if stage in ("verify", "resume"):
        result = consolidate(pin, args[1:5])
        if stage == "resume":
            require(result == args[5], "summary")
        return
    if stage == "check":
        require(run_day(DAYS[0], pin, True) == args[1], "gate")
        return
    idx = 0 if stage == "gate" else int(stage[-1])
    if idx:
        require(checked(OUT / "admission.json", args[1])["passed"] is True, "admission")
        for day, stamp in zip(DAYS[:idx], args[2:], strict=True):
            require(checked(OUT / day / "daily.json", stamp)["plan"] == pin, "previous")
    run_day(DAYS[idx], pin, False)


if __name__ == "__main__":
    main()
