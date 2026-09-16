"""Verify complete daily audits, retain compact evidence, and release details."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

from .formal_raw_bank_startup import file_identity
from .prescreen_runtime import publish_file


LEGACY_SCHEMA = "raw-bank-verified-daily-retention-v1"
SCHEMA = "raw-bank-verified-daily-retention-v2"
LOCAL_COMMIT_SCHEMA = "raw-bank-local-retention-commit-v2"
DAY_COMMIT_SCHEMA = "raw-bank-compact-day-commit-v1"
INVENTORY_SCHEMA = "raw-bank-retention-inventory-v1"
QUALITY_TABLE_POLICY = "raw-bank-additive-quality-tables-v1"

# Stock and year-stock rows are required for winner-source concentration, but
# retaining those dimensions for every factor/channel table recreates the full
# stock-level telemetry.  The remaining dimensions are the declared pooled and
# condition-stratified mechanism studies.
_POOLED_MECHANISM_DIMENSIONS = frozenset({
    "all", "year", "month", "exchange", "board", "liquidity",
    "activity_orders_per_second", "spread_ticks", "two_sided_depth_shares",
    "mechanism_coverage",
})

_COMPACT_DAY_FIELDS = (
    "date", "phase", "status", "fingerprint", "expected_codes_hash",
    "universe_version", "universe_fingerprint", "engine_config_hash",
    "pair_candidate_schema_version", "candidate_gate_config_hash",
    "frozen_gate_bundle_hash", "pair_candidate_window_seconds",
    "pair_candidate_window_events", "quantity_gate_fraction",
    "limit_price_gate_ticks", "response_lookback_seconds",
    "event_replay_mode", "response_execution_mode", "train_artifact_mode",
    "train_artifact_schema", "train_artifact_approval_status",
    "train_artifact_config_hash", "pair_scoring_mode", "pair_sink_contract",
    "registry_hash", "rendered_catalog_hash", "factor_window_id",
    "factor_window_token", "factor_window_spec_hash", "scorer_registry_hash",
    "historical_baseline_kinds", "formal_columns_hash", "formal_columns",
    "expected_codes", "expected_stock_count", "available_codes",
    "available_stock_count", "available_codes_hash", "no_evidence_codes",
    "no_evidence_stock_count", "no_evidence_codes_hash", "output_rows",
    "panel_parquet_sha256", "provider", "database", "source_gateway",
    "l2_query_status", "l2_queries_per_table", "l2_query_count",
    "l2_data_time_upper_bound", "l2_data_time_intervals",
    "l2_data_time_interval_fingerprints", "l2_table_parallelism",
    "l2_replay_count", "table_rows", "availability_schema_version",
    "availability_parquet_sha256", "factor_status_counts",
    "pending_calibration_count", "pending_calibration_specification_count",
    "computed_specification_count", "skipped_specification_count",
    "raw_bank_audit_required", "derived_bucket_count", "timing_seconds",
    "resource_configuration", "scorer_phase_seconds", "pair_reduction_counts",
    "output_policy_schema_version", "audit_storage",
    "created_at",
)


def validate_storage_resume(repo, original, active):
    """Reject business drift and admit reviewed storage and scheduling changes."""
    import copy
    import subprocess

    before, after = copy.deepcopy(original), copy.deepcopy(active)
    source, target = before.pop("business_revision"), after.pop("business_revision")
    for value in (before, after):
        value["window_config"] = {
            key: item for key, item in value["window_config"].items() if key != "path"
        }
        resolved = value.get("resolved_base_config")
        if resolved is not None:
            for key, suffix in (
                ("resolved_lowlat_src", "/因子/lowlat/src"),
                ("resolved_snapshot_src", "/lv2_snapshot_workspace/src"),
            ):
                path = str(resolved.get(key, "")).replace("\\", "/")
                if not path.endswith(suffix):
                    raise ValueError("factor resume input, parameter or registry identity differs")
                resolved[key] = suffix
    if before.get("output_policy_schema_version") != after.get("output_policy_schema_version"):
        if (before.get("output_policy_schema_version") is not None
                or after.get("output_policy_schema_version") != "production_compact_v1"):
            raise ValueError("factor resume input, parameter or registry identity differs")
        before["output_policy_schema_version"] = after["output_policy_schema_version"]
    if before.get("scheduler_settings") != after.get("scheduler_settings"):
        old_scheduler = copy.deepcopy(before.get("scheduler_settings", {}))
        new_scheduler = copy.deepcopy(after.get("scheduler_settings", {}))
        old_daily_workers = old_scheduler.pop("compute_workers_by_date", {})
        old_daily_budgets = old_scheduler.pop("compute_memory_budget_by_date", {})
        daily_workers = new_scheduler.pop("compute_workers_by_date", {})
        daily_budgets = new_scheduler.pop("compute_memory_budget_by_date", {})
        if (set(daily_workers) != set(daily_budgets)
                or not set(daily_workers).issubset(after.get("dates", ()))
                or any(type(value) is not int or value not in {1, 2, 4, 8, 12, 16} for value in daily_workers.values())
                or any(type(value) is not int or not 0 < value <= 80 * 1024**3 for value in daily_budgets.values())
                or (old_daily_workers and old_daily_workers != daily_workers)
                or (old_daily_budgets and old_daily_budgets != daily_budgets)):
            raise ValueError("factor resume daily resource policy differs from its approved envelope")
        old_compute = old_scheduler.pop("compute_workers", None)
        new_compute = new_scheduler.pop("compute_workers", None)
        old_publish = old_scheduler.pop("derived_publication_workers", None)
        new_publish = new_scheduler.pop("derived_publication_workers", None)
        old_day_limit = old_scheduler.pop("materialized_day_limit", None)
        new_day_limit = new_scheduler.pop("materialized_day_limit", None)
        new_ramp = new_scheduler.pop("compute_ramp_initial_workers", None)
        new_prefetch = new_scheduler.pop("streaming_prefetch_queue_depth", None)
        new_callback_tokens = new_scheduler.pop("day_callback_cpu_tokens", None)
        new_overlap = new_scheduler.pop("overlap_day_callbacks", False)
        new_memory_high = new_scheduler.pop("streaming_memory_high_bytes", None)
        new_memory_resume = new_scheduler.pop("streaming_memory_resume_bytes", None)
        old_quota = old_scheduler.pop("quota", {})
        new_quota = new_scheduler.pop("quota", {})
        old_memory = old_quota.pop("memory_gib", None)
        new_memory = new_quota.pop("memory_gib", None)
        if (old_compute not in {8, 16} or old_publish not in {8, 16}
                or new_compute != 16 or new_publish != 8
                or old_day_limit != 1 or new_day_limit != 2
                or (new_ramp, new_callback_tokens, new_overlap)
                    not in {(8, 1, False), (16, 0, True)}
                or new_prefetch != 2
                or new_memory_high != 88 * 1024**3
                or new_memory_resume != 80 * 1024**3
                or old_memory is None or old_memory < 100
                or new_memory is None or new_memory < 110
                or old_quota != new_quota or old_scheduler != new_scheduler):
            raise ValueError("factor resume input, parameter or registry identity differs")
        before["scheduler_settings"] = after["scheduler_settings"]
    if before != after:
        raise ValueError("factor resume input, parameter or registry identity differs")
    allowed_modules = {
        "formal_panel.py", "formal_day_buckets.py", "formal_raw_bank_diagnostics.py",
        "formal_mechanism_distributions.py", "formal_audit_retention.py",
        "formal_artifact_commit.py", "formal_f40_cache.py",
        "formal_raw_bank_startup.py", "formal_mechanism_evaluation.py",
        "historical_factor_retention.py", "prescreen_runtime.py",
        "formal_bbo_matching.py", "formal_bbo_interval.py",
        "formal_day_resources.py",
    }
    allowed_scripts = {
        "scripts/run_guarded.py", "scripts/run_open5m_raw_bank.py",
        "scripts/resume_open5m_raw_bank.py", "scripts/retire_open5m_raw_bank_audits.py",
        "scripts/build_open5m_raw_bank_acceptance.py",
        "scripts/build_open5m_intraday_labels.py", "scripts/evaluate_open5m_raw_bank.py",
        "scripts/cleanup_f40_matching_cache.py",
        "scripts/audit_open5m_l3_real_results.py",
        "scripts/benchmark_old_factor_resources.py",
        "scripts/build_open5m_count_proxy_bank_result.py",
        "scripts/checkpoint_old_factor_storage.py",
        "scripts/execute_historical_factor_cleanup.py",
        "scripts/migrate_old_factor_work_roots.py",
        "scripts/rank_open5m_factor_contribution.py",
        "scripts/run_old_factor_resource_comparison.py",
        "scripts/scan_open5m_day_resources.py",
    }
    names = subprocess.check_output(
        ["git", "-c", "core.quotepath=false", "diff", "--name-only", source, target],
        cwd=repo, text=True, encoding="utf-8",
    ).splitlines()
    for name in names:
        allowed = (
            name.startswith((
                "reports/", "因子/algobench/tests/",
                "lv2_snapshot_workspace/tests/", "PLAN/",
            ))
            or name == "CONTEXT.md"
            or (name.startswith("decisions/") and name.endswith(".md"))
            or name in allowed_scripts
            or name == "因子/algobench/src/algobench/ml/data.py"
            or name == "lv2_snapshot_workspace/src/snapshot/scheduler.py"
            or name == "lv2_snapshot_workspace/src/snapshot/resource_counts.py"
            or (
                name.startswith("因子/algobench/src/algobench/")
                and Path(name).name in allowed_modules
            )
        )
        if not allowed:
            raise ValueError(
                "storage resume includes an unapproved calculation source change: " + name
            )


class DailyAuditRetention:
    def __init__(self, output_root, dates, window_token, *, outbox_root,
                 object_publication=None, release_telemetry=False,
                 detail_output_root=None, retire_existing=False, workers=4):
        from .formal_day_buckets import formal_day_bucket_root

        self.root = Path(output_root)
        self.outbox = Path(outbox_root)
        self.publication = object_publication
        self.detail_root = Path(detail_output_root) if detail_output_root else self.root
        self.window_token = str(window_token)
        self.release_telemetry = bool(release_telemetry)
        self.workers = int(workers)
        if not 1 <= self.workers <= 16:
            raise ValueError("audit workers must be within the 16-core budget")
        self.pending: list[Path] = []
        for day in dates if retire_existing else ():
            path = _telemetry_path(self.root, str(day), self.window_token)
            day_root = formal_day_bucket_root(
                self.root, str(day), window_token=self.window_token
            )
            if path is not None and not (day_root / "release.json").exists():
                self.pending.append(path)

    def __call__(self, manifest):
        receipt = retire_day(
            self.root, manifest, outbox_root=self.outbox,
            object_publication=self.publication, workers=self.workers,
            detail_output_root=self.detail_root,
        )
        if self.release_telemetry:
            release_full_telemetry(
                self.root, manifest, receipt, outbox_root=self.outbox,
                object_publication=self.publication,
            )
        print(json.dumps({
            "event": "daily_audit_released", "date": manifest["date"],
            "released_bytes": sum(row["byte_size"] for row in receipt["components"]),
            "publication_pending": bool(receipt.get("publication_pending")),
        }, ensure_ascii=False), flush=True)
        if self.pending:
            self._retire_pending()
        return retention_manifest_record(receipt, object_publication=self.publication)

    def _retire_pending(self):
        path = self.pending[0]
        previous = _read_json(path)
        receipt = retire_day(
            self.root, previous, outbox_root=self.outbox,
            object_publication=self.publication, workers=self.workers,
        )
        if self.release_telemetry:
            release_full_telemetry(
                self.root, previous, receipt, outbox_root=self.outbox,
                object_publication=self.publication,
            )
        self.pending.pop(0)
        print(json.dumps({
            "event": "historical_audit_released", "date": previous["date"],
            "released_bytes": sum(row["byte_size"] for row in receipt["components"]),
            "publication_pending": bool(receipt.get("publication_pending")),
        }, ensure_ascii=False), flush=True)

    def finish(self):
        while self.pending:
            self._retire_pending()


def manifest_digest(manifest):
    return hashlib.sha256(json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode()).hexdigest()


def retention_outbox_dir(outbox_root, day_root) -> Path:
    root = Path(day_root).resolve()
    return Path(outbox_root) / hashlib.sha256(str(root).encode()).hexdigest()[:20]


def retention_manifest_record(receipt: Mapping[str, object], *, object_publication=None) -> dict[str, object]:
    published = Path(str(receipt["root"])) / "retention.json"
    if _published_exists(published, object_publication):
        identity = retention_file_identity(published, object_publication)
        reference = {
            "path": identity["path"], "sha256": identity["file_sha256"],
            "schema_version": receipt["schema_version"],
        }
        if object_publication is not None and hasattr(object_publication, "mount_root"):
            reference["object_publication"] = {"mount_root": object_publication.mount_root,
                                               "prefix": object_publication.prefix}
    else:
        local = receipt.get("local_outbox")
        if not local:
            raise ValueError("retention receipt has no durable reference")
        _, path = _read_local_committed(Path(str(local)))
        identity = file_identity(path)
        reference = {
            "path": identity["path"], "sha256": identity["file_sha256"],
            "schema_version": receipt["schema_version"], "publication_pending": True,
        }
    return {"date": receipt["date"], "retention_reference": reference}


def resolve_retention_manifest(record: Mapping[str, object], *, object_publication=None) -> dict[str, object]:
    reference = record.get("retention_reference")
    if not isinstance(reference, Mapping):
        raise ValueError("retention manifest reference is missing")
    path = Path(str(reference["path"]))
    if object_publication is None and reference.get("object_publication"):
        from .prescreen_runtime import ObjectPublication
        object_publication = ObjectPublication(**reference["object_publication"])
    payload = object_publication.read_bytes(path) if object_publication else path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != reference.get("sha256"):
        raise ValueError("retention receipt hash differs from its reference")
    receipt = json.loads(payload)
    if receipt.get("schema_version") != SCHEMA:
        raise ValueError("compact day records require retention schema v2")
    day_commit = receipt.get("day_commit")
    if not isinstance(day_commit, dict) or day_commit.get("date") != record.get("date"):
        raise ValueError("retention day commit differs from its reference")
    return day_commit


def _save(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    _fsync_directory(path.parent)


def _fsync_directory(path: Path) -> None:
    if os.name != "posix":
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _read_json(path: Path) -> dict[str, object]:
    payload = path.read_bytes()
    value = json.loads(gzip.decompress(payload) if path.suffix == ".gz" else payload)
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value


def _owned(root: Path, relative) -> Path:
    root = Path(root)
    relative_path = Path(str(relative))
    if relative_path.is_absolute() or relative_path.drive or any(
        part in {"", ".", ".."} for part in relative_path.parts
    ):
        raise ValueError("retention file must be a normalized relative path")
    path = root / relative_path
    resolved_root = root.resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(resolved_root) or resolved == resolved_root:
        raise ValueError("retention file escapes the verified day root")
    if path.is_symlink():
        raise ValueError("retention file may not be a symbolic link")
    return path


def _identity_matches(path: Path, expected: Mapping[str, object], *, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"{label} may not be a symbolic link")
    if file_identity(path)["file_sha256"] != expected.get("file_sha256"):
        raise ValueError(f"{label} changed")


def _delete_verified(path: Path, expected_sha256: str, object_publication=None) -> int:
    if path.is_symlink():
        raise ValueError("retention deletion refuses symbolic links")
    if object_publication is not None:
        metadata = object_publication.stat(path)
        if metadata is None:
            return 0
        byte_size = int(metadata["size"])
        object_publication.remove_verified(path, expected_sha256=expected_sha256)
        return byte_size
    if not path.exists():
        return 0
    byte_size = int(path.stat().st_size)
    if file_identity(path)["file_sha256"] != expected_sha256:
        raise ValueError("retention deletion target content changed")
    path.unlink()
    return byte_size


def retention_file_identity(path, object_publication=None):
    if object_publication is None:
        return file_identity(path)
    return {"path": str(Path(path).resolve()),
            "file_sha256": object_publication.readback_sha256(path)}


def _remote_identity_matches(identity, publication, label):
    if retention_file_identity(identity["path"], publication)["file_sha256"] != identity["file_sha256"]:
        raise ValueError(f"{label} changed")


def _published_exists(path, object_publication=None):
    return object_publication.exists(path) if object_publication is not None else Path(path).is_file()


def _published_json(path, object_publication=None):
    return json.loads(object_publication.read_bytes(path)) if object_publication is not None else _read_json(path)


def _read_local_committed(outbox: Path):
    commit_path = outbox / "local_commit.json"
    commit = json.loads(commit_path.read_text(encoding="utf-8"))
    receipt_name = str(commit.get("receipt_path", "retention.json"))
    if Path(receipt_name).name != receipt_name:
        raise ValueError("local retention receipt path is invalid")
    receipt_path = outbox / receipt_name
    if file_identity(receipt_path)["file_sha256"] != commit.get("receipt_sha256"):
        raise ValueError("local retention commit differs from prepared receipt")
    return json.loads(receipt_path.read_text(encoding="utf-8")), receipt_path


def _commit_local(outbox: Path, receipt: Mapping[str, object]) -> Path:
    prepared = outbox / "retention.v2.json"
    _save(prepared, json.dumps(
        receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode())
    digest = file_identity(prepared)["file_sha256"]
    _save(outbox / "local_commit.json", json.dumps({
        "schema_version": LOCAL_COMMIT_SCHEMA, "receipt_path": prepared.name,
        "receipt_sha256": digest, "committed_unix": time.time(),
    }, separators=(",", ":")).encode())
    committed, path = _read_local_committed(outbox)
    if committed != receipt or path != prepared:
        raise ValueError("local compact retention readback differs")
    return prepared


def _committed_receipt_sha(outbox: Path, receipt: Mapping[str, object], object_publication=None) -> str:
    try:
        committed, path = _read_local_committed(outbox)
        if committed == receipt:
            return file_identity(path)["file_sha256"]
    except (FileNotFoundError, ValueError, KeyError, json.JSONDecodeError):
        pass
    return retention_file_identity(Path(str(receipt["root"])) / "retention.json", object_publication)["file_sha256"]


def _release_details(root, receipt, *, outbox, object_publication=None, retention_publication=None):
    root, outbox = Path(root), Path(outbox)
    progress_path = outbox / "release_progress.json"
    if progress_path.exists():
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
    else:
        progress = {
            "schema_version": "raw-bank-detail-release-progress-v1",
            "receipt_sha256": _committed_receipt_sha(outbox, receipt, retention_publication),
            "completed": [], "released_files": 0, "released_bytes": 0,
        }
    completed = set(progress["completed"])
    targets = [{
        "relative_path": row["relative_path"], "sha256": row["sha256"],
        "byte_size": row["byte_size"],
    } for row in receipt["components"]]
    targets.append({
        "relative_path": "manifest.json",
        "sha256": receipt["original_manifest"]["file_sha256"],
        "byte_size": int(receipt["original_manifest"].get("file_bytes", 0)),
    })
    for target in targets:
        relative = str(Path(target["relative_path"])).replace("\\", "/")
        if relative != "manifest.json" and not relative.startswith("generations/"):
            raise ValueError("retirement requires a generation-owned component")
        if relative in completed:
            continue
        released = _delete_verified(
            _owned(root, relative), target["sha256"], object_publication
        )
        progress["completed"].append(relative)
        progress["released_files"] += int(released > 0)
        progress["released_bytes"] += released
        _save(progress_path, json.dumps(
            progress, ensure_ascii=False, separators=(",", ":"),
        ).encode())
        completed.add(relative)
    return progress


def _telemetry_path(output_root: Path, day: str, window_token: str) -> Path | None:
    from .paths import formal_panel_telemetry_path

    plain = formal_panel_telemetry_path(output_root, day, window_token=window_token)
    for path in (plain, plain.with_suffix(plain.suffix + ".gz")):
        if path.is_file():
            return path
    return None


def _availability_identities(output_root, manifest):
    from .paths import formal_l2_availability_manifest_path, formal_l2_availability_path

    day, token = manifest["date"], manifest["factor_window_token"]
    data = formal_l2_availability_path(output_root, day, window_token=token)
    metadata = formal_l2_availability_manifest_path(output_root, day, window_token=token)
    if not data.is_file() or not metadata.is_file():
        if manifest.get("raw_bank_audit_required"):
            raise ValueError("L2 availability evidence is missing")
        return None
    identities = {"parquet": file_identity(data), "manifest": file_identity(metadata)}
    if identities["parquet"]["file_sha256"] != manifest.get("availability_parquet_sha256"):
        raise ValueError("L2 availability file differs from daily telemetry")
    return identities


def _write_parquet_durable(frame: pd.DataFrame, path: Path) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    frame.to_parquet(temporary, index=False)
    # Windows requires a writable handle for FlushFileBuffers, which backs
    # os.fsync there.  The file contents are already complete at this point.
    with temporary.open("rb+") as stream:
        os.fsync(stream.fileno())
    temporary.replace(path)
    _fsync_directory(path.parent)


def _panel_invariant_table(manifest) -> pd.DataFrame:
    rows = []
    for stock in manifest.get("stock_proxy_bank_telemetry", []):
        audit = stock.get("fast_cancel_scale_invariant")
        if audit is None:
            if manifest.get("raw_bank_audit_required"):
                raise ValueError("fast cancellation order-level audit is missing")
            continue
        for side, values in audit["by_side"].items():
            rows.append({
                "date": manifest["date"], "code": stock["code"], "side": side,
                "raw_order_inequality_passed": bool(audit["raw_order_inequality_passed"]),
                "lower_mean": values["lower_mean"], "upper_mean": values["upper_mean"],
                "lower_only_contribution": values["lower_only_contribution"],
            })
    return pd.DataFrame(rows, columns=[
        "date", "code", "side", "raw_order_inequality_passed", "lower_mean",
        "upper_mean", "lower_only_contribution",
    ])


def _runtime_parameters(output_root: Path) -> Mapping[str, object]:
    effective = _read_json(Path(output_root) / "effective_config.json")
    identity = effective.get("runtime")
    if not isinstance(identity, Mapping):
        raise ValueError("compact mechanism evidence requires frozen runtime identity")
    path = Path(str(identity["path"]))
    _identity_matches(path, identity, label="frozen runtime parameters")
    return _read_json(path)


def _write_quality_artifacts(output_root, manifest, outbox: Path):
    tables: dict[str, pd.DataFrame] = {
        "panel_invariant_audit": _panel_invariant_table(manifest)
    }
    representations: dict[str, str] = {}
    diagnostics_status = "not_required"
    if manifest.get("raw_bank_audit_required"):
        from .formal_raw_bank_diagnostics import diagnostic_tables
        from .formal_mechanism_evaluation import (
            TABLE_KEYS, reduce_diagnostic_day, stock_strata,
        )

        raw = diagnostic_tables(manifest)
        strata = stock_strata(
            raw["stock_conditions"], _runtime_parameters(Path(output_root))
        )
        for name, frame in raw.items():
            if name not in TABLE_KEYS or name == "stock_conditions":
                tables[name] = frame
                continue
            reduced = reduce_diagnostic_day(name, frame, strata).reset_index()
            if name != "mechanism_winners":
                reduced = reduced.loc[
                    reduced["dimension"].isin(_POOLED_MECHANISM_DIMENSIONS)
                ].reset_index(drop=True)
            tables[name] = reduced
            representations[name] = "additive_strata_v1"
        diagnostics_status = "complete"
    records: dict[str, dict[str, object]] = {}
    for name, frame in sorted(tables.items()):
        columns = [str(value) for value in frame.columns]
        if frame.empty and not manifest.get("raw_bank_audit_required"):
            records[name] = {"rows": 0, "columns": columns, "empty": True}
            continue
        filename = f"quality_v1__{name}.parquet"
        path = outbox / filename
        _write_parquet_durable(frame, path)
        records[name] = {
            "path": filename, "rows": int(len(frame)), "columns": columns,
            "sha256": file_identity(path)["file_sha256"],
            **({"representation": representations[name]}
               if name in representations else {}),
        }
    return records, diagnostics_status


def _compact_day_commit(manifest, *, diagnostics, telemetry_sha256):
    compact = {key: manifest[key] for key in _COMPACT_DAY_FIELDS if key in manifest}
    source_schema = manifest.get("schema_version")
    compact.update({
        "schema_version": DAY_COMMIT_SCHEMA,
        "source_manifest_schema_version": source_schema,
        "source_telemetry_content_sha256": telemetry_sha256,
        "retention_schema_version": SCHEMA, "quality_artifacts": diagnostics,
    })
    if compact.get("status") != "success":
        raise ValueError("compact day commit requires successful factor telemetry")
    return compact


def _panel_quality_checks(panel: pd.DataFrame, manifest):
    if not manifest.get("raw_bank_audit_required"):
        return {}
    from .formal_context_version_comparison import verify_current_context_projections
    from .formal_preregister_loader import load_count_proxy_registry
    from .formal_purpose_version_comparison import verify_current_purpose_projections
    from .formal_window_state_comparison import verify_current_state_projections

    registry = load_count_proxy_registry(
        Path(__file__).resolve().parents[4]
        / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
    )
    telemetry = manifest["stock_proxy_bank_telemetry"]
    return {
        "state_projection": verify_current_state_projections(panel, telemetry, registry),
        "purpose_projection": verify_current_purpose_projections(panel, telemetry, registry),
        "context_projection": verify_current_context_projections(panel, telemetry, registry),
    }


def _prepare_v2_receipt(output_root, manifest, *, root, outbox, workers, legacy=None,
                        detail_output_root=None):
    from .formal_artifact_commit import resolve_artifact_components
    from .formal_day_buckets import DAY_BUCKET_SCHEMA_VERSION
    from .formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
    from .formal_mechanism_distributions import (
        KEYS, METRICS, combine_distribution_counts, reduce_order_distribution,
    )
    from .formal_raw_bank_diagnostics import verify_published_order_audits
    from .paths import formal_panel_shard_path

    panel = formal_panel_shard_path(
        output_root, manifest["date"], window_token=manifest["factor_window_token"]
    )
    panel_identity = file_identity(panel)
    if manifest.get("status") != "success" or panel_identity["file_sha256"] != manifest["panel_parquet_sha256"]:
        raise ValueError("daily factor panel differs from committed successful telemetry")
    availability = _availability_identities(output_root, manifest)
    panel_frame = pd.read_parquet(panel)
    quality_checks = _panel_quality_checks(panel_frame, manifest)
    telemetry_sha = manifest_digest(manifest)
    outbox.mkdir(parents=True, exist_ok=True)

    if legacy is None:
        original = (root / "manifest.json").read_bytes()
        bucket = json.loads(original)
        entries = bucket["metadata"]["entries"]
        if set(entries) != set(RAW_BANK_AUDIT_SCHEMAS):
            raise ValueError("daily retention requires exactly the four raw-bank audit kinds")
        codes = sorted(manifest["expected_codes"])
        if any(sorted(values) != codes for values in entries.values()):
            raise ValueError("daily retention stock coverage differs")
        components = resolve_artifact_components(root, expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION)
        mappings = {
            tuple(entry["metadata"]["consensus_groups"])
            for entry in entries["raw_consensus_orders"].values()
            if entry["metadata"].get("consensus_groups")
        }
        if len(mappings) > 1:
            raise ValueError("consensus group mapping differs between stocks")
        groups = next(iter(mappings), ())
        total = pd.DataFrame(columns=[*KEYS, "count"]).set_index(KEYS).astype(np.int64)

        def collect(kind, frame):
            nonlocal total
            if kind in METRICS:
                total = combine_distribution_counts(
                    total, reduce_order_distribution(kind, frame, groups)
                )

        def collect_counts(counts):
            nonlocal total
            total = combine_distribution_counts(total, counts)

        checked = verify_published_order_audits(
            detail_output_root or output_root, manifest, distribution_sink=collect,
            distribution_counts_sink=collect_counts, workers=workers,
            consensus_groups=groups, require_details=True,
        )
        _write_parquet_durable(total.reset_index(), outbox / "distribution_counts.parquet")
        component_rows = [{
            "relative_path": str(path.relative_to(root)),
            "byte_size": int(path.stat().st_size),
            "sha256": bucket["metadata"]["component_file_sha256"][name],
        } for name, path in sorted(components.items())]
        original_identity = {**checked["manifest"], "file_bytes": len(original)}
        row_counts = checked["row_counts"]
        bucket_count = bucket["metadata"]["bucket_count"]
        kinds = sorted(entries)
    else:
        codes = sorted(legacy["expected_codes"])
        component_rows = list(legacy["components"])
        original_identity = dict(legacy["original_manifest"])
        if "file_bytes" not in original_identity:
            original_identity["file_bytes"] = int(
                legacy["migration"]["source_manifest_uncompressed_bytes"]
            )
        row_counts = dict(legacy["row_counts"])
        bucket_count = legacy["bucket_count"]
        kinds = list(legacy["kinds"])
        if legacy.get("telemetry_content_sha256") != telemetry_sha:
            raise ValueError("legacy retention telemetry content changed")

    diagnostics, diagnostics_status = _write_quality_artifacts(
        output_root, manifest, outbox
    )
    retained = {
        "distribution_counts.parquet": file_identity(outbox / "distribution_counts.parquet")["file_sha256"]
    }
    retained.update({
        row["path"]: row["sha256"] for row in diagnostics.values() if "path" in row
    })
    telemetry_path = _telemetry_path(
        Path(output_root), manifest["date"], manifest["factor_window_token"]
    )
    receipt = {
        "schema_version": SCHEMA, "root": str(root.resolve()),
        "date": manifest["date"], "factor_window_token": manifest["factor_window_token"],
        "bucket_count": bucket_count, "expected_codes": codes, "kinds": kinds,
        "row_counts": row_counts, "full_order_validation": True,
        "verified_unix": time.time(), "verification_workers": int(workers),
        "telemetry_content_sha256": telemetry_sha,
        "telemetry_file": file_identity(telemetry_path) if telemetry_path else None,
        "original_manifest": original_identity, "factor_panel": panel_identity,
        "l2_availability": availability,
        "verifier": file_identity(Path(__file__).with_name("formal_raw_bank_diagnostics.py")),
        "reducer": file_identity(Path(__file__).with_name("formal_mechanism_distributions.py")),
        "retention_implementation": file_identity(Path(__file__)),
        "components": component_rows, "retained_files": retained,
        "diagnostic_tables": diagnostics, "diagnostics_status": diagnostics_status,
        "quality_table_policy": QUALITY_TABLE_POLICY,
        "quality_checks": quality_checks,
        "day_commit": _compact_day_commit(
            manifest, diagnostics=diagnostics, telemetry_sha256=telemetry_sha
        ),
    }
    if legacy is not None and "migration" in legacy:
        receipt["migration"] = legacy["migration"]
    return receipt


def _recompact_local_v2(output_root, manifest, *, root, outbox, existing):
    """Replace an older local v2 table layout without repeating order checks."""
    _, previous_path = _read_local_committed(outbox)
    previous_sha = file_identity(previous_path)["file_sha256"]
    receipt = _prepare_v2_receipt(
        output_root, manifest, root=root, outbox=outbox,
        workers=int(existing.get("verification_workers", 1)), legacy=existing,
        detail_output_root=output_root,
    )
    receipt["root"] = str(root.resolve())
    receipt["supersedes"] = {
        "schema_version": existing["schema_version"],
        "receipt_sha256": previous_sha,
        "quality_table_policy": existing.get("quality_table_policy"),
        "recompaction_implementation": file_identity(Path(__file__)),
        "recompacted_unix": time.time(),
    }
    _commit_local(outbox, receipt)
    committed = verified_retention(outbox, local=True)
    for name, sha in existing["retained_files"].items():
        if name in committed["retained_files"]:
            continue
        path = _owned(outbox, name)
        if path.is_file():
            _delete_verified(path, sha)
    _fsync_directory(outbox)
    return committed


def verified_retention(root, *, local=False, object_publication=None):
    root = Path(root)
    if local:
        receipt, _ = _read_local_committed(root)
        retained_root = root
    else:
        receipt = _published_json(root / "retention.json", object_publication)
        retained_root = root
    schema = receipt.get("schema_version")
    if schema not in {LEGACY_SCHEMA, SCHEMA} or receipt.get("full_order_validation") is not True:
        raise ValueError("daily retention verification is missing")
    for name, sha in receipt["retained_files"].items():
        path = retained_root / name
        if Path(name).is_absolute() or not path.resolve().is_relative_to(retained_root.resolve()):
            raise ValueError("retained audit file escapes its root")
        if retention_file_identity(path, None if local else object_publication)["file_sha256"] != sha:
            raise ValueError("retained audit summary or archive content changed")
    if object_publication is None:
        _identity_matches(Path(receipt["factor_panel"]["path"]), receipt["factor_panel"],
                          label="retained factor panel")
    else:
        _remote_identity_matches(receipt["factor_panel"], object_publication, "retained factor panel")
    if receipt.get("l2_availability"):
        for name, identity in receipt["l2_availability"].items():
            if object_publication is None:
                _identity_matches(Path(identity["path"]), identity, label=f"L2 availability {name}")
            else:
                _remote_identity_matches(identity, object_publication, f"L2 availability {name}")
    if schema == SCHEMA:
        if "manifest.json.gz" in receipt["retained_files"]:
            raise ValueError("compact retention may not depend on the old manifest archive")
        day_commit = receipt.get("day_commit")
        if (
            not isinstance(day_commit, dict)
            or day_commit.get("schema_version") != DAY_COMMIT_SCHEMA
            or day_commit.get("date") != receipt.get("date")
            or day_commit.get("panel_parquet_sha256") != receipt["factor_panel"]["file_sha256"]
        ):
            raise ValueError("compact day commit identity differs")
    return receipt


def migrate_legacy_retention(output_root, manifest, *, outbox_root):
    from .formal_day_buckets import formal_day_bucket_root

    root = formal_day_bucket_root(
        output_root, manifest["date"], window_token=manifest["factor_window_token"]
    )
    outbox = retention_outbox_dir(outbox_root, root)
    try:
        existing, _ = _read_local_committed(outbox)
        if existing.get("schema_version") == SCHEMA:
            return verified_retention(outbox, local=True)
    except FileNotFoundError:
        pass
    legacy_path = outbox / "retention.json"
    if not legacy_path.is_file():
        raise FileNotFoundError(legacy_path)
    legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
    if legacy.get("schema_version") != LEGACY_SCHEMA:
        raise ValueError("legacy retention receipt schema differs")
    commit = json.loads((outbox / "local_commit.json").read_text(encoding="utf-8"))
    legacy_sha = file_identity(legacy_path)["file_sha256"]
    if commit.get("receipt_sha256") != legacy_sha:
        raise ValueError("legacy local commit differs from its receipt")
    for name, sha in legacy["retained_files"].items():
        if file_identity(outbox / name)["file_sha256"] != sha:
            raise ValueError("legacy retained file hash differs")
    archive = outbox / "manifest.json.gz"
    original = gzip.decompress(archive.read_bytes())
    if hashlib.sha256(original).hexdigest() != legacy["original_manifest"]["file_sha256"]:
        raise ValueError("legacy original manifest archive hash differs")
    original_manifest = json.loads(original)
    if original_manifest.get("metadata", {}).get("bucket_count") != legacy.get("bucket_count"):
        raise ValueError("legacy original manifest identity differs")
    if manifest_digest(manifest) != legacy.get("telemetry_content_sha256"):
        raise ValueError("legacy telemetry content hash differs")
    _identity_matches(
        Path(legacy["factor_panel"]["path"]), legacy["factor_panel"],
        label="legacy factor panel",
    )
    migration = {
        "source_schema_version": LEGACY_SCHEMA,
        "source_receipt_sha256": legacy_sha,
        "source_local_commit_sha256": file_identity(outbox / "local_commit.json")["file_sha256"],
        "source_manifest_archive_sha256": file_identity(archive)["file_sha256"],
        "source_manifest_uncompressed_bytes": len(original),
        "migration_implementation": file_identity(Path(__file__)),
        "migrated_unix": time.time(),
    }
    receipt = _prepare_v2_receipt(
        output_root, manifest, root=root, outbox=outbox,
        workers=int(legacy.get("verification_workers", 1)),
        legacy={**legacy, "migration": migration}, detail_output_root=output_root,
    )
    _commit_local(outbox, receipt)
    verified_retention(outbox, local=True)
    # 原 v1 依据随整个 outbox 在远端提交成功后释放。
    _fsync_directory(outbox)
    return verified_retention(outbox, local=True)


def _publish_v2(root, outbox, receipt, prepared, object_publication=None):
    prefix = ""
    if object_publication is not None:
        import copy
        prefix = "retained/" + file_identity(prepared)["file_sha256"] + "/"
        published = copy.deepcopy(receipt)
        published["retained_files"] = {prefix + name: sha for name, sha in receipt["retained_files"].items()}
        published["distribution_counts_path"] = prefix + "distribution_counts.parquet"
        for record in published["diagnostic_tables"].values():
            if "path" in record:
                record["path"] = prefix + record["path"]
        published["day_commit"]["quality_artifacts"] = published["diagnostic_tables"]
        prepared = outbox / "remote_commit.json"
        _save(prepared, json.dumps(published, ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":")).encode())
    def publish_retained(item):
        name, sha = item
        publish_file(
            outbox / name, root / (prefix + name), expected_sha256=sha,
            object_publication=object_publication,
        )
    if object_publication is None:
        for item in receipt["retained_files"].items():
            publish_retained(item)
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(publish_retained, receipt["retained_files"].items()))
    publish_file(
        prepared, root / "retention.json",
        expected_sha256=file_identity(prepared)["file_sha256"],
        object_publication=object_publication,
    )
    return verified_retention(root, object_publication=object_publication)


def retire_day(output_root, manifest, *, outbox_root, object_publication=None,
               bootstrap=False, workers=1, detail_output_root=None):
    from .formal_day_buckets import formal_day_bucket_root

    retention_root = formal_day_bucket_root(
        output_root, manifest["date"], window_token=manifest["factor_window_token"]
    )
    root = formal_day_bucket_root(
        detail_output_root or output_root, manifest["date"],
        window_token=manifest["factor_window_token"],
    )
    outbox = retention_outbox_dir(outbox_root, retention_root)
    receipt_path = retention_root / "retention.json"
    if _published_exists(receipt_path, object_publication):
        receipt = verified_retention(retention_root, object_publication=object_publication)
        if receipt.get("schema_version") != SCHEMA:
            raise ValueError("published legacy retention must be migrated before release")
        if receipt["telemetry_content_sha256"] != manifest_digest(manifest) and receipt.get("day_commit") != manifest:
            raise ValueError("retention telemetry content changed")
        outbox.mkdir(parents=True, exist_ok=True)
    else:
        try:
            existing, prepared = _read_local_committed(outbox)
        except FileNotFoundError:
            existing, prepared = None, None
        if existing is not None and existing.get("schema_version") == LEGACY_SCHEMA:
            receipt = migrate_legacy_retention(output_root, manifest, outbox_root=outbox_root)
            _, prepared = _read_local_committed(outbox)
        elif existing is not None:
            receipt = verified_retention(outbox, local=True)
            if receipt["telemetry_content_sha256"] != manifest_digest(manifest) and receipt.get("day_commit") != manifest:
                raise ValueError("prepared retention belongs to a different day")
            if receipt.get("quality_table_policy") != QUALITY_TABLE_POLICY:
                receipt = _recompact_local_v2(
                    output_root, manifest, root=retention_root,
                    outbox=outbox, existing=receipt,
                )
                _, prepared = _read_local_committed(outbox)
        else:
            receipt = _prepare_v2_receipt(
                output_root, manifest, root=root, outbox=outbox, workers=workers,
                detail_output_root=detail_output_root,
            )
            receipt["root"] = str(retention_root.resolve())
            if root.resolve() != retention_root.resolve():
                receipt["transient_detail_root"] = str(root.resolve())
            prepared = _commit_local(outbox, receipt)
        try:
            receipt = _publish_v2(
                retention_root, outbox, receipt, prepared, object_publication
            )
        except (OSError, RuntimeError):
            if not bootstrap:
                raise
            progress = _release_details(
                root, receipt, outbox=outbox,
                object_publication=(
                    object_publication
                    if root.resolve() == retention_root.resolve()
                    else None
                ),
            )
            return {
                **receipt, "publication_pending": True, "local_outbox": str(outbox),
                "release_progress": progress,
            }
    progress = _release_details(
        root, receipt, outbox=outbox,
        retention_publication=object_publication,
        object_publication=(
            object_publication
            if root.resolve() == retention_root.resolve()
            else None
        ),
    )
    release_payload = {
        "schema_version": "raw-bank-detail-release-v2",
        "retention": retention_file_identity(receipt_path, object_publication),
        "released_files": progress["released_files"],
        "released_bytes": progress["released_bytes"],
        "completed_unix": time.time(),
    }
    local_release = outbox / "release.json"
    _save(local_release, json.dumps(release_payload, separators=(",", ":")).encode())
    publish_file(
        local_release, retention_root / "release.json",
        expected_sha256=file_identity(local_release)["file_sha256"],
        object_publication=object_publication,
    )
    verified_retention(retention_root, object_publication=object_publication)
    if outbox.exists():
        if not outbox.resolve().is_relative_to(Path(outbox_root).resolve()) or outbox.is_symlink():
            raise ValueError("retention outbox cleanup escapes its local root")
        shutil.rmtree(outbox)
    return receipt


def release_full_telemetry(output_root, manifest, receipt, *, outbox_root,
                           object_publication=None):
    """Release a full day manifest only after compact v2 evidence is durable."""
    if receipt.get("schema_version") != SCHEMA:
        raise ValueError("full telemetry release requires compact retention v2")
    retention_root = Path(str(receipt["root"]))
    outbox = retention_outbox_dir(outbox_root, retention_root)
    remote_pending = retention_root / "telemetry_release.pending.json"
    pending = outbox / "telemetry_release.pending.json"
    if not pending.is_file() and _published_exists(remote_pending, object_publication):
        _save(pending, object_publication.read_bytes(remote_pending) if object_publication else remote_pending.read_bytes())
    completed = retention_root / "telemetry_release.json"
    if _published_exists(completed, object_publication):
        return _published_json(completed, object_publication)
    path = _telemetry_path(
        Path(output_root), str(manifest["date"]), str(manifest["factor_window_token"])
    )
    if object_publication is not None and receipt.get("telemetry_file"):
        expected_path = Path(receipt["telemetry_file"]["path"])
        path = expected_path if object_publication.exists(expected_path) else None
    if path is None:
        pending = outbox / "telemetry_release.pending.json"
        if not pending.is_file():
            return {"released": False, "reason": "already_absent_without_release_receipt"}
        prepared = _read_json(pending)
        result = {**prepared, "status": "released", "completed_unix": time.time()}
        local = outbox / "telemetry_release.json"
        _save(local, json.dumps(result, sort_keys=True, separators=(",", ":")).encode())
        publish_file(local, completed, expected_sha256=file_identity(local)["file_sha256"],
                     object_publication=object_publication)
        return result
    expected = receipt.get("telemetry_file")
    if not expected or Path(expected["path"]).resolve() != path.resolve():
        raise ValueError("full telemetry path differs from compact retention")
    if retention_file_identity(path, object_publication)["file_sha256"] != expected["file_sha256"]:
        raise ValueError("full telemetry changed")
    prepared = {
        "schema_version": "raw-bank-full-telemetry-release-v1",
        "status": "prepared", "date": manifest["date"],
        "retention": retention_file_identity(retention_root / "retention.json", object_publication),
        "telemetry": expected, "prepared_unix": time.time(),
    }
    pending = outbox / "telemetry_release.pending.json"
    _save(pending, json.dumps(prepared, sort_keys=True, separators=(",", ":")).encode())
    publish_file(pending, remote_pending, expected_sha256=file_identity(pending)["file_sha256"],
                 object_publication=object_publication)
    released = _delete_verified(path, expected["file_sha256"], object_publication)
    result = {**prepared, "status": "released", "released": True,
              "path": str(path), "released_bytes": released,
              "completed_unix": time.time()}
    local = outbox / "telemetry_release.json"
    _save(local, json.dumps(result, sort_keys=True, separators=(",", ":")).encode())
    publish_file(local, completed, expected_sha256=file_identity(local)["file_sha256"],
                 object_publication=object_publication)
    pending.unlink(missing_ok=True)
    return result


def release_factor_blocks(output_root, manifest, receipt, *, outbox_root,
                          object_publication=None):
    """Release legacy compatibility blocks after full panel equivalence proof."""
    from .formal_artifact_commit import verify_factor_blocks_against_panel
    from .paths import formal_panel_root, formal_panel_shard_path

    retention_root = Path(str(receipt["root"]))
    completed = retention_root / "factor_block_release.json"
    if _published_exists(completed, object_publication):
        return _published_json(completed, object_publication)
    block_root = (
        formal_panel_root(output_root, window_token=manifest["factor_window_token"])
        / "factor_blocks" / f"date={manifest['date']}"
    )
    outbox = retention_outbox_dir(outbox_root, retention_root)
    pending = outbox / "factor_block_release.pending.json"
    remote_pending = retention_root / "factor_block_release.pending.json"
    if not pending.is_file() and _published_exists(remote_pending, object_publication):
        _save(pending, object_publication.read_bytes(remote_pending) if object_publication else remote_pending.read_bytes())
    if pending.is_file():
        prepared = _read_json(pending)
    else:
        if not block_root.is_dir():
            return {"released": False, "reason": "already_absent_without_release_receipt"}
        panel = formal_panel_shard_path(
            output_root, manifest["date"], window_token=manifest["factor_window_token"]
        )
        equivalence = verify_factor_blocks_against_panel(
            block_root, panel, require_source_binding=False
        )
        files = []
        for path in sorted(item for item in block_root.rglob("*") if item.is_file()):
            if path.is_symlink() or not path.resolve().is_relative_to(block_root.resolve()):
                raise ValueError("factor block retirement target escapes its day root")
            identity = file_identity(path)
            files.append({
                "path": str(path.resolve()), "relative_path": str(path.relative_to(block_root)),
                "file_sha256": identity["file_sha256"], "byte_size": path.stat().st_size,
            })
        prepared = {
            "schema_version": "raw-bank-factor-block-release-v1",
            "status": "prepared", "date": manifest["date"],
            "retention": retention_file_identity(retention_root / "retention.json", object_publication),
            "equivalence": equivalence, "files": files, "prepared_unix": time.time(),
        }
        _save(pending, json.dumps(prepared, sort_keys=True, separators=(",", ":")).encode())
    publish_file(pending, remote_pending, expected_sha256=file_identity(pending)["file_sha256"],
                 object_publication=object_publication)
    released_bytes = 0
    for row in prepared["files"]:
        released_bytes += _delete_verified(
            Path(row["path"]), row["file_sha256"], object_publication
        )
    result = {**prepared, "status": "released", "released": True,
              "released_files": len(prepared["files"]),
              "released_bytes": released_bytes, "completed_unix": time.time()}
    local = outbox / "factor_block_release.json"
    _save(local, json.dumps(result, sort_keys=True, separators=(",", ":")).encode())
    publish_file(local, completed, expected_sha256=file_identity(local)["file_sha256"],
                 object_publication=object_publication)
    pending.unlink(missing_ok=True)
    for directory in sorted(
        (item for item in block_root.rglob("*") if item.is_dir()),
        key=lambda item: len(item.parts), reverse=True,
    ):
        try:
            directory.rmdir()
        except OSError:
            pass
    try:
        block_root.rmdir()
    except OSError:
        pass
    return result


def build_retention_inventory(output_root, dates: Sequence[str], *, window_token: str,
                              outbox_root, io_workers=1, progress=None):
    """Return a read-only, exact per-day protection and deletion inventory."""
    from .formal_artifact_commit import resolve_artifact_components
    from .formal_day_buckets import DAY_BUCKET_SCHEMA_VERSION, formal_day_bucket_root
    from .paths import (
        formal_l2_availability_manifest_path, formal_l2_availability_path,
        formal_panel_root, formal_panel_shard_path,
    )

    output_root, outbox_root = Path(output_root), Path(outbox_root)
    if not 1 <= io_workers <= 16:
        raise ValueError("inventory I/O concurrency must be between 1 and 16")
    if io_workers > 1:
        from concurrent.futures import ThreadPoolExecutor
        def one(day):
            return build_retention_inventory(output_root, [day], window_token=window_token,
                                             outbox_root=outbox_root)
        results = []
        with ThreadPoolExecutor(max_workers=io_workers) as pool:
            for result in pool.map(one, dates):
                results.append(result)
                if progress:
                    progress(len(results), len(dates))
        keys = ("estimated_delete_files", "estimated_delete_bytes",
                "estimated_long_term_delete_files", "estimated_long_term_delete_bytes")
        return {"schema_version": INVENTORY_SCHEMA, "created_unix": time.time(),
                "output_root": str(output_root.resolve()), "outbox_root": str(outbox_root.resolve()),
                "window_token": window_token, "day_count": len(results),
                **{key: sum(result[key] for result in results) for key in keys},
                "days": [row for result in results for row in result["days"]]}
    rows, total_bytes, total_files = [], 0, 0
    for day in dates:
        root = formal_day_bucket_root(output_root, day, window_token=window_token)
        outbox = retention_outbox_dir(outbox_root, root)
        panel = formal_panel_shard_path(output_root, day, window_token=window_token)
        availability = formal_l2_availability_path(output_root, day, window_token=window_token)
        availability_manifest = formal_l2_availability_manifest_path(
            output_root, day, window_token=window_token
        )
        protected = {
            "factor_panel": file_identity(panel) if panel.is_file() else None,
            "l2_availability": file_identity(availability) if availability.is_file() else None,
            "l2_availability_manifest": (
                file_identity(availability_manifest) if availability_manifest.is_file() else None
            ),
        }
        targets, state = [], "missing"
        if (root / "retention.json").is_file():
            receipt = json.loads((root / "retention.json").read_text(encoding="utf-8"))
            state = "released_v2" if receipt.get("schema_version") == SCHEMA else "released_legacy"
        elif (outbox / "local_commit.json").is_file():
            receipt, _ = _read_local_committed(outbox)
            state = "local_v2_committed" if receipt.get("schema_version") == SCHEMA else "legacy_migration_required"
            archive = outbox / "manifest.json.gz"
            if receipt.get("schema_version") == LEGACY_SCHEMA and archive.is_file():
                targets.append({
                    "path": str(archive.resolve()), "bytes": int(archive.stat().st_size),
                    "kind": "replaced_legacy_manifest_archive",
                })
        elif (root / "manifest.json").is_file():
            state = "details_ready"
            try:
                components = resolve_artifact_components(
                    root, expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION
                )
            except (FileNotFoundError, ValueError):
                state = "details_invalid"
            else:
                for path in components.values():
                    targets.append({
                        "path": str(path.resolve()), "bytes": int(path.stat().st_size),
                        "kind": "verified_order_audit_component",
                    })
                manifest_path = root / "manifest.json"
                targets.append({
                    "path": str(manifest_path.resolve()),
                    "bytes": int(manifest_path.stat().st_size),
                    "kind": "replaced_order_audit_manifest",
                })
        telemetry = _telemetry_path(output_root, day, window_token)
        long_term_targets = []
        if telemetry is not None:
            long_term_targets.append({
                "path": str(telemetry.resolve()), "bytes": int(telemetry.stat().st_size),
                "kind": "full_day_telemetry",
            })
        block_root = (
            formal_panel_root(output_root, window_token=window_token)
            / "factor_blocks" / f"date={day}"
        )
        if block_root.is_dir():
            for path in sorted(item for item in block_root.rglob("*") if item.is_file()):
                long_term_targets.append({
                    "path": str(path.resolve()), "bytes": int(path.stat().st_size),
                    "kind": "compatibility_factor_block",
                })
        row = {
            "date": day, "state": state, "day_root": str(root.resolve()),
            "outbox": str(outbox.resolve()), "protected": protected,
            "telemetry": (
                {"path": str(telemetry.resolve()), "bytes": int(telemetry.stat().st_size)}
                if telemetry else None
            ),
            "delete_targets": sorted(targets, key=lambda value: value["path"]),
            "long_term_delete_targets": long_term_targets,
            "estimated_delete_files": len(targets),
            "estimated_delete_bytes": sum(item["bytes"] for item in targets),
            "estimated_long_term_delete_files": len(long_term_targets),
            "estimated_long_term_delete_bytes": sum(item["bytes"] for item in long_term_targets),
        }
        total_files += row["estimated_delete_files"]
        total_bytes += row["estimated_delete_bytes"]
        rows.append(row)
    return {
        "schema_version": INVENTORY_SCHEMA, "created_unix": time.time(),
        "output_root": str(output_root.resolve()), "outbox_root": str(outbox_root.resolve()),
        "window_token": window_token, "day_count": len(rows),
        "estimated_delete_files": total_files, "estimated_delete_bytes": total_bytes,
        "estimated_long_term_delete_files": sum(row["estimated_long_term_delete_files"] for row in rows),
        "estimated_long_term_delete_bytes": sum(row["estimated_long_term_delete_bytes"] for row in rows),
        "days": rows,
    }
