#!/usr/bin/env python3
"""Validate committed stock-days and freeze the Open5m kernel-scale result."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import os
from typing import Mapping, Sequence

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from calibrate_kernel_scales import (  # noqa: E402
    bundle_content_sha256,
    calibrate_hierarchical_kernel_scales,
    hierarchical_result_from_native,
    load_full_period_calibration_config,
)
from run_open5m_kernel_calibration_szse_history import (  # noqa: E402
    CANDIDATE_RETENTION_ALL,
    CANDIDATE_RETENTION_QUARTERLY_AUDIT,
    atomic_write_json,
    compacted_date_markers,
    completion_identity,
    completed_date_identity,
    load_completed_date_receipt,
    load_resumable_completion,
    sequence_hash,
    sha256_file,
    read_committed_json,
    read_committed_parquet,
    _object_publication_for,
)


FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))", re.IGNORECASE
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--bounded-interval", action="store_true",
                        help="freeze the selected contiguous trial dates under separate benchmark artifact names")
    parser.add_argument("--revision", required=True)
    return parser


def validate_bundle_hash(bundle: Mapping[str, object]) -> None:
    expected = str(bundle.get("bundle_sha256", ""))
    actual = bundle_content_sha256(bundle)
    if expected != actual:
        raise ValueError("bundle hash mismatch")


def _canonical_universe(frame: pd.DataFrame) -> tuple[tuple[str, str], ...]:
    missing = sorted({"date", "code"} - set(frame.columns))
    if missing:
        raise KeyError(f"source universe is missing columns: {missing}")
    rows = tuple(
        sorted(
            (
                pd.Timestamp(row.date).date().isoformat(),
                str(row.code).zfill(6),
            )
            for row in frame[["date", "code"]].itertuples(index=False)
        )
    )
    if not rows or len(rows) != len(set(rows)):
        raise ValueError("source universe contains duplicate stock-day identities")
    return rows


def _validate_fragment_schema(path: Path) -> None:
    names = pq.ParquetFile(path).schema_arrow.names
    forbidden = sorted(name for name in names if FORBIDDEN_COLUMN.search(str(name)))
    if forbidden:
        raise ValueError(f"forbidden label/return columns in fragment: {forbidden}")


def _completed_date_paths(root):
    directory = root / "completed_dates"
    publisher = _object_publication_for(directory)
    if publisher is not None:
        return [path for path in publisher.json_paths(directory) if path.name.startswith("date=")]
    return sorted(directory.glob("date=*.json"))


def collect_committed_stock_days(
    output_root: str | Path,
    *,
    expected_universe: pd.DataFrame,
    config_hash: str,
    revision: str,
    candidate_retention_policy: str = CANDIDATE_RETENTION_ALL,
    audit_dates: Sequence[str] = (),
    date_reader=None,
    receipt_paths=None,
) -> list[dict[str, object]]:
    root = Path(output_root).expanduser().resolve()
    expected = set(_canonical_universe(expected_universe))
    if receipt_paths is None:
        receipt_paths = _completed_date_paths(root)
    if receipt_paths:
        audit_date_set = {
            pd.Timestamp(day).date().isoformat() for day in audit_dates
        }
        expected_by_date: dict[str, list[str]] = {}
        for day, code in sorted(expected):
            expected_by_date.setdefault(day, []).append(code)
        observed_receipt_dates: list[str] = []
        compacted: list[dict[str, object]] = []
        for path in receipt_paths:
            raw = read_committed_json(path)
            if not isinstance(raw, dict):
                raise ValueError(f"invalid completed-date receipt: {path}")
            identity = completed_date_identity(raw)
            day = identity["date"]
            observed_receipt_dates.append(day)
            codes = expected_by_date.get(day, [])
            daily_universe_hash = sequence_hash(
                [f"{day}|{code}" for code in sorted(codes)]
            )
            receipt = load_completed_date_receipt(
                path,
                {
                    "config_hash": config_hash,
                    "revision": revision,
                    "date": day,
                    "source_universe_sha256": daily_universe_hash,
                },
                candidate_retention_policy=candidate_retention_policy,
                archive_required=(
                    candidate_retention_policy == CANDIDATE_RETENTION_ALL
                    or (
                        candidate_retention_policy
                        == CANDIDATE_RETENTION_QUARTERLY_AUDIT
                        and day in audit_date_set
                    )
                ),
            )
            assert receipt is not None
            forbidden = sorted(
                name
                for name in receipt.get("candidate_columns", [])
                if FORBIDDEN_COLUMN.search(str(name))
            )
            if forbidden:
                raise ValueError(
                    f"forbidden label/return columns in fragment: {forbidden}"
                )
            compacted.extend((date_reader or compacted_date_markers)(receipt))
        if len(observed_receipt_dates) != len(set(observed_receipt_dates)):
            raise ValueError("duplicate completed-date receipts")
        if set(observed_receipt_dates) != set(expected_by_date):
            missing = sorted(set(expected_by_date) - set(observed_receipt_dates))
            unexpected = sorted(set(observed_receipt_dates) - set(expected_by_date))
            raise ValueError(
                "completed dates do not match source universe; "
                f"missing={missing[:10]} unexpected={unexpected[:10]}"
            )
        identities = [(str(item["date"]), str(item["code"])) for item in compacted]
        if len(identities) != len(set(identities)):
            raise ValueError("duplicate stock-day completion markers")
        observed = set(identities)
        missing = sorted(expected - observed)
        unexpected = sorted(observed - expected)
        if missing or unexpected:
            raise ValueError(
                "completed stock-days do not match source universe; "
                f"missing={missing[:10]} unexpected={unexpected[:10]}"
            )
        return sorted(compacted, key=lambda item: (str(item["date"]), str(item["code"])))

    markers: list[dict[str, object]] = []
    identities: list[tuple[str, str]] = []
    for path in sorted((root / "completed").rglob("*.json")):
        marker = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(marker, dict):
            raise ValueError(f"invalid completion marker: {path}")
        identity = completion_identity(marker)
        stock_day = (identity["date"], identity["code"])
        identities.append(stock_day)
        if identity["config_hash"] != config_hash:
            raise ValueError(f"config drift in completion marker: {stock_day}")
        if identity["revision"] != revision:
            raise ValueError(f"revision drift in completion marker: {stock_day}")
        load_resumable_completion(path, identity)
        _validate_fragment_schema(Path(str(marker["fragment_path"])))
        summary = pd.read_parquet(str(marker["summary_path"]))
        if len(summary) != 1:
            raise ValueError(f"stock-day summary must contain one row: {stock_day}")
        summary_identity = (
            str(summary.iloc[0]["date"]),
            str(summary.iloc[0]["code"]).zfill(6),
        )
        if summary_identity != stock_day:
            raise ValueError(f"stock-day summary identity mismatch: {stock_day}")
        markers.append(marker)
    if len(identities) != len(set(identities)):
        raise ValueError("duplicate stock-day completion markers")
    observed = set(identities)
    missing = sorted(expected - observed)
    unexpected = sorted(observed - expected)
    if missing or unexpected:
        raise ValueError(
            "completed stock-days do not match source universe; "
            f"missing={missing[:10]} unexpected={unexpected[:10]}"
        )
    return markers


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    from run_open5m_kernel_calibration_szse_history import _atomic_write_parquet as publish_parquet
    publish_parquet(frame, path)


class KernelSummaryReader:
    """Stage committed numeric summaries once and retain only the coverage needed by the publisher."""

    def __init__(self, scratch, config):
        self.scratch = scratch
        self.files = []
        self.supported = True
        self.types = {"date": pa.string(), "code": pa.string()}
        for name in config.scale_names:
            self.types[name + "__median"] = pa.float64()
            for suffix in ("__positive_count", "__zero_count", "__missing_count"):
                self.types[name + suffix] = pa.int64()

    def read(self, receipt):
        if not self.supported:
            return compacted_date_markers(receipt)
        source = Path(receipt["summary_path"])
        expected = receipt["summary_sha256"]
        publication = _object_publication_for(source)
        if publication is None:
            local = source
            if sha256_file(local) != expected:
                raise ValueError("stock-day summary checksum differs")
        else:
            local = self.scratch / (receipt["date"] + ".parquet")
            publication.stage_verified(source, local, expected_sha256=expected, maximum_bytes=64*1024**2)
        schema = pq.read_schema(local)
        if (any(name not in schema.names or not (schema.field(name).type == dtype or
                dtype == pa.string() and schema.field(name).type == pa.large_string()) for name, dtype in self.types.items())
                or any(field.type.num_fields for field in schema)):
            self.supported = False
            return compacted_date_markers(receipt)
        columns = ["date", "code", "input_identity", "fragment_sha256"]
        if "metrics_json" in schema.names:
            columns.append("metrics_json")
        frame = pd.read_parquet(local, columns=columns)
        if not frame["code"].str.fullmatch(r"[0-9]{6}").fillna(False).all():
            self.supported = False
            return compacted_date_markers(receipt)
        self.files.append(dict(date=receipt["date"], path=str(local), bytes=receipt["summary_bytes"],
                               stock_days=receipt["stock_day_count"], sha256=expected))
        markers = []
        for row in frame.itertuples(index=False):
            raw = getattr(row, "metrics_json", None)
            edges = int(json.loads(str(raw)).get("candidate_edge_count", 0)) if raw else 0
            markers.append(dict(date=str(row.date), code=str(row.code), input_identity=str(row.input_identity),
                                metrics={"candidate_edge_count": edges}))
        return markers


def build_calibration_result(
    *,
    output_root: str | Path,
    config_path: str | Path,
    expected_dates: Sequence[str],
    expected_universe: pd.DataFrame,
    revision: str,
    candidate_retention_policy: str = CANDIDATE_RETENTION_ALL,
    audit_dates: Sequence[str] = (),
    bounded_interval: bool = False,
) -> dict[str, object]:
    root = Path(output_root).expanduser().resolve()
    config = load_full_period_calibration_config(config_path)
    dates = tuple(pd.Timestamp(day).date().isoformat() for day in expected_dates)
    if not dates or dates != tuple(sorted(set(dates))):
        raise ValueError("expected dates must be sorted and unique")
    if bounded_interval:
        from algobench.formal_runtime_corrected344 import BOUNDED_KERNEL_SCHEMA, validate_bounded_kernel, validate_trial_dates
        manifest = read_committed_json(root/'RESEARCH_MANIFEST.json')
        calendar = manifest["full_period_dates"]
        validate_trial_dates(list(dates), calendar)
        if (config.provenance is None or list(dates) != manifest["selected_dates"]
                or manifest["selected_dates_sha256"] != sequence_hash(dates)
                or manifest["full_period_dates_sha256"] != sequence_hash(calendar)
                or manifest["revision"] != revision or manifest["config_hash"] != config.config_hash):
            raise ValueError("bounded kernel fit differs from its run manifest")
    universe_dates = set(expected_universe["date"].astype(str))
    missing_dates = sorted(set(dates) - universe_dates)
    unexpected_dates = sorted(universe_dates - set(dates))
    if missing_dates or unexpected_dates:
        raise ValueError(
            f"missing dates or unexpected dates in source universe: "
            f"missing={missing_dates} unexpected={unexpected_dates}"
        )
    from algobench.formal_kernel_fit_native import parquet_fit_build
    build = parquet_fit_build()
    receipt_paths = _completed_date_paths(root)
    options = dict(expected_universe=expected_universe, config_hash=config.config_hash, revision=revision,
                   candidate_retention_policy=candidate_retention_policy, audit_dates=audit_dates, receipt_paths=receipt_paths)
    calibrated = None
    if build and receipt_paths:
        with tempfile.TemporaryDirectory(prefix="kernel-fit-summaries-") as scratch:
            reader = KernelSummaryReader(Path(scratch), config)
            markers = collect_committed_stock_days(root, date_reader=reader.read, **options)
            if reader.files and reader.supported:
                manifest = dict(dates=dates, scale_contract=dict(config.scale_contract), summaries=reader.files)
                output = subprocess.run([str(build[0]), "--parquet-manifest", "-"],
                    input=json.dumps(manifest, ensure_ascii=False), capture_output=True, encoding="utf-8")
                if output.returncode:
                    raise ValueError(output.stderr.strip() or "native Parquet kernel fit failed")
                calibrated = hierarchical_result_from_native(json.loads(output.stdout), dates, config)
    if calibrated is None:
        markers = collect_committed_stock_days(root, **options)
        summaries = (marker["_summary"] if "_summary" in marker else
                     pd.read_parquet(str(marker["summary_path"])).iloc[0].to_dict() for marker in markers)
        calibrated = calibrate_hierarchical_kernel_scales(summaries, config=config, expected_dates=dates)
    input_rows = sorted(
        f"{marker['date']}|{marker['code']}|{marker['input_identity']}"
        for marker in markers
    )
    input_manifest_hash = sequence_hash(input_rows)
    date_medians_path = root / ("bounded_date_medians.parquet" if bounded_interval else "date_medians.parquet")
    _atomic_write_parquet(calibrated.date_medians_frame(), date_medians_path)
    bundle = calibrated.as_bundle(
        config=config,
        input_manifest_hash=input_manifest_hash,
        run_revision=revision,
    )
    if config.provenance is not None:
        from algobench.formal_calibration_lineage import scientific_code_identity, validate_date_replay_lineage
        from snapshot.replay.options import ReplayOptions, DEFAULT_REPLAY_OPTIONS
        from algobench.formal_runtime_corrected344 import validate_full_dates
        if not bounded_interval:
            validate_full_dates(list(dates))
        manifest_path = root / 'RESEARCH_MANIFEST.json'
        manifest = read_committed_json(manifest_path, optional=True) or {}
        replay_options = ReplayOptions(manifest.get('replay_options', DEFAULT_REPLAY_OPTIONS.metadata())['version'], True)
        from algobench.formal_calibration_source_gaps import load_source_gap_registry
        gap_ref = manifest.get('source_gap_registry')
        source_gap_registry = load_source_gap_registry(gap_ref['path'], gap_ref['sha256']) if gap_ref else None
        from algobench.formal_calibration_compatibility import load_compatibility_declaration
        declaration_ref = manifest.get('compatibility_declaration')
        declaration = load_compatibility_declaration(declaration_ref['path'], declaration_ref['sha256']) if declaration_ref else None
        science = scientific_code_identity()
        replay_receipts = {}
        for day in dates:
            receipt_path = root / "completed_dates" / f"date={day}.json"
            receipt = read_committed_json(receipt_path)
            receipt = load_completed_date_receipt(receipt_path, completed_date_identity(receipt),
                candidate_retention_policy=candidate_retention_policy, archive_required=day in audit_dates,
                calibration_provenance=config.provenance, replay_options=replay_options,
                source_gap_registry=source_gap_registry, compatibility_declaration=declaration)
            lineage = receipt['calibration_lineage']
            if lineage["worker_count"] != receipt["stock_day_count"]:
                raise ValueError("kernel worker coverage differs from its date receipt")
            replay_receipts[day] = dict(worker_lineage_sha256=lineage["worker_lineage_sha256"],
                evidence_stock_days=lineage["observed_worker_count"], expected_stock_days=lineage["worker_count"],
                no_evidence_codes=lineage["no_evidence_codes"], replay_options=lineage["replay_options"],
                resolved_replay_options=lineage["resolved_replay_options"],
                scientific_code_sha256=lineage['scientific_code_sha256'], date_receipt_sha256=sha256_file(receipt_path))
            if lineage['scientific_code_sha256'] != science['content_sha256']:
                replay_receipts[day].update(target_scientific_code_sha256=science['content_sha256'],
                    compatibility_declaration_sha256=declaration['sha256'])
            if replay_options.cutoff_truncation is not None:
                replay_receipts[day].update(cutoff_truncated_blocks=lineage.get('cutoff_truncated_blocks', 0),
                    cutoff_unpublished_quantity=lineage.get('cutoff_unpublished_quantity', 0))
            if lineage.get('data_source_gap_stock_days'):
                replay_receipts[day].update(data_source_gap_stock_days=lineage['data_source_gap_stock_days'],
                    data_source_gaps=lineage['data_source_gaps'], source_gap_registry_sha256=source_gap_registry['sha256'])
        bundle.update(replay_options=replay_options.metadata(),
                      feature_scope_identity=config.provenance["feature_scope_identity"],
                      scientific_code=science, daily_replay_receipts=replay_receipts,
                      evaluation_kind="bounded_interval_observational" if bounded_interval else "full_period_observational",
                      input_policy=dict(labels_or_returns_read=False))
        if manifest.get("pair_native_build") is not None:
            bundle["pair_native_build"] = manifest["pair_native_build"]
        if bounded_interval:
            bundle.update(schema_version=BOUNDED_KERNEL_SCHEMA, timing_only=True, full_calendar=calendar,
                          period=[dates[0], dates[-1]])
        if replay_options.cutoff_truncation is not None:
            bundle.update(cutoff_truncation_contract=replay_options.cutoff_truncation,
                cutoff_truncated_blocks=sum(row['cutoff_truncated_blocks'] for row in replay_receipts.values()),
                cutoff_unpublished_quantity=sum(row['cutoff_unpublished_quantity'] for row in replay_receipts.values()))
        if source_gap_registry is not None:
            bundle.update(source_gap_registry_sha256=source_gap_registry['sha256'],
                data_source_gap_stock_days=sum(row.get('data_source_gap_stock_days', 0) for row in replay_receipts.values()))
        if declaration is not None:
            bundle.update(compatibility_declaration_sha256=declaration['sha256'],
                scientific_code_sha256s=sorted({science['content_sha256'],
                    *(row['scientific_code_sha256'] for row in replay_receipts.values())}))
        bundle["candidate_policy"].update(quantity_gate_fraction=config.quantity_gate_fraction,
                                           ordinary_price_hard_gate=config.ordinary_price_hard_gate)
        bundle["bundle_sha256"] = bundle_content_sha256(bundle)
    validate_bundle_hash(bundle)
    bundle_path = root / ("BOUNDED_KERNEL_SCALE_BUNDLE.json" if bounded_interval else "FROZEN_KERNEL_SCALE_BUNDLE.json")
    atomic_write_json(bundle_path, bundle)
    persisted_bundle = read_committed_json(bundle_path)
    validate_bundle_hash(persisted_bundle)
    if bounded_interval:
        validate_bounded_kernel(persisted_bundle)
    result: dict[str, object] = {
        "schema_version": "open5m-kernel-calibration-result-v1",
        "status": "complete",
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "revision": revision,
        "config_hash": config.config_hash,
        "input_manifest_hash": input_manifest_hash,
        "expected_date_count": len(dates),
        "completed_date_count": len(set(marker["date"] for marker in markers)),
        "stock_day_count": len(markers),
        "candidate_retention_policy": candidate_retention_policy,
        "candidate_archive_dates": [
            pd.Timestamp(day).date().isoformat() for day in audit_dates
        ],
        "candidate_edge_count": sum(
            int(dict(marker.get("metrics", {})).get("candidate_edge_count", 0))
            for marker in markers
        ),
        "date_medians_path": str(date_medians_path),
        "date_medians_sha256": sha256_file(date_medians_path),
        "bundle_path": str(bundle_path),
        "bundle_sha256": bundle["bundle_sha256"],
        "bundle_file_sha256": sha256_file(bundle_path),
        "source_universe_sha256": sequence_hash(
            [f"{day}|{code}" for day, code in _canonical_universe(expected_universe)]
        ),
        "labels_or_returns_read": False,
        "prior_calibration_read": False,
    }
    if bounded_interval:
        result.update(timing_only=True, evaluation_kind="bounded_interval_observational")
    result_path = root / ("BOUNDED_KERNEL_CALIBRATION_RESULT.json" if bounded_interval else "OPEN5M_KERNEL_CALIBRATION_RESULT.json")
    atomic_write_json(result_path, result)
    if bounded_interval and read_committed_json(result_path) != result:
        raise ValueError("bounded kernel receipt differs after persistent readback")
    return result


def run(args: argparse.Namespace) -> int:
    root = Path(args.output_root).expanduser().resolve()
    manifest = read_committed_json(root / "RESEARCH_MANIFEST.json")
    universe = read_committed_parquet(root / "SOURCE_UNIVERSE.parquet")
    retention = manifest.get("candidate_retention", {})
    if not isinstance(retention, dict):
        raise ValueError("research manifest candidate retention must be a mapping")
    build_calibration_result(
        output_root=root,
        config_path=args.config,
        expected_dates=tuple(str(day) for day in manifest["selected_dates" if getattr(args,"bounded_interval",False) else "full_period_dates"]),
        expected_universe=universe,
        revision=args.revision,
        candidate_retention_policy=str(
            retention.get("policy", CANDIDATE_RETENTION_ALL)
        ),
        audit_dates=tuple(str(day) for day in retention.get("audit_dates", ())),
        bounded_interval=getattr(args,"bounded_interval",False),
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
