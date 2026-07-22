#!/usr/bin/env python3
"""Validate, enumerate, and seal the frozen 2026Q2 formal study."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_evaluation_specs import load_formal_evaluation_specs  # noqa: E402
from algobench.formal_preregister_loader import (  # noqa: E402
    apply_study_exclusions,
    load_preregister_document,
    select_study_registry,
)
from algobench.formal_study import (  # noqa: E402
    completion_payload,
    load_formal_study,
)
from algobench.paths import formal_panel_root  # noqa: E402


DEFAULT_STUDY_CONFIG = (
    REPO_ROOT / "因子" / "algobench" / "configs" / "formal_logic_eval_2026q2.yaml"
)
L2_GATEWAY = REPO_ROOT / "lv2_snapshot_workspace" / "src" / "snapshot" / "io.py"


def file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def git_revision() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def preflight_payload(study_config: str | Path, output_root: str | Path) -> dict[str, object]:
    config = load_formal_study(study_config)
    document = load_preregister_document(config.registry)
    selection = select_study_registry(document)
    document = apply_study_exclusions(document)
    records = document.get("records")
    if not isinstance(records, list) or not records:
        raise ValueError("effective Q2 preregister has no factor records")
    if not L2_GATEWAY.is_file():
        raise FileNotFoundError(L2_GATEWAY)
    root = Path(output_root).expanduser().resolve()
    if root == REPO_ROOT or REPO_ROOT in root.parents:
        raise ValueError("study output root must be outside the repository")
    effective_registry = json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return {
        "schema_version": "formal-logic-study-preflight-v1",
        "study_id": config.study_id,
        "revision": git_revision(),
        "output_root": str(root),
        "study_config": str(config.source_path),
        "study_config_hash": config.config_hash,
        "evaluation_config_hash": file_sha256(config.evaluation_config),
        "formal_label_config_hash": file_sha256(config.formal_label_config),
        "registry_overlay_hash": file_sha256(config.registry),
        "effective_registry_hash": hashlib.sha256(effective_registry).hexdigest(),
        "factor_records": len(records),
        "base_active_factor_records": len(selection.base_active_records),
        "study_active_factor_records": len(selection.active_records),
        "study_excluded_factor_records": len(selection.excluded_records),
        "study_exclusions": {
            "base_factor_ids": list(selection.excluded_base_factor_ids),
            "record_ids": list(selection.excluded_record_ids),
            "reason": selection.exclusion_reason,
        },
        "evaluation_ids": list(config.evaluation_ids),
        "l2_gateway": str(L2_GATEWAY),
        "automatic_retain_reject": False,
        "return_labels_read_during_calibration": False,
    }


def completed_panel_dates(
    study_config: str | Path,
    output_root: str | Path,
) -> tuple[str, ...]:
    config = load_formal_study(study_config)
    specs = load_formal_evaluation_specs(config.evaluation_config)
    dates_by_window: dict[str, set[str]] = {}
    for evaluation_id in config.evaluation_ids:
        binding = specs.evaluation(evaluation_id)
        window = specs.factor_windows[binding.factor_window_id]
        shard_root = formal_panel_root(
            output_root, window_token=window.output_token
        ) / "shards"
        dates = {
            path.stem.removeprefix("date=")
            for path in shard_root.glob("date=*.parquet")
        }
        dates = {
            day
            for day in dates
            if config.evaluation.start <= day <= config.evaluation.end
        }
        if not dates:
            raise FileNotFoundError(
                f"no completed evaluation panel shards for {window.window_id}"
            )
        dates_by_window[window.window_id] = dates
    values = tuple(dates_by_window.values())
    if any(value != values[0] for value in values[1:]):
        detail = {key: sorted(value) for key, value in dates_by_window.items()}
        raise ValueError(f"formal windows have different completed dates: {detail}")
    return tuple(sorted(values[0]))


def seal_study(
    study_config: str | Path,
    output_root: str | Path,
    *,
    revision: str | None = None,
) -> dict[str, object]:
    config = load_formal_study(study_config)
    root = Path(output_root).expanduser().resolve()
    manifests = {
        evaluation_id: str(
            root / "evaluations" / f"evaluation={evaluation_id}" / "manifest.json"
        )
        for evaluation_id in config.evaluation_ids
    }
    for evaluation_id, path in manifests.items():
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if payload.get("evaluation_id") != evaluation_id:
            raise ValueError(f"evaluation manifest identity mismatch: {path}")
        if payload.get("research_result_thresholds_applied") is not False:
            raise ValueError(f"evaluation manifest contains research thresholds: {path}")
    dates = completed_panel_dates(config.source_path, root)
    payload = completion_payload(
        config,
        revision=revision or git_revision(),
        evaluation_manifests=manifests,
    )
    payload["evaluation_dates"] = list(dates)
    payload["artifact_manifest_hashes"] = {
        key: file_sha256(path) for key, path in manifests.items()
    }
    return payload


def atomic_write_json(payload: Mapping[str, object], path: str | Path) -> Path:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(target)
    return target


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "dates", "complete"))
    parser.add_argument("--study-config", type=Path, default=DEFAULT_STUDY_CONFIG)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--revision")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "preflight":
        payload = preflight_payload(args.study_config, args.output_root)
        if args.json_output is not None:
            atomic_write_json(payload, args.json_output)
        print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
        return 0
    if args.command == "dates":
        for day in completed_panel_dates(args.study_config, args.output_root):
            print(day)
        return 0
    payload = seal_study(
        args.study_config,
        args.output_root,
        revision=args.revision,
    )
    target = args.json_output or (args.output_root / "STUDY_COMPLETE.json")
    written = atomic_write_json(payload, target)
    print(json.dumps({"completion_path": str(written)}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
