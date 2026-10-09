"""Accept the completed guard and seal a six-kernel calibration run."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

import psutil

from run_grouped_kernel_calibration import file_sha256, write_json


def finalize(root, check_processes=True):
    root = Path(root).resolve()
    if (root / "SEALED.json").exists():
        raise ValueError("run is already sealed")
    result = json.loads((root / "RESULT.json").read_text(encoding="utf-8"))
    guard_text = (root / "guard_manifest.json").read_text(encoding="utf-8").strip()
    if guard_text.startswith("{"):
        guard = json.loads(guard_text)
    else:
        source = Path(guard_text)
        if not source.is_absolute() or not source.is_file():
            raise ValueError("guard manifest pointer is invalid")
        guard = json.loads(source.read_text(encoding="utf-8"))
        (root / "evidence/guard_manifest.actual.json").write_bytes(source.read_bytes())
    required = ["launcher.sh", "launcher.log", "launcher.pid", "formal.log", "run_manifest.json", "progress.json",
                "pack/grouped_kernel_scales_szse_v1.json", "pack/cells.parquet", "pack/cells.csv", "pack/fallback_usage.csv",
                "models/coefficients.csv", "models/coefficients_vs_precheck.csv",
                "acceptance/shared_centers.csv", "acceptance/stock_only_vs_precheck.csv", "acceptance/conservation.json",
                "acceptance/support.csv", "acceptance/tracking_error.csv", "acceptance/annual_centers.csv"]
    if any(not (root / item).is_file() for item in required):
        raise ValueError("required run artifacts are missing")
    process_references = []
    if check_processes:
        launcher_pid = int((root / "launcher.pid").read_text().strip())
        if psutil.pid_exists(launcher_pid):
            try:
                process = psutil.Process(launcher_pid)
                if process.status() != psutil.STATUS_ZOMBIE and str(root / "launcher.sh") in " ".join(process.cmdline()):
                    process_references.append(launcher_pid)
            except psutil.NoSuchProcess:
                pass
        for process in psutil.process_iter(["pid", "cmdline", "status"]):
            if process.pid == psutil.Process().pid or process.info["status"] == psutil.STATUS_ZOMBIE:
                continue
            command = " ".join(process.info["cmdline"] or [])
            if str(root) in command and ("run_grouped_kernel_calibration.py" in command or "run_guarded.py" in command):
                process_references.append(process.pid)
    scope = guard.get("scope", {}).get("events_delta", {})
    parent = guard.get("parent_slice", {}).get("events_delta", {})
    guard_ok = (guard.get("exit_code") == 0 and guard.get("sentinel_exit_code") == 0
                and guard.get("end_ts") is not None and not guard.get("killed_by_guard")
                and not guard.get("termination_reason") and not guard.get("guard_error")
                and not guard.get("watchdog", {}).get("triggered")
                and all(scope.get(key) == 0 for key in ["oom", "oom_kill"])
                and all(parent.get(key) == 0 for key in ["oom", "oom_kill"])
                and not process_references)
    result["acceptance"]["A9"] = bool(guard_ok)
    result["guard"] = {"exit_code": guard.get("exit_code"), "scope_memory_peak_bytes": guard.get("scope_memory_peak_bytes"),
                        "scope_events_delta": scope, "parent_events_delta": parent,
                        "process_references": process_references, "processes_checked": check_processes}
    passed = result.get("calculation_passed") is True and all(result["acceptance"].get(key) is True for key in result["critical_checks"])
    result["status"] = ("canary_complete" if result["canary"] else "complete") if passed else "acceptance_failed"
    write_json(root / "RESULT.json", result)
    if not passed:
        raise ValueError("guard or scientific acceptance failed; run remains unsealed")
    manifest = json.loads((root / "run_manifest.json").read_text(encoding="utf-8"))
    manifest["guard_acceptance"] = result["guard"]
    write_json(root / "run_manifest.json", manifest)
    write_json(root / "progress.json", {"status": result["status"], "stage": "accepted", "stages": manifest["stages"]})
    files = sorted({*required, "guard_manifest.json", "RESULT.json"})
    if (root / "evidence/guard_manifest.actual.json").is_file():
        files.append("evidence/guard_manifest.actual.json")
    if (root / "timing_gate.json").is_file():
        files.append("timing_gate.json")
    checksums = root / "evidence/SHA256SUMS"
    checksums.write_text("".join(f"{file_sha256(root / item)}  {item}\n" for item in files), encoding="utf-8")
    for item in files:
        expected = next(line.split("  ", 1)[0] for line in checksums.read_text().splitlines() if line.endswith("  " + item))
        if file_sha256(root / item) != expected:
            raise ValueError("evidence hash changed during sealing")
    if check_processes:
        subprocess.run(["sha256sum", "--check", "evidence/SHA256SUMS"], cwd=root, check=True)
    seal = {"sealed": True, "status": result["status"], "canary": result["canary"],
            "execution_revision": result["execution_revision"], "panel_sha256": manifest["panel_sha256"],
            "config_sha256": manifest["config_sha256"], "checked_file_count": len(files),
            "sha256sums_sha256": file_sha256(checksums), "hash_check_exit_code": 0,
            "sealed_at_utc": datetime.now(timezone.utc).isoformat(), "policy": "run root immutable after sealing"}
    write_json(root / "SEALED.json", seal)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    arguments = parser.parse_args()
    finalize(arguments.run_root)
