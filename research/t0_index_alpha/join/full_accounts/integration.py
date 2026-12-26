"""Reconcile signed anonymous diagnostics without constructing orders or positions."""

from collections import Counter
from pathlib import Path

from research.t0_index_alpha.base import day_evidence

from research.t0_index_alpha.capacity import lineage, projection
from research.t0_index_alpha.ledger import run, terminal

from ..reconcile import read, require
from .evidence import FOUR, LABELS, MODELS, PINS, probe, regime
from .expanded import same

PRECHECK = "74476b45077c1c6b5771d59dd9fb689f88401587e30fdbea21f940c3fb790f05"
SEALS = {
    "model-w26": PINS["model-w26"],
    "model-w27": "86b04f999093123efebc0e2ab759fd534dbf26eb328e391f786ba768a7da96b8",
    "join-w18": "8f7ab6ae452d53062c7b755624e83927c77e657b9e6887ffc96f3839b89e1a3d",
    "base-w16": "fa7cd9caeea48ea108049afbaba61d66f9e6d4468323840983a3e830db852e05",
    "capacity-w17": "dcfc0c0882484b39f701cd4be97c1685be7e9f1aec577f386694fc0352111350",
    "ledger-w8": "bfa13ab06bf9c28bc8744d6a766d0020cb6252624cb6913303a1280e7c62dbc0",
}


def crosscheck(subset, expanded, legacy, ledger):
    require(
        ledger["sources"]["model-w26"]
        == legacy["summary_pins"]["model-w26"]
        == MODELS[26][1]
        and ledger["model_revision"] == MODELS[26][0],
        "model version",
    )
    for key, name in LABELS.items():
        old = subset["partial"][name]
        control = ledger["conditional"]["arms"][key]
        require(
            control["terminal_mv"] is control["account_net"] is None
            and [
                control[k]
                for k in ("submitted", "entered", "sold", "pending", "covered")
            ]
            == [
                old[k]
                for k in (
                    "submitted_shares",
                    "entry_filled",
                    "exit_filled",
                    "pending_shares",
                    "covered_keys",
                )
            ]
            and same(control["realized_yuan"], old["conditional_matched_yuan"])
            and same(control["pending_cost"], old["pending_cost_yuan"])
            and same(control["cash_delta"], old["conditional_cash_yuan"])
            and same(
                control["fee"], (old["entry_fee_1e7"] + old["exit_fee_1e7"]) / 1e7
            ),
            "subset ledger",
        )
        for d in FOUR:
            a = subset["daily"][d][name]
            b = expanded["daily"][d][name]
            signed = legacy["days"][d]["conditional"][name]
            require(
                all(a[k] == v for k, v in signed.items())
                and a["keys"] == b["keys"] == b["covered_keys"]
                and all(
                    a[k] <= b[k]
                    for k in (
                        "entry_filled",
                        "submitted_shares",
                        "pending_shares",
                        "exit_filled",
                        "entry_fee_1e7",
                        "exit_fee_1e7",
                    )
                ),
                "subset identity",
            )


def integrate(root, versions, deps):
    receipts = {
        name: read(root / (name + "-verified.json"), sha) for name, sha in SEALS.items()
    }
    require(all(rec["formal_days"] == 0 for rec in receipts.values()), "scope")

    def source(name):
        row = receipts[name]
        return Path(row["source"]), row["digest"]

    for name, mod in (
        ("base-w16", day_evidence),
        ("capacity-w17", lineage),
        ("ledger-w8", terminal),
    ):
        require(
            receipts[name]["revision"] == versions[name.split("-")[0]]
            and Path(mod.__file__).resolve().is_relative_to(deps),
            "dependency version",
        )
    prior_path, pin = source("join-w18")
    old = read(prior_path, pin)
    legacy = read(
        prior_path.parent / "audit/result.json", old["receipts"]["audit/result"]
    )["result"]
    ledger = read(*source("ledger-w8"))
    models = []
    for wave in (26, 27):
        name = f"model-w{wave}"
        path, pin = source(name)
        require(receipts[name]["revision"] == MODELS[wave][0], "model seal")
        raw = read(path, pin)
        require(
            raw["coverage"] == receipts[name]["coverage"]
            and raw["summary"]["trial"] == legacy["trial"],
            "signed slice",
        )
        if wave == 27:
            require(
                raw["trials"] == receipts[name]["trial"]
                and raw["upstream_sha256"] == receipts[name]["prior_hashes"]
                and raw["trials"]["inherited"] == legacy["trials"],
                "trial lineage",
            )
        models.append(probe(raw, pin))
    subset, full = models
    crosscheck(subset, full, legacy, ledger)
    base = day_evidence.consume(*source("base-w16"))
    cap = lineage.load_for_join(*source("capacity-w17"))
    axis = list(map(str, projection.DAYS))
    require(
        legacy["calendar"] == projection.CALENDAR
        and list(base) == list(cap) == list(legacy["days"]) == axis
        and len(axis) == 308,
        "calendar",
    )
    days = {}
    bins = {}
    for day in projection.DAYS:
        d = str(day)
        previous = str(projection.PREV[day])
        data = legacy["days"][d]
        require(
            previous == data["prior"] == cap[d]["prior"]
            and set(base[d]) == {"XSHE", "XSHG"}
            and all(
                row["prior_date"] == previous
                and row["actual_ready_count"] is None
                and row["proven_ready_count"] == 0
                for row in base[d].values()
            ),
            "reference release",
        )
        choices = {k: lineage.select(cap, day, k)["locator"] for k in lineage.SOURCES}
        flags = {k: v is not None for k, v in choices.items()}
        require(
            all(v == data["flags"][k] for k, v in flags.items()), "version coverage"
        )
        for label in ("all", regime(d)):
            bins.setdefault(label, Counter()).update(
                days=1,
                **flags,
                conditional=d in FOUR,
                conflict=cap[d]["conflict"],
                window=data["flags"]["window"],
            )
        days[d] = {
            "prior": previous,
            "regime": regime(d),
            "versions": choices,
            "event_step": cap[d]["event_step"],
            "conflict": cap[d]["conflict"],
            "sellable": cap[d]["sellable"],
            "strict": cap[d]["strict"],
            "markets": {
                k: {
                    f: x[f]
                    for f in (
                        "ranking_pin",
                        "prior_close_pin",
                        "proven_ready_count",
                        "actual_ready_count",
                        "historical_ns",
                    )
                }
                for k, x in base[d].items()
            },
            "accounts": data["accounts"],
            "window": data["flags"]["window"],
            "conditional": full["daily"].get(d),
            "subset": subset["daily"].get(d),
            "additional_exposures": {
                label: full["daily"][d][label]["covered_keys"]
                - subset["daily"][d][label]["covered_keys"]
                for label in LABELS.values()
            }
            if d in FOUR
            else None,
            "comparison": terminal.compare_accounts(d, {}),
        }
    return {
        "precheck": PRECHECK,
        "signed": SEALS,
        "sources": {k: v["digest"] for k, v in receipts.items()},
        "versions": versions,
        "calendar": projection.CALENDAR,
        "bins": bins,
        "days": days,
        "subset_check": subset["partial"],
        "scope": "conditional_only_nonconsecutive",
        "unique_keys_recomputed_locally": False,
        "expanded": {k: v for k, v in full.items() if k != "daily"},
        "subset_included": True,
        "legacy_audit": old["receipts"]["audit/result"],
        "missing": legacy["missing"],
        "trial_count": receipts["model-w27"]["trial"],
        "chain": run.digest(days),
        "formal_days": 0,
        "trading_eligible": False,
        "new_minus_off": None,
        "new_minus_D4b": None,
        "new_minus_B0": None,
        "relative_index": None,
    }
