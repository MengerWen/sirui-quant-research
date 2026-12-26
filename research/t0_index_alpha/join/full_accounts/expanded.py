"""Conditional fills and cost, kept separate from account settlement."""

import math
from collections import Counter

from ..reconcile import require
from .evidence import FOUR, LABELS, MODELS, PINS, verify_slice


def same(a, b):
    return math.isclose(a, b, abs_tol=1e-6, rel_tol=0)


def cell(row, group):
    t = row["totals"]
    buy = t["entry_gross_fen"] * 100000 + t["entry_fee_1e7"]
    sell = t["exit_gross_fen"] * 100000 - t["exit_fee_1e7"]
    if t["partial_keys"]:
        require(
            group["partial_shares"] > 0
            and group["closed_shares"] + group["partial_shares"] == t["exit_filled"]
            and same(
                group["closed_matched_yuan"] + group["partial_matched_yuan"],
                t["matched_yuan"],
            ),
            "partial shares",
        )
    else:
        require(
            "partial_shares" not in group
            and "partial_matched_yuan" not in group
            and group["closed_shares"] == t["exit_filled"]
            and same(group["closed_matched_yuan"], t["matched_yuan"]),
            "fully paired",
        )
    require(
        group["intents"] == t["keys"] == t["covered_keys"]
        and group["buy_cash_1e7"] == buy
        and group["proceeds_1e7"] == sell
        and group["all_leg_fees_1e7"]
        == t["fees_1e7"]
        == t["entry_fee_1e7"] + t["exit_fee_1e7"]
        and t["exit_filled"] == t["matched_shares"]
        and t["pending_mark_yuan"] is None,
        "execution bridge",
    )
    pending = {
        k.removesuffix("_shares"): v
        for k, v in group.items()
        if k.startswith("pending_") and k.endswith("_shares")
    }
    require(
        sum(pending.values()) == t["pending_shares"]
        and same(
            math.fsum(group[k + "_cost_yuan"] for k in pending), t["pending_cost_yuan"]
        )
        and group["sell_requested_shares"]
        == t["exit_filled"]
        + sum(
            v
            for k, v in pending.items()
            if not k.startswith("pending_prior_") and k != "pending_odd"
        )
        and all(
            sum(counts.values()) == t["keys"]
            for subset in ("prior_reasons", "leg_reasons")
            for counts in row[subset].values()
        ),
        "pending or reasons",
    )
    result = verify_slice(
        row,
        {
            "conditional_cash_delta_yuan": (sell - buy) / 1e7,
            "closed_or_partial_realized_yuan": t["matched_yuan"],
        },
    )
    return dict(
        result,
        pending_by_reason=pending,
        pending_cost_by_reason={k: group[k + "_cost_yuan"] for k in pending},
        prior=row["prior_reasons"],
        post=row["leg_reasons"],
        closed_matched_yuan=group["closed_matched_yuan"],
        partial_matched_yuan=group.get("partial_matched_yuan"),
    )


def expanded(proxy):
    s = proxy["summary"]
    audit = proxy["audit"]
    prior = proxy["prior_audit"]
    pages = s["pages"]
    require(
        proxy["parent_verified"] == PINS["model-w26"]
        and proxy["upstream_sha256"]["26"] == MODELS[26][1]
        and proxy["coverage"]
        == {
            "union": 209,
            "reused": 8,
            "original_pages": 32,
            "additional": 201,
            "arm_exposures_overlap": True,
        }
        and audit["legacy"] == prior["old"] == 8
        and audit["legacy_pages"] == 32
        and audit["coverage"] == prior["keys"] == 209
        and proxy["query_scope"]["legacy_excluded_at_source"] is True
        and audit["all_pre_sealed_before_post"] is prior["verified_before_post"] is True
        and s["prior"] == prior["sha"]
        and s["details"] == proxy["proof_hashes"]["details.json"]
        and [p["index"] for p in pages] == list(range(36))
        and len({p["page_sha256"] for p in pages}) == 36
        and all(p["discarded"] + p["retained"] == p["rows"] for p in pages)
        and s["post"] == {"entry": {"ok": 209}, "exit": {"ok": 203, "no_frame": 6}}
        and [s["post"][k] for k in ("entry", "exit")] == audit["post"]
        and audit["account_net"] is None
        and s["formal_days"] == 0
        and sorted(s["daily"]) == list(FOUR)
        and set(s["arms"]) == LABELS.keys(),
        "expanded identity",
    )
    groups = proxy["decomposition"]
    partial = {LABELS[k]: cell(v, groups[k]) for k, v in s["arms"].items()}
    daily = {}
    for day, arms in s["daily"].items():
        require(arms.keys() == LABELS.keys(), "daily arms")
        daily[day] = {}
        for k, row in arms.items():
            key = day + "/" + k
            t = row["totals"]
            frozen = prior["daily"][key]
            require(
                (t["keys"], t["submitted_shares"], t["reserved_1e7"])
                == (frozen["keys"], frozen["shares"], frozen["reserve"]),
                "pre freeze",
            )
            daily[day][LABELS[k]] = cell(row, groups[key])
    counts = {}
    require(set(s["strata"]) == {"B", "D", "T", "TB", "TD", "DB", "TDB"}, "membership")
    for pool, arms in s["strata"].items():
        n = arms[pool[0]]["totals"]["keys"]
        require(
            arms.keys() == LABELS.keys()
            and all(
                row["totals"]["keys"] == (n if k in pool else 0)
                for k, row in arms.items()
            ),
            "overlap",
        )
        counts[pool] = n
    require(
        sum(counts.values()) == 209
        and sum(len(k) * n for k, n in counts.items()) == audit["arm_keys"] == 381,
        "keys",
    )
    for k, label in LABELS.items():
        for side in ("entry", "exit"):
            for stage in ("prior", "post"):
                summed = Counter()
                for d in FOUR:
                    summed.update(daily[d][label][stage][side])
                require(dict(summed) == partial[label][stage][side], "reason totals")
        for bucket in ("pending_by_reason", "pending_cost_by_reason"):
            summed = Counter()
            for d in FOUR:
                summed.update(daily[d][label][bucket])
            totals = partial[label][bucket]
            require(
                summed.keys() == totals.keys()
                and all(same(summed[k], v) for k, v in totals.items()),
                "pending causes",
            )
        for field, total in partial[label].items():
            if type(total) in (int, float):
                require(
                    same(
                        math.fsum(
                            d[label][field]
                            for d in daily.values()
                            if d[label][field] is not None
                        ),
                        total,
                    ),
                    "daily reconciliation",
                )
        for field in (
            "keys",
            "submitted_shares",
            "entry_filled",
            "exit_filled",
            "pending_shares",
            "entry_fee_1e7",
            "exit_fee_1e7",
            "pending_cost_yuan",
        ):
            require(
                same(
                    math.fsum(
                        v[k]["totals"][field]
                        for pool, v in s["strata"].items()
                        if k in pool
                    ),
                    partial[label][field],
                ),
                "stratum reconciliation",
            )
    return {
        "coverage": proxy["coverage"],
        "post": s["post"],
        "membership": counts,
        "arm_requests": 381,
        "additional_pages": len(pages),
        "prior": prior["quotes"],
        "daily": daily,
        "partial": partial,
        "account_net": None,
        "formal_days": 0,
        "trading_eligible": False,
    }
