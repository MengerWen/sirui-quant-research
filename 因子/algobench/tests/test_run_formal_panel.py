from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "run_formal_panel.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("run_formal_panel_cli", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (
            [],
            {
                "workers": 2,
                "compute_workers": 16,
                "compute_queue_depth": None,
                "parser_threads_per_stream": 4,
                "materialized_day_limit": 2,
                "worker_internal_threads": 1,
                "emit_stock_day_progress": True,
            },
        ),
        (
            [
                "--workers",
                "3",
                "--compute-workers",
                "2",
                "--compute-queue-depth",
                "6",
                "--parser-threads",
                "5",
            ],
            {
                "workers": 3,
                "compute_workers": 2,
                "compute_queue_depth": 6,
                "parser_threads_per_stream": 5,
                "materialized_day_limit": 2,
                "worker_internal_threads": 1,
                "emit_stock_day_progress": True,
            },
        ),
    ],
)
def test_cli_forwards_fixed_scheduler_settings(monkeypatch, arguments, expected):
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())

    def fake_run_formal_panel(cfg, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            dates=(),
            processed_dates=(),
            skipped_dates=(),
            failed_dates=(),
        )

    monkeypatch.setattr(module, "run_formal_panel", fake_run_formal_panel)

    assert module.main(arguments) == 0
    assert {
        key: captured[key]
        for key in (
            "workers",
            "compute_workers",
            "compute_queue_depth",
            "parser_threads_per_stream",
            "materialized_day_limit",
            "worker_internal_threads",
            "emit_stock_day_progress",
        )
    } == expected


def test_cli_forwards_independent_output_root_without_resume(
    tmp_path,
    monkeypatch,
) -> None:
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())

    def fake_run_formal_panel(cfg, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            dates=("2020-01-02",),
            processed_dates=("2020-01-02",),
            skipped_dates=(),
            failed_dates=(),
        )

    monkeypatch.setattr(module, "run_formal_panel", fake_run_formal_panel)
    canary_root = tmp_path / "independent-canary"

    assert module.main(["--output-root", str(canary_root)]) == 0
    assert captured["output_root"] == canary_root
    assert captured["resume"] is False


def test_cli_normalises_deduplicates_and_forwards_szse_canary_codes(monkeypatch):
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())

    def fake_run_formal_panel(cfg, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            dates=(),
            processed_dates=(),
            skipped_dates=(),
            failed_dates=(),
        )

    monkeypatch.setattr(module, "run_formal_panel", fake_run_formal_panel)

    assert module.main(["--codes", "725,300059,000725"]) == 0
    assert captured["codes"] == ("000725", "300059")


def test_cli_rejects_non_szse_canary_codes():
    module = _load_module()

    with pytest.raises(SystemExit):
        module.build_parser().parse_args(["--codes", "600000"])


def test_cli_forwards_complete_worker_profile_target(tmp_path, monkeypatch):
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())
    monkeypatch.setattr(
        module,
        "run_formal_panel",
        lambda cfg, **kwargs: (
            captured.update(kwargs)
            or SimpleNamespace(
                dates=(),
                processed_dates=(),
                skipped_dates=(),
                failed_dates=(),
            )
        ),
    )
    profile_output = tmp_path / "worker.pstats"

    assert module.main(
        [
            "--profile-code",
            "725",
            "--profile-date",
            "2024-01-02",
            "--profile-output",
            str(profile_output),
        ]
    ) == 0

    assert captured["profile_code"] == "000725"
    assert captured["profile_date"] == "2024-01-02"
    assert captured["profile_output"] == profile_output


@pytest.mark.parametrize(
    "arguments",
    [
        ["--profile-code", "000725"],
        ["--profile-date", "2024-01-02"],
        ["--profile-output", "profile.pstats"],
    ],
)
def test_cli_rejects_incomplete_worker_profile_target(arguments):
    module = _load_module()

    with pytest.raises(ValueError, match="must be provided together"):
        module.main(arguments)


def test_cli_train_artifact_mode_defaults_full_and_forwards_explicit_shadow(monkeypatch):
    module = _load_module()
    defaults = module.build_parser().parse_args([])
    assert defaults.train_artifact_mode == "full"
    assert defaults.pair_scoring_mode == "store"
    assert defaults.event_replay_mode == "legacy"
    assert defaults.response_execution_mode == "legacy"
    assert defaults.capture_exactness_evidence is False
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())

    def fake_run_formal_panel(cfg, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            dates=(), processed_dates=(), skipped_dates=(), failed_dates=()
        )

    monkeypatch.setattr(module, "run_formal_panel", fake_run_formal_panel)
    assert module.main(
        [
            "--train-artifact-mode",
            "shadow",
            "--pair-scoring-mode",
            "shadow",
            "--event-replay-mode",
            "shadow",
            "--response-execution-mode",
            "optimized",
            "--capture-exactness-evidence",
        ]
    ) == 0
    assert captured["train_artifact_mode"] == "shadow"
    assert captured["pair_scoring_mode"] == "shadow"
    assert captured["event_replay_mode"] == "shadow"
    assert captured["response_execution_mode"] == "optimized"
    assert captured["capture_exactness_evidence"] is True


def test_cli_forwards_required_derived_scratch_and_bucket_count(
    tmp_path, monkeypatch
) -> None:
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())
    monkeypatch.setattr(
        module,
        "run_formal_panel",
        lambda cfg, **kwargs: (
            captured.update(kwargs)
            or SimpleNamespace(
                dates=(),
                processed_dates=(),
                skipped_dates=(),
                failed_dates=(),
            )
        ),
    )

    scratch = tmp_path / "derived"
    assert module.main(
        [
            "--derived-scratch-root",
            str(scratch),
            "--derived-bucket-count",
            "8",
        ]
    ) == 0
    assert captured["derived_scratch_root"] == scratch
    assert captured["derived_bucket_count"] == 8


def test_cli_repeated_evaluation_ids_select_multiwindow_runner(monkeypatch) -> None:
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())

    def fake_run_formal_windows(cfg, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            dates=("2024-01-02",),
            window_runs={
                "open1h_v1": SimpleNamespace(
                    processed_dates=("2024-01-02",),
                    skipped_dates=(),
                    failed_dates=(),
                ),
                "open3m_v1": SimpleNamespace(
                    processed_dates=("2024-01-02",),
                    skipped_dates=(),
                    failed_dates=(),
                ),
            },
            scheduler_run=None,
        )

    monkeypatch.setattr(module, "run_formal_windows", fake_run_formal_windows)
    monkeypatch.setattr(
        module,
        "run_formal_panel",
        lambda *_args, **_kwargs: pytest.fail("single-window runner was called"),
    )
    ids = (
        "interday_open1h_formal9_v1",
        "intraday_open3m_vwap0944_0945_v1",
    )

    assert module.main(
        [value for evaluation_id in ids for value in ("--evaluation-id", evaluation_id)]
    ) == 0
    assert captured["evaluation_ids"] == ids
    assert captured["evaluation_config"] == module.DEFAULT_FORMAL_EVALUATION_CONFIG
    assert captured["build_labels"] is True
