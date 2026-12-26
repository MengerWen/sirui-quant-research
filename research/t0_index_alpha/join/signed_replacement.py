"""Offline four-day import acceptance and single-pass controlled account replay."""

import argparse
import time
from datetime import datetime
from pathlib import Path

from research.t0_index_alpha.capacity import valuation
from research.t0_index_alpha.ledger import run
from scripts import result_transfer_contract as transfer

from . import active, native_gate, reconcile
from . import agreement as am
from . import agreement_feed as feed
from . import replacement as rp
from . import score_feed as sf
from .reconcile import read, require

ROOT = Path("/tmp/wenjie-t0ia-join-w11")
PRIOR = Path("/tmp/wenjie-t0ia-capacity-w8/prior")
HANDOFF = "f664b0956d55f67f4301baf19de2fa64572a5b7b84f655737be5af357e51466d"
ARCHIVE = "fcbd1e3d5b376183b0091f0171943663de53b8c2dcb35654126566ebc373f84d"


def imported(score):
    v = score["verified"]
    root = Path(v["run_root"])
    files = score["day_files"]
    require(
        root == root.resolve()
        and set(files) == {d + ".json" for d in feed.DAYS} | {"summary.json"},
        "scope",
    )
    require(
        {p.name for p in root.iterdir()} == set(files) | transfer.RESERVED_ROOT_NAMES
        and all(p.is_file() and not p.is_symlink() for p in root.iterdir()),
        "manifest scope",
    )
    marker = root / transfer.TARGET_MARKER_NAME
    require(str(marker) == score["import_marker"], "marker path")
    proof = read(marker)
    require(
        proof["schema_version"] == transfer.SCHEMA_VERSION
        and all(
            proof[k] == v[k]
            for k in (
                "run_id",
                "producer",
                "producer_host",
                "git_revision",
                "manifest_sha256",
            )
        )
        and datetime.fromisoformat(proof["verified_at_utc"]).tzinfo is not None,
        "marker",
    )
    require(
        feed.prior.digest(root / transfer.MANIFEST_NAME) == v["manifest_sha256"],
        "manifest",
    )
    result = transfer.verify(
        root,
        expected_producer=v["producer"],
        expected_host=v["producer_host"],
        expected_revision=v["git_revision"],
        expected_run_id=v["run_id"],
        hash_workers=1,
        write_marker=False,
    )
    require(
        result == v
        and all(feed.prior.digest(root / k) == pin for k, pin in files.items()),
        "import",
    )
    return root, feed.prior.digest(marker)


# Signed base-w6-verified.json (e65f2a3913fe), independent producer metadata.
BASE_PIN = "cdfa5d09e8409ae988341d56b3488c84b9105517ca38a73d0149236d95942dfb"


def control(folder):
    doc = read(folder / "join-w11-handoff.json", HANDOFF)

    def load(contract, name):
        name += ".json"
        return read(folder / name, contract["external_pins"][name])

    producer = read(folder.parent / "base-w6-verified.json", BASE_PIN)["days"]
    parent = load(doc, "join-w10-handoff")
    score = load(doc, "score-w9-import-verified")
    require(
        score == doc["score"]
        and doc["external_pins"]["join-w10-handoff.json"] == reconcile.HANDOFF
        and doc["external_pins"]["score-contract-v1.json"] == sf.CONTRACT,
        "handoff",
    )
    base = load(parent, "join-w8-handoff")
    execution = load(parent, "exec-w12-handoff")
    roster = load(parent, "capacity-w11-verified")
    require(
        execution["roster"] == roster["days"]
        and execution["capacity_git"] == roster["git"]
        and all(base[k] == execution[k] for k in ("feed_root", "roster_root"))
        and base["synthetic"] is False,
        "origin",
    )
    market = feed.Inputs(
        *(Path(base[k]) for k in ("valuation_root", "roster_root", "feed_root")),
        base["initial_sha256"],
        base["days"],
        False,
    )
    root, marker = imported(score)
    pins = score["day_files"]
    summary = read(root / "summary.json", pins["summary.json"])
    require(
        summary["version"] == "score-v1"
        and summary["contract_sha256"] == sf.CONTRACT
        and summary["sources"]["D"] == ARCHIVE
        and summary["research_only"] is True
        and summary["trading_eligible"] is False
        and summary["unknown_ready"] == list(sf.ARMS)
        and summary["decision_ns"] == feed.CUTS[0]
        and set(summary["days"]) == set(feed.DAYS),
        "score identity",
    )
    for day in feed.DAYS:
        pair = execution["approved_days"][day]
        meta = summary["days"][day]
        require(
            pair["mode"] == "snapshot"
            and pair["git"] == base["exec_git"]
            and pair["binary"] == base["feed_binary"]
            and pair["summary"] == base["source_summary"][day]
            and all(pair[k] == base["days"][day][k] for k in ("pre", "post", "roster"))
            and pair["roster"] == roster["days"][day]["parent_sha256"]
            and meta["roster_sha256"] == producer[day]["sha256"]
            and producer[day]["prior_date"] == feed.prior.PRIOR[day]
            and producer[day]["total"] == roster["days"][day]["parent_count"]
            and meta["sha256"] == pins[day + ".json"],
            "day identity",
        )
    inputs = sf.ScoreInputs(
        market,
        Path(execution["usable_root"]),
        root,
        {k: v["sha256"] for k, v in roster["days"].items()},
        {day: pins[day + ".json"] for day in feed.DAYS},
        execution["approved_days"],
        producer,
    )
    return inputs, roster["days"], summary, base["off_nav_fen"], marker


def rank_check(summary, day, rows, pools, info, source):
    meta = summary["days"][day]
    require(
        len(rows) == meta["rows"]
        and all(t is None for r in rows.values() for t in r["ready_ns"].values()),
        "score rows",
    )
    for board in ("00", "30"):
        row = meta["boards"][board]
        for arm in ("D", "T"):
            _, stats = sf.order(rows, pools["board_D"], arm, board)
            receipt = row["paired"][arm]
            require(
                stats["pool_sha256"] == row["common_sha256"]
                and stats["pool"] == row["common"] == receipt["n"]
                and stats["added"] == receipt["extension"]
                and stats["slots"] == receipt["top5"]
                and all(
                    stats[k] == receipt[k]
                    for k in (
                        "head",
                        "head_sha256",
                        "extension_sha256",
                        "order_sha256",
                        "top5_sha256",
                    )
                ),
                "common score ranking",
            )
    signed = summary["original_selection"]
    if signed.get("day") != day:
        return None
    frozen = signed["checks"]["D"]
    order = info["proxy_D"]
    compared = {
        "members": source["positive_xshe"],
        "eligible": order["pool"],
        "head": order["head"],
        "total": order["slots"],
        "order_sha256": info["proxy_top5_lines_sha256"],
    }
    return {
        "signed": frozen,
        "proxy": compared,
        "matches": {k: v == frozen[k] for k, v in compared.items()},
        "proxy_head_sha256": info["proxy_head_lines_sha256"],
        "signed_head_sha256": None,
    }


MODEL_PIN = "81fb909df5d73e2327617cad3ac9b1f3df84f873ceb543699062216e2bf16bac"


def external_match(frozen, independent):
    result = {}
    for day, local in frozen.items():
        result[day] = {}
        for arm, evidence in local.items():
            expected = independent[day][arm]
            require(expected.keys() == evidence.keys(), "independent fields")
            differences = [k for k in sorted(expected) if expected[k] != evidence[k]]
            if "pool_sha256" in differences:
                cause = "eligibility_or_membership"
            elif {"head", "total"} & set(differences):
                cause = "rounding"
            elif "ranking_sha256" in differences:
                cause = "score_order_or_tie"
            elif differences:
                cause = "subset_or_encoding"
            else:
                cause = None
            result[day][arm] = {"differences": differences, "stage": cause}
    return result


def inspect(inputs, roster, summary, nav):
    api = sf.readers(inputs, None)
    src = inputs.market
    initial, _ = feed.initialize(src)
    days = {}
    for d in valuation.DECISIONS:
        day = d.isoformat()
        parent, usable, _, proof = sf.verify(inputs, api, d, initial)
        stats = roster[day]
        require(
            proof["codes_sha256"] == stats["codes_sha256"]
            and proof["raw"] == stats["parent_count"]
            and proof["valid"] == stats["count"]
            and all(proof["coverage"][k] == stats[k] for k in proof["coverage"]),
            "coverage",
        )
        rows, sources = sf.load_scores(inputs, day, usable)
        require(sources == summary["sources"], "score lineage")
        codes, source = rp.members(d, PRIOR)
        pools, info = rp.selection(rows, codes, usable, rp.references(src, d))
        check = rank_check(summary, day, rows, pools, info, source)
        frozen = {}
        for key, name in (
            ("D", "proxy_D"),
            ("common_D", "venue_D"),
            ("common_T", "venue_T"),
        ):
            order, stats = sf.order(rows, pools[name], name[-1], "")
            frozen[key] = rp.venue_evidence(stats, order[: stats["slots"]])
        pins = src.pins(day)
        pre = iter(api.pair.read_pre(src.feed_root, day, pins["pre"]))
        post = None
        for ns in feed.CUTS:
            quotes, _ = feed.snapshot(sf.bound_batch(api, d, ns, parent, usable, pre))
            if ns == feed.CUTS[0]:
                selected = {
                    name: rp.ranking(rows, pool, name, quotes)[1]
                    for name, pool in pools.items()
                }
                post = iter(api.pair.read_post(src.feed_root, day, pins["post"]))
            outcomes, _ = feed.candidates(
                sf.bound_batch(api, d, ns, parent, usable, post), set()
            )
            require(
                len(outcomes) == len(quotes) == len(usable), "coverage at both cuts"
            )
        require(not any((am.has_extra(pre), am.has_extra(post))), "stream end")
        days[day] = {
            "joined": run.digest(
                [proof, source, info, sources, inputs.score_pins[day]]
            ),
            "off_nav_fen": nav[day],
            "roster": proof,
            "parents": {
                "execution": pins["roster"],
                "score": summary["days"][day]["roster_sha256"],
                "ordered_codes_sha256": run.digest(parent),
                "effective_xshe_sha256": run.digest(list(rows)),
                "raw_codes_match": True,
                "dated_xshe_match": True,
            },
            "legacy": check,
            "frozen": frozen,
            "missing_reference": info["no_reference"],
            "off_roster": info["off_roster"],
            "missing_D": info["positive_with_reference"] - info["proxy_D"]["pool"],
            "prior": source,
            "score": inputs.score_pins[day],
            "selected_sha256": run.digest(selected),
            "common": info["common"],
            "venue_common": info["venue_common"],
            "board_changes": {
                x + y: len(set(selected["board_" + x]) - set(selected["board_" + y]))
                for x, y in ("TD", "MD", "TM")
            },
        }
    require(
        sum(x["common"] for x in days.values()) == 11307
        and [
            sum(x["board_changes"][key] for x in days.values())
            for key in ("TD", "MD", "TM")
        ]
        == [335, 246, 104],
        "external overlaps",
    )
    return days


def execute(root, phase, engine):
    start = time.monotonic()
    inputs, roster, summary, nav, marker = control(root / "control")
    manifest = native_gate.manifest()
    header = dict(
        rp.LABEL,
        synthetic=False,
        handoff=HANDOFF,
        source_sha256=run.digest(manifest),
        canonical_sha256=manifest["canonical_sha256"],
        binary=engine.binary_sha256,
        marker=marker,
        independent_sha256=MODEL_PIN,
        producer_base_sha256=BASE_PIN,
        prior_root=str(PRIOR),
        sources=summary["sources"],
    )
    if phase == "gate":
        require(not (root / "gate.json").exists(), "existing gate")
        days = inspect(inputs, roster, summary, nav)
        require(engine.requests == 0, "gate emitted orders")
        lock = root / "frozen.json"
        frozen = {day: v["frozen"] for day, v in days.items()}
        run.publish(lock, frozen)
        model = read(root / "control/model-w11-verified.json", MODEL_PIN)
        require(
            run.digest(model["digests"]) == model["digests_sha256"],
            "independent digests",
        )
        comparison = external_match(
            read(lock, body_sha=run.digest(frozen)), model["digests"]
        )
        run.publish(
            root / "gate.json",
            dict(
                header,
                days=days,
                comparison=comparison,
                frozen_sha256=run.digest(frozen),
                seconds=time.monotonic() - start,
                orders=0,
            ),
        )
        return
    gate = read(root / "gate.json")
    require(
        all(gate[k] == v for k, v in header.items()) and gate["orders"] == 0,
        "gate version",
    )
    resume = phase == "resume"
    output = root / "paired"
    require(resume or not output.exists(), "account already started")
    report, dates = rp.replay(inputs, output, engine, seal=gate, resume_only=resume)
    if resume:
        require(not dates and engine.requests == 0, "duplicate execution")
    else:
        calls = sum(
            a[k]["submitted"]
            for day in report["days"]
            for name, a in day["accounts"].items()
            if name not in day["aliases"]
            for k in ("open", "repair", "close")
        )
        require(dates == list(feed.DAYS) and calls == engine.requests, "physical calls")
    run.publish(
        root / (phase + ".json"),
        dict(
            header,
            computed=dates,
            calls=engine.requests,
            receipt=run.digest(report),
            seconds=time.monotonic() - start,
            gate_sha256=run.digest(gate),
            totals=report["totals"],
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("gate", "account", "resume"))
    args = parser.parse_args()
    with active.worker() as worker:
        execute(ROOT, args.phase, worker)
