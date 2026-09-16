#!/usr/bin/env python3
"""Validate completed raw-bank artifacts and report the independent 300s gate."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from algobench.formal_raw_bank_startup import file_identity
from algobench.formal_panel import resolve_day_manifest
from algobench.ml.artifacts import atomic_write_json
from algobench.paths import intraday_label_shard_path, intraday_label_shard_manifest_path, formal_panel_telemetry_path
from algobench.formal_exactness import identities_sha256
from algobench.formal_day_buckets import day_bucket_committed
from algobench.formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
from algobench.formal_raw_bank_diagnostics import verify_published_order_audits
from validate_formal_response_single_day_acceptance import _validate_guard as validate_guard_evidence


def guard_acceptance(result, guard):
    events = [guard.get(name, {}).get("events_delta", {}) for name in ("scope", "parent_slice")]
    usage = guard.get("resource_usage", {})
    wall = usage.get("wall_seconds")
    peak = usage.get("memory_peak_bytes")
    memory_limit = {
        "100G": 100 * 1024**3,
        "110000000000": 110_000_000_000,
        "123480309760": 123_480_309_760,
    }.get(guard.get("memory_max"))
    correct = bool(result.get("passed") and guard.get("exit_code") == 0
        and guard.get("sentinel_exit_code") == 0 and not guard.get("killed_by_guard")
        and memory_limit is not None and guard.get("lock_name") == "heavy_task"
        and not guard.get("watchdog", {}).get("triggered")
        and not guard.get("guard_error") and all(key in event and event[key] == 0 for event in events for key in ("oom", "oom_kill", "max"))
        and peak is not None and 0 < peak <= memory_limit
        and guard.get("git_revision") == result.get("business_revision"))
    cold = bool(result.get("full_factor_bank_benchmark") and not result.get("diagnostic_stock")
        and not result.get("profile_instrumented")
        and not result.get("labels_built") and not result.get("f40_reuse_roots")
        and not result.get("reused_dates") and result.get("runner_body_300s_pass"))
    return dict(business_correctness_passed=correct,
        performance_passed=bool(correct and cold and wall is not None and 0 < wall <= 300),
        business_wall_seconds=wall, memory_peak_bytes=peak,
        memory_limit_bytes=memory_limit,
        memory_headroom_bytes=memory_limit-peak if memory_limit is not None and peak is not None else None)


def retained_panel_invariant_telemetry(receipt, *, date, expected_codes):
    """Rehydrate the scale audit needed by panel checks from compact retention."""
    suffix = "/quality_v1__panel_invariant_audit.parquet"
    candidates = [name for name in receipt.get("retained_files", {})
                  if name == suffix[1:] or name.endswith(suffix)]
    if len(candidates) != 1:
        raise ValueError("compact retention panel invariant audit is missing or ambiguous")
    name = candidates[0]
    root = Path(receipt["root"]).resolve()
    path = (root / name).resolve()
    if Path(name).is_absolute() or not path.is_relative_to(root):
        raise ValueError("compact retention panel invariant audit escapes its root")
    if file_identity(path)["file_sha256"] != receipt["retained_files"][name]:
        raise ValueError("compact retention panel invariant audit content changed")
    frame = pq.read_table(path).to_pandas()
    required = ["date", "code", "side", "raw_order_inequality_passed",
                "lower_mean", "upper_mean", "lower_only_contribution"]
    if list(frame.columns) != required or frame.empty:
        raise ValueError("compact retention panel invariant audit schema is invalid")
    frame["date"] = frame["date"].astype(str)
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    frame["side"] = frame["side"].astype(str)
    audit_codes = set(frame["code"])
    if (set(frame["date"]) != {str(date)} or frame.duplicated(["code", "side"]).any()
        or not audit_codes.issubset(set(expected_codes))
        or set(frame["side"]) != {"buy", "sell"}
        or len(frame) != 2 * len(audit_codes)):
        raise ValueError("compact retention panel invariant audit coverage is invalid")
    numeric = frame[["lower_mean", "upper_mean", "lower_only_contribution"]].to_numpy(float)
    if (not np.isfinite(numeric).all() or (frame["lower_only_contribution"].to_numpy(float) < 0).any()
        or not frame["raw_order_inequality_passed"].astype(bool).all()):
        raise ValueError("compact retention panel invariant audit values are invalid")
    telemetry = []
    for code, rows in frame.groupby("code", sort=True):
        by_side = {row.side: {
            "lower_mean": float(row.lower_mean),
            "upper_mean": float(row.upper_mean),
            "lower_only_contribution": float(row.lower_only_contribution),
        } for row in rows.itertuples(index=False)}
        telemetry.append({"code": code, "fast_cancel_scale_invariant": {
            "raw_order_inequality_passed": True, "by_side": by_side,
        }})
    return telemetry


def panel_invariants(frame, stock_telemetry=None):
    """Check subset inequalities under the common all-new-order denominator."""
    rows = []
    for lower, upper in (("f05_fleet_c", "f03_curg_hybrid_c"),
                         ("f06_touchfleet_c", "f05_fleet_c"),
                         ("f31_hcrun_c", "f30_longrun_c"),
                         ("f04_fastcancel_1s_c", "f04_fastcancel_3s_c")):
        for side in ("buy", "sell"):
            suffix = f"__side_{side}__den_all_orders__win_0930_0935"
            a, b = frame[lower + suffix].to_numpy(float), frame[upper + suffix].to_numpy(float)
            finite = np.isfinite(a) & np.isfinite(b)
            bound = np.zeros(len(frame))
            if lower == "f04_fastcancel_1s_c" and stock_telemetry is not None:
                stocks = {row["code"]: row for row in stock_telemetry}
                for position, code in enumerate(frame["code"].astype(str)):
                    if not finite[position]:
                        continue
                    audit = stocks[code]["fast_cancel_scale_invariant"]
                    item = audit["by_side"][side]
                    if (not audit["raw_order_inequality_passed"]
                        or not np.isfinite([item["lower_mean"], item["upper_mean"], item["lower_only_contribution"]]).all()
                        or item["lower_only_contribution"] < 0
                        or abs(a[position] - item["lower_mean"]) > 1e-12
                        or abs(b[position] - item["upper_mean"]) > 1e-12):
                        raise ValueError("fast cancellation panel differs from its order-level audit")
                    bound[position] = item["lower_only_contribution"]
            excess = a[finite] - b[finite] - bound[finite]
            row = dict(lower=lower, upper=upper, side=side,
                checked_stock_days=int(finite.sum()), violation_count=int((excess > 1e-12).sum()),
                maximum_excess=float(excess.max()) if len(excess) else None,
                coverage_bound_stock_days=int(np.count_nonzero(bound)))
            rows.append(row)
    if any(row["violation_count"] for row in rows):
        raise ValueError(f"common-denominator panel invariant failed: {rows}")
    return rows


def factor_diagnostics_identity(root, date, record, *, compression=None):
    manifest = resolve_day_manifest(record)
    retention = record.get("retention_reference")
    if retention is not None:
        path = Path(retention["path"])
        if file_identity(path)["file_sha256"] != retention["sha256"]:
            raise ValueError("compact retention receipt differs from its result reference")
        return manifest, dict(
            date=date, path=str(path.resolve()), file_sha256=retention["sha256"],
            artifact="compact_retention_receipt",
        )
    path = formal_panel_telemetry_path(root, date, window_token=manifest["factor_window_token"])
    if compression == "gzip":
        path = path.with_suffix(path.suffix + ".gz")
    elif compression is not None:
        raise ValueError("unsupported committed factor diagnostics compression")
    reference = record.get("manifest_reference")
    if reference is not None:
        if reference.get("compression") != compression or Path(reference["path"]).resolve() != path.resolve():
            raise ValueError("committed factor diagnostics path or compression differs from the launch identity")
        identity = dict(date=date, path=str(path.resolve()), file_sha256=reference["sha256"])
        if compression is not None:
            identity["compression"] = compression
    else:
        if compression is not None:
            raise ValueError("compressed factor diagnostics require a bound file reference")
        if identities_sha256(json.loads(path.read_text())) != identities_sha256(manifest):
            raise ValueError("committed factor diagnostics differ from the result manifest")
        identity = dict(date=date, **file_identity(path))
    return manifest, identity


def build(root, *, guard_pointer=None):
    root = Path(root).resolve()
    result = json.loads((root / "result.json").read_text())
    config = json.loads((root / "effective_config.json").read_text())
    if result["dates"] != config["selected_dates"]["dates"]:
        raise ValueError("result dates differ from the resolved launch identity")
    guard_pointer = Path(guard_pointer) if guard_pointer else root / "guard_manifest.path"
    guard_path = Path(guard_pointer.read_text().strip())
    guard = json.loads(guard_path.read_text())
    verified_guard = validate_guard_evidence(guard_pointer, revision=result["business_revision"])
    acceptance = guard_acceptance(result, guard)
    acceptance.update(schema_version="open5m-raw-bank-post-exit-acceptance-v1",
        business_revision=result["business_revision"], dates=result["dates"],
        profile_instrumented=bool(result.get("profile_instrumented")),
        profile_stock=result.get("profile_stock") or result.get("diagnostic_stock"),
        formal_column_count=config["registry"]["formal_column_count"],
        diagnostic_column_count=config["registry"]["diagnostic_column_count"],
        full_universe=not bool(result.get("diagnostic_stock")),
        guard_manifest=file_identity(guard_path),
        guard_resource_evidence=verified_guard,
        timing_scope="guard cgroup wall time including business process startup; cold process does not imply cold OS page cache")
    manifests = {m["date"]: m for m in result.get("factor_manifests", [])}
    files = result.get("output_files", [])
    if set(manifests) != set(result["dates"]) or len(files) != len(result["dates"]):
        raise ValueError("missing completed factor dates or shards")
    all_columns = config["registry"]["formal_columns"] + config["registry"]["diagnostic_columns"]
    from algobench.formal_preregister_loader import load_count_proxy_registry
    from algobench.formal_window_state_comparison import verify_current_state_projections
    from algobench.formal_purpose_version_comparison import verify_current_purpose_projections
    from algobench.formal_context_version_comparison import verify_current_context_projections
    registry = load_count_proxy_registry(ROOT/"PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml")
    state_comparisons = []
    purpose_comparisons = []
    context_comparisons = []
    accounting, stages, label_files, invariants, manifest_files, order_audits = [], [], [], [], [], []
    for record in files:
        path = Path(record["path"])
        if file_identity(path)["file_sha256"] != record["sha256"]:
            raise ValueError(f"factor shard hash mismatch: {path}")
        frame = pq.read_table(path).to_pandas()
        days = frame["date"].astype(str).unique()
        if len(days) != 1 or days[0] not in manifests:
            raise ValueError("invalid shard date identity")
        manifest, manifest_identity = factor_diagnostics_identity(root, days[0], manifests[days[0]],
            compression=config.get("day_manifest_compression"))
        manifest_files.append(manifest_identity)
        codes = sorted(frame["code"].astype(str).str.zfill(6))
        if codes != manifest["expected_codes"] or frame.duplicated(["date", "code"]).any():
            raise ValueError("factor stock-day universe is incomplete")
        if not manifest.get("raw_bank_audit_required") or not day_bucket_committed(root,
            date=days[0], codes=codes, required_kinds=tuple(RAW_BANK_AUDIT_SCHEMAS),
            bucket_count=manifest["derived_bucket_count"], window_token=manifest["factor_window_token"]):
            raise ValueError("raw-bank order attribution or complete F40 matching edges are missing")
        audit = verify_published_order_audits(root, manifest)
        order_audits.append(audit)
        stock_telemetry = manifest.get("stock_proxy_bank_telemetry")
        if stock_telemetry is not None:
            state_comparisons.append(dict(date=days[0], **verify_current_state_projections(
                frame, stock_telemetry, registry)))
            purpose_comparisons.append(dict(date=days[0], **verify_current_purpose_projections(
                frame, stock_telemetry, registry)))
            context_comparisons.append(dict(date=days[0], **verify_current_context_projections(
                frame, stock_telemetry, registry)))
        else:
            checks = audit["retention"].get("quality_checks", {})
            required = {"state_projection", "purpose_projection", "context_projection"}
            if set(checks) != required:
                raise ValueError("compact retention quality checks are incomplete")
            state_comparisons.append(dict(date=days[0], **checks["state_projection"]))
            purpose_comparisons.append(dict(date=days[0], **checks["purpose_projection"]))
            context_comparisons.append(dict(date=days[0], **checks["context_projection"]))
            stock_telemetry = retained_panel_invariant_telemetry(
                audit["retention"], date=days[0], expected_codes=codes)
        if not set(all_columns).issubset(frame.columns):
            raise ValueError("factor shard lacks declared formal or diagnostic columns")
        values = frame[all_columns].to_numpy(float)
        if np.isinf(values).any() or (np.abs(values[np.isfinite(values)]) > 1 + 1e-12).any():
            raise ValueError("factor values violate the bounded bank contract")
        invariants.extend(dict(date=days[0], **row) for row in panel_invariants(frame, stock_telemetry))
        accounting.append(dict(date=days[0], expected_stocks=len(codes), actual_stocks=len(frame),
            no_evidence_stocks=manifest["no_evidence_stock_count"],
            finite_factor_values=int(np.isfinite(values).sum())))
        stages.extend(dict(date=days[0], stage=name, seconds=seconds)
            for name, seconds in manifest.get("timing_seconds", {}).items())
        if result.get("labels_built"):
            family = config["window_config"]["label_family_id"]
            label_path = intraday_label_shard_path(root, family, days[0])
            label_manifest_path = intraday_label_shard_manifest_path(root, family, days[0])
            label_manifest = json.loads(label_manifest_path.read_text())
            label_file = file_identity(label_path)
            if label_file["file_sha256"] != label_manifest["parquet_sha256"] or label_manifest["status"] != "success":
                raise ValueError("label shard hash or completion status is invalid")
            labels = pq.read_table(label_path).to_pandas()
            if (labels.duplicated(["date", "code"]).any()
                or sorted(labels["code"].astype(str).str.zfill(6)) != codes
                or set(labels["date"].astype(str)) != {days[0]}
                or label_manifest["expected_codes"] != codes):
                raise ValueError("label coverage differs from factor stock-day universe")
            if set(labels["label_family_id"]) != {family}:
                raise ValueError("label family differs from the frozen evaluation binding")
            for column, count in label_manifest["valid_label_counts"].items():
                if np.isinf(labels[column].to_numpy(float)).any() or int(labels[column].notna().sum()) != count:
                    raise ValueError("label validity counts differ from manifest")
            label_files.append(dict(date=days[0], **label_file,
                manifest=file_identity(label_manifest_path), valid_label_counts=label_manifest["valid_label_counts"]))
    complete = Path(result["complete_manifest_path"])
    if not complete.is_file():
        raise ValueError("complete multiwindow manifest is absent")
    acceptance["complete_manifest"] = file_identity(complete)
    complete_data = json.loads(complete.read_text())
    if result.get("labels_built"):
        family = config["window_config"]["label_family_id"]
        label_state = complete_data["labels"][family]
        if sorted(label_state["processed_dates"] + label_state["skipped_dates"]) != result["dates"]:
            raise ValueError("complete manifest has incomplete labels")
    acceptance["label_files"] = label_files
    acceptance["factor_files"] = files
    acceptance["factor_manifest_files"] = manifest_files
    acceptance["order_audits"] = order_audits
    acceptance["state_comparisons"] = state_comparisons
    acceptance["purpose_comparisons"] = purpose_comparisons
    acceptance["context_comparisons"] = context_comparisons
    acceptance["passed"] = acceptance["business_correctness_passed"]
    pd.DataFrame(accounting).to_parquet(root / "universe_accounting.parquet", index=False)
    pd.DataFrame(stages).to_parquet(root / "stage_metrics.parquet", index=False)
    pd.DataFrame(invariants).to_parquet(root / "panel_invariants.parquet", index=False)
    acceptance["panel_invariants"] = file_identity(root / "panel_invariants.parquet")
    atomic_write_json(root / "FACTOR_BANK_RESULT.json", acceptance)
    return acceptance


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--guard-pointer", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.run_root, guard_pointer=args.guard_pointer), ensure_ascii=False))
