"""Four-date XSHE range pages for the frozen prior-quote execution trial."""

import argparse
import hashlib
import importlib
import io
import json
import os
import re
import subprocess
import time
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime
from fractions import Fraction
from pathlib import Path

from snapshot import io as gateway
from snapshot.account_sql import account_sql_limit
from snapshot.external_snapshot import external_gateway
from snapshot.page_processing import process_code_range_payload
from snapshot.query_plan import QueryPlan

from . import prior_limits as m
from .frozen_rank import fingerprint, oof, require, seal, sha256_file
from .prior_limits import DAYS, TIMES, S, p, w

ROOT = Path("/tmp/wangly-t0ia-model-w27")
PARENT = "f056294958705af15f00af41edd8df3a19792b39d2c95615322a74570f4d28ab"
COLUMNS = ["code", "data_time", "source_receive_time", "source_time_basis"] + [
    f"{s}_{k}_{n}"
    for s in ("ask", "bid")
    for k in ("price", "qty")
    for n in range(1, 11)
]
WINDOWS = {
    "pre": (("09:34:59", "09:35:05"), ("11:19:54", "11:20:00")),
    "post": (("09:35:05", "09:35:11"), ("11:20:00", "11:20:06")),
}
LIMITS = {
    "pages": 64,
    "rows": 1_000_000,
    "bytes": 256 << 20,
    "page_bytes": 64 << 20,
    "seconds": 120,
}


def context(day):
    require(day in DAYS, "date")
    return external_gateway(
        day, COLUMNS, history=False, date_column="date", physical={}
    )


def ranges(day, codes, excluded, phase):
    require(
        day in DAYS
        and phase in WINDOWS
        and len(codes) == len(set(codes))
        and set(codes).isdisjoint(excluded),
        "partition",
    )
    intervals = tuple(
        gateway.DataTimeInterval(day + " " + a, day + " " + b)
        for a, b in WINDOWS[phase]
    )
    groups = defaultdict(list)
    for c in sorted(codes):
        require(re.fullmatch(r"(?:00[0-3]|30[0-2])[0-9]{3}", c), "venue")
        groups[c[:2], bisect_left(sorted(excluded), c)].append(c)
    specs = []
    with context(day):
        for members in groups.values():
            plan = QueryPlan.for_research(
                day,
                members,
                tables=("snapshot",),
                columns_by_table={"snapshot": COLUMNS},
                data_time_intervals_by_table={"snapshot": intervals},
            )
            for block in plan.code_range_pages():
                spec = plan.code_range_spec("snapshot", block)
                lo, hi = spec.code_range
                require(
                    (lo, hi) == (block[0], block[-1])
                    and lo[:2] == hi[:2]
                    and not any(lo <= c <= hi for c in excluded)
                    and (not specs or specs[-1].code_range[1] < lo),
                    "excluded range",
                )
                specs.append(spec)
    require([c for s in specs for c in s.codes] == sorted(codes), "coverage")
    return specs


def sql_hash(spec, phase):
    """Validate the rendered gateway projection, time disjunction and inclusive bounds."""
    query = gateway.build_select_sql(spec)
    cols, table, where = query.splitlines()
    dt = spec.date
    require(
        dt in DAYS
        and cols.split(maxsplit=1)[1].split(", ")
        == ["code", "source_event_time", *COLUMNS[2:]]
        and table.split()[-1] == "snapshot"
        and where.count(dt) == 5
        and f"date = '{dt}'" in where
        and where.count(" OR ") == 1
        and where.count(" AND ") == 5
        and "((source_event_time" in where
        and ")) AND code" in where
        and where.count("code") == 2
        and re.findall(r"code (?:>=|<=) '([0-9]{6})'", where) == list(spec.code_range)
        and re.findall(r"source_event_time (>=|<) '([^']+)'", where)
        == [
            (op, dt + " " + tm)
            for pair in WINDOWS[phase]
            for op, tm in zip((">=", "<"), pair, strict=True)
        ],
        "query scope",
    )
    return p.digest((query + "\n").encode())


def split(spec, phase, frames):
    require(set(frames) <= set(spec.codes), "unfiltered")
    out = {c: [[], []] for c in spec.codes}
    for c, frame in frames.items():
        require(frame.column_names == COLUMNS, "projection")
        for row in frame.to_pylist():
            require(row["code"] == c, "code")
            event = m.stamp(row["data_time"], spec.date)
            legs = [
                i
                for i, d in enumerate(TIMES)
                if (
                    d - 6 * S <= event < d if phase == "pre" else d <= event < d + 6 * S
                )
            ]
            require(len(legs) == 1, "event")
            cols = [r"\N" if row[k] is None else row[k] for k in COLUMNS]
            require(
                all(isinstance(v, str) and not re.search(r"[\r\n\t]", v) for v in cols),
                "fields",
            )
            out[c][legs[0]].append("\t".join(cols) + "\n")
    return {c: ["".join(lines) for lines in pair] for c, pair in out.items()}


class CheckedPipe(io.RawIOBase):
    """Only an aggregate digest and page completeness counters survive filtering."""

    def __init__(self, stream, spec, nbyte, nrow):
        super().__init__()
        self.stream = stream
        self.lo, self.hi = (c.encode() for c in spec.code_range)
        self.targets = {c.encode() for c in spec.codes}
        self.nbyte, self.nrow = nbyte, nrow
        self.size = self.rows = self.kept = 0
        self.digest = hashlib.sha256()
        self.tail = b""
        self.eof = False

    def readable(self):
        return True

    def readinto(self, b):
        require(self.size < self.nbyte, "byte cap")
        data = self.stream.read(min(len(b), self.nbyte - self.size))
        if not data:
            require(not self.tail, "truncated row")
            self.eof = True
            return 0
        self.digest.update(data)
        self.size += len(data)
        lines = (self.tail + data).split(b"\n")
        self.tail = lines.pop()
        self.rows += len(lines)
        require(self.rows <= self.nrow, "row cap")
        for line in lines:
            c = line[:6]
            require(
                len(c) == 6
                and c.isdigit()
                and self.lo <= c <= self.hi
                and line[6:7] == b"\t"
                and line.count(b"\t") == 43,
                "page boundary",
            )
            self.kept += c in self.targets
        b[: len(data)] = data
        return len(data)

    def close(self):
        self.stream.close()
        super().close()


class CheckedInput:
    def __init__(self, stream, signature):
        self.stream, self.signature = stream, signature

    def write(self, b):
        require(p.digest(b) == self.signature, "query changed")
        n = self.stream.write(b)
        require(n == len(b), "partial command")
        return n

    def close(self):
        self.stream.close()


def once(prefix, sig, action):
    marker = prefix.with_suffix(".started")
    path = prefix.with_suffix(".json")
    if not path.exists():
        require(action is not None and not marker.exists(), "unsealed attempt")
        with marker.open("xb") as f:
            f.write(sig.encode())
            f.flush()
            os.fsync(f.fileno())
        data = action()
    else:
        data = None
    require(marker.read_bytes() == sig.encode(), "marker")
    return seal(path, sig, lambda: data)


def acquire(prefix, spec, phase, signature, nb, nr):
    require(
        0 < nb <= LIMITS["page_bytes"]
        and 0 < nr <= LIMITS["rows"]
        and gateway.DB_NAME == "l2"
        and 1 <= account_sql_limit() <= 2,
        "account budget",
    )
    metrics = gateway.StreamMetrics()
    observed = None
    started = time.monotonic()

    def launch(*args, **kwargs):
        nonlocal observed
        # An oversized page cannot authorize the gateway's recursive split.
        require(
            observed is None
            and time.time()
            < datetime.fromisoformat("2026-12-26T23:25:00+08:00").timestamp() - 125
            and sql_hash(spec, phase) == signature,
            "dispatch",
        )
        proc = subprocess.Popen(*args, **kwargs)
        proc.stdin = CheckedInput(proc.stdin, signature)
        proc.stdout = observed = CheckedPipe(proc.stdout, spec, nb, nr)
        return proc

    try:
        with context(spec.date):
            frames = gateway.load_table_code_range(
                spec,
                backend="pyarrow",
                database="l2",
                arrow_threads=4,
                parser_block_size=4 << 20,
                metrics=metrics,
                page_parser="buffered",
                max_bytes=nb,
                max_rows=nr,
                query_timeout_seconds=120,
                arrow_frames=True,
                popen_factory=launch,
            )
            rows = split(spec, phase, frames)
        require(
            observed is not None
            and observed.eof
            and metrics.query_count == 1
            and observed.rows == metrics.read_rows
            and observed.size == metrics.bytes_read
            and observed.kept
            == metrics.retained_rows
            == sum(x.count("\n") for v in rows.values() for x in v)
            and metrics.discarded_rows == observed.rows - observed.kept
            and metrics.drain_seconds <= 120,
            "page accounting",
        )
        return {
            "rows": rows,
            "metrics": {
                "bytes": observed.size,
                "rows": observed.rows,
                "retained": observed.kept,
                "discarded": metrics.discarded_rows,
                "raw_sha256": observed.digest.hexdigest(),
                "wall": time.monotonic() - started,
                "drain": metrics.drain_seconds,
                "parse": metrics.parse_seconds,
                "group": metrics.grouping_seconds,
                "wait": metrics.sql_lock_wait_seconds,
            },
        }
    except (
        OSError,
        ValueError,
        RuntimeError,
        KeyboardInterrupt,
        subprocess.SubprocessError,
    ) as e:
        status = {
            "error": type(e).__name__,
            "started": int(observed is not None),
            "wall": time.monotonic() - started,
            "bytes": None if observed is None else observed.size,
            "rows": None if observed is None else observed.rows,
        }
        with prefix.with_suffix(".stop").open("x") as f:
            json.dump(status, f)
        raise ValueError("stopped page") from None


def intent(day, c, amounts, parts):
    quotes = [
        m.latest((day, c, t), body.encode("ascii"))
        for t, body in zip(TIMES, parts, strict=True)
    ]
    return {
        "day": day,
        "code": c,
        "quotes": quotes,
        "intents": {
            arm: m.order(amount, [q["price"] for q in quotes])
            for arm, amount in amounts.items()
        },
    }


def books(day, c, parts):
    result = []
    for d, body in zip(TIMES, parts, strict=True):
        lines = body.splitlines(keepends=True)
        require(all(row.startswith(c + "\t") for row in lines), "post code")
        payload = "".join(row[7:] for row in lines).encode("ascii")
        head = json.dumps(
            {"queries": 1, "rows": len(lines), "bytes": len(payload)}
        ).encode()
        result.append(p.decode(head + b"\n" + payload, (day, c, d))[0])
    return result


def old_eight(rp, roster, keys, proof):
    """Replay the pinned pages through the same Arrow path, without SQL."""
    prev = oof._load(m.ROOT / "prior.json", proof["prior.json"])["data"]
    actual = oof._load(m.ROOT / "details.json", proof["details.json"])["data"]
    require(
        len(actual) == len(prev["orders"]) == 8 and len(prev["pins"]) == 16, "old count"
    )
    result = []
    for i, old in enumerate(prev["orders"]):
        day, c = old["day"], old["code"]
        require(keys[2 * i][:2] == (day, c), "old key")
        parts = {}
        for phase in WINDOWS:
            sample = b""
            for j in (2 * i, 2 * i + 1):
                if phase == "pre":
                    raw = (m.ROOT / "pages" / f"{j:02}.raw").read_bytes()
                    require(p.digest(raw) == prev["pins"][j]["sha"], "W26 prior")
                    sample += raw.split(b"\n", 1)[1]
                else:
                    raw = (p.ROOT / "pages" / f"{j:02}.raw").read_bytes()
                    sample += b"".join(
                        c.encode() + b"\t" + z
                        for z in raw.split(b"\n", 1)[1].splitlines(keepends=True)
                    )
            (spec,) = ranges(day, [c], [], phase)
            with context(day):
                page = process_code_range_payload(
                    sample,
                    spec,
                    parser="buffered",
                    threads=4,
                    max_bytes=64 << 20,
                    max_rows=1000000,
                    block_size=4 << 20,
                    arrow_frames=True,
                )
                parts[phase] = split(spec, phase, page.frames)[c]
        a = intent(day, c, roster[day][c]["amounts"], parts["pre"])
        require(a == old, "legacy limits")
        b = books(day, c, parts["post"])
        item = actual[i]
        require(
            (item["day"], item["code"]) == (day, c)
            and item["arms"] == {k: m.replay(rp, o, b) for k, o in a["intents"].items()}
            and item["fixed"] == p.pairing(rp, *b, item["fixed"]["window"]),
            "legacy fills",
        )
        result.append((a, b))
    return result


def prepare(rp, testing):
    doc = oof._load(m.ROOT / "receipts/model-w26-receipt.json", PARENT)
    g = doc["gate"]
    proof = doc["proof_hashes"]
    require(
        g["identity"]["model"] == sha256_file(Path(m.__file__))
        and g["identity"]["trial"] == m.TRIAL
        and g["columns"]
        == ["code", *rp.COLUMNS]
        == ["code", "source_event_time", *COLUMNS[2:]]
        and Path(rp.__file__).resolve().parent
        == p.ROOT / "exec-src/research/t0_index_alpha/exec"
        and gateway.DB_NAME == "l2"
        and account_sql_limit() == 2,
        "dependencies",
    )
    roster, daily, keys = m.parents()
    lock = oof._load(m.ROOT / "lock.json", proof["lock.json"])["data"]
    require(
        lock["roster"] == roster
        and lock["keys"] == [list(k) for k in keys]
        and daily == g["daily"]
        and fingerprint(lock) == g["locked"],
        "parent lock",
    )
    if testing:
        p.synthetic(rp)
        old_eight(rp, roster, keys, proof)
    axis = {}
    specs = []
    plans = []
    for phase in WINDOWS:
        for day, count in zip(DAYS, (55, 50, 49, 47), strict=True):
            old = {c for dt, c, _ in keys if dt == day}
            new = sorted(set(roster[day]) - old)
            require(len(new) == count and len(old) == 2, "missing")
            axis[day] = {
                "n": count,
                "original": daily[day]["n"],
                "prior": daily[day]["plan"],
                "keys_sha256": fingerprint(new),
                "excluded_sha256": fingerprint(sorted(old)),
                "strata": dict(Counter(roster[day][c]["tag"] for c in new)),
                "full_strata": daily[day]["strata"],
            }
            for spec in ranges(day, new, old, phase):
                with context(day):
                    sig = sql_hash(spec, phase)
                plans.append(
                    {
                        "phase": phase,
                        "day": day,
                        "keys": len(spec.codes),
                        "axis": fingerprint(spec.codes),
                        "sql": sig,
                    }
                )
                specs.append(spec)
    require(
        len(plans) <= LIMITS["pages"] and len({a["sql"] for a in plans}) == len(plans),
        "pages",
    )
    identity = {
        "code": sha256_file(Path(__file__)),
        "parent": PARENT,
        "exec_revision": p.EXEC,
        "trial": m.TRIAL,
        "gate_version": 1,
    }
    full = {"roster": roster, "excluded": lock["keys"], "plans": plans}
    commit("lock", identity, full, not testing)
    gate = {
        "identity": identity,
        "source": "l2.snapshot",
        "columns": g["columns"],
        "windows": WINDOWS,
        "memory_scaling": "streaming_bounded",
        "account_limit": 2,
        "concurrency": 1,
        "arrow_threads": 4,
        "queries": 0,
        "limits": LIMITS,
        "axis": axis,
        "plans": plans,
        "locked": sha256_file(ROOT / "lock.json"),
        "old_pages": 32,
        "equivalent": 8,
    }
    return json.loads(json.dumps(gate)), roster, keys, specs, proof


def additional(rows):
    result = m.collect(rows)
    totals = result["totals"]
    paired = pending = Fraction(0)
    requested = part = matched = fees = 0
    partial = Fraction(0)
    reasons = {leg: Counter() for leg in m.LEGS}
    for z in rows:
        o = z["order"]
        if o["n"] is not None:
            requested += o["n"] * o["buy"]
        x = z["result"]
        for side in m.LEGS:
            a = x[side]
            reasons[side]["not_attempted" if a is None else a["reason"]] += 1
        a, b = x["entry"], x["exit"]
        if not a or not a["filled"]:
            continue
        n = a["filled"]
        sold = 0 if b is None or b["filled"] is None else b["filled"]
        cost = a["gross_fen"] * 100009
        fees += a["fee_1e7"]
        pending += Fraction(cost * x["pending"], n)
        if sold:
            fees += b["fee_1e7"]
            net = b["gross_fen"] * 99941 - Fraction(cost * sold, n)
            paired += net
            matched += sold
            if sold < n:
                part += 1
                partial += net
    require(
        matched == totals.get("exit_filled", 0)
        and paired == partial + (totals["closed_net_1e7"] or 0)
        and paired - pending
        == (totals.get("exit_gross_fen", 0) - totals.get("entry_gross_fen", 0)) * 100000
        - fees
        and abs(float(pending / 10**7) - totals.get("pending_cost_yuan", 0)) < 1e-6,
        "cash identity",
    )
    result["leg_reasons"] = reasons
    totals.update(
        request_fen=requested,
        fees_1e7=fees,
        matched_shares=matched,
        partial_keys=part,
        matched_yuan=float(paired / 10**7) if matched else None,
        matched_tick_yuan=float(paired / 10**7) - matched * 0.02 if matched else None,
        partial_yuan=float(partial / 10**7) if part else None,
        pending_cost_yuan=float(pending / 10**7),
        pending_mark_yuan=None,
    )
    return result


def report(rp, orders, roster, frames):
    _, _, _, inv, keys = p.e.parents(True)
    old = oof._load(w.ROOT / "full/summary.json", p.W24)["data"]["daily"]
    details = []
    groups = []
    for day in DAYS:
        windows, _ = w.cache(day, p.e.quote_object(day, inv), keys[day]["keys_sha256"])
        for c, v in sorted(roster[day].items()):
            b = frames[day, c]
            o = orders[day, c]
            window = windows.get(c)
            record = {"day": day, "code": c, "books": b, "arms": {}}
            for k, order in o["intents"].items():
                x = m.replay(rp, order, b)
                record["arms"][k] = x
                groups.append(
                    {
                        "arm": k,
                        "day": day,
                        "tag": v["tag"],
                        "principal": order["principal"],
                        "quotes": o["quotes"],
                        "order": order,
                        "result": x,
                        "window": None if window is None else float(window[-1]),
                    }
                )
            details.append(record)

    def arms(items):
        return {k: additional([z for z in items if z["arm"] == k]) for k in w.ARMS}

    daily = {day: arms([z for z in groups if z["day"] == day]) for day in DAYS}
    for day, rows in daily.items():
        u = old[day]["books"]["common/head"]
        for k, group in rows.items():
            t = group["totals"]
            require(
                abs(t["principal_yuan"] - u["allocation"]["own"][k]["principal"])
                <= w.EPS
                and t["reserved_1e7"] <= w.CASH * 10**7,
                "daily funding",
            )
            v = u["vectors"]["own"][k][0]
            if v is not None:
                require(
                    t["window_keys"] == t["keys"]
                    and abs(t["window_yuan"] - v[-1]) <= w.EPS,
                    "parent window",
                )
    return details, {
        "arms": arms(groups),
        "daily": daily,
        "strata": {t: arms([z for z in groups if z["tag"] == t]) for t in w.TAGS},
        "post": {
            leg: dict(Counter(z["books"][i]["reason"] for z in details))
            for i, leg in enumerate(m.LEGS)
        },
    }


def commit(name, identity, data, verify=False):
    path = ROOT / (name + ".json")
    require(not verify or path.is_file(), "missing checkpoint")
    require(seal(path, identity, lambda: data) == data, "checkpoint drift")
    return sha256_file(path)


def run(mode, admit):
    rp = importlib.import_module("exec.relay_probe")
    test = mode == "gate"
    gate, roster, keys, specs, proof = prepare(rp, test)
    gate_sha = commit("gate", gate["identity"], gate, not test)
    if test:
        return gate_sha
    verify = mode == "verify"
    eff = oof._load(ROOT / "gate.efficiency.json")
    check = oof._load(ROOT / "check.json")
    require(
        admit == gate_sha == check["gate_sha"]
        and eff["passed"]
        and eff["metrics"]["memory_scaling"] == "streaming_bounded"
        and check["queries"] == 0
        and check["reentry"]
        and check["plans"] == gate["plans"],
        "admission",
    )
    folder = ROOT / "pages"
    folder.mkdir(exist_ok=True)
    require(not any(folder.glob("*.stop")), "failed page")
    plans = gate["plans"]
    pins = []
    prior_sha = None
    orders = {}
    frames = {}
    for phase in WINDOWS:
        pre = phase == "pre"
        base = admit if pre else prior_sha
        active = mode in (phase, phase + "1")
        pilot_sha = None
        for i, (plan, spec) in enumerate(zip(plans, specs, strict=True)):
            if plan["phase"] != phase:
                continue
            day = spec.date
            pilot = day == DAYS[0]
            if not pilot and pilot_sha is None:
                if mode == phase + "1":
                    return commit(mode, base, pins)
                pilot_sha = commit(phase + "1", base, pins, True)
            sig = fingerprint([base, i, plan])
            prefix = folder / f"{i:02}"
            action = None
            if active and pilot == (mode == phase + "1"):
                if not pilot:
                    require(
                        oof._load(ROOT / (phase + "-permit.json"))
                        == {"gate": admit, "pilot": pilot_sha, "allowed": True},
                        "first day permit",
                    )
                nb = min(
                    LIMITS["page_bytes"],
                    LIMITS["bytes"] - sum(v["bytes"] for v in pins),
                )
                nr = LIMITS["rows"] - sum(v["rows"] for v in pins)

                def action(
                    prefix=prefix,
                    spec=spec,
                    phase=phase,
                    signature=plan["sql"],
                    nb=nb,
                    nr=nr,
                ):
                    return acquire(prefix, spec, phase, signature, nb, nr)

            page = once(prefix, sig, action)
            stats = page["metrics"]
            require(
                sorted(page["rows"]) == list(spec.codes)
                and stats["retained"] + stats["discarded"] == stats["rows"]
                and stats["retained"]
                == sum(s.count("\n") for pair in page["rows"].values() for s in pair),
                "retained rows",
            )
            pins.append(
                dict(
                    **stats,
                    page_sha256=sha256_file(prefix.with_suffix(".json")),
                    index=i,
                )
            )
            require(
                len(pins) <= 64
                and sum(v["rows"] for v in pins) <= LIMITS["rows"]
                and sum(v["bytes"] for v in pins) <= LIMITS["bytes"],
                "run cap",
            )
            for c, parts in page["rows"].items():
                if pre:
                    require((day, c) not in orders, "duplicate order")
                    orders[day, c] = intent(day, c, roster[day][c]["amounts"], parts)
                else:
                    require((day, c) not in frames, "duplicate frame")
                    frames[day, c] = books(day, c, parts)
        require(pilot_sha is not None, "first day pins")
        if pre:
            for a in oof._load(m.ROOT / "prior.json", proof["prior.json"])["data"][
                "orders"
            ]:
                k = a["day"], a["code"]
                require(k not in orders, "old key overlap")
                orders[k] = a
            require(
                set(orders) == {(dt, c) for dt in DAYS for c in roster[dt]},
                "all orders",
            )
            for dt in DAYS:
                for arm in w.ARMS:
                    require(
                        sum(
                            a["intents"][arm]["reserve"] or 0
                            for a in orders.values()
                            if a["day"] == dt and arm in a["intents"]
                        )
                        <= w.CASH * 10**7,
                        "arm reserve",
                    )
            prior_sha = commit(
                "prior",
                admit,
                {"orders": [orders[k] for k in sorted(orders)], "pins": list(pins)},
                mode != "pre",
            )
            if mode == "pre":
                return prior_sha
    for a, b in old_eight(rp, roster, keys, proof):
        k = a["day"], a["code"]
        require(k not in frames and a == orders[k], "legacy")
        frames[k] = b
    require(
        set(frames) == set(orders) and len(pins) == len(plans), "paired denominator"
    )
    details, metrics = report(rp, orders, roster, frames)
    detail_sha = commit("details", prior_sha, details, verify)
    summary = dict(
        **metrics,
        gate=admit,
        prior=prior_sha,
        details=detail_sha,
        pages=pins,
        trial=m.TRIAL,
        additional_execution_trials=0,
        formal_days=0,
        signal_available=None,
        old_inventory=None,
        original_order=None,
        exchange_cage=None,
        price_band_lock=None,
    )
    return commit("summary", admit, summary, verify)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=["gate", "pre1", "pre", "post1", "post", "verify"])
    cli.add_argument("--admit-sha")
    args = cli.parse_args()
    print(run(args.mode, args.admit_sha))
