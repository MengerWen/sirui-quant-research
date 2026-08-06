from __future__ import annotations

from pathlib import Path
import os
import shutil
import subprocess

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "run_intraday_feasibility_server_task.sh"
TASKS = (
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


POSIX_BASH = os.name != "nt" and shutil.which("bash") is not None


def test_wrapper_declares_all_fail_closed_contract_checks() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    for task in TASKS:
        assert task in text
    assert 'die "unknown task: $TASK"' in text
    assert 'die "unknown mode: $MODE"' in text
    assert 'for key in ("evaluation_config", "registry")' in text
    assert 'REGISTRY="${STUDY_BINDINGS[1]}"' in text
    assert 'EVALUATION_ID="${STUDY_BINDINGS[2]}"' in text
    assert 'WINDOW_ID="${STUDY_BINDINGS[3]}"' in text
    assert 'WINDOW_TOKEN="${STUDY_BINDINGS[4]}"' in text
    assert 'LABEL_FAMILY_ID="${STUDY_BINDINGS[5]}"' in text
    assert '--evaluation-id "$EVALUATION_ID"' in text
    assert "win_0930_0933" not in text
    assert "intraday_open3m_vwap0944_0945_v1" not in text
    assert (
        'REGISTRY="PLAN/factor_preregister_2026q2_intraday_feasibility_v3.yaml"'
        not in text
    )
    assert "business revision must be a full lowercase Git SHA" in text
    assert "output root already exists without launcher ownership" in text
    assert '[[ "$NO_RESUME" -eq 1 ]]' in text
    assert "--resume) die" in text
    assert "--canary-debug-max-rows 10000000" in text
    assert "--canary-debug-max-bytes 536870912" in text
    assert 'die "evaluation_smoke requires exactly one day"' in text
    assert 'die "evaluation_smoke requires --build-labels"' in text
    assert 'die "evaluation_smoke requires a canary manifest"' in text
    assert "evaluation_smoke canary manifest identity mismatch" in text
    assert 'die "frozen_single_day date is frozen"' in text
    assert 'die "frozen_single_day cannot build labels"' in text
    assert "local response_mode=fused_scan" in text
    assert 'if [[ "$phase" = evaluation ]]; then' in text
    assert "response_mode=optimized" in text
    assert '--response-execution-mode "$response_mode"' in text
    assert (
        'run_panel evaluation sufficient stream \\\n'
        '      --frozen-parameters-root "$ACTIVE_FROZEN_PARAMETERS_ROOT" \\\n'
        "      --capture-exactness-evidence \\\n"
        "      --frozen-calibration-replay"
    ) in text
    assert (
        'run_panel evaluation sufficient stream \\\n'
        '      --frozen-parameters-root "$ACTIVE_FROZEN_PARAMETERS_ROOT" \\\n'
        '      --codes "$CANARY_CODES"'
    ) in text


@pytest.mark.skipif(not POSIX_BASH, reason="POSIX bash is unavailable")
def test_wrapper_has_valid_shell_and_all_task_routes() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
    text = SCRIPT.read_text(encoding="utf-8")
    for task in TASKS:
        assert task in text
    assert "--resume) die" in text
    assert "--no-resume" in text
    assert "run_guarded.py" not in text
    assert (
        'if [[ "$TASK" = five_day_calibration ]]; then'
        in text
    )
    assert "--selection-dates 2026-03-23,2026-03-24,2026-03-25" in text
    assert "--stability-dates 2026-03-26,2026-03-27" in text
    fixed_branch = text.split(
        'if [[ "$TASK" = five_day_calibration ]]; then', 1
    )[1].split("    fi", 1)[0].split("    else", 1)[1]
    assert "--quantity-grid" not in fixed_branch
    assert "--price-grid" not in fixed_branch
    assert 'KERNEL_LOCAL_ROOT="$HOT_SCRATCH_ROOT/kernel-calibration"' in text
    assert 'KERNEL_LOCAL_SPOOL_ROOT="$KERNEL_LOCAL_ROOT/spool"' in text
    assert '--scratch-root "$KERNEL_LOCAL_SPOOL_ROOT"' in text
    assert '--scratch-root "$PERSISTENT_SCRATCH_ROOT"' not in fixed_branch
    assert 'KERNEL_LOCAL_FS_TYPE="$(stat -f -c %T ' in text
    assert "kernel calibration spool root must not use FUSE/object storage" in text
    assert 'cp -- "$KERNEL_LOCAL_JSON" "$OUTPUT_ROOT/kernel_scales.json"' in text
    assert (
        'cp -- "$KERNEL_LOCAL_REPORT" "$OUTPUT_ROOT/kernel_scales.md"' in text
    )
    assert 'KERNEL_SCALE_SHA256SUMS' in text
    assert 'rmdir "$KERNEL_LOCAL_SPOOL_ROOT" "$KERNEL_LOCAL_ROOT"' in text


def _base(root: Path) -> list[str]:
    return [
        "bash",
        str(SCRIPT),
        "--task",
        "canary_select",
        "--business-revision",
        "a" * 40,
        "--study-config",
        "study.yaml",
        "--output-root",
        str(root),
        "--persistent-scratch-root",
        str(root.parent / "persistent"),
        "--hot-scratch-root",
        str(root.parent / "hot"),
        "--start",
        "2026-03-25",
        "--end",
        "2026-03-25",
        "--mode",
        "sufficient_stream",
        "--no-build-labels",
        "--no-resume",
    ]


@pytest.mark.skipif(not POSIX_BASH, reason="POSIX bash is unavailable")
@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda command: command.__setitem__(3, "unknown"), "unknown task"),
        (lambda command: command.__setitem__(5, ""), "business revision"),
        (
            lambda command: command.__setitem__(
                command.index("sufficient_stream"), "unknown"
            ),
            "unknown mode",
        ),
        (lambda command: command.remove("--no-resume"), "no-resume"),
    ],
)
def test_wrapper_rejects_invalid_contract(
    tmp_path: Path, mutate, message: str
) -> None:
    command = _base(tmp_path / "out")
    mutate(command)
    completed = subprocess.run(command, capture_output=True, text=True)
    assert completed.returncode != 0
    assert message in completed.stderr


@pytest.mark.skipif(not POSIX_BASH, reason="POSIX bash is unavailable")
def test_wrapper_rejects_arbitrary_existing_root(tmp_path: Path) -> None:
    output = tmp_path / "out"
    output.mkdir()
    completed = subprocess.run(
        _base(output),
        capture_output=True,
        text=True,
    )
    assert completed.returncode != 0
    assert "without launcher ownership" in completed.stderr
