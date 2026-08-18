#!/usr/bin/env python3
"""Write an immutable launch-time memory-capacity preflight artifact."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any, Mapping


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.runtime_resources import runtime_memory_down_throttle


def _read(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise RuntimeError("resource calibration root is not a mapping")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resource-calibration", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--frozen-capacity-bytes", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise RuntimeError("runtime resource adaptation output already exists")
    if len(args.business_revision) != 40 or any(
        char not in "0123456789abcdef" for char in args.business_revision
    ):
        raise RuntimeError("business revision must be a lowercase git SHA")

    payload = runtime_memory_down_throttle(
        _read(args.resource_calibration),
        frozen_capacity_bytes=args.frozen_capacity_bytes,
    )
    payload.update({
        "observed_at_utc": datetime.now(timezone.utc).isoformat(),
        "business_revision": args.business_revision,
        "resource_calibration_sha256": sha256_file(args.resource_calibration),
        "purpose": "prelaunch_performance_admission_and_runtime_lower_bound",
    })
    atomic_write_json(args.output, payload)
    print(json.dumps({
        "status": payload["status"], "mode": payload["mode"],
        "effective_capacity_bytes": payload["effective_capacity_bytes"],
        "binding_constraint": payload["binding_constraint"],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
