from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import pytest

from algobench.formal_preregister_loader import load_count_proxy_registry


REPO_ROOT = Path(__file__).resolve().parents[3]
RENDERER_PATH = REPO_ROOT / "scripts/render_open5m_count_proxy_bank_launcher.py"
BUILDER_PATH = REPO_ROOT / "scripts/build_open5m_count_proxy_bank_result.py"
RUNNER_PATH = REPO_ROOT / "scripts/run_open5m_count_proxy_bank_server_task.sh"
RESUME_RUNNER_PATH = (
    REPO_ROOT / "scripts/run_open5m_count_proxy_bank_resume_server_task.sh"
)
PREPARER_PATH = (
    REPO_ROOT / "scripts/prepare_open5m_count_proxy_history_contract.py"
)
REVISION = "a" * 40
REGISTRY_PATH = (
    REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_cancel_phase_v1.yaml"
)
FROZEN_GATE_BUNDLE_HASH = (
    "809263ff18aba5e75f5a8843720d31ff3938f5b52c0a512d502b92cc5faf1004"
)


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


RENDERER = _load("open5m_renderer", RENDERER_PATH)
BUILDER = _load("open5m_builder", BUILDER_PATH)
PREPARER = _load("open5m_history_preparer", PREPARER_PATH)


def test_renderer_freezes_every_business_input_and_fresh_root_guard() -> None:
    output = "/home/wenjie/hdd-store/outputs/sirui/open5m_count_proxy_bank/test"
    scratch = "/home/wenjie/hdd-store/scratch/sirui/open5m_count_proxy_bank/test"
    rendered = RENDERER.render_launcher(
        revision=REVISION,
        output_root=output,
        scratch_root=scratch,
        run_kind="canary",
        start="2026-04-01",
        end="2026-04-01",
    )
    for exact in (
        f"EXPECTED_REVISION={REVISION}",
        f"OUTPUT_ROOT={output}",
        f"SCRATCH_ROOT={scratch}",
        "RUN_KIND=canary",
        "START_DATE=2026-04-01",
        "END_DATE=2026-04-01",
        f"RESULT_JSON={output}/FORMAL_STUDY_RESULT.json",
        "open5m_count_proxy_factor_matrix_v2.yaml",
        "formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml",
        "formal_logic_intraday_open5m_count_proxy_v2.yaml",
        "factor_preregister_intraday_open5m_cancel_phase_v1.yaml",
        "open5m_frozen_20260806T165400_493ee169/parameters.yaml",
        "c17e8f58a4d85a664833bc0a06e7d9dd727091f7e803da00c97a00c5dac7b9db",
    ):
        assert exact in rendered
    assert 'test ! -e "$OUTPUT_ROOT"' in rendered
    assert 'test ! -e "$SCRATCH_ROOT"' in rendered
    assert "cd /home/wenjie/src/sirui-quant-research" in rendered
    assert '--registry "$PROXY_REGISTRY"' in rendered
    assert 'FORMAL_RESULTS_ROOT=/home/wenjie/hdd-store/outputs/sirui/formal-results' in rendered
    assert 'ln -s "$RESULT_JSON" "$FORMAL_LINK"' in rendered
    assert "ln -sfn" not in rendered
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
        (
            {"run_kind": "q2", "end": "2026-06-30"},
            "unapproved research canary",
        ),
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
    assert text.count("--watchdog-check-interval 30") == 2
    assert text.count("--watchdog-cpu-progress") == 2
    assert text.count("--phase evaluation") == 1
    assert "--resume is forbidden" in text
    assert '--study-config "$STUDY_CONFIG"' in text
    assert 'PROGRESS_HOT_ROOT="/tmp/sirui-open5m-progress-$RUN_TOKEN"' in text
    assert 'export SIRUI_PROGRESS_HOT_ROOT="$PROGRESS_HOT_ROOT"' in text
    assert 'findmnt -n -o FSTYPE -T "$PROGRESS_HOT_ROOT"' in text
    assert "fuse*|nfs*|cifs|smb3" in text
    assert "--no-build-labels" in text
    assert "--study-date-subset" in text
    assert "--allow-unapproved-research-canary" in text
    assert 'if [[ "$RUN_KIND" == full_history ]]' in text
    assert "audit_intraday_interval_quote_ticks.py" not in text
    assert "prepare_open5m_count_proxy_history_contract.py" in text
    assert 'INTERVAL_CONTRACT_ARGS=(--interval-contract "$INTERVAL_CONTRACT")' in text
    assert '"${INTERVAL_CONTRACT_ARGS[@]}"' in text
    assert text.count('--registry "$PROXY_REGISTRY"') == 4
    assert text.count('"${INTERVAL_CONTRACT_ARGS[@]}"') == 3
    assert "factor_preregister_intraday_open5m_cancel_phase_v1.yaml" in text
    assert "output/cancel_phase" not in text
    assert "FULL_HISTORY_COMPLETENESS_SHA256" in text
    assert 'if [[ "$RUN_KIND" == canary ]]' in text
    positions = [
        text.index("python -u scripts/run_formal_panel.py"),
        text.index("python -u scripts/evaluate_open5m_count_proxy_bank.py"),
        text.index("python -u scripts/build_open5m_count_proxy_bank_result.py"),
        text.index("tar -C"),
        text.rindex("sha256sum"),
    ]
    assert positions == sorted(positions)


def test_resume_server_runner_reuses_exact_completed_shards() -> None:
    bash = shutil.which("bash") or "bash"
    if os.name == "nt":
        git = shutil.which("git")
        git_bash = Path(git).parent.parent / "bin/bash.exe" if git else None
        if git_bash is not None and git_bash.is_file():
            bash = str(git_bash)
    completed = subprocess.run(
        [bash, "-n", str(RESUME_RUNNER_PATH)],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    text = RESUME_RUNNER_PATH.read_text(encoding="utf-8")
    assert "--no-resume is forbidden" in text
    assert "--resume \\" in text
    assert "prepare_open5m_count_proxy_history_contract.py" not in text
    assert "complete_2025-01-02_2026-03-20.json" in text
    assert 'mv -- "$FORMAL_GUARD_POINTER" "$FORMAL_GUARD_BACKUP"' in text
    assert text.count("--memory-max 100G") == 2
    assert text.count("--lock-name heavy_task") == 2
    assert text.count("--watchdog-check-interval 30") == 2
    assert text.count('--registry "$PROXY_REGISTRY"') == 3
    assert text.count('--interval-contract "$INTERVAL_CONTRACT"') == 3
    assert "factor_preregister_intraday_open5m_cancel_phase_v1.yaml" in text
    assert "output/cancel_phase" not in text
    assert text.index("run_formal_panel.py") < text.index(
        "evaluate_open5m_count_proxy_bank.py"
    ) < text.index("build_open5m_count_proxy_bank_result.py")


def test_full_history_preparer_freezes_all_noncalibration_dates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = (
        REPO_ROOT
        / "因子/algobench/configs/open5m_count_proxy_factor_matrix_v2.yaml"
    )
    study = (
        REPO_ROOT
        / "因子/algobench/configs/formal_logic_intraday_open5m_count_proxy_v2.yaml"
    )
    evaluation = (
        REPO_ROOT
        / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    )
    dates = (
        "2025-01-02",
        "2026-03-23",
        "2026-03-24",
        "2026-03-25",
        "2026-03-26",
        "2026-03-27",
        "2026-06-30",
    )
    identity = type(
        "Identity",
        (),
        {
            "history_start": dates[0],
            "history_end": dates[-1],
            "history_excluded_dates": dates[1:6],
            "evaluation_id": "intraday_open5m_vwap0944_0945_v1",
            "window_id": "open5m_v1",
            "window_token": "win_0930_0935",
            "label_family_id": "intraday_vwap_0944_0945_from_0935_v1",
        },
    )()
    monkeypatch.setattr(PREPARER, "load_intraday_study_identity", lambda **_: identity)
    monkeypatch.setattr(PREPARER, "load_config", lambda _path: object())
    monkeypatch.setattr(PREPARER, "load_formal_dates", lambda *_args, **_kwargs: dates)

    def fake_build_contract(**kwargs):
        readiness_payload = json.loads(
            Path(kwargs["panel_readiness_evidence"]).read_text(encoding="utf-8")
        )
        accepted = readiness_payload["accepted_trading_dates"]
        return {
            "actual_start": accepted[0],
            "actual_end": accepted[-1],
            "trading_dates": accepted,
            "trading_date_count": len(accepted),
        }

    monkeypatch.setattr(PREPARER, "build_contract", fake_build_contract)
    monkeypatch.setattr(
        PREPARER,
        "load_interval_contract",
        lambda path, **_: json.loads(Path(path).read_text(encoding="utf-8")),
    )
    completeness = tmp_path / "DATA_COMPLETENESS.json"
    completeness.write_text(
        json.dumps(
            {
                "schema_version": PREPARER.COMPLETENESS_SCHEMA_VERSION,
                "status": "complete",
                "requested_start": dates[0],
                "requested_end": dates[-1],
                "latest_complete_date": dates[-1],
                "accepted_trading_date_count": len(dates),
                "accepted_trading_dates_sha256": PREPARER.dates_sha256(dates),
                "excluded_trading_dates": [],
            }
        ),
        encoding="utf-8",
    )
    quote = tmp_path / "QUOTE_TICK_AUDIT.json"
    quote.write_text(
        json.dumps(
            {
                "schema_version": PREPARER.QUOTE_AUDIT_SCHEMA_VERSION,
                "status": "passed",
                "start": dates[0],
                "end": dates[-1],
                "date_count": len(dates),
                "audited_trading_dates": list(dates),
                "audited_trading_date_count": len(dates),
                "skipped_data_failure_dates": [],
                "failed_date_count": 0,
                "failed_dates": {},
                "formal_gate_modified": False,
                "catalog_modified": False,
            }
        ),
        encoding="utf-8",
    )
    readiness, contract = PREPARER.prepare_history_contract(
        config=config,
        study_config=study,
        evaluation_config=evaluation,
        registry=REGISTRY_PATH,
        business_revision=REVISION,
        requested_start=dates[0],
        requested_end=dates[-1],
        data_completeness=completeness,
        quote_tick_audit=None,
        readiness_output=tmp_path / "PANEL_READINESS.json",
        contract_output=tmp_path / "INTERVAL_CONTRACT.json",
    )
    readiness_payload = json.loads(readiness.read_text(encoding="utf-8"))
    contract_payload = json.loads(contract.read_text(encoding="utf-8"))
    excluded = {row["date"] for row in readiness_payload["excluded_trading_dates"]}
    assert excluded == {
        "2026-03-23",
        "2026-03-24",
        "2026-03-25",
        "2026-03-26",
        "2026-03-27",
    }
    assert contract_payload["trading_date_count"] == len(dates) - 5
    assert excluded.isdisjoint(contract_payload["trading_dates"])
    assert readiness_payload["quote_tick_validation"] == {
        "mode": "formal_panel_per_day_fail_closed",
        "reason": "avoid_redundant_quadratic_interval_preflight",
    }


def _completed_fixture(tmp_path: Path, *, lock_name: str = "heavy_task"):
    registry = load_count_proxy_registry(REGISTRY_PATH)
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
        # run_guarded persists the CLI value, not the normalized byte count.
        "memory_max": "100G",
        "watchdog": {"enabled": True, "triggered": False},
        "scope": {"events_delta": {"oom": 0, "oom_kill": 0}},
        "resource_usage": {"wall_seconds": 1.0, "memory_peak_bytes": 1024},
    }
    for name in ("formal_panel",):
        manifest = root / f"run/guards/{name}.json"
        manifest.write_text(json.dumps(guard), encoding="utf-8")
        (root / f"run/guards/{name}.manifest_path").write_text(
            str(manifest), encoding="utf-8"
        )
    block = root / "output/panel_win0930_0935/factor_blocks/date=2026-04-01"
    block.mkdir(parents=True)
    (block / "manifest.json").write_text(
        json.dumps(
            {
                "metadata": {
                    "factor_count": 520,
                    "registry_hash": registry.registry_hash,
                    "blocks": [{"factor_ids": list(registry.factor_ids)}],
                }
            }
        ),
        encoding="utf-8",
    )
    shards = root / "output/panel_win0930_0935/shards"
    shards.mkdir(parents=True)
    (shards / "date=2026-04-01.telemetry.json").write_text(
        json.dumps(
            {
                "status": "success",
                "formal_columns": list(registry.factor_ids),
                "factor_block_manifest": str(block / "manifest.json"),
                "registry_hash": registry.registry_hash,
                "candidate_gate_config_hash": "1" * 64,
                "frozen_gate_bundle_hash": FROZEN_GATE_BUNDLE_HASH,
                "pair_candidate_window_seconds": 3.0,
                "pair_candidate_window_events": None,
                "quantity_gate_fraction": 0.10,
                "limit_price_gate_ticks": None,
                "response_lookback_seconds": 1.0,
                "pair_qty_gate_rejected_count": 123,
                "multi_window_execution": {
                    "consumer_order": ["formal_panel_win0930_0935"],
                    "query_data_time_upper_bound": "2026-04-01 09:35:00",
                },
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
        registry_path=REGISTRY_PATH,
        allow_unapproved_research_canary=True,
    )
    payload = json.loads(result.read_text(encoding="utf-8"))
    assert payload["status"] == "complete"
    assert payload["factor_contract"] == {
        "formal_candidates": 515,
        "diagnostics": 5,
        "total_columns": 520,
    }
    assert payload["phase_family_counts"] == {
        "cph01_cancel_phase_kernel_energy": 4,
        "cph02_cancel_phase_cross_cycle_coherence": 4,
        "cph03_cancel_phase_cross_fitted_total_variation": 4,
        "cph04_cancel_phase_kernel_attention_energy": 4,
        "cph05_cancel_phase_cross_order_kernel_energy": 4,
        "cph06_cancel_phase_sharp_kernel_energy": 2,
        "cph07_cancel_phase_cross_order_sharp_kernel_energy": 2,
    }
    assert all(payload["validations"].values())
    assert payload["measurement_scope"] == "panel_factor_only"
    assert "evaluation" not in payload["resource_usage"]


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
            registry_path=REGISTRY_PATH,
            allow_unapproved_research_canary=True,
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
            registry_path=REGISTRY_PATH,
            allow_unapproved_research_canary=True,
        )
    assert not result.exists()


@pytest.mark.parametrize(
    "field,value,match",
    [
        ("quantity_gate_fraction", None, "10% quantity gate"),
        ("pair_qty_gate_rejected_count", 0, "did not reject"),
        ("frozen_gate_bundle_hash", "", "frozen gate bundle"),
        (
            "multi_window_execution",
            {"consumer_order": ["formal_panel_win0930_0935", "label_consumer"]},
            "panel-only consumer",
        ),
    ],
)
def test_result_builder_rejects_gate_or_scope_drift(
    tmp_path: Path, field: str, value: object, match: str
) -> None:
    root, scratch = _completed_fixture(tmp_path)
    telemetry = next((root / "output/panel_win0930_0935/shards").glob("*.json"))
    payload = json.loads(telemetry.read_text(encoding="utf-8"))
    payload[field] = value
    telemetry.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match=match):
        BUILDER.build_result(
            expected_revision=REVISION,
            output_root=root,
            scratch_root=scratch,
            run_kind="canary",
            start="2026-04-01",
            end="2026-04-01",
            result_json=root / "FORMAL_STUDY_RESULT.json",
            observed_revision=REVISION,
            registry_path=REGISTRY_PATH,
            allow_unapproved_research_canary=True,
        )
