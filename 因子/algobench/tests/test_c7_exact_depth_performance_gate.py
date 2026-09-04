from __future__ import annotations

import importlib.util
import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/run_c7_exact_depth_performance_gate.py"
SPEC = importlib.util.spec_from_file_location("c7_gate", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _config(path: Path) -> None:
    path.write_text(
        "universe: {exchange: XSHE}\nruntime: {memory_max: 100G}\n",
        encoding="utf-8",
    )


def _result(path: Path, wall: float, *, correct: bool = True) -> None:
    config = path.parent / "config.yaml"
    path.write_text(json.dumps({
        "status": "complete", "revision": "a"*40, "date": "2026-04-01",
        "date_count": 1, "config_sha256": MODULE._sha256(config),
        "cold_end_to_end_wall_seconds": wall,
        "correctness": {"joint_conservation": correct, "lag_zero_conservation": correct},
    }), encoding="utf-8")


def test_performance_gate_runs_20260401_once_in_a_fresh_directory() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    assert 'DATE = "2026-04-01"' in source
    assert source.count("subprocess.run(") == 1
    assert "cold_output.exists() or cold_scratch.exists()" in source


def test_performance_gate_requires_cold_run_at_most_30_seconds(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"; _config(config)
    result = tmp_path / "RESULT.json"; _result(result, 30.001)
    gate = MODULE.evaluate_run(revision="a"*40, config_path=config, run_result_path=result)
    assert gate["performance_passed"] is False


def test_performance_gate_never_reuses_daily_shards_or_resume_state() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    assert "--resume" not in source
    assert "cold_run" in source


def test_passing_gate_finishes_as_awaiting_human_approval(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"; _config(config)
    result = tmp_path / "RESULT.json"; _result(result, 29.5)
    gate = MODULE.evaluate_run(revision="a"*40, config_path=config, run_result_path=result)
    assert gate["performance_passed"] is True
    assert gate["status"] == "awaiting_human_approval"


def test_failed_gate_cannot_create_a_full_run_launcher() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    assert "launcher.sh" not in source
    assert "full_history" not in source
