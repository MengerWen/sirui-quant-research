from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
RENDERER_PATH = REPO_ROOT / "scripts/render_open5m_count_proxy_bank_launcher.py"
BUILDER_PATH = REPO_ROOT / "scripts/build_open5m_count_proxy_bank_result.py"
RUNNER_PATH = REPO_ROOT / "scripts/run_open5m_count_proxy_bank_server_task.sh"
REVISION = "a" * 40


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


RENDERER = _load("open5m_renderer", RENDERER_PATH)
BUILDER = _load("open5m_builder", BUILDER_PATH)


def test_renderer_freezes_every_business_input_and_fresh_root_guard() -> None:
    output = "/home/wenjie/hdd-store/outputs/sirui/open5m_count_proxy_bank/test"
    scratch = "/home/wenjie/hdd-store/scratch/sirui/open5m_count_proxy_bank/test"
    rendered = RENDERER.render_launcher(
        revision=REVISION,
        output_root=output,
        scratch_root=scratch,
        run_kind="q2",
        start="2026-04-01",
        end="2026-06-30",
    )
    for exact in (
        f"EXPECTED_REVISION={REVISION}",
        f"OUTPUT_ROOT={output}",
        f"SCRATCH_ROOT={scratch}",
        "RUN_KIND=q2",
        "START_DATE=2026-04-01",
        "END_DATE=2026-06-30",
        f"RESULT_JSON={output}/FORMAL_STUDY_RESULT.json",
        "open5m_count_proxy_factor_matrix_v2.yaml",
        "formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml",
        "factor_preregister_intraday_open5m_count_proxy_v2.yaml",
        "open5m_frozen_20260806T165400_493ee169/parameters.yaml",
        "c17e8f58a4d85a664833bc0a06e7d9dd727091f7e803da00c97a00c5dac7b9db",
    ):
        assert exact in rendered
    assert 'test ! -e "$OUTPUT_ROOT"' in rendered
    assert 'test ! -e "$SCRATCH_ROOT"' in rendered
    assert 'export SIRUI_OUTPUT_ROOT="$OUTPUT_ROOT"' not in rendered
    assert "--resume" not in rendered


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"revision": ""}, "revision"),
        ({"output_root": "relative/output"}, "absolute"),
        (
            {
                "output_root": "/home/wenjie/same",
                "scratch_root": "/home/wenjie/same",
            },
            "disjoint",
        ),
        ({"end": "2026-04-02"}, "requires interval"),
    ],
)
def test_renderer_rejects_unsafe_or_unfrozen_inputs(changes, match) -> None:
    values = {
        "revision": REVISION,
        "output_root": "/home/wenjie/output/run",
        "scratch_root": "/home/wenjie/scratch/run",
        "run_kind": "canary",
        "start": "2026-04-01",
        "end": "2026-04-01",
    }
    values.update(changes)
    with pytest.raises(ValueError, match=match):
        RENDERER.render_launcher(**values)


def test_server_runner_is_valid_sequential_guarded_shell() -> None:
    bash = shutil.which("bash") or "bash"
    if os.name == "nt":
        git = shutil.which("git")
        git_bash = Path(git).parent.parent / "bin/bash.exe" if git else None
        if git_bash is not None and git_bash.is_file():
            bash = str(git_bash)
    completed = subprocess.run(
        [bash, "-n", "scripts/run_open5m_count_proxy_bank_server_task.sh"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    text = RUNNER_PATH.read_text(encoding="utf-8")
    assert text.count("--memory-max 100G") == 2
    assert text.count("--lock-name heavy_task") == 2
    assert text.count("--watchdog-timeout 7200") == 2
    assert text.count("--watchdog-cpu-progress") == 2
    assert text.count("--phase evaluation") == 1
    assert "--resume is forbidden" in text
    positions = [
        text.index("python -u scripts/run_formal_panel.py"),
        text.index("python -u scripts/evaluate_open5m_count_proxy_bank.py"),
        text.index("python -u scripts/build_open5m_count_proxy_bank_result.py"),
        text.index("tar -C"),
        text.rindex("sha256sum"),
    ]
    assert positions == sorted(positions)


def _completed_fixture(tmp_path: Path, *, lock_name: str = "heavy_task"):
    root = tmp_path / "run"
    scratch = tmp_path / "scratch"
    (root / "run/guards").mkdir(parents=True)
    (root / "run/logs").mkdir(parents=True)
    scratch.mkdir()
    (root / "run/started_epoch").write_text(
        str(time.time() - 2.0), encoding="utf-8"
    )
    guard = {
        "exit_code": 0,
        "lock_name": lock_name,
        "memory_max": 100 * 1024**3,
        "watchdog": {"enabled": True, "triggered": False},
        "scope": {"events_delta": {"oom": 0, "oom_kill": 0}},
        "resource_usage": {"wall_seconds": 1.0, "memory_peak_bytes": 1024},
    }
    for name in ("formal_panel", "evaluation"):
        manifest = root / f"run/guards/{name}.json"
        manifest.write_text(json.dumps(guard), encoding="utf-8")
        (root / f"run/guards/{name}.manifest_path").write_text(
            str(manifest), encoding="utf-8"
        )
    evaluation = root / "evaluation"
    evaluation.mkdir()
    (evaluation / "EVALUATION_RESULT.json").write_text(
        json.dumps(
            {
                "status": "success",
                "run_kind": "canary",
                "start": "2026-04-01",
                "end": "2026-04-01",
                "factor_count": 495,
                "min_names": 30,
                "outputs": {
                    "daily_ic": str(evaluation / "daily_ic.parquet"),
                    "period_summary": str(evaluation / "period_summary.parquet"),
                },
            }
        ),
        encoding="utf-8",
    )
    block = root / "output/panel_win0930_0935/factor_blocks/date=2026-04-01"
    block.mkdir(parents=True)
    (block / "manifest.json").write_text(
        json.dumps({"metadata": {"factor_count": 495}}), encoding="utf-8"
    )
    shards = root / "output/panel_win0930_0935/shards"
    shards.mkdir(parents=True)
    (shards / "date=2026-04-01.telemetry.json").write_text(
        json.dumps(
            {
                "status": "success",
                "formal_columns": [f"factor_{index:03d}" for index in range(495)],
                "factor_block_manifest": str(block / "manifest.json"),
                "train_artifact_mode": "sufficient",
                "pair_scoring_mode": "stream",
                "event_replay_mode": "fused",
                "response_execution_mode": "optimized",
                "timing_seconds": {
                    "daily_extraction": 1.0,
                    "daily_compute": 2.0,
                    "shard_write": 0.1,
                },
            }
        ),
        encoding="utf-8",
    )
    return root, scratch


def test_result_builder_only_completes_a_fully_validated_run(tmp_path: Path) -> None:
    root, scratch = _completed_fixture(tmp_path)
    result = BUILDER.build_result(
        expected_revision=REVISION,
        output_root=root,
        scratch_root=scratch,
        run_kind="canary",
        start="2026-04-01",
        end="2026-04-01",
        result_json=root / "FORMAL_STUDY_RESULT.json",
        observed_revision=REVISION,
    )
    payload = json.loads(result.read_text(encoding="utf-8"))
    assert payload["status"] == "complete"
    assert payload["factor_contract"] == {
        "formal_candidates": 490,
        "diagnostics": 5,
        "total_columns": 495,
    }
    assert all(payload["validations"].values())


def test_result_builder_refuses_missing_heavy_task_lock_without_result(
    tmp_path: Path,
) -> None:
    root, scratch = _completed_fixture(tmp_path, lock_name="wrong_lock")
    result = root / "FORMAL_STUDY_RESULT.json"
    with pytest.raises(ValueError, match="heavy_task"):
        BUILDER.build_result(
            expected_revision=REVISION,
            output_root=root,
            scratch_root=scratch,
            run_kind="canary",
            start="2026-04-01",
            end="2026-04-01",
            result_json=result,
            observed_revision=REVISION,
        )
    assert not result.exists()


def test_result_builder_enforces_six_minute_canary_limit(tmp_path: Path) -> None:
    root, scratch = _completed_fixture(tmp_path)
    pointer = root / "run/guards/formal_panel.manifest_path"
    manifest = Path(pointer.read_text(encoding="utf-8").strip())
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["resource_usage"]["wall_seconds"] = 360.001
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    result = root / "FORMAL_STUDY_RESULT.json"
    with pytest.raises(ValueError, match="360-second"):
        BUILDER.build_result(
            expected_revision=REVISION,
            output_root=root,
            scratch_root=scratch,
            run_kind="canary",
            start="2026-04-01",
            end="2026-04-01",
            result_json=result,
            observed_revision=REVISION,
        )
    assert not result.exists()
