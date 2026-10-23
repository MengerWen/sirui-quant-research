#!/usr/bin/env python3
"""核对完整日观测的值/权重身份、覆盖计数和全部 F40 紧凑事实。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from contextlib import ExitStack

import pyarrow as pa
import pyarrow.ipc as ipc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.formal_f40_stages import validate_f40_sources
from algobench.ml.artifacts import atomic_write_json
from algobench.artifact_io import ObjectPublication

R19_ONLY_SUPPORTS = frozenset({"z12.bid_top5_depth", "z12.ask_top5_depth", "lambda_RV.v32"})
BBO_LOGICS = frozenset({"best_quote_response_own_bbo", "best_quote_response_opposite_bbo"})


def digest(path):
    publication = ObjectPublication.for_path(path)
    if publication is not None:
        return publication.readback_sha256(path)
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def observation_identity(root):
    from algobench.formal_artifact_retirement import require_historical_artifact
    require_historical_artifact(root / "day_pack.arrow")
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


def lambda42_positive_counts(root, identity):
    trace = root.parent.parent/"daily_evidence"/root.name/"scheduler_progress.jsonl"
    counts = {}
    with ExitStack() as readers:
        publication = ObjectPublication.for_path(trace)
        local = trace
        if publication is not None:
            staging = readers.enter_context(tempfile.TemporaryDirectory(prefix='structural-trace-read-'))
            local = Path(staging)/trace.name
            publication.stage_verified(trace, local, expected_sha256=publication.readback_sha256(trace),
                maximum_bytes=128*1024**2)
        handle = readers.enter_context(local.open(encoding='utf-8'))
        for line in handle:
            row = json.loads(line)
            details = row.get("details", {})
            if details.get("phase") != "structural_calibration_stock_complete":
                continue
            if str(row["date"]) != identity["date"]:
                raise ValueError("structural positive-count trace date differs")
            telemetry = details["bbo_telemetry"]
            if set(telemetry) != BBO_LOGICS:
                raise ValueError("structural positive-count trace logic inventory differs")
            values = {name: int(value["positive_response_candidates"]) for name, value in telemetry.items()}
            code = str(row["code"])
            if code in counts and counts[code] != values:
                raise ValueError("structural positive-count trace contains conflicting stock records")
            counts[code] = values
    if set(counts) != {row["code"] for row in identity["facts"]}:
        raise ValueError("structural positive-count trace does not cover all evidence stocks")
    return counts, trace


def compare(reference, actual, *, r19_only_supports_disabled=False, compare_positive_counts=False):
    a, b = observation_identity(reference), observation_identity(actual)
    positive = {}
    if compare_positive_counts:
        counts_a, trace_a = lambda42_positive_counts(reference, a)
        counts_b, trace_b = lambda42_positive_counts(actual, b)
        if counts_a != counts_b:
            raise ValueError("lambda42 positive response candidate counts differ")
        positive = {"lambda42_positive_counts_equal": True, "positive_count_stock_count": len(counts_a),
            "reference_trace_sha256": digest(trace_a), "actual_trace_sha256": digest(trace_b),
            "lambda42_positive_count_totals": {name: sum(row[name] for row in counts_a.values()) for name in BBO_LOGICS}}
    if r19_only_supports_disabled:
        if any(key[0] in R19_ONLY_SUPPORTS for key in b["supports"]) or set(b["coverage"]) & R19_ONLY_SUPPORTS:
            raise ValueError("R19-only support collection is still enabled")
        a["supports"] = {key: row for key, row in a["supports"].items() if key[0] not in R19_ONLY_SUPPORTS}
        a["coverage"] = {key: row for key, row in a["coverage"].items() if key not in R19_ONLY_SUPPORTS}
    if a != b:
        raise ValueError("complete structural observations, coverage or F40 facts differ")
    return {"passed": True, **positive, "date": a["date"], "support_count": len(a["supports"]),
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
    parser.add_argument("--compare-lambda42-positive-counts", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("comparison output already exists")
    atomic_write_json(args.output, compare(args.reference, args.actual,
        r19_only_supports_disabled=args.r19_only_supports_disabled,
        compare_positive_counts=args.compare_lambda42_positive_counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
