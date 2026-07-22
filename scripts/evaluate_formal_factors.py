#!/usr/bin/env python3
"""Evaluate every formal factor against only its configured label binding."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Mapping, Sequence

import pandas as pd
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
SRC = ALGOBENCH_ROOT / "src"
RESEARCH = ALGOBENCH_ROOT / "research"
for value in (SRC, RESEARCH):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

import factor_lab  # noqa: E402
from algobench.formal_evaluation_specs import (  # noqa: E402
    EvaluationBinding,
    FormalEvaluationSpecs,
    load_formal_evaluation_specs,
)
from algobench.formal_naming import render_formal_column_for_window  # noqa: E402
from algobench.formal_preregister_loader import (  # noqa: E402
    load_preregister_document,
    select_study_registry,
)
from algobench.paths import (  # noqa: E402
    DEFAULT_FORMAL_EVALUATION_CONFIG,
    DEFAULT_FORMAL_FACTOR_PREREGISTER,
    DEFAULT_OUTPUT_ROOT,
)


EVALUATION_SCHEMA_VERSION = "formal-factor-evaluation-v1"
ACTIVE_STATUSES = frozenset({"preregistered", "running", "retained"})


def evaluate_all_bindings(
    *,
    output_root: str | Path,
    evaluation_config: str | Path = DEFAULT_FORMAL_EVALUATION_CONFIG,
    registry_path: str | Path = DEFAULT_FORMAL_FACTOR_PREREGISTER,
    start: str | None = None,
    end: str | None = None,
    groups: int = 40,
    plots: bool = False,
) -> tuple[Path, ...]:
    specs = load_formal_evaluation_specs(evaluation_config)
    written = [
        evaluate_binding(
            binding,
            specs=specs,
            output_root=output_root,
            registry_path=registry_path,
            start=start,
            end=end,
            groups=groups,
            plots=plots,
        )
        for binding in specs.evaluations
    ]
    return tuple(written)


def evaluate_binding(
    binding: EvaluationBinding,
    *,
    specs: FormalEvaluationSpecs,
    output_root: str | Path,
    registry_path: str | Path,
    start: str | None,
    end: str | None,
    groups: int,
    plots: bool,
) -> Path:
    root = Path(output_root)
    window = specs.factor_windows[binding.factor_window_id]
    label_spec = specs.label_families[binding.label_family_id]
    records = _registry_records(registry_path, window.output_token)
    active_columns = [
        str(record["formal_column"])
        for record in records
        if record["status"] in ACTIVE_STATUSES
    ]
    panel = factor_lab.load_formal_panel(
        start=start,
        end=end,
        columns=active_columns,
        output_root=root,
        window_token=window.output_token,
        preregister_path=registry_path,
    )
    if panel.duplicated(["code", "date"]).any():
        raise ValueError("formal evaluation panel has duplicate code-date keys")
    days = tuple(sorted(panel["date"].astype(str).unique()))
    metadata = factor_lab.label_family_metadata(
        binding.label_family_id,
        evaluation_config=specs.source_path,
        output_root=root,
    )
    labels = factor_lab.load_label_family(
        binding.label_family_id,
        days,
        evaluation_config=specs.source_path,
        output_root=root,
    )
    evaluation_root = root / "evaluations" / f"evaluation={binding.evaluation_id}"
    evaluation_root.mkdir(parents=True, exist_ok=True)
    inventory_rows: list[dict[str, object]] = []
    evaluated = 0
    no_values = 0
    for record in records:
        status = str(record["status"])
        identity = {
            "record_id": record["record_id"],
            "specification_id": record["specification_id"],
            "formal_column": record["formal_column"],
            "registry_status": status,
            "status_reason": record.get("status_reason"),
        }
        if status not in ACTIVE_STATUSES:
            inventory_rows.append(
                {**identity, "availability_state": f"registry_{status}"}
            )
            continue
        column = str(record["formal_column"])
        if not panel[column].notna().any():
            no_values += 1
            inventory_rows.append(
                {**identity, "availability_state": "no_valid_values"}
            )
            continue
        factor = panel.loc[:, ["code", "date", column]].rename(
            columns={column: "value"}
        )
        factor_root = evaluation_root / f"factor={record['record_id']}"
        result = factor_lab.evaluate(
            factor,
            name=str(record["record_id"]),
            plots=plots,
            groups=groups,
            save_dir=factor_root / "charts" if plots else None,
            labels=binding.label_family_id,
            evaluation_config=specs.source_path,
            output_root=root,
            label_data=labels,
            label_metadata_value=metadata,
        )
        _write_result_tables(result, factor_root)
        evaluated += 1
        inventory_rows.append({**identity, "availability_state": "evaluated"})

    inventory = pd.DataFrame(inventory_rows)
    _atomic_write_parquet(inventory, evaluation_root / "factor_inventory.parquet")
    manifest_path = evaluation_root / "manifest.json"
    payload = {
        "schema_version": EVALUATION_SCHEMA_VERSION,
        "revision": _git_revision(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "date_range": {"start": start, "end": end, "observed_days": list(days)},
        "evaluation_id": binding.evaluation_id,
        "factor_window_id": window.window_id,
        "factor_window_token": window.output_token,
        "factor_window_spec_hash": window.spec_hash,
        "label_family_id": label_spec.family_id,
        "label_spec_hash": label_spec.spec_hash,
        "evaluation_config_hash": specs.config_hash,
        "registry_hash": _sha256_file(Path(registry_path)),
        "panel_rows": int(len(panel)),
        "label_rows": int(len(labels)),
        "factor_records": int(len(records)),
        "evaluated_factors": evaluated,
        "no_valid_value_factors": no_values,
        "research_result_thresholds_applied": False,
    }
    _atomic_write_json(payload, manifest_path)
    return manifest_path


def _registry_records(
    registry_path: str | Path,
    window_token: str,
) -> list[dict[str, object]]:
    document = load_preregister_document(registry_path)
    if document.get("study_exclusions"):
        rows = list(select_study_registry(document).active_records)
    else:
        rows = document.get("records") if isinstance(document, Mapping) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("formal preregister records are unavailable")
    records: list[dict[str, object]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("formal preregister record must be a mapping")
        required = ("record_id", "specification_id", "formal_column", "status")
        missing = [key for key in required if not str(row.get(key, ""))]
        if missing:
            raise ValueError(f"formal preregister record is missing fields: {missing}")
        records.append(
            {
                "record_id": str(row["record_id"]),
                "specification_id": str(row["specification_id"]),
                "formal_column": render_formal_column_for_window(
                    str(row["formal_column"]), window_token
                ),
                "status": str(row["status"]),
                "status_reason": row.get("status_reason"),
            }
        )
    if len({row["record_id"] for row in records}) != len(records):
        raise ValueError("formal preregister record_id values must be unique")
    if len({row["formal_column"] for row in records}) != len(records):
        raise ValueError("formal preregister formal_column values must be unique")
    return records


def _write_result_tables(
    result: Mapping[str, pd.DataFrame],
    root: Path,
) -> None:
    for name in (
        "summary",
        "daily",
        "weekly",
        "groups",
        "bins",
        "diagnostics",
        "availability",
    ):
        frame = result.get(name)
        if not isinstance(frame, pd.DataFrame):
            raise ValueError(f"factor evaluation result is missing table {name!r}")
        _atomic_write_parquet(frame.reset_index(), root / f"{name}.parquet")


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_parquet(temporary, index=False)
    temporary.replace(path)


def _atomic_write_json(payload: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_revision() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument(
        "--evaluation-config",
        type=Path,
        default=DEFAULT_FORMAL_EVALUATION_CONFIG,
    )
    parser.add_argument(
        "--registry", type=Path, default=DEFAULT_FORMAL_FACTOR_PREREGISTER
    )
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--groups", type=int, default=40)
    parser.add_argument("--plots", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        manifests = evaluate_all_bindings(
            output_root=args.output_root,
            evaluation_config=args.evaluation_config,
            registry_path=args.registry,
            start=args.start,
            end=args.end,
            groups=args.groups,
            plots=args.plots,
        )
    except (OSError, KeyError, RuntimeError, TypeError, ValueError, yaml.YAMLError) as exc:
        print(f"formal evaluation failed: {exc}", file=sys.stderr)
        return 1
    for path in manifests:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
