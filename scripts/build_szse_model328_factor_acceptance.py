#!/usr/bin/env python3
"""Verify complete model coverage and seal the accepted four-source factor bank."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
for name in ("因子/algobench/src", "lv2_snapshot_workspace/src", "scripts"):
    sys.path.insert(0, str(ROOT / name))

import numpy as np
import pandas as pd
from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES, validate_performance_gate, performance_required
from algobench.formal_factor_performance_contract import business_code_identity, guard_business_acceptance
from algobench.formal_model328_manifest import load_feature_manifest, source_columns, content_hash
from algobench.formal_model328_sources import validate_source_keys
from algobench.formal_raw_bank_startup import object_publication_settings
from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.prescreen_runtime import publish_file
from build_szse_model328_performance_gate import read_reference


def validate_day_frames(day, manifest, identity, merged, sources, receipt):
    """Preserve each source's values and missingness under the model mapping."""
    codes = merged.code.astype(str).tolist()
    columns = [item["model_column"] for item in manifest["features"]]
    validate_source_keys(merged, day, codes, columns)
    if codes != sorted(codes) or content_hash(codes) != identity["stock_keys_sha256"][day]:
        raise ValueError("merged stock-day keys differ from the accepted full universe")
    if set(sources) != set(SOURCES): raise ValueError("complete day requires all four sources")
    missing = {}
    for source in SOURCES:
        frame = sources[source]
        original = list(source_columns(manifest, source))
        validate_source_keys(frame, day, codes, original)
        mapping = {item["original_column"]:item["model_column"] for item in manifest["features"] if item["source"] == source}
        expected = frame[original].rename(columns=mapping)
        pd.testing.assert_frame_equal(merged[list(mapping.values())], expected, check_exact=True)
        values = frame[original].to_numpy(float)
        if source == "old" and (np.abs(values[np.isfinite(values)]) > 1 + 1e-12).any():
            raise ValueError("old256 values violate the bounded bank contract")
        missing[source] = dict(rows=len(frame), all_nan_rows=int(np.isnan(values).all(axis=1).sum()),
            missing_by_column={mapping[name]:int(frame[name].isna().sum()) for name in original})
    pressure = day in identity["priority_dates"]
    if (receipt.get("date_class") != ("pressure" if pressure else "ordinary") or
            not receipt.get("business_correctness_passed") or not receipt.get("resource_passed") or
            not 0 < receipt.get("business_wall_seconds", float("inf")) < float("inf") or
            (not pressure and performance_required(identity) and (not receipt.get("complete_business_timing") or
                not receipt.get("performance_passed") or not 0 < receipt["business_wall_seconds"] <= 300.))):
        raise ValueError("final day correctness/resource/classification/performance acceptance differs")
    return dict(date=day, rows=len(merged), columns=len(columns), missing=missing,
        date_class=receipt["date_class"], business_wall_seconds=receipt["business_wall_seconds"],
        complete_business_timing=receipt.get("complete_business_timing"),
        source_receipts=receipt["source_receipts"], business_correctness_passed=True,
        performance_passed=receipt.get("performance_passed"), performance_policy=identity.get("performance_policy", "strict"))


def validate_full_coverage(identity, days, *, stock_days=1719612, date_count=601, no_l2_facts=4999):
    if ([row["date"] for row in days] != identity["canonical_dates"] or len(days) != date_count or
            sum(row["rows"] for row in days) != stock_days or
            sum(row["no_l2_facts"] for row in days) != no_l2_facts):
        raise ValueError("factor bank calendar/stock-day/no-L2-fact coverage differs")
    return dict(dates=date_count, stock_days=stock_days, no_l2_facts=no_l2_facts,
        sources={name:dict(dates=len(days), stock_days=sum(row["missing"][name]["rows"] for row in days)) for name in SOURCES},
        missing_by_column={name:sum(row["missing"][source]["missing_by_column"][name] for row in days)
            for source in SOURCES for name in days[0]["missing"][source]["missing_by_column"]})


def accepted_artifact(store, receipt, role):
    items = [x for x in receipt["artifacts"] if x["role"] == role]
    if len(items) != 1: raise ValueError("accepted source artifact role is ambiguous")
    return Path(items[0]["path"])


def validate_source_science(store, day, source, receipt, panel, audit):
    if source.startswith("cancel_"):
        from algobench.formal_cancel_source import validate_direction
        return validate_direction(panel, audit, day, panel.code.tolist())
    if source == "depth":
        from algobench.depth_match_run import validate_panel
        validate_panel(panel, audit, dict(date=day, codes=panel.code.tolist()))
        source_manifest = json.loads(accepted_artifact(store, receipt, "manifest").read_text())
        return source_manifest["acceptance"]
    identities = audit[["acceptance_path", "acceptance_sha256"]].drop_duplicates()
    if len(identities) != 1: raise ValueError("old256 day must bind one complete scientific acceptance")
    path = Path(identities.acceptance_path.iloc[0]).resolve()
    if store.root not in path.parents or store._hash(path) != identities.acceptance_sha256.iloc[0]:
        raise ValueError("old256 complete scientific acceptance path/hash differs")
    old = json.loads(path.read_text())
    if (not old.get("passed") or not old.get("business_correctness_passed") or old.get("dates") != [day] or
            old.get("formal_column_count") != 256 or old.get("diagnostic_column_count") != 0 or
            not all(old.get(name) for name in ("order_audits", "state_comparisons", "purpose_comparisons", "context_comparisons", "panel_invariants"))):
        raise ValueError("old256 scientific acceptance lacks complete order/state/purpose/context evidence")
    return old


def validate_attempts(store, specification):
    actual = {p.name for p in (store.root / "attempts").iterdir() if p.is_dir()}
    supplied = {row["attempt"] for row in specification["attempts"]}
    if actual != supplied or len(supplied) != len(specification["attempts"]):
        raise ValueError("final acceptance must account for every production attempt")
    result = []
    for row in specification["attempts"]:
        attempt = row["attempt"]
        from algobench.formal_factor_continuation import attempt_execution
        execution = attempt_execution(store, attempt, read_receipt=read_reference)
        path = Path(row["guard"]["path"])
        if sha256_file(path) != row["guard"]["sha256"]: raise ValueError("attempt guard hash differs")
        guard = json.loads(path.read_text())
        if guard.get("end_ts") is None or guard.get("git_revision") != execution["revision"]:
            raise ValueError("attempt has not exited or belongs to another revision")
        command = guard.get("argv", [])
        if ("--attempt" not in command or command[command.index("--attempt")+1] != attempt or
                "--output-root" not in command or Path(command[command.index("--output-root")+1]).resolve() != store.root):
            raise ValueError("attempt guard does not bind the production command/output")
        outcome = store.read_json(Path("attempts") / attempt / "result.json", optional=True)
        if outcome is None:
            if guard.get("exit_code") == 0: raise ValueError("successful command lacks its production outcome")
            snapshots = [json.loads(p.read_text()) for p in (store.root / "attempts" / attempt / "source_states").glob("*/*.json")]
            failures = [dict(date=x["date"], source=x["source"], attempt=attempt, failure_kind="guard_exit")
                        for x in snapshots if x["status"] != "accepted"]
            if not failures: raise ValueError("interrupted command lacks affected source recovery evidence")
            outcome = dict(failures=failures)
        unresolved = []
        for failure in outcome.get("failures", []):
            receipt = store.load(failure["date"], failure["source"])
            if receipt is None or receipt["attempt"] == attempt:
                unresolved.append(failure)
        if unresolved: raise ValueError("production attempt has unresolved source/day failures")
        if guard.get("exit_code") == 0:
            seconds = guard_business_acceptance(guard, execution)
        else:
            if not outcome.get("failures") or not row.get("repair_reason"):
                raise ValueError("failed production command lacks identified and accepted repair")
            seconds = (guard.get("business_command_timing") or {}).get("active_wall_seconds")
        result.append(dict(attempt=attempt, guard=row["guard"], exit_code=guard.get("exit_code"),
            business_wall_seconds=seconds, failures=outcome.get("failures", []), unresolved_failures=[],
            repair_reason=row.get("repair_reason"), resource_usage=guard.get("resource_usage"),
            execution_identity=execution))
    if not result or not any(row["exit_code"] == 0 for row in result):
        raise ValueError("complete bank requires a normally exited accepted production command")
    return result


def build(args):
    identity = json.loads((args.run_root / "run_identity.json").read_text())
    manifest = load_feature_manifest(args.feature_manifest)
    if manifest["content_sha256"] != identity["scientific_identity"]["feature_manifest_sha256"]:
        raise ValueError("final feature manifest differs from the production identity")
    store = ReceiptStore(args.run_root, args.hot_root, identity, manifest, publisher=object_publication_settings(args))
    gate = json.loads(args.performance_gate.read_text())
    validate_performance_gate(gate, identity, read_receipt=read_reference)
    attempts = validate_attempts(store, json.loads(args.attempt_spec.read_text()))
    if not any(row["exit_code"] == 0 and row["execution_identity"]["business_code"] == business_code_identity(ROOT)
               for row in attempts):
        raise ValueError("final verification business source differs from qualified production")
    if sha256_file(args.collection_manifest) != "e7e318b74c6a5bc58250e7c47e3d11c626b66fb8d714ad28845f8aa1dffcf3c6":
        raise ValueError("sealed full-period source inventory differs")
    collection = json.loads(args.collection_manifest.read_text())
    canonical_inputs = {x["date"]:x for x in collection["files"]}
    if set(canonical_inputs) != set(identity["canonical_dates"]):
        raise ValueError("sealed source inventory calendar differs")
    days = []
    for day in identity["canonical_dates"]:
        receipts = {name:store.load(day, name) for name in (*SOURCES, "model328")}
        if any(value is None for value in receipts.values()): raise ValueError("final factor bank has unaccepted days/sources")
        panels, sciences = {}, {}
        for name in SOURCES:
            panel = pd.read_parquet(accepted_artifact(store, receipts[name], "panel"))
            audit = pd.read_parquet(accepted_artifact(store, receipts[name], "audit"))
            panels[name] = panel
            sciences[name] = validate_source_science(store, day, name, receipts[name], panel, audit)
        merged = pd.read_parquet(accepted_artifact(store, receipts["model328"], "panel"))
        summary = validate_day_frames(day, manifest, identity, merged, panels, receipts["model328"])
        old_root = Path(pd.read_parquet(accepted_artifact(store, receipts["old"], "audit")).acceptance_path.iloc[0]).parent
        accounting = pd.read_parquet(old_root / "universe_accounting.parquet")
        if accounting.date.tolist() != [day] or accounting.actual_stocks.tolist() != [len(merged)]:
            raise ValueError("old256 universe accounting differs")
        old_no_facts = int(accounting.no_evidence_stocks.sum())
        input_reference = canonical_inputs[day]
        input_path = Path(input_reference["input_receipt_path"])
        if sha256_file(input_path) != input_reference["input_receipt_sha256"]:
            raise ValueError("sealed daily source input receipt changed")
        original_input = json.loads(input_path.read_text())
        if (original_input["date"] != day or original_input["stock_days"] != len(merged) or
                original_input["no_evidence_stock_days"] != sciences["depth"]["no_l2_facts"]):
            raise ValueError("original no-L2-fact stock-day coverage differs from the recomputed source")
        summary["old_empty_window_stocks"] = old_no_facts
        summary["no_l2_facts"] = original_input["no_evidence_stock_days"]
        summary["original_input_receipt"] = dict(path=str(input_path), sha256=input_reference["input_receipt_sha256"])
        summary["merged_receipt_sha256"] = store.receipt_hash(day, "model328")
        days.append(summary)
        store.write_json(Path("final-days") / (day + ".json"), summary)
        atomic_write_json(args.hot_root / "acceptance-progress.json", dict(stage="daily_acceptance", date=day, accepted_dates=len(days)))
        print(json.dumps(dict(stage="daily_acceptance", date=day, accepted_dates=len(days))), flush=True)
    coverage = validate_full_coverage(identity, days)
    history = store.read_json("resource_history.json")
    if (not history or history.get("violation") or not history.get("samples") or
            not 0 <= history["hot_staging_peak_bytes"] <= history["hot_staging_limit_bytes"] <= 8*1024**3):
        raise ValueError("final hot staging resource acceptance differs")
    final = dict(status="accepted", attempts=attempts, unresolved_failures=[], identity=identity,
        performance_gate=dict(path=str(args.performance_gate), sha256=sha256_file(args.performance_gate)),
        resource_history=history, coverage=coverage, day_receipts=days)
    store.write_json("final_acceptance.json", final)
    result = dict(schema_version="szse-model328-factor-bank-result-v1", status="accepted", passed=True,
        business_correctness_passed=True, performance_passed=all(day["performance_passed"] for day in days),
        performance_policy=identity.get("performance_policy", "strict"), columns=identity["model_columns"],
        source_counts=manifest["source_counts"], identity=identity, coverage=coverage,
        final_acceptance_sha256=store._hash(store.root / "final_acceptance.json"), unresolved_failures=[])
    store.write_json("FACTOR_BANK_RESULT.json", result)
    return result


def seal(args):
    from result_transfer_contract import publish, verify
    import psutil
    root = args.run_root.resolve(strict=True)
    if args.hot_root.resolve().is_relative_to(root): raise ValueError("seal telemetry must be outside the immutable result")
    publisher = object_publication_settings(args)
    if publisher is None: raise ValueError("sealing requires direct object-store readback")
    result = json.loads((root / "FACTOR_BANK_RESULT.json").read_text())
    if result.get("status") != "accepted" or not result.get("passed") or result.get("unresolved_failures"):
        raise ValueError("only complete accepted factor banks can be sealed")
    for process in psutil.process_iter(["pid", "cmdline", "status", "uids"]):
        info = process.info
        if info["pid"] == os.getpid() or info["status"] == psutil.STATUS_ZOMBIE: continue
        if info["uids"] and info["uids"].real != os.getuid(): continue
        command = " ".join(info["cmdline"] or [])
        if str(root) in command and "run_szse_model328_factor_recompute.py" in command:
            raise ValueError("factor production still references the result being sealed")
    if (root / "_SUCCESS").exists(): raise ValueError("factor bank is already sealed")
    publication = publish(root, producer="szse-model328-factor-bank", producer_host=__import__("socket").gethostname(),
        git_revision=result["identity"]["revision"], run_id=root.name, hash_workers=4)
    verified = verify(root, expected_producer="szse-model328-factor-bank", expected_host=__import__("socket").gethostname(),
        expected_revision=result["identity"]["revision"], expected_run_id=root.name, hash_workers=4)
    inventory = json.loads((root / "TRANSFER_MANIFEST.json").read_text())
    def check(item):
        if publisher.readback_sha256(root / item["path"]) != item["sha256"]:
            raise ValueError("sealed factor artifact differs on direct object-store readback")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(check, inventory["files"]))
    for name in ("TRANSFER_MANIFEST.json", "_SUCCESS"):
        if publisher.readback_sha256(root / name) != sha256_file(root / name):
            raise ValueError("factor seal control differs on direct object-store readback")
    if args.formal_link is None: raise ValueError("formal link path is required for final publication")
    link = args.formal_link
    if link.exists() or link.is_symlink():
        if not link.is_symlink(): raise ValueError("formal factor entry is not a replaceable symbolic link")
    link.parent.mkdir(parents=True, exist_ok=True)
    temporary = link.with_name(link.name + ".model328." + str(os.getpid()))
    temporary.symlink_to(root, target_is_directory=True)
    os.replace(temporary, link)
    if link.resolve(strict=True) != root or sha256_file(link / "FACTOR_BANK_RESULT.json") != sha256_file(root / "FACTOR_BANK_RESULT.json"):
        raise ValueError("published formal factor entry is unreadable or differs")
    receipt = dict(status="sealed_and_published", publication=publication, verification=verified,
        direct_object_readback_files=len(inventory["files"])+2, formal_link=str(link), physical_root=str(root),
        sealed_at_utc=datetime.now(timezone.utc).isoformat())
    atomic_write_json(args.hot_root / "seal-publication.json", receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--hot-root", type=Path, required=True)
    parser.add_argument("--feature-manifest", type=Path)
    parser.add_argument("--performance-gate", type=Path)
    parser.add_argument("--attempt-spec", type=Path)
    parser.add_argument("--collection-manifest", type=Path)
    parser.add_argument("--formal-link", type=Path)
    parser.add_argument("--seal", action="store_true")
    parser.add_argument("--object-publication-prefix")
    parser.add_argument("--object-publication-mount", type=Path)
    args = parser.parse_args()
    args.hot_root.mkdir(parents=True, exist_ok=True)
    print(json.dumps(seal(args) if args.seal else build(args), ensure_ascii=False))
    return 0


if __name__ == "__main__": raise SystemExit(main())
