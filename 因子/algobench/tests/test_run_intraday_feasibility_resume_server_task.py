from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = (
    REPO_ROOT
    / "scripts"
    / "run_intraday_feasibility_resume_server_task.sh"
)
BUSINESS_REVISION = "a429f9f99b2e5a1475ea39d9529f64003461b423"
SEMANTIC_PATHS = (
    "因子/algobench/src",
    "因子/clusterlob/src",
    "因子/factor_lab/src",
    "因子/lowlat/src",
    "lv2_snapshot_workspace/src",
    "因子/algobench/configs/formal_logic_intraday_feasibility_2026q2_v4.yaml",
    "因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml",
    "PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml",
    "scripts/run_formal_panel.py",
    "scripts/evaluate_formal_factors.py",
    "scripts/validate_intraday_study_outputs.py",
    "scripts/record_intraday_evaluation_stage.py",
)
POSIX_BASH = os.name != "nt" and shutil.which("bash") is not None


def test_resume_runner_declares_exact_fail_closed_contract() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    assert '[[ "$TASK" = evaluation_full_resume ]]' in text
    assert '[[ "$RESUME" -eq 1 ]]' in text
    assert "--no-resume) die" in text
    assert "business revision must be a full lowercase Git SHA" in text
    assert "execution revision must be a full lowercase Git SHA" in text
    assert '[[ -d "$SOURCE_OUTPUT" ]]' in text
    assert '[[ -d "$SOURCE_SCRATCH" ]]' in text
    assert 'SOURCE_RUNTIME_ROOT="$SOURCE_SCRATCH/runtime-bundle"' in text
    assert 'RUNTIME_BUNDLE.json' in text
    assert ".resume-launcher-owned" in text
    assert '[[ "$SOURCE_OUTPUT" != "$CONTINUATION_ROOT" ]]' in text
    assert 'git diff --exit-code "$BUSINESS_REVISION" "$EXECUTION_REVISION"' in text
    for path in SEMANTIC_PATHS:
        assert path in text
    assert 'jq -e' in text
    assert '"$SOURCE_EVIDENCE"' in text
    assert '"$RESUME_READINESS"' in text
    assert "externally_observed_not_independently_verified_in_source_logs" in text
    assert 'cp --no-clobber -- "$source"' in text


def test_resume_runner_uses_full_calendar_and_native_matchers() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    panel = text.split("run_resume_panel() {", 1)[1].split("\n}", 1)[0]

    assert "--start 2026-04-01" in panel
    assert "--end 2026-06-30" in panel
    assert '--frozen-parameters-root "$SOURCE_RUNTIME_ROOT"' in panel
    assert '--output-root "$SOURCE_OUTPUT/algobench"' in panel
    assert '--derived-scratch-root "$HOT_SCRATCH_ROOT/derived"' in panel
    assert "--study-date-subset" in panel
    assert "--build-labels" in panel
    assert "--resume" in panel
    assert "--no-resume" not in panel
    assert "--dates" not in panel
    assert "--codes" not in panel
    assert "run_formal_panel.py" in panel
    assert "formal-multiwindow dates=60 windows=1 processed=19 skipped=41 failed=0" in text
    assert "SUMMARY_COUNT" in text


def test_resume_runner_orders_post_audit_evaluation_and_validation() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    panel_index = text.index("stage_begin panel_labels")
    post_index = text.index("--mode post-panel")
    evaluation_index = text.index(
        "python -u scripts/evaluate_formal_factors.py",
        post_index,
    )
    validation_index = text.index(
        "python -u scripts/formal_study_control.py validate-resume",
        evaluation_index,
    )

    assert panel_index < post_index < evaluation_index < validation_index
    assert "--pre-resume-evidence" in text
    assert "reused_artifacts_unchanged == true" in text
    assert ".processed_date_count == 19" in text
    assert ".complete_date_count == 60" in text
    assert 'STAGE_LEDGER="$CONTINUATION_ROOT/' in text
    assert "EVALUATION_CONTINUATION_STAGES.json" in text
    assert 'SERVER_TASK_RESULT="$CONTINUATION_ROOT/SERVER_TASK_RESULT.json"' in text
    assert '> "$SOURCE_OUTPUT/RUN_MANIFEST.json"' not in text


def test_resume_runner_recovers_evaluation_in_business_checkout() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    assert "--resume-from-factor-evaluation)" in text
    assert "--resume-from-output-validation)" in text
    assert "--prior-continuation-root)" in text
    assert 'git clone --shared --no-checkout' in text
    assert 'git -C "$BUSINESS_CHECKOUT" checkout --detach "$BUSINESS_REVISION"' in text
    assert 'cd "$BUSINESS_CHECKOUT"' in text
    assert '--revision "$BUSINESS_REVISION"' in text
    assert (
        '"$PRIOR_CONTINUATION_ROOT/EVALUATION_CONTINUATION_STAGES.json"'
        in text
    )
    assert "prepare_formal_calibration_handoff" in text
    assert "scripts/build_hist_observations.py" in text
    assert (
        "python -u scripts/validate_intraday_study_outputs.py"
        not in text
    )
    assert '--business-validator \\\n' in text
    assert '--control-script-sha256 "$CONTROL_SCRIPT_SHA256"' in text
    assert "intraday_calibration_handoff_v2" in text
    assert "formal-calibration-handoff-v1" in text
    assert "v2 runtime bundle manifest hash mismatch" in text
    recovery = text.split(
        'EXPECTED_SUMMARY="formal-multiwindow',
        1,
    )[1].split("else", 1)[0]
    assert "run_resume_panel" not in recovery


def test_resume_runner_can_inherit_completed_factor_evaluation() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    assert 'RESUME_FROM_OUTPUT_VALIDATION=0' in text
    assert (
        '{"event":"inherit","stage":"factor_evaluation","status":"running"}'
        in text
    )
    assert "inherited factor evaluation artifacts changed" in text
    assert (
        ".stages.factor_evaluation.output_manifest_sha256"
        in text
    )


def test_resume_runner_reuses_only_exact_historical_observations() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    assert "validate_formal_observations" in text
    assert "partial historical observation publication is not reusable" in text
    assert '"event":"reuse","stage":"historical_observations"' in text
    assert ".tables.activity.row_count == 43197" in text
    assert (
        '"3339a8d7de35effe2d738c7e617e4b9153de7929a82119400e299b88dd33f4a0"'
        in text
    )
    assert "historical activity observation hash mismatch" in text
    assert "historical observation file inventory mismatch" in text
    assert 'sha256sum "$liquidity_membership"' in text
    assert 'liquidity_membership_file_sha256' in text


@pytest.mark.skipif(not POSIX_BASH, reason="POSIX bash is unavailable")
def test_resume_runner_has_valid_shell_syntax() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


@pytest.mark.skipif(not POSIX_BASH, reason="POSIX bash is unavailable")
@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--task", "evaluation_full"], "only evaluation_full_resume"),
        (
            [
                "--task",
                "evaluation_full_resume",
                "--business-revision",
                "short",
            ],
            "business revision",
        ),
        (
            [
                "--task",
                "evaluation_full_resume",
                "--business-revision",
                BUSINESS_REVISION,
                "--execution-revision",
                "short",
            ],
            "execution revision",
        ),
        (
            [
                "--task",
                "evaluation_full_resume",
                "--business-revision",
                BUSINESS_REVISION,
                "--execution-revision",
                "b" * 40,
                "--no-resume",
            ],
            "no-resume is forbidden",
        ),
    ],
)
def test_resume_runner_rejects_invalid_contract(
    extra: list[str],
    message: str,
) -> None:
    completed = subprocess.run(
        ["bash", str(SCRIPT), *extra],
        capture_output=True,
        text=True,
    )
    assert completed.returncode != 0
    assert message in completed.stderr
