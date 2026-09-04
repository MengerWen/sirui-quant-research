#!/usr/bin/env python3
"""Run one fresh 2026-04-01 C7 cold task and write its performance gate."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from collections.abc import Mapping, Sequence

import yaml


DATE = "2026-04-01"
MAX_WALL_SECONDS = 30.0


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, value: Mapping[str, object]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(dict(value), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def evaluate_run(
    *, revision: str, config_path: Path, run_result_path: Path
) -> dict[str, object]:
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(config, Mapping):
        raise ValueError("C7 config must be a mapping")
    result = json.loads(run_result_path.read_text(encoding="utf-8"))
    if not isinstance(result, Mapping):
        raise ValueError("RESULT.json must be an object")
    correctness = result.get("correctness")
    correctness_passed = bool(
        result.get("status") == "complete"
        and result.get("revision") == revision
        and result.get("date") == DATE
        and result.get("date_count") == 1
        and result.get("config_sha256") == _sha256(config_path)
        and isinstance(correctness, Mapping)
        and correctness
        and all(value is True for value in correctness.values())
    )
    wall = float(result.get("cold_end_to_end_wall_seconds", float("inf")))
    performance_passed = correctness_passed and wall <= MAX_WALL_SECONDS
    return {
        "schema_version": "c7-exact-depth-performance-gate-v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "revision": revision,
        "config_sha256": _sha256(config_path),
        "date": DATE,
        "universe": config.get("universe"),
        "resources": config.get("runtime"),
        "run_result_path": str(run_result_path.resolve()),
        "run_wall_seconds": wall,
        "run_result_sha256": _sha256(run_result_path),
        "max_wall_seconds": MAX_WALL_SECONDS,
        "correctness_passed": correctness_passed,
        "performance_passed": performance_passed,
        "status": "awaiting_human_approval" if performance_passed else "performance_blocked",
    }


def run_gate(
    *, expected_revision: str, config: Path, output_root: Path, scratch_root: Path
) -> dict[str, object]:
    cold_output = output_root / "cold_run"
    cold_scratch = scratch_root / "cold_run"
    if cold_output.exists() or cold_scratch.exists():
        raise FileExistsError("performance gate requires fresh cold_run directories")
    scratch_root.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable, "-u", "scripts/run_c7_exact_depth_pattern.py",
        "--config", str(config), "--output-root", str(cold_output),
        "--scratch-root", str(cold_scratch), "--expected-revision", expected_revision,
        "--date", DATE, "--end", DATE,
        "--progress-path", str(cold_output / "progress.json"),
    ]
    completed = subprocess.run(command, check=False)
    result_path = cold_output / "RESULT.json"
    if completed.returncode != 0 or not result_path.is_file():
        gate = {
            "schema_version": "c7-exact-depth-performance-gate-v1",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "revision": expected_revision,
            "config_sha256": _sha256(config), "date": DATE,
            "run_result_path": str(result_path.resolve()),
            "run_wall_seconds": None, "run_result_sha256": None,
            "max_wall_seconds": MAX_WALL_SECONDS,
            "correctness_passed": False, "performance_passed": False,
            "status": "performance_blocked", "runner_exit_code": completed.returncode,
        }
    else:
        gate = evaluate_run(
            revision=expected_revision, config_path=config, run_result_path=result_path
        )
    _write_json(output_root / "PERFORMANCE_GATE.json", gate)
    return gate


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument("--expected-revision", required=True)
    value.add_argument("--config", type=Path, required=True)
    value.add_argument("--output-root", type=Path, required=True)
    value.add_argument("--scratch-root", type=Path, required=True)
    return value


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    gate = run_gate(
        expected_revision=args.expected_revision, config=args.config.resolve(),
        output_root=args.output_root.resolve(), scratch_root=args.scratch_root.resolve(),
    )
    print(json.dumps(gate, ensure_ascii=False, sort_keys=True))
    return 0 if gate["performance_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
