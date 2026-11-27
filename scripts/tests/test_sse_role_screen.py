import json

import numpy as np
import pandas as pd
import pytest

from run_sse_role_screen import (
    END_EXCLUSIVE_NS, EVIDENCE, forward_labels, load_catalog, maximum_correlations,
    prepare_labels, recommendations,
)


def test_frozen_dedup_evidence_matches_all_catalog_rows():
    catalog = load_catalog()
    evidence = json.loads((EVIDENCE / 'extension-dedup.json').read_bytes())
    kept = set(evidence['retained'])
    removed = {p['candidate']: p for p in evidence['removed']}
    assert len(kept) == 144
    assert len(removed) == 21
    assert len({item['family_id'] for item in catalog.values()}) == 44
    assert not kept & removed.keys()
    assert kept | removed.keys() == set(catalog)
    for name, row in catalog.items():
        assert row['sse_ext_status'] == ('retained' if name in kept else 'removed')
        assert row['sse_ext_inputs_sha256'] == evidence['inputs']['sha256']
    for name, pair in removed.items():
        assert catalog[name]['sse_ext_dedup_peer'] == pair['representative']
        assert pair['representative'] in kept
        assert abs(pair['r']) > .95 and pair['common_days'] >= 60
        assert pair['denominator'] == 'days' or pair['common'] >= 1000


def test_forward_labels_respect_half_open_folds_actions_and_calendar():
    dates = ['2026-10-26', '2026-10-27', '2026-10-28', '2026-10-29', '2026-10-30']
    quotes = pd.DataFrame({'date': dates, 'code': ['600000'] * 5,
                           'volume': [5, 5, 0, 5, 5], 'close': [10., 5., 6., 6., 9.]})
    events = [{'ex_date': dates[1], 'order_book_id': '600000.XSHG', 'ex_cum_factor': 2.}]
    labels = forward_labels(quotes.set_index(['date', 'code']), dates, [1, 1, 1, 2, 2], events)
    assert labels['t1'].loc[(dates[0], '600000')] == 0.
    assert (dates[1], '600000') not in labels['t1'].index
    assert (dates[0], '600000') not in labels['t2'].index
    assert (dates[1], '600000') not in labels['t3'].index
    assert (dates[4], '600000') not in labels['t1'].index
    assert labels['t1'].loc[(dates[3], '600000')] == .5


def test_no_fee_for_unfilled_orders_and_no_sell_fee_on_terminal_mark():
    raw = pd.DataFrame({
        'date': ['2026-10-30'] * 3, 'horizon': ['close'] * 3,
        'code': ['600001', '600002', '600003'], 'score': [1., 2., 3.],
        'long_entry_fraction': [0., 1., 1.], 'long_entry_price': [np.nan, 10., 10.],
        'long_exit_fraction': [0., 1., 0.], 'long_exit_price': [np.nan, 11., np.nan],
    })
    carry = pd.DataFrame({
        'date': ['2026-10-30'], 'horizon': ['close'], 'code': ['600003'], 'side': ['long'],
        'exit_stamp': [[]], 'exit_fraction': [[]], 'exit_price': [[]],
        'entry_fraction': [1.], 'entry_price': [10.], 'realized_fraction': [0.],
        'terminal': ['marked'], 'terminal_stamp': [1], 'terminal_price': [12.],
    })
    result = prepare_labels(raw, carry)
    assert result[('net', 'close')].to_list() == pytest.approx(
        [0., .10 - .00009 - 1.1 * .00059, .20 - .00009])
    assert result[('exit_failed', 'close')].to_list() == [0., 0., 1.]
    late = carry.assign(exit_stamp=[[END_EXCLUSIVE_NS]], exit_fraction=[[1.]],
                        exit_price=[[999.]], realized_fraction=[1.], terminal=[None])
    censored = prepare_labels(raw, late)
    assert np.isnan(censored[('net', 'close')].iloc[-1])
    assert np.isnan(censored[('label', 'close')].iloc[-1])
    assert bool(censored[('censored_after_cutoff', 'close')].iloc[-1])
    assert censored[('exit_failed', 'close')].iloc[-1] == 1.


def test_only_oof_can_assign_a_role_and_stock_needs_old_column_check():
    name = 'VAR-TEST'
    catalog = {name: {'scope': 'stock', 'type': 'continuous', 'role_for_first_trial': 'control'}}
    row = dict(variant_id=name, metric='controlled_pic', horizon='morning', segment='oof',
               days=200, budget=None, p=.001, mean=.04)
    test_only = dict(row, segment='headwind', p=1e-12)
    assert recommendations([test_only], catalog, {})[0]['provisional_oof_roles'] == []
    unknown = recommendations([row], catalog, {})[0]
    assert unknown['provisional_oof_roles'] == ['main'] and not unknown['recommended_roles']
    assert recommendations([row], catalog, {name: {'abs_r': .96}})[0]['recommended_roles'] == []
    moved = recommendations([row], catalog, {name: {'abs_r': .1}})[0]
    assert moved['recommended_roles'] == ['main'] and moved['route'] == '转学'


def test_full_340_column_screen_reports_peer_and_nominal_level(tmp_path):
    names = [f'b{i}' for i in range(340)]
    codes = [str(600000 + i) for i in range(48)]
    dates = ['2024-07-01', '2024-07-02']
    keys = pd.MultiIndex.from_product([dates, codes], names=['date', 'code'])
    frame = pd.DataFrame(0., index=keys, columns=names)
    x = np.tile(np.arange(48, dtype=float), 2)
    level = x > 20
    frame['b17'] = -x
    frame['b52'] = level
    path = tmp_path / 'baseline.parquet'
    frame.reset_index().to_parquet(path, index=False)
    factors = pd.DataFrame({0: x, 1: level}, index=keys)
    identity = [('stock', ''), ('category', 'reopen')]
    catalog = {k: {'scope': 'stock'} for k, _ in identity}
    found = maximum_correlations(path, factors, identity, catalog,
                                 {'source': {'columns': names}}, dates)
    assert found['stock'] == dict(abs_r=1., peer='b17', level='', r=-1., pairs=96)
    assert found['category'] == dict(abs_r=1., peer='b52', level='reopen', r=1., pairs=96)
