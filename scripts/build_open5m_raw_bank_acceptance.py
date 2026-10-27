#!/usr/bin/env python3
"""Validate completed raw-bank artifacts and report the independent 300s gate."""

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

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
from algobench.formal_raw_bank_diagnostics import verify_published_order_audits, validate_order_audit_verification
from validate_formal_response_single_day_acceptance import _validate_guard as validate_guard_evidence


def guard_acceptance(result, guard):
    events = [guard.get(name, {}).get("events_delta", {}) for name in ("scope", "parent_slice")]
    usage = guard.get("resource_usage", {})
    wall = usage.get("wall_seconds")
    peak = usage.get("memory_peak_bytes")
    correct = bool(result.get("passed") and guard.get("exit_code") == 0
        and guard.get("sentinel_exit_code") == 0 and not guard.get("killed_by_guard")
        and guard.get("memory_max") == "100G" and guard.get("lock_name") == "heavy_task"
        and not guard.get("watchdog", {}).get("triggered")
        and not guard.get("guard_error") and all(key in event and event[key] == 0 for event in events for key in ("oom", "oom_kill", "max"))
        and peak is not None and 0 < peak <= 100 * 1024**3
        and guard.get("git_revision") == result.get("business_revision"))
    cold = bool(result.get("full_factor_bank_benchmark") and not result.get("diagnostic_stock")
        and not result.get("profile_instrumented")
        and not result.get("labels_built") and not result.get("f40_reuse_roots")
        and not result.get("reused_dates") and result.get("runner_body_300s_pass"))
    return dict(business_correctness_passed=correct,
        performance_passed=bool(correct and cold and wall is not None and 0 < wall <= 300),
        business_wall_seconds=wall, memory_peak_bytes=peak,
        memory_headroom_bytes=100*1024**3-peak if peak is not None else None)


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


def factor_diagnostics_identity(root, date, record, *, compression=None, object_publication=None, staging_root=None,
                                verified_readback=None):
    if verified_readback is None:
        manifest = resolve_day_manifest(record, object_publication=object_publication, staging_root=staging_root)
    else:
        verified_record, manifest = verified_readback
        reference = record.get("manifest_reference")
        if (verified_record != record or reference is None or manifest.get("date") != date
                or record.get("date") != date):
            raise ValueError("verified day manifest readback reference differs")
        path = Path(reference["path"])
        digest = object_publication.readback_sha256(path) if object_publication else file_identity(path)["file_sha256"]
        if digest != reference["sha256"]:
            raise ValueError("committed day manifest hash differs from its verified readback")
    path = formal_panel_telemetry_path(root, date, window_token=manifest["factor_window_token"])
    if compression == "gzip":
        path = path.with_suffix(path.suffix + ".gz")
    elif compression is not None:
        raise ValueError("unsupported committed factor diagnostics compression")
    reference = record.get("manifest_reference")
    if reference is not None:
        locate = lambda value: Path(os.path.abspath(value)) if object_publication else Path(value).resolve()
        if reference.get("compression") != compression or locate(reference["path"]) != locate(path):
            raise ValueError("committed factor diagnostics path or compression differs from the launch identity")
        identity = dict(date=date, path=str(locate(path)), file_sha256=reference["sha256"])
        if compression is not None:
            identity["compression"] = compression
    else:
        if compression is not None:
            raise ValueError("compressed factor diagnostics require a bound file reference")
        value = object_publication.read_json(path) if object_publication else json.loads(path.read_text())
        if identities_sha256(value) != identities_sha256(manifest):
            raise ValueError("committed factor diagnostics differ from the result manifest")
        identity = dict(date=date, **(dict(path=str(Path(os.path.abspath(path))), file_sha256=object_publication.readback_sha256(path))
                                    if object_publication else file_identity(path)))
    return manifest, identity


def build(root, *, active_scope_resources=None, audit_workers=1, object_publication=None, audit_staging_root=None,
          completed_order_audits=None, completed_day_manifests=None):
    root = Path(os.path.abspath(root)) if object_publication else Path(root).resolve()
    read_json = object_publication.read_json if object_publication else lambda path: json.loads(Path(path).read_text())
    identity_file = (lambda path: dict(path=os.path.abspath(path), file_sha256=object_publication.readback_sha256(path))) if object_publication else file_identity
    result = read_json(root / "result.json")
    config = read_json(root / "effective_config.json")
    if result.get("feature_manifest") != config.get("feature_manifest"):
        raise ValueError("result feature manifest differs from resolved launch identity")
    feature = config.get("feature_manifest")
    if feature:
        from algobench.formal_model328_manifest import load_feature_manifest, source_columns
        if file_identity(feature["path"])["file_sha256"] != feature["file_sha256"]:
            raise ValueError("feature manifest file hash differs")
        manifest = load_feature_manifest(feature["path"])
        if (manifest["content_sha256"] != feature["content_sha256"] or
                config["registry"]["formal_columns"] != list(source_columns(manifest, "old")) or
                config["registry"]["diagnostic_columns"]):
            raise ValueError("256-column old source contract differs")
    if result["dates"] != config["selected_dates"]["dates"]:
        raise ValueError("result dates differ from the resolved launch identity")
    if active_scope_resources is None:
        guard_pointer = root / "guard_manifest.path"
        guard_path = Path(guard_pointer.read_text().strip())
        guard = json.loads(guard_path.read_text())
        verified_guard = validate_guard_evidence(guard_pointer, revision=result["business_revision"])
        acceptance = guard_acceptance(result, guard)
        guard_identity = file_identity(guard_path)
        timing_scope = "guard cgroup wall time including business process startup; cold process does not imply cold OS page cache"
    else:
        from algobench.formal_factor_resources import validate_scope_resources
        verified_guard = validate_scope_resources(active_scope_resources)
        guard_identity = None
        acceptance = dict(business_correctness_passed=bool(result.get("passed")), performance_passed=False,
                          business_wall_seconds=result["wall_seconds"], memory_peak_bytes=verified_guard["memory_peak_bytes"])
        timing_scope = "old-factor source within the model328 business scope; final process timing and guard exit are accepted by the total runner"
    acceptance.update(schema_version="open5m-raw-bank-post-exit-acceptance-v1",
        business_revision=result["business_revision"], dates=result["dates"],
        profile_instrumented=bool(result.get("profile_instrumented")),
        profile_stock=result.get("profile_stock") or result.get("diagnostic_stock"),
        formal_column_count=config["registry"]["formal_column_count"],
        diagnostic_column_count=config["registry"]["diagnostic_column_count"],
        full_universe=not bool(result.get("diagnostic_stock")),
        guard_manifest=guard_identity,
        guard_resource_evidence=verified_guard,
        timing_scope=timing_scope)
    manifests = {m["date"]: m for m in result.get("factor_manifests", [])}
    files = result.get("output_files", [])
    if set(manifests) != set(result["dates"]) or len(files) != len(result["dates"]):
        raise ValueError("missing completed factor dates or shards")
    all_columns = config["registry"]["formal_columns"] + config["registry"]["diagnostic_columns"]
    from algobench.formal_scope_runtime import validate_contrast_dates
    contrast = result.get("scope_runtime_contrast")
    if contrast != config.get("scope_runtime_contrast"):
        raise ValueError("scope/runtime contrast changed after startup")
    validate_contrast_dates(contrast, result["dates"])
    if contrast:
        acceptance["scope_runtime_contrast"] = contrast
    from algobench.formal_preregister_loader import load_count_proxy_registry
    from algobench.formal_window_state_comparison import verify_current_state_projections
    from algobench.formal_purpose_version_comparison import verify_current_purpose_projections
    from algobench.formal_context_version_comparison import verify_current_context_projections
    if feature:
        from algobench.formal_model328_manifest import load_feature_registry
        registry = load_feature_registry(feature["path"])
    else:
        registry = load_count_proxy_registry(ROOT/"PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml")
    state_comparisons = []
    purpose_comparisons = []
    context_comparisons = []
    accounting, stages, label_files, invariants, manifest_files, order_audits = [], [], [], [], [], []
    registered_source_gaps = []
    production_audits = []
    for record in files:
        path = Path(record["path"])
        if object_publication:
            if audit_staging_root is None:
                raise ValueError("object factor acceptance requires owned local readback staging")
            Path(audit_staging_root).mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix="factor-shard-readback-", dir=audit_staging_root) as temporary:
                local = Path(temporary) / path.name
                object_publication.stage_verified(path, local, expected_sha256=record["sha256"], maximum_bytes=64 * 1024**2)
                frame = pq.read_table(local).to_pandas()
        else:
            if file_identity(path)["file_sha256"] != record["sha256"]:
                raise ValueError(f"factor shard hash mismatch: {path}")
            frame = pq.read_table(path).to_pandas()
        if feature:
            if any(name in frame.columns for name in load_feature_manifest(feature["path"])["excluded_old_columns"]):
                raise ValueError("factor shard includes excluded model outputs")
        days = frame["date"].astype(str).unique()
        if len(days) != 1 or days[0] not in manifests:
            raise ValueError("invalid shard date identity")
        manifest, manifest_identity = factor_diagnostics_identity(root, days[0], manifests[days[0]],
            compression=config.get("day_manifest_compression"), object_publication=object_publication,
            staging_root=audit_staging_root, verified_readback=(completed_day_manifests or {}).get(days[0]))
        manifest_files.append(manifest_identity)
        from algobench.formal_production_source_gaps import validate_gap_rows
        gaps = manifest.get("registered_source_gaps", [])
        if gaps and (not feature or load_feature_manifest(feature["path"])["schema_version"] != "open5m-corrected-344-scope-v3"):
            raise ValueError("registered production source gap requires the current v3 scope")
        validate_gap_rows(frame, all_columns, gaps, days[0])
        registered_source_gaps.extend(gaps)
        from algobench.formal_production_audit import audit_market, daily_production_audit
        market = audit_market(load_feature_manifest(feature["path"])) if feature else None
        if market is not None:
            production_audits.append(daily_production_audit(manifest, market=market))
        codes = sorted(frame["code"].astype(str).str.zfill(6))
        from algobench.formal_day_buckets import formal_day_bucket_root
        from algobench.formal_order_audit_retention import require_order_audits
        require_order_audits(formal_day_bucket_root(root, days[0],
            window_token=manifest["factor_window_token"]), publisher=object_publication)
        if codes != manifest["expected_codes"] or frame.duplicated(["date", "code"]).any():
            raise ValueError("factor stock-day universe is incomplete")
        from algobench.formal_order_audit_storage import required_order_audit_kinds
        if not manifest.get("raw_bank_audit_required") or not day_bucket_committed(root,
            date=days[0], codes=codes, required_kinds=required_order_audit_kinds(manifest.get('order_audit_storage', 'full')),
            bucket_count=manifest["derived_bucket_count"], window_token=manifest["factor_window_token"],
            object_publication=object_publication):
            raise ValueError("raw-bank order attribution or complete F40 matching edges are missing")
        completed_audit = (completed_order_audits(days[0]) if callable(completed_order_audits)
                           else (completed_order_audits or {}).get(days[0]))
        order_audits.append(validate_order_audit_verification(root, manifest, completed_audit,
            object_publication=object_publication) if completed_audit is not None else
            verify_published_order_audits(root, manifest, workers=audit_workers,
                object_publication=object_publication,
                staging_root=Path(audit_staging_root) / days[0] if audit_staging_root else None))
        state_comparisons.append(dict(date=days[0], **verify_current_state_projections(
            frame, manifest["stock_proxy_bank_telemetry"], registry)))
        purpose_comparisons.append(dict(date=days[0], **verify_current_purpose_projections(
            frame, manifest["stock_proxy_bank_telemetry"], registry)))
        context_comparisons.append(dict(date=days[0], **verify_current_context_projections(
            frame, manifest["stock_proxy_bank_telemetry"], registry)))
        if not set(all_columns).issubset(frame.columns):
            raise ValueError("factor shard lacks declared formal or diagnostic columns")
        values = frame[all_columns].to_numpy(float)
        if np.isinf(values).any() or (np.abs(values[np.isfinite(values)]) > 1 + 1e-12).any():
            raise ValueError("factor values violate the bounded bank contract")
        invariants.extend(dict(date=days[0], **row) for row in panel_invariants(frame, manifest["stock_proxy_bank_telemetry"]))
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
    complete_data = object_publication.read_json(complete, optional=True) if object_publication else read_json(complete) if complete.is_file() else None
    if complete_data is None:
        raise ValueError("complete multiwindow manifest is absent")
    acceptance["complete_manifest"] = identity_file(complete)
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
    if registered_source_gaps:
        acceptance["registered_source_gaps"] = registered_source_gaps
    if production_audits:
        acceptance["production_audits"] = production_audits
    from algobench.artifact_io import publication_staging
    for name, values in (("universe_accounting", accounting), ("stage_metrics", stages), ("panel_invariants", invariants)):
        with publication_staging(root / (name + ".parquet"), object_publication=object_publication,
                                 staging_root=audit_staging_root) as local:
            pd.DataFrame(values).to_parquet(local, index=False)
    acceptance["panel_invariants"] = identity_file(root / "panel_invariants.parquet")
    atomic_write_json(root / "FACTOR_BANK_RESULT.json", acceptance,
                      object_publication=object_publication, staging_root=audit_staging_root)
    return acceptance


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    print(json.dumps(build(parser.parse_args().run_root), ensure_ascii=False))
