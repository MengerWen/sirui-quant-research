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
import shutil
import sys
from typing import Any, Mapping, Sequence
import uuid

import pandas as pd
import pyarrow.parquet as pq


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = Path(__file__).resolve().parent
SRC = REPO_ROOT / "因子" / "algobench" / "src"
for value in (SCRIPTS_ROOT, SRC):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from algobench.formal_study import load_formal_study  # noqa: E402
from algobench.intraday_label_pipeline import (  # noqa: E402
    intraday_label_code_revision,
)
from intraday_interval_contract import load_interval_contract  # noqa: E402


SCHEMA_VERSION = "intraday-interval-panel-seed-import-v2"
EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"
LABEL_FAMILY_ID = "intraday_vwap_0944_0945_from_0933_v1"
RECOVERY_MISSING_DATE = "2025-11-26"
RECOVERY_DATE_COUNT = 232
PREFIX_DATE_COUNT = 233
SOURCE_DATE_COUNT = 131
UNIFIED_DATE_COUNT = 364
PRECALIBRATION_SOURCE_DATE_COUNT = 48
POSTCALIBRATION_SOURCE_DATE_COUNT = 83
PRECALIBRATION_ENGINE_CONFIG_HASH = (
    "f6c3cfdc0100a3fc4dc2b19957895b788a5b6f7832ee1237000ae0cdba66972a"
)
POSTCALIBRATION_ENGINE_CONFIG_HASH = (
    "0fb27b4681d182b004c23277676eb25bef1afe7af1cff642597b43d2aba180b6"
)
RECOVERY_RUN_ID = (
    "open3m_fixed_history_20250102_20260731_"
    "20260803T093900Z_a429f9f9_405cfc8c"
)
RECOVERY_SOURCE_EXECUTION_REVISION = (
    "405cfc8c08a96b544e43badf3b5aec1ea1237bf3"
)
BUSINESS_COMPATIBILITY_BLOB = "dac19d66cc85096d40682261b6ccb23b8db99099"
EXECUTION_COMPATIBILITY_BLOB = "31a46d2c182af788207d0f7595e9a4d17d905756"
BUSINESS_LABEL_CODE_REVISION = (
    "d7ed4783220da03bee66ff8ad3ac8671e4924c3c544481331c7ee0cfaaf22ee0"
)
EXECUTION_LABEL_CODE_REVISION = (
    "4596ed4304b49ec1888de4bdc1072ec9b00a2c47f5a957af1a8f9911eff5cbd7"
)
LABEL_RESUME_COMPATIBILITY_SCHEMA_VERSION = (
    "intraday-label-resume-compatibility-v1"
)
EXPECTED_FAILURE = {
    "date": RECOVERY_MISSING_DATE,
    "code": "000909",
    "consumer": "intraday_label_intraday_vwap_0944_0945_from_0933_v1",
    "exception_type": "AttributeError",
    "exception_message": "Can only use .dt accessor with datetimelike values",
}
PANEL_FINGERPRINT_FIELDS = (
    "date", "phase", "expected_codes_hash", "universe_version",
    "universe_fingerprint", "engine_config_hash",
    "pair_candidate_schema_version", "candidate_gate_config_hash",
    "frozen_gate_bundle_hash", "pair_candidate_window_seconds",
    "pair_candidate_window_events", "quantity_gate_fraction",
    "limit_price_gate_ticks", "response_lookback_seconds",
    "event_replay_mode", "response_execution_mode", "train_artifact_mode",
    "train_artifact_schema", "train_artifact_approval_status",
    "train_artifact_config_hash", "pair_scoring_mode",
    "l2_data_time_upper_bound", "l2_table_parallelism",
    "derived_bucket_count", "pair_sink_contract", "registry_hash",
    "rendered_catalog_hash", "factor_window_id", "factor_window_token",
    "factor_window_spec_hash", "scorer_registry_hash",
    "historical_baseline_kinds", "formal_columns_hash",
)
LABEL_FINGERPRINT_FIELDS = (
    "date", "label_family_id", "factor_window_id", "schema_version",
    "label_spec_hash", "code_revision", "expected_codes_hash",
    "expected_code_count", "query_data_time_upper_bound",
)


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


def validate_fixed_history_engine_config_hash(
    *,
    day: str,
    observed_hash: object,
    contract: Mapping[str, object],
) -> dict[str, str]:
    """Bind each fixed-history day to its exact frozen-replay engine hash."""
    calibration = contract.get("calibration_exclusion")
    if (
        not isinstance(calibration, Mapping)
        or calibration.get("start") != "2026-03-23"
        or calibration.get("end") != "2026-03-27"
        or contract.get("frozen_baseline_replay_through_date")
        != calibration.get("end")
    ):
        raise ValueError("fixed-history calibration replay contract mismatch")
    if day < str(calibration["start"]):
        segment = "precalibration_frozen_replay"
        replay_through = str(calibration["end"])
        expected_hash = PRECALIBRATION_ENGINE_CONFIG_HASH
    elif day > str(calibration["end"]):
        segment = "postcalibration_no_replay"
        replay_through = ""
        expected_hash = POSTCALIBRATION_ENGINE_CONFIG_HASH
    else:
        raise ValueError(f"calibration date is forbidden in fixed history: {day}")
    if observed_hash != expected_hash:
        raise ValueError(
            f"fixed-history engine config hash mismatch: {day}: "
            f"expected {expected_hash}, observed {observed_hash}"
        )
    return {
        "segment": segment,
        "frozen_calibration_replay_through_date": replay_through,
        "engine_config_hash": expected_hash,
    }


def _semantic_compatibility(
    compatibility: Mapping[str, object],
) -> dict[str, object]:
    payload = dict(compatibility)
    payload.pop("engine_config_hash", None)
    return payload


def _engine_segment_evidence(
    entries: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    segments: dict[str, list[str]] = {
        "precalibration_frozen_replay": [],
        "postcalibration_no_replay": [],
    }
    for entry in entries:
        segments[str(entry["engine_segment"])].append(str(entry["date"]))
    return {
        "schema_version": "fixed-history-engine-config-contract-v1",
        "calibration_exclusion": {
            "start": "2026-03-23",
            "end": "2026-03-27",
        },
        "segments": {
            name: {
                "engine_config_hash": (
                    PRECALIBRATION_ENGINE_CONFIG_HASH
                    if name == "precalibration_frozen_replay"
                    else POSTCALIBRATION_ENGINE_CONFIG_HASH
                ),
                "frozen_calibration_replay_through_date": (
                    "2026-03-27"
                    if name == "precalibration_frozen_replay"
                    else ""
                ),
                "date_count": len(dates),
                "dates": dates,
                "dates_sha256": _date_set_sha256(dates),
            }
            for name, dates in segments.items()
        },
    }


def _apply_suffix_provenance(
    payload: dict[str, object],
    *,
    suffix: Mapping[str, object],
    recovery_dates: Sequence[str],
) -> None:
    payload.update(suffix)
    if recovery_dates:
        source_count = int(payload["source_seed_date_count"])
        recovery_count = int(payload["recovery_seed_date_count"])
        payload["source_suffix_reused_date_count"] = int(
            suffix["reused_date_count"]
        )
        payload["reused_date_count"] = source_count + recovery_count


def validate_panel_resume_summary(
    *,
    summary: str,
    prefix_dates: Sequence[str],
    source_dates: Sequence[str],
    recovery_dates: Sequence[str] = (),
    newly_processed_dates: Sequence[str] | None = None,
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
    recovery = tuple(str(value) for value in recovery_dates)
    processed_values = tuple(str(value) for value in processed_dates)
    skipped_values = tuple(str(value) for value in skipped_dates)
    expected_new = (
        tuple(str(value) for value in newly_processed_dates)
        if newly_processed_dates is not None
        else prefix
    )
    if processed_values != expected_new:
        raise ValueError("panel processed dates do not equal the recovery contract")
    expected_skipped = tuple(sorted((*recovery, *source)))
    if skipped_values != expected_skipped:
        raise ValueError("panel skipped dates do not equal the seeded recovery contract")
    if (
        total != len(prefix) + len(source)
        or segments != 2
        or processed != len(expected_new)
        or skipped != len(expected_skipped)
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
        "source_seed_date_count": len(source),
        "recovery_seed_date_count": len(recovery),
        "newly_processed_prefix_date_count": len(expected_new),
        "prefix_total_date_count": len(prefix),
        "unified_total_date_count": total,
    }


def validate_published_recovery_resume(
    *,
    target_output_root: str | Path,
    prefix_dates: Sequence[str],
    source_dates: Sequence[str],
    recovery_dates: Sequence[str],
    newly_processed_dates: Sequence[str],
) -> dict[str, tuple[str, ...]]:
    target = Path(target_output_root).expanduser().resolve()
    prefix = tuple(map(str, prefix_dates))
    source = tuple(map(str, source_dates))
    recovery = tuple(map(str, recovery_dates))
    newly = tuple(map(str, newly_processed_dates))
    if (
        len(prefix) != PREFIX_DATE_COUNT
        or len(source) != SOURCE_DATE_COUNT
        or len(recovery) != RECOVERY_DATE_COUNT
        or newly != (RECOVERY_MISSING_DATE,)
        or set(recovery).union(newly) != set(prefix)
        or set(recovery).intersection(newly)
    ):
        raise ValueError("published recovery date contract mismatch")
    seeded = tuple(sorted((*recovery, *source)))
    for day in seeded:
        paths = _day_paths(target, day)
        if any(not path.is_symlink() for path in paths.values()):
            raise ValueError(f"seeded date was recomputed or is incomplete: {day}")
    for day in newly:
        paths = _day_paths(target, day)
        if any(not path.is_file() or path.is_symlink() for path in paths.values()):
            raise ValueError(f"new recovery date is not fully materialized: {day}")
    return {"processed_dates": newly, "skipped_dates": seeded}


def _git_blob_sha1(path: Path) -> str:
    payload = path.read_bytes()
    digest = hashlib.sha1()
    digest.update(f"blob {len(payload)}\0".encode("ascii"))
    digest.update(payload)
    return digest.hexdigest()


def _build_label_resume_compatibility_contract(
    *,
    target_execution_revision: str,
    source_dates: Sequence[str],
    recovery_dates: Sequence[str],
    compatibility: Mapping[str, object],
) -> dict[str, object]:
    source = tuple(map(str, source_dates))
    recovery = tuple(map(str, recovery_dates))
    compatible = tuple(sorted((*source, *recovery)))
    target_code_revision = intraday_label_code_revision()
    implementation_path = SRC / "algobench" / "intraday_labels.py"
    if (
        len(source) != SOURCE_DATE_COUNT
        or len(recovery) != RECOVERY_DATE_COUNT
        or len(compatible) != SOURCE_DATE_COUNT + RECOVERY_DATE_COUNT
        or len(set(compatible)) != len(compatible)
        or compatibility.get("label_code_revision")
        != BUSINESS_LABEL_CODE_REVISION
        or target_code_revision != EXECUTION_LABEL_CODE_REVISION
        or _git_blob_sha1(implementation_path) != EXECUTION_COMPATIBILITY_BLOB
    ):
        raise ValueError("label resume compatibility identity mismatch")
    return {
        "schema_version": LABEL_RESUME_COMPATIBILITY_SCHEMA_VERSION,
        "status": "accepted",
        "acceptance_mode": "manifest_bound_immutable_seed_label_revision",
        "target_execution_revision": target_execution_revision,
        "business_blob": BUSINESS_COMPATIBILITY_BLOB,
        "execution_blob": EXECUTION_COMPATIBILITY_BLOB,
        "legacy_label_code_revision": BUSINESS_LABEL_CODE_REVISION,
        "target_label_code_revision": target_code_revision,
        "compatible_date_count": len(compatible),
        "compatible_dates": list(compatible),
        "compatible_dates_sha256": _date_set_sha256(compatible),
        "source_seed_date_count": len(source),
        "source_seed_dates": list(source),
        "recovery_seed_date_count": len(recovery),
        "recovery_seed_dates": list(recovery),
        "excluded_newly_processed_dates": [RECOVERY_MISSING_DATE],
        "allowed_fingerprint_differences": ["code_revision", "fingerprint"],
        "source_artifacts_immutable": True,
        "business_semantics_changed": False,
        "parameter_recalibration": False,
        "factor_selection": False,
    }


class SeededLabelResumeCompatibilityGuard:
    """Accept only manifest-bound legacy label fingerprints during resume."""

    def __init__(
        self,
        *,
        seed_manifest: str | Path,
        target_output_root: str | Path,
        label_module: object | None = None,
    ) -> None:
        self.seed_path = Path(seed_manifest).expanduser().resolve()
        self.seed = _load(self.seed_path)
        self.target = Path(target_output_root).expanduser().resolve()
        contract = self.seed.get("label_resume_compatibility_contract")
        artifacts = self.seed.get("artifacts")
        reused = tuple(map(str, self.seed.get("reused_dates", ())))
        source_dates = tuple(map(str, self.seed.get("source_seed_dates", ())))
        recovery_dates = tuple(
            map(str, self.seed.get("recovery_seed_dates", ()))
        )
        if (
            self.seed.get("schema_version") != SCHEMA_VERSION
            or self.seed.get("status") != "complete"
            or Path(str(self.seed.get("target_output_root", ""))).resolve()
            != self.target
            or self.seed.get("reused_date_count") != 363
            or len(reused) != 363
            or reused != tuple(sorted(set(reused)))
            or len(source_dates) != SOURCE_DATE_COUNT
            or len(recovery_dates) != RECOVERY_DATE_COUNT
            or reused != tuple(sorted((*source_dates, *recovery_dates)))
            or not isinstance(contract, Mapping)
            or contract.get("schema_version")
            != LABEL_RESUME_COMPATIBILITY_SCHEMA_VERSION
            or contract.get("status") != "accepted"
            or contract.get("compatible_dates") != list(reused)
            or contract.get("source_seed_dates") != list(source_dates)
            or contract.get("recovery_seed_dates") != list(recovery_dates)
            or contract.get("compatible_date_count") != 363
            or contract.get("compatible_dates_sha256")
            != _date_set_sha256(reused)
            or contract.get("source_seed_date_count") != SOURCE_DATE_COUNT
            or contract.get("recovery_seed_date_count") != RECOVERY_DATE_COUNT
            or contract.get("excluded_newly_processed_dates")
            != [RECOVERY_MISSING_DATE]
            or contract.get("allowed_fingerprint_differences")
            != ["code_revision", "fingerprint"]
            or contract.get("acceptance_mode")
            != "manifest_bound_immutable_seed_label_revision"
            or self.seed.get("target_execution_revision")
            != contract.get("target_execution_revision")
            or contract.get("business_blob") != BUSINESS_COMPATIBILITY_BLOB
            or contract.get("execution_blob") != EXECUTION_COMPATIBILITY_BLOB
            or contract.get("legacy_label_code_revision")
            != BUSINESS_LABEL_CODE_REVISION
            or contract.get("target_label_code_revision")
            != EXECUTION_LABEL_CODE_REVISION
            or contract.get("source_artifacts_immutable") is not True
            or contract.get("business_semantics_changed") is not False
            or contract.get("parameter_recalibration") is not False
            or contract.get("factor_selection") is not False
            or not isinstance(artifacts, list)
            or len(artifacts) != 363
        ):
            raise ValueError("seeded label resume compatibility contract mismatch")
        entries: dict[str, Mapping[str, object]] = {}
        for entry in artifacts:
            if not isinstance(entry, Mapping):
                raise ValueError("seeded label resume artifact entry is invalid")
            day = str(entry.get("date", ""))
            files = entry.get("files")
            if day in entries or day not in reused or not isinstance(files, Mapping):
                raise ValueError("seeded label resume artifact date mismatch")
            if not all(name in files for name in ("label", "label_manifest")):
                raise ValueError("seeded label resume label files are missing")
            entries[day] = entry
        if tuple(sorted(entries)) != reused:
            raise ValueError("seeded label resume artifact inventory mismatch")
        self.contract = dict(contract)
        self.entries = entries
        self.reused_dates = reused
        self.accepted_dates: set[str] = set()
        self._label_module = label_module
        self._original = None

    @staticmethod
    def _logical_path(path: str | Path) -> Path:
        return Path(os.path.abspath(Path(path).expanduser()))

    def install(self) -> None:
        if self._original is not None:
            raise RuntimeError("seeded label resume compatibility is already installed")
        if self._label_module is None:
            from algobench import intraday_label_pipeline as label_module

            self._label_module = label_module
        observed_revision = self._label_module.intraday_label_code_revision()
        if observed_revision != self.contract["target_label_code_revision"]:
            raise ValueError("runtime label code revision differs from seed contract")
        self._original = self._label_module._completed_shard_matches
        self._label_module._completed_shard_matches = self._matches

    def _validate_declaration(
        self,
        *,
        entry: Mapping[str, object],
        name: str,
        observed_path: Path,
    ) -> None:
        files = entry["files"]
        declaration = files[name]
        if not isinstance(declaration, Mapping):
            raise ValueError("seeded label resume file declaration is invalid")
        logical = self._logical_path(observed_path)
        declared = self._logical_path(str(declaration.get("target_path", "")))
        source_root = Path(str(entry.get("source_root", ""))).resolve()
        if (
            logical != declared
            or not logical.is_symlink()
            or source_root not in logical.resolve().parents
            or declaration.get("target_is_symlink") is not True
            or declaration.get("source_sha256") != declaration.get("target_sha256")
            or declaration.get("source_bytes") != declaration.get("target_bytes")
            or _sha256(logical) != declaration.get("source_sha256")
            or logical.stat().st_size != declaration.get("source_bytes")
        ):
            raise ValueError(f"seeded label resume artifact changed: {logical}")

    def _matches(
        self,
        shard: Path,
        manifest_path: Path,
        *,
        expected: Mapping[str, object],
        expected_rows: int,
        spec: object,
    ) -> bool:
        if self._original is None:
            raise RuntimeError("seeded label resume compatibility is not installed")
        day = str(expected.get("date", ""))
        entry = self.entries.get(day)
        if entry is None:
            if day != RECOVERY_MISSING_DATE:
                raise ValueError(f"unseeded label resume date is forbidden: {day}")
            return self._original(
                shard,
                manifest_path,
                expected=expected,
                expected_rows=expected_rows,
                spec=spec,
            )
        self._validate_declaration(
            entry=entry, name="label", observed_path=shard
        )
        self._validate_declaration(
            entry=entry, name="label_manifest", observed_path=manifest_path
        )
        legacy_manifest = _load(manifest_path)
        legacy_revision = str(self.contract["legacy_label_code_revision"])
        legacy_payload = {
            key: (
                legacy_revision
                if key == "code_revision"
                else expected.get(key)
            )
            for key in LABEL_FINGERPRINT_FIELDS
        }
        legacy_fingerprint = _canonical_sha256(legacy_payload)
        for key in LABEL_FINGERPRINT_FIELDS:
            if legacy_manifest.get(key) != legacy_payload[key]:
                raise ValueError(
                    f"seeded label resume differs beyond code revision: {day}: {key}"
                )
        if (
            expected.get("code_revision")
            != self.contract["target_label_code_revision"]
            or legacy_manifest.get("fingerprint") != legacy_fingerprint
            or legacy_manifest.get("output_rows") != expected_rows
        ):
            raise ValueError(f"seeded label resume fingerprint mismatch: {day}")
        legacy_expected = dict(expected)
        legacy_expected.update(
            {
                "code_revision": legacy_revision,
                "fingerprint": legacy_fingerprint,
            }
        )
        if not self._original(
            shard,
            manifest_path,
            expected=legacy_expected,
            expected_rows=expected_rows,
            spec=spec,
        ):
            raise ValueError(f"seeded legacy label no longer matches: {day}")
        self.accepted_dates.add(day)
        return True

    def finalize(self, audit_path: str | Path) -> dict[str, object]:
        if tuple(sorted(self.accepted_dates)) != self.reused_dates:
            missing = sorted(set(self.reused_dates).difference(self.accepted_dates))
            extra = sorted(self.accepted_dates.difference(self.reused_dates))
            raise ValueError(
                "seeded label resume acceptance set mismatch: "
                f"missing={missing[:5]} extra={extra[:5]}"
            )
        target = Path(audit_path).expanduser().resolve()
        payload = {
            **self.contract,
            "status": "complete",
            "seed_manifest": {
                "path": str(self.seed_path),
                "sha256": _sha256(self.seed_path),
            },
            "target_output_root": str(self.target),
            "accepted_date_count": len(self.accepted_dates),
            "accepted_dates": list(self.reused_dates),
            "accepted_dates_sha256": _date_set_sha256(self.reused_dates),
            "newly_processed_dates": [RECOVERY_MISSING_DATE],
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, target)
        if self._label_module is not None and self._original is not None:
            self._label_module._completed_shard_matches = self._original
        print(
            "panel-seed-label-resume-compatible "
            f"accepted={len(self.accepted_dates)} source={SOURCE_DATE_COUNT} "
            f"recovery={RECOVERY_DATE_COUNT} newly=1",
            flush=True,
        )
        return payload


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


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _codes_hash(values: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(values).encode("utf-8")).hexdigest()


def _date_set_sha256(values: Sequence[str]) -> str:
    return _canonical_sha256(sorted(map(str, values)))


def _day_paths(root: Path, day: str) -> dict[str, Path]:
    availability, availability_manifest = availability_paths(root, day)
    panel = root / "panel_win0930_0933" / "shards"
    labels = root / "intraday_labels" / LABEL_FAMILY_ID / "shards"
    return {
        "panel": panel / f"date={day}.parquet",
        "panel_telemetry": panel / f"date={day}.telemetry.json",
        "availability": availability,
        "availability_manifest": availability_manifest,
        "label": labels / f"date={day}.parquet",
        "label_manifest": labels / f"date={day}.manifest.json",
    }


def _target_day_paths(root: Path, day: str) -> dict[str, Path]:
    return _day_paths(root, day)


def _validate_root_policy(
    *,
    recovery_run_root: Path,
    target_output_root: Path,
    require_durable_source: bool,
) -> None:
    source = recovery_run_root.expanduser().resolve()
    target = target_output_root.expanduser().resolve()
    if source == target or source in target.parents or target in source.parents:
        raise ValueError("recovery source and target roots overlap")
    lowered = source.as_posix().lower()
    if any(value in lowered for value in ("/tmp/", "/scratch/", "hot-scratch")):
        raise ValueError("hot scratch is forbidden as a recovery source")
    if require_durable_source and not lowered.startswith(
        "/home/wenjie/hdd-store/outputs/"
    ):
        raise ValueError("recovery source is not under the durable output root")


def _validate_failure_ledger(path: Path) -> tuple[dict[str, object], str]:
    digest = hashlib.sha256()
    records: list[dict[str, object]] = []
    with path.open("rb") as handle:
        for raw in handle:
            digest.update(raw)
            if raw.strip():
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError("failure ledger record is not an object")
                records.append(value)
    if len(records) != 1 or any(
        records[0].get(key) != value for key, value in EXPECTED_FAILURE.items()
    ):
        raise ValueError("failure ledger is not the single approved failure")
    return records[0], digest.hexdigest()


def _validate_scheduler_ledger(
    path: Path,
    *,
    prefix_dates: Sequence[str],
    recovery_dates: Sequence[str],
) -> dict[str, object]:
    expected_prefix = tuple(map(str, prefix_dates))
    expected_recovery = tuple(map(str, recovery_dates))
    digest = hashlib.sha256()
    date_status: dict[str, str] = {}
    failed_tasks: list[dict[str, object]] = []
    record_counts: dict[str, int] = {}
    with path.open("rb") as handle:
        for raw in handle:
            digest.update(raw)
            record = json.loads(raw)
            kind = str(record.get("record_type", "other"))
            record_counts[kind] = record_counts.get(kind, 0) + 1
            if kind == "date":
                day = str(record.get("date"))
                if day in date_status:
                    raise ValueError(f"duplicate scheduler date record: {day}")
                date_status[day] = str(record.get("status"))
            elif kind == "task" and record.get("status") in {
                "failed", "dependency_failed", "skipped_dependency_failed"
            }:
                failed_tasks.append(
                    {
                        key: record.get(key)
                        for key in ("date", "code", "consumer", "status")
                    }
                )
    if tuple(sorted(date_status)) != expected_prefix:
        raise ValueError("scheduler date set does not equal the 233-day prefix")
    if any(date_status.get(day) != "done" for day in expected_recovery):
        raise ValueError("a recovery date is not done in the scheduler ledger")
    if {
        day for day, status in date_status.items() if status != "done"
    } != {RECOVERY_MISSING_DATE}:
        raise ValueError("scheduler failed-date set is not exactly 2025-11-26")
    if failed_tasks != [
        {
            "date": RECOVERY_MISSING_DATE,
            "code": "000909",
            "consumer": f"intraday_label_{LABEL_FAMILY_ID}",
            "status": "failed",
        }
    ]:
        raise ValueError("scheduler task failures do not match the approved event")
    return {
        "path": str(path),
        "sha256": digest.hexdigest(),
        "bytes": path.stat().st_size,
        "record_counts": record_counts,
        "date_status_counts": {
            "done": sum(value == "done" for value in date_status.values()),
            "failed": sum(value == "failed" for value in date_status.values()),
        },
        "failed_tasks": failed_tasks,
    }


def _artifact_dates(root: Path) -> set[str]:
    dates: set[str] = set()
    patterns = (
        root / "panel_win0930_0933" / "shards",
        root / "panel_win0930_0933" / "l2_availability",
        root / "intraday_labels" / LABEL_FAMILY_ID / "shards",
    )
    expression = re.compile(r"date=(\d{4}-\d{2}-\d{2})")
    for parent in patterns:
        if not parent.exists():
            continue
        for path in parent.rglob("date=*"):
            match = expression.search(path.as_posix())
            if match:
                dates.add(match.group(1))
    return dates


def validate_recovery_date_contract(
    *, prefix_dates: Sequence[str], artifact_dates: Sequence[str]
) -> tuple[str, ...]:
    prefix = tuple(map(str, prefix_dates))
    if len(prefix) != PREFIX_DATE_COUNT or prefix != tuple(sorted(set(prefix))):
        raise ValueError("2025 prefix must contain exactly 233 ordered dates")
    recovery = tuple(day for day in prefix if day != RECOVERY_MISSING_DATE)
    observed = set(map(str, artifact_dates))
    if len(recovery) != RECOVERY_DATE_COUNT or observed != set(recovery):
        raise ValueError("recovery artifact date set has an extra or missing date")
    return recovery


def validate_recovery_revision_contract(
    *,
    business_revision: str,
    source_execution_revision: str,
    target_execution_revision: str,
) -> None:
    if business_revision != "a429f9f99b2e5a1475ea39d9529f64003461b423":
        raise ValueError("recovery business revision mismatch")
    if source_execution_revision != RECOVERY_SOURCE_EXECUTION_REVISION:
        raise ValueError("recovery source execution revision mismatch")
    if source_execution_revision == target_execution_revision:
        raise ValueError("recovery must preserve a cross-revision lineage")


def _validate_day_artifacts(
    *,
    source_root: Path,
    day: str,
    require_regular_source: bool,
    allowed_resolved_roots: Sequence[Path] | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    paths = _day_paths(source_root, day)
    allowed_roots = tuple(
        value.expanduser().resolve()
        for value in (allowed_resolved_roots or (source_root,))
    )
    for name, path in paths.items():
        if not path.is_file():
            raise FileNotFoundError(f"missing {name} for {day}: {path}")
        if require_regular_source and path.is_symlink():
            raise ValueError(f"recovery artifact must be a regular file: {path}")
        resolved = path.resolve()
        if not any(
            root == resolved or root in resolved.parents
            for root in allowed_roots
        ):
            raise ValueError(f"source artifact escapes declared root: {path}")
    telemetry = _load(paths["panel_telemetry"])
    availability_manifest = _load(paths["availability_manifest"])
    label_manifest = _load(paths["label_manifest"])
    panel_sha = _sha256(paths["panel"])
    availability_sha = _sha256(paths["availability"])
    label_sha = _sha256(paths["label"])
    expected = list(map(str, telemetry.get("expected_codes", ())))
    available = list(map(str, telemetry.get("available_codes", ())))
    no_evidence = list(map(str, telemetry.get("no_evidence_codes", ())))
    formal_columns = list(map(str, telemetry.get("formal_columns", ())))
    panel_fingerprint = {
        key: telemetry.get(key) for key in PANEL_FINGERPRINT_FIELDS
    }
    if (
        telemetry.get("schema_version") != "formal_panel_runner_v3"
        or telemetry.get("status") != "success"
        or telemetry.get("date") != day
        or any(key not in telemetry for key in PANEL_FINGERPRINT_FIELDS)
        or telemetry.get("fingerprint") != _canonical_sha256(panel_fingerprint)
        or expected != sorted(set(expected))
        or telemetry.get("expected_codes_hash") != _codes_hash(expected)
        or telemetry.get("formal_columns_hash") != _codes_hash(formal_columns)
        or telemetry.get("output_rows") != len(expected)
        or telemetry.get("panel_parquet_sha256") != panel_sha
        or telemetry.get("availability_parquet_sha256") != availability_sha
        or telemetry.get("available_codes_hash") != _codes_hash(available)
        or telemetry.get("no_evidence_codes_hash") != _codes_hash(no_evidence)
        or sorted((*available, *no_evidence)) != expected
        or set(available).intersection(no_evidence)
    ):
        raise ValueError(f"panel telemetry/hash contract mismatch: {day}")
    panel_file = pq.ParquetFile(paths["panel"])
    panel_keys = pd.read_parquet(paths["panel"], columns=["date", "code"])
    if (
        panel_file.metadata.num_rows != len(expected)
        or not {"date", "code", *formal_columns}.issubset(
            panel_file.schema_arrow.names
        )
        or panel_keys.duplicated(["date", "code"]).any()
        or not panel_keys["date"].astype(str).eq(day).all()
        or sorted(panel_keys["code"].astype(str)) != expected
    ):
        raise ValueError(f"panel schema/key/universe contract mismatch: {day}")
    availability_file = pq.ParquetFile(paths["availability"])
    availability_frame = pd.read_parquet(paths["availability"])
    actual_available = sorted(availability_frame["code"].astype(str))
    required_availability = ["code", "date", "provider", "schema_version"]
    if (
        list(availability_frame.columns) != required_availability
        or availability_file.schema_arrow.names != required_availability
        or availability_file.metadata.num_rows != len(actual_available)
        or availability_frame.duplicated(["date", "code"]).any()
        or not availability_frame["date"].astype(str).eq(day).all()
        or actual_available != available
        or not availability_frame["schema_version"].astype(str).eq(
            "formal_l2_availability_v1"
        ).all()
        or availability_manifest.get("schema_version")
        != "formal_l2_availability_v1"
        or availability_manifest.get("status") != "success"
        or availability_manifest.get("date") != day
        or availability_manifest.get("parquet_sha256") != availability_sha
        or availability_manifest.get("candidate_code_count") != len(expected)
        or availability_manifest.get("candidate_codes_hash")
        != _codes_hash(expected)
        or availability_manifest.get("available_code_count") != len(available)
        or availability_manifest.get("available_codes_hash")
        != _codes_hash(available)
        or availability_manifest.get("no_evidence_code_count")
        != len(no_evidence)
        or availability_manifest.get("no_evidence_codes_hash")
        != _codes_hash(no_evidence)
    ):
        raise ValueError(f"availability manifest/schema contract mismatch: {day}")
    label_expected = list(map(str, label_manifest.get("expected_codes", ())))
    label_fingerprint = {
        key: label_manifest.get(key) for key in LABEL_FINGERPRINT_FIELDS
    }
    price_columns = list(map(str, label_manifest.get("price_columns", ())))
    return_columns = list(map(str, label_manifest.get("return_columns", ())))
    label_file = pq.ParquetFile(paths["label"])
    label_keys = pd.read_parquet(paths["label"], columns=["date", "code"])
    if (
        any(key not in label_manifest for key in LABEL_FINGERPRINT_FIELDS)
        or label_manifest.get("fingerprint") != _canonical_sha256(label_fingerprint)
        or label_manifest.get("status") != "success"
        or label_manifest.get("date") != day
        or label_manifest.get("label_family_id") != LABEL_FAMILY_ID
        or label_expected != expected
        or label_manifest.get("expected_code_count") != len(expected)
        or label_manifest.get("expected_codes_hash") != _codes_hash(expected)
        or label_manifest.get("output_rows") != len(expected)
        or label_manifest.get("parquet_sha256") != label_sha
        or label_file.metadata.num_rows != len(expected)
        or not {
            "code", "date", "label_schema_version", "label_spec_hash",
            "code_revision", *price_columns, *return_columns,
        }.issubset(label_file.schema_arrow.names)
        or label_keys.duplicated(["date", "code"]).any()
        or not label_keys["date"].astype(str).eq(day).all()
        or sorted(label_keys["code"].astype(str)) != expected
    ):
        raise ValueError(f"label manifest/schema contract mismatch: {day}")
    multi = telemetry.get("multi_window_execution")
    if (
        telemetry.get("factor_window_id") != "open3m_v1"
        or telemetry.get("factor_window_token") != "win_0930_0933"
        or not isinstance(multi, Mapping)
        or multi.get("schema_version") != "formal_multiwindow_runner_v2"
        or multi.get("evaluation_ids") != [EVALUATION_ID]
        or label_manifest.get("factor_window_id") != "open3m_v1"
        or label_manifest.get("label_spec_hash")
        != "350a7e18f0ef104b06af469b96022d51e9a2305850526e79106e262ac874090a"
    ):
        raise ValueError(f"factor/label/evaluation contract mismatch: {day}")
    declarations: dict[str, object] = {}
    for name, path in paths.items():
        logical_rows = {
            "panel_telemetry": len(expected),
            "availability_manifest": len(available),
            "label_manifest": len(expected),
        }
        declarations[name] = {
            "source_path": str(path),
            "resolved_source_path": str(path.resolve()),
            "sha256": _sha256(path),
            "bytes": path.stat().st_size,
            "rows": (
                pq.ParquetFile(path).metadata.num_rows
                if path.suffix == ".parquet"
                else logical_rows[name]
            ),
        }
    compatibility = {
        "factor_window_spec_hash": telemetry.get("factor_window_spec_hash"),
        "label_spec_hash": label_manifest.get("label_spec_hash"),
        "evaluation_config_hash": multi.get("evaluation_config_hash"),
        "frozen_parameter_bundle_hash": telemetry.get("frozen_gate_bundle_hash"),
        "candidate_gate_config_hash": telemetry.get("candidate_gate_config_hash"),
        "engine_config_hash": telemetry.get("engine_config_hash"),
        "registry_hash": telemetry.get("registry_hash"),
        "rendered_catalog_hash": telemetry.get("rendered_catalog_hash"),
        "label_code_revision": label_manifest.get("code_revision"),
    }
    return declarations, compatibility


def _validate_recovery_source(
    *,
    recovery_run_root: Path,
    target_output_root: Path,
    contract: Mapping[str, object],
    business_revision: str,
    source_execution_revision: str,
    target_execution_revision: str,
    require_durable_source: bool,
) -> tuple[tuple[str, ...], dict[str, object], list[dict[str, object]], dict[str, object]]:
    run = recovery_run_root.expanduser().resolve()
    _validate_root_policy(
        recovery_run_root=run,
        target_output_root=target_output_root,
        require_durable_source=require_durable_source,
    )
    if run.name != RECOVERY_RUN_ID:
        raise ValueError("recovery run ID mismatch")
    validate_recovery_revision_contract(
        business_revision=business_revision,
        source_execution_revision=source_execution_revision,
        target_execution_revision=target_execution_revision,
    )
    output = run / "algobench"
    continuation = run / "continuations" / run.name
    identity_path = output / "RUN_IDENTITY.json"
    source_contract_path = continuation / "INTERVAL_CONTRACT.json"
    failed_result_path = continuation / "INTRADAY_INTERVAL_RESUME_RESULT.json"
    guard_pointer_path = continuation / "guards" / "panel_labels.manifest_path"
    identity = _load(identity_path)
    source_contract = _load(source_contract_path)
    failed_result = _load(failed_result_path)
    guard_manifest_path = Path(
        guard_pointer_path.read_text(encoding="utf-8").strip()
    ).resolve()
    guard = _load(guard_manifest_path)
    resource_usage = guard.get("resource_usage")
    watchdog = guard.get("watchdog")
    prefix = tuple(map(str, contract.get("prefix_accepted_dates", ())))
    if (
        business_revision
        != "a429f9f99b2e5a1475ea39d9529f64003461b423"
        or identity.get("run_id") != run.name
        or identity.get("revision") != source_execution_revision
        or Path(str(identity.get("output_root", ""))).resolve() != output
        or source_contract.get("status") != "accepted"
        or source_contract.get("business_revision") != business_revision
        or source_contract.get("trading_dates") != contract.get("trading_dates")
        or source_contract.get("prefix_accepted_dates") != list(prefix)
        or failed_result.get("status") != "failed"
        or failed_result.get("partial_artifacts_preserved") is not True
        or run not in guard_manifest_path.parents
        or guard.get("exit_code") != 1
        or guard.get("git_revision") != source_execution_revision
        or guard.get("killed_by_guard") is not False
        or not isinstance(watchdog, Mapping)
        or watchdog.get("triggered") is not False
        or guard.get("scope_kill_escalated") is not False
        or guard.get("termination_reason") != "command_nonzero_exit"
        or not isinstance(resource_usage, Mapping)
        or resource_usage.get("swap_peak_bytes") != 0
        or float(resource_usage.get("cpu_throttled_seconds", -1)) != 0.0
        or len(prefix) != PREFIX_DATE_COUNT
    ):
        raise ValueError("recovery run identity/business/interval contract mismatch")
    present_prefix = {day for day in _artifact_dates(output) if day.startswith("2025-")}
    recovery_dates = validate_recovery_date_contract(
        prefix_dates=prefix,
        artifact_dates=present_prefix,
    )
    scheduler = (
        output / "formal_multiwindow" / "formal_multiwindow_runner_v2"
        / "scheduler" / "scheduler_2025-01-02_2025-12-31.jsonl"
    )
    failure_ledger = scheduler.with_name(
        "scheduler_2025-01-02_2025-12-31.failures.jsonl"
    )
    failure, failure_sha = _validate_failure_ledger(failure_ledger)
    scheduler_evidence = _validate_scheduler_ledger(
        scheduler,
        prefix_dates=prefix,
        recovery_dates=recovery_dates,
    )
    artifacts: list[dict[str, object]] = []
    common_compatibility: dict[str, object] | None = None
    for day in recovery_dates:
        files, compatibility = _validate_day_artifacts(
            source_root=output,
            day=day,
            require_regular_source=True,
        )
        engine_contract = validate_fixed_history_engine_config_hash(
            day=day,
            observed_hash=compatibility.get("engine_config_hash"),
            contract=contract,
        )
        semantic_compatibility = _semantic_compatibility(compatibility)
        if common_compatibility is None:
            common_compatibility = semantic_compatibility
        elif semantic_compatibility != common_compatibility:
            raise ValueError(f"recovery compatibility contract changed: {day}")
        artifacts.append(
            {
                "date": day,
                "files": files,
                "engine_segment": engine_contract["segment"],
                "engine_config_hash": engine_contract["engine_config_hash"],
            }
        )
    lineage = {
        "schema_version": "intraday-panel-recovery-lineage-v1",
        "source_run_id": run.name,
        "source_run_root": str(run),
        "source_output_root": str(output),
        "source_execution_revision": source_execution_revision,
        "target_execution_revision": target_execution_revision,
        "business_revision": business_revision,
        "recovery_dates": list(recovery_dates),
        "recovery_date_count": len(recovery_dates),
        "recovery_dates_sha256": _date_set_sha256(recovery_dates),
        "missing_dates": [RECOVERY_MISSING_DATE],
        "failure_ledger": {
            "path": str(failure_ledger),
            "sha256": failure_sha,
            "bytes": failure_ledger.stat().st_size,
        },
        "failure_event": {
            key: failure.get(key)
            for key in (
                "date", "code", "consumer", "exception_type",
                "exception_message", "schema_version",
            )
        },
        "scheduler_ledger": scheduler_evidence,
        "source_identity": {
            "path": str(identity_path), "sha256": _sha256(identity_path),
        },
        "source_interval_contract": {
            "path": str(source_contract_path),
            "sha256": _sha256(source_contract_path),
        },
        "failed_result": {
            "path": str(failed_result_path),
            "sha256": _sha256(failed_result_path),
        },
        "failed_panel_guard": {
            "pointer_path": str(guard_pointer_path),
            "pointer_sha256": _sha256(guard_pointer_path),
            "manifest_path": str(guard_manifest_path),
            "manifest_sha256": _sha256(guard_manifest_path),
            "exit_code": guard.get("exit_code"),
            "killed_by_guard": guard.get("killed_by_guard"),
            "watchdog_triggered": watchdog.get("triggered"),
            "termination_reason": guard.get("termination_reason"),
            "swap_peak_bytes": resource_usage.get("swap_peak_bytes"),
            "cpu_throttled_seconds": resource_usage.get(
                "cpu_throttled_seconds"
            ),
        },
        "compatibility_patch": {
            "business_blob": BUSINESS_COMPATIBILITY_BLOB,
            "execution_blob": EXECUTION_COMPATIBILITY_BLOB,
        },
        "compatibility_contract": common_compatibility,
        "engine_config_contract": _engine_segment_evidence(artifacts),
        "business_semantics_changed": False,
        "parameter_recalibration": False,
        "factor_selection": False,
        "artifacts": artifacts,
    }
    return recovery_dates, lineage, artifacts, dict(common_compatibility or {})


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


def _validated_completed_source_backing_roots(
    *,
    source: Path,
    continuation: Path,
    source_dates: Sequence[str],
    business_revision: str,
    require_durable_source: bool = True,
) -> tuple[tuple[Path, ...], dict[str, object]]:
    """Recursively bind the completed source's immutable seed chain."""

    allowed: list[Path] = [source.expanduser().absolute()]
    levels: list[dict[str, object]] = []

    def validate_level(
        logical_root: Path,
        level_continuation: Path,
        dates: Sequence[str],
    ) -> None:
        seed_path = level_continuation / "PANEL_SEED_IMPORT.json"
        seed = _load(seed_path)
        artifacts = seed.get("artifacts")
        backing = Path(str(seed.get("source_output_root", ""))).expanduser().absolute()
        declared_dates = tuple(map(str, seed.get("reused_dates", ())))
        if (
            seed.get("schema_version") != "intraday-interval-panel-seed-import-v1"
            or seed.get("status") != "complete"
            or seed.get("business_revision") != business_revision
            or seed.get("source_artifacts_immutable") is not True
            or not isinstance(artifacts, list)
            or seed.get("reused_date_count") != len(artifacts)
            or len(declared_dates) != len(artifacts)
            or declared_dates != tuple(sorted(set(declared_dates)))
            or not backing.is_dir()
            or (
                require_durable_source
                and "/home/wenjie/hdd-store/outputs/" not in backing.as_posix()
            )
            or backing in allowed
            or any(
                backing in value.parents or value in backing.parents
                for value in allowed
            )
        ):
            raise ValueError("completed source backing seed identity mismatch")
        by_date = {
            str(entry.get("date")): entry
            for entry in artifacts
            if isinstance(entry, Mapping)
        }
        if len(by_date) != len(artifacts):
            raise ValueError("completed source backing dates are duplicated")
        observed_link_dates: list[str] = []
        for day in map(str, dates):
            paths = _day_paths(logical_root, day)
            flags = {path.is_symlink() for path in paths.values()}
            if flags == {False}:
                if day in by_date:
                    raise ValueError("regular source date is declared as imported")
                continue
            if flags != {True} or day not in by_date:
                raise ValueError(
                    f"partial or undeclared completed-source links: {day}"
                )
            observed_link_dates.append(day)
            entry = by_date[day]
            files = entry.get("files")
            if not isinstance(files, Mapping) or set(files) != set(paths):
                raise ValueError(
                    f"completed-source file inventory mismatch: {day}"
                )
            for name, logical_path in paths.items():
                declaration = files[name]
                if not isinstance(declaration, Mapping):
                    raise ValueError(
                        f"completed-source declaration invalid: {day}"
                    )
                declared_source = Path(
                    str(declaration.get("source_path", ""))
                ).expanduser().absolute()
                declared_target = Path(
                    str(declaration.get("target_path", ""))
                ).expanduser().absolute()
                raw_target = Path(os.readlink(logical_path)).expanduser().absolute()
                if (
                    declared_target != logical_path.absolute()
                    or raw_target != declared_source
                    or backing not in declared_source.parents
                    or declaration.get("source_sha256")
                    != _sha256(declared_source)
                    or declaration.get("source_bytes")
                    != declared_source.stat().st_size
                ):
                    raise ValueError(
                        f"completed-source backing changed: {day} {name}"
                    )
        if tuple(observed_link_dates) != declared_dates:
            raise ValueError("completed-source backing date set mismatch")
        allowed.append(backing)
        levels.append(
            {
                "logical_source_root": str(logical_root),
                "backing_source_root": str(backing),
                "panel_seed_import": {
                    "path": str(seed_path),
                    "sha256": _sha256(seed_path),
                    "bytes": seed_path.stat().st_size,
                },
                "backing_date_count": len(declared_dates),
                "backing_dates": list(declared_dates),
                "backing_dates_sha256": _date_set_sha256(declared_dates),
            }
        )
        if any(
            path.is_symlink()
            for day in declared_dates
            for path in _day_paths(backing, day).values()
        ):
            backing_run = backing.parent
            validate_level(
                backing,
                backing_run / "continuations" / backing_run.name,
                declared_dates,
            )

    validate_level(source.absolute(), continuation.absolute(), source_dates)
    return tuple(allowed), {
        "schema_version": "completed-source-backing-lineage-v1",
        "logical_source_root": str(source.absolute()),
        "backing_source_roots": [str(value) for value in allowed[1:]],
        "lineage_depth": len(levels),
        "levels": levels,
        "source_artifacts_immutable": True,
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
    recovery_run_root: str | Path | None = None,
    recovery_source_execution_revision: str | None = None,
    target_execution_revision: str | None = None,
    expected_recovery_date_count: int | None = None,
    require_durable_recovery_source: bool = True,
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
    recovery_lineage: dict[str, object] | None = None
    recovery_dates: tuple[str, ...] = ()
    recovery_artifacts: list[dict[str, object]] = []
    source_allowed_roots: tuple[Path, ...] = ()
    source_backing_provenance: dict[str, object] | None = None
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
    target_labels_root = target / "intraday_labels"
    target_labels = target_labels_root / LABEL_FAMILY_ID
    if target_panel.exists() or target_labels.exists():
        raise FileExistsError("interval seed target already exists")
    source_validated: list[dict[str, object]] = []
    source_compatibility: dict[str, object] | None = None
    if recovery_run_root is not None:
        if (
            prior_failed_panel_run_root is not None
            or expected_recovery_date_count != RECOVERY_DATE_COUNT
            or not target_execution_revision
            or not recovery_source_execution_revision
            or len(source_dates) != SOURCE_DATE_COUNT
        ):
            raise ValueError("combined panel recovery arguments are incomplete")
        recovery_dates, recovery_lineage, recovery_artifacts, recovery_compatibility = (
            _validate_recovery_source(
                recovery_run_root=Path(recovery_run_root),
                target_output_root=target,
                contract=contract,
                business_revision=business_revision,
                require_durable_source=require_durable_recovery_source,
                source_execution_revision=recovery_source_execution_revision,
                target_execution_revision=target_execution_revision,
            )
        )
        source_allowed_roots, source_backing_provenance = (
            _validated_completed_source_backing_roots(
                source=source,
                continuation=(
                    Path(source_continuation_root).expanduser().resolve()
                    if source_continuation_root is not None
                    else source.parent / "continuations" / source.parent.name
                ),
                source_dates=source_dates,
                business_revision=business_revision,
                require_durable_source=require_durable_recovery_source,
            )
        )
        for day in source_dates:
            files, compatibility = _validate_day_artifacts(
                source_root=source,
                day=day,
                require_regular_source=False,
                allowed_resolved_roots=source_allowed_roots,
            )
            engine_contract = validate_fixed_history_engine_config_hash(
                day=day,
                observed_hash=compatibility.get("engine_config_hash"),
                contract=contract,
            )
            semantic_compatibility = _semantic_compatibility(compatibility)
            if source_compatibility is None:
                source_compatibility = semantic_compatibility
            elif semantic_compatibility != source_compatibility:
                raise ValueError(f"source seed compatibility changed: {day}")
            resolved_roots = {
                root
                for declaration in files.values()
                for root in source_allowed_roots
                if root in Path(str(declaration["resolved_source_path"])).parents
            }
            if len(resolved_roots) != 1:
                raise ValueError(f"source date spans undeclared backing roots: {day}")
            source_validated.append(
                {
                    "date": day,
                    "files": files,
                    "declared_source_root": str(next(iter(resolved_roots))),
                    "engine_segment": engine_contract["segment"],
                    "engine_config_hash": engine_contract["engine_config_hash"],
                }
            )
        source_engine_evidence = _engine_segment_evidence(source_validated)
        source_engine_segments = source_engine_evidence["segments"]
        if (
            source_engine_segments["precalibration_frozen_replay"]["date_count"]
            != PRECALIBRATION_SOURCE_DATE_COUNT
            or source_engine_segments["postcalibration_no_replay"]["date_count"]
            != POSTCALIBRATION_SOURCE_DATE_COUNT
        ):
            raise ValueError("completed source engine segment date counts differ")
        source_backing_provenance["engine_config_contract"] = (
            source_engine_evidence
        )
        if source_compatibility != recovery_compatibility:
            raise ValueError("source and recovery seed compatibility contracts differ")
        seed_mode = "accepted_source_and_verified_recovery_seed"
    else:
        for day in source_dates:
            paths = _day_paths(source, day)
            telemetry = _load(paths["panel_telemetry"])
            label_manifest = _load(paths["label_manifest"])
            availability_manifest = _load(paths["availability_manifest"])
            if (
                telemetry.get("status") != "success"
                or telemetry.get("date") != day
                or telemetry.get("panel_parquet_sha256") != _sha256(paths["panel"])
                or label_manifest.get("status") != "success"
                or label_manifest.get("parquet_sha256") != _sha256(paths["label"])
                or availability_manifest.get("status") != "success"
                or availability_manifest.get("parquet_sha256")
                != _sha256(paths["availability"])
            ):
                raise ValueError(f"prior seed artifact is invalid: {day}")
            source_validated.append(
                {
                    "date": day,
                    "files": {
                        name: {
                            "source_path": str(path),
                            "sha256": _sha256(path),
                            "bytes": path.stat().st_size,
                            "rows": None,
                        }
                        for name, path in paths.items()
                    },
                }
            )
    staged = target / f".panel-seed-import.{uuid.uuid4().hex}.tmp"
    staged_panel = staged / "panel_win0930_0933"
    staged_labels = staged / "intraday_labels" / LABEL_FAMILY_ID
    (staged_panel / "shards").mkdir(parents=True)
    (staged_panel / "l2_availability").mkdir(parents=True)
    (staged_labels / "shards").mkdir(parents=True)
    artifacts: list[dict[str, object]] = []
    combined = [
        (
            "source_seed",
            Path(str(entry.get("declared_source_root", source))),
            entry,
        )
        for entry in source_validated
    ]
    if recovery_lineage is not None:
        recovery_output = Path(str(recovery_lineage["source_output_root"]))
        combined.extend(
            ("recovery_seed", recovery_output, entry)
            for entry in recovery_artifacts
        )
    try:
        for category, declared_root, validated in combined:
            day = str(validated["date"])
            staged_paths = _target_day_paths(staged, day)
            final_paths = _target_day_paths(target, day)
            staged_paths["availability"].parent.mkdir(exist_ok=True)
            entry: dict[str, object] = {
                "date": day,
                "category": category,
                "source_root": str(declared_root.resolve()),
                "engine_segment": validated.get("engine_segment"),
                "engine_config_hash": validated.get("engine_config_hash"),
                "files": {},
            }
            for name, declaration in validated["files"].items():
                source_path = Path(str(declaration["source_path"])).resolve()
                if declared_root.resolve() not in source_path.parents:
                    raise ValueError(f"seed link source escapes declared root: {source_path}")
                staged_path = staged_paths[name]
                staged_path.symlink_to(source_path)
                entry["files"][name] = {
                    **declaration,
                    "source_sha256": declaration["sha256"],
                    "source_bytes": declaration["bytes"],
                    "source_mtime_ns": source_path.stat().st_mtime_ns,
                    "target_path": str(final_paths[name]),
                    "target_is_symlink": True,
                    "target_sha256": declaration["sha256"],
                    "target_bytes": declaration["bytes"],
                    "target_rows": declaration["rows"],
                }
            artifacts.append(entry)
        os.replace(staged_panel, target_panel)
        os.replace(staged / "intraday_labels", target_labels_root)
    except BaseException:
        if target_panel.exists():
            shutil.rmtree(target_panel)
        if target_labels_root.exists():
            shutil.rmtree(target_labels_root)
        raise
    finally:
        if staged.exists():
            shutil.rmtree(staged)
    for entry in artifacts:
        allowed = Path(str(entry["source_root"]))
        for declaration in entry["files"].values():
            target_path = Path(str(declaration["target_path"]))
            if (
                not target_path.is_symlink()
                or allowed.resolve() not in target_path.resolve().parents
                or _sha256(target_path) != declaration["source_sha256"]
            ):
                raise ValueError(f"published seed link verification failed: {target_path}")
    if recovery_lineage is not None:
        recovery_lineage["artifacts"] = [
            entry for entry in artifacts
            if entry["category"] == "recovery_seed"
        ]
    payload: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "business_revision": business_revision,
        "target_execution_revision": target_execution_revision,
        "source_output_root": str(source),
        "primary_source_output_root": str(primary_source),
        "target_output_root": str(target),
        "interval_contract": {
            "path": str(Path(interval_contract).expanduser().resolve()),
            "sha256": contract["sha256"],
        },
        "reused_date_count": len(source_dates) + len(recovery_dates),
        "reused_dates": list(sorted((*source_dates, *recovery_dates))),
        "source_seed_date_count": len(source_dates),
        "source_seed_dates": list(source_dates),
        "recovery_seed_date_count": len(recovery_dates),
        "recovery_seed_dates": list(recovery_dates),
        "newly_processed_prefix_date_count": 1 if recovery_dates else None,
        "newly_processed_prefix_dates": (
            [RECOVERY_MISSING_DATE] if recovery_dates else []
        ),
        "prefix_total_date_count": PREFIX_DATE_COUNT if recovery_dates else None,
        "unified_total_date_count": (
            UNIFIED_DATE_COUNT if recovery_dates else len(contract["trading_dates"])
        ),
        "seed_mode": seed_mode,
        "publication_mode": "absolute_symlink_no_clobber",
        "source_artifacts_immutable": True,
        "fixed_history_engine_config_contract": (
            {
                "source_seed": _engine_segment_evidence(
                    [
                        entry
                        for entry in artifacts
                        if entry["category"] == "source_seed"
                    ]
                ),
                "recovery_seed": _engine_segment_evidence(
                    [
                        entry
                        for entry in artifacts
                        if entry["category"] == "recovery_seed"
                    ]
                ),
            }
            if recovery_dates
            else None
        ),
        "artifacts": artifacts,
    }
    if recovery_dates:
        if source_compatibility is None:
            raise ValueError("source label resume compatibility is missing")
        payload["label_resume_compatibility_contract"] = (
            _build_label_resume_compatibility_contract(
                target_execution_revision=str(target_execution_revision),
                source_dates=source_dates,
                recovery_dates=recovery_dates,
                compatibility=source_compatibility,
            )
        )
    if source_evaluation is not None:
        payload["source_evaluation_manifest"] = {
            "path": str(source_evaluation),
            "sha256": _sha256(source_evaluation),
        }
    if retry_provenance is not None:
        payload["prior_failed_panel_retry"] = retry_provenance
    if completed_source_provenance is not None:
        payload["completed_interval_source"] = completed_source_provenance
    if source_backing_provenance is not None:
        payload["completed_source_backing_lineage"] = source_backing_provenance
    if recovery_lineage is not None:
        payload["recovery_lineage"] = recovery_lineage
    if source_seed_start is not None and suffix is not None:
        _apply_suffix_provenance(
            payload,
            suffix=suffix,
            recovery_dates=recovery_dates,
        )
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
    parser.add_argument("--recovery-run-root", type=Path)
    parser.add_argument("--recovery-source-execution-revision")
    parser.add_argument("--target-execution-revision")
    parser.add_argument("--expected-recovery-date-count", type=int)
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
        recovery_run_root=args.recovery_run_root,
        recovery_source_execution_revision=(
            args.recovery_source_execution_revision
        ),
        target_execution_revision=args.target_execution_revision,
        expected_recovery_date_count=args.expected_recovery_date_count,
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
