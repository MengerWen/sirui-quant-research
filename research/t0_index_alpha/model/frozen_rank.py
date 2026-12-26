"""Signed 308-day morning score coverage. No execution, training or strategy selection."""

import argparse
import math
import struct
from collections import Counter, deque
from hashlib import sha256
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from algobench.ml.artifacts import atomic_write_bytes, sha256_file

from research.t0_wave3_joint_oof.orchestrator import MARKET_REGIMES_308D
from scripts.storage_lifecycle_cli import NativeS3

from . import oof, shards
from .run_folds import encode, fingerprint
from .shards import require

ROOT = Path("/tmp/wangly-t0ia-model-w20")
PARENT = ROOT.with_name("wangly-t0ia-model-w19")
PIN = "c8f1f2f3859a16197ee78752c8b841d914765d28643fa326a3511452d9e18f86"
NEW = tuple(f"{m}_{t}_bp" for m in ("R", "T", "TR") for t in ("absolute", "relative"))
OLD = ("B", "D")
ARMS = NEW + OLD
FLAGS = [
    "halted",
    "missing_reference",
    "selection_eligible",
    "entry_quote_present",
    "exit_quote_present",
    "label_valid",
    "quote_review_required",
]
BOARDS = ("00", "30")
BANDS = ("head", "extension", "top5")
GATE = ["2024-09-25", "2024-09-26", "2024-09-27", "2024-09-30"]


def seal(path, identity, create):
    """A committed checkpoint binds its predecessors and canonical payload."""
    require(path.absolute() == path.resolve(), "checkpoint path")
    if not path.exists():
        data = create()
        atomic_write_bytes(
            path,
            encode({"identity": identity, "data": data, "sha256": fingerprint(data)}),
        )
    obj = oof._load(path)
    require(
        obj["identity"] == identity and fingerprint(obj["data"]) == obj["sha256"],
        "checkpoint mismatch",
    )
    return obj["data"]


def freeze(x):
    require(
        set(x) == set(ARMS)
        and x.index.is_unique
        and not np.isinf(x.to_numpy(float)).any(),
        "scores",
    )
    result = {}
    for prefix in BOARDS:
        board = x.loc[x.index.str.startswith(prefix)].sort_index()
        common = board.dropna()
        result[prefix] = {}
        for scope in ("native", "common"):
            frame = common if scope == "common" else board
            block = {}
            for arm in ARMS:
                rank = (
                    frame[arm]
                    .dropna()
                    .sort_values(ascending=False, kind="stable")
                    .index.tolist()
                )
                k, m = (2 * len(rank) + 99) // 100, (5 * len(rank) + 99) // 100
                block[arm] = {
                    "pool": rank,
                    "head": rank[:k],
                    "extension": rank[k:m],
                    "top5": rank[:m],
                }
            result[prefix][scope] = block
    return result


def metric(codes, labels):
    obs = [labels[c] for c in codes if math.isfinite(labels[c])]
    return {
        "n": len(codes),
        "seen": len(obs),
        "missing": len(codes) - len(obs),
        "sum_bp": math.fsum(obs),
    }


def pair(new, old, labels):
    a, b = set(new), set(old)
    shared = len(a & b)
    row = {"shared": shared}
    for kind, items in (("in", a - b), ("out", b - a), ("shared", a & b)):
        row.update(
            {kind + "_" + k: v for k, v in metric(sorted(items), labels).items()}
        )
    require(
        shared + row["in_n"] == len(new) and shared + row["out_n"] == len(old),
        "replacement",
    )
    return row


def coverage(x, good, old, flags, y):
    require(
        x.index.equals(good.index)
        and x.index.equals(flags.index)
        and x.index.equals(y.index),
        "unaligned",
    )
    new = set(x.index[good])
    missing = y.isna()
    h = flags.halted.astype("boolean")
    sel = flags.selection_eligible.fillna(False).astype(bool)
    out = {
        "raw": len(x),
        "new_finite": len(new),
        "old_rows": len(old),
        "feature_missing": int((~good).sum()),
        "label_missing": int(missing.sum()),
        "both_missing": int((~good & missing).sum()),
        "feature_only_missing": int((~good & ~missing).sum()),
        "label_only_missing": int((good & missing).sum()),
        "halted": int(h.sum()),
        "halt_unknown": int(h.isna().sum()),
        "halted_with_score": int((h & good).sum()),
        "missing_ref": int(flags.missing_reference.sum()),
        "selected": int(sel.sum()),
        "selected_xor_old": len(set(x.index[sel]) ^ old),
        "selected_xor_new": int((sel != good).sum()),
        "active_missing_feature": int((~h & ~good).sum()),
        "halted_missing_feature": int((h & ~good).sum()),
        "active_label_missing": int((~h & missing).sum()),
        "quote_review": int(flags.quote_review_required.sum()),
    }
    old_mask = pd.Series(x.index.isin(old), index=x.index)
    out["selection_rule_diff_known"] = int(
        ((sel != (~h & flags.entry_quote_present.astype("boolean"))) & h.notna()).sum()
    )
    out["both_missing_halted"] = int((~good & missing & h).sum())
    out["both_missing_unknown_halt"] = int((~good & missing & h.isna()).sum())
    out["label_only_missing_halted"] = int((good & missing & h).sum())
    out["label_only_missing_review"] = int(
        (good & missing & flags.quote_review_required).sum()
    )
    out["label_only_missing_exit"] = int(
        (good & missing & ~flags.exit_quote_present.astype("boolean")).sum()
    )
    out["new_valid_vs_raw_old_only"] = int((~good & old_mask).sum())
    out["new_valid_vs_raw_new_only"] = int((good & ~old_mask).sum())
    for field in FLAGS:
        status = flags[field].astype("boolean")
        for label, mask in (
            ("yes", status.fillna(False)),
            ("no", (~status).fillna(False)),
            ("unknown", status.isna()),
        ):
            cells = {
                "raw": mask,
                "feature": mask & good,
                "label": mask & ~missing,
                "legacy_row": mask & old_mask,
                "B": mask & x.B.notna(),
                "D": mask & x.D.notna(),
            }
            out.update({f"{field}/{label}/{k}": int(v.sum()) for k, v in cells.items()})
    out["halted_xor_no_feature_known"] = int(((h != ~good) & h.notna()).sum())
    out["old_mask_difference"] = int((x.B.notna() != x.D.notna()).sum())
    for arm in OLD:
        finite = set(x.index[x[arm].notna()])
        out.update(
            {
                arm + "_old_row_xor_new": len(old ^ new),
                arm + "_finite_xor_new": len(finite ^ new),
                arm + "_new_only": len(new - finite),
                arm + "_old_only": len(finite - new),
                arm + "_null": len(old - finite),
                arm + "_finite": len(finite),
                arm + "_finite_missing_label": len(finite & set(x.index[missing])),
                arm + "_finite_halted": len(finite & set(x.index[h.fillna(False)])),
                arm + "_finite_xor_label": len(finite ^ set(x.index[~missing])),
            }
        )
    require(
        out["both_missing"] + out["feature_only_missing"] == out["feature_missing"]
        and out["both_missing"] + out["label_only_missing"] == out["label_missing"],
        "missing masks",
    )
    return out


def prior_sigma(history, codes):
    """Independent 20-day RMS reconstruction. The current day supplies only keys."""
    require(len(history) == 20, "sigma history")
    a = pd.concat(history, axis=1).clip(-500, 500).pow(2)
    n = a.count(axis=1).reindex(codes, fill_value=0).to_numpy()
    sq = a.sum(axis=1).reindex(codes, fill_value=0).to_numpy()
    prior = np.empty(len(codes))
    for prefix, default in (("00", 50.0), ("30", 85.0)):
        v = a.loc[a.index.str.startswith(prefix)].to_numpy()
        prior[np.asarray(codes.str.startswith(prefix), dtype=bool)] = (
            np.sqrt(np.nanmean(v)) if np.isfinite(v).sum() >= 10 else default
        )
    stock = np.sqrt(sq / np.maximum(1, n))
    return np.clip((n * stock + 5 * prior) / (n + 5), 8.0, 250.0)


def aggregate(rows, name, values):
    rows.setdefault(name, Counter()).update(values)


def outcome(x, good, old, flags, y, plan):
    require(not np.isinf(y.to_numpy(float)).any(), "invalid label")
    labels = y.to_dict()
    result = {}
    for prefix in BOARDS:
        ids = x.index[x.index.str.startswith(prefix)]
        stats = {
            "coverage": coverage(
                x.loc[ids], good.loc[ids], old & set(ids), flags.loc[ids], y.loc[ids]
            )
        }
        stats["raw"] = metric(ids, labels)
        for scope, arms in plan[prefix].items():
            for m, block in arms.items():
                for band, selected in block.items():
                    key = f"{scope}/{band}/{m}"
                    stats[key] = metric(selected, labels)
                    if scope == "common" and band in BANDS:
                        stats[key + "/vs_native"] = pair(
                            selected, plan[prefix]["native"][m][band], labels
                        )
                    if band in BANDS and m in NEW:
                        for ref in OLD:
                            stats[key + "-" + ref] = pair(
                                selected, arms[ref][band], labels
                            )
        result[prefix] = stats
    return result


class SignedReader:
    """Only the two pinned collection manifests and W19 single-day objects are readable."""

    def __init__(self, inventory, selected):
        self.meta = shards.track.WanglyNativeMinIO()
        self.client = NativeS3("wangly")
        self.objects = {row["key"]: row for row in inventory if row["date"] in selected}
        require(len(self.objects) == 2 * len(selected), "inventory")
        self.flags = None

    def get_bytes(self, path, *, expected_sha256):
        manifests = {
            shards.track.SZSE344_COLL_REL: shards.track.SZSE344_COLL_SHA,
            shards.track.QUOTES_V3_COLL_REL: shards.track.QUOTES_V3_COLL_SHA,
        }
        if path in manifests:
            require(expected_sha256 == manifests[path], "collection")
            return self.meta.get_bytes(path, expected_sha256=expected_sha256)
        obj = self.objects["outputs/sirui/" + str(path)]
        day, size = obj["date"], obj["bytes"]
        require(
            shards.DEV_MIN_DATE <= day <= shards.DEV_MAX_DATE
            and day in str(path)
            and obj["sha256"] == expected_sha256
            and 16 < size <= 128 << 20,
            "partition",
        )

        def part(lo, hi):
            require(0 <= lo < hi <= size and hi - lo <= 4 << 20, "range")
            data, headers = self.client.request(
                "GET",
                self.client.object_path(obj["key"]),
                headers={"range": f"bytes={lo}-{hi - 1}", "if-match": obj["etag"]},
            )
            require(
                headers["ETag"] == obj["etag"]
                and len(data) == hi - lo
                and headers["Content-Range"] == f"bytes {lo}-{hi - 1}/{size}",
                "changed object",
            )
            return data

        tail = part(size - 8, size)
        count, magic = struct.unpack("<I4s", tail)
        require(
            magic == b"PAR1" and 0 < count <= 4 << 20 and size - 8 - count > 4, "footer"
        )
        footer = shards.checked(
            part(size - 8 - count, size - 8) + tail, obj["footer_sha256"]
        )
        with pq.ParquetFile(pa.BufferReader(b"PAR1" + footer)) as pf:
            shards.date_bounds(pf, "date", day, day)
            require(
                pf.metadata.num_rows == obj["rows"]
                and pf.num_row_groups == obj["row_groups"],
                "row groups",
            )
        data = shards.checked(
            b"".join(
                part(i, min(size, i + (4 << 20))) for i in range(0, size, 4 << 20)
            ),
            expected_sha256,
        )
        if obj["kind"] == "quotes":
            self.flags = shards._day_table(data, day, FLAGS)
        return data


def inputs(full):
    parent = oof._load(PARENT / "receipts/model-w19-receipt.json", PIN)
    pins = parent["artifacts"]
    require(
        parent["revision"] == "49c6cc4921ec02e22c704829071a1be5c1bc5b70"
        and parent["fresh_folds"] == 14
        and not parent["strict_trading_eligible"],
        "parent",
    )
    frozen = oof._load(PARENT / "frozen/summary.json", parent["fit_summary_sha256"])
    archive = oof._load(
        PARENT / "archive/summary.json", parent["archive_summary_sha256"]
    )
    keys = oof._load(PARENT / "source_keysets.json", pins["source_keysets.json"])
    inventory = oof._load(PARENT / "footers.json", pins["footers.json"])
    cal = list(keys["days"])
    days = cal[117:]
    require(
        len(cal) == 425
        and cal == sorted(set(cal))
        and cal[-1] == shards.DEV_MAX_DATE
        and sha256(("\n".join(days) + "\n").encode()).hexdigest() == oof.OOF_SHA
        and days == list(parent["daily"]) == list(archive["days"])
        and keys["columns"] == 344
        and len(inventory) == 850,
        "calendar",
    )
    for j, fold in enumerate(frozen["folds"]):
        meta = parent["folds"][j]
        require(
            fold["fold"] == meta["fold"] == f"f{j}"
            and not fold["reused"]
            and fold["receipt_sha256"] == meta["receipt_sha256"],
            "fold source",
        )
        report = oof._load(PARENT / "frozen" / f"f{j}.json")["report"]
        require(
            fingerprint(report) == fold["receipt_sha256"]
            and report["run_id"] == frozen["run_id"]
            and report["dates"] == days[j * 22 : j * 22 + 22]
            and report["event_sha256"] == meta["event_sha256"],
            "fold",
        )
        if full:
            path = PARENT / "frozen" / f"f{j}.parquet"
            with pq.ParquetFile(oof._path(path)) as pf:
                shards.date_bounds(pf, "date", meta["first"], meta["last"])
            require(sha256_file(path) == meta["event_sha256"], "frozen signature")
    require(len(frozen["folds"]) == 14 and frozen["days"] == len(days), "folds")
    chosen = days if full else GATE
    start = cal.index(chosen[0])
    require(chosen == cal[start : start + len(chosen)], "gate dates")
    return parent, keys, inventory, cal[start - 20 : start], chosen


def scores(day, doc):
    root = PARENT / "archive"
    ref = oof._load(root / f"{day}.json")
    pin = ref.pop("sha256")
    require(
        pin == doc["receipt_sha256"] == fingerprint(ref)
        and ref["date"] == day
        and not ref["trading_eligible"]
        and ref["fold"] == doc["fold"],
        "daily receipt",
    )
    path = oof._path(root / "events" / f"{day}.parquet")
    with pq.ParquetFile(path) as pf:
        shards.date_bounds(pf, "date", day, day)
    part = oof.read_frame(
        path, doc["events_sha256"], [day], expected_rows=doc["events"]
    )
    require(
        part["mode"].eq("diagnostic").all()
        and not part.usable.any()
        and part.decision_ns.eq(shards.DECISION).all()
        and part[
            [
                "source_received_ns",
                "feature_available_ns",
                "prediction_completed_ns",
                "score_bp",
            ]
        ]
        .isna()
        .all()
        .all(),
        "clock",
    )
    x = part.pivot(index="code", columns="model_id", values="diagnostic_score_bp")
    sig = part.pivot(index="code", columns="model_id", values="sigma_bp")
    require(
        set(x) == set(NEW)
        and len(x) * 6 == len(part)
        and fingerprint(sorted(x.index)) == doc["keys_sha256"]
        and x.notna().sum().to_dict() == doc["scores"]
        and (x.notna().nunique(axis=1) == 1).all()
        and sig.notna().all().all()
        and sig.nunique(axis=1).eq(1).all(),
        "events",
    )
    legacy = oof._load(root / "legacy" / f"{day}.json", doc["legacy_sha256"])
    values = legacy["values"]
    old = set(values["B"])
    require(
        legacy["date"] == day
        and set(values) == set(OLD)
        and old == set(values["D"])
        and old <= set(x.index),
        "legacy",
    )
    for m in OLD:
        x[m] = pd.Series(values[m], dtype=float)
    return x, old, sig.iloc[:, 0]


def examine(day, source, keys, history, frozen=None):
    frame = source._factors(day, keys_only=frozen is None)
    idx = frame.index
    require(fingerprint(sorted(idx)) == keys["days"][day]["keys_sha256"], "raw codes")
    if frozen is not None:
        plan, (x, old, sigma) = frozen
        require(set(x.index) == set(idx) and freeze(x) == plan, "ranking changed")
        matrix = frame.to_numpy(dtype=np.float32, copy=False)
        good = pd.Series(
            np.isfinite(matrix).any(axis=1) & ~np.isinf(matrix).any(axis=1), index=idx
        )
        require(
            np.array_equal(good.reindex(x.index), x[NEW[0]].notna()), "feature mask"
        )
        delta = float(np.max(np.abs(prior_sigma(history, x.index) - sigma.to_numpy())))
        require(delta <= 1e-7, "sigma mismatch")
    y = source._quotes(day)
    require(set(y.index) == set(idx), "quote keys")
    y = y.reindex(idx)
    relative = y - y.groupby(idx.str.startswith("30")).transform("mean")
    result = {}
    if frozen is not None:
        flags = source.reader.flags.reindex(x.index)
        result = {
            "boards": outcome(
                x, good.reindex(x.index), old, flags, y.reindex(x.index), plan
            ),
            "sigma_error": delta,
        }
    result["history"] = {
        c: (float(v) if pd.notna(v) else None) for c, v in relative.items()
    }
    return result


def strata(day):
    groups = [name for name, lo, hi in MARKET_REGIMES_308D if lo <= day <= hi]
    require(len(groups) == 1, "regime")
    if day[5:7] == "09":
        groups.append(day[:7])
    return ["all", *groups]


def reduce_days(days, outcomes):
    totals, counts = {}, Counter()
    max_error = 0.0
    daily = {}
    for day, result in zip(days, outcomes, strict=True):
        max_error = max(max_error, result["sigma_error"])
        daily[day] = {
            b: {k: v for k, v in row["coverage"].items() if "/" not in k}
            for b, row in result["boards"].items()
        }
        for label in strata(day):
            counts[label] += 1
            for board, stats in result["boards"].items():
                for group in (label + "/all", label + "/" + board):
                    rows = totals.setdefault(group, {})
                    for key, values in stats.items():
                        aggregate(rows, key, values)
    for rows in totals.values():
        for k, row in rows.items():
            if k == "coverage":
                continue
            for prefix in [""] if "seen" in row else ["in_", "out_", "shared_"]:
                seen = row[prefix + "seen"]
                require(
                    seen + row[prefix + "missing"] == row[prefix + "n"],
                    "missing denominator",
                )
                row[prefix + "observed_mean_bp"] = (
                    row[prefix + "sum_bp"] / seen if seen else None
                )
    return {
        "groups": totals,
        "days": counts,
        "daily": daily,
        "max_sigma_error_bp": max_error,
    }


def run(full):
    parent, keys, inventory, warm, days = inputs(full)
    root = ROOT / ("full" if full else "gate")
    identity = {
        "parent": PIN,
        "code": sha256_file(Path(__file__)),
        "calendar": days,
        "warm": warm,
        "features": 344,
        "threads": 16,
        "memory_scaling": "streaming_bounded",
        "diagnostic": True,
    }
    run_id = fingerprint(identity)
    require(
        seal(root / "identity.json", run_id, lambda: identity) == identity, "identity"
    )
    plans = {}
    for day in days:

        def create(dt=day):
            return freeze(scores(dt, parent["daily"][dt])[0])

        plans[day] = fingerprint(seal(root / "plans" / f"{day}.json", run_id, create))
    require(seal(root / "lock.json", run_id, lambda: plans) == plans, "lock")
    lock = fingerprint([run_id, plans])
    history = deque(maxlen=20)
    stamps = {}

    def stream():
        source = None
        for day in warm + days:
            path = root / "results" / f"{day}.json"
            stamp = fingerprint([lock, day, list(stamps.values())[-20:]])

            def compute(dt=day):
                nonlocal source
                if source is None:
                    source = shards.Source(
                        SignedReader(inventory, warm + days), "diagnostic"
                    )
                    require(
                        source.pins == parent["inputs"]["sources"]
                        and source.days == list(keys["days"])
                        and fingerprint(source.factor["columns"])
                        == keys["column_order_sha256"],
                        "source",
                    )
                frozen = None
                if dt in plans:
                    obj = oof._load(root / "plans" / f"{dt}.json")
                    require(
                        obj["identity"] == run_id
                        and fingerprint(obj["data"]) == plans[dt],
                        "plan hash",
                    )
                    frozen = obj["data"], scores(dt, parent["daily"][dt])
                return examine(dt, source, keys, history, frozen)

            result = seal(path, stamp, compute)
            stamps[day] = sha256_file(path)
            history.append(pd.Series(result.pop("history"), dtype=float))
            if day in plans:
                yield result

    summary = reduce_days(days, stream())
    coverage_all = summary["groups"]["all/all"]["coverage"]
    require(
        coverage_all["raw"] == sum(parent["daily"][day]["rows"] for day in days)
        and summary["days"]["all"] == len(days),
        "day conservation",
    )
    if full:
        require(
            coverage_all["feature_missing"] == 2682
            and coverage_all["label_missing"] == 2701,
            "parent gaps",
        )
    doc = dict(identity=identity, ranking=plans, locked=lock, results=stamps, **summary)
    require(seal(root / "summary.json", run_id, lambda: doc) == doc, "summary")
    print(
        encode(
            {
                "days": len(days),
                "run_id": run_id,
                "summary": sha256_file(root / "summary.json"),
                "locked": lock,
                "raw": coverage_all["raw"],
                "trading_eligible": False,
            }
        ).decode()
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--full", action="store_true")
    mode.add_argument("--gate", action="store_true")
    run(parser.parse_args().full)
