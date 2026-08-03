#!/usr/bin/env python3
"""Import an accepted intraday runtime while retaining a fresh interval L1 cache."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
from typing import Mapping, Sequence

import pandas as pd

from formal_study_control import calibration_handoff_evidence
from intraday_interval_contract import (
    dates_sha256,
    load_interval_contract,
)


SCHEMA_VERSION = "intraday_interval_calibration_handoff_v4"
SOURCE_SCHEMA_VERSION = "intraday_calibration_handoff_v2"
LIQUIDITY_PROJECTION_SCHEMA_VERSION = (
    "intraday_interval_liquidity_projection_v1"
)
REFERENCE_FILES = ("manifest.md", "batch_manifest.jsonl", "preflight.parquet")
LIQUIDITY_MEMBERSHIP = "liquidity_group_2026q2_calibweek_v1.parquet"
LIQUIDITY_MAPPING = "liquidity_group_2026q2_dates_v1.parquet"
LIQUIDITY_COLUMNS = (
    "liquidity_group",
    "turnover_rate_median",
    "n_valid_dates",
    "unobservable_reason",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_json(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON payload must be a mapping: {path}")
    return payload


def _git_revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"],
        text=True,
    ).strip()


def _guard_evidence(
    pointer: Path,
    *,
    execution_revision: str,
    imported_reference: bool = False,
) -> dict[str, object]:
    if not pointer.is_file():
        raise FileNotFoundError(pointer)
    manifest = Path(pointer.read_text(encoding="utf-8").strip()).resolve()
    payload = _load_json(manifest)
    argv = payload.get("argv")
    watchdog = payload.get("watchdog")
    if (
        not isinstance(argv, list)
        or (
            (
                "scripts/import_intraday_reference_seed.py"
                if imported_reference
                else "scripts/run_l1_fetch.py"
            )
            not in argv
        )
        or payload.get("git_revision") != execution_revision
        or payload.get("exit_code") != 0
        or payload.get("termination_reason") is not None
        or payload.get("guard_error") not in (None, "")
        or not isinstance(watchdog, Mapping)
        or watchdog.get("triggered") is not False
    ):
        raise ValueError("fresh interval L1 guard evidence mismatch")
    return {
        "pointer": str(pointer),
        "pointer_sha256": _sha256(pointer),
        "manifest": str(manifest),
        "manifest_sha256": _sha256(manifest),
        "argv": list(argv),
    }


def _fresh_reference_evidence(
    validation_path: Path,
    *,
    target_root: Path,
    latest_complete_date: str,
    reference_seed_import: Path | None = None,
) -> dict[str, object]:
    payload = _load_json(validation_path)
    reference_root = (target_root / "anchors" / "raw" / "reference").resolve()
    datasets = payload.get("datasets")
    if (
        payload.get("passed") is not True
        or payload.get("generation_count") != 1
        or Path(str(payload.get("output_root", ""))).resolve() != target_root
        or Path(str(payload.get("reference_root", ""))).resolve()
        != reference_root
        or not isinstance(datasets, Mapping)
    ):
        raise ValueError("fresh interval L1 validation identity mismatch")
    for name in ("daily_price", "daily_price_adjusted", "st_status"):
        dataset = datasets.get(name)
        if (
            not isinstance(dataset, Mapping)
            or dataset.get("date_max") != latest_complete_date
            or int(dataset.get("rows", 0)) <= 0
        ):
            raise ValueError(f"fresh interval L1 dataset mismatch: {name}")
    if not reference_root.is_dir() or reference_root.is_symlink():
        raise ValueError("fresh interval L1 reference must be a real directory")
    artifacts = []
    for name in REFERENCE_FILES:
        path = reference_root / name
        if not path.is_file():
            raise FileNotFoundError(path)
        artifacts.append(
            {
                "name": name,
                "path": str(path),
                "bytes": path.stat().st_size,
                "sha256": _sha256(path),
            }
        )
    import_evidence: dict[str, object] | None = None
    if reference_seed_import is not None:
        seed = _load_json(reference_seed_import)
        if (
            seed.get("schema_version") != "intraday-reference-seed-import-v1"
            or seed.get("status") != "complete"
            or Path(str(seed.get("target_output_root", ""))).resolve()
            != target_root
            or seed.get("publication_mode")
            != "absolute_symlink_no_clobber"
            or seed.get("generation_count") != 1
        ):
            raise ValueError("immutable reference seed import identity mismatch")
        import_evidence = {
            "path": str(reference_seed_import),
            "sha256": _sha256(reference_seed_import),
            "source_output_root": seed.get("source_output_root"),
            "publication_mode": seed.get("publication_mode"),
        }
    return {
        "mode": (
            "immutable_completed_interval_reference_seed"
            if import_evidence is not None
            else "fresh_interval_reference"
        ),
        "root": str(reference_root),
        "validation_path": str(validation_path),
        "validation_sha256": _sha256(validation_path),
        "latest_complete_date": latest_complete_date,
        "artifacts": artifacts,
        **({"reference_seed_import": import_evidence} if import_evidence else {}),
    }


def _link(target: Path, source: Path) -> None:
    source = source.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    target.symlink_to(source, target_is_directory=source.is_dir())
    if target.resolve() != source:
        raise RuntimeError(f"runtime handoff link mismatch: {target}")


def _artifact(path: Path) -> dict[str, object]:
    if not path.is_file():
        raise FileNotFoundError(path)
    return {
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _write_interval_liquidity_projection(
    *,
    source_root: Path,
    target_root: Path,
    interval_contract: Path,
    contract: Mapping[str, object],
) -> dict[str, object]:
    """Repeat the immutable calibration membership over accepted dates.

    This is a date-domain compatibility projection only.  It deliberately
    does not rebuild membership, quantiles, or any calibration statistic.
    """

    dates = tuple(str(value) for value in contract["trading_dates"])
    if (
        not dates
        or len(dates) != contract.get("trading_date_count")
        or dates_sha256(dates) != contract.get("trading_dates_sha256")
    ):
        raise ValueError("interval liquidity dates do not match the contract")

    source_manifest_path = source_root / "MANIFEST.json"
    membership_path = source_root / LIQUIDITY_MEMBERSHIP
    source_mapping_path = source_root / LIQUIDITY_MAPPING
    source_manifest = _load_json(source_manifest_path)
    if (
        source_manifest.get("schema_version")
        != "liquidity-group-2026q2-calibweek-v1"
        or source_manifest.get("return_labels_read") is not False
        or source_manifest.get("membership_file") != LIQUIDITY_MEMBERSHIP
        or source_manifest.get("evaluation_mapping_file")
        != LIQUIDITY_MAPPING
        or source_manifest.get("membership_file_sha256")
        != _sha256(membership_path)
        or source_manifest.get("evaluation_mapping_file_sha256")
        != _sha256(source_mapping_path)
    ):
        raise ValueError("source frozen liquidity manifest mismatch")

    membership = pd.read_parquet(membership_path)
    required_membership = {"code", *LIQUIDITY_COLUMNS}
    if (
        not required_membership.issubset(membership.columns)
        or membership.empty
        or membership["code"].duplicated().any()
    ):
        raise ValueError("source frozen liquidity membership is invalid")
    membership = membership.copy()
    membership["code"] = membership["code"].astype(str).str.zfill(6)
    membership = membership.sort_values("code", kind="mergesort").reset_index(
        drop=True
    )

    source_mapping = pd.read_parquet(source_mapping_path)
    required_mapping = {"date", "code", *LIQUIDITY_COLUMNS}
    if (
        set(source_mapping.columns) != required_mapping
        or source_mapping.empty
        or source_mapping.duplicated(["date", "code"]).any()
    ):
        raise ValueError("source frozen liquidity date mapping is invalid")
    source_mapping = source_mapping.copy()
    source_mapping["date"] = source_mapping["date"].astype(str)
    source_mapping["code"] = source_mapping["code"].astype(str).str.zfill(6)
    source_mapping = source_mapping.sort_values(
        ["date", "code"], kind="mergesort"
    ).reset_index(drop=True)
    source_dates = tuple(sorted(source_mapping["date"].unique()))
    overlap_dates = tuple(value for value in source_dates if value in dates)
    if not overlap_dates:
        raise ValueError(
            "interval liquidity projection has no source-date overlap"
        )

    projected = pd.MultiIndex.from_product(
        [dates, membership["code"].astype(str)],
        names=["date", "code"],
    ).to_frame(index=False)
    projected = projected.merge(
        membership[["code", *LIQUIDITY_COLUMNS]],
        on="code",
        how="left",
        validate="many_to_one",
    ).sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
    projected = projected[list(source_mapping.columns)]

    source_overlap = source_mapping.loc[
        source_mapping["date"].isin(overlap_dates)
    ].reset_index(drop=True)
    projected_overlap = projected.loc[
        projected["date"].isin(overlap_dates)
    ].reset_index(drop=True)
    try:
        pd.testing.assert_frame_equal(
            projected_overlap,
            source_overlap,
            check_dtype=True,
            check_like=False,
        )
    except AssertionError as exc:
        raise ValueError(
            "interval liquidity projection changes source-period rows"
        ) from exc

    if target_root.exists() or target_root.is_symlink():
        raise FileExistsError(target_root)
    target_root.mkdir(parents=True)
    target_membership = target_root / LIQUIDITY_MEMBERSHIP
    target_membership.symlink_to(membership_path.resolve())
    if target_membership.resolve() != membership_path.resolve():
        raise RuntimeError("interval liquidity membership link mismatch")
    target_mapping = target_root / LIQUIDITY_MAPPING
    temporary_mapping = target_mapping.with_name(f".{target_mapping.name}.tmp")
    projected.to_parquet(temporary_mapping, index=False)
    os.replace(temporary_mapping, target_mapping)

    projection_manifest = {
        "schema_version": LIQUIDITY_PROJECTION_SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "projection_rule": (
            "repeat_frozen_calibration_week_membership_by_accepted_date"
        ),
        "business_semantics_changed": False,
        "parameter_recalibration": False,
        "return_labels_read": False,
        "interval_contract": {
            "path": str(interval_contract),
            "sha256": _sha256(interval_contract),
        },
        "trading_date_count": len(dates),
        "trading_dates_sha256": dates_sha256(dates),
        "source_overlap_date_count": len(overlap_dates),
        "source_overlap_dates_sha256": dates_sha256(overlap_dates),
        "source_overlap_rows_identical": True,
        "source_liquidity_root": str(source_root),
        "source_manifest": _artifact(source_manifest_path),
        "source_membership": {
            **_artifact(membership_path),
            "row_count": len(membership),
        },
        "source_mapping": {
            **_artifact(source_mapping_path),
            "row_count": len(source_mapping),
            "date_count": len(source_dates),
        },
        "target_liquidity_root": str(target_root),
        "target_membership": {
            **_artifact(target_membership),
            "resolved_path": str(target_membership.resolve()),
            "row_count": len(membership),
        },
        "target_mapping": {
            **_artifact(target_mapping),
            "row_count": len(projected),
            "date_count": len(dates),
        },
        "frozen_group_counts": dict(
            source_manifest.get("group_counts", {})
        ),
        "frozen_q1": source_manifest.get("q1"),
        "frozen_q2": source_manifest.get("q2"),
    }
    projection_manifest_path = target_root / "MANIFEST.json"
    temporary_manifest = projection_manifest_path.with_name(
        f".{projection_manifest_path.name}.tmp"
    )
    temporary_manifest.write_text(
        json.dumps(
            projection_manifest,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary_manifest, projection_manifest_path)
    return {
        "manifest": str(projection_manifest_path),
        "manifest_sha256": _sha256(projection_manifest_path),
        "evidence": projection_manifest,
    }


def build_handoff(
    *,
    source_output_root: str | Path,
    target_output_root: str | Path,
    study_config: str | Path,
    business_revision: str,
    execution_revision: str,
    l1_validation: str | Path,
    l1_guard_pointer: str | Path,
    reference_latest_complete_date: str,
    panel_ready_end: str,
    interval_contract: str | Path,
    evaluation_config: str | Path,
    registry: str | Path,
    reference_seed_import: str | Path | None = None,
) -> dict[str, object]:
    source_root = Path(source_output_root).expanduser().resolve()
    target_root = Path(target_output_root).expanduser().resolve()
    if source_root == target_root:
        raise ValueError("source and target output roots must differ")
    if execution_revision != _git_revision():
        raise ValueError("execution revision must match the current checkout")
    if date.fromisoformat(panel_ready_end) > date.fromisoformat(
        reference_latest_complete_date
    ):
        raise ValueError("panel-ready end exceeds the reference completeness date")
    interval_contract_path = Path(interval_contract).expanduser().resolve()
    contract = load_interval_contract(
        interval_contract_path,
        study_config=study_config,
        evaluation_config=evaluation_config,
        registry=registry,
        business_revision=business_revision,
    )
    if contract.get("actual_end") != panel_ready_end:
        raise ValueError("panel-ready end does not match the interval contract")
    source_handoff_path = source_root / "CALIBRATION_HANDOFF.json"
    source_handoff = _load_json(source_handoff_path)
    if source_handoff.get("schema_version") != SOURCE_SCHEMA_VERSION:
        raise ValueError("source must use the accepted runtime-bundle handoff")
    inherited_evidence = calibration_handoff_evidence(
        study_config,
        source_root,
        revision=business_revision,
    )
    if inherited_evidence.get("status") != "complete":
        raise ValueError("source runtime-bundle handoff is not accepted")

    validation_path = Path(l1_validation).expanduser().resolve()
    reference = _fresh_reference_evidence(
        validation_path,
        target_root=target_root,
        latest_complete_date=reference_latest_complete_date,
        reference_seed_import=(
            Path(reference_seed_import).expanduser().resolve()
            if reference_seed_import is not None
            else None
        ),
    )
    guard = _guard_evidence(
        Path(l1_guard_pointer).expanduser().resolve(),
        execution_revision=execution_revision,
        imported_reference=reference_seed_import is not None,
    )

    imports = source_handoff.get("imports")
    source = source_handoff.get("source")
    if not isinstance(imports, Mapping) or not isinstance(source, Mapping):
        raise ValueError("source runtime-bundle handoff sections are missing")
    runtime_root = Path(str(imports.get("runtime_bundle", ""))).resolve()
    runtime_manifest = runtime_root / "RUNTIME_BUNDLE.json"
    runtime = _load_json(runtime_manifest)
    baseline = runtime.get("baseline_manifest")
    if not isinstance(baseline, Mapping):
        raise ValueError("runtime baseline manifest is missing")
    baseline_root = (
        runtime_root / str(baseline.get("relative_path", ""))
    ).parent.resolve()
    liquidity_root = (source_root / "calibration" / "liquidity").resolve()
    historical_root = (
        source_root / "calibration" / "open3m_v1" / "historical"
    ).resolve()
    if not historical_root.is_dir():
        raise FileNotFoundError(historical_root)

    liquidity_projection = _write_interval_liquidity_projection(
        source_root=liquidity_root,
        target_root=target_root / "calibration" / "liquidity",
        interval_contract=interval_contract_path,
        contract=contract,
    )
    _link(
        target_root
        / "hist_baselines"
        / "hist_baseline_v1"
        / "win_0930_0933"
        / "frozen",
        baseline_root,
    )
    _link(target_root / "RUNTIME_BUNDLE.json", runtime_manifest)
    _link(
        target_root / "calibration" / "open3m_v1" / "historical",
        historical_root,
    )
    if any(
        path.exists()
        for path in (
            target_root / "calibration" / "open1h_v1",
            target_root
            / "hist_baselines"
            / "hist_baseline_v1"
            / "win_0930_1030",
        )
    ):
        raise ValueError("interval handoff imported interday calibration")

    return {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "revision": business_revision,
        "business_revision": business_revision,
        "execution_revision": execution_revision,
        "reference_latest_complete_date": reference_latest_complete_date,
        "panel_ready_end": panel_ready_end,
        "return_labels_read": False,
        "imports": dict(imports),
        "source": dict(source),
        "frozen_parameters_root": source_handoff.get(
            "frozen_parameters_root"
        ),
        "frozen_parameter_sha256": source_handoff.get(
            "frozen_parameter_sha256"
        ),
        "interday_calibration_artifacts": {"imported": False},
        "inherited_handoff": {
            "path": str(source_handoff_path),
            "sha256": _sha256(source_handoff_path),
            "schema_version": SOURCE_SCHEMA_VERSION,
            "evidence": inherited_evidence,
        },
        "target_reference": {
            **reference,
            "guard": guard,
        },
        "liquidity_projection": liquidity_projection,
        "target_links": {
            "liquidity": str(target_root / "calibration" / "liquidity"),
            "baseline": str(
                target_root
                / "hist_baselines"
                / "hist_baseline_v1"
                / "win_0930_0933"
                / "frozen"
            ),
            "runtime_manifest": str(target_root / "RUNTIME_BUNDLE.json"),
            "historical": str(
                target_root / "calibration" / "open3m_v1" / "historical"
            ),
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-output-root", type=Path, required=True)
    parser.add_argument("--target-output-root", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--execution-revision", required=True)
    parser.add_argument("--l1-validation", type=Path, required=True)
    parser.add_argument("--l1-guard-pointer", type=Path, required=True)
    parser.add_argument("--reference-latest-complete-date", required=True)
    parser.add_argument("--panel-ready-end", required=True)
    parser.add_argument("--interval-contract", type=Path, required=True)
    parser.add_argument("--evaluation-config", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--reference-seed-import", type=Path)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = build_handoff(
        source_output_root=args.source_output_root,
        target_output_root=args.target_output_root,
        study_config=args.study_config,
        business_revision=args.business_revision,
        execution_revision=args.execution_revision,
        l1_validation=args.l1_validation,
        l1_guard_pointer=args.l1_guard_pointer,
        reference_latest_complete_date=args.reference_latest_complete_date,
        panel_ready_end=args.panel_ready_end,
        interval_contract=args.interval_contract,
        evaluation_config=args.evaluation_config,
        registry=args.registry,
        reference_seed_import=args.reference_seed_import,
    )
    target = args.json_output.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(target)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    print(json.dumps({"path": str(target), "sha256": _sha256(target)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
