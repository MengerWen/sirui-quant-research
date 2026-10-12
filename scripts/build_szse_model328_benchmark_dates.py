#!/usr/bin/env python3
"""Freeze pressure and ordinary dates from accepted historical load evidence."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.formal_model328_manifest import content_hash
from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.formal_factor_resources import observe_scope_resources


def select_dates(metrics, canonical):
    by_day = {row["date"]: row for row in metrics}
    if len(by_day) != len(metrics) or set(by_day) != set(canonical):
        raise ValueError("benchmark load evidence must cover the exact canonical calendar")
    required = ["2026-01-13", "2024-12-30"]
    ordinary = ["2026-04-22", "2025-04-02"]
    ranked = sorted(metrics, key=lambda row:(-row["f40_match_wall_seconds"], -row["f40_candidates"], row["date"]))
    pressure = required + [row["date"] for row in ranked if row["date"] not in required + ordinary][:3]
    if set(ordinary) & set(pressure) or not set(required + ordinary) <= set(canonical):
        raise ValueError("historical ordinary/pressure benchmark classes overlap or are absent")
    candidates = sorted((row for row in metrics if row["date"] not in pressure + ordinary),
                        key=lambda row:(row["f40_match_wall_seconds"], row["f40_candidates"], row["date"]))
    if not candidates: raise ValueError("ordinary upper-load sample is absent")
    ordinary.append(candidates[min(len(candidates)-1, int(.9*(len(candidates)-1)))]["date"])
    return pressure, ordinary


def verify_match_receipt(path, expected_content_hash):
    match = json.loads(path.read_text())
    if content_hash(match) != expected_content_hash:
        raise ValueError("historical F40 match receipt content identity differs")
    return match, sha256_file(path)


def run(args):
    observe_scope_resources()
    canonical = args.dates_file.read_text().splitlines()
    if len(canonical) != 601: raise ValueError("date classification requires the accepted full calendar")
    collection = json.loads(args.collection_manifest.read_text())
    stages = json.loads(args.f40_stages.read_text())
    matches = next(row for row in stages["stages"] if row["stage"] == "match_1")["daily_receipt_hashes"]
    if set(matches) != set(canonical) or len(collection["files"]) != 601:
        raise ValueError("full historical collection/F40 receipt coverage differs")
    def read(row):
        day = row["date"]
        path = args.f40_root / "f40_stages/match_1" / ("date="+day) / "receipt.json"
        match, digest = verify_match_receipt(path, matches[day])
        timing_path = Path(row["immutable_source_root"]) / "daily_evidence" / ("date="+day) / "collection_timing.json"
        timing = json.loads(timing_path.read_text())
        return dict(date=day, f40_match_wall_seconds=match["wall_seconds"], f40_candidates=match["counts"]["candidates"],
            collection_wall_seconds=timing["collection_and_publication_wall_seconds"],
            f40_receipt=dict(path=str(path), sha256=digest, content_sha256=matches[day], business_revision=stages["business_revision"]),
            collection_timing=dict(path=str(timing_path), sha256=sha256_file(timing_path),
                                   business_revision=row["source_business_revision"]),
            timing_scope="structural collection/F40 matching; load clue, not full factor timing")
    with ThreadPoolExecutor(max_workers=4) as pool:
        metrics = list(pool.map(read, collection["files"]))
    pressure, ordinary = select_dates(metrics, canonical)
    by_day = {row["date"]:row for row in metrics}
    reports = [ROOT / "reports/2026-09/2026-09-12-old-factor-performance-implementation.md",
               ROOT / "reports/2026-10/2026-10-10-old-factor-recompute-preparation.md"]
    evidence = [dict(date=day, date_class="pressure" if day in pressure else "ordinary", load=by_day[day],
        reason=("historical complete-factor pressure day and high memory evidence" if day == "2026-01-13" else
                "historical complete structural pressure day" if day == "2024-12-30" else
                "top remaining structural exact-match wall time" if day in pressure else
                "historical ordinary reference day" if day in ordinary[:2] else "90th percentile of remaining structural match load"))
        for day in pressure + ordinary]
    result = dict(schema_version="szse-model328-benchmark-dates-v1", canonical_dates_sha256=content_hash(canonical),
        priority_dates=pressure, ordinary_dates=ordinary, selection_evidence=evidence,
        source_reports=[dict(path=str(p), sha256=sha256_file(p)) for p in reports],
        full_load_evidence=metrics, classifications_frozen_before_factor_benchmark=True,
        l2_sql_calls=0, scoring_calls=0)
    result["content_sha256"] = content_hash(result)
    atomic_write_json(args.output, result)
    print(json.dumps(dict(priority_dates=pressure, ordinary_dates=ordinary, content_sha256=result["content_sha256"])), flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dates-file", "collection-manifest", "f40-stages", "f40-root", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    return run(parser.parse_args())


if __name__ == "__main__": raise SystemExit(main())
