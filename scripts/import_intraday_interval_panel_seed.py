#!/usr/bin/env python3
"""Import immutable prior panel/label days into a new interval output root."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = Path(__file__).resolve().parent
SRC = REPO_ROOT / "因子" / "algobench" / "src"
for value in (SCRIPTS_ROOT, SRC):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from algobench.formal_study import load_formal_study  # noqa: E402
from intraday_interval_contract import load_interval_contract  # noqa: E402


SCHEMA_VERSION = "intraday-interval-panel-seed-import-v1"
EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"
LABEL_FAMILY_ID = "intraday_vwap_0944_0945_from_0933_v1"


def validate_completed_suffix_dates(
    *,
    source_dates: Sequence[str],
    unified_dates: Sequence[str],
    source_seed_start: str,
    source_seed_end: str,
    expected_source_date_count: int,
) -> dict[str, object]:
    source = tuple(str(value) for value in source_dates)
    unified = tuple(str(value) for value in unified_dates)
    if expected_source_date_count != 131 or len(source) != 131:
        raise ValueError("completed suffix source must contain exactly 131 dates")
    if (
        source != tuple(sorted(set(source)))
        or unified != tuple(sorted(set(unified)))
        or source[0] != source_seed_start
        or source[-1] != source_seed_end
        or tuple(unified[-len(source) :]) != source
    ):
        raise ValueError("completed interval source is not the exact ordered suffix")
    return {
        "source_position": "suffix",
        "source_seed_start": source_seed_start,
        "source_seed_end": source_seed_end,
        "reused_date_count": len(source),
    }


def validate_panel_resume_summary(
    *,
    summary: str,
    prefix_dates: Sequence[str],
    source_dates: Sequence[str],
    processed_dates: Sequence[str],
    skipped_dates: Sequence[str],
) -> dict[str, int]:
    pattern = re.compile(
        r"^formal-fixed-history dates=(\d+) segments=(\d+) windows=1 "
        r"processed=(\d+) skipped=(\d+) failed=(\d+)$"
    )
    match = pattern.fullmatch(summary.strip())
    if match is None:
        raise ValueError("panel resume summary format mismatch")
    total, segments, processed, skipped, failed = (int(value) for value in match.groups())
    prefix = tuple(str(value) for value in prefix_dates)
    source = tuple(str(value) for value in source_dates)
    processed_values = tuple(str(value) for value in processed_dates)
    skipped_values = tuple(str(value) for value in skipped_dates)
    if processed_values != prefix or any(not value.startswith("2025-") for value in processed_values):
        raise ValueError("panel processed dates do not equal the 2025 prefix")
    if skipped_values != source or any(not value.startswith("2026-") for value in skipped_values):
        raise ValueError("panel skipped dates do not equal the immutable source suffix")
    if (
        total != len(prefix) + len(source)
        or segments != 2
        or processed != len(prefix)
        or skipped != len(source)
        or len(source) != 131
        or failed != 0
        or tuple(sorted((*processed_values, *skipped_values)))
        != tuple((*prefix, *source))
    ):
        raise ValueError("panel resume scheduler counts mismatch")
    return {
        "processed": processed,
        "skipped": skipped,
        "failed": failed,
        "segments": segments,
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def availability_paths(root: Path, day: str) -> tuple[Path, Path]:
    """Return the canonical formal availability parquet/manifest paths."""

    day_root = (
        root
        / "panel_win0930_0933"
        / "l2_availability"
        / f"date={day}"
    )
    return (
        day_root / "availability.parquet",
        day_root / "availability.manifest.json",
    )


def _validated_retry_source(
    *,
    prior_failed_panel_run_root: Path,
    contract: Mapping[str, object],
) -> tuple[Path, tuple[str, ...], dict[str, object]]:
    run_root = prior_failed_panel_run_root.expanduser().resolve()
    readiness = contract.get("panel_readiness")
    readiness_payload = (
        readiness.get("payload") if isinstance(readiness, Mapping) else None
    )
    provenance = (
        readiness_payload.get("prior_failed_panel_retry")
        if isinstance(readiness_payload, Mapping)
        else None
    )
    if (
        not isinstance(provenance, Mapping)
        or provenance.get("run_root") != str(run_root)
        or provenance.get("run_id") != run_root.name
        or provenance.get("output_root") != str(run_root / "algobench")
        or provenance.get("continuation_root")
        != str(run_root / "continuations" / run_root.name)
        or provenance.get("resource_failure") is not False
        or provenance.get("watchdog_triggered") is not False
    ):
        raise ValueError("retry seed prior panel provenance mismatch")
    for name in (
        "failed_result",
        "interval_contract",
        "panel_log",
        "guard_pointer",
        "guard_manifest",
        "scheduler_failures",
    ):
        declaration = provenance.get(name)
        if not isinstance(declaration, Mapping):
            raise ValueError(f"retry seed {name} provenance is missing")
        path = Path(str(declaration.get("path", ""))).expanduser().resolve()
        if (
            not path.is_file()
            or run_root not in path.parents
            or declaration.get("sha256") != _sha256(path)
        ):
            raise ValueError(f"retry seed {name} provenance changed")
    summary = provenance.get("summary")
    label_audit = provenance.get("label_input_audit")
    excluded = contract.get("excluded_trading_dates")
    if (
        not isinstance(summary, Mapping)
        or int(summary.get("failed", -1)) != 1
        or not isinstance(label_audit, Mapping)
        or label_audit.get("reason") != "intraday_label_trade_input_absent"
        or label_audit.get("trade_rows") != 0
        or label_audit.get("business_label_code_modified") is not False
        or not isinstance(excluded, list)
        or label_audit not in excluded
        or label_audit.get("date") in contract.get("trading_dates", [])
    ):
        raise ValueError("retry seed failed label identity mismatch")
    dates = tuple(str(value) for value in contract["trading_dates"])
    return run_root / "algobench", dates, dict(provenance)


def _validated_completed_interval_source(
    *,
    source: Path,
    evaluation_path: Path,
    evaluation: Mapping[str, object],
    source_dates: tuple[str, ...],
    contract: Mapping[str, object],
    business_revision: str,
    source_continuation_root: Path | None = None,
    expected_source_final_sha256: str | None = None,
    expected_source_contract_sha256: str | None = None,
    expected_source_panel_sha256: str | None = None,
    expected_source_evaluation_sha256: str | None = None,
    expected_source_formal_sha256: str | None = None,
) -> dict[str, object]:
    """Bind a previously completed interval result as an immutable seed."""

    run_root = source.parent
    continuation = (
        source_continuation_root.expanduser().resolve()
        if source_continuation_root is not None
        else run_root / "continuations" / run_root.name
    )
    strict_suffix_source = (
        source_continuation_root is not None
        or expected_source_contract_sha256 is not None
    )
    paths = {
        "final_result": continuation / "INTRADAY_INTERVAL_RESUME_RESULT.json",
        "panel_manifest": source / "INTERVAL_PANEL_MANIFEST.json",
        "formal_result": source / "FORMAL_STUDY_RESULT.json",
        "evaluation_manifest": evaluation_path,
    }
    if strict_suffix_source:
        paths["interval_contract"] = continuation / "INTERVAL_CONTRACT.json"
    payloads = {
        name: _load(path) for name, path in paths.items()
    }
    final = payloads["final_result"]
    source_contract = payloads.get("interval_contract", {})
    panel = payloads["panel_manifest"]
    formal = payloads["formal_result"]
    if (
        final.get("status") != "complete"
        or final.get("business_revision") != business_revision
        or Path(str(final.get("output_root", ""))).resolve() != source
        or final.get("interval_contract", {}).get("actual_end")
        != source_dates[-1]
        or final.get("interval_contract", {}).get("trading_date_count")
        != len(source_dates)
        or panel.get("status") != "complete"
        or panel.get("dates") != list(source_dates)
        or panel.get("date_count") != len(source_dates)
        or panel.get("factor_count") != 165
        or formal.get("status") != "complete"
        or formal.get("business_revision") != business_revision
        or formal.get("validations", {}).get("evaluation_dates")
        != list(source_dates)
        or evaluation.get("date_range", {}).get("observed_days")
        != list(source_dates)
        or final.get("panel", {}).get("path")
        != str(paths["panel_manifest"])
        or final.get("panel", {}).get("sha256")
        != _sha256(paths["panel_manifest"])
        or final.get("evaluation", {}).get("path")
        != str(paths["evaluation_manifest"])
        or final.get("evaluation", {}).get("sha256")
        != _sha256(paths["evaluation_manifest"])
        or final.get("formal_result", {}).get("path")
        != str(paths["formal_result"])
        or final.get("formal_result", {}).get("sha256")
        != _sha256(paths["formal_result"])
        or (
            strict_suffix_source
            and (
                source_contract.get("status") != "accepted"
                or source_contract.get("trading_dates") != list(source_dates)
                or source_contract.get("trading_dates_sha256")
                != contract.get(
                    "source_seed_dates_sha256",
                    source_contract.get("trading_dates_sha256"),
                )
            )
        )
        or not set(source_dates).issubset(contract["trading_dates"])
    ):
        raise ValueError("completed interval seed provenance mismatch")
    expected_hashes = {
        "final_result": expected_source_final_sha256,
        "panel_manifest": expected_source_panel_sha256,
        "evaluation_manifest": expected_source_evaluation_sha256,
        "formal_result": expected_source_formal_sha256,
    }
    if strict_suffix_source:
        expected_hashes["interval_contract"] = expected_source_contract_sha256
    for name, expected in expected_hashes.items():
        if expected is not None and _sha256(paths[name]) != expected:
            raise ValueError(f"completed interval source {name} SHA-256 mismatch")
    return {
        "run_id": run_root.name,
        "run_root": str(run_root),
        "continuation_root": str(continuation),
        "source_end": source_dates[-1],
        "source_date_count": len(source_dates),
        "artifacts": {
            name: {
                "path": str(path),
                "sha256": _sha256(path),
                "bytes": path.stat().st_size,
            }
            for name, path in paths.items()
        },
    }


def import_seed(
    *,
    source_output_root: str | Path,
    target_output_root: str | Path,
    study_config: str | Path,
    interval_contract: str | Path,
    business_revision: str,
    prior_failed_panel_run_root: str | Path | None = None,
    source_continuation_root: str | Path | None = None,
    source_seed_start: str | None = None,
    source_seed_end: str | None = None,
    expected_source_date_count: int | None = None,
    expected_source_final_sha256: str | None = None,
    expected_source_contract_sha256: str | None = None,
    expected_source_panel_sha256: str | None = None,
    expected_source_evaluation_sha256: str | None = None,
    expected_source_formal_sha256: str | None = None,
) -> dict[str, object]:
    primary_source = Path(source_output_root).expanduser().resolve()
    target = Path(target_output_root).expanduser().resolve()
    study = load_formal_study(study_config)
    contract = load_interval_contract(
        interval_contract,
        study_config=study_config,
        evaluation_config=study.evaluation_config,
        registry=study.registry,
        business_revision=business_revision,
    )
    retry_provenance: dict[str, object] | None = None
    completed_source_provenance: dict[str, object] | None = None
    suffix: dict[str, object] | None = None
    source_evaluation: Path | None = None
    if prior_failed_panel_run_root is None:
        source = primary_source
        source_evaluation = (
            source
            / "evaluations"
            / f"evaluation={EVALUATION_ID}"
            / "manifest.json"
        )
        evaluation = _load(source_evaluation)
        source_dates = tuple(
            str(value)
            for value in evaluation.get("date_range", {}).get(
                "observed_days", ()
            )
        )
        if (
            evaluation.get("business_revision") != business_revision
            or evaluation.get("evaluation_id") != EVALUATION_ID
            or evaluation.get("expected_factors") != 165
            or evaluation.get("failed_factors") != 0
            or not set(source_dates).issubset(contract["trading_dates"])
        ):
            raise ValueError(
                "prior interval seed evaluation identity mismatch"
            )
        completed_result = (
            source.parent
            / "continuations"
            / source.parent.name
            / "INTRADAY_INTERVAL_RESUME_RESULT.json"
        )
        if completed_result.is_file():
            completed_source_provenance = (
                _validated_completed_interval_source(
                    source=source,
                    evaluation_path=source_evaluation,
                    evaluation=evaluation,
                    source_dates=source_dates,
                    contract=contract,
                    business_revision=business_revision,
                    source_continuation_root=(
                        Path(source_continuation_root)
                        if source_continuation_root is not None
                        else None
                    ),
                    expected_source_final_sha256=expected_source_final_sha256,
                    expected_source_contract_sha256=expected_source_contract_sha256,
                    expected_source_panel_sha256=expected_source_panel_sha256,
                    expected_source_evaluation_sha256=(
                        expected_source_evaluation_sha256
                    ),
                    expected_source_formal_sha256=expected_source_formal_sha256,
                )
            )
            if source_seed_start is not None:
                suffix = validate_completed_suffix_dates(
                    source_dates=source_dates,
                    unified_dates=contract["trading_dates"],
                    source_seed_start=source_seed_start,
                    source_seed_end=str(source_seed_end),
                    expected_source_date_count=int(expected_source_date_count or -1),
                )
                seed_mode = "accepted_completed_interval_suffix_seed"
            else:
                suffix = None
                seed_mode = "accepted_completed_interval_result"
        elif len(source_dates) == 60:
            seed_mode = "accepted_evaluation_manifest"
        else:
            raise ValueError(
                "prior interval seed evaluation identity mismatch"
            )
    else:
        source, source_dates, retry_provenance = _validated_retry_source(
            prior_failed_panel_run_root=Path(
                prior_failed_panel_run_root
            ),
            contract=contract,
        )
        seed_mode = "verified_failed_panel_complete_days"
    for candidate in (primary_source, source):
        if (
            candidate == target
            or candidate in target.parents
            or target in candidate.parents
        ):
            raise ValueError("seed source and target roots overlap")
    target_panel = target / "panel_win0930_0933"
    target_labels = target / "intraday_labels" / LABEL_FAMILY_ID
    if target_panel.exists() or target_labels.exists():
        raise FileExistsError("interval seed target already exists")
    (target_panel / "shards").mkdir(parents=True)
    (target_panel / "l2_availability").mkdir(parents=True)
    (target_labels / "shards").mkdir(parents=True)
    artifacts: list[dict[str, object]] = []
    for day in source_dates:
        source_availability, source_availability_manifest = (
            availability_paths(source, day)
        )
        target_availability, target_availability_manifest = (
            availability_paths(target, day)
        )
        target_availability.parent.mkdir()
        declarations = {
            "panel": (
                source / "panel_win0930_0933" / "shards" / f"date={day}.parquet",
                target_panel / "shards" / f"date={day}.parquet",
            ),
            "panel_telemetry": (
                source
                / "panel_win0930_0933"
                / "shards"
                / f"date={day}.telemetry.json",
                target_panel / "shards" / f"date={day}.telemetry.json",
            ),
            "availability": (
                source_availability,
                target_availability,
            ),
            "availability_manifest": (
                source_availability_manifest,
                target_availability_manifest,
            ),
            "label": (
                source
                / "intraday_labels"
                / LABEL_FAMILY_ID
                / "shards"
                / f"date={day}.parquet",
                target_labels / "shards" / f"date={day}.parquet",
            ),
            "label_manifest": (
                source
                / "intraday_labels"
                / LABEL_FAMILY_ID
                / "shards"
                / f"date={day}.manifest.json",
                target_labels / "shards" / f"date={day}.manifest.json",
            ),
        }
        telemetry = _load(declarations["panel_telemetry"][0])
        label_manifest = _load(declarations["label_manifest"][0])
        availability_manifest = _load(
            declarations["availability_manifest"][0]
        )
        if (
            telemetry.get("status") != "success"
            or telemetry.get("date") != day
            or telemetry.get("panel_parquet_sha256")
            != _sha256(declarations["panel"][0])
            or label_manifest.get("status") != "success"
            or label_manifest.get("parquet_sha256")
            != _sha256(declarations["label"][0])
            or availability_manifest.get("status") != "success"
            or availability_manifest.get("parquet_sha256")
            != _sha256(declarations["availability"][0])
        ):
            raise ValueError(f"prior seed artifact is invalid: {day}")
        entry: dict[str, object] = {"date": day, "files": {}}
        for name, (source_path, target_path) in declarations.items():
            if not source_path.is_file() or target_path.exists():
                raise FileNotFoundError(source_path)
            target_path.symlink_to(source_path)
            entry["files"][name] = {
                "source_path": str(source_path),
                "source_sha256": _sha256(source_path),
                "source_bytes": source_path.stat().st_size,
                "source_mtime_ns": source_path.stat().st_mtime_ns,
                "target_path": str(target_path),
                "target_is_symlink": True,
            }
        artifacts.append(entry)
    payload: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "business_revision": business_revision,
        "source_output_root": str(source),
        "primary_source_output_root": str(primary_source),
        "target_output_root": str(target),
        "interval_contract": {
            "path": str(Path(interval_contract).expanduser().resolve()),
            "sha256": contract["sha256"],
        },
        "reused_date_count": len(source_dates),
        "reused_dates": list(source_dates),
        "seed_mode": seed_mode,
        "publication_mode": "absolute_symlink_no_clobber",
        "source_artifacts_immutable": True,
        "artifacts": artifacts,
    }
    if source_evaluation is not None:
        payload["source_evaluation_manifest"] = {
            "path": str(source_evaluation),
            "sha256": _sha256(source_evaluation),
        }
    if retry_provenance is not None:
        payload["prior_failed_panel_retry"] = retry_provenance
    if completed_source_provenance is not None:
        payload["completed_interval_source"] = completed_source_provenance
    if source_seed_start is not None and suffix is not None:
        payload.update(suffix)
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-output-root", type=Path, required=True)
    parser.add_argument("--target-output-root", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--interval-contract", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--prior-failed-panel-run-root", type=Path)
    parser.add_argument("--source-continuation-root", type=Path)
    parser.add_argument("--source-seed-start")
    parser.add_argument("--source-seed-end")
    parser.add_argument("--expected-source-date-count", type=int)
    parser.add_argument("--expected-source-final-sha256")
    parser.add_argument("--expected-source-contract-sha256")
    parser.add_argument("--expected-source-panel-sha256")
    parser.add_argument("--expected-source-evaluation-sha256")
    parser.add_argument("--expected-source-formal-sha256")
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = import_seed(
        source_output_root=args.source_output_root,
        target_output_root=args.target_output_root,
        study_config=args.study_config,
        interval_contract=args.interval_contract,
        business_revision=args.business_revision,
        prior_failed_panel_run_root=args.prior_failed_panel_run_root,
        source_continuation_root=args.source_continuation_root,
        source_seed_start=args.source_seed_start,
        source_seed_end=args.source_seed_end,
        expected_source_date_count=args.expected_source_date_count,
        expected_source_final_sha256=args.expected_source_final_sha256,
        expected_source_contract_sha256=args.expected_source_contract_sha256,
        expected_source_panel_sha256=args.expected_source_panel_sha256,
        expected_source_evaluation_sha256=(
            args.expected_source_evaluation_sha256
        ),
        expected_source_formal_sha256=args.expected_source_formal_sha256,
    )
    target = args.json_output.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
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
