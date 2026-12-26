"""Pinned missing priors. Offline controls only, including on the original host."""

import argparse
import json
import os
from collections import Counter
from datetime import date
from pathlib import Path

from . import day_source as ds
from . import lineage as li
from .lineage import require
from .projection import bounded, document, sha

SIGNATURE = "50c75e5b21aa93afeaeef937c43ea52a9a257c001a61c3e8d3e81991843db76d"
PINS = {
    "capacity-w17": "dcfc0c0882484b39f701cd4be97c1685be7e9f1aec577f386694fc0352111350",
    "capacity-w18": "1ee9c4b87f481d3cd6cc816c79d80014b754df9bba925f1cf4ec6a4e5f8c8e5b",
    "model-w32": "a5f9ed7c2f556774f426b1f17bd08dbbf20049cb7a74458c7ba1f38bd3dba586",
    "capacity-w8": "952cee677d862c9e7a36f6aeb72642f83f2d65d2bf2b99e9bfeca7f22dd58ac1",
    **li.PINS,
}
W17 = "17eb8dab445d2fc1d6923e9898b7d08b22fceccb33ddf8aa54d9cde44e7f25d9"
W32 = "9b96d4544159bbf96f8886cdaa55dd79f6d6182a1d5d3d0aff31cb04c56551b3"
GATE = ["2024-07-02", "2024-09-24", "2024-10-08", "2025-04-01"]
HOST = Path("/tmp/wangly-t0ia-capacity-w20")
SDK_PRIORS = set(ds.SEPTEMBER + ds.JUNE)
RANGES = (
    ("2024-08-06", "2024-09-03"),
    ("2024-12-13", "2025-01-03"),
    ("2025-04-11", "2025-06-03"),
    ("2025-06-13", "2025-07-03"),
    ("2025-08-08", "2025-09-03"),
)


def fingerprint(value):
    return sha(ds.encode(value))


def make_plan(model):
    require(
        fingerprint(model)
        == "01f54b531935c6dc917222fa4146ceba03787e950adcdae91bf41ea67d7b7ae2",
        "model dates",
    )
    axis = li.AXIS
    require(
        fingerprint(axis)
        == "ebd20aa6eadfc09eebf54cd53fa6f99e332ea3a8c6e8d3cea51aee6f1dcebacc",
        "axis",
    )
    extra = [d for d, p in axis.items() if p in SDK_PRIORS and d not in model]
    gaps = [d for d in axis if d not in model and d not in extra]
    require(
        fingerprint(gaps)
        == "cc90d1ee8135a677e3b376c0c2a67247b27be3d5e9c25b64c263290c2554c962",
        "gap dates",
    )
    rush = [d for d in li.SQUEEZE if d in gaps]
    order = list(dict.fromkeys(GATE + rush + gaps))
    require(set(order) == set(gaps) and len(order) == 194 and len(rush) == 7, "queue")
    return {
        "schema": "capacity.gaps.v1",
        "signature": SIGNATURE,
        "pins": PINS,
        "source": W17,
        "denominators": W32,
        "scripts": {
            n: sha(Path(__file__).with_name(n).read_bytes().replace(b"\r\n", b"\n"))
            for n in (
                "gap_days.py",
                "gap_archive.py",
                "day_source.py",
                "projection.py",
                "lineage.py",
            )
        },
        "axis": dict(axis),
        "daily_sources": {
            d: {
                "prior": p,
                "w32": d in model,
                "squeeze": d in li.SQUEEZE,
                "versions": [
                    k
                    for k, available in (
                        ("dictionary", p in ds._EVENT_BLOBS),
                        ("sdk", p in SDK_PRIORS),
                        ("seed", p == li.SEED),
                        ("range", any(lo <= p <= hi for lo, hi in RANGES)),
                    )
                    if available
                ],
                "strict": False,
                "sellable": None,
            }
            for d, p in axis.items()
        },
        "model": model,
        "other_sdk_only": extra,
        "unknown": gaps,
        "gate": GATE,
        "squeeze": li.SQUEEZE,
        "squeeze_gaps": rush,
        "ordered": order,
        "lag_gaps": [d for d in model if axis[d] not in model],
        "output": "audit.json",
        "mode": "offline",
        "execution_authorized": False,
        "conditional": {
            "index": ds.INDEX,
            "method": "index_weights_ex",
            "sdk": "3.5.3.1",
            "sdk_sha256": ds.SDK_SOURCE,
            "connection_sha256": ds.SDK_CONNECTION,
            "concurrency": 1,
            "max_calls": 194,
            "max_additional_bytes": 64 << 20,
            "max_rate": 625000,
            "retries": 0,
            "stop_on_unknown_quota": True,
            "first_day_reestimate": True,
            "quota_reserve_per_attempt": ds.REQUEST_BUDGET,
            "max_at_full_reserve": (64 << 20) // ds.REQUEST_BUDGET,
            "new_data_bytes": 0,
            "required": [
                "authorized native account and audited bounded SDK",
                "quota and bytes before/after each call",
                "halt if no signed response",
                "review before extending four-day gate",
            ],
            "pages": [
                {"day": d, "start_date": axis[d], "end_date": axis[d]} for d in order
            ],
        },
    }


def local(task):
    from research.t0_index_alpha.model import lag_cost

    packet = json.loads(
        bounded(task / "successor38.json", 1 << 20).read_bytes(),
        object_pairs_hook=ds._unique,
    )
    (j,) = [
        x
        for x in packet["shift_left"]
        if x["key"] == "capacity" and x["revision"] == "w20"
    ]
    c = j["contract"]
    require(
        j["signature"] == SIGNATURE
        and c["inputs"] | c["deps"] == PINS
        and fingerprint(c)
        == "1efaeefd823a99661828cb0dc3767f264c53901171997d8a2a694a60e52e3970",
        "assignment",
    )
    seals = {k: document(task / (k + "-verified.json"), v) for k, v in PINS.items()}
    sources = {
        k: document(Path(x["source"]), x["digest"])
        for k, x in seals.items()
        if k != "capacity-w8"
    }
    w = sources["capacity-w17"]
    model = sources["model-w32"]
    reg = model["registration"]
    days = li._checked_days(w)
    plan = make_plan(reg["days"])
    require(
        reg["calendar"] == list(days)
        and model["artifacts"]["denominators.json"] == W32
        and seals["capacity-w17"]["digest"] == W17
        and w["coverage"]["sets"]["model"] == plan["model"]
        and all(
            set(x["versions"]) == set(plan["daily_sources"][d]["versions"])
            for d, x in days.items()
        )
        and [d for d, x in days.items() if not x["versions"]] == plan["unknown"]
        and [
            d
            for d, x in days.items()
            if "sdk" in x["versions"] and d not in plan["model"]
        ]
        == plan["other_sdk_only"]
        and reg["prior"] == {d: li.AXIS[d] for d in plan["model"]}
        and model["groups"]["gap10"] == plan["lag_gaps"]
        and model["unknown_days"] == 199,
        "W32 coverage",
    )
    rows = {
        d: {
            "prior": x["prior"],
            "source": w["days"][d]["model_source"],
            "status": "proxy" if d in plan["model"] else "unknown",
        }
        for d, x in days.items()
    }
    counts = lag_cost.coverage(lag_cost.calendar(rows, set(plan["model"])))
    require(
        counts["weighted"]["days"] == 109 and counts["weighted"]["lag_missing"] == 10,
        "prior",
    )
    require(
        all(
            sources["capacity-w18"]["days"][d]["prior"] == p for d, p in li.AXIS.items()
        )
        and sources["join-w16"]["source_coverage"]["unique_prior"] == 114
        and sources["capacity-w16"]["calendar"] == li.CALENDAR
        and sources["model-w22"]["capacity_w16"] == PINS["capacity-w16"]
        and seals["model-w22"]["coverage"] == w["coverage"]["counts"]
        and seals["capacity-w8"]["server"] == "wenjie"
        and {v["asof"] for v in seals["capacity-w8"]["days"].values()}
        == set(ds.SEPTEMBER),
        "parents",
    )
    return plan, {
        "versions": {k: x.get("revision", x.get("git")) for k, x in seals.items()},
        "original_counts": w["coverage"]["counts"],
        "model_coverage": counts,
        "queries": 0,
    }


def publish(output, name, obj):
    raw = ds.encode(obj)
    ds.commit_bytes(output / name, raw)
    return sha(raw)


def sdk_identity():
    # Match the W8 Python source tree and extension without importing the SDK.
    import importlib.metadata as meta
    import importlib.util
    import stat
    from hashlib import sha256

    conf = Path("/home/wangly/.rqdatac_conf.sh")
    try:
        info = conf.lstat()
        private = (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600
        )
    except OSError:
        private = False
    spec = importlib.util.find_spec("rqdatac")
    identity = None
    if spec and spec.origin:
        base = Path(spec.origin).parent
        files = sorted(base.rglob("*.py"))
        source = sha(
            b"".join(
                p.relative_to(base).as_posix().encode()
                + bytes(1)
                + sha256(p.read_bytes()).digest()
                for p in files
            )
        )
        binary = list(base.glob("connection.*.so"))
        connection = sha(binary[0].read_bytes()) if len(binary) == 1 else None
        version = meta.version("rqdatac")
        identity = {
            "version": version,
            "source": source,
            "connection": connection,
            "matches_w8": version == "3.5.3.1"
            and source == ds.SDK_SOURCE
            and connection == ds.SDK_CONNECTION,
        }
    return {
        "sdk": identity,
        "owner_0600": private,
        "env_present": bool(os.environ.get("RQDATAC_CONF")),
        "w8_account_matches": False,
        "approved_endpoint": False,
        "quota_remaining": None,
        "requests": 0,
        "reason": "no approved wangly credential binding, W8 only on wenjie",
    }


def original():
    require(Path.home() == Path("/home/wangly"), "host")
    den = document(Path("/tmp/wangly-t0ia-model-w32/denominators.json"), W32)
    require(
        den["anonymous"]
        == "55ba710f4bacf5856f02548ed10f2991fc34b832b0a72185d3505bfa22e90df1",
        "W32 parent",
    )
    plan = make_plan(sorted(den["days"]))
    return plan, {
        "identity": sdk_identity(),
        "denominator_sha256": W32,
        "subset": "frozen prior dates only",
        "queries": 0,
    }


def inventory(plan, days, roots):
    # No payload is read without an independent single-day receipt.
    evidence = {}
    for day in days:
        p = plan["axis"][day]
        require(
            day in plan["unknown"] and p == str(li.PREV[date.fromisoformat(day)]),
            "prior",
        )
        files = attempts = 0
        for root in roots:
            folder = root / ds.INDEX / p
            require(folder.resolve() == folder.absolute(), "redirected cache")
            files += sum(1 for _ in folder.glob("weights.*.json"))
            attempts += int((folder / "weights.request").exists())
        evidence[day] = {
            "prior": p,
            "candidate_files": files,
            "attempts": attempts,
            "state": "needs_review" if files or attempts else "no_day",
            "source_scope": "host_cache" if roots else "lineage",
            "squeeze": day in li.SQUEEZE,
            "candidate_adjustment": day in ("2024-10-08", "2025-04-01"),
            "unit_evidence": None,
            "markets": {m: None for m in ("XSHE", "XSHG", "other")},
            "published": None,
            "received": None,
            "revision_time": None,
            "sellable": None,
            "account_net": None,
        }
    return evidence


def run(output, task=None, gate=False, expected=None):
    from .gap_archive import exercise

    if task:
        plan, meta = local(task)
        roots = []
    else:
        require(output == HOST / ("gate" if gate else "offline"), "output")
        plan, meta = original()
        require(fingerprint(plan) == expected, "independent plan")
        roots = [
            Path("/tmp") / name / "cache"
            for name in (
                "wangly-t0ia-capacity",
                "wangly-t0ia-capacity-w12",
                "wangly-t0ia-capacity-w20",
            )
        ]
    plan_pin = publish(output, "plan.json", plan)
    days = plan["gate"] if gate else plan["ordered"]
    checks = inventory(plan, days, roots)
    proof = exercise(plan, output / "synthetic", days)
    return publish(
        output,
        "audit.json",
        dict(
            signature=SIGNATURE,
            plan_sha256=plan_pin,
            **meta,
            scanned=[str(p) for p in roots],
            days=checks,
            status=dict(Counter(x["state"] for x in checks.values())),
            synthetic=proof,
            known_model=len(plan["model"]),
            model_unknown=199,
            original_union=114,
            remaining=194,
            squeeze_total=len(plan["squeeze"]),
            squeeze_gaps=plan["squeeze_gaps"],
            formal_days=0,
            new_weight_days=0,
            strict=False,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gate", action="store_true")
    parser.add_argument("--expected")
    args = parser.parse_args()
    print(run(args.output, args.task, args.gate, args.expected))
