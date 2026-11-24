import os

import numpy as np
import pytest

from algobench import formal_raw_consensus_audit as audit
from algobench.formal_array_native import load_array_library


def test_native_array_build_is_in_business_identity(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from algobench import formal_array_native as arrays, formal_factor_performance_contract as contract
    monkeypatch.setattr(contract.subprocess, 'check_output', lambda *a, **k: b'')
    build = dict(source_sha256='source', library_sha256='library')
    monkeypatch.setattr(arrays, 'load_array_library', lambda path: SimpleNamespace(identity=dict(build)))
    config = dict(native_array_engine=dict(enabled=True, build_manifest='/build/BUILD.json'))
    before = contract.business_code_identity(tmp_path, config)
    build['library_sha256'] = 'different-library'
    after = contract.business_code_identity(tmp_path, config)
    assert before['sha256'] != after['sha256']
    assert set(contract.business_code_identity(tmp_path)) == {'files','sha256'}


def test_native_array_context_survives_serialization_and_restores():
    import pickle
    from algobench.formal_array_native import ArrayNativeExecution, array_native_execution, current_array_native_execution
    settings = ArrayNativeExecution(True, '/build/BUILD.json')
    with array_native_execution(pickle.loads(pickle.dumps(settings))):
        assert current_array_native_execution() == settings
        with array_native_execution(ArrayNativeExecution()):
            assert not current_array_native_execution().enabled
        assert current_array_native_execution() == settings
    assert not current_array_native_execution().enabled


def test_native_score_matrix_preserves_aligned_contributions_and_censoring(native):
    import pandas as pd
    from algobench.formal_array_native import ArrayNativeExecution, array_native_execution
    from algobench.formal_scoring_workspace import ScorerMatrix

    if native.score_matrix_kernel is None:
        pytest.skip('the frozen native array build has no score matrix kernel')
    ids = np.array([2**54, 7, 11, 21, 31], dtype=np.int64)
    scores = {
        'full': pd.Series([-0.0, np.inf, .3, np.nan, 1.0], index=ids),
        'partial': pd.Series([np.nan, .75, .1], index=ids[[4, 1, 0]]),
    }
    masks = {'full': [True, True, False, True, True], 'partial': [True, False, False, True, True]}
    quality = np.array([True, True, True, False, True])
    expected = ScorerMatrix.from_outputs(ids, scores, masks, quality)
    with array_native_execution(ArrayNativeExecution(True, native.identity['manifest'])):
        actual = ScorerMatrix.from_outputs(ids, scores, masks, quality)
        scores['full'].iloc[-1] = np.nextafter(1., np.inf)
        with pytest.raises(ValueError, match='inside'):
            ScorerMatrix.from_outputs(ids, scores, masks, quality)
    for name in ('raw_scores', 'contributions', 'available', 'score_na_counts', 'right_censored_counts'):
        a, b = getattr(expected, name), getattr(actual, name)
        assert a.dtype == b.dtype and a.shape == b.shape and a.tobytes() == b.tobytes()


@pytest.mark.parametrize('union_a', [False, True])
@pytest.mark.parametrize('signed_zero', [False, True])
def test_native_family_maxima_preserve_observability_and_first_winner(native, monkeypatch, union_a, signed_zero):
    import pandas as pd
    from algobench import formal_array_native
    from algobench.formal_array_native import ArrayNativeExecution, array_native_execution
    from algobench.formal_consensus import FORMAL_SCORER_MEMBER_ORDER
    from algobench.formal_proxy_bank import build_mechanism_evidence
    from algobench.formal_scoring_workspace import ScorerMatrix

    if native.score_family_kernel is None:
        pytest.skip('the frozen build has no score family kernel')
    members = FORMAL_SCORER_MEMBER_ORDER
    ids = np.arange(37, dtype=np.int64)
    data = np.random.default_rng(321).choice([0., .5, .75, 1.], (len(ids), len(members)))
    if signed_zero:
        data[0, :] = -0.
    scores = {name: pd.Series(data[:, position], index=ids) for position, name in enumerate(members)}
    bank = ScorerMatrix.from_outputs(ids, scores, {name: np.ones(len(ids), bool) for name in members},
        np.ones(len(ids), bool))
    custom = {name: (ids % 3 != 1)[::-1] for name in members[::3]}
    expected = build_mechanism_evidence(ids, bank, scorer_observable=custom, raw_member_contract=True, union_a=union_a)
    measured = []
    kernel = native.score_family_maxima

    def observe(*args):
        result = kernel(*args)
        measured.append(result is not None)
        return result

    monkeypatch.setattr(native, 'score_family_maxima', observe)
    monkeypatch.setattr(formal_array_native, 'load_array_library', lambda path: native)
    with array_native_execution(ArrayNativeExecution(True, native.identity['manifest'])):
        actual = build_mechanism_evidence(ids, bank, scorer_observable=custom,
            raw_member_contract=True, union_a=union_a)
    assert measured == [not signed_zero]
    assert expected.audit == actual.audit
    for name in ('family_values', 'family_observable', 'union', 'observable'):
        a, b = getattr(expected, name), getattr(actual, name)
        assert a.dtype == b.dtype and a.shape == b.shape and a.tobytes() == b.tobytes()


@pytest.fixture
def native():
    manifest = os.environ.get('SIRUI_ARRAY_NATIVE_MANIFEST')
    if not manifest:
        pytest.skip('explicit frozen native array build required')
    return load_array_library(manifest)


@pytest.mark.parametrize('size', [0, 1, 1001])
@pytest.mark.parametrize('members', [1, 3, 63])
@pytest.mark.parametrize('layout', ['contiguous', 'strided', 'reverse'])
def test_native_maximum_preserves_all_primitive_bits(native, size, members, layout):
    rng = np.random.default_rng(481)
    values = rng.choice(np.array([-np.inf, np.inf, np.nan, -0., 0., .1, .5, 1.]), (size, members))
    valid = rng.integers(0, 2, (size, members), dtype=np.uint8).astype(bool)
    names = tuple(f'm{index}' for index in range(members))
    def column(matrix, index):
        value = matrix[:, index]
        return value.copy() if layout == 'contiguous' else value[::-1] if layout == 'reverse' else value
    columns = {name: column(values, index) for index, name in enumerate(names)}
    masks = {name: column(valid, index) for index, name in enumerate(names)}
    before = audit._maximum_primitives(columns, masks, names, size)
    after = native.maximum_primitives(columns, masks, names, size)
    for reference, actual in zip(before, after, strict=True):
        assert reference.dtype == actual.dtype
        assert reference.shape == actual.shape
        assert reference.tobytes() == actual.tobytes()


def test_native_complete_maximum_audit_preserves_hashes_and_evidence(native, monkeypatch):
    rng = np.random.default_rng(901)
    ids = np.arange(257, dtype=np.int64)[::-1]
    names = tuple(f'm{index}' for index in range(63))
    values = rng.choice(np.array([-0., 0., .4, .7, 1., np.nan, np.inf]), (len(ids), len(names)))
    masks = {name: rng.random(len(ids)) > .2 for name in names}
    columns = {name: values[:, index] for index, name in enumerate(names)}
    base = rng.random(len(ids)) > .1
    side = rng.integers(-1, 2, len(ids))
    sides = dict(buy=side == 1, sell=side == -1, unknown=side == 0)
    before_evidence, after_evidence = [], []
    before = audit.maximum_audit(ids, names, columns, masks, base, sides, evidence_sink=before_evidence.append)
    monkeypatch.setattr(audit, '_maximum_primitives', native.maximum_primitives)
    after = audit.maximum_audit(ids, names, columns, masks, base, sides, evidence_sink=after_evidence.append)
    assert before == after
    for name in before_evidence[0]:
        assert before_evidence[0][name].dtype == after_evidence[0][name].dtype
        assert before_evidence[0][name].tobytes() == after_evidence[0][name].tobytes()


@pytest.mark.parametrize('size', [0, 1, 1003])
@pytest.mark.parametrize('exact_keys', [False, True])
@pytest.mark.parametrize('strided', [False, True])
def test_native_cancel_price_preserves_endpoints_keys_coverage_and_bits(native, size, exact_keys, strided):
    from algobench.algorithm_purpose_factors import _cancel_price_arrays
    rng = np.random.default_rng(342)
    times = np.cumsum(rng.integers(0, 40, size=size, dtype=np.int64))
    values = np.array([np.nan, -np.inf, np.inf, -0., 0., -2., .5, 1., 100.])
    micro, endpoint, spread = (rng.choice(values, size) for _ in range(3))
    count = 113
    cancels = rng.integers(-10, max(2, int(times[-1]) if size else 2), count, dtype=np.int64)
    ends = cancels + rng.integers(0, 100, count, dtype=np.int64)
    selected = np.flatnonzero(rng.random(count) > .2).astype(np.int64)
    exact = None
    if exact_keys:
        ids = rng.integers(1, 9, count, dtype=np.int64)
        sequences = rng.choice(np.array([np.nan, 1., 2., 3., 4., 5., 1.9]), count)
        positions = np.arange(size, dtype=np.int64)
        exact = (ids, sequences, positions,
            rng.integers(1, 9, size, dtype=np.int64), rng.integers(1, 6, size, dtype=np.int64))
    def layout(array):
        if not strided:
            return array
        storage = np.empty(len(array) * 2, dtype=array.dtype)
        storage[::2] = array
        return storage[::2]
    arguments = tuple(map(layout, (times, micro, endpoint, spread, selected, cancels, ends)))
    if exact is not None:
        exact = tuple(map(layout, exact))
    before = _cancel_price_arrays(*arguments, 1., exact)
    after = native.cancel_price(*arguments, 1., exact)
    for expected, actual in zip(before, after, strict=True):
        assert expected.dtype == actual.dtype
        assert expected.tobytes() == actual.tobytes()
