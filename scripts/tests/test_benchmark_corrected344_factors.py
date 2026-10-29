import pytest

from benchmark_corrected344_factors import select_p75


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


@pytest.mark.parametrize("shared", [False, True])
def test_single_day_sources_use_production_resource_lifetime(monkeypatch, tmp_path, shared):
    from types import SimpleNamespace
    from pathlib import Path
    import benchmark_corrected344_factors as benchmark
    from algobench import formal_factor_day_pipeline as pipeline
    args = SimpleNamespace(date='2026-03-19', attempt='check', hot_root=tmp_path)
    identity = {'resource_configs': {'shared_compute_budget': shared}}
    ledger, seen, closed, saved = object(), [], [], {}
    history = {'samples': [1], 'violation': None}
    sources = SimpleNamespace(close=lambda: closed.append('sources') or history)
    def adapters(current, *unused):
        if shared:
            assert current.shared_compute is ledger
        current._model_sources = sources
        return current
    def complete(store, current, day, source, attempt):
        seen.append((current, day, source, attempt))
    def collect(original, actual_identity, manifest, store, dates, **settings):
        assert original is args and actual_identity is identity and dates == [args.date]
        assert settings['overlap_days'] == 1
        day_args = SimpleNamespace(**vars(args), shared_compute=ledger)
        current = adapters(day_args)
        try:
            for source in benchmark.SOURCES:
                settings['complete_source'](store, current, args.date, source, args.attempt)
            yield SimpleNamespace(args=day_args)
        finally:
            sources.close()
            saved[Path('production_days') / args.date / 'resource_history.json'] = history
            closed.append('pipeline')
    store = SimpleNamespace(write_json=lambda path, value: saved.__setitem__(path, value),
        read_json=lambda path, **unused: saved.get(path))
    monkeypatch.setattr(benchmark, 'source_adapters', adapters)
    monkeypatch.setattr(pipeline, 'collect_factor_days', collect)
    with benchmark.benchmark_sources(args, identity, object(), store, complete) as day_args:
        assert day_args is seen[0][0]
        assert [row[2] for row in seen] == list(benchmark.SOURCES)
        assert all(row[1] == args.date and row[3] == args.attempt for row in seen)
        assert closed == (['sources', 'pipeline'] if shared else [])
    assert closed == (['sources', 'pipeline'] if shared else ['sources'])
    assert saved['resource_history.json'] is history
