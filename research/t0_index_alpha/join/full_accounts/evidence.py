"""Read each external receipt once. A date match never certifies an inventory."""

import math
from collections import Counter
from pathlib import Path

from research.t0_index_alpha.capacity import projection

from ..reconcile import read, require
from ..relay_days import weights as w

PINS = {
    "join-w17": "d5a1ed3d591d35282d6b59dcf389a4356e49e102b13838f6347267d144e4d238",
    "join-w14": "83462b49687669bb4e37c33ba33685ac05c36138ae76d1df452bd2c385abaa8e",
    "ledger-w7": "52785c5cc7866c8eca83f7a8557bd54c5c418d1da3b350acc3f6774c8ca8e776",
    "model-w24": "6ac952f9b0658b6794eb9faf9246c23d1d7960793e058a1996707bd2eaf437a3",
    "model-w26": "76cc2e13b84c596753eca24e26c53bb581588add0059a3cf5cb70050e14cafdb",
    "capacity-w16": "5f969743705009c76d0b03baad1148598dcfa2297ffd0a5c1b7ac57d510b49d8",
    "base-w15": "b3548fbc227eae225324ae9e43f1897b4c3519b4099ce50c04e8510780bd3ab4",
    "capacity-w15": "4c5571248007746a840ee2583b9ac1c9f1348c64d717e2dafb8d17a0179b0ae8",
}
FOUR = ("2024-12-16", "2024-12-17", "2024-12-20", "2024-12-25")
ENDPOINTS = {
    "2024-09-23": "2024Q3_grind_down",
    "2024-10-15": "2024_0924_1015_squeeze",
    "2024-12-31": "2024Q4_post_squeeze",
    "2025-01-31": "2025_01_smallcap_stampede",
    "2025-03-31": "2025_02_03_rebound",
    "2025-09-30": "2025Q2_Q3_steady",
}
LABELS = {"B": "B0", "D": "D4b", "T": "new"}


def regime(key):
    return next(name for end, name in ENDPOINTS.items() if key <= end)


def verify_slice(row, group):
    require(row["account_net"] is None, "overstated account coverage")
    t = dict(row["totals"])
    group = dict(group)
    if t["exit_filled"] == 0:
        t.setdefault("exit_gross_fen", 0)
    if t["pending_shares"] == 0:
        t.setdefault("pending_cost_yuan", 0)
    if t["entry_filled"] == 0:
        group.setdefault("conditional_cash_delta_yuan", 0)
    if t["exit_filled"] == 0:
        group.setdefault("closed_or_partial_realized_yuan", 0)
    require(
        t["keys"] == t["covered_keys"] + t["outside_keys"],
        "overstated coverage",
    )
    require(
        t["submitted_shares"]
        == t["entry_filled"] + t["entry_limit_loss"] + t["entry_depth_loss"]
        and t["entry_filled"] == t["exit_filled"] + t["pending_shares"],
        "share identity",
    )
    gross = t["exit_gross_fen"] - t["entry_gross_fen"]
    cash = gross / 100 - (t["entry_fee_1e7"] + t["exit_fee_1e7"]) / 1e7

    def close(x, y):
        return math.isclose(x, y, abs_tol=1e-6, rel_tol=0)

    require(
        t["entry_fee_1e7"] == 9 * t["entry_gross_fen"]
        and t["exit_fee_1e7"] == 59 * t["exit_gross_fen"],
        "fee scale",
    )
    require(
        close(cash, group["conditional_cash_delta_yuan"])
        and close(
            cash + t["pending_cost_yuan"], group["closed_or_partial_realized_yuan"]
        ),
        "pending cost bridge",
    )
    return {
        **{
            k: t[k]
            for k in (
                "keys",
                "covered_keys",
                "outside_keys",
                "submitted_shares",
                "entry_filled",
                "exit_filled",
                "pending_shares",
                "pending_cost_yuan",
            )
        },
        "entry_fee_1e7": t["entry_fee_1e7"],
        "exit_fee_1e7": t["exit_fee_1e7"],
        "conditional_cash_yuan": cash,
        "conditional_matched_yuan": group["closed_or_partial_realized_yuan"],
        "terminal_value": None,
        "account_net": None,
    }


MODELS = {
    26: (
        "38373969e07c7bb10e188379e96dda6f7dbd5571",
        "f056294958705af15f00af41edd8df3a19792b39d2c95615322a74570f4d28ab",
    ),
    27: (
        "f9f55f3650d2b913fb3010be91a137f00cdbba44",
        "449349e1c5258c422d84c9d3076259f7dfe9525d217d24d4c3ba3e0e6adc419b",
    ),
}


def probe(proxy, digest):
    wave = proxy.get("wave")
    require(
        wave in MODELS
        and MODELS[wave] == (proxy.get("revision"), digest)
        and proxy["work"] == "t0-index-alpha-20261226"
        and proxy["formal_days"] == 0
        and proxy["trading_eligible"] is False,
        "unrecognized model receipt",
    )
    s = proxy["summary"]
    require(
        all(
            s[k] is None
            for k in ("old_inventory", "signal_available", "original_order")
        )
        and ("allocation" in proxy) == (wave == 26)
        and ("decomposition" in proxy) == (wave == 27),
        "incompatible evidence",
    )
    if wave == 27:
        from .expanded import expanded

        return expanded(proxy)
    require(
        s["fixed_keys"] == 8
        and len(s["pages"]) == 16
        and proxy["coverage"]
        == {
            "union": 209,
            "with_pre_and_post": 8,
            "outside": 201,
            "arm_exposures_overlap": True,
        },
        "subset coverage",
    )
    return subset(proxy)


def subset(proxy):
    """Validate a sealed four-date anonymous receipt, with no account admission."""
    summary = proxy["summary"]
    coverage = proxy["coverage"]
    n = coverage["with_pre_and_post"]
    require(
        sorted(summary["daily"]) == list(FOUR)
        and coverage["union"] == 209
        and 0 <= n <= 209
        and coverage["outside"] == 209 - n
        and set(summary["arms"]) == LABELS.keys()
        and summary["formal_days"] == 0,
        "probe identity",
    )
    groups = proxy["allocation"]["groups"]
    partial = {
        LABELS[k]: verify_slice(v, groups[k]) for k, v in summary["arms"].items()
    }
    daily = {}
    for d, arms in summary["daily"].items():
        require(set(arms) == LABELS.keys(), "missing probe arm")
        daily[d] = {
            LABELS[k]: verify_slice(v, groups[d + "/" + k]) for k, v in arms.items()
        }
    for name, data in partial.items():
        for k, total in data.items():
            if total is not None:
                require(
                    math.isclose(
                        total,
                        math.fsum(daily[x][name][k] for x in FOUR),
                        abs_tol=1e-6,
                        rel_tol=0,
                    ),
                    "daily partial sum",
                )

    return {
        "coverage": coverage,
        "partial": partial,
        "daily": daily,
        "formal_days": 0,
        "account_net": None,
        "trading_eligible": False,
    }


def audit(root):
    signed = {k: read(root / f"{k}-verified.json", pin) for k, pin in PINS.items()}
    require(all(d["formal_days"] == 0 for d in signed.values()), "scope")
    require(
        signed["ledger-w7"]["pins"] == signed["join-w14"]["pins"]
        and signed["join-w17"]["new_minus_off"] is None,
        "signed controls",
    )

    def receipt(k):
        doc = signed[k]
        return read(Path(doc["source"]), doc["digest"])

    window = receipt("model-w24")["summary"]
    proxy = receipt("model-w26")
    base = receipt("base-w15")
    cap = receipt("capacity-w16")
    prior = receipt("capacity-w15")
    axis = list(map(str, projection.DAYS))
    require(
        projection.CALENDAR
        == w.CALENDAR
        == base["calendar_sha256"]
        == prior["calendar"]
        and sorted(base["days"]) == axis
        and cap["w15"] == signed["capacity-w15"]["digest"],
        "calendar or prior source",
    )
    available = set(window["daily"])
    require(
        len(available) == 109
        and sorted(available) == window["identity"]["days"]
        and sorted(set(axis) - available) == sorted(window["missing_weights"])
        and not window["identity"]["account_replay"]
        and window["total_account"] is None,
        "window is not an account",
    )
    summary = proxy["summary"]
    require(
        sorted(summary["daily"]) == list(FOUR)
        and proxy["coverage"] == signed["model-w26"]["coverage"]
        and summary["fixed_keys"] == 8
        and all(
            summary[k] is None
            for k in ("old_inventory", "signal_available", "original_order")
        ),
        "partial scope",
    )
    diagnostic = probe(proxy, signed["model-w26"]["digest"])
    partial = diagnostic["partial"]
    events = {x["day"] for x in prior["events"]}
    require(
        events == set(w.COUNTS)
        and {k: x["sha256"] for k, x in prior["sdk"].items()} == w.SDK
        and cap["seed"]["date"] == w.SEED,
        "prior identities",
    )
    for k, (lo, hi, n, xz, payload) in w.RANGES.items():
        record = cap["dev_windows"][k]
        require(
            [record[x] for x in ("lo", "hi", "days", "xz", "payload")]
            == [lo, hi, n, xz, payload],
            "weight version",
        )
    days = {}
    bins = {}
    for day, p in projection.PREV.items():
        date = str(day)
        prev = str(p)
        row = base["days"][date]
        require(
            row["prior"] == prev and row["preopen_proven_rows"] == 0, "reference timing"
        )
        ranges = [k for k, (lo, hi, *_) in w.RANGES.items() if lo <= prev <= hi]
        is_sdk = prev in w.SDK
        flags = {
            "range": bool(ranges),
            "dictionary": prev in events,
            "sdk": is_sdk,
            "seed": prev == w.SEED,
            "reference": bool(row["reference_count"]),
            "window": date in available,
            "partial": date in FOUR,
        }
        flags.update(
            any_vintage=any(flags[k] for k in ("range", "dictionary", "sdk", "seed")),
            daily_archive=bool(ranges) or is_sdk or prev in events,
        )
        flags["archive_and_window"] = flags["daily_archive"] and flags["window"]
        flags["archive_and_window_and_reference"] = (
            flags["archive_and_window"] and flags["reference"]
        )
        for band in ("all", regime(date)):
            bins.setdefault(band, Counter()).update(days=1, **flags)
        checks = diagnostic["daily"].get(date)
        days[date] = {
            "prior": prev,
            "regime": regime(date),
            "flags": flags,
            "range_versions": ranges,
            "sdk_sha": w.SDK.get(prev),
            "reference_count": row["reference_count"],
            "preopen_proven": False,
            "real_ready": None,
            "conditional": checks,
            "accounts": {
                name: {
                    "gaps": ["common"]
                    + ([] if name == "off" else ["signal", "execution"]),
                    "net": None,
                }
                for name in ("off", *LABELS.values())
            },
        }
    require(
        all(len(days[x]["conditional"]) == 3 for x in FOUR)
        and proxy["coverage"]["union"] == 209
        and all(days[x]["flags"]["window"] for x in FOUR),
        "frozen slice",
    )
    require(
        all(b["days"] == window["calendar_days"][k] for k, b in bins.items())
        and bins["all"]["range"] == 104
        and bins["all"]["daily_archive"] == 113
        and bins["all"]["reference"] == 7,
        "strata",
    )
    return {
        "precheck": "c894fb7763a59a0a2bbaef133699756b7c908e7356ecf84ca906f953916cc461",
        "signed": PINS,
        "summary_pins": {k: v["digest"] for k, v in signed.items()},
        "calendar": projection.CALENDAR,
        "bins": bins,
        "days": days,
        "partial": partial,
        "coverage": proxy["coverage"],
        "trial": summary["trial"],
        "trials": signed["model-w26"]["trials"],
        "missing": {
            "common": [
                "settled_seed",
                "signed_projection",
                "weight_release",
                "halts_actions_limits",
                "certified_sellable",
                "target_schedule",
                "closing_marks",
            ],
            "signal": [
                "keys",
                "fold",
                "maturity",
                "source_received_ns",
                "feature_available_ns",
                "intents",
            ],
            "execution": ["accepted_order_tapes", "terminal_ack", "unclosed_marks"],
            "benchmark": ["index_total_return", "basis_net"],
        },
        "new_minus_off": None,
        "new_minus_D4b": None,
        "new_minus_B0": None,
        "relative_index": None,
        "formal_days": 0,
        "trading_eligible": False,
    }
