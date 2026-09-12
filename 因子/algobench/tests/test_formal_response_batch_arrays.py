from types import SimpleNamespace

import numpy as np
import pytest

from algobench.formal_response_batch_arrays import batch_action_consistencies, trigger_exclusions, window_bounds
from algobench.formal_response_engine import ResponseBatchEvaluator


@pytest.mark.parametrize("dtype", [np.int32, np.int64])
@pytest.mark.parametrize("seed", range(12))
def test_trigger_csr_matches_complete_vector_exclusions(dtype, seed, monkeypatch):
    import algobench.formal_response_engine as engine
    rng = np.random.default_rng(seed)
    lengths = rng.integers(0, 19, 130)
    lengths[0] = 2001
    offsets = np.r_[0, np.cumsum(lengths)].astype(dtype)
    ids = np.r_[np.arange(71, dtype=np.int64) + 2**54, np.iinfo(np.int64).min, np.iinfo(np.int64).max]
    triggers = rng.choice(ids, offsets[-1])
    selected = rng.integers(-3, len(lengths), 611, dtype=np.int64)
    cancel, replacement = rng.choice(ids, (2, len(selected)))
    for values in (offsets, triggers, selected, cancel, replacement):
        values.setflags(write=False)
    owner = SimpleNamespace(context=SimpleNamespace(response=SimpleNamespace(
        trigger_offsets=offsets, trigger_order_ids=triggers)))
    for cut in (slice(None), slice(None, None, 3), slice(0, 0)):
        args = dict(selected_positions=selected[cut], cancel_ids=cancel[cut], replacement_ids=replacement[cut])
        with monkeypatch.context() as patch:
            patch.setattr(engine, "njit", None)
            expected = ResponseBatchEvaluator._batch_trigger_excluded(owner, **args)
        actual = ResponseBatchEvaluator._batch_trigger_excluded(owner, **args)
        np.testing.assert_array_equal(actual, expected)


def test_trigger_csr_rejects_missing_event_and_shape_mismatch():
    owner = SimpleNamespace(context=SimpleNamespace(response=SimpleNamespace(
        trigger_offsets=np.array([0, 0], dtype=np.int64), trigger_order_ids=np.empty(0, dtype=np.int64))))
    with pytest.raises(IndexError):
        trigger_exclusions(np.array([1]), np.array([1]), np.array([2]),
            owner.context.response.trigger_offsets, owner.context.response.trigger_order_ids)
    with pytest.raises(ValueError, match="different shapes"):
        ResponseBatchEvaluator._batch_trigger_excluded(owner, selected_positions=np.array([0]),
            cancel_ids=np.array([1, 2]), replacement_ids=np.array([3]))


def test_shared_action_profiles_preserve_each_complete_float64_channel():
    rng = np.random.default_rng(994)
    links = np.r_[rng.normal(size=1507), 0., -0., np.nan, np.inf, -np.inf]
    profiles = {key: tuple(rng.normal(size=len(links)) for _ in range(3)) for key in ("a", "b")}
    groups = [SimpleNamespace(action_profile_signature=key,
        rule_specs=tuple(SimpleNamespace(action_mode=mode) for mode in modes))
        for key, modes in (("a", ("aggressive",)), ("a", ("retreat", "aggressive")),
            ("a", ("queue",)), ("b", ("retreat", "aggressive")), ("a", ("retreat",)))]
    before = links.copy(), {key: tuple(value.copy() for value in row) for key, row in profiles.items()}
    result = batch_action_consistencies(groups, range(len(groups)), profiles, links)
    modes = {"aggressive": 0, "retreat": 1, "queue": 2}
    for i, group in enumerate(groups):
        for j, rule in enumerate(group.rule_specs):
            expected = np.minimum(np.maximum(np.multiply(links,
                profiles[group.action_profile_signature][modes[rule.action_mode]]), 0.), 1.)
            np.testing.assert_array_equal(result[i][j].view(np.uint64), expected.view(np.uint64))
    assert result[0][0] is result[1][1]
    assert result[1][0] is result[4][0]
    assert result[1][0] is not result[3][0]
    np.testing.assert_array_equal(links, before[0])
    for key in profiles:
        for actual, expected in zip(profiles[key], before[1][key]):
            np.testing.assert_array_equal(actual, expected)
    assert batch_action_consistencies(groups, (), profiles, links) == {}
    bad = SimpleNamespace(action_profile_signature="a", rule_specs=(SimpleNamespace(action_mode="unknown"),))
    with pytest.raises(ValueError, match="unknown response action mode"):
        batch_action_consistencies([bad], [0], profiles, links)


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("run_length", [1, 9, 91])
def test_response_window_bounds_preserve_all_numpy_search_boundaries(seed, run_length):
    rng = np.random.default_rng(seed)
    timestamps = np.sort(rng.integers(-5000, 5000, 407, dtype=np.int64)) * 1000
    sequences = np.sort(rng.integers(0, 1000, 407, dtype=np.int64)) + 2**54
    if seed == 0:
        timestamps, sequences = timestamps[:0], sequences[:0]
    actions = np.repeat(rng.integers(-6000, 6000, 271, dtype=np.int64) * 1000, run_length)
    action_sequences = np.repeat(rng.integers(-1, 1100, 271, dtype=np.int64) + 2**54, run_length)
    actions[:4] = [np.iinfo(np.int64).min, np.iinfo(np.int64).max, 0, 0]
    action_sequences[:4] = [np.iinfo(np.int64).min, np.iinfo(np.int64).max, 0, 0]
    lookback, evidence_start = 3110000, -3000000
    for values in (timestamps, sequences, actions, action_sequences):
        values.setflags(write=False)
    for cut in (slice(None), slice(None, None, 3), slice(0, 0)):
        ts, seq = actions[cut], action_sequences[cut]
        lower = np.maximum(ts - lookback, evidence_start)
        expected = (np.searchsorted(timestamps, lower, side="left"),
            np.minimum(np.searchsorted(timestamps, ts, side="right"),
                np.searchsorted(sequences, seq, side="left")))
        actual = window_bounds(timestamps, sequences, ts, seq, lookback, evidence_start)
        for a, b in zip(actual, expected):
            np.testing.assert_array_equal(a, b)
            assert a.dtype == np.dtype("int64")
