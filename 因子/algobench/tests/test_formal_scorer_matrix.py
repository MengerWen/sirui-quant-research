import numpy as np
import pandas as pd
import pytest

from algobench.formal_aggregation import AggregationContext
from algobench.formal_engine import _validated_scores
from algobench.formal_scoring_workspace import ScorerMatrix
from test_formal_calibration_active_groups import corrected_runtime


def context():
    from test_formal_aggregation import _known_answer_lifecycle
    lifecycle = _known_answer_lifecycle()
    lifecycle['order_id'] = np.asarray([2**60+3, 2**60+1, 2**60+4, 2**60+2], dtype=np.int64)
    return AggregationContext.from_lifecycle(lifecycle, price_tick_scale=1.)


@pytest.mark.parametrize('dtype', ['float64', 'Float64', 'object'])
def test_one_stock_matrix_preserves_all_member_values_masks_counts_and_order(dtype, monkeypatch):
    ctx = context()
    scores, horizons = {}, {}
    for column in range(69):
        positions = np.roll(np.arange(4), column % 4)[:1+column % 4]
        values = np.asarray([np.nextafter(0., 1.), -0., np.nan, .75])[positions]
        if dtype == 'object':
            values = [str(value) if np.isfinite(value) else value for value in values]
        scores[str(column)] = pd.Series(values, index=ctx.order_id[positions], dtype=dtype)
        horizons[str(column)] = np.asarray([True, column % 2 == 0, True, False])
    expected = {}
    for name, series in scores.items():
        raw = ctx.aligned_scores(_validated_scores(series))
        observed = ctx.lifecycle_quality_mask & horizons[name] & np.isfinite(raw)
        expected[name] = (raw, np.where(observed, raw, 0.), observed,
            int(pd.isna(raw).sum()), int((ctx.lifecycle_quality_mask & ~horizons[name]).sum()))
    calls = []
    original = pd.Index.get_indexer

    def lookup(self, *args, **kwargs):
        calls.append(len(args[0]))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pd.Index, 'get_indexer', lookup)
    matrix = ScorerMatrix.from_outputs(ctx.order_id, scores, horizons, ctx.lifecycle_quality_mask)
    assert len(calls) == 1
    assert matrix.names == tuple(scores) and len(matrix) == 69
    np.testing.assert_array_equal(matrix.order_ids, ctx.order_id)
    for column, name in enumerate(scores):
        raw, contribution, observed, missing, censored = expected[name]
        np.testing.assert_array_equal(matrix.raw_scores[:, column].view(np.uint64), raw.view(np.uint64))
        np.testing.assert_array_equal(matrix[name].view(np.uint64), contribution.view(np.uint64))
        np.testing.assert_array_equal(matrix.available[:, column], observed)
        assert matrix.score_na_counts[column] == missing
        assert matrix.right_censored_counts[column] == censored
    for value in (matrix.order_ids, matrix.raw_scores, matrix.contributions, matrix.available,
                  matrix.score_na_counts, matrix.right_censored_counts):
        assert not value.flags.writeable


def test_matrix_owns_buffers_and_is_independent_of_member_and_source_order():
    ctx = context()
    scores = dict(a=pd.Series([.25, -.0, .5, 1.], index=ctx.order_id),
                  b=pd.Series([.2, .4], index=ctx.order_id[[2, 0]]))
    horizons = {name: np.ones(4, dtype=bool) for name in scores}
    first = ScorerMatrix.from_outputs(ctx.order_id, scores, horizons, ctx.lifecycle_quality_mask)
    changed_order = {name: scores[name].iloc[::-1] for name in reversed(scores)}
    second = ScorerMatrix.from_outputs(ctx.order_id, changed_order, horizons, ctx.lifecycle_quality_mask)
    for name in scores:
        np.testing.assert_array_equal(first[name].view(np.uint64), second[name].view(np.uint64))
    before = first.raw_scores.copy()
    scores['a'].iloc[0] = .75
    np.testing.assert_array_equal(first.raw_scores.view(np.uint64), before.view(np.uint64))


@pytest.mark.parametrize('fault', ['unknown', 'duplicate', 'coerced_duplicate', 'range', 'mask', 'coverage'])
def test_matrix_rejects_undefined_order_axes_and_invalid_scores(fault):
    ids = np.arange(1, 5, dtype=np.int64)
    scores, horizons = dict(a=pd.Series([.2, .4], index=[1, 2])), dict(a=np.ones(4, dtype=bool))
    error = ValueError
    if fault == 'unknown':
        scores['a'].index = [1, 5]
        error = KeyError
    elif fault == 'duplicate':
        scores['a'].index = [1, 1]
    elif fault == 'coerced_duplicate':
        scores['a'].index = [1.1, 1.2]
    elif fault == 'range':
        scores['a'].iloc[0] = 1.0001
    elif fault == 'mask':
        horizons['a'] = np.ones(3, dtype=bool)
    else:
        horizons = {}
    with pytest.raises(error):
        ScorerMatrix.from_outputs(ids, scores, horizons, np.ones(4, dtype=bool))


def test_matrix_preserves_nan_payloads_and_empty_axes():
    nan = np.asarray([0x7ff8000000000017], dtype=np.uint64).view(np.float64)[0]
    scores = dict(a=pd.Series([nan, -0.], index=[7, 9]))
    matrix = ScorerMatrix.from_outputs([7, 9], scores, dict(a=[True, True]), [True, True])
    np.testing.assert_array_equal(matrix.raw_scores[:, 0].view(np.uint64), np.asarray([nan, -0.]).view(np.uint64))
    empty = ScorerMatrix.from_outputs([], dict(a=pd.Series([], dtype=float)), dict(a=[]), [])
    assert empty.raw_scores.shape == (0, 1) and empty.score_na_counts.tolist() == [0]


def test_matrix_preserves_reference_infinite_score_alignment_policy():
    ctx = context()
    full = pd.Series([np.inf, .5, .25, 0.], index=ctx.order_id, name='score')
    matrix = ScorerMatrix.from_outputs(ctx.order_id, dict(a=full), dict(a=np.ones(4, dtype=bool)),
        ctx.lifecycle_quality_mask)
    reference = ctx.aligned_scores(_validated_scores(full))
    np.testing.assert_array_equal(matrix.raw_scores[:, 0], reference)
    assert not matrix.available[0, 0] and matrix['a'][0] == 0.
    for partial in (full.iloc[:2], full.iloc[::-1]):
        with pytest.raises(ValueError, match='inside'):
            ctx.aligned_scores(_validated_scores(partial))
        with pytest.raises(ValueError, match='inside'):
            ScorerMatrix.from_outputs(ctx.order_id, dict(a=partial), dict(a=np.ones(4, dtype=bool)),
                ctx.lifecycle_quality_mask)


@pytest.mark.parametrize('method_version', [1, 3])
def test_complete_raw_engine_matrix_preserves_rows_audits_and_censoring(corrected_runtime, tmp_path,
        monkeypatch, method_version):
    from dataclasses import replace
    import hashlib
    import json
    import algobench.formal_scope_runtime as contrast
    from algobench.formal_engine import PreregisterCatalog, FormalFactorEngine, EngineConfig
    from algobench.formal_corrected344_manifest import (
        OLD_REGISTRY, DEFAULT_SCOPE, CURRENT_METHOD_REGISTRY, CURRENT_METHOD_SCOPE,
    )
    from algobench.formal_scorers import build_formal_scorer_registry
    from algobench.formal_derived_fragments import PreparedRawBankAudit, prepare_raw_bank_audit
    from algobench.formal_exactness import identities_sha256
    from test_formal_engine import _synthetic_events
    runtime, window = corrected_runtime
    path = tmp_path / 'runtime.json'
    path.write_text(json.dumps(runtime), encoding='utf-8')
    monkeypatch.setattr(contrast, 'Z3_OLD_RUNTIME_SHA', hashlib.sha256(path.read_bytes()).hexdigest())
    catalog = PreregisterCatalog.from_path(CURRENT_METHOD_REGISTRY if method_version == 3 else OLD_REGISTRY,
        frozen_parameters_path=path, window_spec=window,
        feature_manifest_path=CURRENT_METHOD_SCOPE if method_version == 3 else DEFAULT_SCOPE,
        scope_runtime_contrast=contrast.Z3_CONTRAST if method_version == 3 else None)
    config = EngineConfig(window_spec=window, phase='score', pair_scoring_mode='stream',
        event_replay_mode='fused', capture_exactness_evidence=True)
    events = _synthetic_events()
    events['ts'] = pd.Timestamp(contrast.Z3_DATE) + (events.ts-events.ts.dt.normalize())
    results = []
    with monkeypatch.context() as clocks:
        # Freeze execution timers so every telemetry field can be compared.
        clocks.setattr('time.perf_counter', lambda: 0.)
        for mode in ('reference', 'matrix'):
            engine = FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
                config=replace(config, stock_scoring_mode=mode))
            results.append(engine.run_stock_day(events, code='000001', date=contrast.Z3_DATE))
    reference, matrix = results
    pd.testing.assert_frame_equal(reference.row, matrix.row, check_exact=True)
    assert reference.telemetry == matrix.telemetry
    assert identities_sha256(dict(reference.exactness_evidence)) == identities_sha256(dict(matrix.exactness_evidence))
    assert dict(reference.proxy_bank_telemetry) == dict(matrix.proxy_bank_telemetry)
    for kind in reference.audit_tables:
        fingerprints = []
        for result in results:
            table = result.audit_tables[kind]
            prepared = table if isinstance(table, PreparedRawBankAudit) else prepare_raw_bank_audit(
                kind, table, date=contrast.Z3_DATE, code='000001')[0]
            fingerprints.append(prepared.logical_fingerprint)
        assert fingerprints[0] == fingerprints[1]
    assert matrix.cache_counts['aggregation_score_alignment_count'] == 1
    assert reference.cache_counts['aggregation_score_alignment_count'] == sum(
        row.status == 'computed' for row in reference.telemetry)


@pytest.mark.parametrize('union_a', [False, True])
@pytest.mark.parametrize('override', ['none', 'horizon', 'different'])
def test_matrix_mechanisms_preserve_all_winner_counts_and_explicit_coverage(union_a, override):
    from algobench.formal_consensus import FORMAL_SCORER_MEMBER_ORDER
    from algobench.formal_proxy_bank import build_mechanism_evidence
    rng = np.random.default_rng(137)
    ids = np.arange(513, dtype=np.int64) + 2**60
    scores = {name: pd.Series(rng.choice([0., -0., .25, .5, 1., np.nan], len(ids)), index=ids)
              for name in FORMAL_SCORER_MEMBER_ORDER}
    masks = {name: rng.random(len(ids)) > .2 for name in scores}
    bank = ScorerMatrix.from_outputs(ids, scores, masks, rng.random(len(ids)) > .1)
    observed = None if override == 'none' else {
        name: (bank.available[:, position] if override == 'horizon' else rng.random(len(ids)) > .3)
        for position, name in enumerate(bank.names)}
    reference = build_mechanism_evidence(ids, dict(bank), scorer_observable=observed,
        raw_member_contract=True, union_a=union_a)
    matrix = build_mechanism_evidence(ids, bank, scorer_observable=observed,
        raw_member_contract=True, union_a=union_a)
    for field in ('family_values', 'family_observable', 'union', 'observable'):
        left, right = getattr(reference, field), getattr(matrix, field)
        if left.dtype.kind == 'f':
            left, right = left.view(np.uint64), right.view(np.uint64)
        np.testing.assert_array_equal(left, right)
    assert reference.audit == matrix.audit


def test_column_ordered_directional_matrix_keeps_individual_numpy_reductions():
    from algobench.formal_aggregation import reduce_count_directional_matrix
    from test_formal_proxy_bank import _aggregation_context
    aggregation = _aggregation_context(('B', 'S', 'B', 'S') * 251)
    rng = np.random.default_rng(13)
    values = rng.uniform(-1., 1., (len(aggregation.order_id), 43))
    result = reduce_count_directional_matrix(aggregation, values, minimum=-1., maximum=1.,
        preserve_column_sum_order=True)
    for side in ('buy', 'sell'):
        mask = aggregation.count_base_mask & getattr(aggregation, side+'_side_mask')
        expected = np.asarray([np.sum(values[mask, column], dtype=np.float64)
            / aggregation.window_count for column in range(values.shape[1])])
        np.testing.assert_array_equal(getattr(result, side).view(np.uint64), expected.view(np.uint64))
