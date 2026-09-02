#!/usr/bin/env python3
"""Render an immutable server launcher for one Open5m proxy-bank run."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path, PurePosixPath
import re
import shlex


REVISION_RE = re.compile(r"[0-9a-f]{40}")
RUN_PERIODS = {
    "canary": ("2026-04-01", "2026-04-01"),
    "q2": ("2026-04-01", "2026-06-30"),
    "full_history": ("2025-01-02", "2026-06-30"),
}
SERVER_REPO = "/home/wenjie/src/sirui-quant-research"
FORMAL_RESULTS_ROOT = "/home/wenjie/hdd-store/outputs/sirui/formal-results"
CONFIG = "因子/algobench/configs/open5m_count_proxy_factor_matrix_v2.yaml"
EVALUATION_CONFIG = (
    "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
)
STUDY_CONFIG = (
    "因子/algobench/configs/formal_logic_intraday_open5m_count_proxy_v2.yaml"
)
REGISTRY = "PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml"
FROZEN_PARAMETERS = (
    "/home/wenjie/hdd-store/outputs/sirui/open5m-frozen/"
    "open5m_frozen_20260806T165400_493ee169/parameters.yaml"
)
FROZEN_PARAMETERS_SHA256 = (
    "c17e8f58a4d85a664833bc0a06e7d9dd727091f7e803da00c97a00c5dac7b9db"
)


def render_launcher(
    *,
    revision: str,
    output_root: str,
    scratch_root: str,
    run_kind: str,
    start: str,
    end: str,
) -> str:
    revision = str(revision).strip().lower()
    if not REVISION_RE.fullmatch(revision):
        raise ValueError("revision must be a full 40-character lowercase Git SHA")
    if run_kind not in RUN_PERIODS:
        raise ValueError(f"unsupported run kind: {run_kind}")
    if run_kind != "canary":
        raise ValueError(
            "the configured registry is an unapproved research canary; "
            "q2/full_history launch requires a user-approved registry"
        )
    expected = RUN_PERIODS[run_kind]
    if (start, end) != expected:
        raise ValueError(f"{run_kind} requires interval {expected[0]}..{expected[1]}")
    date.fromisoformat(start)
    date.fromisoformat(end)
    output = _server_root(output_root, label="output_root")
    scratch = _server_root(scratch_root, label="scratch_root")
    if output == scratch or output in scratch.parents or scratch in output.parents:
        raise ValueError("output_root and scratch_root must be disjoint")
    result = output / "FORMAL_STUDY_RESULT.json"
    values = {
        "repo": SERVER_REPO,
        "formal_results_root": FORMAL_RESULTS_ROOT,
        "revision": revision,
        "output": str(output),
        "scratch": str(scratch),
        "kind": run_kind,
        "start": start,
        "end": end,
        "result": str(result),
        "config": CONFIG,
        "evaluation_config": EVALUATION_CONFIG,
        "study_config": STUDY_CONFIG,
        "registry": REGISTRY,
        "frozen_parameters": FROZEN_PARAMETERS,
        "frozen_parameters_sha256": FROZEN_PARAMETERS_SHA256,
    }
    quoted = {key: shlex.quote(value) for key, value in values.items()}
    return f"""#!/usr/bin/env bash
set -Eeuo pipefail

cd {quoted['repo']}
source scripts/server-env.sh

EXPECTED_REVISION={quoted['revision']}
OUTPUT_ROOT={quoted['output']}
SCRATCH_ROOT={quoted['scratch']}
RUN_KIND={quoted['kind']}
START_DATE={quoted['start']}
END_DATE={quoted['end']}
RESULT_JSON={quoted['result']}
FORMAL_CONFIG={quoted['config']}
EVALUATION_CONFIG={quoted['evaluation_config']}
STUDY_CONFIG={quoted['study_config']}
PROXY_REGISTRY={quoted['registry']}
FORMAL_RESULTS_ROOT={quoted['formal_results_root']}
FROZEN_PARAMETERS={quoted['frozen_parameters']}
FROZEN_PARAMETERS_SHA256={quoted['frozen_parameters_sha256']}

test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain)"
test "$(sha256sum "$FROZEN_PARAMETERS" | awk '{{print $1}}')" = "$FROZEN_PARAMETERS_SHA256"
if pgrep -af 'run_formal_panel|run_guarded|run_open5m_count_proxy_bank|single_day_benchmark' |
   grep -v -E 'pgrep -af|grep -v' >/dev/null; then
  printf '%s\n' 'another heavy task is active' >&2
  exit 70
fi
test ! -e "$OUTPUT_ROOT"
test ! -e "$SCRATCH_ROOT"
mkdir -p "$OUTPUT_ROOT/run/logs" "$OUTPUT_ROOT/run/guards" "$SCRATCH_ROOT"

bash scripts/run_open5m_count_proxy_bank_server_task.sh \\
  --expected-revision "$EXPECTED_REVISION" \\
  --output-root "$OUTPUT_ROOT" \\
  --scratch-root "$SCRATCH_ROOT" \\
  --run-kind "$RUN_KIND" \\
  --start "$START_DATE" \\
  --end "$END_DATE" \\
  --study-config "$STUDY_CONFIG" \\
  --registry "$PROXY_REGISTRY" \\
  --frozen-parameters "$FROZEN_PARAMETERS" \\
  --frozen-parameters-sha256 "$FROZEN_PARAMETERS_SHA256"

test -s "$RESULT_JSON"
test -d "$FORMAL_RESULTS_ROOT"
FORMAL_LINK="$FORMAL_RESULTS_ROOT/$(basename "$OUTPUT_ROOT")"
test ! -e "$FORMAL_LINK"
ln -s "$RESULT_JSON" "$FORMAL_LINK"
"""


def _server_root(value: str, *, label: str) -> PurePosixPath:
    text = str(value).strip()
    if not text or "\n" in text or "\r" in text:
        raise ValueError(f"{label} must be a non-empty absolute server path")
    path = PurePosixPath(text)
    if not path.is_absolute() or str(path) == "/" or ".." in path.parts:
        raise ValueError(f"{label} must be a safe absolute server path")
    return path


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--scratch-root", required=True)
    parser.add_argument("--run-kind", choices=tuple(RUN_PERIODS), required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite launcher: {args.output}")
    rendered = render_launcher(
        revision=args.revision,
        output_root=args.output_root,
        scratch_root=args.scratch_root,
        run_kind=args.run_kind,
        start=args.start,
        end=args.end,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
