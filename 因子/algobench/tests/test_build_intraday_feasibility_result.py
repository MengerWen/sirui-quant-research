from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "build_intraday_feasibility_result.py"
STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v2.yaml"
)


def _common(tmp_path: Path) -> tuple[list[str], Path]:
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    output = tmp_path / "output"
    output.mkdir()
    (output / ".launcher-owned").write_text(revision + "\n", encoding="utf-8")
    persistent = tmp_path / "persistent"
    hot = tmp_path / "hot"
    persistent.mkdir()
    hot.mkdir()
    argv = [
        "bash",
        "scripts/run_intraday_feasibility_server_task.sh",
        "--no-resume",
    ]
    common = [
        "--task",
        "canary_select",
        "--business-revision",
        revision,
        "--output-root",
        str(output),
        "--persistent-scratch-root",
        str(persistent),
        "--hot-scratch-root",
        str(hot),
        "--study-config",
        str(STUDY),
        "--start",
        "2026-03-25",
        "--end",
        "2026-03-25",
        "--mode",
        "sufficient_stream",
        "--build-labels",
        "false",
        "--canary-manifest",
        "",
        "--frozen-parameters-root",
        "",
        "--task-argv-json",
        json.dumps(argv),
    ]
    return common, output


def test_result_builder_is_fail_closed_and_records_guard_resources(
    tmp_path: Path,
) -> None:
    common, output = _common(tmp_path)
    run_manifest = output / "RUN_MANIFEST.json"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--write-run-manifest",
            *common,
            "--json-output",
            str(run_manifest),
        ],
        cwd=REPO_ROOT,
        check=True,
    )
    guard_manifest = tmp_path / "guard.json"
    guard_manifest.write_text(
        json.dumps(
            {
                "exit_code": 0,
                "killed_by_guard": False,
                "watchdog": {"triggered": False, "enabled": True},
                "scope": {"events_delta": {"oom": 0, "oom_kill": 0}},
                "parent_slice": {"events_delta": {"oom_kill": 0}},
                "resource_usage": {
                    "wall_seconds": 12.5,
                    "cpu_usage_seconds": 20.0,
                    "memory_peak_bytes": 1234,
                    "swap_peak_bytes": 0,
                    "io_read_bytes": 50,
                    "io_write_bytes": 60,
                },
            }
        ),
        encoding="utf-8",
    )
    pointer = output / "guards" / "formal.manifest_path"
    pointer.parent.mkdir()
    pointer.write_text(str(guard_manifest), encoding="utf-8")
    result = output / "INTRADAY_FEASIBILITY_RESULT.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--finalize",
            *common,
            "--guard-pointer",
            str(pointer),
            "--business-exit-code",
            "0",
            "--start-epoch",
            "1",
            "--json-output",
            str(result),
        ],
        cwd=REPO_ROOT,
    )
    assert completed.returncode == 0
    payload = json.loads(result.read_text(encoding="utf-8"))
    assert payload["status"] == "success"
    assert payload["resource_usage"]["memory_peak_bytes"] == 1234
    assert payload["guard"]["manifest_sha256"]
    assert payload["run_contract"]["pair_candidate_window_events"] is None
    assert payload["placebo_absence"]["confirmed"] is True
    assert (output / "performance" / "resource_samples.jsonl").is_file()

    failed = output / "FAILED.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--finalize",
            *common,
            "--guard-pointer",
            str(pointer),
            "--business-exit-code",
            "7",
            "--start-epoch",
            "1",
            "--json-output",
            str(failed),
        ],
        cwd=REPO_ROOT,
    )
    assert completed.returncode == 1
    assert json.loads(failed.read_text(encoding="utf-8"))["status"] == "failed"
