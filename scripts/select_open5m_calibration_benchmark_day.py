#!/usr/bin/env python3
"""Select the Open5m calibration benchmark day from lightweight metadata."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Mapping, Sequence

METADATA_FIELDS = ("stock_count", "l1_events", "orders", "trades", "raw_bytes")


def select_benchmark_day(rows: Sequence[Mapping[str, object]]) -> dict[str, object]:
    import numpy as np
    from scipy.stats import rankdata

    if not rows:
        raise ValueError("benchmark metadata must not be empty")
    dates = tuple(str(row.get("date", "")) for row in rows)
    if any(not day for day in dates):
        raise ValueError("benchmark metadata date is incomplete")
    if len(set(dates)) != len(dates):
        raise ValueError("benchmark metadata contains duplicate dates")
    matrix = np.empty((len(rows), len(METADATA_FIELDS)), dtype=np.float64)
    for row_index, row in enumerate(rows):
        if row.get("metadata_complete") is not True:
            raise ValueError(f"benchmark metadata is not complete for {dates[row_index]}")
        for column_index, field in enumerate(METADATA_FIELDS):
            value = row.get(field)
            if value is None:
                raise ValueError(f"benchmark metadata is not complete: {field}")
            try:
                matrix[row_index, column_index] = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"benchmark metadata is not numeric: {field}") from exc
    if not np.isfinite(matrix).all() or np.any(matrix < 0.0):
        raise ValueError("benchmark metadata must be finite and non-negative")
    percentile_ranks = np.column_stack(
        [rankdata(matrix[:, index], method="average") / len(rows) for index in range(len(METADATA_FIELDS))]
    )
    composite = percentile_ranks.mean(axis=1)
    target = 0.75
    selected_index = min(
        range(len(rows)), key=lambda index: (abs(composite[index] - target), dates[index])
    )
    ranked_rows = []
    for index, row in enumerate(rows):
        ranked_rows.append(
            {
                "date": dates[index],
                "metadata": {field: row[field] for field in METADATA_FIELDS},
                "field_ranks": {
                    field: float(percentile_ranks[index, field_index])
                    for field_index, field in enumerate(METADATA_FIELDS)
                },
                "composite_rank": float(composite[index]),
                "absolute_distance_to_target": float(abs(composite[index] - target)),
            }
        )
    return {
        "schema_version": "open5m-calibration-benchmark-day-selection-v1",
        "selection_method": "closest_to_p75_average_true_rank_v1",
        "target_percentile": target,
        "tie_break": "earlier_date",
        "metadata_fields": list(METADATA_FIELDS),
        "eligible_date_count": len(rows),
        "selected_date": dates[selected_index],
        "selected_composite_rank": float(composite[selected_index]),
        "ranked_dates": sorted(ranked_rows, key=lambda row: row["date"]),
    }


def _atomic_write(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def write_selection_evidence(rows: Sequence[Mapping[str, object]], output: Path) -> dict[str, object]:
    evidence = select_benchmark_day(rows)
    _atomic_write(output, evidence)
    return evidence


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    binary = Path(__file__).resolve().parents[1] / ".local-output/native/bin/select_open5m_calibration_benchmark_day"
    if os.name == "nt":
        binary = binary.with_suffix(".exe")
    if binary.is_file():
        return subprocess.run([binary, "--metadata", args.metadata, "--output", args.output]).returncode
    payload = json.loads(args.metadata.read_text(encoding="utf-8"))
    rows = payload.get("dates") if isinstance(payload, Mapping) else payload
    if not isinstance(rows, list):
        raise ValueError("metadata input must be a list or contain a dates list")
    write_selection_evidence(rows, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

