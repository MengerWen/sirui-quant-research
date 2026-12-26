"""Single-lease CSI2000 weight evidence. No client is constructed by replay."""

import argparse
import importlib.metadata
import importlib.util
import os
import shutil
import stat
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from . import day_source as ds
from . import gap_archive as ga
from . import gap_days as gd
from .lineage import require
from .projection import document, sha
from .stage_check import CONSUMERS, script

ROOT = Path("/tmp/wenjie-t0ia-capacity-w22")
DISPATCH = "5213fb7af42c73333e5db3d1a248742452fba7116eab1146bcdef9fbc9275290"
PLAN = "efb4baa70b254230249e6e5b98e6d661c5177d6c078af714a66ac372b4811cdb"
PRIOR = ("2024-07-01", "2024-09-23", "2024-09-30", "2025-03-31")
PAIRS = tuple(
    zip(("2024-07-02", "2024-09-24", "2024-10-08", "2025-04-01"), PRIOR, strict=True)
)
LIMIT = 2 << 20
RATE = 625000
DEADLINE = datetime(2026, 12, 26, 18, 52, tzinfo=UTC)
QUOTA_CODE = "db2a5b0f379780dee2db24b52b41e4972fc2d74cda206956137dc6a361b69935"


def frozen():
    model = [
        d
        for d, p in gd.li.AXIS.items()
        if p == gd.li.SEED
        or p in ds._EVENT_BLOBS
        or any(lo <= p <= hi for lo, hi in gd.RANGES)
    ]
    plan = gd.make_plan(model)
    require(
        gd.fingerprint(plan) == PLAN
        and plan["execution_authorized"] is False
        and plan["conditional"]["pages"][:4]
        == [{"day": d, "start_date": p, "end_date": p} for d, p in PAIRS]
        and not set(PRIOR).intersection(gd.SDK_PRIORS)
        and ds.INDEX == "932000.INDX"
        and LIMIT == ds.REQUEST_BUDGET,
        "plan",
    )
    return plan


def identity(home, uid, info, now):
    require(
        home == Path("/home/wenjie")
        and stat.S_ISREG(info.st_mode)
        and info.st_uid == uid
        and stat.S_IMODE(info.st_mode) == 0o600
        and datetime(2026, 12, 26, 18, tzinfo=UTC) <= now < DEADLINE,
        "lease or identity",
    )


def check_host():
    home = Path("/home/wenjie")
    identity(
        Path.home(), os.getuid(), (home / ".rqdatac_conf.sh").lstat(), datetime.now(UTC)
    )
    require(
        ROOT.resolve() == ROOT
        and ROOT.stat().st_uid == os.getuid()
        and stat.S_IMODE(ROOT.stat().st_mode) == 0o700
        and Path.cwd() == ROOT / "repo",
        "root",
    )
    ds._outside_session()
    cgroup = Path("/sys/fs/cgroup") / Path(
        "/proc/self/cgroup"
    ).read_text().strip().split("::")[-1].lstrip("/")
    require(
        "t0ia-cap22" in cgroup.name
        and (cgroup / "memory.swap.max").read_text().strip() == "0"
        and int((cgroup / "memory.max").read_text()) <= 100 << 30,
        "guard",
    )
    quota, period = (cgroup / "cpu.max").read_text().split()
    require(int(quota) <= 16 * int(period), "cpu")
    return cgroup


def resources():
    cg = check_host()
    require(shutil.disk_usage(ROOT).free >= 1 << 30, "space")
    peak = max(
        int((cg / "memory.peak").read_text()),
        int((cg.parent / "memory.current").read_text()),
    )
    require(
        peak < 76 << 30 and int((cg / "memory.swap.current").read_text()) == 0, "memory"
    )
    return peak


def sdk_check():
    """Hash the installation before importing, then W8 checks the loaded instance."""
    spec = importlib.util.find_spec("rqdatac")
    require(
        spec and spec.origin and importlib.metadata.version("rqdatac") == "3.5.3.1",
        "sdk",
    )
    base = Path(spec.origin).parent
    digest = sha(
        b"".join(
            p.relative_to(base).as_posix().encode()
            + bytes(1)
            + sha256(p.read_bytes()).digest()
            for p in sorted(base.rglob("*.py"))
        )
    )
    binary = list(base.glob("connection.*.so"))
    require(
        digest == ds.SDK_SOURCE
        and len(binary) == 1
        and sha(binary[0].read_bytes()) == ds.SDK_CONNECTION,
        "SDK drift",
    )


def historic():
    """Inspect exact day partitions only. A foreign attempt needs independent review."""
    for folder in ROOT.parent.glob("wenjie-t0ia-capacity*"):
        if folder == ROOT:
            continue
        for p in PRIOR:
            part = folder / "cache" / ds.INDEX / p
            require(
                part.absolute() == part.resolve()
                and not (part / "weights.request").is_symlink()
                and not (part / "weights.request").exists()
                and not any(part.glob("weights.*.json")),
                "old cache or pending",
            )


def registration(head):
    from algobench.anchors import rqdata_minute_dataset as quota
    from research.t0_index_alpha.join.relay_days import weights
    from research.t0_index_alpha.model import exposure

    require(
        script(weights.__file__) == CONSUMERS["weights"]
        and script(exposure.__file__) == CONSUMERS["exposure"]
        and script(quota.__file__) == QUOTA_CODE,
        "dependencies",
    )
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    require(
        actual == head
        and not subprocess.check_output(["git", "status", "--porcelain"]),
        "checkout",
    )
    return {
        "git": head,
        "code": script(__file__),
        "dispatch": DISPATCH,
        "plan": PLAN,
        "index": ds.INDEX,
        "pairs": PAIRS,
        "limit": LIMIT,
        "total_cap": 4 * LIMIT,
        "rate": RATE,
        "quota": QUOTA_CODE,
        "join": CONSUMERS["weights"],
        "model": CONSUMERS["exposure"],
        "sdk_source": ds.SDK_SOURCE,
        "connection": ds.SDK_CONNECTION,
        "api": "index_weights_ex",
        "initialization": "lazy_no_plugins",
        "permit": "gate_only",
    }


def _claim(marker, stamp, registration_pin):
    raw = ds.encode(
        {"prior": stamp, "index": ds.INDEX, "registration": registration_pin}
    )
    with marker.open("xb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    if os.name == "posix":
        fd = os.open(marker.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _quota(x):
    require(type(x) is int and x >= 0, "quota unknown")
    return x


def decode(frame, stamp):
    import pandas as pd

    require(frame is not None and 0 < len(frame) <= 4096, "empty response")
    table = frame.reset_index()
    require(
        all(
            k in table and len(table[k]) == len(frame)
            for k in ("date", "weight", "order_book_id")
        )
        and {ds._response_date(d) for d in table["date"]} == {stamp},
        "mixed date",
    )
    if "index" in table:
        require(set(table["index"]) == {ds.INDEX}, "mixed index")
    codes = [str(c) for c in table["order_book_id"]]
    rows = [
        {"order_book_id": c, "weight": None if pd.isna(v) else str(v)}
        for c, v in zip(codes, table["weight"], strict=True)
    ]
    return {
        "date": stamp,
        "kind": "weights",
        "index": ds.INDEX,
        "published": None,
        "received": None,
        "sdk": "3.5.3.1",
        "request_start": stamp,
        "request_end": stamp,
        "provider": "index_weights_ex",
        "response_shape": "dated_weight_table",
        "response_date": stamp,
        "weight_unit_basis": "project_assumption",
        "weight_unit": "fraction",
        "code_space": ds._space(date.fromisoformat(stamp), codes),
        "data": rows,
        "sdk_source_sha256": ds.SDK_SOURCE,
        "sdk_connection_sha256": ds.SDK_CONNECTION,
    }


def _fetch(source, folder, stamp, registration_pin, check):
    require(stamp in PRIOR and source.rate == RATE, "not gate")
    ds._guard(date.fromisoformat(stamp), "weights")
    if isinstance(source, ds.RQSource):
        require(
            check is resources and folder == ROOT / "cache" / ds.INDEX / stamp,
            "native page",
        )
        document(ROOT / "registration.json", registration_pin)
    check()
    client, before = source._prepare()
    require(
        _quota(before) >= LIMIT and client.__version__ == "3.5.3.1",
        "quota reserve or SDK",
    )
    check()
    _claim(folder / "weights.request", stamp, registration_pin)
    started = time.monotonic()
    try:
        frame = client.index_weights_ex(ds.INDEX, start_date=stamp, end_date=stamp)
        received = datetime.now(UTC).isoformat()
    finally:
        after = _quota(source._remaining())
    require(0 <= before - after <= LIMIT, "quota delta")
    if frame is None or not len(frame):
        ds.commit_bytes(
            folder / "empty.json",
            ds.encode({"prior": stamp, "state": "no_rows", "rows": 0}),
        )
        raise ValueError("empty response")
    item = decode(frame, stamp)
    size = len(ds.encode(item))
    item.update(
        quota_before=before,
        quota_after=after,
        rate=RATE,
        retrieved_utc=received,
        response_bytes=size,
        registration=registration_pin,
        call_seconds=time.monotonic() - started,
    )
    require(len(ds.encode(item)) <= LIMIT, "page too large")
    ds._verify(item, date.fromisoformat(stamp), "weights")
    return item


def consume(plan, cache, d, p, pin):
    from research.t0_index_alpha.join.relay_days import weights
    from research.t0_index_alpha.model import exposure

    require((d, p) in PAIRS and plan["axis"][d] == p, "pair")
    meta, table = ga.load_for_join(plan, cache, date.fromisoformat(d), pin)
    item = document(cache / ds.INDEX / p / f"weights.{pin}.json", pin)
    require(
        not meta["strict"]
        and meta["sellable"] is None
        and item["received"] is None
        and item["published"] is None
        and table == weights.table(p, item["data"], len(item["data"])),
        "join",
    )
    model = ga.for_model(table)
    counts = {}
    for market in ("XSHG", "XSHE", "BJSE"):
        values = [v for (m, _), v in table.items() if m == market]
        counts[market] = {
            "rows": len(values),
            "null": values.count(None),
            "zero": values.count(0),
            "positive": sum(v is not None and v > 0 for v in values),
            "sum": str(sum((v for v in values if v is not None), Decimal(0))),
        }
    for m, c in table:
        if m == "XSHE":
            state, v = ga.lookup(table, (m, c))
            require(
                exposure.state(c, model) == (state, None if v is None else str(v)),
                "model",
            )
    require(sum(x["rows"] for x in counts.values()) == len(table), "market")
    return counts


def audit_page(plan, root, pair, registration_pin, source, check):
    require(pair in PAIRS, "scope")
    d, p = pair
    cache = root / "cache"
    folder = cache / ds.INDEX / p
    require(folder.resolve() == folder.absolute(), "redirect")
    marker = folder / "weights.request"
    seal = folder / "seal.json"
    files = list(folder.glob("weights.*.json"))
    require(not (folder / "empty.json").exists(), "no rows")
    require(not marker.is_symlink() and not seal.is_symlink(), "redirect")
    fresh = not (files or marker.exists() or seal.exists())
    start = time.monotonic()
    if fresh:
        require(source is not None, "no signed page")
        folder.mkdir(parents=True, exist_ok=True)
        item = _fetch(source, folder, p, registration_pin, check)
        pin = gd.fingerprint(item)
        target = folder / f"weights.{pin}.json"
        ds.commit_bytes(target, ds.encode(item))
    else:
        require(
            len(files) == 1 and marker.exists() and seal.exists(), "unsigned attempt"
        )
        target = files[0]
        pin = target.name.split(".")[1]
        require(target.name == f"weights.{pin}.json", "ambiguous")
    document(
        marker,
        gd.fingerprint(
            {"prior": p, "index": ds.INDEX, "registration": registration_pin}
        ),
    )
    item = document(target, pin)
    delta = _quota(item["quota_before"]) - _quota(item["quota_after"])
    require(
        item["registration"] == registration_pin
        and item["rate"] == RATE
        and item["quota_before"] >= LIMIT
        and 0 <= delta <= LIMIT
        and 0 < item["response_bytes"] <= target.stat().st_size <= LIMIT,
        "page bounds",
    )
    counts = consume(plan, cache, d, p, pin)
    sealed = {
        "sha256": pin,
        "day": d,
        "prior": p,
        "registration": registration_pin,
        "markets": counts,
        "response_bytes": item["response_bytes"],
        "archive_bytes": target.stat().st_size,
        "quota_delta": delta,
        "call_seconds": item["call_seconds"],
        "squeeze": d in plan["squeeze"],
        "candidate_adjustment": d in ("2024-10-08", "2025-04-01"),
        "code_space": item["code_space"],
        "unit": "fraction_assumption",
        "published": None,
        "received": None,
        "revised": None,
        "sellable": None,
    }
    if fresh:
        seal_doc = sealed | {
            "page_seconds": time.monotonic() - start,
            "scope_bound_bytes": check(),
        }
        ds.commit_bytes(seal, ds.encode(seal_doc))
    else:
        import json

        from .projection import bounded

        previous = json.loads(
            bounded(seal, 16384).read_bytes(), object_pairs_hook=ds._unique
        )
        seal_doc = sealed | {
            k: previous[k] for k in ("page_seconds", "scope_bound_bytes")
        }
    document(seal, gd.fingerprint(seal_doc))
    return seal_doc


def run_gate(root, registration_pin, source=None, check=resources):
    plan = frozen()
    require(root.absolute() == root.resolve(), "root")
    report = root / "anonymous.json"
    if report.exists() or report.is_symlink():
        source = None
    if isinstance(source, ds.RQSource):
        require(
            root == ROOT and check is resources and source.client is None,
            "native binding",
        )
    records = []
    for pair in PAIRS:
        record = audit_page(plan, root, pair, registration_pin, source, check)
        records.append(record)
        if len(records) == 1:
            first = {
                "page": gd.fingerprint(record),
                "response_bytes": record["response_bytes"],
                "estimate_next_three": record["response_bytes"] * 3,
                "reserve_next_three": 3 * LIMIT,
                "seconds_first": record["page_seconds"],
                "upper_accounted_bytes": LIMIT,
            }
            if source is not None and not (root / "first.json").exists():
                ds.commit_bytes(root / "first.json", ds.encode(first))
            document(root / "first.json", gd.fingerprint(first))
            require(
                first["estimate_next_three"] <= 3 * LIMIT
                and first["seconds_first"] < 60,
                "first page",
            )
    remaining = plan["ordered"][4:]
    require(
        len(remaining) == 190 and sum(x["squeeze"] for x in records) == 2, "coverage"
    )
    continuation = {
        "pages": plan["conditional"]["pages"][4:],
        "execution_authorized": False,
        "plan": PLAN,
        "requires": ["new grant", "review", "quota", "lease"],
    }
    result = {
        "registration": registration_pin,
        "plan": PLAN,
        "dispatch": DISPATCH,
        "first": first,
        "pages": records,
        "remaining": len(remaining),
        "remaining_sha256": gd.fingerprint(continuation),
        "response_bytes": sum(x["response_bytes"] for x in records),
        "archive_bytes": sum(x["archive_bytes"] for x in records),
        "quota_delta": sum(x["quota_delta"] for x in records),
        "rate": RATE,
        "reserved": 4 * LIMIT,
        "prior_model": 109,
        "prior_union": 114,
        "squeeze_total": 11,
        "squeeze_remaining": [d for d in remaining if d in plan["squeeze"]],
        "strict": False,
        "formal_days": 0,
        "inventory": None,
        "account_net": None,
        "byte_basis": "canonical_response_json",
        "source": "index_weights_ex",
    }
    if source is not None:
        ds.commit_bytes(root / "remaining.json", ds.encode(continuation))
        ds.commit_bytes(report, ds.encode(result))
    document(root / "remaining.json", result["remaining_sha256"])
    return document(report, gd.fingerprint(result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("precheck", "gate", "replay"))
    parser.add_argument("--revision", required=True)
    parser.add_argument("--dispatch", required=True, choices=[DISPATCH])
    parser.add_argument("--expected")
    args = parser.parse_args()
    resources()
    frozen()
    reg = registration(args.revision)
    pin = gd.fingerprint(reg)
    if args.mode == "precheck":
        sdk_check()
        historic()
        require("rqdatac" not in sys.modules, "early import")
        gd.publish(ROOT, "registration.json", reg)
        return
    document(ROOT / "registration.json", pin)
    if args.mode == "replay":
        document(ROOT / "anonymous.json", args.expected)
        run_gate(ROOT, pin)
        return
    require(args.expected == pin, "permit")
    sdk_check()
    historic()
    require(
        "rqdatac" not in sys.modules and os.environ.get("RQDATAC_CONF"), "environment"
    )
    run_gate(ROOT, pin, ds.RQSource(ROOT / "cache", RATE))


if __name__ == "__main__":
    main()
