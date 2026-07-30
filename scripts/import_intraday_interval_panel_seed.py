#!/usr/bin/env python3
"""Import immutable prior panel/label days into a new interval output root."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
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


def import_seed(
    *,
    source_output_root: str | Path,
    target_output_root: str | Path,
    study_config: str | Path,
    interval_contract: str | Path,
    business_revision: str,
) -> dict[str, object]:
    source = Path(source_output_root).expanduser().resolve()
    target = Path(target_output_root).expanduser().resolve()
    if source == target or source in target.parents or target in source.parents:
        raise ValueError("seed source and target roots overlap")
    study = load_formal_study(study_config)
    contract = load_interval_contract(
        interval_contract,
        study_config=study_config,
        evaluation_config=study.evaluation_config,
        registry=study.registry,
        business_revision=business_revision,
    )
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
        or len(source_dates) != 60
        or not set(source_dates).issubset(contract["trading_dates"])
    ):
        raise ValueError("prior interval seed evaluation identity mismatch")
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
                "target_path": str(target_path),
                "target_is_symlink": True,
            }
        artifacts.append(entry)
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "business_revision": business_revision,
        "source_output_root": str(source),
        "target_output_root": str(target),
        "source_evaluation_manifest": {
            "path": str(source_evaluation),
            "sha256": _sha256(source_evaluation),
        },
        "interval_contract": {
            "path": str(Path(interval_contract).expanduser().resolve()),
            "sha256": contract["sha256"],
        },
        "reused_date_count": len(source_dates),
        "reused_dates": list(source_dates),
        "publication_mode": "absolute_symlink_no_clobber",
        "source_artifacts_immutable": True,
        "artifacts": artifacts,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-output-root", type=Path, required=True)
    parser.add_argument("--target-output-root", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--interval-contract", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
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
