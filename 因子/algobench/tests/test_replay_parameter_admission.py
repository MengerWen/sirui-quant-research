from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest

from algobench import formal_runtime_v2 as runtime
from algobench.formal_structural_calibration import PARAMETER_GROUP_IDS
from algobench.replay_options import DEFAULT_REPLAY_OPTIONS


def document(tmp_path):
    options = DEFAULT_REPLAY_OPTIONS.metadata()
    source = tmp_path / "source.json"
    source.write_text(json.dumps({"structural_calibration": {"replay_options": options}}))
    return {"kernel_calibration": {"replay_options": deepcopy(options)},
            "structural_calibration": {"replay_options": deepcopy(options)},
            "kernel_parameter_table": {"directory": "accepted-table", "manifest_sha256": "a" * 64,
                                       "parameter_pack_sha256": "b" * 64},
            "bundle_content_sha256": "c" * 64, "structural_calibration_content_sha256": "d" * 64,
            "source_files": {"r19": {"path": str(source), "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}},
            "group_sources": {name: {"source": "grouped_v1_estimate" if name in runtime.REESTIMATED_GROUPS else "r19",
                                     "dates": ["date"] * (601 if name in runtime.REESTIMATED_GROUPS else 200)}
                              for name in PARAMETER_GROUP_IDS}}


def test_full_raw_bank_requires_provenance_before_loading_calendar(monkeypatch):
    from algobench import formal_raw_bank_startup as startup
    monkeypatch.setattr(startup, "frozen_formal_calendar", lambda *a: pytest.fail("calendar must not be opened"))
    with pytest.raises(ValueError, match="current replay calibration provenance"):
        startup.startup_record(None, SimpleNamespace(date=None, exchange="XSHE"), {}, None, None, None, None)


@pytest.mark.parametrize("component", ["kernel_calibration", "structural_calibration"])
def test_calibration_components_require_matching_replay_before_table_read(tmp_path, monkeypatch, component):
    value = document(tmp_path)
    value[component]["replay_options"] = {"version": "original"}
    monkeypatch.setattr(runtime, "table_from_reference", lambda *a: pytest.fail("table must not be opened"))
    with pytest.raises(ValueError, match="current replay calibration provenance"):
        runtime.current_replay_parameter_binding(value)


def test_reused_group_source_requires_current_replay_even_with_current_outer_bundle(tmp_path, monkeypatch):
    value = document(tmp_path)
    path = tmp_path / "source.json"
    path.write_text(json.dumps({"structural_calibration": {}}))
    value["source_files"]["r19"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(runtime, "table_from_reference", lambda *a: pytest.fail("table must not be opened"))
    with pytest.raises(ValueError, match="reused structural parameters require"):
        runtime.current_replay_parameter_binding(value)


def test_verified_binding_binds_actual_table_and_all_group_dates(tmp_path, monkeypatch):
    value = document(tmp_path)
    manifest = {"replay_options": DEFAULT_REPLAY_OPTIONS.metadata()}
    monkeypatch.setattr(runtime, "table_from_reference", lambda *a: SimpleNamespace(manifest=manifest))
    binding = runtime.current_replay_parameter_binding(value)
    preflight = {"replay_parameter_binding": binding, "runtime_content_sha256": value["bundle_content_sha256"],
                 "kernel_parameter_table": value["kernel_parameter_table"]}
    assert runtime.validate_replay_parameter_preflight(preflight) == binding
    for field in ("runtime_content_sha256", "kernel_parameter_table"):
        changed = deepcopy(preflight)
        changed[field] = "changed"
        with pytest.raises(ValueError, match="verified current replay parameter provenance"):
            runtime.validate_replay_parameter_preflight(changed)
    changed = deepcopy(preflight)
    changed["replay_parameter_binding"]["structural_group_date_counts"]["z12_depth_scales"] = 601
    with pytest.raises(ValueError, match="verified current replay parameter provenance"):
        runtime.validate_replay_parameter_preflight(changed)
    manifest.clear()
    with pytest.raises(ValueError, match="kernel parameter table requires"):
        runtime.current_replay_parameter_binding(value)


def test_full_controller_requires_replay_binding_in_current_preflight(monkeypatch):
    import run_szse_model328_factor_recompute as controller
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    dates = (root / "因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt").read_text().splitlines()
    monkeypatch.setenv("NUMPY_MADVISE_HUGEPAGE", "0")
    monkeypatch.setenv("MIMALLOC_ALLOW_THP", "0")
    preflight = {"status": "accepted", "l2_sql_calls": 0, "scoring_calls": 0,
                 "revision": "current", "dates": dates, "stock_days": 1719612}
    preflight["content_sha256"] = controller.content_hash(preflight)
    with pytest.raises(ValueError, match="verified current replay parameter provenance"):
        controller.build_run_identity(preflight, {}, [], {}, {}, "current")
