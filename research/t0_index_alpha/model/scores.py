"""Signed, historical-only morning scores on the four XSHE rosters."""

import argparse
import json
import math
import re
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from base import gate, sources

from scripts.t0_stage0_contracts import encode

from . import marked as m
from .cached import check, digest, file_sha256, p
from .marked import c

ROOT = Path("/tmp/wangly-t0ia-model-w9")
ARMS = ("D", "T", "R", "TR", "B")
OLD = {"D": "morning-d4b-d-aware.parquet", "B": "morning-b0.parquet"}
CONTRACT = "a685414432b1f53215eba3b1e2c42b7142f869b3a3d5a01481254105fa4f9dc5"
HIST = "35455d6ddfa675f1bd062ca5e58e7997b8871d7a219498e2f2dd40d1e0eab58a"
COUNTER = {
    "2024-09-25": "8813e9dc79974f2707d92351aa7840ffe5553aaeeeb837bc2d861128cfc57e84",
    "2024-09-26": "21ce291ab86999813898438a5abade580395a7a3dda67d297c4086c187f7923c",
    "2024-09-27": "6f918bd5aeec805af59cca2ed07610fa2020301fa7b22ef428fb27739154fe47",
    "2024-09-30": "e3b1a36638ccc57fbb9c2c8b112909e490133f5ab97a634a21ed621ed1160749",
}


def publish(path, doc):
    check(path.resolve() == path.absolute(), "output path")
    gate.immutable(path, encode(doc))
    return file_sha256(path)


def split(frame):
    check(
        set(frame.date) == set(c.PINS)
        and not frame.duplicated(["date", "code"]).any()
        and frame.code.str.fullmatch(r"(?:00|30)[0-9]{4}").fillna(False).all(),
        "legacy keys",
    )
    result = {d: {} for d in c.PINS}
    for day, code, x in frame[["date", "code", "score"]].itertuples(index=False, name=None):
        check(pd.isna(x) or math.isfinite(x), "legacy score")
        result[day][code] = None if pd.isna(x) else float(x)
    return result


def archive(reader, arm):
    name = OLD[arm]
    key = sources.ARCHIVE + name
    _, _, meta = reader.footer(key)
    check(
        meta.num_rows == 876572
        and all(sources.FIRST <= lo <= hi <= sources.END for lo, hi in sources.intervals(meta)),
        "Dev boundary",
    )
    data = reader.signed(key, sources.PINS[name])
    table = pq.read_table(
        pa.BufferReader(data),
        columns=["date", "code", "score"],
        filters=[("date", "in", list(c.PINS))],
        use_threads=False,
    )
    return split(table.to_pandas(use_threads=False))


def gateway():
    from scripts.storage_lifecycle_cli import NativeS3

    reader = sources.Reader(NativeS3("wangly"))
    receipt = json.loads(
        reader.signed(sources.ARCHIVE + "validation.json", sources.PINS["validation.json"]),
        object_pairs_hook=p._unique,
    )
    check(
        [r["sha256"] for r in receipt if r["channel"] == "morning"] == [sources.PINS[OLD["D"]]],
        "morning release",
    )
    return {a: archive(reader, a) for a in OLD}


def cache(folder, seal, read):
    check(folder.resolve() == folder.absolute(), "cache path")
    folder.mkdir(exist_ok=True)
    manifest = folder / "manifest.json"
    pins = {a: sources.PINS[name] for a, name in OLD.items()}
    if seal is None:
        check(not manifest.exists(), "supply projection sha256")
        data = read()
        files = {
            day: publish(folder / (day + ".json"), {"date": day, "values": {a: data[a][day] for a in OLD}})
            for day in c.PINS
        }
        seal = publish(
            manifest, {"sources": pins, "files": files, "validation": sources.PINS["validation.json"]}
        )
    doc = p._pinned(manifest, seal, sealed=False)
    check(
        doc["sources"] == pins
        and doc["validation"] == sources.PINS["validation.json"]
        and set(doc["files"]) == set(c.PINS),
        "projection provenance",
    )
    result = {}
    for day in c.PINS:
        block = p._pinned(folder / (day + ".json"), doc["files"][day], sealed=False)
        check(block["date"] == day and set(block["values"]) == set(OLD), "projection day")
        result[day] = block["values"]
    return result, seal


def order(values, pool):
    ranked = sorted(pool, key=lambda k: (-values[k], k))
    n = len(ranked)
    head, total = (2 * n + 99) // 100, (5 * n + 99) // 100
    return {
        "n": n,
        "head": head,
        "extension": total - head,
        "top5": total,
        "order_sha256": digest(ranked),
        "head_sha256": digest(ranked[:head]),
        "extension_sha256": digest(ranked[head:total]),
        "top5_sha256": digest(ranked[:total]),
    }


def board_report(values, pool):
    finite = {a: {k for k in pool if values[a].get(k) is not None} for a in ARMS}
    common = finite["D"] & finite["T"]
    paired = {a: order(values[a], common) for a in ("D", "T")} if common else None
    return {
        "roster": len(pool),
        "common": len(common),
        "common_sha256": digest(sorted(common)),
        "d_only": len(finite["D"] - common),
        "t_only": len(finite["T"] - common),
        "both_missing": len(pool - finite["D"] - finite["T"]),
        "all_five": len(set.intersection(*finite.values())),
        "native": {a: order(values[a], finite[a]) for a in ARMS},
        "paired": paired,
        "controls_on_common": {a: order(values[a], common & finite[a]) for a in ("R", "TR", "B")},
    }


def day_slice(day, codes, values, pins):
    check(
        day in c.PINS and set(values) == set(pins) == set(ARMS) and codes == sorted(set(codes)), "partition"
    )
    pool = m.valid_codes(day, [k for k in codes if k.startswith(("00", "30"))])
    for data in values.values():
        check(
            all(
                re.fullmatch(r"(?:00|30)[0-9]{4}", k)
                and (x is None or (type(x) in (int, float) and math.isfinite(x)))
                for k, x in data.items()
            ),
            "invalid score",
        )
    rows = [
        {
            "code": k,
            "board": k[:2],
            "scores": {a: values[a].get(k) for a in ARMS},
            "ready_ns": dict.fromkeys(ARMS),
        }
        for k in sorted(pool)
    ]
    doc = {
        "date": day,
        "decision_ns": c.D,
        "roster_sha256": c.PINS[day][0],
        "research_only": True,
        "trading_eligible": False,
        "arms": list(ARMS),
        "sources": pins,
        "rows": rows,
    }
    report = {
        "rows": len(rows),
        "outside": {a: len(set(v) - pool) for a, v in values.items()},
        "boards": {b: board_report(values, {k for k in pool if k.startswith(b)}) for b in c.BOARDS},
    }
    # The original rule takes one venue-wide tail. Validate independently from the board allocation.
    legacy = {}
    for a in OLD:
        series = pd.Series({k: v for k, v in values[a].items() if k in pool and v is not None}, dtype=float)
        ids = series.sort_index().sort_values(ascending=False, kind="stable").index.tolist()
        cut = math.ceil(len(ids) / 20)
        r = order(values[a], set(ids))
        check(
            r["order_sha256"] == digest(ids)
            and r["head"] == math.ceil(len(ids) / 50)
            and r["top5"] == cut
            and r["top5_sha256"] == digest(ids[:cut]),
            "legacy rank",
        )
        legacy[a] = r
    report["venue_score_only"] = legacy
    return doc, report


def original_selection(data):
    """Only the last day overlaps the signed legacy basket."""
    day = max(c.PINS)
    folder = gate.ROOT / "gate2"
    evidence = folder / "evidence.json"
    if not evidence.exists():
        return {"missing": "signed gate2 basket unavailable"}
    check(evidence.resolve() == evidence, "history path")
    proof = p._pinned(evidence, HIST, sealed=False)
    check(
        proof["history"] == gate.HISTORY
        and not proof["tradable"]
        and proof["decision_ns"] == gate.DECISION,
        "history",
    )
    path = folder / "historical_members.parquet"
    if not path.exists() or not (folder / "ready").exists():
        return {"missing": "legacy basket or rank unavailable"}
    check(path.resolve() == path and path.stat().st_size <= 2**20, "historical path")
    meta = pq.read_metadata(path)
    check(
        all(sources.FIRST <= lo <= hi <= sources.END for lo, hi in sources.intervals(meta)),
        "historical Dev",
    )
    blob = path.read_bytes()
    check(gate.sha(blob) == proof["private_members"]["sha256"], "legacy basket pin")
    basket = pq.read_table(
        pa.BufferReader(blob), filters=[("date", "=", day)], use_threads=False
    ).to_pandas(use_threads=False)
    binary = Path((folder / "ready").read_text().strip())
    check(
        binary.resolve() == binary
        and binary.parent.parent == gate.ROOT
        and binary.name == "rank"
        and file_sha256(binary) == proof["rank_sha256"],
        "rank binary",
    )
    checks = {}
    for arm, model in (("D", "D4b"), ("B", "B0")):
        frame = pd.DataFrame(data[arm].items(), columns=["code", "score"]).assign(
            date=day, decision_ns=gate.DECISION, event_id="morning", tradable=False
        )
        verified = gate.select(frame, basket, day, binary)
        check(verified == proof["day_checks"][day][model], "original selection")
        checks[arm] = verified
    return {"day": day, "evidence_sha256": HIST, "rank_sha256": proof["rank_sha256"], "checks": checks}


def frozen(day, part):
    codes = c.roster(
        SimpleNamespace(day=day, roster=c.ROSTERS / (day + ".json"), roster_sha256=c.PINS[day][0])
    )
    plan = c.freeze(part, codes)
    pin = m.PINS[f"output/{day}/frozen.json"]
    path = m.BASE / day / "frozen.json"
    alt = m.ROOT / "output" / day / "counterfactual.json"
    check(path.resolve() == path and alt.resolve() == alt, "parent path")
    doc = p._pinned(path, pin, sealed=False)
    check(
        doc["day"] == day
        and doc["roster_sha256"] == c.PINS[day][0]
        and doc["decision_ns"] == c.D
        and doc["prediction_receipt"] == c.RECEIPT
        and doc["lists"] == c.membership(plan),
        "parent ranks",
    )
    check(
        m.alias_check(day, part, codes, plan) == p._pinned(alt, COUNTER[day], sealed=False), "eligibility"
    )
    values = {}
    for arm in c.ARMS:
        sub = part.loc[part.model_id.eq(arm + "_relative_bp")]
        values[arm] = {
            k: None if pd.isna(x) else float(x)
            for k, x in zip(sub.code, sub.diagnostic_score_bp, strict=True)
        }
    return codes, values


def run(out, seal):
    check(out == ROOT / "output" and out.resolve() == out and ROOT.resolve() == ROOT, "output root")
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    frame = c.predictions()
    jobs = {day: frozen(day, frame.loc[frame.date.eq(day)]) for day in c.PINS}
    pred = p._pinned(c.MODEL_ROOT / "model-w6-receipt.json", c.RECEIPT, sealed=False)["artifact_sha256"][
        "A/diagnostic/f2.parquet"
    ]
    pins = {a: sources.PINS[OLD[a]] if a in OLD else pred for a in ARMS}
    legacy, seal = cache(ROOT / "projection", seal, gateway)
    native = original_selection(legacy[max(c.PINS)])
    out.mkdir(exist_ok=True)
    days = {}
    for day, (codes, values) in jobs.items():
        old = legacy[day]
        doc, report = day_slice(day, codes, values | old, pins)
        report.update(
            sha256=publish(out / (day + ".json"), doc),
            roster_sha256=doc["roster_sha256"],
            parent_sha256=m.PINS[f"output/{day}/frozen.json"],
            counterfactual_sha256=COUNTER[day],
            legacy_mask_equal={k for k, x in old["D"].items() if x is not None}
            == {k for k, x in old["B"].items() if x is not None},
        )
        days[day] = report
    proof = {
        "version": "score-v1",
        "contract_sha256": CONTRACT,
        "days": days,
        "decision_ns": c.D,
        "sources": pins,
        "projection_sha256": seal,
        "prediction_receipt": c.RECEIPT,
        "original_selection": native,
        "original_scope": "Only Sep 30 overlaps the signed CSI2000 basket. Venue score checks exclude membership and price tests.",
        "legacy_adapter_ns": gate.DECISION,
        "unknown_ready": list(ARMS),
        "missing": {
            "D/B": "receipt, feature availability, fold and label maturity",
            "344": "per-stock receipt and feature availability",
        },
        "research_only": True,
        "trading_eligible": False,
        "new_trials": 0,
    }
    print(publish(out / "summary.json", proof), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--projection-sha256")
    args = parser.parse_args()
    run(args.output, args.projection_sha256)
