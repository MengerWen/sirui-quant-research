#!/usr/bin/env python3
"""核对完整日观测的值/权重身份、覆盖计数和全部 F40 紧凑事实。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

import pyarrow as pa
import pyarrow.ipc as ipc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.formal_f40_stages import validate_f40_sources
from algobench.ml.artifacts import atomic_write_json

R19_ONLY_SUPPORTS = frozenset({"z12.bid_top5_depth", "z12.ask_top5_depth", "lambda_RV.v32"})


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def observation_identity(root):
    receipt = json.loads((root / "receipt.json").read_text())
    pack = root / "day_pack.arrow"
    if digest(pack) != receipt["pack_sha256"]:
        raise ValueError("day observation pack hash mismatch")
    with pa.memory_map(str(pack), "r") as source:
        metadata = ipc.open_file(source).schema.metadata
        descriptors = json.loads(metadata[b"support_descriptors"])
        day = json.loads(metadata[b"day_pack_metadata"])
    supports = {}
    for row in descriptors:
        key = (row["name"], row["kind"], row["group"])
        if key in supports:
            raise ValueError("duplicate observation support identity")
        supports[key] = (row["array_sha256"], row["artifact"]["eligible_observations"], row["length"])
    if not supports:
        raise ValueError("empty observation package")
    source_path = root / "f40_sources.json"
    if digest(source_path) != receipt["f40_sources_sha256"]:
        raise ValueError("F40 source manifest hash mismatch")
    validate_f40_sources(source_path, read_only=True)
    facts = json.loads(source_path.read_text())
    return {"supports": supports, "coverage": day["coverage"], "stock_metadata": day["stock_metadata"],
        "universe_hash": receipt["universe_hash"], "date": facts["date"],
        "facts": facts["sources"], "no_evidence_codes": facts["no_evidence_codes"]}


def compare(reference, actual, *, r19_only_supports_disabled=False):
    a, b = observation_identity(reference), observation_identity(actual)
    if r19_only_supports_disabled:
        if any(key[0] in R19_ONLY_SUPPORTS for key in b["supports"]) or set(b["coverage"]) & R19_ONLY_SUPPORTS:
            raise ValueError("R19-only support collection is still enabled")
        a["supports"] = {key: row for key, row in a["supports"].items() if key[0] not in R19_ONLY_SUPPORTS}
        a["coverage"] = {key: row for key, row in a["coverage"].items() if key not in R19_ONLY_SUPPORTS}
    if a != b:
        raise ValueError("complete structural observations, coverage or F40 facts differ")
    return {"passed": True, "date": a["date"], "support_count": len(a["supports"]),
        "disabled_r19_only_supports": sorted(R19_ONLY_SUPPORTS) if r19_only_supports_disabled else [],
        "f40_stock_count": len(a["facts"]), "array_hashes_equal": True,
        "coverage_equal": True, "all_f40_source_identities_equal": True,
        "reference_day_root": str(reference), "actual_day_root": str(actual),
        "reference_pack_sha256": digest(reference / "day_pack.arrow"),
        "actual_pack_sha256": digest(actual / "day_pack.arrow"),
        "proof": "passed publication receipts bind file bytes; array identities bind complete float64 values and weights"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--actual", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--r19-only-supports-disabled", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("comparison output already exists")
    atomic_write_json(args.output, compare(args.reference, args.actual,
        r19_only_supports_disabled=args.r19_only_supports_disabled))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
