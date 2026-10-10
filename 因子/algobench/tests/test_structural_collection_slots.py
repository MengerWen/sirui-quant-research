import pytest

import run_open5m_selected_date_calibration as selected


def config():
    return {"structural_calibration": {"resource": {
        "compute_workers": 12, "shared_compute_slots": 12,
        "parser_threads_per_stream": 2, "extract_workers": 1,
        "worker_internal_threads": 1,
    }}}


@pytest.mark.parametrize("slots,parsers", [(12, 2), (14, 1)])
def test_shared_collection_admits_pools_inside_active_compute_and_parser_budget(monkeypatch, tmp_path, slots, parsers):
    monkeypatch.setenv("SIRUI_STRUCTURAL_CPU_SLOT_ROOT", str(tmp_path / "slots"))
    monkeypatch.setattr(selected.os, "name", "posix")
    monkeypatch.setattr(selected, "Path", lambda value: tmp_path / "slots")
    monkeypatch.setenv("SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY", str(slots))
    raw = config()
    raw["structural_calibration"]["resource"].update(compute_workers=slots, shared_compute_slots=slots, parser_threads_per_stream=parsers)
    selected.validate_collection_resources(raw, 2)


def test_shared_collection_requires_slot_root(monkeypatch):
    monkeypatch.delenv("SIRUI_STRUCTURAL_CPU_SLOT_ROOT", raising=False)
    with pytest.raises(ValueError, match="local Linux CPU slots"):
        selected.validate_collection_resources(config(), 2)


@pytest.mark.parametrize("key,value", [
    ("shared_compute_slots", 16), ("compute_workers", 13),
    ("parser_threads_per_stream", 3), ("extract_workers", 2),
    ("worker_internal_threads", 2),
])
def test_shared_collection_rejects_excess_resource_configuration(monkeypatch, tmp_path, key, value):
    monkeypatch.setenv("SIRUI_STRUCTURAL_CPU_SLOT_ROOT", str(tmp_path / "slots"))
    monkeypatch.setattr(selected.os, "name", "posix")
    monkeypatch.setattr(selected, "Path", lambda value: tmp_path / "slots")
    raw = config()
    raw["structural_calibration"]["resource"][key] = value
    with pytest.raises(ValueError):
        selected.validate_collection_resources(raw, 2)


def test_independent_collection_pools_keep_combined_worker_budget():
    raw = config()
    del raw["structural_calibration"]["resource"]["shared_compute_slots"]
    with pytest.raises(ValueError, match="12 compute"):
        selected.validate_collection_resources(raw, 2)


def test_shared_collection_checks_capacity_even_for_one_date(monkeypatch, tmp_path):
    monkeypatch.setenv("SIRUI_STRUCTURAL_CPU_SLOT_ROOT", str(tmp_path / "slots"))
    monkeypatch.setenv("SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY", "14")
    with pytest.raises(ValueError, match="matching local Linux CPU slots"):
        selected.validate_collection_resources(config(), 1)
