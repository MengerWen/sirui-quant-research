from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '因子/algobench/src'))
from algobench.visible_order_flow import szse_visible_tables


DAY = '2026-06-30'


def frames(orders, trades=(), cancels=()):
    common = dict(channel_no=1, code='000001')
    def frame(rows, fields):
        f = pd.DataFrame(rows, columns=fields)
        for k, v in common.items():
            f[k] = v
        f['data_time'] = pd.to_datetime(DAY + ' ' + f.data_time.astype(str), format='mixed')
        for k in ('seq', 'order_id', 'bid_id', 'ask_id', 'qty'):
            if k in f:
                f[k] = f[k].astype('int64')
        return f
    return (frame(orders, ['seq', 'order_id', 'side', 'qty', 'price', 'ord_type', 'data_time']),
            frame(trades, ['seq', 'bid_id', 'ask_id', 'qty', 'price', 'side', 'data_time']),
            frame(cancels, ['seq', 'order_id', 'side', 'qty', 'data_time']))


def test_zero_fill_market_and_unrested_own_best_are_removed_without_trades():
    for kind in ('M', 'U'):
        out = szse_visible_tables(*frames([(1, 10, 'B', 200, 0., kind, '09:30:00')],
            cancels=[(2, 10, 'B', 200, '09:30:00')]), day=DAY)
        assert out.order.empty and out.cancel.empty and out.trade.empty
        assert out.diagnostics['counts'] == {'Z': 1}
        assert out.diagnostics['removed_quantity'] == out.diagnostics['removed_cancel_quantity'] == 200


def test_normal_own_best_order_uses_arrival_quote_and_retains_manual_cancel():
    out = szse_visible_tables(*frames([(1, 1, 'B', 100, 9.99, 'L', '09:29:00'),
        (2, 10, 'B', 200, 0., 'U', '09:30:00')], cancels=[(3, 10, 'B', 200, '09:30:00')]), day=DAY)
    row = out.order.set_index('order_id').loc[10]
    assert row.price == 9.99 and row.ord_type == 'L' and row.qty == 200
    assert len(out.cancel) == 1


def test_own_best_price_uses_the_preceding_market_order_published_residual():
    out = szse_visible_tables(*frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 10, 'B', 200, 0., 'M', '09:30:00'), (4, 20, 'B', 100, 0., 'U', '09:30:01')],
        [(3, 10, 1, 100, 10., 'N', '09:30:00')]), day=DAY)
    assert out.order.set_index('order_id').loc[20, 'price'] == 10.


def b_case():
    return frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'), (2, 10, 'B', 200, 0., 'M', '09:30:00')],
        [(3, 10, 1, 100, 10., 'N', '09:30:00')], [(4, 10, 'B', 100, '09:30:00')])


def rc_case():
    return frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 2, 'S', 100, 10.01, 'L', '09:29:00'),
        (3, 10, 'B', 200, 0., 'M', '09:30:00')],
        [(4, 10, 1, 100, 10., 'N', '09:30:00')], [(5, 10, 'B', 100, '09:30:00')])


def test_b_case_has_explicit_automatic_and_manual_visible_contracts():
    source = b_case()
    automatic = szse_visible_tables(*source, day=DAY)
    manual = szse_visible_tables(*source, day=DAY, ambiguous='manual')
    a = automatic.order.set_index('order_id').loc[10]
    b = manual.order.set_index('order_id').loc[10]
    assert a.qty == 100 and pd.isna(a.price) and pd.isna(a.ord_type)
    assert b.qty == 200 and b.price == 10. and b.ord_type == 'L'
    assert automatic.cancel.empty and len(manual.cancel) == 1
    assert automatic.classifications.ambiguous.sum() == 1
    pd.testing.assert_frame_equal(automatic.trade, source[1])
    assert automatic.diagnostics['removed_quantity'] == automatic.diagnostics['removed_cancel_quantity'] == 100
    for out in (automatic, manual):
        d = out.diagnostics
        assert d['visible_quantity'] == 2 * d['trade_quantity'] + d['visible_cancel_quantity'] + d['source_live_quantity']


def test_multiple_price_auto_remainder_and_c_d_exceptions():
    order, trade, cancel = frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 2, 'S', 100, 10.01, 'L', '09:29:00'), (3, 10, 'B', 300, 0., 'M', '09:30:00')],
        [(4, 10, 1, 100, 10., 'N', '09:30:00'), (5, 10, 2, 100, 10.01, 'N', '09:30:00')],
        [(6, 10, 'B', 100, '09:30:00')])
    out = szse_visible_tables(order, trade, cancel, day=DAY)
    assert out.diagnostics['counts']['R_a'] == 1 and out.cancel.empty
    cancel['seq'] = 7
    with pytest.raises(ValueError, match='R_d'):
        szse_visible_tables(order, trade, cancel, day=DAY)
    cancel['seq'] = 5
    order.loc[order.order_id.eq(10), 'qty'] = 200
    with pytest.raises(ValueError, match='R_c'):
        szse_visible_tables(order, trade.iloc[:1], cancel, day=DAY)


def test_partially_executed_limit_uses_published_remainder_and_pure_trade_is_unknown():
    for qty in (100, 200):
        out = szse_visible_tables(*frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
            (2, 10, 'B', qty, 10., 'L', '09:30:00'), (4, 20, 'B', 100, 9.9, 'L', '09:30:01')],
            [(3, 10, 1, 100, 10., 'N', '09:30:00')]), day=DAY)
        row = out.order.set_index('order_id').loc[10]
        assert row.qty == qty
        assert row.visible_has_add == (qty == 200)
        assert (row.price == 10. and row.ord_type == 'L') if qty == 200 else (pd.isna(row.price) and pd.isna(row.ord_type))


def test_cutoff_does_not_publish_unfinished_residual_or_accept_late_events():
    source = frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 10, 'B', 200, 10., 'L', '09:34:59.999')],
        [(3, 10, 1, 100, 10., 'N', '09:34:59.999')])
    out = szse_visible_tables(*source, day=DAY)
    row = out.order.set_index('order_id').loc[10]
    assert row.qty == 100 and not row.visible_initial_complete and pd.isna(row.price)
    assert out.diagnostics['cutoff_unpublished_quantity'] == 100
    source[1]['data_time'] = pd.Timestamp(DAY + ' 09:35:00')
    with pytest.raises(ValueError, match='exclusive cutoff'):
        szse_visible_tables(*source, day=DAY)


def test_native_sequences_above_float_exactness_are_preserved():
    source = b_case()
    for frame in source:
        frame['seq'] += 2 ** 53
    out = szse_visible_tables(*source, day=DAY)
    assert out.diagnostics['counts']['R_b'] == 1 and out.cancel.empty


def test_initial_runs_use_native_order_positions_and_sequence_last_execution():
    from snapshot.replay.visible import szse_initial_processing
    source = frames([(1, 31, 'B', 500, 10., 'L', '09:29:00'),
        (2, 41, 'S', 500, 10., 'L', '09:29:00'),
        (3, 51, 'B', 500, 10., 'L', '09:30:00')],
        [(4, 31, 41, 11, 10., 'N', '09:30:00'),
         (5, 51, 41, 12, 10.01, 'N', '09:30:02'),
         (6, 51, 41, 13, 10.01, 'N', '09:30:01'),
         (7, 51, 41, 14, float('nan'), 'N', '09:30:00'),
         (8, 999, 41, 15, 10., 'N', '09:30:00'),
         (9, 31, 41, 99, 10., 'N', '09:29:00')])
    for table in source:
        for column in ('seq', 'order_id', 'bid_id', 'ask_id'):
            if column in table:
                table[column] += 2**53
    tables = tuple(table.iloc[::-1] for table in source)
    before = tuple(table.copy(deep=True) for table in tables)
    result = szse_initial_processing(*tables, day=DAY).set_index('order_id')
    assert list(result.index) == [value+2**53 for value in (31, 41, 51)]
    assert result.initial_quantity.tolist() == [0, 11, 39]
    assert result.initial_messages.tolist() == [0, 1, 3]
    assert result.initial_levels.tolist() == [0, 1, 1]
    assert result.initial_end_seq.tolist() == [value+2**53 for value in (1, 4, 7)]
    assert result.loc[51+2**53, 'initial_end_time'] == pd.Timestamp(DAY+' 09:30:00')
    assert result.attrs['trade_messages_with_unknown_order_reference'] == 1
    for actual, expected in zip(tables, before):
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)
