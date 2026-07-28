#!/usr/bin/env python3
"""Record fail-closed evidence for the three formal evaluation stages."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid


SCHEMA_VERSION = "intraday_evaluation_stages_v1"
STAGES = ("panel_labels", "factor_evaluation", "output_validation")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_sha256(root: Path) -> str:
    if root.is_file():
        return _sha256(root)
    if not root.is_dir():
        raise FileNotFoundError(root)
    digest = hashlib.sha256()
    for path in sorted(value for value in root.rglob("*") if value.is_file()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(_sha256(path).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _load(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("stage ledger must be a JSON object")
    return payload


def _write(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _input_identity(args: argparse.Namespace) -> dict[str, str]:
    return {
        "business_revision": args.business_revision,
        "study_config_sha256": _sha256(args.study_config),
        "evaluation_config_sha256": _sha256(args.evaluation_config),
        "registry_sha256": _sha256(args.registry),
        "frozen_parameters_sha256": _tree_sha256(
            args.frozen_parameters_root
        ),
    }


def _output_inventory(
    root: Path,
    patterns: Sequence[str],
) -> tuple[list[dict[str, Any]], str]:
    records: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for pattern in patterns:
        for path in sorted(root.glob(pattern)):
            if not path.is_file() or path in seen:
                continue
            seen.add(path)
            records.append(
                {
                    "relative_path": path.relative_to(root).as_posix(),
                    "bytes": int(path.stat().st_size),
                    "sha256": _sha256(path),
                }
            )
    identity = hashlib.sha256(
        json.dumps(
            records,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return records, identity


def record_begin(args: argparse.Namespace) -> dict[str, Any]:
    ledger_path = args.ledger.resolve()
    stage_index = STAGES.index(args.stage)
    if ledger_path.exists():
        ledger = _load(ledger_path)
    else:
        if stage_index != 0:
            raise ValueError("the first recorded stage must be panel_labels")
        ledger = {
            "schema_version": SCHEMA_VERSION,
            "status": "running",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "stage_order": list(STAGES),
            "stages": {},
        }
    stages = ledger.get("stages")
    if (
        ledger.get("schema_version") != SCHEMA_VERSION
        or not isinstance(stages, dict)
        or args.stage in stages
    ):
        raise ValueError("stage ledger state is invalid for begin")
    for prior in STAGES[:stage_index]:
        record = stages.get(prior)
        if (
            not isinstance(record, Mapping)
            or record.get("status") != "completed"
            or record.get("exit_code") != 0
        ):
            raise ValueError(f"prior stage has not passed: {prior}")
    identity = _input_identity(args)
    prior_identities = {
        json.dumps(
            value.get("input_identity"),
            sort_keys=True,
            separators=(",", ":"),
        )
        for value in stages.values()
        if isinstance(value, Mapping)
    }
    if prior_identities and prior_identities != {
        json.dumps(identity, sort_keys=True, separators=(",", ":"))
    }:
        raise ValueError("evaluation stage input identity changed")
    stages[args.stage] = {
        "status": "running",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "ended_at": None,
        "exit_code": None,
        "guard_pointer": str(args.guard_pointer.resolve()),
        "input_identity": identity,
        "output_inventory": [],
        "output_manifest_sha256": None,
    }
    _write(ledger_path, ledger)
    return ledger


def record_end(args: argparse.Namespace) -> dict[str, Any]:
    ledger_path = args.ledger.resolve()
    ledger = _load(ledger_path)
    stages = ledger.get("stages")
    record = stages.get(args.stage) if isinstance(stages, dict) else None
    if (
        ledger.get("schema_version") != SCHEMA_VERSION
        or not isinstance(record, dict)
        or record.get("status") != "running"
        or record.get("input_identity") != _input_identity(args)
        or record.get("guard_pointer") != str(args.guard_pointer.resolve())
    ):
        raise ValueError("stage ledger state is invalid for end")
    inventory, output_hash = _output_inventory(
        args.output_root.resolve(),
        args.include_glob,
    )
    exit_code = int(args.exit_code)
    failures: list[str] = []
    if exit_code != 0:
        failures.append(f"nonzero_exit:{exit_code}")
    if exit_code == 0 and not inventory:
        failures.append("empty_output_inventory")
    if args.stage == "output_validation" and exit_code == 0:
        validation_path = (
            args.output_root.resolve() / "INTRADAY_VALIDATION.json"
        )
        validation = (
            _load(validation_path) if validation_path.is_file() else {}
        )
        if validation.get("status") != "complete":
            failures.append("validation_status_not_complete")
    record.update(
        {
            "status": "completed" if not failures else "failed",
            "ended_at": datetime.now(timezone.utc).isoformat(),
            "exit_code": exit_code,
            "failures": failures,
            "output_inventory": inventory,
            "output_manifest_sha256": output_hash,
        }
    )
    if failures:
        ledger["status"] = "failed"
    elif args.stage == STAGES[-1]:
        ledger["status"] = "completed"
        ledger["completed_at"] = datetime.now(timezone.utc).isoformat()
    else:
        ledger["status"] = "running"
    _write(ledger_path, ledger)
    return ledger


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", choices=("begin", "end"), required=True)
    parser.add_argument("--stage", choices=STAGES, required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--evaluation-config", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--frozen-parameters-root", type=Path, required=True)
    parser.add_argument("--guard-pointer", type=Path, required=True)
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--include-glob", action="append", default=[])
    parser.add_argument("--exit-code", type=int)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.event == "begin":
        payload = record_begin(args)
    else:
        if (
            args.output_root is None
            or args.exit_code is None
            or not args.include_glob
        ):
            raise ValueError(
                "end requires output-root, include-glob, and exit-code"
            )
        payload = record_end(args)
    print(
        json.dumps(
            {
                "status": payload["status"],
                "stage": args.stage,
                "event": args.event,
            },
            sort_keys=True,
        )
    )
    stage = payload["stages"][args.stage]
    return 0 if stage["status"] != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
