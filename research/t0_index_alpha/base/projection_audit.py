"""Independent four-day audit of archived morning D scores. No account execution."""

import json
import math
import os
import re
from datetime import UTC, datetime
from pathlib import Path

from .flow import DAYS, DECISION
from .gate import HISTORY, publish
from .ledger import require, sha
from .sources import PINS

ROOT = Path("/tmp/wangly-t0ia-base-w12")
HANDOFF = "697cb09f3879d896b130ad2cc32123ec1c2883890b48bb9304b072322ed83187"
CONTROLS = {
    "base-w11-verified.json": "521ceb84271ea6c13e6484ab033b67353633e30ede5ee23c5c7153c4787b7eda",
    "model-w9-source-proof.json": "def08733f7dc5f9dc99882dfab5833702b35e642e86bfc46d348789ac7cc4289",
    "model-w11-verified.json": "81fb909df5d73e2327617cad3ac9b1f3df84f873ceb543699062216e2bf16bac",
    "model-w13-verified.json": "8468fa72d490579c0016769be484a7d616afc59e07031083b6edd9edcdefa782",
}
FILES = {
    "w9/output/2024-09-25.json": "1392df690d9572b58d3fb5db52bbb532e0a6c290a6054a8e2ec8072be6eefb34",
    "w9/output/2024-09-26.json": "3a4c696665aa89ac4264d79a446b8946b6f1f56839b017f601a07def8b2ffbb6",
    "w9/output/2024-09-27.json": "c3ba4f547ffb5ef6f2d09118bd17960a5ed4915680e393746c9f1c878c6640fb",
    "w9/output/2024-09-30.json": "2d0ec34e58224b4de3a366a1eca441f4e0274e6a2e8e5b040b4b40fd0a2e2aed",
    "w9/projection/2024-09-25.json": "8d704ee6752c32211c74ed25ecd1597bec50e2bf9e8329bae295f00aac2ab4f7",
    "w9/projection/2024-09-26.json": "d71f3faf5f9d95d2a005dc263b3084ebb0a4a9a39e6e4c7eab7b40d43a5759bd",
    "w9/projection/2024-09-27.json": "aa6e5466786d315ae54cdf8b4751351ce4ee3efc088b6899026a51d3e6e18dde",
    "w9/projection/2024-09-30.json": "d658ce221f1f0872dcde7db7ab3ae0c1f2c2ce7213bc0e7d99d2553cfd3a061f",
    "w11/projection.json": "12b2d7a0b5573cc25479df314ffff9c3a7eaa80502f45ed006f5efb2f2d55e3f",
    "w11/orders.json": "529a5adae064486d45f78edcbab8c961feaa99bdcc1999acfc129b5aa436d59a",
    "w11/digests.json": "1b9ff0d56c6d3c66a99a0a219e5d88637a6e938d5ce2d1becfb91672e788d43f",
}
ROSTERS = {
    "2024-09-25": "90dd373c58f74f7ba676136cd3cbcc0388abba5e5824117304782b62bfaa9e0f",
    "2024-09-26": "0bb3aed7fb42b193a3c2848d5c96ec993bf02fe669eccabc609a6a856946af64",
    "2024-09-27": "ebc494bf77aa11dbb2da2b2fd4fdb69b23b5416da9e9f2019971d0239dabc687",
    "2024-09-30": "61a17c89dd1e965bb3ad3a3e22b700ed41c8af3cdb919f5c7b67862ee1169413",
}
# marked.valid_codes and eligibility.scores exclude the later XSHE alias on these days.
LATER = "302132"
ACTIVE_SHA = "aade7041c282a22117f81aa4b0781d5865002324495859d547f556d2eb9c95f5"


def unique(items):
    obj = dict(items)
    require(len(obj) == len(items), "duplicate field")
    return obj


def reject_number(_):
    raise ValueError("nonfinite JSON")


def signed(path, pin):
    require(
        path.resolve(strict=True) == path
        and path.is_file()
        and path.stat().st_size <= 2**21,
        "signed path",
    )
    data = path.read_bytes()
    require(sha(data) == pin, "input digest")
    return json.loads(data, object_pairs_hook=unique, parse_constant=reject_number)


def valid(k):
    return isinstance(k, str) and re.fullmatch(r"(?:00|30)[0-9]{4}", k) is not None


def finite(x):
    return type(x) in (int, float) and math.isfinite(x)


def order(values, allowed):
    pool = sorted(k for k in allowed if finite(values.get(k)))
    ranked = sorted(pool, key=lambda k: (-values[k], k))
    n = len(pool)
    return {
        "pool": pool,
        "ranking": ranked,
        "head": ranked[: (n + 49) // 50],
        "top5": ranked[: (n + 19) // 20],
    }


def digests(plan):
    return {
        "eligible": len(plan["pool"]),
        "head": len(plan["head"]),
        "total": len(plan["top5"]),
        "order_sha256": sha("\n".join(plan["top5"]).encode("ascii")),
        **{
            name + "_sha256": sha(
                json.dumps(ids, separators=(",", ":")).encode("ascii")
            )
            for name, ids in plan.items()
        },
    }


def compare(raw, kept, positive):
    """Keep missing native keys distinct from explicit nulls before joining the roster."""
    require(all(valid(k) for k in set(raw) | set(kept) | positive), "namespace")
    require(
        all(x is None or finite(x) for m in (raw, kept) for x in m.values()),
        "nonfinite score",
    )
    require(LATER not in kept and LATER not in positive, "wrong-period alias")
    outside = raw.keys() - kept.keys()
    missing = {k for k in positive if kept.get(k) is None}
    before = order(raw, positive)
    after = order(kept, positive)
    return {
        "projection_finite": sum(x is not None for x in raw.values()),
        "roster_finite": sum(x is not None for x in kept.values()),
        "projection_rows": len(raw),
        "roster_rows": len(kept),
        "positive": len(positive),
        "outside": {
            "keys": len(outside),
            "finite": sum(raw[k] is not None for k in outside),
            "null": sum(raw[k] is None for k in outside),
            "wrong_period": int(LATER in outside),
            "other_roster_exclusions": len(outside - {LATER}),
            "positive": len(outside & positive),
        },
        "missing_positive": {
            "total": len(missing),
            "roster_excluded": len(missing - kept.keys()),
            "absent_at_source": len((missing & kept.keys()) - raw.keys()),
            "explicit_null": sum(
                raw[k] is None for k in missing & kept.keys() & raw.keys()
            ),
            "lost_finite": sum(
                raw[k] is not None for k in missing & kept.keys() & raw.keys()
            ),
        },
        "roster_absent_at_source": len(kept.keys() - raw.keys()),
        "roster_explicit_null": sum(raw[k] is None for k in raw.keys() & kept.keys()),
        "roster_value_mismatches": sum(x != raw.get(k) for k, x in kept.items()),
        "nonfinite_numbers": 0,
        "full_positive": digests(before),
        "roster_positive": digests(after),
        "same": {part: before[part] == after[part] for part in before},
    }


def check_day(day, projected, output, block, plans, hashes):
    require(day in DAYS and projected["date"] == output["date"] == day, "day mismatch")
    require(
        output["decision_ns"] == DECISION
        and output["research_only"] is True
        and output["trading_eligible"] is False
        and output["roster_sha256"] == ROSTERS[day]
        and output["sources"]["D"] == PINS["morning-d4b-d-aware.parquet"]
        and block["score_sha256"] == FILES[f"w9/output/{day}.json"],
        "provenance",
    )
    raw = projected["values"]["D"]
    require(raw.keys() == projected["values"]["B"].keys(), "projection keys")
    rows = output["rows"]
    keys = [r["code"] for r in rows]
    require(keys == sorted(set(keys)) and all(valid(k) for k in keys), "score keys")
    require(all(r["board"] == r["code"][:2] for r in rows), "board")
    paired = [
        {"code": r["code"], "scores": {a: r["scores"][a] for a in ("D", "T")}}
        for r in rows
    ]
    require(paired == block["scores"], "W11 alignment")
    kept = {r["code"]: r["scores"]["D"] for r in rows}
    active = block["active"]
    members = block["members"]
    require(
        len(active)
        == len({k for k, _, _ in active})
        == len(set(members))
        == len(members)
        and {k for k, _, _ in active} == set(members),
        "member coverage",
    )
    # W13's signed warmup confirms all four active baskets have positive factors.
    require(
        all(finite(w) and w > 0 and finite(ref) and ref > 0 for _, w, ref in active),
        "weight or reference",
    )
    require(
        sha(json.dumps([k for k, _, _ in active], separators=(",", ":")).encode())
        == ACTIVE_SHA,
        "W13 active order",
    )
    positive = set(members)
    report = compare(raw, kept, positive)
    require(report["outside"]["keys"] == block["w9_outside_D"], "outside count")
    require(report["roster_value_mismatches"] == 0, "score mismatch")
    require(
        order(kept, positive) == plans["D"]
        and report["roster_positive"] == hashes["D"],
        "order proof",
    )
    report["w11_order_and_digest_match"] = True
    return report


def audit(load):
    require(tuple(ROSTERS) == DAYS and all(d <= "2025-09-30" for d in DAYS), "calendar")
    blocks = load("w11/projection.json")["days"]
    plans = load("w11/orders.json")
    hashes = load("w11/digests.json")
    require(
        all(set(m) == set(DAYS) for m in (blocks, plans, hashes)), "signed calendar"
    )
    result = {}
    for day in DAYS:
        projected = load(f"w9/projection/{day}.json")
        require(projected["date"] == day, "projection day")
        output = load(f"w9/output/{day}.json")
        result[day] = check_day(
            day, projected, output, blocks[day], plans[day], hashes[day]
        )
    return result


def authorize(user, repo, scope, now):
    require(
        user == "wangly"
        and repo == ROOT / "repo"
        and "guard-t0ia-base-w12-" in scope
        and now < datetime(2026, 12, 26, 11, 13, tzinfo=UTC),
        "guard or lease",
    )


def main():
    import pwd

    authorize(
        pwd.getpwuid(os.getuid()).pw_name,
        Path.cwd().resolve(),
        Path("/proc/self/cgroup").read_text(),
        datetime.now(UTC),
    )
    require(
        ROOT.resolve() == ROOT
        and Path(__file__).resolve()
        == ROOT / "repo/research/t0_index_alpha/base/projection_audit.py",
        "location",
    )
    files = {name: Path("/tmp/wangly-t0ia-model-" + name) for name in FILES}
    for name, p in files.items():
        require(
            p.is_file() and p.resolve() == p and p.stat().st_uid == os.getuid(),
            "missing or invalid " + name,
        )
    receipt = ROOT / "receipt.json"
    require(not receipt.is_symlink(), "receipt path")
    days = audit(lambda name: signed(files[name], FILES[name]))
    publish(
        receipt,
        {
            "schema": "xshe.morning.projection.audit.v1",
            "code_sha256": sha(Path(__file__).read_bytes()),
            "handoff_sha256": HANDOFF,
            "control_pins": CONTROLS,
            "inputs": FILES,
            "history": HISTORY,
            "days": days,
            "factor_basis": "signed W13 active checks",
            "research_only": True,
            "trading_eligible": False,
            "historical_full_mask_verified": False,
        },
    )
    print(sha(receipt.read_bytes()), flush=True)


if __name__ == "__main__":
    main()
