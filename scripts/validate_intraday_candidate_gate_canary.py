#!/usr/bin/env python3
"""Validate bounded or projected real-data open3m candidate evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

import pandas as pd
import pyarrow.parquet as pq


FORBIDDEN_PATH_TOKENS = ("placebo", "nonrandom", "permuted")
CANARY_MAX_PAIR_ROWS = 10_000_000
CANARY_MAX_PAIR_BYTES = 536_870_912
REQUIRED_PAIR_COLUMNS = {
    "cancel_ts",
    "replacement_submit_ts",
    "qty_gate_distance_fraction",
    "qty_reference_selected",
    "price_gate_lane",
    "price_gate_distance_ticks",
    "replacement_marketability",
}
DERIVED_PAIR_COLUMN = "abs_delta_t_seconds"
PROJECTED_PAIR_SCHEMA = "gate_calibration_candidates_v2"
PROJECTED_PAIR_DIRECTORY = "gate_calibration_candidates"
PAIR_FINGERPRINT_VERSION = "pair_candidate_fingerprint_v4"
PRICE_UNIT_SEMANTICS = "normalized_quote_tick_v1"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON must contain an object: {path}")
    return value


def _atomic_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _full_pair_files(algobench_root: Path) -> tuple[Path, ...]:
    return tuple(
        sorted(
            path
            for path in (algobench_root / "pair_candidates").rglob(
                "components.parquet"
            )
            if path.is_file()
        )
    )


def _projected_pair_files(algobench_root: Path) -> tuple[Path, ...]:
    files: list[Path] = []
    manifests = sorted(
        (algobench_root / "derived_day_buckets").rglob("date=*/manifest.json")
    )
    for manifest_path in manifests:
        manifest = _json(manifest_path)
        if manifest.get("artifact_schema_version") != (
            "formal_derived_day_buckets_v1"
        ):
            raise ValueError(
                f"unsupported day-bucket manifest: {manifest_path}"
            )
        generation_id = str(manifest.get("generation_id", "")).strip()
        if not generation_id:
            raise ValueError(
                f"day-bucket generation is missing: {manifest_path}"
            )
        generation = (
            manifest_path.parent / "generations" / generation_id
        )
        if not (generation / ".committed").is_file():
            raise ValueError(
                f"day-bucket generation is not committed: {generation}"
            )
        components = manifest.get("components")
        if not isinstance(components, list):
            raise ValueError(
                f"day-bucket components are missing: {manifest_path}"
            )
        projected = [
            component
            for component in components
            if isinstance(component, Mapping)
            and str(component.get("relative_path", "")).startswith(
                f"{PROJECTED_PAIR_DIRECTORY}/"
            )
        ]
        if not projected:
            raise ValueError(
                f"day-bucket gate projections are missing: {manifest_path}"
            )
        for component in projected:
            relative = Path(str(component["relative_path"]))
            path = generation / relative
            if (
                path.suffix.lower() != ".parquet"
                or not path.is_file()
                or not path.resolve().is_relative_to(generation.resolve())
            ):
                raise ValueError(
                    f"invalid day-bucket gate projection: {path}"
                )
            files.append(path)
    return tuple(files)


def _candidate_files(
    algobench_root: Path,
) -> tuple[tuple[Path, ...], str]:
    full = _full_pair_files(algobench_root)
    projected = _projected_pair_files(algobench_root)
    if full and projected:
        raise ValueError(
            "full pair artifacts and projected gate candidates coexist"
        )
    if projected:
        return projected, "projected_gate_day_buckets"
    if full:
        return full, "bounded_full_pair_components"
    return (), "missing"


def _manifest_schema(component: Path) -> str | None:
    manifest = component.parent / "manifest.json"
    expected_generation: str | None = None
    if (
        not manifest.is_file()
        and component.parent.parent.name == "generations"
    ):
        expected_generation = component.parent.name
        manifest = component.parent.parent.parent / "manifest.json"
    if not manifest.is_file():
        return None
    payload = _json(manifest)
    if (
        expected_generation is not None
        and payload.get("generation_id") != expected_generation
    ):
        return None
    metadata = payload.get("metadata", {})
    candidates = (
        payload.get("artifact_schema_version"),
        payload.get("schema_version"),
        metadata.get("source_pair_schema_version")
        if isinstance(metadata, Mapping)
        else None,
        metadata.get("pair_candidate_schema_version")
        if isinstance(metadata, Mapping)
        else None,
    )
    return next(
        (str(value) for value in candidates if value == "pair_candidates_v4"),
        None,
    )


def _projected_schema(component: Path) -> str | None:
    parquet = pq.ParquetFile(component)
    metadata = parquet.metadata.metadata or {}
    encoded = metadata.get(b"sirui_gate_source_identities")
    if encoded is None:
        return None
    identities = json.loads(encoded.decode("utf-8"))
    if not isinstance(identities, Mapping) or not identities:
        return None
    for identity in identities.values():
        if not isinstance(identity, Mapping):
            return None
        quote_hash = str(identity.get("quote_metadata_hash", ""))
        rule_hash = str(identity.get("quote_rule_sha256", ""))
        if (
            identity.get("source_pair_schema_version")
            != "pair_candidates_v4"
            or identity.get("source_pair_fingerprint_version")
            != PAIR_FINGERPRINT_VERSION
            or identity.get("pair_candidate_fingerprint_version")
            != PAIR_FINGERPRINT_VERSION
            or identity.get("price_unit_semantics")
            != PRICE_UNIT_SEMANTICS
            or identity.get("return_labels_read") is not False
            or len(quote_hash) != 64
            or len(rule_hash) != 64
        ):
            return None
    return PROJECTED_PAIR_SCHEMA


def _validate_pairs(
    files: Sequence[Path],
    *,
    quantity_limit: float,
    price_limit: float,
    storage_mode: str,
) -> tuple[int, list[str]]:
    failures: list[str] = []
    rows = 0
    for path in files:
        parquet = pq.ParquetFile(path)
        available = set(parquet.schema_arrow.names)
        missing = sorted(REQUIRED_PAIR_COLUMNS - available)
        if missing:
            failures.append(f"{path}: missing pair columns {missing}")
            continue
        if storage_mode == "projected_gate_day_buckets":
            if _projected_schema(path) != PROJECTED_PAIR_SCHEMA:
                failures.append(
                    f"{path}: projected source identity is invalid"
                )
        elif _manifest_schema(path) != "pair_candidates_v4":
            failures.append(f"{path}: manifest is not pair_candidates_v4")
        columns = set(REQUIRED_PAIR_COLUMNS)
        if DERIVED_PAIR_COLUMN in available:
            columns.add(DERIVED_PAIR_COLUMN)
        for batch in parquet.iter_batches(
            batch_size=250_000,
            columns=sorted(columns),
        ):
            frame = batch.to_pandas()
            rows += len(frame)
            cancel_ts = pd.to_datetime(frame["cancel_ts"], errors="coerce")
            replacement_ts = pd.to_datetime(
                frame["replacement_submit_ts"], errors="coerce"
            )
            computed_delta = (
                replacement_ts.sub(cancel_ts).dt.total_seconds().abs()
            )
            delta = (
                pd.to_numeric(frame[DERIVED_PAIR_COLUMN], errors="coerce")
                if DERIVED_PAIR_COLUMN in frame
                else computed_delta
            )
            delta_consistent = (
                delta.sub(computed_delta).abs().le(1e-9).all()
                if DERIVED_PAIR_COLUMN in frame
                else True
            )
            if (
                delta.isna().any()
                or computed_delta.isna().any()
                or not delta.le(3.0 + 1e-12).all()
                or not computed_delta.le(3.0 + 1e-12).all()
                or not delta_consistent
            ):
                failures.append(f"{path}: abs_delta_t exceeds 3 seconds")
            for column, timestamps in (
                ("cancel_ts", cancel_ts),
                ("replacement_submit_ts", replacement_ts),
            ):
                cutoff = timestamps.dt.normalize() + pd.Timedelta(
                    hours=9,
                    minutes=33,
                )
                if timestamps.isna().any() or not timestamps.lt(cutoff).all():
                    failures.append(f"{path}: {column} is not strictly before 09:33")
            quantity = pd.to_numeric(
                frame["qty_gate_distance_fraction"], errors="coerce"
            )
            references = frame["qty_reference_selected"].astype(str)
            if (
                quantity.isna().any()
                or not quantity.le(quantity_limit + 1e-12).all()
                or not references.isin({"cancelled", "residual"}).all()
            ):
                failures.append(f"{path}: quantity gate/reference invariant failed")
            lanes = frame["price_gate_lane"].astype(str)
            if not lanes.isin({"limit_tick", "special_or_marketable"}).all():
                failures.append(f"{path}: unsupported price lane")
            ordinary = lanes.eq("limit_tick")
            price = pd.to_numeric(
                frame["price_gate_distance_ticks"], errors="coerce"
            )
            if (
                price.loc[ordinary].isna().any()
                or not price.loc[ordinary].le(price_limit + 1e-12).all()
            ):
                failures.append(f"{path}: ordinary Xp invariant failed")
            special = lanes.eq("special_or_marketable")
            marketability = pd.to_numeric(
                frame["replacement_marketability"], errors="coerce"
            )
            if (
                marketability.loc[special].isna().any()
                or not marketability.loc[special].map(math.isfinite).all()
                or not marketability.loc[special].gt(0.0).all()
                or not marketability.loc[special].le(1.0).all()
            ):
                failures.append(f"{path}: special marketability is unobservable")
    return rows, failures


def _validate_response(root: Path, result: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    audits = tuple(sorted(root.rglob("response_window_audit*.parquet")))
    for path in audits:
        frame = pd.read_parquet(path)
        required = {"shock_ts", "shock_seq", "action_ts", "action_seq"}
        if not required.issubset(frame.columns):
            failures.append(f"{path}: incomplete response audit")
            continue
        shock_ts = pd.to_datetime(frame["shock_ts"], errors="coerce")
        action_ts = pd.to_datetime(frame["action_ts"], errors="coerce")
        shock_seq = pd.to_numeric(frame["shock_seq"], errors="coerce")
        action_seq = pd.to_numeric(frame["action_seq"], errors="coerce")
        lower = action_ts - pd.Timedelta(seconds=1)
        causal = shock_seq.lt(action_seq) & shock_ts.le(action_ts)
        if (
            shock_ts.isna().any()
            or action_ts.isna().any()
            or not shock_ts.ge(lower).all()
            or not shock_ts.lt(action_ts).all()
            or not causal.all()
        ):
            failures.append(f"{path}: response shock falls outside [action-1s, action)")
    response = result.get("response_window", {})
    if not isinstance(response, Mapping):
        return [*failures, "result response_window is missing"]
    if response.get("lookback_seconds") not in ([1.0], (1.0,), 1.0):
        failures.append("response lookback is not exactly 1 second")
    if (
        response.get("lower_inclusive") is not True
        or response.get("upper_exclusive") is not True
        or response.get("same_timestamp_lower_sequence_included") is not True
        or response.get("validated") is not True
    ):
        failures.append("response boundary contract is incomplete")
    return failures


def validate(output_root: Path, study_config: Path) -> dict[str, Any]:
    root = output_root.expanduser().resolve()
    config = study_config.expanduser().resolve()
    result_path = root / "INTRADAY_FEASIBILITY_RESULT.json"
    result = _json(result_path)
    failures: list[str] = []
    if result.get("status") != "completed":
        failures.append("run result is not completed")
    if result.get("study_config_sha256") != _sha256(config):
        failures.append("study config SHA-256 mismatch")
    if result.get("pair_schema") != "pair_candidates_v4":
        failures.append("result pair schema is not pair_candidates_v4")
    if result.get("pair_candidate_window_events", "missing") is not None:
        failures.append("pair event cap must be null")
    candidate_gate = result.get("candidate_gate", {})
    if not isinstance(candidate_gate, Mapping):
        failures.append("candidate gate result is missing")
        candidate_gate = {}
    quantity = float(candidate_gate.get("quantity_gate_fraction", -1))
    price = float(candidate_gate.get("limit_price_gate_ticks", -1))
    if (quantity, price) != (1.0, 10.0):
        failures.append("canary must use sweep upper bounds Xq=1/Xp=10")
    if candidate_gate.get("calibration_sweep_only") is not True:
        failures.append("canary is not marked calibration_sweep_only")
    files, storage_mode = _candidate_files(root / "algobench")
    if not files:
        failures.append("canary has no candidate evidence files")
        pair_rows = 0
    else:
        pair_rows, pair_failures = _validate_pairs(
            files,
            quantity_limit=quantity,
            price_limit=price,
            storage_mode=storage_mode,
        )
        failures.extend(pair_failures)
    pair_bytes = sum(path.stat().st_size for path in files)
    if storage_mode == "bounded_full_pair_components":
        if pair_rows > CANARY_MAX_PAIR_ROWS:
            failures.append("bounded canary pair row cap exceeded")
        if pair_bytes > CANARY_MAX_PAIR_BYTES:
            failures.append("bounded canary pair byte cap exceeded")
    if storage_mode == "projected_gate_day_buckets":
        funnel = result.get("funnel_reconciliation")
        reconciliations = result.get("day_bucket_reconciliation")
        expected_rows = (
            int(funnel.get("candidate_rows", -1))
            if isinstance(funnel, Mapping)
            else -1
        )
        bucket_rows = (
            sum(
                int(value.get("gate_candidate_row_count", -1))
                for value in reconciliations
                if isinstance(value, Mapping)
            )
            if isinstance(reconciliations, list)
            else -1
        )
        if pair_rows != expected_rows or pair_rows != bucket_rows:
            failures.append(
                "projected candidate rows do not reconcile with result"
            )
        if result.get("forbidden_path_absence") is not True:
            failures.append("full candidate artifact absence is not attested")
    failures.extend(_validate_response(root, result))
    forbidden_paths = [
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if any(
            token in path.relative_to(root).as_posix().lower()
            for token in FORBIDDEN_PATH_TOKENS
        )
    ]
    if forbidden_paths:
        failures.append(f"forbidden placebo paths: {sorted(forbidden_paths)}")
    telemetry_text = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in root.rglob("*.json")
    )
    if "placebo_build_seconds" in telemetry_text or "placebo_write_seconds" in telemetry_text:
        failures.append("forbidden placebo telemetry")
    placebo = result.get("placebo_absence", {})
    if (
        not isinstance(placebo, Mapping)
        or placebo.get("confirmed") is not True
        or placebo.get("active_placebo_dependencies") != 0
        or placebo.get("active_calib_placebo_records") != 0
    ):
        failures.append("placebo absence attestation failed")
    frozen_root = result.get("frozen_parameters_root")
    frozen_hash = result.get("frozen_parameters_sha256")
    if frozen_root:
        resolved = Path(str(frozen_root))
        if not resolved.exists() or not frozen_hash:
            failures.append("frozen parameters hash/path mismatch")
    elif frozen_hash is not None:
        failures.append("unexpected frozen parameters hash")
    payload = {
        "schema_version": "intraday_candidate_gate_canary_validation_v1",
        "status": "pass" if not failures else "fail",
        "output_root": str(root),
        "study_config": str(config),
        "study_config_sha256": _sha256(config),
        "candidate_storage_mode": storage_mode,
        "pair_files": len(files),
        "pair_rows": pair_rows,
        "pair_bytes": pair_bytes,
        "checks": {
            "pair_abs_delta_t_lte_3s": not any("abs_delta_t" in value for value in failures),
            "pair_events_before_0933": not any("09:33" in value for value in failures),
            "pair_event_cap_null": result.get("pair_candidate_window_events", "missing") is None,
            "ordinary_xp": not any("ordinary Xp" in value for value in failures),
            "dual_quantity_reference": not any("quantity gate" in value for value in failures),
            "special_marketability": not any("marketability" in value for value in failures),
            "response_window": not any("response" in value for value in failures),
            "placebo_absent": not any("placebo" in value for value in failures),
            "pair_schema_v4": result.get("pair_schema") == "pair_candidates_v4",
            "candidate_evidence_reconciled": not any(
                "candidate evidence" in value
                or "candidate rows" in value
                or "candidate artifact" in value
                for value in failures
            ),
            "config_hash_match": result.get("study_config_sha256") == _sha256(config),
            "frozen_hash_match": not any("frozen" in value for value in failures),
        },
        "failures": failures,
    }
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--json-output", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = validate(args.output_root, args.study_config)
    if args.json_output:
        _atomic_json(args.json_output.expanduser().resolve(), payload)
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0 if payload["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
