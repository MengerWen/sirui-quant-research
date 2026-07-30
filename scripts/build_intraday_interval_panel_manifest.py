#!/usr/bin/env python3
"""Seal a complete interval panel/label tree with per-file SHA-256 evidence."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Mapping, Sequence

import pyarrow.parquet as pq


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = Path(__file__).resolve().parent
SRC = REPO_ROOT / "因子" / "algobench" / "src"
for value in (SCRIPTS_ROOT, SRC):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from algobench.formal_evaluation_specs import (  # noqa: E402
    load_formal_evaluation_specs,
)
from algobench.formal_naming import render_formal_column_for_window  # noqa: E402
from algobench.formal_preregister_loader import (  # noqa: E402
    load_preregister_document,
    select_study_registry,
)
from algobench.formal_study import load_formal_study  # noqa: E402
from intraday_interval_contract import load_interval_contract  # noqa: E402


SCHEMA_VERSION = "formal-intraday-interval-panel-manifest-v1"
EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"
WINDOW_TOKEN = "win_0930_0933"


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


def build_manifest(
    *,
    output_root: str | Path,
    study_config: str | Path,
    interval_contract: str | Path,
    business_revision: str,
) -> dict[str, object]:
    root = Path(output_root).expanduser().resolve()
    study = load_formal_study(study_config)
    contract = load_interval_contract(
        interval_contract,
        study_config=study_config,
        evaluation_config=study.evaluation_config,
        registry=study.registry,
        business_revision=business_revision,
    )
    specs = load_formal_evaluation_specs(study.evaluation_config)
    binding = specs.evaluation(EVALUATION_ID)
    window = specs.factor_windows[binding.factor_window_id]
    label = specs.label_families[binding.label_family_id]
    selection = select_study_registry(load_preregister_document(study.registry))
    columns = [
        render_formal_column_for_window(
            str(record["formal_column"]),
            WINDOW_TOKEN,
        )
        for record in selection.active_records
    ]
    if len(columns) != 165:
        raise ValueError("interval panel requires exactly 165 active factors")
    dates = tuple(str(value) for value in contract["trading_dates"])
    panel_root = root / "panel_win0930_0933" / "shards"
    label_root = (
        root
        / "intraday_labels"
        / "intraday_vwap_0944_0945_from_0933_v1"
        / "shards"
    )
    artifacts: list[dict[str, object]] = []
    panel_rows = 0
    label_rows = 0
    for day in dates:
        panel = panel_root / f"date={day}.parquet"
        telemetry_path = panel_root / f"date={day}.telemetry.json"
        label_path = label_root / f"date={day}.parquet"
        label_manifest_path = label_root / f"date={day}.manifest.json"
        for path in (panel, telemetry_path, label_path, label_manifest_path):
            if not path.is_file():
                raise FileNotFoundError(path)
        telemetry = _load(telemetry_path)
        label_manifest = _load(label_manifest_path)
        schema = pq.read_schema(panel)
        observed_columns = [value for value in schema.names if value in set(columns)]
        if (
            telemetry.get("status") != "success"
            or telemetry.get("date") != day
            or telemetry.get("factor_window_id") != binding.factor_window_id
            or telemetry.get("factor_window_token") != WINDOW_TOKEN
            or telemetry.get("factor_window_spec_hash") != window.spec_hash
            or telemetry.get("formal_columns") != columns
            or observed_columns != columns
            or telemetry.get("panel_parquet_sha256") != _sha256(panel)
            or label_manifest.get("status") != "success"
            or label_manifest.get("date") != day
            or label_manifest.get("label_family_id") != binding.label_family_id
            or label_manifest.get("label_spec_hash") != label.spec_hash
            or label_manifest.get("parquet_sha256") != _sha256(label_path)
        ):
            raise ValueError(f"interval panel or label identity mismatch: {day}")
        panel_count = pq.ParquetFile(panel).metadata.num_rows
        label_count = pq.ParquetFile(label_path).metadata.num_rows
        panel_rows += panel_count
        label_rows += label_count
        artifacts.append(
            {
                "date": day,
                "panel": {
                    "path": str(panel),
                    "sha256": _sha256(panel),
                    "bytes": panel.stat().st_size,
                    "rows": panel_count,
                },
                "panel_telemetry": {
                    "path": str(telemetry_path),
                    "sha256": _sha256(telemetry_path),
                    "bytes": telemetry_path.stat().st_size,
                },
                "label": {
                    "path": str(label_path),
                    "sha256": _sha256(label_path),
                    "bytes": label_path.stat().st_size,
                    "rows": label_count,
                },
                "label_manifest": {
                    "path": str(label_manifest_path),
                    "sha256": _sha256(label_manifest_path),
                    "bytes": label_manifest_path.stat().st_size,
                },
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "business_revision": business_revision,
        "output_root": str(root),
        "interval_contract": {
            "path": str(Path(interval_contract).expanduser().resolve()),
            "sha256": contract["sha256"],
        },
        "evaluation_id": EVALUATION_ID,
        "factor_window_id": binding.factor_window_id,
        "factor_window_token": WINDOW_TOKEN,
        "label_family_id": binding.label_family_id,
        "date_count": len(dates),
        "dates": list(dates),
        "factor_count": len(columns),
        "panel_rows": panel_rows,
        "label_rows": label_rows,
        "artifacts": artifacts,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--interval-contract", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = build_manifest(
        output_root=args.output_root,
        study_config=args.study_config,
        interval_contract=args.interval_contract,
        business_revision=args.business_revision,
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
