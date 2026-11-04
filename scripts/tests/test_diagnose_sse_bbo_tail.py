import numpy as np
import pytest
from pathlib import Path

from diagnose_sse_bbo_tail import RangeCapture, diagnostic_args, range_prefix


def test_contiguous_prefix_preserves_offsets_and_caps_real_visits():
    starts = np.array([2, 7, 11])
    stops = np.array([5, 12, 20])
    events = np.array([8, 8, 3])
    left, right, selected, visits = range_prefix(starts, stops, events,
        maximum_visits=6, maximum_events=2)
    np.testing.assert_array_equal(left, [2, 7])
    np.testing.assert_array_equal(right, [5, 10])
    np.testing.assert_array_equal(selected, [8])
    assert visits == 6
    assert right[0] - left[0] == stops[0] - starts[0]


def test_prefix_stops_before_exceeding_distinct_event_budget():
    left, right, selected, visits = range_prefix(np.array([0, 4, 8]), np.array([4, 8, 12]),
        np.array([2, 3, 2]), maximum_visits=100, maximum_events=1)
    np.testing.assert_array_equal(left, [0])
    np.testing.assert_array_equal(right, [4])
    np.testing.assert_array_equal(selected, [2])
    assert visits == 4


@pytest.mark.parametrize('visits,events', [(0, 1), (1, 0)])
def test_prefix_rejects_invalid_limits(visits, events):
    with pytest.raises(ValueError):
        range_prefix(np.array([0]), np.array([1]), np.array([0]),
            maximum_visits=visits, maximum_events=events)


def test_capture_retains_actual_call_granularity_and_global_source_bases():
    capture = RangeCapture()
    starts, stops, events = np.array([0, 2, 4]), np.array([2, 4, 4]), np.array([1, 1, 2])
    args = starts, stops, events, np.ones(3), np.ones(4), np.arange(4), {}
    capture.append_ranges(*args)
    capture.append_event_ranges(*args)
    assert capture.source_count == 8
    assert [row['source_offset'] for row in capture.calls] == [0, 4]
    assert [row['route'] for row in capture.calls] == ['direct', 'event']
    assert capture.calls[0]['events'] == 1
    assert capture.calls[0]['maximum_ranges_per_event'] == 2
    assert capture.samples['first'][-1] == 0
    assert capture.samples['last'][-1] == 4


def test_diagnostic_namespace_keeps_science_and_removes_production_grid_options(tmp_path):
    request = dict(command=['python', 'scripts/run_guarded.py', '--', 'python',
        '/published/recover_sse_bbo_grid.py', 'stock', '--date', '2026-07-27', '--code', '688825',
        '--control', '/old/control', '--hot', '/old/hot', '--attempt', 'old',
        '--expected-revision', 'score-sha', '--helper-revision', 'operation-sha',
        '--specification', '1', '--event-workers', '16', '--grid-side-only', '--prefault-grid',
        '--bbo-side-checkpoints', '--bbo-checkpoint-root', '/checkpoints'])
    args = diagnostic_args(request, tmp_path / 'control', tmp_path / 'hot')
    assert args.command == 'stock'
    assert args.date == ['2026-07-27'] and args.code == ['688825']
    assert args.expected_revision == 'score-sha'
    assert args.control == tmp_path / 'control' and args.hot == tmp_path / 'hot'
    assert args.attempt == 'tail-diagnostic'
    assert args.bbo_side_checkpoints and args.bbo_checkpoint_root == Path('/checkpoints')
