from copy import deepcopy
import numpy as np
import pyarrow as pa
import pytest

from benchmark_factor_speed_gate import canonical_science, canonical_derived_table, validate_speed_dates
from compare_production_pair_stock import table_bit_comparison


def test_warmup_queue_keeps_the_same_three_representatives_and_excludes_the_extreme_day():
    from benchmark_factor_speed_gate import speed_execution_dates, comparison_dates
    representatives = ['2024-03-20', '2026-03-19', '2026-06-15']
    warmup = ['2024-03-19', '2026-03-18', '2026-06-12']
    queue = sorted(representatives + warmup)
    assert speed_execution_dates(representatives, [], queue) == representatives
    assert speed_execution_dates(representatives, warmup, queue) == queue
    assert comparison_dates({'dates': queue, 'comparison_dates': representatives}) == representatives
    assert comparison_dates({'dates': representatives}) == representatives
    for invalid in (warmup[:2], [warmup[0]] * 3, [representatives[0], *warmup[1:]],
                    ['2024-12-30', *warmup[1:]], ['2023-12-29', *warmup[1:]]):
        with pytest.raises(ValueError, match='warmup requires'):
            speed_execution_dates(representatives, invalid, [*queue, '2024-12-30'])
    with pytest.raises(ValueError, match='comparison dates'):
        comparison_dates({'dates': representatives, 'comparison_dates': warmup})


def test_enabled_shared_replay_must_execute_in_the_real_depth_records():
    from types import SimpleNamespace
    from benchmark_factor_speed_gate import shared_depth_execution
    rows = [dict(native_book_replays=1, replay_plan_builds=1)]
    store = SimpleNamespace(load=lambda *args:dict(artifacts=[dict(path='/owned/telemetry.json')]),
        publisher=SimpleNamespace(read_json=lambda path:dict(stock_metrics=rows)))
    with pytest.raises(ValueError, match='did not execute'):
        shared_depth_execution(store, '2026-03-19')
    rows.append(dict(shared_replay_reused=True, shared_replay_array_bytes=128))
    actual = shared_depth_execution(store, '2026-03-19')
    assert actual['reused'] == 1 and actual['native_book_replays'] == 1 and actual['maximum_array_bytes'] == 128
    rows[:] = [dict(input_rows=0, missing_reason='no_l2_facts')]
    assert shared_depth_execution(store, '2026-03-19')['reused'] == 0


def test_nested_scientific_audit_identity_preserves_schema_nulls_and_float_bits():
    import pandas as pd
    from algobench.formal_exactness import frame_exactness_identity
    frame = pd.DataFrame(dict(code=['000001'], reason=[{'gap': [1, 2]}], value=[-0.], count=[7]))
    reference = frame_exactness_identity(frame)
    assert frame_exactness_identity(frame.copy(deep=True)) == reference
    for column, value in [('reason', {'gap':[1, 3]}), ('value', 0.), ('count', 8)]:
        changed = frame.copy(deep=True)
        changed.at[0, column] = value
        assert frame_exactness_identity(changed) != reference
    changed = frame.copy(deep=True)
    changed['count'] = changed['count'].astype('float64')
    assert frame_exactness_identity(changed) != reference


def test_speed_queue_accepts_strata_without_calendar_adjacency():
    dates = ['2024-03-20', '2026-03-19', '2026-06-15']
    validate_speed_dates(dates, dates)
    for invalid in (dates[:1], dates[::-1], dates + [dates[-1]], ['2024-12-30', '2026-03-19']):
        with pytest.raises(ValueError, match='bounded stratified queue'):
            validate_speed_dates(invalid, [*dates, '2024-12-30'])


def test_science_uses_input_multisets_and_keeps_computed_evidence():
    row = dict(code='000001', input_tables={'order':'raw-order'}, input_tables_sha256='raw', stock_day_sha256='stock',
        input_table_multisets={k:'same rows' for k in ('order', 'trade', 'cancel')}, factor_events={'values':'events'},
        shared_artifacts={'candidate_count':7}, response_winners={'score':1.})
    left = {'exactness':[row], 'candidate_hash':'candidate'}
    right = deepcopy(left)
    right['exactness'][0].update(input_tables={'order':'permuted'}, input_tables_sha256='other', stock_day_sha256='other')
    assert canonical_science(left) == canonical_science(right)
    right['exactness'][0]['input_table_multisets']['order'] = 'different rows'
    assert canonical_science(left) != canonical_science(right)
    right = deepcopy(left)
    right['exactness'][0]['shared_artifacts']['candidate_count'] += 1
    assert canonical_science(left) != canonical_science(right)
    del right['exactness'][0]['input_table_multisets']['trade']
    with pytest.raises(ValueError, match='complete row-order-independent'):
        canonical_science(right)


def test_component_repartition_preserves_stock_internal_rows_and_float_bits():
    def stock(code, values):
        return pa.table(dict(code=[code]*len(values), score=values, ids=[[2**54+1, i] for i in range(len(values))]))
    a, b = stock('000001', [0., -0.]), stock('000002', [np.nan, .5])
    left = canonical_derived_table([a, b])
    right = canonical_derived_table([b, a])
    assert table_bit_comparison(left, right)['passed']
    changed = canonical_derived_table([b, stock('000001', [-0., 0.])])
    assert not table_bit_comparison(left, changed)['passed']


def test_stock_run_canonicalization_preserves_noncontiguous_runs_and_dictionary_values():
    codes = ['000002', '000001', '000001', '000002', '000001']
    source = pa.table(dict(code=pa.array(codes).dictionary_encode(),
        score=[-0., 1., np.nan, 0., 2.], ids=[[2**54+i] for i in range(5)]))
    expected = source.take(pa.array([1, 2, 4, 0, 3]))
    actual = canonical_derived_table([source.slice(0, 3), source.slice(3)])
    assert table_bit_comparison(actual, expected)['passed']
    # Stock slices retain the source buffers rather than copying all audit cells.
    assert actual['score'].chunk(0).buffers()[1].address == source['score'].chunk(0).buffers()[1].address
    assert canonical_derived_table([source.slice(0, 0)]).equals(source.slice(0, 0))


def test_candidate_reference_requires_complete_signed_baseline(monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    import benchmark_factor_speed_gate as speed
    import algobench.artifact_io as artifacts
    dates = ['2024-03-20', '2026-03-19', '2026-06-15']
    identity = dict(canonical_dates=dates, business_code={'sha256':'baseline'})
    measured = dict(status='accepted',identity=identity,completed=[dict(date=d) for d in dates])
    baseline = dict(output_root='/baseline',complete_process_sample=dict(path=str(Path('/sample'))),expected_sample_sha256='a'*64)
    monkeypatch.setattr(speed,'load_definition',lambda _:baseline)
    monkeypatch.setattr(artifacts,'ObjectPublication',lambda *a:SimpleNamespace(
        read_json=lambda p:identity if p.name=='run_identity.json' else measured))
    args = SimpleNamespace(object_publication_mount='/mount',object_publication_prefix='bucket',
        dates=dates,complete_process_sample=Path('/sample'),expected_sample_sha256='a'*64)
    assert speed.reference_business_code(args,Path('/definition'))==identity['business_code']
    measured['completed'].pop()
    with pytest.raises(ValueError,match='accepted baseline selection'):
        speed.reference_business_code(args,Path('/definition'))
