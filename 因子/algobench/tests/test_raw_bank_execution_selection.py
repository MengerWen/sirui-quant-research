import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from algobench.formal_day_resources import load_execution_dates, execution_dates_arguments


CALENDAR = ["2026-01-12", "2026-01-13", "2026-01-15", "2026-01-23"]
HEAVY = CALENDAR[1:]


@pytest.mark.parametrize("dates", [[], ["2026-01-13", "2026-01-13"],
    ["2026-01-23", "2026-01-13"], ["2026-01-14"], [13], {"date": "2026-01-13"}])
def test_execution_dates_reject_invalid_or_unaccepted_work(tmp_path, dates):
    path = tmp_path / "dates.json"
    path.write_text(json.dumps(dates))
    with pytest.raises(ValueError):
        load_execution_dates(path, CALENDAR)


@pytest.mark.parametrize("change", [{"resume": False}, {"date": "2026-01-13"},
    {"build_labels": True}, {"execution_record_root": None}, {"diagnostic_stock": "002131"}])
def test_execution_selection_requires_an_independent_factor_resume(tmp_path, change):
    path = tmp_path / "dates.json"
    path.write_text(json.dumps(HEAVY))
    args = SimpleNamespace(execution_dates_file=path, execution_record_root=tmp_path / "records",
        output_root=tmp_path / "output", scratch_root=tmp_path / "scratch",
        resume=True, date=None, build_labels=False, diagnostic_stock=None, **{})
    for key, value in change.items():
        setattr(args, key, value)
    with pytest.raises(ValueError):
        execution_dates_arguments(args, CALENDAR)


def test_runner_dispatches_selected_dates_and_keeps_complete_contract(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    import run_open5m_raw_bank as runner
    dates_file = tmp_path / "dates.json"
    dates_file.write_text(json.dumps(HEAVY))
    output = tmp_path / "output"
    output.mkdir()
    (output / "result.json").write_bytes(b"previous complete-run record")
    runtime_path = tmp_path / "runtime.json"
    runtime_path.write_text(json.dumps({"kernel_calibration": {"dates": CALENDAR},
        "bundle_content_sha256": "frozen-runtime", "structural_benchmark_only": False}))
    config = tmp_path / "config.yaml"
    config.write_text("frozen")
    registry = SimpleNamespace(schema_version=runner.COUNT_PROXY_RAW_BANK_SCHEMA_VERSION,
        factor_ids=["factor"], formal_factor_ids=["factor"], diagnostic_factor_ids=[])
    window = SimpleNamespace(window_id="open5m_v1")
    monkeypatch.setattr(runner.subprocess, "check_output", lambda *a, **k: "reviewed\n")
    monkeypatch.setattr(runner, "load_formal_evaluation_specs", lambda p: SimpleNamespace(factor_windows={"open5m_v1": window}))
    monkeypatch.setattr(runner, "validate_runtime_parameters", lambda *a, **k: None)
    monkeypatch.setattr(runner, "load_count_proxy_registry", lambda p: registry)
    monkeypatch.setattr(runner, "load_frozen_gate_bundle", lambda *a, **k: None)
    monkeypatch.setattr(runner, "load_config", lambda p: None)
    effective = {"base_config": {}, "scheduler_settings": {"derived_publication_workers": 8},
        "window_config": {}, "l1_manifest": {}, "python_runtime": {},
        "day_bucket_publication": {"object_publication": None}}
    monkeypatch.setattr(runner, "startup_record", lambda *a: effective)
    identities = []
    monkeypatch.setattr(runner, "bind_run_identity", lambda root, identity, **k: identities.append(identity))
    monkeypatch.setattr(runner, "validate_matching_references", lambda p: 0)
    monkeypatch.setattr(runner, "validate_factor_statuses", lambda p: None)
    panel = tmp_path / "panel.parquet"
    pq.write_table(pa.table({"date": HEAVY, "code": ["002131"] * 3, "factor": [0.] * 3}), panel)
    dispatched = []
    def compute(args, specs, window, dates, registry_path, gate, **kwargs):
        dispatched.extend(dates)
        run = SimpleNamespace(failed_dates=[], processed_dates=dates, skipped_dates=[],
            shard_paths=[panel], manifests=[])
        return SimpleNamespace(window_runs={"open5m_v1": run}, complete_manifest_path=tmp_path / "complete.json")
    monkeypatch.setattr(runner, "compute_panel", compute)
    resources = dict(extract_workers=8, compute_workers=16, compute_queue_depth=24, parser_threads=1,
        materialized_day_limit=2, compute_memory_budget_gib=80, compute_memory_bytes_per_input_row=20000,
        memory_high_watermark_gib=88, memory_resume_watermark_gib=80, compute_ramp_initial_workers=16,
        prefetch_queue_depth=2, day_callback_cpu_tokens=0, overlap_day_callbacks=True)
    args = SimpleNamespace(**resources, expected_revision="reviewed", output_root=output,
        scratch_root=tmp_path / "scratch", runtime_parameters=runtime_path, config=config,
        date=None, execution_dates_file=dates_file, execution_record_root=tmp_path / "records",
        diagnostic_stock=None, profile_stock=None, resume=True, build_labels=False,
        audit_retention_outbox=tmp_path / "outbox", f40_reuse_root=[], preflight_only=False)
    assert runner.run(args) == 0
    result = json.loads((args.execution_record_root / "result.json").read_bytes())
    assert dispatched == result["dates"] == HEAVY
    assert identities[0]["dates"] == result["contract_dates"] == CALENDAR
    assert result["passed"] is True
    assert (output / "result.json").read_bytes() == b"previous complete-run record"
