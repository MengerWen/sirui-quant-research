from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import run_factor_candidates_batch3a as source


def fixture_reader(monkeypatch, codes):
    frame = pd.DataFrame({
        'code': np.repeat(codes, 2), 'source_time_basis': 'beijing', 'run_id': 'signed',
        'value': [1e16, 1e-8, np.nan, -0., 0.125, -3., 9., 1e-16][:len(codes)*2],
    })
    queries, accepted, held = [], [], [0]

    class Plan:
        def code_range_blocks(self): return [tuple(codes)]
        def code_range_spec(self, table, selected):
            return SimpleNamespace(codes=tuple(selected), code_range=(selected[0], selected[-1]))

    def load(spec, *, metrics, **kwargs):
        queries.append(spec.codes)
        part = frame.loc[frame.code.isin(spec.codes)].reset_index(drop=True)
        metrics.read_rows = metrics.retained_rows = len(part)
        metrics.bytes_read = len(part)*32
        metrics.query_count = 1
        return {'all': part}

    def before():
        held[0] += 1
        assert held[0] == 1

    def release():
        held[0] -= 1
        assert held[0] == 0

    monkeypatch.setattr(source, 'external_gateway', lambda *a, **k: nullcontext())
    monkeypatch.setattr(source, 'QueryPlan', SimpleNamespace(for_research=lambda *a, **k: Plan()))
    monkeypatch.setattr(source, 'load_table_code_range', load)
    monkeypatch.setattr(source, 'normalized_snapshots', lambda raw, rules: raw)
    monkeypatch.setattr(source, 'frame_exactness_identity', lambda raw: {'rows': len(raw)})
    monkeypatch.setattr(source.gap, 'verify_page_clocks', lambda raw, day: [])
    monkeypatch.setattr(source.gap, '_CLOCK_OFFSETS', {'beijing|signed': 0})
    limit = int(frame.iloc[:4].memory_usage(index=True, deep=True).sum())+1
    monkeypatch.setattr(source, 'MAX_NORMALIZED_PAGE_BYTES', limit, raising=False)

    def consume(part):
        if part.memory_usage(index=True, deep=True).sum() > limit:
            raise ValueError('decoded page exceeds the 512MiB admission envelope')
        accepted.append(part.copy())
        release()

    return frame, queries, accepted, held, before, release, consume, limit


def test_decoded_page_is_bisected_before_dispatch_with_exact_whole_stock_rows(monkeypatch):
    codes = ['000001', '000002', '000003', '000004']
    frame, queries, accepted, held, before, release, consume, limit = fixture_reader(monkeypatch, codes)
    _, events = source.acquire('2026-10-14', codes, '09:15:00', '09:35:00', None,
        page_consumer=consume, before_page=before, page_failure=release, progress=False)
    assert queries == [tuple(codes), tuple(codes[:2]), tuple(codes[2:])]
    pd.testing.assert_frame_equal(pd.concat(accepted, ignore_index=True), frame, check_exact=True)
    assert np.array_equal(pd.concat(accepted).value.to_numpy().view('uint64'),
                          frame.value.to_numpy().view('uint64'))
    assert held == [0]
    assert len(events) == 3 and sum(e['query_count'] for e in events) == 3
    assert events[0]['discarded_for_decoded_budget']
    assert all(e['normalized_decoded_bytes'] <= limit for e in events[1:])


def test_single_stock_over_budget_stops_without_a_retry_loop(monkeypatch):
    codes = ['000001']
    frame, queries, accepted, held, before, release, consume, _ = fixture_reader(monkeypatch, codes)
    monkeypatch.setattr(source, 'MAX_NORMALIZED_PAGE_BYTES', 1)
    with pytest.raises(ValueError, match='single-stock normalized page'):
        source.acquire('2026-10-14', codes, '09:15:00', '09:35:00', None,
            page_consumer=consume, before_page=before, page_failure=release, progress=False)
    assert queries == [tuple(codes)] and not accepted and held == [0]


def test_reducer_errors_are_not_retried_as_page_budget_failures(monkeypatch):
    codes = ['000001', '000002']
    _, queries, _, held, before, release, _, _ = fixture_reader(monkeypatch, codes)
    def consume(part): raise ValueError('opening price mismatch')
    with pytest.raises(ValueError, match='opening price mismatch'):
        source.acquire('2026-10-14', codes, '09:15:00', '09:35:00', None,
            page_consumer=consume, before_page=before, page_failure=release, progress=False)
    assert queries == [tuple(codes)] and held == [0]
