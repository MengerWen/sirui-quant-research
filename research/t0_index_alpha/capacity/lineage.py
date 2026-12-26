"""Pinned prior-day diagnostics. No market IO, ranking, or settlement."""

import argparse
import json
import re
from collections import Counter
from datetime import date
from decimal import Decimal
from importlib.resources import files
from pathlib import Path

from . import _exchange_stock
from .day_source import _EVENT_BLOBS, INDEX, _unique, commit_bytes, encode
from .evidence import PINS as HISTORICAL
from .projection import CALENDAR, DAYS, PREV, bounded, document, sha
from .stream import PROOFS

SCHEMA = "capacity.lineage.v1"
SIGNATURE = "f796653e8620e566f17c0783590aa1bdfa6ac0b0eabbf4cee643ca9114e8eb2f"
PINS = {
    "capacity-w16": "5f969743705009c76d0b03baad1148598dcfa2297ffd0a5c1b7ac57d510b49d8",
    "join-w16": "b928c55905b9d50afb3ed5ab0f5d3f3dceecda9d78f89b00f25c4ea6552ed9bb",
    "model-w22": "bc2b73c2bf557e83a2ddd889ed42e1ca5f866e266a121083451527ce64158536",
}
AXIS = {str(day): str(PREV[day]) for day in DAYS}
SQUEEZE = [d for d in AXIS if "2024-09-24" <= d <= "2024-10-15"]
SOURCES = ("range", "dictionary", "seed", "sdk")
STATES = ("positive", "zero", "null", "no_row", "no_day")
SEED = "2024-06-28"
CONFLICT = "2025-06-16"


def require(ok, what):
    if not ok:
        raise ValueError(what)


def plan():
    return {
        "schema": SCHEMA,
        "signature": SIGNATURE,
        "index": INDEX,
        "pins": PINS,
        "script": sha(
            files(__package__)
            .joinpath("lineage.py")
            .read_bytes()
            .replace(b"\r\n", b"\n")
        ),
        "calendar": CALENDAR,
        "axis": AXIS,
        "squeeze": SQUEEZE,
        "sources": list(SOURCES),
        "purpose": "engineering",
        "cutoff": "2025-09-30",
        "workers": 1,
        "slices": [
            "coverage",
            "overlap",
            "states",
            "event_bridge",
            "conflict",
            "missing",
        ],
    }


def parents(root):
    assignment = json.loads(
        bounded(root / "successor21.json", 1 << 20).read_bytes(),
        object_pairs_hook=_unique,
    )
    (task,) = [
        t
        for t in assignment["shift_left"]
        if t["key"] == "capacity" and t["revision"] == "w17"
    ]
    contract = task["contract"]
    require(
        task["signature"] == SIGNATURE
        and sha(encode(contract))
        == "5c5753a3282d1c9ba2e76332736f172064b1f4b7dfed4639ccf244797754b8a2"
        and contract["inputs"] | contract["deps"] == PINS,
        "assignment",
    )
    seals = {k: document(root / f"{k}-verified.json", pin) for k, pin in PINS.items()}
    a, b, c = (seals[k] for k in PINS)
    # Pinned controller receipts bind each local, development-only child path.
    v, j, m = (document(Path(x["source"]), x["digest"]) for x in (a, b, c))
    require(v["calendar"] == j["source_pins"]["calendar"] == CALENDAR, "calendar")
    require(
        j["source_pins"]["seals"]["capacity"]
        == m["capacity_w16"]
        == PINS["capacity-w16"],
        "parent",
    )
    require(j["source_pins"]["seals"]["model"] == PINS["model-w22"], "model seal")
    require(
        j["source_coverage"] == b["coverage"] and not b["coverage"]["missing"], "join"
    )
    require(m["summary"]["identity"]["dates"] == list(AXIS), "model axis")
    require(a["dev_windows"] == v["dev_windows"] and a["seed"] == v["seed"], "archive")
    f = "capacity-w15-verified.json"
    parent = document(root / f, v["receipts"][f])
    require(parent["digest"] == v["w15"], "capacity parent")
    w = document(Path(parent["source"]), v["w15"])
    return a, b, c, w, m["summary"], {k: x["digest"] for k, x in seals.items()}


def sdk_stats(root, cache):
    result = {}
    for wave in (7, 8):
        name = f"capacity-w{wave}-aggregate"
        data = document(root / f"{name}.json", HISTORICAL[name])["compare"]
        for item in data["sources" if wave == 7 else "days"]:
            meta = item["weights"] if wave == 7 else item
            q = item["daily_check" if wave == 7 else "quality"]
            d = q["snapshot"]
            require(
                d not in result
                and d
                == meta["request_start"]
                == meta["request_end"]
                == meta["response_date"],
                "SDK day",
            )
            pin = meta["sha256" if wave == 7 else "weight_sha256"]
            require(
                pin == cache[d]["sha256"]
                and not q["duplicates"]
                and not q["invalid_codes"],
                "SDK identity",
            )
            result[d] = {
                k: {
                    field: x[field]
                    for field in ("rows", "positive", "zero", "finite_sum")
                }
                for k, x in q["markets"].items()
                if k in ("shsz", "other")
            }
            for k, x in result[d].items():
                require(
                    not q["markets"][k]["invalid"] and not q["markets"][k]["negative"],
                    "SDK quality",
                )
                x["null"] = x["rows"] - x["positive"] - x["zero"]
    require(result.keys() == cache.keys(), "SDK coverage")
    return result


def distribution(parts):
    rows = sum(x["rows"] for x in parts)
    zero = sum(x["zero"] for x in parts)
    null = sum(x["null"] for x in parts)
    require(rows >= zero + null >= 0, "weights")
    return {
        "rows": rows,
        "positive": rows - zero - null,
        "zero": zero,
        "null": null,
        "finite_sum": str(sum(Decimal(x["sum"]) for x in parts)),
    }


def catalog(a, w, m, sdk):
    # Each object is separately addressable. Nothing is merged by symbol.
    tables = {d: {} for d in AXIS.values()}
    for tag, x in a["dev_windows"].items():
        days = [d for d in tables if x["lo"] <= d <= x["hi"]]
        require(
            days
            and days[0] == x["lo"]
            and days[-1] == x["hi"]
            and len(days) == x["days"],
            "interval",
        )
        for d in days:
            require("range" not in tables[d], "overlap")
            tables[d]["range"] = {
                "window": tag,
                "file": x["file"],
                "sha256": x["payload"],
                "xz_sha256": x["xz"],
            }
    for x in w["events"]:
        d = x["day"]
        require(
            _EVENT_BLOBS[d] == x["blob"] and not x["negative"] and not x["non_shsz"],
            "dictionary",
        )
        tables[d]["dictionary"] = {
            "blob": x["blob"],
            "file": w["archive"].format(day=d),
            "shsz": {
                "rows": x["count"],
                "zero": x["zero"],
                "positive": x["count"] - x["zero"],
                "null": 0,
                "finite_sum": x["total"],
            },
        }
    seed = a["seed"]
    require(seed["date"] == SEED and seed["api"] == "index_weights", "seed")
    tables[SEED]["seed"] = {
        "file": seed["file"],
        "sha256": seed["payload_sha256"],
        "xz_sha256": seed["compressed_sha256"],
    }
    for d, x in w["sdk"].items():
        tables[d]["sdk"] = dict(sha256=x["sha256"], location=x["location"], **sdk[d])
    for d, src in m["sources"].items():
        k = src["source"]
        require(k in tables[d] and k != "sdk", "model source")
        stats = distribution([src["XSHE"], src["XSHG"]])
        if k == "dictionary":
            require(tables[d][k]["shsz"] == stats, "dictionary statistics")
        tables[d][k].update(
            shsz=stats,
            other=distribution([src["BJSE"]]),
            by_exchange={x: src[x] for x in ("XSHE", "XSHG", "BJSE")},
        )
        if "dictionary_max_abs" in src:
            tables[d][k]["dictionary_max_abs"] = src["dictionary_max_abs"]
    return tables


def head_states(item):
    # These are model partition occurrences, never stock counts or a trading mask.
    result = {}
    for key, parts in item["cells"].items():
        counts = Counter()
        for values in parts:
            n = values[len(STATES)]
            require(
                sum(values[: len(STATES)]) == n
                and all(type(x) is int and x >= 0 for x in values[:6]),
                "partition",
            )
            counts.update(dict(zip(STATES, values[: len(STATES)], strict=True)))
        result[key] = dict(counts)
    return result


def daily_rows(tables, events, model, links):
    require(
        set(model["daily"]) == AXIS.keys() and model["fields"][:6] == [*STATES, "n"],
        "exposure axis",
    )
    require(
        all(AXIS[d] == p for p, d in events.items())
        and events.get(SEED) == str(DAYS[0]),
        "event predecessor",
    )
    daily = {}
    last = None
    for day, prior in AXIS.items():
        choices = tables[prior]
        item = model["daily"][day]
        src = item["source"]
        require(
            item["prior"] == prior
            and src == model["sources"].get(prior, {}).get("source", "no_day"),
            "prior",
        )
        require(
            (src == "no_day" and not (choices.keys() - {"sdk"})) or src in choices,
            "selection",
        )
        action = "carry_requires_settlement"
        if prior in events:
            last = prior
            action = "initialize_candidate" if prior == SEED else "rebalance_candidate"
        link = links.get(day)
        require(link is None or link["previous"] == prior, "reference day")
        daily[day] = {
            "prior": prior,
            "versions": choices,
            "model_source": src,
            "event_step": action,
            "last_candidate_reference": last,
            "price_reference": link,
            "conflict": prior == CONFLICT,
            "strict": False,
            "sellable": None,
            "model_occurrences": head_states(item),
        }
    return daily


def reconcile(rows, a, b, c):
    sets = {
        name: {d for d, x in rows.items() if name in x["versions"]} for name in SOURCES
    }
    capacity = sets["range"] | sets["dictionary"] | sets["sdk"]
    model = {d for d, x in rows.items() if x["model_source"] != "no_day"}
    join = capacity | sets["seed"]
    counts = {
        "local": len(capacity),
        "server": len(model),
        "both": len(model & capacity),
        "union_dates_only": len(join),
    }
    for key, days in (("sdk_only", capacity - model), ("seed_only", model - capacity)):
        counts[key] = {AXIS[d]: d for d in sorted(days)}
    require(
        counts == c["coverage"] and len(capacity) == a["coverage"]["combined"],
        "lineage",
    )
    require(
        len(join) == b["coverage"]["unique_prior"]
        and len(rows) - len(join) == b["coverage"]["unknown_days"],
        "union",
    )
    for key, dates in sets.items():
        totals = Counter()
        for day in dates:
            x = rows[day]["versions"][key]
            totals.update({k: x["shsz"][k] for k in ("zero", "positive", "null")})
            totals["other"] += x.get("other", {}).get("rows", 0)
        signed = b["coverage"]["sources"][key]
        require(
            len(dates) == signed["days"] and totals == Counter(signed["rows"]),
            "join rows " + key,
        )
    return {
        "counts": counts,
        "sets": {
            k: sorted(s)
            for k, s in {
                **sets,
                "capacity": capacity,
                "model": model,
                "join": join,
                "unknown": rows.keys() - join,
            }.items()
        },
        "overlaps": dict(
            Counter("+".join(sorted(x["versions"])) or "none" for x in rows.values())
        ),
    }


def bridge(rows, coverage):
    unknown = set(coverage["sets"]["unknown"])
    extra = coverage["counts"]["sdk_only"]
    candidates = {
        d: x["prior"]
        for d, x in rows.items()
        if x["event_step"] != "carry_requires_settlement"
    }
    missing_events = [d for d in candidates if d in unknown]
    buckets = []
    # Non-overlapping work on existing day sets. Increment is conditional on successful proof.
    for name, dates in (
        ("missing_event_reference", missing_events),
        ("missing_squeeze", set(SQUEEZE) & unknown - set(missing_events)),
        ("other_missing", unknown - set(SQUEEZE) - set(missing_events)),
    ):
        buckets.append(
            {
                "task": name,
                "increment_if_verified": len(dates),
                "dates": {d: AXIS[d] for d in sorted(dates)},
            }
        )
    require(
        sum(x["increment_if_verified"] for x in buckets) == len(unknown),
        "unique requests",
    )
    return {
        "verified_increment_over_model_dates_only": extra,
        "event_span_days_if_all_prior_steps_verified": {
            d: sum(row["last_candidate_reference"] == p for row in rows.values())
            for d, p in candidates.items()
        },
        "independent_evidence": {
            "sdk_cache": "wenjie read_day(fetch=None, archive=False) only with lease. Check day and SHA. Separate five-date sensitivity, not same vintage.",
            "monthly": "Obtain 8 separately dated releases plus seed clock, reference closes and independent issued membership. Verify unchanged-member share changes. Six range comparators do not substitute.",
            "continuous": "One initial settlement, daily fills, no-event proof or actions and receivables, remaining locks, cash, margin and old lots by arm. Never reset. Missing bridge invalidates later actual state pending reconciliation.",
            "clock": "Require publication, effectiveness and actual receipt before use. Track computation completion independently. No backfill by retrieval time.",
            "l1": "Only approved single date gateway and minimum fields. Split before transfer. No range, OFFSET or unbounded code resolution. Keep provider, schema, date, page bounds, row counts and payload SHA. No raw export.",
            "l2_if_needed": "QueryPlan.for_research shared 2 slots, at most two resident pages. Start 80 codes, target 800k rows or 48 MiB, max 512 codes. At 1M rows or 64 MiB discard and bisect, single code needs narrower time. 120s timeout fails.",
            "rq_if_authorized": "Native single day index_weights_ex only after boundary, owner, quota and timing checks. Serial <=625000 B/s, reserve 2 MiB per request. No unbounded membership or monthly API. No automatic retries.",
        },
        "squeeze_sdk_only": {p: d for p, d in extra.items() if d in SQUEEZE},
        "missing_by_conditional_increment": sorted(
            buckets, key=lambda x: -x["increment_if_verified"]
        ),
        "event_candidates": candidates,
        "event_only_inputs": {
            d: {
                "prior": p,
                "monthly": "candidate_no_clock" if p == SEED else "not_proven",
                "daily_comparator": "range" in rows[d]["versions"],
            }
            for d, p in candidates.items()
        },
        "daily_requires": list(PROOFS)
        + [
            "original_code",
            "unit",
            "published",
            "effective",
            "received_at_decision",
            "fills_and_fees",
            "old_lots_and_locks",
            "pending_repair",
            "buyback_reserve",
            "terminal_value",
        ],
        "verified_access": {
            "signed_sdk_dates": len(extra),
            "additional_squeeze_dates": sum(d in SQUEEZE for d in extra.values()),
            "prior_reference_pairs": sorted(
                d for d, row in rows.items() if row["price_reference"] is not None
            ),
            "additional_formal_days": 0,
            "requests_made": 0,
        },
        "carry_rules": {
            "initialize": "On first date only, reconcile signed actual shares, unsettled claims and cash to 1e8. Weight is never ownership.",
            "rebalance": "Require independent effective changes and as-of complete release plus price basis. Log gaps and retry unfilled deltas. No future roster or weights.",
            "drift": "Keep target quantity between confirmed events. Apply dated cash dividends, tax, splits, fractional rights, transfers, retirement and fills to actual state. Prev-close discrepancy alone cannot authorize adjustment.",
            "eligibility": "Require current settlement, halts, listing, bands, fee and lot rules. Reconcile open orders, repairs and reserved cash with the sole ledger. Unknown inputs stay unknown.",
            "no_bridge": "No certified carry across a gap without independent reconciliation. Span lengths are not incremental confirmed coverage.",
        },
        "strict_days": 0,
        "terminal_value": None,
        "orderable": None,
        "reopen": "Independent PIT releases and actions, certified prior ledger and daily sellable proof. Recompute each arm separately.",
    }


def build(root):
    a, b, c, w, m, children = parents(root)
    tables = catalog(a, w, m, sdk_stats(root, w["sdk"]))
    rows = daily_rows(tables, a["event_proxy"]["candidates"], m, w["verified_links"])
    coverage = reconcile(rows, a, b, c)
    require(len(SQUEEZE) == m["days"]["2024_0924_1015_squeeze"], "regime")
    return {
        "plan": plan(),
        "children": children,
        "model_parts": m["parts"],
        "reads": {
            "range_dir": "reports/2026-11/2026-11-13-csi2000-membership-weight-audit",
            "seed_dir": "reports/2026-11/2026-11-12-baseline-base-position-events",
            "join_commit": b["revision"],
            "model_commit": c["revision"],
            "join_days_pin": b["days_digest"],
        },
        "days": rows,
        "coverage": coverage,
        "bridge": bridge(rows, coverage),
        "squeeze": {
            d: {
                "prior": AXIS[d],
                "versions": sorted(rows[d]["versions"]),
                "model": rows[d]["model_source"],
            }
            for d in SQUEEZE
        },
        "conflict": dict(
            prior=CONFLICT,
            decision=next(d for d, p in AXIS.items() if p == CONFLICT),
            changed=a["changed_from_signed_w7"],
            **a["june16"],
        ),
    }


def load_for_join(path: Path, expected_sha256: str):
    return _checked_days(document(path, expected_sha256))


def _checked_days(report):
    require(
        report["plan"] == plan() and list(report["days"]) == list(AXIS),
        "catalog contract",
    )
    # Historical exposure cells and reference audits must never enter the decision-facing view.
    fields = ("prior", "versions", "event_step", "conflict", "strict", "sellable")
    return {d: {k: x[k] for k in fields} for d, x in report["days"].items()}


def select(days, day: date, source: str):
    """Return exactly one diagnostic locator. The model choice is audit-only."""
    require(type(day) is date and day in PREV and source in SOURCES, "day/source")
    row = days[str(day)]
    prior = str(PREV[day])
    require(
        row["prior"] == prior and row["strict"] is False and row["sellable"] is None,
        "day binding",
    )
    version = row["versions"].get(source)
    return {
        "decision": str(day),
        "prior": prior,
        "source": source,
        "locator": version,
        "status": "no_day" if version is None else "diagnostic_only",
        "event_step": row["event_step"],
        "conflict": row["conflict"],
        "strict": False,
        "sellable": None,
    }


def lookup(days, day, source, archive, stock):
    """archive must be join.relay_days.weights.archive()[0], independently verified."""
    choice = select(days, day, source)
    if stock[0] == "BJSE":
        require(re.fullmatch(r"[0-9]{6}", stock[1]), "BJSE code")
    else:
        _exchange_stock(stock, PREV[day])
    table = archive[source].get(choice["prior"])
    if choice["status"] == "no_day":
        require(table is None, "unregistered table")
        return "no_day", None
    require(table, "missing signed table")
    if stock not in table:
        return "no_row", None
    value = table[stock]
    if value is None:
        return "null", None
    require(
        isinstance(value, Decimal) and value.is_finite() and 0 <= value <= 1, "weight"
    )
    return ("zero" if value == 0 else "positive"), value


def publish(root, output, plan_only=False, reuse=None):
    output.mkdir(parents=True, exist_ok=True)

    def put(name, value):
        path = output / name
        require(not path.is_symlink(), "symlink")
        data = encode(value)
        commit_bytes(path, data)
        return sha(data)

    manifest = put("plan.json", plan())
    if plan_only:
        return {"plan": manifest}
    path = output / "lineage.json"
    if reuse is None:
        digest = put(path.name, build(root))
    else:
        digest = reuse
    content = document(path, digest)
    days = _checked_days(content)
    for day in DAYS:
        for source in SOURCES:
            select(days, day, source)
    return {
        "plan": manifest,
        "sha256": digest,
        "days": len(days),
        "coverage": content["coverage"]["counts"],
        "squeeze": content["bridge"]["squeeze_sdk_only"],
        "strict_days": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan-only", action="store_true")
    mode.add_argument("--reuse-sha256")
    args = parser.parse_args()
    print(
        encode(
            publish(args.receipts, args.output, args.plan_only, args.reuse_sha256)
        ).decode()
    )
