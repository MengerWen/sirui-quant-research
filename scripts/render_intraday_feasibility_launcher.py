#!/usr/bin/env python3
"""Render one exact, shell-safe guarded launcher for an intraday study."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path, PurePosixPath
import re
import shlex
from typing import Sequence

import yaml

TASK_NAMES = (
    "canary_select",
    "canary",
    "single_day_sweep",
    "five_day_calibration",
    "single_day_fixed_policy",
    "five_day_kernel_calibration",
    "frozen_single_day",
    "evaluation_smoke",
    "evaluation_single_day_full",
    "evaluation_full",
)
MODES = ("bounded_debug", "sufficient_stream")
REVISION_PATTERN = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True)
class LauncherContract:
    task_name: str
    business_revision: str
    server_repo_path: str
    output_root: str
    persistent_scratch_root: str
    hot_scratch_root: str
    study_config: str
    start: str
    end: str
    mode: str
    build_labels: bool
    canary_manifest: str | None = None
    frozen_parameters_root: str | None = None
    runtime_cache_root: str | None = None

    def validate(self) -> None:
        if self.task_name not in TASK_NAMES:
            raise ValueError(f"unsupported task_name: {self.task_name!r}")
        if not REVISION_PATTERN.fullmatch(self.business_revision):
            raise ValueError("business_revision must be a full lowercase Git SHA")
        for name, value in (
            ("server_repo_path", self.server_repo_path),
            ("output_root", self.output_root),
            ("persistent_scratch_root", self.persistent_scratch_root),
            ("hot_scratch_root", self.hot_scratch_root),
            *(
                (("runtime_cache_root", self.runtime_cache_root),)
                if self.runtime_cache_root
                else ()
            ),
        ):
            if not PurePosixPath(value).is_absolute() or "\n" in value:
                raise ValueError(f"{name} must be an absolute POSIX path")
        roots = {
            self.output_root,
            self.persistent_scratch_root,
            self.hot_scratch_root,
        }
        if len(roots) != 3:
            raise ValueError("output and scratch roots must be distinct")
        start = date.fromisoformat(self.start)
        end = date.fromisoformat(self.end)
        if start > end:
            raise ValueError("start must not be after end")
        if self.mode not in MODES:
            raise ValueError(f"unsupported mode: {self.mode!r}")
        if self.task_name in {"canary", "evaluation_smoke"} and not (
            self.canary_manifest
        ):
            raise ValueError(f"{self.task_name} requires --canary-manifest")
        if self.task_name == "evaluation_smoke":
            if start != end:
                raise ValueError("evaluation_smoke requires exactly one day")
            if not self.build_labels:
                raise ValueError("evaluation_smoke requires --build-labels")
        if self.task_name == "evaluation_single_day_full":
            if start != end:
                raise ValueError(
                    "evaluation_single_day_full requires exactly one day"
                )
            if not self.build_labels:
                raise ValueError(
                    "evaluation_single_day_full requires --build-labels"
                )
        if self.task_name in {
            "frozen_single_day",
            "evaluation_smoke",
            "evaluation_single_day_full",
            "evaluation_full",
        } and not self.frozen_parameters_root:
            raise ValueError(f"{self.task_name} requires --frozen-parameters-root")
        if self.task_name in {
            "frozen_single_day",
            "evaluation_smoke",
            "evaluation_single_day_full",
            "evaluation_full",
        }:
            study_path = Path(self.study_config).expanduser()
            if study_path.is_file():
                document = yaml.safe_load(
                    study_path.read_text(encoding="utf-8")
                )
                binding = (
                    document.get("frozen_parameter_binding")
                    if isinstance(document, dict)
                    else None
                )
                if (
                    not isinstance(binding, dict)
                    or binding.get("status") != "frozen"
                ):
                    raise ValueError(
                        f"{self.task_name} cannot start with a pending "
                        "frozen_parameter_binding"
                    )


def _q(value: object) -> str:
    return shlex.quote(str(value))


def render_launcher(contract: LauncherContract) -> str:
    contract.validate()
    wrapper_argv = [
        "bash",
        "scripts/run_intraday_feasibility_server_task.sh",
        "--task",
        contract.task_name,
        "--business-revision",
        contract.business_revision,
        "--study-config",
        contract.study_config,
        "--output-root",
        contract.output_root,
        "--persistent-scratch-root",
        contract.persistent_scratch_root,
        "--hot-scratch-root",
        contract.hot_scratch_root,
        "--start",
        contract.start,
        "--end",
        contract.end,
        "--mode",
        contract.mode,
        "--build-labels" if contract.build_labels else "--no-build-labels",
        "--no-resume",
    ]
    if contract.canary_manifest:
        wrapper_argv.extend(("--canary-manifest", contract.canary_manifest))
    if contract.frozen_parameters_root:
        wrapper_argv.extend(
            ("--frozen-parameters-root", contract.frozen_parameters_root)
        )
    argv_json = json.dumps(wrapper_argv, ensure_ascii=True, separators=(",", ":"))
    wrapper_command = " \\\n    ".join(_q(value) for value in wrapper_argv)
    values = {
        "TASK_NAME": contract.task_name,
        "BUSINESS_REVISION": contract.business_revision,
        "SERVER_REPO_PATH": contract.server_repo_path,
        "OUTPUT_ROOT": contract.output_root,
        "PERSISTENT_SCRATCH_ROOT": contract.persistent_scratch_root,
        "HOT_SCRATCH_ROOT": contract.hot_scratch_root,
        "STUDY_CONFIG": contract.study_config,
        "START_DATE": contract.start,
        "END_DATE": contract.end,
        "MODE": contract.mode,
        "BUILD_LABELS": str(contract.build_labels).lower(),
        "CANARY_MANIFEST": contract.canary_manifest or "",
        "FROZEN_PARAMETERS_ROOT": contract.frozen_parameters_root or "",
        "RUNTIME_CACHE_ROOT": contract.runtime_cache_root or "",
        "TASK_ARGV_JSON": argv_json,
    }
    assignments = "\n".join(f"{name}={_q(value)}" for name, value in values.items())
    script = f"""#!/usr/bin/env bash
set -Eeuo pipefail

{assignments}
FORMAL_LOG="$OUTPUT_ROOT/logs/formal.log"
GUARD_POINTER="$OUTPUT_ROOT/guards/formal.manifest_path"
RESULT_JSON="$OUTPUT_ROOT/INTRADAY_FEASIBILITY_RESULT.json"
RUN_MANIFEST="$OUTPUT_ROOT/RUN_MANIFEST.json"
START_EPOCH="$(date +%s)"

cd "$SERVER_REPO_PATH"
if [[ -n "$RUNTIME_CACHE_ROOT" ]]; then
  test -d "$RUNTIME_CACHE_ROOT/repo"
  test -d "$RUNTIME_CACHE_ROOT/site-packages"
  test -f "$RUNTIME_CACHE_ROOT/READY"
  test -f "$RUNTIME_CACHE_ROOT/REVISION"
  test -f "$RUNTIME_CACHE_ROOT/TREE"
  test "$(cat "$RUNTIME_CACHE_ROOT/REVISION")" = "$BUSINESS_REVISION"
  test "$(cat "$RUNTIME_CACHE_ROOT/TREE")" = "$(git rev-parse HEAD^{{tree}})"
  export SIRUI_REPO_ROOT="$RUNTIME_CACHE_ROOT/repo"
  export PYTHONPATH="$RUNTIME_CACHE_ROOT/site-packages:$RUNTIME_CACHE_ROOT/repo/因子/algobench/src:$RUNTIME_CACHE_ROOT/repo/因子/clusterlob/src:$RUNTIME_CACHE_ROOT/repo/因子/factor_lab/src:$RUNTIME_CACHE_ROOT/repo/因子/lowlat/src:$RUNTIME_CACHE_ROOT/repo/lv2_snapshot_workspace/src${{PYTHONPATH:+:$PYTHONPATH}}"
fi
source scripts/server-env.sh
test "$(git branch --show-current)" = "main"
test -z "$(git status --porcelain)"
test "$(git rev-parse HEAD)" = "$BUSINESS_REVISION"
test "$(git rev-parse origin/main)" = "$BUSINESS_REVISION"

mkdir -p "$(dirname "$OUTPUT_ROOT")" "$(dirname "$PERSISTENT_SCRATCH_ROOT")"
test ! -e "$OUTPUT_ROOT"
test ! -e "$PERSISTENT_SCRATCH_ROOT"
test ! -e "$HOT_SCRATCH_ROOT"
mkdir "$OUTPUT_ROOT" "$PERSISTENT_SCRATCH_ROOT" "$HOT_SCRATCH_ROOT"
mkdir "$OUTPUT_ROOT/logs" "$OUTPUT_ROOT/guards" "$OUTPUT_ROOT/performance"
printf '%s\\n' "$BUSINESS_REVISION" > "$OUTPUT_ROOT/.launcher-owned"
export SIRUI_GUARD_RUNTIME_ROOT="$HOT_SCRATCH_ROOT/guard-runtime"
export SIRUI_HOT_SCRATCH_WARNING_BYTES=4294967296
export SIRUI_HOT_SCRATCH_HARD_LIMIT_BYTES=8589934592
export SIRUI_TASK_GUARD_POINTER="$GUARD_POINTER"

python scripts/build_intraday_feasibility_result.py \
  --write-run-manifest \
  --task "$TASK_NAME" \
  --business-revision "$BUSINESS_REVISION" \
  --output-root "$OUTPUT_ROOT" \
  --persistent-scratch-root "$PERSISTENT_SCRATCH_ROOT" \
  --hot-scratch-root "$HOT_SCRATCH_ROOT" \
  --study-config "$STUDY_CONFIG" \
  --start "$START_DATE" \
  --end "$END_DATE" \
  --mode "$MODE" \
  --build-labels "$BUILD_LABELS" \
  --canary-manifest "$CANARY_MANIFEST" \
  --frozen-parameters-root "$FROZEN_PARAMETERS_ROOT" \
  --runtime-cache-root "$RUNTIME_CACHE_ROOT" \
  --task-argv-json {_q(argv_json)} \
  --json-output "$RUN_MANIFEST"

set +e
python -u scripts/run_guarded.py \
  --name "$TASK_NAME" \
  --memory-max 100G \
  --lock-name heavy_task \
  --manifest-pointer --manifest-out "$GUARD_POINTER" \
  --log "$FORMAL_LOG" \
  --poll-interval 1 \
  --watchdog-timeout 7200 \
  --watchdog-check-interval 30 \
  --watchdog-path "$FORMAL_LOG" \
  --watchdog-path "$OUTPUT_ROOT/algobench/performance" \
  --watchdog-path "$PERSISTENT_SCRATCH_ROOT" \
  --watchdog-path "$HOT_SCRATCH_ROOT" \
  --watchdog-cpu-progress \
  --watchdog-cpu-min-delta-seconds 60 \
  -- \
    {wrapper_command}
BUSINESS_EXIT_CODE="$?"
set -e

if [[ "$BUSINESS_EXIT_CODE" -eq 0 ]]; then
  set +e
  find "$HOT_SCRATCH_ROOT" -mindepth 1 -depth -type d -empty -delete
  HOT_CLEANUP_EXIT_CODE="$?"
  set -e
  if [[ "$HOT_CLEANUP_EXIT_CODE" -ne 0 ]]; then
    BUSINESS_EXIT_CODE="$HOT_CLEANUP_EXIT_CODE"
  fi
fi

if [[ "$BUSINESS_EXIT_CODE" -eq 0 ]] && \
   [[ "$TASK_NAME" = single_day_fixed_policy || \
      "$TASK_NAME" = five_day_kernel_calibration ]]; then
  set +e
  python scripts/build_fixed_candidate_policy_report.py \
    --output-root "$OUTPUT_ROOT" \
    --guard-pointer "$GUARD_POINTER" \
    --json-output "$OUTPUT_ROOT/fixed_candidate_policy_report.json" \
    --report-output "$OUTPUT_ROOT/fixed_candidate_policy_report.md"
  REPORT_EXIT_CODE="$?"
  set -e
  if [[ "$REPORT_EXIT_CODE" -ne 0 ]]; then
    BUSINESS_EXIT_CODE="$REPORT_EXIT_CODE"
  fi
fi

set +e
python scripts/build_intraday_feasibility_result.py \
  --finalize \
  --task "$TASK_NAME" \
  --business-revision "$BUSINESS_REVISION" \
  --output-root "$OUTPUT_ROOT" \
  --persistent-scratch-root "$PERSISTENT_SCRATCH_ROOT" \
  --hot-scratch-root "$HOT_SCRATCH_ROOT" \
  --study-config "$STUDY_CONFIG" \
  --start "$START_DATE" \
  --end "$END_DATE" \
  --mode "$MODE" \
  --build-labels "$BUILD_LABELS" \
  --canary-manifest "$CANARY_MANIFEST" \
  --frozen-parameters-root "$FROZEN_PARAMETERS_ROOT" \
  --runtime-cache-root "$RUNTIME_CACHE_ROOT" \
  --task-argv-json {_q(argv_json)} \
  --guard-pointer "$GUARD_POINTER" \
  --business-exit-code "$BUSINESS_EXIT_CODE" \
  --start-epoch "$START_EPOCH" \
  --json-output "$RESULT_JSON"
FINALIZER_EXIT_CODE="$?"
set -e

if [[ "$BUSINESS_EXIT_CODE" -ne 0 ]]; then
  exit "$BUSINESS_EXIT_CODE"
fi
exit "$FINALIZER_EXIT_CODE"
"""
    if any(
        sentinel in script
        for sentinel in (
            "<PLACEHOLDER>",
            "__BUSINESS_REVISION__",
            "__OUTPUT_ROOT__",
        )
    ):
        raise ValueError("rendered launcher contains an unresolved placeholder")
    return script


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=TASK_NAMES, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--server-repo-path", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--persistent-scratch-root", required=True)
    parser.add_argument("--hot-scratch-root", required=True)
    parser.add_argument("--study-config", required=True)
    date_group = parser.add_mutually_exclusive_group(required=True)
    date_group.add_argument("--date")
    date_group.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--mode", choices=MODES, required=True)
    labels = parser.add_mutually_exclusive_group(required=True)
    labels.add_argument("--build-labels", action="store_true")
    labels.add_argument("--no-build-labels", action="store_true")
    parser.add_argument("--canary-manifest")
    parser.add_argument("--frozen-parameters-root")
    parser.add_argument("--runtime-cache-root")
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    start = args.date or args.start
    end = args.date or args.end
    if end is None:
        raise ValueError("--end is required with --start")
    contract = LauncherContract(
        task_name=args.task,
        business_revision=args.business_revision,
        server_repo_path=args.server_repo_path,
        output_root=args.output_root,
        persistent_scratch_root=args.persistent_scratch_root,
        hot_scratch_root=args.hot_scratch_root,
        study_config=args.study_config,
        start=start,
        end=end,
        mode=args.mode,
        build_labels=bool(args.build_labels),
        canary_manifest=args.canary_manifest,
        frozen_parameters_root=args.frozen_parameters_root,
        runtime_cache_root=args.runtime_cache_root,
    )
    rendered = render_launcher(contract)
    target = args.output.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
