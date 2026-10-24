import pytest

from benchmark_corrected344_factors import select_p75


def test_cpu_affinity_binds_before_compute_children_and_records_observed_set(monkeypatch):
    from benchmark_corrected344_factors import configure_cpu_affinity
    import os
    allowed = set(range(32))
    def set_affinity(pid, cpus):
        assert pid == 0
        allowed.intersection_update(cpus)
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: allowed.copy(), raising=False)
    monkeypatch.setattr(os, "sched_setaffinity", set_affinity, raising=False)
    assert configure_cpu_affinity(dict(cpu_cores=16, cpu_affinity=list(range(16)))) == list(range(16))


@pytest.mark.parametrize("cpus", [[0]*16, list(range(15)), [True, *range(1, 16)], list(range(16, 32))])
def test_cpu_affinity_rejects_invalid_or_unavailable_masks(monkeypatch, cpus):
    from benchmark_corrected344_factors import configure_cpu_affinity
    import os
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: set(range(16)), raising=False)
    monkeypatch.setattr(os, "sched_setaffinity", lambda *args: pytest.fail("invalid affinity applied"), raising=False)
    with pytest.raises(ValueError, match="CPU affinity"):
        configure_cpu_affinity(dict(cpu_cores=16, cpu_affinity=cpus))


@pytest.mark.parametrize("instrumented,diagnostic", [(False, False), (False, True), (True, False), (True, True)])
def test_profile_diagnostics_are_explicit_and_cannot_be_optimized_samples(instrumented, diagnostic):
    from benchmark_corrected344_factors import benchmark_role
    if instrumented != diagnostic:
        with pytest.raises(ValueError, match="explicit diagnostic"):
            benchmark_role(profile_instrumented=instrumented, diagnostic_profile=diagnostic)
    else:
        assert benchmark_role(profile_instrumented=instrumented,
            diagnostic_profile=diagnostic) == ("diagnostic" if diagnostic else "optimized")


def test_p75_uses_exact_complete_workload_and_stable_date_ties():
    dates = [f"day-{index:03d}" for index in range(601)]
    rows = [dict(date=day, input_rows=index + 1) for index, day in enumerate(dates)]
    result = select_p75(rows[::-1], dates)
    assert result["selected"] == rows[450]
    assert result["selected_order"] == 451
    tied = [dict(row, input_rows=10) for row in rows]
    assert select_p75(tied[::-1], dates)["selected"]["date"] == dates[450]


@pytest.mark.parametrize("fault", ["missing", "duplicate", "zero", "float"])
def test_p75_rejects_incomplete_or_inexact_workload(fault):
    dates = ["a", "b", "c", "d"]
    rows = [dict(date=day, input_rows=10) for day in dates]
    if fault == "missing": rows.pop()
    elif fault == "duplicate": rows[-1]["date"] = "a"
    elif fault == "zero": rows[-1]["input_rows"] = 0
    else: rows[-1]["input_rows"] = 10.
    with pytest.raises(ValueError):
        select_p75(rows, dates)


def test_auxiliary_consumers_forward_frozen_cutoff_replay(monkeypatch):
    from types import SimpleNamespace
    import pandas as pd
    from algobench import formal_cancel_source as cancel
    from algobench.formal_depth_source import DepthConsumer
    import run_open5m_depth_match_panel as depth
    from algobench.replay_options import ReplayOptions, CUTOFF_REPLAY
    options = ReplayOptions(CUTOFF_REPLAY, True)
    observed = []
    monkeypatch.setattr(cancel, "phase_events", lambda item: pd.DataFrame())
    monkeypatch.setattr(cancel, "events_hash", lambda events: "input")
    monkeypatch.setattr(cancel, "compute_cancel_phase_directions_stock_day",
        lambda *a, **k: observed.append(k["replay_options"]) or {})
    monkeypatch.setattr(depth, "compute_batch",
        lambda *a, **k: observed.append(k["replay_options"]) or [({}, {}, {})])
    item = SimpleNamespace(date="2025-09-02", code="002838")
    cancel.CancellationConsumer(replay_options=options)(item)
    DepthConsumer(replay_options=options)(item)
    assert observed == [options, options]


@pytest.mark.parametrize("changed", [None, "runtime", "config", "feature_manifest", "l1_manifest", "resource_config"])
def test_json_preflight_verifies_file_bytes_before_scoring(tmp_path, changed):
    import json
    from benchmark_corrected344_factors import verify_preflight_files, file_identity
    files = {}
    for name in ("runtime", "config", "feature_manifest", "l1_manifest", "resource_config"):
        path = tmp_path / name
        path.write_text(name)
        files[name] = file_identity(path)
    preflight = dict(fixed_inputs=dict(runtime=files.pop("runtime")), **files)
    restored = json.loads(json.dumps(preflight))
    if changed is not None:
        (tmp_path / changed).write_text("different bytes")
        with pytest.raises(ValueError, match="accepted input changed"):
            verify_preflight_files(restored)
    else:
        verify_preflight_files(restored)
