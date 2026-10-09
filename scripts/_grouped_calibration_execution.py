"""核对执行检出与已验收科学源码的身份。"""
from pathlib import Path
import subprocess


SCIENTIFIC_PATHS = (
    "因子/algobench/src", "因子/algobench/configs", "因子/lowlat/src",
    "lv2_snapshot_workspace/src", "reports/2026-08",
    "scripts/calibrate_kernel_scales.py",
    "scripts/run_open5m_kernel_calibration_szse_history.py",
    "scripts/fetch_grouped_calibration_precheck_rqdata.py",
    "scripts/build_grouped_calibration_precheck_panel.py",
    "scripts/run_grouped_calibration_precheck_analysis.py",
    "scripts/run_guarded.py", "scripts/_guard_sentinel.py", "scripts/server-env.sh",
)


def require_execution_checkout(root, scientific_revision, checkout_revision=None, *, paths=SCIENTIFIC_PATHS):
    root = Path(root)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True, encoding="utf-8").strip()

    head = git("rev-parse", "HEAD")
    expected = checkout_revision or scientific_revision
    if head != expected or git("branch", "--show-current") != "main":
        raise ValueError("execution checkout revision or branch mismatch")
    if git("status", "--porcelain=v1", "--untracked-files=all"):
        raise ValueError("execution checkout must be clean")
    objects = {}
    for path in paths:
        accepted = git("rev-parse", scientific_revision + ":" + path)
        executed = git("rev-parse", head + ":" + path)
        if accepted != executed:
            raise ValueError("accepted scientific source changed: " + path)
        objects[path] = accepted
    return {"scientific_revision": scientific_revision, "checkout_revision": head,
            "scientific_git_objects": objects}
