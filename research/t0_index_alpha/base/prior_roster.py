"""Signed prior-session diagnostic rosters. No price, order or signal input."""

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
from algobench.anchors import l1_io
from capacity import projection, usable_codes
from capacity.day_source import _unique
from capacity.roster import SCHEMA, codes_digest

from scripts.t0_stage0_contracts import calendar_check

from . import reference as ref
from . import wenjie_roster as w7
from .gate import publish
from .ledger import require, sha

ROOT = Path("/tmp/wenjie-t0ia-base-w14")
LAST_START = datetime(2026, 12, 26, 11, 52, tzinfo=UTC)
W7_REV = "9e8a3b99ed876c819a7f6fa6e16dfeb07bebc33c"
W7_PIN = "b27b0dfb6876b901b5870417013793d71d4dd7fca7c4e3ff0b3f13a9335fdf51"
OLD = w7.ROOT / ("reference-" + W7_REV[:12])
HANDOFF = "878a59994e442a5617cd1f8f71be1484fbbf8224e9cdea91591f6826bd1c7621"
CAPACITY = "55b8ce2739e333fd2820f07877f98047f14b30f0"
NEW = {
    "2024-07-09": "2024-07-08",
    "2024-08-30": "2024-08-29",
    "2025-09-30": "2025-09-29",
}
GATE = dict(sorted({**ref.PRIOR, **NEW}.items()))
PAGES = [(x, lo, hi) for x, ranges in ref.RANGES.items() for lo, hi in ranges]


def previous(day, calendar=None):
    d = date.fromisoformat(day)
    require(day == str(d) and d in projection.PREV, "decision outside OOF")
    if calendar is not None:
        days = calendar_check(calendar)
        require(
            days[116:] == ["2024-06-28", *map(str, projection.DAYS)],
            "calendar mismatch",
        )
    return str(projection.PREV[d])


def checked(path):
    require(
        path.resolve() == path.absolute() and not path.is_symlink(), "redirected path"
    )
    return path


def read(path, pin=None):
    require(checked(path).is_file() and path.stat().st_size <= 16 << 20, "file bounds")
    data = path.read_bytes()
    digest = sha(data)
    require(pin is None or digest == pin, "digest mismatch")
    return json.loads(data, object_pairs_hook=_unique), digest


def page_sql(prior, x, lo, hi):
    return l1_io.sql_l1_day_page(
        "instrument_daily",
        day=prior,
        exchange=x,
        lower=lo,
        upper=hi,
        columns=ref.MASTER,
    )


def validate(raw, prior):
    require(
        raw["date"] == prior
        and raw["provider"] == "DorisL1"
        and raw["table"] == "instrument_daily"
        and datetime.fromisoformat(raw["fetched_at"]).utcoffset() is not None,
        "source date or identity",
    )
    pages = raw["pages"]
    rows = raw["records"]
    require(
        len(pages) == len(PAGES)
        and 0 < len(rows) <= 16384
        and sum(p["bytes_read"] for p in pages) <= 16 << 20,
        "page count or size",
    )
    require(
        all(set(r) == set(ref.MASTER) and r["date"] == prior for r in rows),
        "record date or fields",
    )
    total = 0
    for (x, lo, hi), p in zip(PAGES, pages, strict=True):
        expected = {
            "table": "instrument_daily",
            "date": prior,
            "lower": lo,
            "upper": hi,
            "exchange": x,
            "status": "complete",
            "query_count": 1,
            "sql_sha256": sha(page_sql(prior, x, lo, hi).encode()),
        }
        count = sum(
            r["exchange"] == x and lo + "." + x <= r["order_book_id"] <= hi + "." + x
            for r in rows
        )
        require(
            all(p.get(k) == v for k, v in expected.items())
            and 0 < count == p["retained_rows"] == p["read_rows"]
            and p["bytes_read"] > 0,
            "page coverage",
        )
        total += count
    require(total == len(rows), "outside market")


def fetch(prior, folder, revision, reader):
    require(prior in NEW.values() and reader is not None, "unapproved fetch")
    pages = []
    frames = []
    fetched = datetime.now(UTC).isoformat()

    def limited(table, **kwargs):
        x, lo, hi = kwargs["exchange"], kwargs["lower"], kwargs["upper"]
        require(
            table == "instrument_daily"
            and kwargs["day"] == prior
            and kwargs["columns"] == ref.MASTER
            and (x, lo, hi) in PAGES,
            "page scope",
        )
        for j in range(32):
            try:
                with checked(folder / f"attempt-{j:02}.txt").open(
                    "x", encoding="ascii"
                ) as f:
                    f.write(sha(page_sql(prior, x, lo, hi).encode()))
                    f.flush()
                    os.fsync(f.fileno())
                break
            except FileExistsError:
                continue
        else:
            raise ValueError("page budget exhausted")
        return reader(table, timeout_s=20, **kwargs)

    for x, ranges in ref.RANGES.items():
        frames.append(
            l1_io.fetch_l1_day(
                "instrument_daily",
                day=prior,
                exchange=x,
                ranges=ranges,
                columns=ref.MASTER,
                telemetry=pages.append,
                reader=limited,
            )
        )
    raw = {
        "provider": "DorisL1",
        "table": "instrument_daily",
        "revision": revision,
        "date": prior,
        "fetched_at": fetched,
        "pages": pages,
        "records": json.loads(
            pd.concat(frames, ignore_index=True).to_json(orient="records")
        ),
    }
    validate(raw, prior)
    return raw


def derive(day, raw, raw_pin):
    prior = previous(day)
    validate(raw, prior)
    parent, counts = ref.derive_parent(day, prior, raw, raw_pin)
    codes = parent["codes"]
    active = usable_codes(date.fromisoformat(day), codes)
    # The prior-session parent remains unchanged even when listing ends before the decision.
    ended = {
        r["order_book_id"][:6]
        for r in raw["records"]
        if r["de_listed_date"] not in (None, "", "0000-00-00", "None", "NaT")
        and r["de_listed_date"] < day
    }
    kept = [c for c in active if c not in ended]
    require(
        tuple(kept) == usable_codes(date.fromisoformat(day), kept), "date-valid codes"
    )
    boards = {k: len(ref.members(kept, k)) for k in ref.BOARD}
    require(
        min(boards.values()) > 0 and sum(boards.values()) == len(kept), "empty board"
    )
    counts.update(
        parent_codes_sha256=codes_digest(codes),
        excluded_wrong_period=len(codes) - len(active),
        expired_after_prior=len(active) - len(kept),
        retained_boards=boards,
        count=len(kept),
        codes_sha256=codes_digest(kept),
        markets={
            "XSHG": boards["sh_main"] + boards["star"],
            "XSHE": boards["sz_main"] + boards["growth"],
        },
    )
    counts.pop("status")
    return parent, kept, counts


def seal(path, obj, verify):
    if not verify:
        publish(checked(path), obj)
    actual, pin = read(path)
    require(actual == obj, "changed output")
    return pin


def read_day(day, parent, parent_sha256, source, source_sha256, calendar=None):
    """Consume one externally pinned prior-session parent and its raw partition."""
    prior = previous(day, calendar)
    require(
        all(
            isinstance(v, str) and len(v) == 64 for v in (source_sha256, parent_sha256)
        ),
        "external pins",
    )
    require(
        parent.name in (day + ".json", "parent.json")
        and source.name in (prior + ".json", prior + "-" + source_sha256 + ".json"),
        "partition names",
    )
    packet, pin = read(parent, parent_sha256)
    require(
        pin == parent_sha256
        and packet["date"] == day
        and packet["prior_date"] == prior
        and packet["source_sha256"] == source_sha256,
        "parent binding",
    )
    raw, _ = read(source, source_sha256)
    expected, kept, counts = derive(day, raw, source_sha256)
    require(packet == expected, "parent contents")
    return kept, dict(
        counts,
        parent_sha256=pin,
        dated_sha256=codes_digest([SCHEMA, day, prior, pin, kept]),
    )


def source_path(folder, prior, reader, revision, dest):
    matches = list(folder.glob(prior + "-*.json"))
    if not matches:
        require(reader is not None and not dest.exists(), "missing source")
        obj = fetch(prior, folder, revision, reader)
        data = (
            json.dumps(obj, sort_keys=True, allow_nan=False, indent=2).encode() + b"\n"
        )
        derive(next(day for day, p in NEW.items() if p == prior), obj, sha(data))
        path = folder / (prior + "-" + sha(data) + ".json")
        publish(checked(path), obj)
        matches = [path]
    require(len(matches) == 1, "ambiguous source")
    path = matches[0]
    obj, pin = read(path, path.stem[len(prior) + 1 :])
    require(obj["revision"] == revision, "source revision")
    return path, obj, pin


def one(root, day, revision, old, reader=None, verify=False):
    prior = previous(day)
    require(GATE.get(day) == prior, "gate decision")
    dest = checked(root / day)
    if day in ref.PRIOR:
        item = old["days"][day]
        source = Path(item["source_path"])
        path = Path(item["path"])
        require(
            source == OLD / "anchors/raw/reference" / (prior + ".json")
            and path == OLD / "universe" / (day + ".json"),
            "w7 paths",
        )
        raw, pin = read(source, item["source_sha256"])
        require(
            raw["revision"] == W7_REV and raw["fetched_at"] == old["fetched_at"],
            "w7 identity",
        )
    else:
        source, raw, pin = source_path(
            checked(root / "raw"), prior, None if verify else reader, revision, dest
        )
        path = dest / "parent.json"
    parent, kept, counts = derive(day, raw, pin)
    if not verify:
        dest.mkdir(exist_ok=True)
    if day in ref.PRIOR:
        original, parent_pin = read(path, item["sha256"])
        require(
            parent == original
            and item["codes_sha256"] == counts["parent_codes_sha256"],
            "w7 parent",
        )
    else:
        parent_pin = seal(path, parent, verify)
    checked_codes, info = read_day(day, path, parent_pin, source, pin)
    require(
        checked_codes == kept and info["codes_sha256"] == counts["codes_sha256"],
        "readback",
    )
    dated = info["dated_sha256"]
    packet = dict(
        parent,
        schema=SCHEMA,
        parent_sha256=parent_pin,
        parent_codes_sha256=counts["parent_codes_sha256"],
        parent_count=counts["total"],
        codes=kept,
        count=len(kept),
        codes_sha256=counts["codes_sha256"],
        dated_sha256=dated,
        excluded_wrong_period=counts["excluded_wrong_period"],
        expired_after_prior=counts["expired_after_prior"],
        preopen_verified=False,
        trading_eligible=False,
    )
    packet_pin = seal(dest / "dated.json", packet, verify)
    draft = {
        "date": day,
        "scope": ref.SCOPE,
        "source_sha256": packet_pin,
        "available_ns": None,
        "sigma_bp": dict.fromkeys(kept),
    }
    draft_pin = seal(dest / "roster.json", draft, verify)
    receipt = dict(
        **counts,
        date=day,
        prior_date=prior,
        producer=revision,
        capacity=CAPACITY,
        source_path=str(source),
        source_sha256=pin,
        source_revision=raw["revision"],
        fetched_at=raw["fetched_at"],
        parent_path=str(path),
        parent_sha256=parent_pin,
        dated_sha256=dated,
        dated_file_sha256=packet_pin,
        roster_sha256=draft_pin,
        scope=ref.SCOPE,
        available_ns=None,
        suspension=None,
        st=None,
        preopen_verified=False,
        trading_eligible=False,
        eligible_count=0,
        sigma_covered=0,
        source_pages=len(raw["pages"]),
        source_bytes=sum(p["bytes_read"] for p in raw["pages"]),
        reused_w7=day in ref.PRIOR,
    )
    return dict(receipt, receipt_sha256=seal(dest / "receipt.json", receipt, verify))


def run(root, revision, reader=None, expected=None, elapsed=None):
    require(
        {day: previous(day) for day in GATE} == GATE and len(GATE) == 7, "gate calendar"
    )
    verify = expected is not None
    marker = checked(root / "batch.json")
    if verify or marker.exists():
        prior, _ = read(marker, expected)
        verify = True
        reader = None
    else:
        checked(root / "raw").mkdir(parents=True, exist_ok=True)
    w7.run(OLD, W7_REV, None, W7_PIN)
    old, _ = read(OLD / "receipt.json", W7_PIN)
    days = {}
    for day in (*ref.PRIOR, *NEW):
        started = time.monotonic()
        days[day] = one(root, day, revision, old, reader, verify)
        if elapsed is not None:
            elapsed[day] = time.monotonic() - started
    report = {
        "handoff": HANDOFF,
        "calendar": projection.CALENDAR,
        "revision": revision,
        "w7": W7_PIN,
        "days": days,
        "scope": ref.SCOPE,
        "trading_eligible": False,
        "formal_days": 0,
    }
    if verify:
        require(prior == report, "batch mismatch")
    return seal(marker, report, verify)


def main(mode, rev, pin=None):
    import pwd

    require(
        pwd.getpwuid(os.getuid()).pw_name == "wenjie"
        and Path.cwd() == ROOT / "repo"
        and "guard-" in Path("/proc/self/cgroup").read_text()
        and datetime.now(UTC) < LAST_START
        and shutil.disk_usage(ROOT).free >= 8 << 30,
        "lease",
    )
    require(
        (mode == "build" and pin is None)
        or (mode == "verify" and pin and len(pin) == 64),
        "mode",
    )
    for path, expected in [(ROOT / "repo", rev), (ROOT / "capacity", CAPACITY)]:
        require(
            subprocess.check_output(
                ["git", "-C", str(path), "rev-parse", "HEAD"], text=True
            ).strip()
            == expected
            and not subprocess.check_output(
                ["git", "-C", str(path), "status", "--porcelain"]
            ),
            "checkout",
        )
    require(
        Path(projection.__file__).resolve()
        == ROOT / "capacity/research/t0_index_alpha/capacity/projection.py"
        and Path(l1_io.__file__).resolve()
        == ROOT / "repo/因子/algobench/src/algobench/anchors/l1_io.py"
        and l1_io.default_database() == "l1",
        "gateway",
    )
    started = time.monotonic()
    root = ROOT / ("roster-" + rev[:12])
    queries = 0

    def gateway(*args, **kwargs):
        nonlocal queries
        require(datetime.now(UTC) < LAST_START, "lease")
        queries += 1
        return l1_io.read_l1_day_page(*args, **kwargs)

    elapsed = {}
    digest = run(root, rev, gateway if mode == "build" else None, pin, elapsed)
    print(
        json.dumps(
            {
                "mode": mode,
                "revision": rev,
                "queries": queries,
                "elapsed": elapsed,
                "batch_sha256": digest,
                "seconds": time.monotonic() - started,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main(*sys.argv[1:])
