#!/usr/bin/env python3
"""Verify and import an immutable formal L1 reference-cache seed."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

import pyarrow.parquet as pq


SCHEMA_VERSION = "intraday-reference-seed-import-v1"
PROVIDER = "DorisL1"
RAW_DATASETS = ("trading_calendar", "instruments", "daily_price", "st_status")
ADJUSTED_DATASETS = ("daily_price_adjusted",)
EXPECTED_SCHEMA_VERSIONS = {
    **{name: "l1-v1" for name in RAW_DATASETS},
    "daily_price_adjusted": "attention-price-v1",
}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load(path: Path) -> dict[str, object]:
    if not path.is_file():
        raise FileNotFoundError(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _roots_overlap(left: Path, right: Path) -> bool:
    left = left.resolve()
    right = right.resolve()
    return left == right or left in right.parents or right in left.parents


def _latest_manifest_records(path: Path) -> list[dict[str, object]]:
    if not path.is_file():
        raise FileNotFoundError(path)
    latest: dict[tuple[str, str], dict[str, object]] = {}
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            if not isinstance(record, dict):
                raise TypeError("record is not an object")
            key = (str(record["dataset"]), str(record["batch_key"]))
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid reference manifest line {path}:{line_number}") from exc
        latest[key] = record
    if not latest:
        raise ValueError(f"reference manifest is empty: {path}")
    return [latest[key] for key in sorted(latest)]


def _artifact(path: Path) -> dict[str, object]:
    return {
        "path": str(path),
        "sha256": _sha256(path),
        "bytes": path.stat().st_size,
    }


def _validate_stage_chain(
    *, source: Path, continuation: Path, final: Mapping[str, object], formal: Mapping[str, object]
) -> tuple[Path, dict[str, object], dict[str, object]]:
    observability = formal.get("execution_observability")
    declared_stage_path = (
        Path(str(observability.get("path", ""))).expanduser().resolve()
        if isinstance(observability, Mapping) and observability.get("path")
        else continuation / "INTERVAL_STAGE_EVIDENCE.json"
    )
    if not _inside(declared_stage_path, continuation):
        raise ValueError("source stage evidence escapes source continuation root")
    stage = _load(declared_stage_path)
    if (
        stage.get("schema_version") != "formal-intraday-interval-stage-evidence-v1"
        or stage.get("status") != "complete"
        or stage.get("business_revision") != final.get("business_revision")
        or Path(str(stage.get("output_root", ""))).resolve() != source
        or Path(str(stage.get("continuation_root", ""))).resolve() != continuation
        or (
            isinstance(observability, Mapping)
            and observability.get("sha256") != _sha256(declared_stage_path)
        )
    ):
        raise ValueError("source stage evidence identity mismatch")
    stages = stage.get("stages")
    l1 = stages.get("l1_reference") if isinstance(stages, Mapping) else None
    if not isinstance(l1, Mapping):
        raise ValueError("source L1 stage evidence is missing")
    output_declaration = l1.get("output_manifest")
    if not isinstance(output_declaration, Mapping):
        raise ValueError("source L1 validation declaration is missing")
    validation_path = Path(str(output_declaration.get("path", ""))).resolve()
    if (
        not _inside(validation_path, continuation)
        or not validation_path.is_file()
        or output_declaration.get("sha256") != _sha256(validation_path)
        or output_declaration.get("bytes") != validation_path.stat().st_size
    ):
        raise ValueError("source L1 validation evidence changed")
    pointer = Path(str(l1.get("guard_pointer", ""))).resolve()
    manifest = Path(str(l1.get("guard_manifest", ""))).resolve()
    if (
        not _inside(pointer, continuation)
        or not pointer.is_file()
        or l1.get("guard_pointer_sha256") != _sha256(pointer)
        or Path(pointer.read_text(encoding="utf-8").strip()).resolve() != manifest
        or not manifest.is_file()
        or l1.get("guard_manifest_sha256") != _sha256(manifest)
    ):
        raise ValueError("source L1 guard evidence changed")
    guard = _load(manifest)
    argv = guard.get("argv")
    if (
        not isinstance(argv, list)
        or "scripts/run_l1_fetch.py" not in [str(value) for value in argv]
        or guard.get("exit_code") != 0
        or guard.get("termination_reason") is not None
        or guard.get("guard_error") not in (None, "")
        or guard.get("watchdog", {}).get("triggered") is not False
    ):
        raise ValueError("source L1 guard did not complete naturally")
    return validation_path, stage, guard


def verify_reference_seed(
    *,
    source_output_root: str | Path,
    source_continuation_root: str | Path,
    target_output_root: str | Path,
    expected_source_final_sha256: str,
    expected_source_formal_sha256: str,
    requested_start: str,
    requested_end: str,
) -> dict[str, object]:
    """Fail closed before creating any target directories or links."""

    source = Path(source_output_root).expanduser().resolve()
    continuation = Path(source_continuation_root).expanduser().resolve()
    target = Path(target_output_root).expanduser().resolve()
    for value, name in (
        (expected_source_final_sha256, "source final"),
        (expected_source_formal_sha256, "source formal"),
    ):
        if not SHA256_RE.fullmatch(value):
            raise ValueError(f"{name} SHA-256 is invalid")
    try:
        start = date.fromisoformat(requested_start)
        end = date.fromisoformat(requested_end)
    except ValueError as exc:
        raise ValueError("reference seed dates are invalid") from exc
    if start > end:
        raise ValueError("reference seed date range is inverted")
    if not source.is_dir() or not continuation.is_dir():
        raise FileNotFoundError("source output or continuation root is missing")
    if _roots_overlap(source, target) or _roots_overlap(continuation, target):
        raise ValueError("reference seed source and target roots overlap")
    target_links = (
        target / "anchors" / "raw" / "reference",
        target / "attention" / "prices" / "adjusted_daily",
        target / "attention" / "prices" / "adjusted_price_manifest.jsonl",
    )
    if any(path.exists() or path.is_symlink() for path in target_links):
        raise FileExistsError("reference seed target already exists")

    final_path = continuation / "INTRADAY_INTERVAL_RESUME_RESULT.json"
    formal_path = source / "FORMAL_STUDY_RESULT.json"
    if _sha256(final_path) != expected_source_final_sha256:
        raise ValueError("source final SHA-256 mismatch")
    if _sha256(formal_path) != expected_source_formal_sha256:
        raise ValueError("source formal SHA-256 mismatch")
    final = _load(final_path)
    formal = _load(formal_path)
    if (
        final.get("status") != "complete"
        or final.get("business_revision") != "a429f9f99b2e5a1475ea39d9529f64003461b423"
        or Path(str(final.get("output_root", ""))).resolve() != source
        or Path(str(final.get("continuation_root", ""))).resolve() != continuation
        or formal.get("status") != "complete"
        or formal.get("business_revision") != final.get("business_revision")
        or final.get("formal_result", {}).get("path") != str(formal_path)
        or final.get("formal_result", {}).get("sha256") != expected_source_formal_sha256
    ):
        raise ValueError("completed source identity mismatch")
    validation_path, stage, guard = _validate_stage_chain(
        source=source, continuation=continuation, final=final, formal=formal
    )
    validation = _load(validation_path)
    datasets = validation.get("datasets")
    if (
        validation.get("passed") is not True
        or validation.get("generation_count") != 1
        or validation.get("providers") != [PROVIDER]
        or validation.get("issues") != []
        or Path(str(validation.get("output_root", ""))).resolve() != source
        or not isinstance(datasets, Mapping)
    ):
        raise ValueError("source reference validation identity mismatch")
    for dataset in ("trading_calendar", "daily_price", "st_status", "daily_price_adjusted"):
        summary = datasets.get(dataset)
        if (
            not isinstance(summary, Mapping)
            or str(summary.get("date_min", "")) > requested_start
            or str(summary.get("date_max", "")) < requested_end
            or int(summary.get("rows", 0)) <= 0
        ):
            raise ValueError(f"source reference coverage mismatch: {dataset}")

    reference_root = source / "anchors" / "raw" / "reference"
    adjusted_root = source / "attention" / "prices" / "adjusted_daily"
    raw_manifest = reference_root / "batch_manifest.jsonl"
    adjusted_manifest = source / "attention" / "prices" / "adjusted_price_manifest.jsonl"
    if (
        Path(str(validation.get("reference_root", ""))).resolve() != reference_root
        or Path(str(validation.get("adjusted_root", ""))).resolve() != adjusted_root
        or Path(str(validation.get("raw_manifest", ""))).resolve() != raw_manifest
        or Path(str(validation.get("adjusted_manifest", ""))).resolve() != adjusted_manifest
    ):
        raise ValueError("source reference validation paths mismatch")
    records: list[dict[str, object]] = []
    observed_datasets: dict[str, int] = {}
    for manifest_path, allowed, expected_root in (
        (raw_manifest, set(RAW_DATASETS), reference_root),
        (adjusted_manifest, set(ADJUSTED_DATASETS), adjusted_root),
    ):
        for record in _latest_manifest_records(manifest_path):
            dataset = str(record.get("dataset", ""))
            shard = Path(str(record.get("path", ""))).expanduser()
            if not shard.is_absolute():
                shard = expected_root / shard
            shard = shard.resolve()
            if dataset not in allowed or not _inside(shard, expected_root):
                raise ValueError(f"reference shard escapes source root: {dataset}: {shard}")
            if not shard.is_file():
                raise FileNotFoundError(f"reference shard missing: {shard}")
            if (
                record.get("status") == "failed"
                or record.get("provider") != PROVIDER
                or record.get("schema_version") != EXPECTED_SCHEMA_VERSIONS[dataset]
                or int(record.get("duplicate_primary_keys", 0)) != 0
                or int(record.get("abnormal_values", 0)) != 0
                or record.get("content_sha256") != _sha256(shard)
                or int(record.get("rows", -1)) != pq.ParquetFile(shard).metadata.num_rows
            ):
                raise ValueError(f"reference manifest shard mismatch: {dataset}: {shard}")
            observed_datasets[dataset] = observed_datasets.get(dataset, 0) + 1
            relative = shard.relative_to(expected_root.resolve())
            target_shard_root = (
                target / "anchors" / "raw" / "reference"
                if dataset in RAW_DATASETS
                else target / "attention" / "prices" / "adjusted_daily"
            )
            records.append(
                {
                    "dataset": dataset,
                    "batch_key": str(record.get("batch_key", "")),
                    "source": str(shard),
                    "target": str((target_shard_root / relative).absolute()),
                    "sha256": _sha256(shard),
                    "bytes": shard.stat().st_size,
                    "rows": pq.ParquetFile(shard).metadata.num_rows,
                }
            )
    missing_datasets = set(EXPECTED_SCHEMA_VERSIONS).difference(observed_datasets)
    if missing_datasets:
        raise ValueError(f"reference manifest datasets missing: {sorted(missing_datasets)}")
    if validation.get("formal_batches") != len(records):
        raise ValueError("source reference manifest batch count mismatch")
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "verified",
        "source_output_root": str(source),
        "source_continuation_root": str(continuation),
        "target_output_root": str(target),
        "providers": [PROVIDER],
        "generation_count": 1,
        "generation": validation.get("generation"),
        "coverage": {"requested_start": requested_start, "requested_end": requested_end},
        "source": {
            "final": _artifact(final_path),
            "formal": _artifact(formal_path),
            "stage_evidence": _artifact(Path(str(stage.get("continuation_root"))) / "INTERVAL_STAGE_EVIDENCE.json")
            if (Path(str(stage.get("continuation_root"))) / "INTERVAL_STAGE_EVIDENCE.json").is_file()
            else {"path": "", "sha256": "", "bytes": 0},
            "l1_validation": _artifact(validation_path),
            "l1_guard": {
                "git_revision": guard.get("git_revision"),
                "argv": guard.get("argv"),
            },
            "raw_manifest": _artifact(raw_manifest),
            "adjusted_manifest": _artifact(adjusted_manifest),
        },
        "records": records,
        "arguments": {
            "source_output_root": str(source),
            "source_continuation_root": str(continuation),
            "target_output_root": str(target),
            "expected_source_final_sha256": expected_source_final_sha256,
            "expected_source_formal_sha256": expected_source_formal_sha256,
            "requested_start": requested_start,
            "requested_end": requested_end,
        },
    }


def _absolute_link(target: Path, source: Path, *, directory: bool) -> dict[str, object]:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    target.symlink_to(source.resolve(), target_is_directory=directory)
    if not target.is_symlink() or target.resolve() != source.resolve():
        raise RuntimeError(f"reference seed link mismatch: {target}")
    return {
        "source": str(source.resolve()),
        "target": str(target.absolute()),
        "target_is_absolute_symlink": True,
        "kind": "directory" if directory else "file",
    }


def import_reference_seed(**arguments: Any) -> dict[str, object]:
    verified = verify_reference_seed(**arguments)
    source = Path(str(verified["source_output_root"]))
    target = Path(str(verified["target_output_root"]))
    links = [
        _absolute_link(
            target / "anchors" / "raw" / "reference",
            source / "anchors" / "raw" / "reference",
            directory=True,
        ),
        _absolute_link(
            target / "attention" / "prices" / "adjusted_daily",
            source / "attention" / "prices" / "adjusted_daily",
            directory=True,
        ),
        _absolute_link(
            target / "attention" / "prices" / "adjusted_price_manifest.jsonl",
            source / "attention" / "prices" / "adjusted_price_manifest.jsonl",
            directory=False,
        ),
    ]
    return {
        **{key: value for key, value in verified.items() if key not in {"arguments", "records"}},
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "publication_mode": "absolute_symlink_no_clobber",
        "source_generation": verified["generation"],
        "links": links,
        "artifacts": verified["records"],
    }


def _write(payload: Mapping[str, object], path: Path) -> None:
    target = path.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(target)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-output-root", type=Path, required=True)
    parser.add_argument("--source-continuation-root", type=Path, required=True)
    parser.add_argument("--target-output-root", type=Path, required=True)
    parser.add_argument("--expected-source-final-sha256", required=True)
    parser.add_argument("--expected-source-formal-sha256", required=True)
    parser.add_argument("--requested-start", required=True)
    parser.add_argument("--requested-end", required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    parser.add_argument("--verify-only", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    arguments = {
        "source_output_root": args.source_output_root,
        "source_continuation_root": args.source_continuation_root,
        "target_output_root": args.target_output_root,
        "expected_source_final_sha256": args.expected_source_final_sha256,
        "expected_source_formal_sha256": args.expected_source_formal_sha256,
        "requested_start": args.requested_start,
        "requested_end": args.requested_end,
    }
    payload = (
        verify_reference_seed(**arguments)
        if args.verify_only
        else import_reference_seed(**arguments)
    )
    _write(payload, args.json_output)
    print(json.dumps({"path": str(args.json_output.resolve()), "status": payload["status"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
