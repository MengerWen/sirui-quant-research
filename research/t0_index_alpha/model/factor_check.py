"""Check the historical XSHE factor predicate against the signed four-day lists."""

import argparse
import json
import re
import struct
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from . import eligibility as e
from .eligibility import DAYS, require, sha

BLOB = "dc0d8b9c6013c38c5be366086bb809d7243a8159"
MONTHS = tuple(f"2024-{i:02}" for i in range(5, 10))
MANIFEST_PIN = "ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a"
SEPTEMBER = "176ed9917e2e55bb11cb01f850ca41a28e10eda02eb4ef61ff7123551bbb1287"
VERIFIED = "81fb909df5d73e2327617cad3ac9b1f3df84f873ceb543699062216e2bf16bac"
RECEIPT = "35dddafe772d388cbc3d993f4fe3604dbb9e54af8ec7a15ca6b62031ca14f0af"
HEAD = "f7f26e8c21af9d2ee00ab08aaa63d2da58e9a2ca"
D4B = "51a4cc90919f33ae93359ab4c3e6487ecdb0335415a034ea7efc30484f434154"
AXIS = "0f909a53d6c86d6458dcad9f0233e1b10b0ec0730c8aa1c5a9d359e8762b39db"
HEADER = struct.Struct("<10sII7d")
KEYS = ["date", "code"]


def positive(x):
    return np.isfinite(x) & (x > 0)


def calculate(raw):
    require(
        not raw.duplicated(KEYS).any()
        and raw.date.between("2024-05-01", DAYS[-1]).all()
        and raw.code.str.fullmatch(r"[0-9]{6}").fillna(False).all(),
        "warmup keys",
    )
    frame = raw.sort_values(["code", "date"]).reset_index(drop=True)
    fields = ["prev_close", "close", "ex_cum_factor"]
    require(not np.isinf(frame[fields].to_numpy(dtype=float, na_value=np.nan)).any(), "infinite input")
    code = frame.code

    def previous(series):
        return series.where(series.gt(0)).groupby(code).ffill().groupby(code).shift()

    action = frame.ex_cum_factor
    reference = frame.prev_close.where(frame.prev_close.gt(0))
    ratio = action / previous(action)
    ratio = ratio.where(ratio.gt(0)).combine_first(previous(frame.close) / reference)
    step = ratio.where(action.gt(0) & ratio.gt(0), 1.0)
    frame = frame.assign(factor=step.groupby(code).cumprod(), reference=reference)
    return frame.loc[frame.date.isin(DAYS)].set_index(KEYS)[["factor", "reference"]].sort_index()


def warmup(reader):
    release = json.loads(reader.signed(e.MANIFEST, MANIFEST_PIN), object_pairs_hook=e.unique)
    parts = []
    for month in MONTHS:
        (rec,) = [r for r in release["files"] if r["month"] == month]
        key = e.MANIFEST.removesuffix("manifest.json") + month + ".parquet"
        require(rec["path"].removeprefix("/home/wangly/hdd-store/outputs/sirui/") == key, "month path")
        obj, _, meta = reader.footer(key)
        require(
            obj["bytes"] == rec["bytes"]
            and meta.num_row_groups > 0
            and all(
                lo[:7] == hi[:7] == month and lo <= hi <= DAYS[-1] for lo, hi in e.sources.intervals(meta)
            ),
            "month fence",
        )
        parts.append((key, rec["sha256"]))
    require(parts[-1][1] == SEPTEMBER, "W11 September")
    frames = []
    for key, pin in parts:
        data = reader.signed(key, pin)
        table = pq.read_table(
            pa.BufferReader(data),
            columns=[*KEYS, "prev_close", "close", "ex_cum_factor"],
            filters=[("market", "=", "szse")],
            use_threads=False,
        )
        frames.append(table.to_pandas(use_threads=False))
    return calculate(pd.concat(frames, ignore_index=True)), {
        "manifest": MANIFEST_PIN,
        "months": dict(parts),
    }


def column_hash(values):
    arr = np.array(values, dtype="<f8", copy=True)
    arr[np.isnan(arr)] = np.nan
    return sha(arr.tobytes())


def projected(root, proof_pin, proof_file=None):
    require(root.resolve() == root, "projection path")
    proof = e.signed(proof_file or root / "factor-proof.json", proof_pin)
    require(proof["history"] == e.HISTORY and set(proof["days"]) == set(DAYS), "signed days")
    axis = root / "codes.txt"
    require(axis.resolve() == axis and axis.stat().st_size <= 100000, "axis")
    raw = axis.read_bytes()
    joint = root / "joint-codes.txt"
    require(
        joint.resolve() == joint
        and joint.stat().st_size == len(raw)
        and joint.read_bytes() == raw
        and sha(raw) == proof["codes_sha256"] == AXIS,
        "axis pin",
    )
    codes = raw.decode("ascii").splitlines()
    require(codes == sorted(set(codes)) and all(re.fullmatch(r"[0-9]{6}", k) for k in codes), "code order")
    frames = []
    for day in DAYS:
        rec = proof["days"][day]
        path = root / "projection" / (day + ".bin")
        require(path.resolve() == path and rec["day"] == day, "date")
        with path.open("rb") as stream:
            stamp, n, width, *_ = HEADER.unpack(stream.read(HEADER.size))
            require(
                stamp.decode("ascii") == day
                and 0 < n == rec["rows"] <= len(codes)
                and width == 52
                and path.stat().st_size == HEADER.size + n * (4 + 52 * 8),
                "header",
            )
            ids = np.frombuffer(stream.read(4 * n), dtype="<u4")
            require(len(ids) == n and np.all(ids[1:] > ids[:-1]) and ids[-1] < len(codes), "axis lookup")
            keys = [codes[i] for i in ids]
            require(sha("\n".join(keys).encode("ascii")) == rec["key_sha"], "ordered keys")
            panel = np.memmap(stream, dtype="<f8", mode="r", offset=HEADER.size + 4 * n, shape=(n, 52))
            factor, reference = panel[:, 0].copy(), panel[:, 2].copy()
            del panel
        require(
            column_hash(factor) == rec["column_sha"][0] and column_hash(reference) == rec["column_sha"][2],
            "column pin",
        )
        frames.append(pd.DataFrame({"date": day, "code": keys, "factor": factor, "reference": reference}))
    return pd.concat(frames, ignore_index=True).set_index(KEYS).sort_index(), {"factor_proof": proof_pin}


def parent():
    receipt = e.signed(e.ROOT / "model-w11-receipt.json", RECEIPT)
    summary = receipt["summary"]
    require(
        receipt["revision"] == HEAD
        and summary["history"] == e.HISTORY
        and summary["score_summary_sha256"] == e.PARENT
        and summary["evidence"]["month_sha256"] == SEPTEMBER,
        "parent identity",
    )
    old = e.signed(e.ROOT / "digests.json", summary["digests_sha256"])
    data = e.signed(e.ROOT / "projection.json", summary["projection_sha256"])
    require(set(old) == set(data["days"]) == set(DAYS), "calendar")
    return old, data["days"]


def compare(day, block, old, table):
    require(day in DAYS and table.index.is_unique and len(table) == block["daily"], "day coverage")
    basket = pd.DataFrame(block["active"], columns=["code", "weight", "prev_close"]).set_index("code")
    require(basket.index.is_unique and basket.index.isin(table.index).all(), "missing member")
    aligned = table.loc[basket.index]
    ref = aligned.reference.to_numpy(dtype=float)
    raw = basket.prev_close.to_numpy(dtype=float)
    require(
        not np.isinf(ref).any()
        and np.array_equal(ref, np.where(positive(raw), raw, np.nan), equal_nan=True),
        "raw reference drift",
    )
    original = e.picks(basket.reset_index(), block["scores"])
    require({k: e.digests(v) for k, v in original.items()} == old, "W11 drift")
    selected = positive(aligned.factor.to_numpy(dtype=float))
    verified = e.picks(basket.loc[selected].reset_index(), block["scores"])
    ranks = {}
    for name, plan in verified.items():
        before = original[name]
        ranks[name] = {"eligible": len(plan["pool"]), "excluded": len(before["pool"]) - len(plan["pool"])}
        for part in ("head", "top5"):
            ids = plan[part]
            ranks[name][part] = {
                "n": len(ids),
                "new": len(set(ids) - set(before[part])),
                "removed": len(set(before[part]) - set(ids)),
                "sha256": sha(e.encode(ids)),
                "unchanged": ids == before[part],
            }
    return {
        "score_sha256": block["score_sha256"],
        "members": len(basket),
        "missing_score_keys_on_active": len(set(basket.index) - {row["code"] for row in block["scores"]}),
        "original_D_outside_w9": block["w9_outside_D"],
        "stock_days_positive_check": bool(table.factor.gt(0).all()),
        "invalid_factor": int((~selected).sum()),
        "invalid_on_positive_reference": int((~selected & positive(ref)).sum()),
        "factor_sha256": column_hash(aligned.factor),
        "key_sha256": sha(e.encode(basket.index.tolist())),
        "ranks": ranks,
    }


def report(old, days, table, proof):
    require(set(table.index.get_level_values("date")) == set(DAYS), "factor dates")
    return {
        "history": e.HISTORY,
        "stock_days_blob": BLOB,
        "w11_sha256": RECEIPT,
        "verified_sha256": VERIFIED,
        "w9_sha256": e.PARENT,
        "source": proof,
        "expected_d4b_sha256": D4B,
        "expected_axis_sha256": AXIS,
        "historical_mask_verified": False,
        "inventory_verified": False,
        "trading_eligible": False,
        "historical_increment": None,
        "days": {d: compare(d, days[d], old[d], table.loc[d]) for d in DAYS},
    }


def run(out, load, verify=None):
    require(
        out.resolve() == out and not out.is_relative_to(e.ROOT) and not out.is_relative_to(e.SCORES.parent),
        "output path",
    )
    out.mkdir(exist_ok=True)
    path = out / "factor-check.json"
    if verify is not None:
        doc = e.signed(path, verify)
        require(
            doc["w11_sha256"] == RECEIPT
            and doc["stock_days_blob"] == BLOB
            and doc["w9_sha256"] == e.PARENT
            and set(doc["days"]) == set(DAYS)
            and doc["trading_eligible"] is False,
            "receipt identity",
        )
        return verify
    old, days = parent()
    table, proof = load()
    return e.publish(path, report(old, days, table, proof))


def existing_months():
    from scripts.storage_lifecycle_cli import NativeS3

    return warmup(e.sources.Reader(NativeS3("wangly")))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--daily", type=Path)
    source.add_argument("--warmup", action="store_true")
    source.add_argument("--verify")
    parser.add_argument("--daily-pin")
    parser.add_argument("--daily-proof", type=Path)
    args = parser.parse_args()
    require(
        bool(args.daily_pin) == bool(args.daily) and (not args.daily_proof or args.daily),
        "daily proof required",
    )
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    load = (
        existing_months if args.warmup else lambda: projected(args.daily, args.daily_pin, args.daily_proof)
    )
    print(run(args.out, load, args.verify))


if __name__ == "__main__":
    main()
