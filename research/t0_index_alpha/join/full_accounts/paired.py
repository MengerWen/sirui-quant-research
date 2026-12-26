"""One development calendar, independent continuous states, signed per-leg execution."""

import math
import re
from dataclasses import asdict
from functools import lru_cache

from research.t0_index_alpha.ledger.continuous import Continuous

from research.t0_index_alpha import capacity
from research.t0_index_alpha.capacity import projection
from research.t0_index_alpha.ledger import events, run, terminal

from ..obligations import TargetOrders
from ..reconcile import read, require
from ..relay_check.__main__ import checkpoint
from ..score_accounts import bridge
from .evidence import regime

KEYS = {"off": "C", "D4b": "D", "B0": "B", "new": "T"}
ARMS = tuple(KEYS)
PAIRS = (("new", "off"), ("new", "D4b"), ("new", "B0"), ("D4b", "off"), ("B0", "off"))
CAPITAL = 100_000_000


def seal(s):
    require(isinstance(s, str) and re.fullmatch("[0-9a-f]{64}", s), "missing SHA256")
    return s


def load(path, pin):
    return read(path, seal(pin))


def unique_stocks(day, rows):
    out = {}
    for exchange, code, value in rows:
        k = capacity._exchange_stock((exchange, code), day)
        require(k not in out, "security key")
        out[k] = value
    return out


def market(day, root, stamp):
    d = str(day)
    info = load(root / "prior" / f"{d}.json", stamp["prior"])
    projection.bind(day, info)
    targets = unique_stocks(day, info["targets"])
    require(targets and info["index"] == "932000.INDX", "stock universe")
    require(
        seal(info["roster_sha256"]) == run.digest(sorted(targets)), "roster binding"
    )
    require(
        type(info["start_ns"]) is int and events.window(info["start_ns"]),
        "opening clock",
    )

    @lru_cache(maxsize=1)
    def end():
        obj = load(root / "end" / f"{d}.json", stamp["end"])
        require(obj["date"] == d, "end date")
        marks = unique_stocks(day, obj["marks"])
        require(
            all(
                type(v) in (int, float) and math.isfinite(v) and v > 0
                for v in marks.values()
            ),
            "closing marks",
        )
        return {code: v for (_, code), v in marks.items()}, obj.get(
            "index_total_return_bp"
        )

    return info, targets, end


def driver(day, arm, folder, record, info, targets, end):
    d = str(day)
    pre = load(folder / "pre" / f"{d}.json", record["pre"])
    require(
        pre["date"] == d
        and pre["arm"] == arm
        and pre["complete"] is True
        and pre["roster_sha256"] == info["roster_sha256"],
        "incomplete plan",
    )
    orders = [events.Intent(**row) for row in pre["intents"]]
    require(orders == sorted(orders, key=events.priority), "order sequence")
    for i in orders:
        require(
            not events.validate(i, d)
            and i.decision_ns >= info["start_ns"]
            and not i.passive
            and (arm != "off" or i.kind == "base"),
            "intent evidence",
        )
        require(
            0 < i.source_received_ns <= i.feature_available_ns <= i.decision_ns, "clock"
        )
        seal(i.source_hash)
        require(
            capacity._exchange_stock((i.exchange, i.code), day) in targets,
            "unlisted intent",
        )

    def drive(q, release):
        require(
            release.code_day == day and set(release.members) <= targets.keys(),
            "target coverage",
        )
        writer = TargetOrders(q, targets)
        post = load(folder / "post" / f"{d}.json", record["post"])
        require(post["date"] == d and post["arm"] == arm, "post identity")
        tapes = dict(post["orders"])

        def execute(i):
            if i.order_id not in tapes:
                raise ValueError("missing order receipt")
            item = tapes.pop(i.order_id)
            require(item["intent_sha256"] == run.digest(asdict(i)), "receipt key")
            data = dict(item["tape"])
            data["fills"] = tuple(events.Print(**r) for r in data["fills"])
            return events.Tape(**data)

        for i in orders:
            result = writer.send(i, execute)
            require(result["sent"] or result["reject"], "admission")
        require(not tapes, "extra order receipt")
        return end()[0]

    return drive


def metrics(m, index_bp):
    pnl = m["close_nav"] - m["prev_nav"] - m["net_external_flow"]
    require(
        abs(pnl - 10000 * m["daily_total_net_bp"]) < 1e-6
        and abs(
            pnl
            - (
                m["hold_pnl"]
                + m["trade_gross"]
                - m["stock_fees"]
                + m["futures_gross"]
                - m["futures_fee"]
            )
        )
        < 1e-6,
        "account bridge",
    )
    if index_bp is not None:
        require(
            type(index_bp) in (int, float) and math.isfinite(index_bp), "index return"
        )
    return dict(
        m,
        basis_net_rmb=m.get("im", {}).get("basis_net"),
        relative_index_prev_bp=None
        if index_bp is None
        else m["prev_nav_bp"] - index_bp,
        relative_index_fixed_bp=None
        if index_bp is None
        else m["daily_total_net_bp"] - m["prev_nav"] * index_bp / CAPITAL,
    )


def compare_accounts(
    flows, source, manifest, available, revision, days, *, root, on_commit=None
):
    """A missing arm stops only its own chain. Invalid signatures are never skipped."""
    previous = {}
    scope = run.digest(
        [manifest["ownership_sha256"], manifest["calendar"], manifest["axis"]]
    )
    blocked = {}
    output = {}
    for day in days:
        d = str(day)
        stamp = manifest["days"][d]
        m = {}
        marked = {}
        benchmark = None
        if stamp is None or not stamp.get("prior") or not stamp.get("end"):
            for arm in ARMS:
                blocked.setdefault(arm, [d, "daily_reference_or_terminal"])
        if len(blocked) < 4:
            active = available(day)
            info, targets, end = market(day, source, stamp)
            for arm in ARMS:
                if arm in blocked:
                    continue
                if arm not in active:
                    blocked[arm] = [d, "opening"]
                    continue
                item = stamp["arms"].get(arm)
                if not item or not item.get("pre") or not item.get("post"):
                    blocked[arm] = [d, "plan_or_receipt"]
                    continue
                drive = driver(day, arm, source / arm, item, info, targets, end)
                pin = run.digest([revision, d, arm, stamp])
                commit = flows[arm].run_day(day, info["start_ns"], pin, drive)
                if on_commit:
                    on_commit(arm, commit)
                close, index_bp = end()
                benchmark = {"date": d, "name": "CSI2000", "bp": index_bp}
                prior = previous.get(arm)
                packet = active[arm]
                evidence = {
                    "date": d,
                    "arm": KEYS[arm],
                    "scope": scope,
                    "close": close,
                    "predecessor": None
                    if prior is None
                    else [prior["date"], prior["pin"]],
                    "actions": {r["stock"][1]: r.get("action") for r in packet["rows"]},
                    "limit_up": {
                        r["stock"][1]: r.get("limit_up") for r in packet["rows"]
                    },
                }
                body = read(root / arm / f"{d}.json", body_sha=commit["sha256"])
                require(
                    packet["day"] == d and body["opening_sha256"] == packet["pin"],
                    "opening key",
                )
                row = terminal.mark_day(
                    d,
                    {"body": body, "sha256": commit["sha256"]},
                    commit["sha256"],
                    evidence,
                    previous=prior,
                )
                if row is None:
                    blocked[arm] = [d, "terminal_evidence"]
                    continue
                marked[KEYS[arm]] = previous[arm] = row
                m[arm] = metrics(commit["metrics"], index_bp)
        pairs = {
            f"{x}_minus_{y}": bridge(m[x], m[y]) if x in m and y in m else None
            for x, y in PAIRS
        }
        comparison = terminal.compare_accounts(d, marked, index=benchmark)
        for arm in ARMS[:-1]:
            diff = comparison["pairs"]["T-" + KEYS[arm]]
            pair = pairs["new_minus_" + arm]
            require(
                (diff is None and pair is None)
                or (
                    diff is not None
                    and pair is not None
                    and abs(diff["pnl_gap"] - pair["net_rmb"]) < 1e-6
                    and abs((diff["fixed_gap_bp"] - pair["fixed_bp"]) * 10000) < 1e-6
                    and abs(diff["rate_component"] - pair["return_effect_rmb"]) < 1e-6
                    and abs(diff["opening_component"] - pair["capital_effect_rmb"])
                    < 1e-6
                ),
                "terminal bridge",
            )
        output[d] = {
            "terminal": {
                key: {k: v for k, v in value.items() if k != "pin"}
                for key, value in marked.items()
            },
            "comparison": comparison,
            "regime": regime(d),
            "metrics": m,
            "blocked": dict(blocked),
            "pairs": pairs,
        }
    return output


def totals(days):
    groups = {}
    for day in days.values():
        for label in ("all", day["regime"]):
            groups.setdefault(label, []).append(day)
    out = {}
    for label, group in groups.items():
        comparisons = {}
        for x, y in PAIRS:
            k = f"{x}_minus_{y}"
            valid = [v["pairs"][k] for v in group if v["pairs"][k] is not None]
            comparisons[k] = {
                "covered": len(valid),
                "mean_fixed_bp": math.fsum(p["fixed_bp"] for p in valid) / len(group)
                if len(valid) == len(group)
                else None,
            }
        out[label] = {"days": len(group), "pairs": comparisons}
    return out


def replay(source, sha, root, revision, *, synthetic=False, n=308, on_commit=None):
    manifest = load(source / "manifest.json", sha)
    require(
        manifest["calendar"] == projection.CALENDAR
        and manifest["axis"] == projection.AXIS
        and manifest["synthetic"] is synthetic
        and sorted(manifest["days"]) == list(map(str, projection.DAYS))
        and manifest["arms"] == list(ARMS)
        and manifest["fees_ppm"] == [90, 590]
        and manifest["capital"] == CAPITAL
        and 1 <= n <= 308
        and (synthetic or n == 308),
        "input contract",
    )
    ownership = manifest["ownership"]
    config = {
        "revision": revision,
        "sha": sha,
        "synthetic": synthetic,
        "axis": projection.AXIS,
    }
    root.mkdir(parents=True, exist_ok=True)
    checkpoint(root / "identity.json", config, lambda: {"arms": list(ARMS)})
    pins = manifest["capacity_sha256"]
    if isinstance(pins, dict):
        require(set(pins) == set(ARMS), "capacity arms")
        folders = {arm: source / arm / "capacity" for arm in ARMS}
    else:
        folders = dict.fromkeys(ARMS, source / "shared")
        pins = dict.fromkeys(ARMS, pins)
    flows = {
        arm: Continuous(
            folders[arm],
            seal(pins[arm]),
            ownership=ownership,
            ownership_pin=seal(manifest["ownership_sha256"]),
            revision=run.digest([config, arm]),
            output=root / arm,
            enabled=arm != "off",
        )
        for arm in ARMS
    }
    # Per-account settlement and sellable evidence may differ after the first session.
    # All exogenous market inputs must still match.
    manifests = {}
    for arm, folder in folders.items():
        if folder not in manifests:
            manifests[folder] = projection.sources(folder, pins[arm])[0]

    def available(day):
        d = str(day)
        common = None
        active = {}
        for folder, records in manifests.items():
            rec = records[d]
            if not rec or not rec.get("opening_sha256"):
                continue
            packet = projection.document(
                folder / "opening" / (d + ".json"), rec["opening_sha256"]
            )
            active[folder] = {
                "day": packet["day"],
                "rows": packet["rows"],
                "pin": rec["opening_sha256"],
            }
            if len(manifests) == 1:
                continue
            for row in packet["rows"]:
                row.pop("sellable", None)
            if day != projection.DAYS[0]:
                packet.pop("ledger", None)
                packet["proofs"].pop("settlement", None)
            packet["proofs"].pop("sellable", None)
            shared = run.digest([packet, rec["key_sha"], rec["column_sha"]])
            require(common in (None, shared), "opening drift")
            common = shared
        return {arm: active[path] for arm, path in folders.items() if path in active}

    rows = compare_accounts(
        flows,
        source,
        manifest,
        available,
        revision,
        projection.DAYS[:n],
        root=root,
        on_commit=on_commit,
    )
    return {
        "days": rows,
        "groups": totals(rows),
        "formal_days": 0,
        "synthetic": synthetic,
        "trading_eligible": False,
    }
