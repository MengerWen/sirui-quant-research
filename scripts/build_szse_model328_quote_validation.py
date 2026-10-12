#!/usr/bin/env python3
"""Build complete SZSE quote validation from single-date bounded L1 pages."""
from __future__ import annotations

import argparse
from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
for source in ("因子/algobench/src", "lv2_snapshot_workspace/src", "scripts"):
    sys.path.insert(0, str(ROOT / source))

import pandas as pd
from algobench.config import load_config
from algobench.formal_reference import load_formal_dates, load_formal_universe
from algobench.formal_quote_tick_evidence import build_formal_quote_tick_daily_validations, HISTORY_CALENDAR_DAYS
from algobench.formal_quote_tick_cache import validate_szse_quote_reference_inputs
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_model328_manifest import content_hash
from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.prescreen_runtime import publish_file
from algobench.formal_raw_bank_startup import object_publication_settings
from algobench.formal_quote_tick_collection import read_daily_bars


def history_dates(canonical):
    first = pd.Timestamp(canonical[0]).date()
    start = first - timedelta(days=HISTORY_CALENDAR_DAYS)
    context = []
    while start < first:
        if start.weekday() < 5: context.append(start.isoformat())
        start += timedelta(days=1)
    return tuple(context) + tuple(canonical)


def run(args):
    started = time.perf_counter()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("quote validation checkout differs")
    cfg = load_config(args.config)
    canonical = args.dates_file.read_text(encoding="utf-8").splitlines()
    if len(canonical) != 601 or canonical != load_formal_dates(cfg, start_date=canonical[0], end_date=canonical[-1]):
        raise ValueError("quote validation requires the complete accepted 601-day calendar")
    universe = load_formal_universe(cfg, canonical)
    codes = sorted(universe.code.astype(str).unique())
    if len(universe) != 1719612: raise ValueError("quote validation stock-day coverage differs")
    identity = dict(revision=revision, config_sha256=sha256_file(args.config), dates_sha256=sha256_file(args.dates_file),
        stock_keys_sha256=content_hash(universe[["date", "code"]].astype(str).to_dict("records")), codes=codes,
        input_policy="single-date-code-range-v1", history_calendar_days=HISTORY_CALENDAR_DAYS)
    args.output_root.mkdir(parents=True, exist_ok=True)
    args.hot_root.mkdir(parents=True, exist_ok=True)
    path = args.output_root / "run_identity.json"
    if path.exists():
        if not args.resume or json.loads(path.read_text()) != identity: raise ValueError("quote resume identity differs")
    elif args.resume:
        raise ValueError("quote resume requires the original identity")
    else:
        atomic_write_json(path, identity)
    publisher = object_publication_settings(args)
    artifacts, bars, timings = [], [], []
    for day in history_dates(canonical):
        observe_scope_resources()
        receipt_path = args.output_root / "l1-bars" / day / "COMPLETE.json"
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text())
            if receipt["identity_sha256"] != content_hash(identity): raise ValueError("quote day receipt identity differs")
            for item in receipt["artifacts"]:
                if sha256_file(Path(item["path"])) != item["sha256"]: raise ValueError("quote day artifact hash differs")
            frame = pd.read_parquet(receipt["artifacts"][0]["path"])
        else:
            phase = time.perf_counter()
            frame, telemetry = read_daily_bars(day, codes)
            local = args.hot_root / "l1-bars" / day
            local.mkdir(parents=True, exist_ok=False)
            frame.to_parquet(local / "bars.parquet", index=False)
            atomic_write_json(local / "query.json", telemetry)
            components = []
            for name in ("bars.parquet", "query.json"):
                target = args.output_root / "l1-bars" / day / name
                digest = publish_file(local / name, target, object_publication=publisher, remove_source=True)
                components.append(dict(path=str(target), sha256=digest))
            receipt = dict(date=day, identity_sha256=content_hash(identity), artifacts=components, rows=len(frame),
                           scope_resource_observation=observe_scope_resources())
            atomic_write_json(local / "COMPLETE.json", receipt)
            publish_file(local / "COMPLETE.json", receipt_path, object_publication=publisher)
            timings.append(dict(date=day, rows=len(frame), wall_seconds=time.perf_counter() - phase))
        artifacts.extend(receipt["artifacts"])
        bars.append(frame)
        atomic_write_json(args.hot_root / "progress.json", dict(stage="l1_collection", date=day,
            completed_dates=len(bars), expected_dates=len(history_dates(canonical)), elapsed_seconds=time.perf_counter()-started))
        print(json.dumps(dict(stage="l1_collection", date=day, completed_dates=len(bars), rows=len(frame))), flush=True)
    collection = dict(identity=identity, artifacts=artifacts, dates=list(history_dates(canonical)), timings=timings)
    collection_path = args.output_root / "collection_manifest.json"
    atomic_write_json(args.hot_root / "collection_manifest.json", collection)
    collection_hash = publish_file(args.hot_root / "collection_manifest.json", collection_path, object_publication=publisher)
    proof = dict(status="accepted", policy="single-date-code-range-v1", revision=revision,
                 collection_manifest=dict(path=str(collection_path), sha256=collection_hash), date_count=len(bars),
                 field_units="unadjusted raw CNY daily prices; raw share volume, turnover and trade count")
    atomic_write_json(args.hot_root / "source-proof.json", proof)
    proof_hash = publish_file(args.hot_root / "source-proof.json", args.output_root / "source-proof.json", object_publication=publisher)
    frame = pd.concat(bars, ignore_index=True)
    frame.attrs["bounded_query_evidence"] = dict(policy="single-date-code-range-v1",
        source_proof_path=str(args.output_root / "source-proof.json"), source_proof_sha256=proof_hash,
        collection_manifest_sha256=collection_hash)
    def provider(start, end, requested_codes):
        if tuple(requested_codes) != tuple(codes): raise ValueError("quote provider stock universe differs")
        return frame
    atomic_write_json(args.hot_root / "progress.json", dict(stage="quote_validation", completed_l1_dates=len(bars)))
    payloads = build_formal_quote_tick_daily_validations(universe, canonical, daily_bar_provider=provider)
    references = []
    for day in canonical:
        expected = sorted(universe.loc[universe.date.astype(str).eq(day), "code"].astype(str))
        document = dict(schema_version="szse-quote-tick-reference-v1", exchange="XSHE", date=day, expected_codes=expected,
            quote_tick_daily_validation=payloads[day], source_proof=dict(path=str(args.output_root / "source-proof.json"), sha256=proof_hash))
        relative = Path("XSHE") / day / "quote-reference.json"
        atomic_write_json(args.hot_root / relative, document)
        digest = publish_file(args.hot_root / relative, args.output_root / relative, object_publication=publisher, remove_source=True)
        references.append(dict(date=day, path=str(args.output_root / relative), sha256=digest))
    verified_inputs = validate_szse_quote_reference_inputs(args.output_root)
    result = dict(status="accepted", revision=revision, dates=canonical, stock_days=len(universe), l2_sql_calls=0,
        scoring_calls=0, quote_references=references, input_identity=verified_inputs,
        business_wall_seconds=time.perf_counter()-started, scope_resource_observation=observe_scope_resources())
    atomic_write_json(args.hot_root / "QUOTE_VALIDATION_RESULT.json", result)
    publish_file(args.hot_root / "QUOTE_VALIDATION_RESULT.json", args.output_root / "QUOTE_VALIDATION_RESULT.json", object_publication=publisher)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "dates-file", "output-root", "hot-root"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--object-publication-prefix")
    parser.add_argument("--object-publication-mount", type=Path)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
