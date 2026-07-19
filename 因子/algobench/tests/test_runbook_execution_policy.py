from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
RUNBOOK = REPO_ROOT / "PLAN" / "RUNBOOK_服务器执行顺序.md"
STEP7A_PREFLIGHT = REPO_ROOT / "scripts" / "step7a_preflight.sh"


def _runbook() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def test_runbook_has_no_dynamic_ladder_or_soft_resource_thresholds() -> None:
    document = _runbook()
    forbidden = (
        "disk_gate()",
        "ladder_next.py",
        "ladder_log",
        "PANEL_LEVEL",
        "LABEL_LEVEL",
        ".scope_memory_peak_bytes <",
        ".parent_slice.peak_bytes <",
        ".parent_slice.events_delta.high == 0",
        "300*1024*1024*1024",
        "--workers 1",
        "--compute-workers 2",
        "--extract-workers 1",
        "固定 L2",
        "升降档",
        "不晋升",
        "档位比较",
        "动态档位",
    )

    for value in forbidden:
        assert value not in document


def test_every_heavy_guarded_run_has_two_hour_watchdog() -> None:
    document = _runbook()
    guarded_blocks = document.split("python scripts/run_guarded.py \\")[1:]

    assert len(guarded_blocks) == 14
    for block in guarded_blocks:
        guard_arguments = block.split(" -- \\", 1)[0]
        assert "--memory-max 100G" in guard_arguments
        assert "--watchdog-timeout 7200" in guard_arguments


def test_step_success_markers_remain_fail_closed_and_chained() -> None:
    document = _runbook()
    for step in ("7A", "7", "8", "10", "11", "12"):
        marker = f"STEP{step}_SUCCESS.json"
        assert f'> "$RUN_DIR/{marker}.tmp"' in document
        assert f'mv "$RUN_DIR/{marker}.tmp" "$RUN_DIR/{marker}"' in document
        assert f'>> "$ACCEPT/CHAIN.jsonl.d/{step}.tsv"' in document


def test_step7a_p0_uses_versioned_fail_closed_scripts() -> None:
    document = _runbook()

    assert 'STEP7A blocked by real 100 GiB OOM；7B 禁止启动。' in document
    assert ': "${RUNBOOK:?RUNBOOK is not set}"' in document
    assert 'test -s "$RUNBOOK"' in document
    assert document.count("sed -n '203,295p'") == 1
    assert "scripts/step7a_preflight.sh" in document
    assert "scripts/run_guarded_oom_integration.py" in document
    assert "scripts/step7a_canary.sh" in document
    assert "scripts/step7a_formal.sh" in document
    assert "materialized_day_limit=1" in document
    assert "max_materialized_days_observed<=1" in document
    assert "canary 尚未执行" not in document


def _preflight_directory_commands() -> list[str]:
    lines = STEP7A_PREFLIGHT.read_text(encoding="utf-8").splitlines()
    return [
        line
        for line in lines
        if line
        in {
            'test ! -e "$PREFLIGHT_DIR"',
            'mkdir -p "$(dirname "$PREFLIGHT_DIR")"',
            'mkdir "$PREFLIGHT_DIR"',
        }
    ]


def test_preflight_creates_only_parent_with_mkdir_p_then_fresh_leaf() -> None:
    commands = _preflight_directory_commands()

    assert commands == [
        'test ! -e "$PREFLIGHT_DIR"',
        'mkdir -p "$(dirname "$PREFLIGHT_DIR")"',
        'mkdir "$PREFLIGHT_DIR"',
    ]
    script = STEP7A_PREFLIGHT.read_text(encoding="utf-8")
    assert 'mkdir -p "$PREFLIGHT_DIR"' not in script


def test_preflight_directory_commands_create_once_and_reject_reuse(
    tmp_path,
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("usable Bash is unavailable")
    probe = subprocess.run(
        [bash, "-c", "true"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip("usable Bash is unavailable")

    leaf = tmp_path / "missing" / "acceptance" / "preflight" / "fresh"
    snippet = "\n".join(
        [
            "set -Eeuo pipefail",
            'PREFLIGHT_DIR="$1"',
            *_preflight_directory_commands(),
        ]
    )

    first = subprocess.run(
        [bash, "-c", snippet, "preflight-test", str(leaf)],
        check=False,
    )
    second = subprocess.run(
        [bash, "-c", snippet, "preflight-test", str(leaf)],
        check=False,
    )

    assert first.returncode == 0
    assert leaf.is_dir()
    assert second.returncode != 0
