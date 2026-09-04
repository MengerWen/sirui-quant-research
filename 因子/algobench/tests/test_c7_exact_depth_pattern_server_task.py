from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/run_c7_exact_depth_pattern_server_task.sh"


def _source() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def test_server_task_requires_exact_revision_and_clean_checkout() -> None:
    text = _source()
    assert "^[0-9a-f]{40}$" in text
    assert "git rev-parse HEAD" in text and "git status --porcelain=v1" in text


def test_server_task_accepts_only_wangly_published_and_scratch_roots() -> None:
    text = _source()
    assert "/home/wangly/hdd-store/outputs/sirui/published/c7-exact-depth-pattern/" in text
    assert "/home/wangly/hdd-store/scratch/sirui/c7-exact-depth-pattern/" in text


def test_server_task_rejects_revision_or_config_resume_mismatch() -> None:
    text = _source()
    assert "run_manifest.json" in text and "resume identity mismatch" in text
    assert "CONFIG_HASH" in text


def test_server_task_has_only_single_day_gate_and_full_history_modes() -> None:
    text = _source()
    assert "single_day_gate)" in text and "full_history)" in text


def test_full_history_requires_passing_gate_for_same_revision_and_config() -> None:
    text = _source()
    for value in ("awaiting_human_approval", "performance_passed", "correctness_passed", "run_result_sha256"):
        assert value in text


def test_full_history_requires_explicit_human_authorization_flag() -> None:
    text = _source()
    assert "FULL_RUN_AUTHORIZED" in text
    assert "full_history requires explicit human approval" in text


def test_server_task_does_not_install_packages_or_write_credentials() -> None:
    text = _source().casefold()
    for forbidden in ("pip install", "uv pip", ".mylogin.cnf", "password=", "git pull", "git reset"):
        assert forbidden not in text


def test_server_task_contains_no_wenjie_path() -> None:
    assert "/home/" + "wenjie" not in _source()
