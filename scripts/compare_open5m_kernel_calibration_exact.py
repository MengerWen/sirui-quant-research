#!/usr/bin/env python3
"""Verify exact business equivalence between two one-day calibration runs."""

from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import tarfile
import time
from typing import Any

import pandas as pd


NON_BUSINESS_SUMMARY_COLUMNS = frozenset(
    {
        "fragment_sha256",
        "fragment_logical_fingerprint",
        "fragment_logical_fingerprint_kind",
        "fragment_bytes",
        "metrics_json",
        "input_identity",
    }
)
RECEIPT_IDENTITY_FIELDS = (
    "date",
    "config_hash",
    "source_universe_sha256",
    "stock_day_count",
    "candidate_edge_count",
    "candidate_columns",
)


def _load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"expected a JSON object: {path}")
    return payload


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compare_runs(
    baseline_root: Path,
    current_root: Path,
    *,
    date: str,
    result_path: Path,
    progress_path: Path,
) -> dict[str, Any]:
    started = time.perf_counter()
    receipt_relative = Path("completed_dates") / f"date={date}.json"
    baseline_receipt = _load_json(baseline_root / receipt_relative)
    current_receipt = _load_json(current_root / receipt_relative)
    for field in RECEIPT_IDENTITY_FIELDS:
        if baseline_receipt[field] != current_receipt[field]:
            raise AssertionError(
                f"receipt mismatch for {field}: "
                f"{baseline_receipt[field]!r} != {current_receipt[field]!r}"
            )

    baseline_universe = pd.read_parquet(baseline_root / "SOURCE_UNIVERSE.parquet")
    current_universe = pd.read_parquet(current_root / "SOURCE_UNIVERSE.parquet")
    pd.testing.assert_frame_equal(
        baseline_universe,
        current_universe,
        check_exact=True,
    )

    baseline_date = pd.read_parquet(Path(baseline_receipt["date_median_path"]))
    current_date = pd.read_parquet(Path(current_receipt["date_median_path"]))
    pd.testing.assert_frame_equal(baseline_date, current_date, check_exact=True)

    baseline_summary = (
        pd.read_parquet(Path(baseline_receipt["summary_path"]))
        .sort_values(["date", "code"])
        .reset_index(drop=True)
    )
    current_summary = (
        pd.read_parquet(Path(current_receipt["summary_path"]))
        .sort_values(["date", "code"])
        .reset_index(drop=True)
    )
    business_columns = [
        column
        for column in baseline_summary.columns
        if column not in NON_BUSINESS_SUMMARY_COLUMNS
    ]
    current_business_columns = [
        column
        for column in current_summary.columns
        if column not in NON_BUSINESS_SUMMARY_COLUMNS
    ]
    if business_columns != current_business_columns:
        raise AssertionError("stock-day business summary columns changed")
    pd.testing.assert_frame_equal(
        baseline_summary.loc[:, business_columns],
        current_summary.loc[:, business_columns],
        check_exact=True,
    )

    input_identity_matches = int(
        (
            baseline_summary["input_identity"]
            == current_summary["input_identity"]
        ).sum()
    )
    baseline_archive_retained = bool(
        baseline_receipt.get(
            "archive_retained",
            baseline_receipt.get("archive_path"),
        )
    )
    current_archive_retained = bool(
        current_receipt.get(
            "archive_retained",
            current_receipt.get("archive_path"),
        )
    )
    candidate_rows = 0
    candidate_members = 0
    baseline_archive_sha256: str | None = None
    current_archive_sha256: str | None = None
    if baseline_archive_retained and current_archive_retained:
        baseline_archive_path = Path(baseline_receipt["archive_path"])
        current_archive_path = Path(current_receipt["archive_path"])
        with (
            tarfile.open(baseline_archive_path, "r:") as baseline_archive,
            tarfile.open(current_archive_path, "r:") as current_archive,
        ):
            baseline_members = [
                member for member in baseline_archive.getmembers() if member.isfile()
            ]
            current_members = [
                member for member in current_archive.getmembers() if member.isfile()
            ]
            if [member.name for member in baseline_members] != [
                member.name for member in current_members
            ]:
                raise AssertionError("candidate archive member identities changed")
            for index, (baseline_member, current_member) in enumerate(
                zip(baseline_members, current_members, strict=True),
                start=1,
            ):
                baseline_stream = baseline_archive.extractfile(baseline_member)
                current_stream = current_archive.extractfile(current_member)
                if baseline_stream is None or current_stream is None:
                    raise AssertionError(
                        f"candidate member unavailable: {baseline_member.name}"
                    )
                baseline_frame = pd.read_parquet(BytesIO(baseline_stream.read()))
                current_frame = pd.read_parquet(BytesIO(current_stream.read()))
                pd.testing.assert_frame_equal(
                    baseline_frame,
                    current_frame,
                    check_exact=True,
                )
                candidate_rows += len(baseline_frame)
                if index % 100 == 0:
                    _write_json(
                        progress_path,
                        {
                            "members_compared": index,
                            "candidate_rows_compared": candidate_rows,
                        },
                    )
        candidate_members = len(baseline_members)
        baseline_archive_sha256 = _sha256(baseline_archive_path)
        current_archive_sha256 = _sha256(current_archive_path)
        status = "exact_business_equivalence"
    else:
        status = "exact_sufficient_statistics_equivalence"

    payload = {
        "schema_version": "open5m-kernel-calibration-exact-comparison-v1",
        "status": status,
        "date": date,
        "baseline_revision": baseline_receipt["revision"],
        "current_revision": current_receipt["revision"],
        "baseline_root": str(baseline_root),
        "current_root": str(current_root),
        "source_universe_rows": len(baseline_universe),
        "stock_day_summary_rows": len(baseline_summary),
        "stock_day_business_columns": business_columns,
        "candidate_archive_members": candidate_members,
        "candidate_rows_compared": candidate_rows,
        "candidate_rows_fingerprint_verified": int(
            current_receipt["candidate_edge_count"]
            if set(
                current_summary.get(
                    "fragment_logical_fingerprint_kind",
                    pd.Series("candidate_rows_v1", index=current_summary.index),
                ).astype(str)
            ) == {"candidate_rows_v1"}
            else 0
        ),
        "sufficient_statistics_fingerprint_verified": int(
            len(current_summary)
            if "sufficient_histograms_v1"
            in set(
                current_summary.get(
                    "fragment_logical_fingerprint_kind",
                    pd.Series("candidate_rows_v1", index=current_summary.index),
                ).astype(str)
            )
            else 0
        ),
        "candidate_columns": current_receipt["candidate_columns"],
        "date_median_columns": list(current_date.columns),
        "input_identity_matches": input_identity_matches,
        "input_identity_rows": len(baseline_summary),
        "input_identity_is_query_execution_evidence": True,
        "baseline_archive_retained": baseline_archive_retained,
        "current_archive_retained": current_archive_retained,
        "baseline_archive_sha256": baseline_archive_sha256,
        "current_archive_sha256": current_archive_sha256,
        "physical_archive_hash_expected_to_differ_by_revision_metadata": (
            baseline_archive_retained and current_archive_retained
        ),
        "elapsed_seconds": time.perf_counter() - started,
    }
    _write_json(result_path, payload)
    _write_json(
        progress_path,
        {
            "status": "complete",
            "members_compared": candidate_members,
            "candidate_rows_compared": candidate_rows,
        },
    )
    return payload


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline_root", type=Path)
    parser.add_argument("current_root", type=Path)
    parser.add_argument("--date", required=True)
    parser.add_argument("--result", type=Path)
    parser.add_argument("--progress", type=Path)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    current_root = args.current_root.expanduser().resolve()
    result_path = args.result or current_root / "EXACT_COMPARISON.json"
    progress_path = args.progress or current_root / "comparison_progress.json"
    payload = compare_runs(
        args.baseline_root.expanduser().resolve(),
        current_root,
        date=args.date,
        result_path=result_path.expanduser().resolve(),
        progress_path=progress_path.expanduser().resolve(),
    )
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
