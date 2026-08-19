#!/usr/bin/env python3
"""Resume a formal Development with an explicitly audited operational overlay."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
from typing import Any, Mapping


HEX40 = re.compile(r"[0-9a-f]{40}")
APPROVED_OPERATIONAL_PATHS = frozenset({
    "scripts/run_intraday_ml_development.py",
    "scripts/run_intraday_ml_development_controller.py",
    "scripts/run_intraday_ml_development_operational_recovery.py",
    "因子/algobench/src/algobench/ml/autoencoders.py",
    "因子/algobench/src/algobench/ml/attribution.py",
    "因子/algobench/src/algobench/ml/development_dag.py",
    "因子/algobench/src/algobench/ml/predictive_execution_v2.py",
    "因子/algobench/src/algobench/ml/resource_scheduler.py",
    "因子/algobench/src/algobench/ml/stage_runtime.py",
    "因子/algobench/tests/test_intraday_ml_autoencoders.py",
    "因子/algobench/tests/test_intraday_ml_development_dag_closure.py",
    "因子/algobench/tests/test_intraday_ml_portfolio_attribution.py",
    "因子/algobench/tests/test_intraday_ml_formal_development_controller.py",
    "因子/algobench/tests/test_intraday_ml_resource_scheduler.py",
    "因子/algobench/tests/test_intraday_ml_stage_runtime.py",
})
SUPPORTED_OVERLAY_STAGES = frozenset({
    "autoencoder", "attribution", "development_review",
    "development_result_build", "development_validate",
})


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ("git", "-c", "core.quotePath=false", *args),
        cwd=root, check=True, text=True, encoding="utf-8",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    return completed.stdout.strip()


def _load_controller(path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(
        "mlnorf_operational_recovery", path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load Development controller module")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controller-contract", type=Path, required=True)
    parser.add_argument("--business-root", type=Path, required=True)
    parser.add_argument("--formal-revision", required=True)
    parser.add_argument("--overlay-root", type=Path, required=True)
    parser.add_argument("--overlay-revision", required=True)
    parser.add_argument("--overlay-stage", action="append", required=True)
    parser.add_argument("--recovery-artifact", type=Path, required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--attribution-recovery-lanes", type=Path)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if not HEX40.fullmatch(args.formal_revision):
        raise RuntimeError("formal revision must be a full SHA-1")
    if not HEX40.fullmatch(args.overlay_revision):
        raise RuntimeError("overlay revision must be a full SHA-1")
    business_root = args.business_root.resolve()
    overlay_root = args.overlay_root.resolve()
    if _git(business_root, "rev-parse", "HEAD") != args.formal_revision:
        raise RuntimeError("formal business checkout revision differs")
    if _git(overlay_root, "rev-parse", "HEAD") != args.overlay_revision:
        raise RuntimeError("operational overlay checkout revision differs")
    if _git(business_root, "status", "--porcelain=v1"):
        raise RuntimeError("formal business checkout is dirty")
    if _git(overlay_root, "status", "--porcelain=v1"):
        raise RuntimeError("operational overlay checkout is dirty")
    changed_paths = frozenset(filter(None, _git(
        overlay_root, "diff", "--name-only",
        f"{args.formal_revision}..{args.overlay_revision}",
    ).splitlines()))
    disallowed = changed_paths - APPROVED_OPERATIONAL_PATHS
    if disallowed:
        raise RuntimeError(
            f"operational overlay changes non-approved paths: {sorted(disallowed)}"
        )

    controller_path = (
        overlay_root / "scripts/run_intraday_ml_development_controller.py"
    )
    module = _load_controller(controller_path)
    contract: Mapping[str, Any] = json.loads(
        args.controller_contract.read_text(encoding="utf-8")
    )
    if contract.get("business_revision") != args.formal_revision:
        raise RuntimeError("controller contract formal revision differs")
    overlay_stages = frozenset(args.overlay_stage)
    unknown_stages = overlay_stages - SUPPORTED_OVERLAY_STAGES
    if unknown_stages:
        raise RuntimeError(f"unknown operational overlay stages: {sorted(unknown_stages)}")
    attribution_recovery_lanes = (
        args.attribution_recovery_lanes.resolve()
        if args.attribution_recovery_lanes is not None else None
    )
    if "attribution" in overlay_stages:
        if attribution_recovery_lanes is None:
            raise RuntimeError("attribution recovery lanes are required")
        required = (
            attribution_recovery_lanes / "gpu.json",
            attribution_recovery_lanes / "gpu" / "DEVELOPMENT_RESULT.json",
        )
        if not all(path.is_file() for path in required):
            raise RuntimeError("attribution recovery GPU lane is incomplete")

    original_render = module.render_stage_business_launcher

    def render_with_overlay(
        context: Mapping[str, Any], *, context_path: str | Path,
        repo_root: str = str(business_root),
    ) -> str:
        del repo_root
        stage = str(context.get("stage", ""))
        selected_root = overlay_root if stage in overlay_stages else business_root
        launcher = original_render(
            context, context_path=context_path, repo_root=str(selected_root),
        )
        if stage not in overlay_stages:
            return launcher
        frozen_check = 'test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"'
        overlay_check = "\n".join((
            f'test "$(git rev-parse HEAD)" = "{args.overlay_revision}"',
            f'test "$EXPECTED_REVISION" = "{args.formal_revision}"',
        ))
        if launcher.count(frozen_check) != 1:
            raise RuntimeError("cannot replace frozen launcher revision assertion")
        launcher = launcher.replace(frozen_check, overlay_check)
        if stage == "attribution":
            recovery_mount = "/app/recovery/attribution_lanes"
            chdir = "    --chdir \\\n"
            injection = "".join((
                "    --dir \\\n    /app/recovery \\\n",
                "    --ro-bind \\\n",
                f"    {shlex.quote(str(attribution_recovery_lanes))} \\\n",
                f"    {recovery_mount} \\\n",
                "    --setenv \\\n",
                "    ALGOBENCH_ML_ATTRIBUTION_RECOVERY_LANES_ROOT \\\n",
                f"    {recovery_mount} \\\n",
            ))
            if launcher.count(chdir) != 1:
                raise RuntimeError("cannot inject attribution recovery mount")
            launcher = launcher.replace(chdir, injection + chdir)
        return launcher

    module.ROOT = business_root
    module.render_stage_business_launcher = render_with_overlay
    args.recovery_artifact.parent.mkdir(parents=True, exist_ok=True)
    module.atomic_write_json(args.recovery_artifact, {
        "schema_version": "intraday_ml_operational_stage_overlay_v1",
        "status": "authorized_for_operational_recovery",
        "study_id": contract["study_id"],
        "formal_business_revision": args.formal_revision,
        "operational_overlay_revision": args.overlay_revision,
        "overlay_stages": sorted(overlay_stages),
        "changed_paths": sorted(changed_paths),
        "approved_operational_paths": sorted(APPROVED_OPERATIONAL_PATHS),
        "scientific_identity_rewritten": False,
        "scientific_candidate_or_numerical_change": False,
        "formal_task_producer_revision_preserved": True,
        "reused_attribution_gpu_lane": (
            None if attribution_recovery_lanes is None
            else str(attribution_recovery_lanes)
        ),
        "reason": args.reason,
        "recorded_at_utc": datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
    })
    sys.argv = [
        str(controller_path),
        "--controller-contract", str(args.controller_contract),
    ]
    try:
        return int(module.main())
    except (module.ContractError, OSError, ValueError, KeyError) as exc:
        module._record_controller_failure(args.controller_contract, exc)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
