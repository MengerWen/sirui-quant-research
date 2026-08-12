"""Shared CLI and atomic progress primitives for formal ML stages."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import time
from typing import Any, Mapping

try:
    import resource
except ImportError:  # pragma: no cover - Windows-only test/import compatibility.
    resource = None  # type: ignore[assignment]

from .artifacts import atomic_write_json
from .contracts import ContractError
from .orchestration import load_stage_context


def add_common_stage_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--stage-context", type=Path, required=True)


def load_virtual_stage_context(path: Path, *, stage: str) -> dict[str, Any]:
    return load_stage_context(path, expected_stage=stage)


def parent_path(context: Mapping[str, Any], role: str) -> Path:
    matches = [item for item in context["parents"] if item["role"] == role]
    if len(matches) != 1:
        raise ContractError(f"stage requires exactly one parent artifact role: {role}")
    return Path(matches[0]["virtual_path"])


def capability_path(context: Mapping[str, Any], role: str) -> Path:
    matches = [item for item in context["capability_mounts"] if item["role"] == role]
    if len(matches) != 1:
        raise ContractError(f"stage requires exactly one capability role: {role}")
    return Path(matches[0]["virtual_path"])


class Progress:
    """Monotone, atomic progress writer matching PLAN section 16.6."""

    def __init__(self, context: Mapping[str, Any], *, total_units: int) -> None:
        if total_units < 0:
            raise ContractError("total_units must be non-negative")
        self.context = context
        self.path = Path("/work/progress") / f"{context['stage']}.json"
        self.total_units = total_units
        self.sequence = 0
        self.started = datetime.now(timezone.utc).isoformat()
        self.started_cpu = time.process_time()
        self.update(status="running", completed_units=0)

    def update(
        self,
        *,
        status: str,
        completed_units: int,
        active_units: list[Mapping[str, Any]] | None = None,
        last_completed_artifact: str | None = None,
        error_code: str | None = None,
    ) -> None:
        if status not in {"pending", "running", "complete", "failed"}:
            raise ContractError("invalid progress status")
        if not 0 <= completed_units <= self.total_units:
            raise ContractError("invalid completed_units")
        self.sequence += 1
        usage = resource.getrusage(resource.RUSAGE_SELF) if resource is not None else None
        output_root = Path("/work/output")
        output_bytes = sum(item.stat().st_size for item in output_root.rglob("*") if item.is_file()) if output_root.exists() else 0
        payload = {
            "run_id": self.context["run_id"], "stage": self.context["stage"], "status": status,
            "progress_seq": self.sequence, "started_at_utc": self.started,
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            "completed_units": completed_units, "total_units": self.total_units,
            "active_units": list(active_units or []), "last_completed_artifact": last_completed_artifact,
            "cpu_seconds": max(0.0, time.process_time() - self.started_cpu),
            "rss_bytes": 0 if usage is None else int(usage.ru_maxrss) * (1024 if os.name != "darwin" else 1),
            "output_bytes": output_bytes, "error_code": error_code,
        }
        atomic_write_json(self.path, payload)
