#!/usr/bin/env python3
"""Render physically separate benchmark and approved H1 launchers."""
import argparse
import json
from pathlib import Path
import re
import shlex


def render_launcher(*, mode, revision, run_root, scratch_root, workers=14,
                    approval_file=None, label_root=None):
    if mode not in ("single_day_benchmark", "h1_evaluation", "full_history_evaluation") or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("invalid launcher mode/revision")
    if not 1 <= workers <= 14:
        raise ValueError("workers must be between 1 and 14")
    prefix = "/home/wangly/hdd-store/outputs/sirui/"
    if not run_root.startswith(prefix) or not scratch_root.startswith("/home/wangly/hdd-store/scratch/sirui/"):
        raise ValueError("launcher roots must use wangly storage")
    for value in (run_root, scratch_root):
        if ".." in Path(value).parts or "\n" in value:
            raise ValueError("unsafe launcher path")
    q = shlex.quote
    benchmark = mode == "single_day_benchmark"
    full_history = mode == "full_history_evaluation"
    if mode == "h1_evaluation" and (not approval_file or not label_root or not run_root.startswith(prefix + "published/open5m-cancel-phase-2026h1/")):
        raise ValueError("H1 requires an explicit approval file, labels and published root")
    if full_history and not run_root.startswith(prefix + "published/open5m-cancel-phase-2024-2026q2/"):
        raise ValueError("full history requires the published 2024-2026Q2 root")
    lines = ["#!/usr/bin/env bash", "set -Eeuo pipefail",
             "cd /home/wangly/src/sirui-quant-research", "source scripts/server-env.sh",
             f"EXPECTED_REVISION={q(revision)}", f"RUN_ROOT={q(run_root)}", f"SCRATCH_ROOT={q(scratch_root)}",
             'test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"',
             'test -z "$(git status --porcelain=v1)"',
             'test "$SIRUI_VENV" = "$(/usr/bin/python3.14 -I -S scripts/prepare_server_environment.py)"',
             'test "$(python -c \'import platform; print(platform.python_version())\')" = 3.14.4',
             'test "$(cat /sys/fs/cgroup/user.slice/user-$(id -u).slice/memory.high)" = 128849018880',
             'test ! -e "$RUN_ROOT/panel"', 'test ! -e "$SCRATCH_ROOT"',
             'export SIRUI_WORKER_INTERNAL_THREADS=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1',
             'HOT_ROOT="$(mktemp -d /tmp/open5m-cancel-phase.XXXXXX)"',
             'printf "%s\\n" "$HOT_ROOT" > "$RUN_ROOT/hot_root.txt"',
             'export NUMBA_CACHE_DIR="$HOT_ROOT/numba"',
             'cleanup_hot() { cp -- "$HOT_ROOT/progress.json" "$RUN_ROOT/progress.json" 2>/dev/null || true; rm -rf -- "$HOT_ROOT"; }',
             'trap cleanup_hot EXIT']
    if mode == "h1_evaluation":
        approval_code = ("import json,sys; a=json.load(open(sys.argv[1])); "
                         "assert a.get('approved') is True and a.get('stage')=='h1_evaluation' and a.get('revision')==sys.argv[2] and a.get('accepted_benchmark_result'); "
                         "b=json.load(open(a['accepted_benchmark_result'])); "
                         "assert b['status']=='accepted' and b['business_revision']==sys.argv[2] and b['wall_seconds']<=60 and b['h1_executed'] is False")
        lines.append(f"python -c {q(approval_code)} {q(approval_file)} \"$EXPECTED_REVISION\"")
    start = "2026-06-30" if benchmark else ("2024-01-02" if full_history else "2026-01-05")
    business = (f"python -u scripts/run_open5m_cancel_phase_panel.py --start {start} --end 2026-06-30 "
                f'--output "$RUN_ROOT/panel" --scratch "$SCRATCH_ROOT" --revision "$EXPECTED_REVISION" --workers {workers} '
                '--progress "$HOT_ROOT/progress.json"' + (" --benchmark-single-day" if benchmark else (" --full-history" if full_history else "")) )
    lines += ['python scripts/run_guarded.py --name "cancel-phase-$(date -u +%Y%m%dT%H%M%SZ)" --memory-max 100G '
              '--manifest-pointer --manifest-out "$RUN_ROOT/guard_manifest.path" --log "$RUN_ROOT/formal.log" '
              '--lock-name heavy_task --watchdog-timeout 900 --watchdog-check-interval 30 '
              '--watchdog-path "$HOT_ROOT/progress.json" --watchdog-cpu-progress -- ' + business,
              'cp -- "$(cat "$RUN_ROOT/guard_manifest.path")" "$RUN_ROOT/guard_manifest.json"',
              'cp -- "$HOT_ROOT/progress.json" "$RUN_ROOT/progress.json"']
    if mode == "h1_evaluation":
        lines += [f'python scripts/evaluate_open5m_cancel_phase_2026h1.py --panel-root "$RUN_ROOT/panel" --label-root {q(label_root)} --output "$RUN_ROOT/evaluation"',
                  'python scripts/build_open5m_count_proxy_notebooks.py --factor-kind cancel_phase --registry PLAN/factor_preregister_intraday_open5m_cancel_phase_only_v1.yaml --output-root "$RUN_ROOT/notebooks"',
                  'python scripts/build_open5m_cancel_phase_report.py --evaluation "$RUN_ROOT/evaluation" --output "$RUN_ROOT/report" --revision "$EXPECTED_REVISION"']
    if mode != "full_history_evaluation":
        lines += [f'python scripts/build_open5m_cancel_phase_result.py --run-root "$RUN_ROOT" --mode {mode} --revision "$EXPECTED_REVISION"']
    lines += ['printf "%s\\n" "Business task finished; evidence verification is required."']
    return "\n".join(lines) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("mode", "revision", "run-root", "scratch-root"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--workers", type=int, default=14)
    p.add_argument("--approval-file")
    p.add_argument("--label-root")
    args = vars(p.parse_args())
    text = render_launcher(**args)
    root = Path(args["run_root"])
    if root.exists() and any(root.iterdir()):
        raise FileExistsError("launcher run root must be fresh")
    root.mkdir(parents=True, exist_ok=True)
    (root / "launcher.sh").write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
