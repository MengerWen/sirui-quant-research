"""Four signed SZ morning projections, ranked before inventory allocation."""

import argparse
import importlib.util
import json
import math
import re
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from base import gate, sources
from base.ledger import require, sha

ROOT = Path("/tmp/wangly-t0ia-model-w11")
SCORES = Path("/tmp/wangly-t0ia-model-w9/output")
DAYS = ("2024-09-25", "2024-09-26", "2024-09-27", "2024-09-30")
ETAG = "2548e3053317c1d71725957f76785122"
PARENT = "5f2173bb9f642ff26c393a0ed1771852c1fec0581d11a7de71b9d2df37c84960"
GATE2 = "35455d6ddfa675f1bd062ca5e58e7997b8871d7a219498e2f2dd40d1e0eab58a"
RANK = "1f84e77d832a2bc2fee41962f9c5f33c634dd9d232aecdf1ec5cb30b1706c2cf"
ORDER = "b7d26c57b35b812687f7191a96496f55fb408bb27b957da7dd586e442c757bcd"
HISTORY = "305adb2654cceff868eed57108dac061fd320843"
BASE = "9e8a3b99ed876c819a7f6fa6e16dfeb07bebc33c"
ORIGINAL = "272c84657b8e088d6f4565849e029aabb700cf69"
MANIFEST = "factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/manifest.json"
HANDOFF = "465dc389c31e3fdee11ac900821f7163f34b4c992e4a7a1d64496e632010c569"


def encode(doc):
    return json.dumps(
        doc, sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=False
    ).encode()


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "duplicate key")
    return dict(pairs)


def signed(path, pin):
    require(path.resolve() == path and path.stat().st_size <= 8 << 20, "input")
    raw = path.read_bytes()
    require(sha(raw) == pin, "digest")
    return json.loads(raw, object_pairs_hook=unique)


def publish(path, doc):
    require(path.resolve() == path, "output")
    data = encode(doc)
    gate.immutable(path, data)
    return sha(data)


def local_sources():
    # Bind the calendar to a private module so gate2 retains its original dates.
    spec = importlib.util.spec_from_file_location("base._september", sources.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.DAYS = DAYS
    return module


def roster(reader, old):
    obj, trailer, meta = reader.footer(sources.ROSTER)
    require(
        obj["etag"].strip('"') == ETAG
        and obj["etag"] == old["etag"]
        and obj["footer_sha256"] == old["footer_sha256"],
        "roster identity",
    )
    groups = sources.dev_groups(meta, DAYS)
    columns = ["date", "code", "csi2000"]
    image = bytearray(obj["bytes"])
    image[:4], image[-len(trailer) :] = b"PAR1", trailer
    for j in groups:
        for name in columns:
            chunk = meta.row_group(j).column(meta.schema.names.index(name))
            start = chunk.dictionary_page_offset if chunk.has_dictionary_page else chunk.data_page_offset
            stop = start + chunk.total_compressed_size
            require(4 <= start < stop <= len(image) - len(trailer), "column range")
            image[start:stop] = reader.part(obj, start, stop)
    frame = pq.read_table(
        pa.BufferReader(image),
        columns=columns,
        filters=[("date", "in", list(DAYS))],
        pre_buffer=False,
        use_threads=False,
    ).to_pandas(use_threads=False)
    require(
        set(frame.date) == set(DAYS)
        and not frame.duplicated(["date", "code"]).any()
        and frame.csi2000.notna().all(),
        "member identity",
    )
    obj.update(groups=groups, columns=columns, sparse_sha256=sha(image))
    return frame.loc[frame.csi2000, ["date", "code"]]


def scores(day, proof):
    require(day in DAYS, "date")
    doc = signed(SCORES / (day + ".json"), proof["days"][day]["sha256"])
    require(
        doc["date"] == day
        and doc["decision_ns"] == 34505000000000
        and doc["research_only"] is True
        and doc["trading_eligible"] is False
        and doc["sources"] == proof["sources"]
        and doc["sources"]["D"] == sources.PINS["morning-d4b-d-aware.parquet"]
        and doc["roster_sha256"] == proof["days"][day]["roster_sha256"],
        "score provenance",
    )
    result = []
    for row in doc["rows"]:
        k = row["code"]
        require(
            re.fullmatch(r"(?:00|30)[0-9]{4}", k)
            and k != "302132"
            and k[:2] == row["board"]
            and all(row["ready_ns"][a] is None for a in ("D", "T")),
            "score namespace",
        )
        vals = {a: row["scores"][a] for a in ("D", "T")}
        require(
            all(x is None or type(x) in (int, float) and math.isfinite(x) for x in vals.values()), "finite"
        )
        result.append({"code": k, "scores": vals})
    require(
        len(result) == proof["days"][day]["rows"]
        and [r["code"] for r in result] == sorted({r["code"] for r in result}),
        "score keys",
    )
    return result


def acquire(proof):
    from scripts.storage_lifecycle_cli import NativeS3

    parent = signed(SCORES / "summary.json", PARENT)
    require(
        set(parent["days"]) == set(DAYS) and parent["original_selection"]["evidence_sha256"] == GATE2,
        "parent",
    )
    rows = {day: scores(day, parent) for day in DAYS}
    src = local_sources()

    class Reader(src.Reader):
        def signed(self, name, pin):
            raw = super().signed(name, pin)
            self.sources[name]["sha256"] = pin
            return raw

    reader = Reader(NativeS3("wangly"))
    members = roster(reader, proof["sources"][src.ROSTER])
    daily = reader.daily()
    basket = src.pool(daily, members)
    files = reader.sources
    (monthly,) = set(files) - {MANIFEST, src.ROSTER}
    require(files[monthly]["etag"] == proof["sources"][monthly]["etag"], "September identity")
    days = {}
    for day in DAYS:
        stock = basket.loc[basket.date.eq(day)]
        active = [
            [k, float(w), float(x) if pd.notna(x) and math.isfinite(x) else None]
            for k, x, w in stock[["code", "prev_close", "weight"]].itertuples(index=False, name=None)
        ]
        days[day] = {
            "scores": rows[day],
            "active": active,
            "members": sorted(members.loc[members.date.eq(day), "code"]),
            "daily": int(daily.date.eq(day).sum()),
            "w9_outside_D": parent["days"][day]["outside"]["D"],
            "score_sha256": parent["days"][day]["sha256"],
        }
    return {
        "days": days,
        "roster": files[src.ROSTER],
        "month_key": monthly,
        "month_sha256": files[monthly]["sha256"],
        "manifest_sha256": files[MANIFEST]["sha256"],
    }


def cache(root, pin, read):
    file = root / "projection.json"
    if pin is None:
        require(not file.exists(), "supply projection sha256")
        pin = publish(file, read())
    obj = signed(file, pin)
    require(set(obj["days"]) == set(DAYS), "projection dates")
    return obj, pin


def picks(basket, rows):
    vals = {r["code"]: r["scores"] for r in rows}
    ok = set(basket.loc[basket.weight.gt(0) & basket.prev_close.gt(0), "code"])
    native = sorted(k for k in ok if k in vals and vals[k]["D"] is not None)
    common = [k for k in native if vals[k]["T"] is not None]
    result = {}
    for label, arm, pool in (("D", "D", native), ("common_D", "D", common), ("common_T", "T", common)):
        require(pool, "empty rank")
        ranked = sorted(pool, key=lambda k: (-vals[k][arm], k))
        n = len(pool)
        result[label] = {
            "pool": pool,
            "ranking": ranked,
            "head": ranked[: (2 * n + 99) // 100],
            "top5": ranked[: (5 * n + 99) // 100],
        }
    return result


def digests(plan):
    return {
        "eligible": len(plan["pool"]),
        "head": len(plan["head"]),
        "total": len(plan["top5"]),
        "order_sha256": sha("\n".join(plan["top5"]).encode()),
        **{name + "_sha256": sha(encode(ids)) for name, ids in plan.items()},
    }


def audit(day, block, binary):
    rows = block["scores"]
    members = set(block["members"])
    basket = pd.DataFrame(block["active"], columns=["code", "weight", "prev_close"]).assign(date=day)
    active = set(basket.code)
    positive = set(basket.loc[basket.weight.gt(0), "code"])
    valid = set(basket.loc[basket.weight.gt(0) & basket.prev_close.gt(0), "code"])
    keys = {r["code"] for r in rows}
    d = {r["code"] for r in rows if r["scores"]["D"] is not None}
    t = {r["code"] for r in rows if r["scores"]["T"] is not None}
    require(valid <= positive <= active <= members and len(active) == len(basket), "eligibility")
    common = d & t
    plans = picks(basket, rows)
    counts = {
        "daily_sz": block["daily"],
        "members": len(members),
        "nonmember_daily": block["daily"] - len(members),
        "retired": len(members - active),
        "positive_weight": len(positive),
        "nonpositive_weight_active": len(active - positive),
        "invalid_reference": len(positive - valid),
        "positive_reference": len(valid),
        "factor_proxy": len(valid),
        "risk_exclusions": 0,
        "inventory_filter": False,
        "missing_w9_row": len(valid - keys),
        "missing_D_on_row": len((valid & keys) - d),
        "D_only": len((valid & d) - t),
        "T_only": len((valid & t) - d),
        "both_missing": len(valid - d - t),
        "w9_nonmember": len(keys - members),
        "wrong_period_member": int("302132" in members),
        "original_D_outside_w9": block["w9_outside_D"],
    }
    result = {}
    for label, plan in plans.items():
        arm = label[-1]
        frame = pd.DataFrame(
            [(r["code"], r["scores"][arm]) for r in rows if label == "D" or r["code"] in common],
            columns=["code", "score"],
        )
        frame = frame.assign(date=day, decision_ns=gate.DECISION, event_id="morning", tradable=False)
        native = gate.select(frame, basket, day, binary)
        result[label] = digests(plan)
        require(
            all(native[k] == result[label][k] for k in ("eligible", "head", "total", "order_sha256")),
            "C++ rank",
        )
    require(
        len(valid)
        == result["common_D"]["eligible"] + counts["D_only"] + counts["T_only"] + counts["both_missing"],
        "coverage",
    )
    return {"counts": counts, "ranks": result, "score_sha256": block["score_sha256"]}, plans


def run(pin):
    require(ROOT.resolve() == ROOT, "root")
    folder = gate.ROOT / "gate2"
    proof = signed(folder / "evidence.json", GATE2)
    require(
        proof["history"] == gate.HISTORY == HISTORY
        and proof["rank_sha256"] == RANK
        and not proof["tradable"],
        "history",
    )
    ready = folder / "ready"
    require(ready.resolve() == ready, "ready")
    binary = Path(ready.read_text().strip())
    require(
        binary.resolve() == binary
        and binary.parent.parent == gate.ROOT
        and binary.name == "rank"
        and sha(binary.read_bytes()) == RANK,
        "binary",
    )
    data, seal = cache(ROOT, pin, lambda: acquire(proof))
    reports = {}
    orders = {}
    for day in DAYS:
        reports[day], orders[day] = audit(day, data["days"][day], binary)
    last = reports[DAYS[-1]]
    native = last["ranks"]["D"]
    original = proof["day_checks"][DAYS[-1]]["D4b"]
    require(
        native["order_sha256"] == ORDER
        and native["head"] == 26
        and native["total"] == 64
        and all(native[k] == original[k] for k in ("eligible", "head", "total", "order_sha256"))
        and last["counts"]["positive_weight"] == original["members"],
        "gate2 overlap",
    )
    private = publish(ROOT / "orders.json", orders)
    hashes = publish(ROOT / "digests.json", {d: r["ranks"] for d, r in reports.items()})
    summary = {
        "research_only": True,
        "trading_eligible": False,
        "historical_increment": None,
        "history": HISTORY,
        "base": BASE,
        "score_revision": ORIGINAL,
        "score_summary_sha256": PARENT,
        "gate2_sha256": GATE2,
        "rank_sha256": RANK,
        "handoff_sha256": HANDOFF,
        "projection_sha256": seal,
        "orders_sha256": private,
        "digests_sha256": hashes,
        "days": reports,
        "evidence": {k: v for k, v in data.items() if k != "days"},
        "configuration": "cashfive priority2_5_c3, morning pre sz, prior_normal=false, consensus=false",
        "qualification": "proxy: original positive cumulative factor asserted by producer but not independently reconstructed; only signed W9 rows, no alias transfers",
        "clock": "legacy morning label only, W9 09:35:05 research slot, readiness unknown",
        "inventory": "execution stage only, unavailable",
        "utf8": "compact JSON code arrays, no newline; order_sha256 uses gate2 LF-delimited top5 without trailing LF",
    }
    print(publish(ROOT / "summary.json", summary), seal, flush=True)


if __name__ == "__main__":
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    parser = argparse.ArgumentParser()
    parser.add_argument("--projection-sha256")
    run(parser.parse_args().projection_sha256)
