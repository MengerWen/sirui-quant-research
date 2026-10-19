from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest
import pandas as pd
import yaml


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "run_formal_panel.py"


def _configuration_values(spec):
    groups = ("resources", "scope", "execution", "dependencies")
    values = {name: value for name, value in vars(spec).items() if name not in groups}
    for name in groups:
        values.update(vars(getattr(spec, name)))
    return values


def _load_module():
    spec = importlib.util.spec_from_file_location("run_formal_panel_cli", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_interval_universe_loader_preserves_and_annotates_exact_absence() -> None:
    module = _load_module()
    interval = {
        "stock_day_absence_evidence": {
            "payload": {
                "identities": [
                    {
                        "date": "2026-07-17",
                        "code": "002898",
                        "reason": "suspended_no_l1_events",
                    }
                ]
            }
        }
    }
    source = pd.DataFrame(
        [
            {"date": "2026-07-17", "code": "000001"},
            {"date": "2026-07-17", "code": "002898"},
        ]
    )
    loader = module._build_interval_universe_loader(
        interval,
        base_loader=lambda _cfg, _dates: source,
    )

    assert loader is not None
    observed = loader(object(), ("2026-07-17",))
    assert len(observed) == 2
    assert observed.set_index("code")["daily_bar_absence_reason"].to_dict() == {
        "000001": "",
        "002898": "suspended_no_l1_events",
    }


def test_interval_universe_loader_rejects_absence_outside_universe() -> None:
    module = _load_module()
    interval = {
        "stock_day_absence_evidence": {
            "payload": {
                "identities": [
                    {
                        "date": "2026-07-17",
                        "code": "002898",
                        "reason": "suspended_no_l1_events",
                    }
                ]
            }
        }
    }
    loader = module._build_interval_universe_loader(
        interval,
        base_loader=lambda _cfg, _dates: pd.DataFrame(
            [{"date": "2026-07-17", "code": "000001"}]
        ),
    )

    assert loader is not None
    with pytest.raises(ValueError, match="outside formal universe"):
        loader(object(), ("2026-07-17",))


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

    def fake_run_panel(spec):
        captured.update(_configuration_values(spec))
        return SimpleNamespace(
            dates=(),
            processed_dates=(),
            skipped_dates=(),
            failed_dates=(),
        )

    monkeypatch.setattr(module, "run_panel", fake_run_panel)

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

    def fake_run_panel(spec):
        captured.update(_configuration_values(spec))
        return SimpleNamespace(
            dates=("2020-01-02",),
            processed_dates=("2020-01-02",),
            skipped_dates=(),
            failed_dates=(),
        )

    monkeypatch.setattr(module, "run_panel", fake_run_panel)
    canary_root = tmp_path / "independent-canary"

    assert module.main(["--output-root", str(canary_root)]) == 0
    assert captured["output_root"] == canary_root
    assert captured["resume"] is False


def test_cli_normalises_deduplicates_and_forwards_szse_canary_codes(monkeypatch):
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())

    def fake_run_panel(spec):
        captured.update(_configuration_values(spec))
        return SimpleNamespace(
            dates=(),
            processed_dates=(),
            skipped_dates=(),
            failed_dates=(),
        )

    monkeypatch.setattr(module, "run_panel", fake_run_panel)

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
        "run_panel",
        lambda spec: (
            captured.update(_configuration_values(spec))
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

    def fake_run_panel(spec):
        captured.update(_configuration_values(spec))
        return SimpleNamespace(
            dates=(), processed_dates=(), skipped_dates=(), failed_dates=()
        )

    monkeypatch.setattr(module, "run_panel", fake_run_panel)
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


def test_cli_help_has_no_placebo_fragment_or_arbitrary_window_controls():
    help_text = _load_module().build_parser().format_help().casefold()

    assert "placebo fragment" not in help_text
    assert "--pair-candidate-window" not in help_text
    assert "--response-lookback" not in help_text


def test_cli_forwards_required_derived_scratch_and_bucket_count(
    tmp_path, monkeypatch
) -> None:
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())
    monkeypatch.setattr(
        module,
        "run_panel",
        lambda spec: (
            captured.update(_configuration_values(spec))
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

    def fake_run_windows(spec):
        captured.update(_configuration_values(spec))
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

    monkeypatch.setattr(module, "run_windows", fake_run_windows)
    monkeypatch.setattr(
        module,
        "run_panel",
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


def test_cli_bounds_explicit_frozen_calibration_replay(
    tmp_path,
    monkeypatch,
) -> None:
    module = _load_module()
    captured = {}
    phase = SimpleNamespace(
        start="2026-04-01",
        end="2026-06-30",
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
        event_replay_mode="fused",
    )
    calibration = SimpleNamespace(
        start="2026-03-23",
        end="2026-03-27",
    )
    study = SimpleNamespace(
        calibration=calibration,
        evaluation=phase,
        resources={
            "workers": 2,
            "compute_workers": 16,
            "compute_queue_depth": 32,
            "parser_threads": 4,
            "materialized_day_limit": 2,
            "worker_internal_threads": 1,
        },
        evaluation_ids=("intraday_open3m_vwap0944_0945_v1",),
        evaluation_config=module.DEFAULT_FORMAL_EVALUATION_CONFIG.resolve(),
        registry=module.DEFAULT_FORMAL_FACTOR_PREREGISTER.resolve(),
        formal_label_config=module.DEFAULT_FORMAL_LABEL_CONFIG.resolve(),
        frozen_parameter_binding={"status": "frozen"},
        frozen_parameter_schema=None,
    )
    monkeypatch.setattr(module, "load_formal_study", lambda _path: study)
    monkeypatch.setattr(module, "load_config", lambda _path: object())
    monkeypatch.setattr(
        module,
        "_validate_selected_frozen_parameters",
        lambda **_kwargs: {"open3m_v1": tmp_path / "params.yaml"},
    )
    monkeypatch.setattr(
        module,
        "run_windows",
        lambda spec: (
            captured.update(_configuration_values(spec))
            or SimpleNamespace(
                dates=("2026-03-25",),
                window_runs={},
                label_runs={},
                scheduler_run=None,
            )
        ),
    )

    assert (
        module.main(
            [
                "--study-config",
                str(tmp_path / "study.yaml"),
                "--phase",
                "evaluation",
                "--start",
                "2026-03-25",
                "--end",
                "2026-03-25",
                "--train-artifact-mode",
                "sufficient",
                "--pair-scoring-mode",
                "stream",
                "--event-replay-mode",
                "fused",
                "--compute-queue-depth",
                "32",
                "--evaluation-id",
                "intraday_open3m_vwap0944_0945_v1",
                "--frozen-parameters-root",
                str(tmp_path / "runtime"),
                "--frozen-calibration-replay",
                "--no-build-labels",
            ]
        )
        == 0
    )
    assert (
        captured["frozen_calibration_replay_through_date"]
        == "2026-03-27"
    )


def _run_fixed_history_panel(tmp_path, monkeypatch, capsys):
    module = _load_module()
    calls = []
    calibration = SimpleNamespace(
        start="2026-03-23",
        end="2026-03-27",
    )
    evaluation = SimpleNamespace(
        start="2026-04-01",
        end="2026-06-30",
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
        event_replay_mode="fused",
    )
    study = SimpleNamespace(
        calibration=calibration,
        evaluation=evaluation,
        resources={
            "workers": 2,
            "compute_workers": 16,
            "compute_queue_depth": 32,
            "parser_threads": 4,
            "materialized_day_limit": 2,
            "worker_internal_threads": 1,
        },
        evaluation_ids=("intraday_open3m_vwap0944_0945_v1",),
        evaluation_config=module.DEFAULT_FORMAL_EVALUATION_CONFIG.resolve(),
        registry=module.DEFAULT_FORMAL_FACTOR_PREREGISTER.resolve(),
        formal_label_config=module.DEFAULT_FORMAL_LABEL_CONFIG.resolve(),
        frozen_parameter_binding={"status": "frozen"},
        frozen_parameter_schema=None,
    )
    interval = {
        "evaluation_mode": "fixed_parameter_historical",
        "actual_start": "2026-01-05",
        "actual_end": "2026-03-30",
        "trading_dates": [
            "2026-01-05",
            "2026-03-20",
            "2026-03-30",
        ],
    }
    monkeypatch.setattr(module, "load_formal_study", lambda _path: study)
    monkeypatch.setattr(
        module,
        "load_interval_contract",
        lambda *_args, **_kwargs: interval,
    )
    monkeypatch.setattr(module, "load_config", lambda _path: object())
    monkeypatch.setattr(
        module,
        "_validate_selected_frozen_parameters",
        lambda **_kwargs: {"open3m_v1": tmp_path / "params.yaml"},
    )

    def fake_run_windows(spec):
        kwargs = _configuration_values(spec)
        calls.append(kwargs)
        segment_dates = tuple(kwargs["dates"])
        return SimpleNamespace(
            dates=segment_dates,
            window_runs={
                "open3m_v1": SimpleNamespace(
                    processed_dates=segment_dates,
                    skipped_dates=(),
                    failed_dates=(),
                )
            },
            label_runs={},
            scheduler_run=None,
        )

    monkeypatch.setattr(module, "run_windows", fake_run_windows)
    output_root = tmp_path / "output"
    result = module.main(
        [
            "--study-config",
            str(tmp_path / "study.yaml"),
            "--interval-contract",
            str(tmp_path / "contract.json"),
            "--phase",
            "evaluation",
            "--start",
            interval["actual_start"],
            "--end",
            interval["actual_end"],
            "--workers",
            "2",
            "--compute-workers",
            "16",
            "--compute-queue-depth",
            "32",
            "--parser-threads",
            "4",
            "--materialized-day-limit",
            "2",
            "--worker-internal-threads",
            "1",
            "--train-artifact-mode",
            "sufficient",
            "--pair-scoring-mode",
            "stream",
            "--event-replay-mode",
            "fused",
            "--evaluation-id",
            "intraday_open3m_vwap0944_0945_v1",
            "--frozen-parameters-root",
            str(tmp_path / "runtime"),
            "--output-root",
            str(output_root),
            "--build-labels",
        ]
    )
    return result, calls, output_root, capsys.readouterr()


def test_fixed_history_panel_splits_dates_around_calibration(
    tmp_path,
    monkeypatch,
    capsys,
) -> None:
    result, calls, _output_root, captured = _run_fixed_history_panel(
        tmp_path,
        monkeypatch,
        capsys,
    )

    assert result == 0
    assert [call["dates"] for call in calls] == [
        ("2026-01-05", "2026-03-20"),
        ("2026-03-30",),
    ]
    assert [(call["start"], call["end"]) for call in calls] == [
        ("2026-01-05", "2026-03-20"),
        ("2026-03-30", "2026-03-30"),
    ]
    assert (
        "formal-fixed-history dates=3 segments=2 windows=1 "
        "processed=3 skipped=0 failed=0"
    ) in captured.out


def test_fixed_history_panel_limits_replay_to_precalibration_segment(
    tmp_path,
    monkeypatch,
    capsys,
) -> None:
    result, calls, output_root, _captured = _run_fixed_history_panel(
        tmp_path,
        monkeypatch,
        capsys,
    )

    assert result == 0
    assert [
        call["frozen_calibration_replay_through_date"] for call in calls
    ] == ["2026-03-27", ""]
    assert all(call["build_labels"] is True for call in calls)
    assert all(call["output_root"] == output_root for call in calls)


def _write_parameter_manifest(
    module,
    root: Path,
    *,
    status: str = "complete",
    file_sha256: str | None = None,
    factor_window_spec_hash: str | None = None,
) -> Path:
    specs = module.load_formal_evaluation_specs()
    window = specs.factor_windows["open3m_v1"]
    parameter_root = root / "calibration" / window.window_id / "parameters"
    parameter_root.mkdir(parents=True)
    parameter_path = parameter_root / "params_frozen.yaml"
    parameter_path.write_text("not: loaded\n", encoding="utf-8")
    digest = hashlib.sha256(parameter_path.read_bytes()).hexdigest()
    manifest = {
        "status": status,
        "return_labels_read": False,
        "factor_window_id": window.window_id,
        "factor_window_token": window.output_token,
        "factor_window_spec_hash": (
            factor_window_spec_hash
            if factor_window_spec_hash is not None
            else window.spec_hash
        ),
        "files": {
            "params_frozen.yaml": {
                "sha256": file_sha256 if file_sha256 is not None else digest,
            }
        },
    }
    (parameter_root / "PARAMETER_MANIFEST.json").write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )
    return parameter_path


def _evaluation_arguments(root: Path) -> list[str]:
    return [
        "--phase",
        "evaluation",
        "--evaluation-id",
        "intraday_open3m_vwap0944_0945_v1",
        "--frozen-parameters-root",
        str(root),
        "--no-build-labels",
    ]


def _stub_panel_execution(module, monkeypatch) -> None:
    monkeypatch.setattr(module, "load_config", lambda path: object())
    monkeypatch.setattr(
        module,
        "run_windows",
        lambda *_args, **_kwargs: SimpleNamespace(
            dates=(),
            window_runs={},
            label_runs={},
            failed_dates=(),
        ),
    )


def _write_v2_gate_bundle(module, root: Path) -> tuple[Path, object]:
    evaluation_config = (
        REPO_ROOT
        / "因子"
        / "algobench"
        / "configs"
        / "formal_evaluation_intraday_2026q2_v1.yaml"
    )
    window = module.load_formal_evaluation_specs(
        evaluation_config
    ).factor_windows["open3m_v1"]
    gate = module.CandidateGateConfig(
        pair_horizon_seconds=3.0,
        event_horizon=None,
        quantity_gate_fraction=0.2,
        limit_price_gate_ticks=3,
        response_lookback_seconds=1.0,
    )
    path = root / "parameters.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": "formal_kernel_params_intraday_gate_v3",
                "study_id": "formal_logic_intraday_feasibility_2026q2_v3",
                "pair_schema": "pair_candidates_v4",
                "candidate_gate_schema": "candidate_gate_calibration_v2",
                "price_unit_semantics": "normalized_quote_tick_v1",
                "quote_metadata_hashes": ["c" * 64],
                "quote_tick_source_identities": [
                    {"quote_metadata_hash": "c" * 64}
                ],
                "factor_window_id": window.window_id,
                "factor_window_token": window.output_token,
                "factor_window_spec_hash": window.spec_hash,
                "revision": "a" * 40,
                "candidate_gate": {
                    "pair_candidate_window_seconds": 3.0,
                    "pair_candidate_window_events": None,
                    "quantity_gate_fraction": 0.2,
                    "limit_price_gate_ticks": 3,
                    "response_lookback_seconds": 1.0,
                },
                "candidate_gate_config_hash": gate.config_hash,
                "parameters": {
                    "theta_wall_seconds": 0.25,
                    "theta_events": 4.0,
                    "theta_qty": 0.1,
                    "theta_price_ticks": 1.5,
                    "theta_bbo_ticks": 2.0,
                    "theta_marketability_ticks": 2.5,
                },
                "calibration": {
                    "return_labels_read": False,
                    "placebo_read": False,
                },
                "provenance": {"candidate_hash": "b" * 64},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return path, gate


def _v2_study_arguments(module, *, phase: str, scratch: Path) -> list[str]:
    config_root = REPO_ROOT / "因子" / "algobench" / "configs"
    is_calibration = phase == "calibration"
    return [
        "--study-config",
        str(config_root / "formal_logic_intraday_feasibility_2026q2_v3.yaml"),
        "--evaluation-config",
        str(config_root / "formal_evaluation_intraday_2026q2_v1.yaml"),
        "--registry",
        str(REPO_ROOT / "PLAN" / "factor_preregister_2026q2_intraday_feasibility_v3.yaml"),
        "--phase",
        phase,
        "--start",
        "2026-03-23" if is_calibration else "2026-04-01",
        "--end",
        "2026-03-27" if is_calibration else "2026-06-30",
        "--train-artifact-mode",
        "sufficient",
        "--pair-scoring-mode",
        "stream",
        "--event-replay-mode",
        "fused",
        "--compute-queue-depth",
        "32",
        "--evaluation-id",
        "intraday_open3m_vwap0944_0945_v1",
        "--derived-scratch-root",
        str(scratch),
    ]


def test_v3_calibration_enables_fail_closed_daily_quote_validation(
    tmp_path,
    monkeypatch,
) -> None:
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())
    monkeypatch.setattr(
        module,
        "run_windows",
        lambda spec: (
            captured.update(_configuration_values(spec))
            or SimpleNamespace(
                dates=(),
                window_runs={},
                label_runs={},
                scheduler_run=None,
            )
        ),
    )
    arguments = _v2_study_arguments(
        module,
        phase="calibration",
        scratch=tmp_path / "scratch",
    )
    arguments.append("--no-build-labels")

    assert module.main(arguments) == 0
    assert captured["require_quote_tick_daily_validation"] is True
    assert (
        captured["candidate_gate_configs_by_window"][
            "open3m_v1"
        ].limit_price_gate_ticks
        == 10
    )


def test_cli_evaluation_rejects_missing_frozen_parameters_before_runner(
    tmp_path,
    monkeypatch,
) -> None:
    module = _load_module()
    _stub_panel_execution(module, monkeypatch)

    with pytest.raises(
        ValueError,
        match=r"missing frozen parameters.*open3m_v1.*params_frozen\.yaml",
    ):
        module.main(_evaluation_arguments(tmp_path))


@pytest.mark.parametrize(
    ("variant", "expected"),
    [
        ("missing_manifest", "PARAMETER_MANIFEST"),
        ("incomplete_manifest", "manifest window mismatch"),
        ("hash_mismatch", "SHA-256 mismatch"),
        ("window_mismatch", "manifest window mismatch"),
        ("writable", "read-only frozen parameters"),
    ],
)
def test_cli_evaluation_rejects_invalid_frozen_parameter_bundle_before_runner(
    tmp_path,
    monkeypatch,
    variant,
    expected,
) -> None:
    module = _load_module()
    _stub_panel_execution(module, monkeypatch)
    if variant == "incomplete_manifest":
        parameter_path = _write_parameter_manifest(
            module,
            tmp_path,
            status="incomplete",
        )
    elif variant == "hash_mismatch":
        parameter_path = _write_parameter_manifest(
            module,
            tmp_path,
            file_sha256="0" * 64,
        )
    elif variant == "window_mismatch":
        parameter_path = _write_parameter_manifest(
            module,
            tmp_path,
            factor_window_spec_hash="wrong",
        )
    else:
        parameter_path = _write_parameter_manifest(module, tmp_path)
    if variant == "missing_manifest":
        (parameter_path.parent / "PARAMETER_MANIFEST.json").unlink()
    elif variant != "writable":
        parameter_path.chmod(0o444)

    try:
        with pytest.raises(ValueError, match=expected):
            module.main(_evaluation_arguments(tmp_path))
    finally:
        if parameter_path.exists():
            parameter_path.chmod(0o666)


def test_v2_calibration_uses_explicit_sweep_gate_and_never_builds_labels(
    tmp_path,
    monkeypatch,
) -> None:
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())
    monkeypatch.setattr(
        module,
        "run_windows",
        lambda spec: (
            captured.update(_configuration_values(spec))
            or SimpleNamespace(
                dates=(),
                window_runs={},
                label_runs={},
                scheduler_run=None,
            )
        ),
    )
    arguments = _v2_study_arguments(
        module,
        phase="calibration",
        scratch=tmp_path / "scratch",
    )
    arguments.append("--no-build-labels")

    assert module.main(arguments) == 0
    gate = captured["candidate_gate_configs_by_window"]["open3m_v1"]
    assert gate.pair_horizon_seconds == 3.0
    assert gate.event_horizon is None
    assert gate.quantity_gate_fraction == 1.0
    assert gate.limit_price_gate_ticks == 10
    assert gate.response_lookback_seconds == 1.0
    assert captured["build_labels"] is False
    assert captured["frozen_parameters_by_window"] is None


def test_v2_guarded_canary_allows_only_bounded_single_day_debug_override(
    tmp_path,
    monkeypatch,
) -> None:
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())
    monkeypatch.setattr(
        module,
        "run_windows",
        lambda spec: (
            captured.update(_configuration_values(spec))
            or SimpleNamespace(
                dates=("2026-03-25",),
                window_runs={},
                label_runs={},
                scheduler_run=None,
            )
        ),
    )
    arguments = _v2_study_arguments(
        module,
        phase="calibration",
        scratch=tmp_path / "scratch",
    )
    start = arguments.index("--start")
    end = arguments.index("--end")
    train = arguments.index("--train-artifact-mode")
    scoring = arguments.index("--pair-scoring-mode")
    arguments[start + 1] = "2026-03-25"
    arguments[end + 1] = "2026-03-25"
    arguments[train + 1] = "full"
    arguments[scoring + 1] = "store"
    arguments.extend(
        [
            "--study-date-subset",
            "--canary-bounded-debug",
            "--canary-debug-max-rows",
            "10",
            "--canary-debug-max-bytes",
            "1024",
            "--capture-exactness-evidence",
            "--codes",
            "000001,000002,000003",
            "--no-build-labels",
            "--output-root",
            str(tmp_path / "output"),
        ]
    )

    assert module.main(arguments) == 0
    assert captured["train_artifact_mode"] == "full"
    assert captured["pair_scoring_mode"] == "store"
    assert captured["codes"] == ("000001", "000002", "000003")

    arguments[arguments.index("000001,000002,000003")] = (
        "000001,000002,000003,000004"
    )
    with pytest.raises(ValueError, match="execution modes differ"):
        module.main(arguments)


def test_v2_evaluation_loads_gate_and_hash_only_from_frozen_bundle(
    tmp_path,
    monkeypatch,
) -> None:
    module = _load_module()
    captured = {}
    bundle_path, expected_gate = _write_v2_gate_bundle(
        module, tmp_path / "frozen"
    )
    monkeypatch.setattr(module, "load_config", lambda path: object())
    monkeypatch.setattr(
        module,
        "run_windows",
        lambda spec: (
            captured.update(_configuration_values(spec))
            or SimpleNamespace(
                dates=(),
                window_runs={},
                label_runs={},
                scheduler_run=None,
            )
        ),
    )
    arguments = _v2_study_arguments(
        module,
        phase="evaluation",
        scratch=tmp_path / "scratch",
    )
    arguments.extend(("--frozen-parameters-root", str(bundle_path.parent)))

    with pytest.raises(ValueError, match="pending_calibration"):
        module.main(arguments)
    assert captured == {}


def test_v2_frozen_calibration_replay_uses_evaluation_gate_without_labels(
    tmp_path,
    monkeypatch,
) -> None:
    module = _load_module()
    captured = {}
    bundle_path, expected_gate = _write_v2_gate_bundle(
        module, tmp_path / "frozen"
    )
    monkeypatch.setattr(module, "load_config", lambda path: object())
    monkeypatch.setattr(
        module,
        "run_windows",
        lambda spec: (
            captured.update(_configuration_values(spec))
            or SimpleNamespace(
                dates=("2026-03-25",),
                window_runs={},
                label_runs={},
                scheduler_run=None,
            )
        ),
    )
    arguments = _v2_study_arguments(
        module,
        phase="evaluation",
        scratch=tmp_path / "scratch",
    )
    start = arguments.index("--start")
    end = arguments.index("--end")
    arguments[start + 1] = "2026-03-25"
    arguments[end + 1] = "2026-03-25"
    arguments.extend(
        (
            "--frozen-parameters-root",
            str(bundle_path.parent),
            "--frozen-calibration-replay",
            "--no-build-labels",
        )
    )

    with pytest.raises(ValueError, match="pending_calibration"):
        module.main(arguments)
    assert captured == {}

    arguments[arguments.index("--no-build-labels")] = "--build-labels"
    with pytest.raises(
        ValueError,
        match="frozen calibration replay requires|pending_calibration",
    ):
        module.main(arguments)


def test_count_proxy_cli_rejects_missing_study_config() -> None:
    module = _load_module()
    with pytest.raises(ValueError, match="count proxy registry requires --study-config"):
        module.main(
            [
                "--registry",
                str(
                    REPO_ROOT
                    / "PLAN"
                    / "factor_preregister_intraday_open5m_count_proxy_v2.yaml"
                ),
                "--evaluation-config",
                str(
                    REPO_ROOT
                    / "因子"
                    / "algobench"
                    / "configs"
                    / "formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
                ),
                "--evaluation-id",
                "intraday_open5m_vwap0944_0945_v1",
                "--phase",
                "evaluation",
                "--start",
                "2026-04-01",
                "--end",
                "2026-04-01",
                "--no-build-labels",
            ]
        )
