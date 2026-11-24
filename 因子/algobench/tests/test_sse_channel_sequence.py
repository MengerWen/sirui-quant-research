import json

import numpy as np
import pandas as pd
import pytest

from algobench.cancel_phase_panel import WINDOW
from algobench.sse_channel_sequence import CLOCK, EQUITY_CLOCK, ChannelSequenceIndex, build_channel_index, descriptive_kappas
from algobench.sse_order_flow import sse_to_szse_tables
from test_sse_order_flow import tables, book

DAY = "2026-06-30"


def test_native_active_orders_match_stock_scoped_pandas_reference():
    from algobench.formal_sse_clock_native import clock_build, order_support
    from algobench.sse_channel_sequence import _pandas_order_support
    build = clock_build()
    if not build:
        pytest.skip("native SSE clock library is not installed")
    rng = np.random.default_rng(603)
    start = pd.Timestamp(DAY + " 09:30:00")
    size = 480
    trade = pd.DataFrame(dict(code=rng.choice(["600000","688001",None],size),
        seq=np.arange(size)*2+1, side=rng.choice(["B","S",""],size),
        bid_id=rng.integers(-1,55,size), ask_id=rng.integers(-1,55,size),
        data_time=start+pd.to_timedelta(np.arange(size)-150,unit="s")))
    order = pd.DataFrame(dict(code=np.repeat(["600000","688001",None],38),
        order_id=np.tile(np.arange(-1,37),3), seq=np.arange(114)*8+2,
        data_time=start+pd.to_timedelta(np.arange(114)-40,unit="s")))
    for t,o in ((trade,order),(trade.iloc[:0],order),(trade,order.iloc[:0])):
        expected = _pandas_order_support(t,o,start)
        actual = order_support(build[0],t,o,start)
        for left,right in zip(actual,expected,strict=True):
            np.testing.assert_array_equal(left,right)
    with pytest.raises(ValueError,match="duplicate published order"):
        order_support(build[0],trade,pd.concat([order,order.iloc[:1]]),start)


@pytest.mark.parametrize('dtype',['object','string','string[pyarrow]'])
@pytest.mark.parametrize('missing',[False,True])
def test_channel_dictionary_projection_keeps_original_string_and_equity_semantics(dtype,missing):
    from algobench.sse_channel_sequence import _channel_code_projection,EQUITY_PREFIXES
    values=[b'600001.SH','600001.SH','688001','11','abc']
    source=pd.Series(values+([None,np.nan,pd.NA] if missing else []),dtype=dtype)
    expected=source.astype(str).str.split('.').str[0].str.zfill(6)
    codes,mask=_channel_code_projection(source)
    pd.testing.assert_series_equal(codes,expected,check_names=False)
    expected_mask=expected.str.startswith(EQUITY_PREFIXES)
    pd.testing.assert_series_equal(pd.Series(mask,index=source.index).astype('boolean'),
        expected_mask.astype('boolean'),check_names=False)


def index(o, t, c, channel=5):
    return build_channel_index(t, o, c, day=DAY, channel_no=channel, code_version="synthetic-v1")


def test_channel_delta_cache_preserves_empty_axes_large_gaps_and_identity(tmp_path):
    positions = np.array([1, 2**53 + 3, np.iinfo(np.int64).max], dtype=np.int64)
    clock = ChannelSequenceIndex(DAY, 5, positions[1:2], positions[:0], positions, {},
                                 "synthetic-input", "synthetic-code", clock=EQUITY_CLOCK)
    for encode_deltas in (False, True):
        path = tmp_path / f"clock-{encode_deltas}.npz"
        clock.save(path, compression_level=1, encode_deltas=encode_deltas)
        restored = ChannelSequenceIndex.load(path, expected_identity=clock.identity,
                                             expected_clock=EQUITY_CLOCK)
        for name in ("births", "residuals", "observed"):
            np.testing.assert_array_equal(getattr(restored, name), getattr(clock, name))
        np.testing.assert_array_equal(restored.map_sequence(positions), clock.map_sequence(positions))
        assert restored.identity == clock.identity


@pytest.mark.parametrize('clock',[CLOCK,EQUITY_CLOCK])
@pytest.mark.parametrize('provenance',[None,'','a'*64])
def test_channel_source_provenance_preserves_positions_and_full_validation(clock,provenance):
    o,t,c=tables(book(),[(5,"09:30:00",10,2,"B",600,10.)])
    options=dict(day=DAY,channel_no=5,clock=clock,code_version='synthetic-v1')
    expected=build_channel_index(t,o,c,**options)
    actual=build_channel_index(t,o,c,input_sha256=provenance,**options)
    for name in ('births','residuals','observed'):
        np.testing.assert_array_equal(getattr(actual,name),getattr(expected,name))
    assert actual.completeness==expected.completeness
    assert actual.input_sha256==(provenance or expected.input_sha256)
    conflict=pd.concat([t,t.assign(bid_id=99)],ignore_index=True)
    with pytest.raises(ValueError,match='conflicting'):
        build_channel_index(conflict,o,c,input_sha256=provenance,**options)


def test_trade_splitting_preserves_one_birth_per_order():
    o, t, c = tables(book(), [(5, "09:30:00", 10, 2, "B", 600, 10.)])
    a = index(o, t, c)
    extra = t.assign(seq=6, qty=300)
    t = pd.concat([t.assign(qty=300), extra], ignore_index=True)
    b = index(o, t, c)
    np.testing.assert_array_equal(a.births, b.births)
    assert len(b.births) == 1
    assert b.map_sequence(np.array([5, 6])).tolist() == [6, 7]


def test_other_channel_does_not_change_message_positions():
    o, t, c = tables(book(), [(5, "09:30:00", 10, 2, "B", 600, 10.)])
    a = index(o, t, c)
    b = index(pd.concat([o, o.assign(channel_no=6)]),
              pd.concat([t, t.assign(channel_no=6, seq=999)]), c)
    assert a.identity == b.identity
    np.testing.assert_array_equal(a.map_sequence(a.observed), b.map_sequence(b.observed))


def test_full_channel_publication_restores_szse_positions_across_securities():
    # SZSE positions: passive A=1, passive B=2, birth A=3, trades A=4/5,
    # birth B=6, trade B=7, passive C=8, birth C=9, trade C=10.
    o, t, c = tables([(1, "09:29:58", 10, "S", 600, 10.),
                       (2, "09:29:58", 20, "S", 600, 10.),
                       (6, "09:30:01", 200, "B", 400, 10.),
                       (7, "09:30:02", 30, "S", 600, 10.)],
                      [(3, "09:30:00", 100, 10, "B", 300, 10.),
                       (4, "09:30:00", 100, 10, "B", 300, 10.),
                       (5, "09:30:01", 200, 20, "B", 600, 10.),
                       (8, "09:30:03", 300, 30, "B", 600, 10.)])
    o.loc[o.order_id.eq(20) | o.order_id.eq(200), "code"] = "600001"
    t.loc[t.bid_id.eq(200), "code"] = "600001"
    i = index(o, t, c)
    assert i.births.tolist() == [3, 5, 8] and i.residuals.tolist() == [6]
    assert i.map_sequence(np.array([1, 2, 3, 4, 5, 7, 8])).tolist() == [1, 2, 4, 5, 7, 8, 10]
    for code in ["600000", "600001"]:
        out = sse_to_szse_tables(o.loc[o.code.eq(code)], t.loc[t.code.eq(code)], c,
                                  window_spec=WINDOW, clock=CLOCK, channel_index=i)
        all_seq = np.concatenate([f.seq.to_numpy() for f in [out.order, out.trade, out.cancel]])
        assert len(np.unique(all_seq)) == len(all_seq)
    out = sse_to_szse_tables(o.loc[o.code.eq("600001")], t.loc[t.code.eq("600001")], c,
                              window_spec=WINDOW, clock=CLOCK, channel_index=i)
    assert out.order.set_index("order_id").loc[200, "seq"] == 6
    assert out.trade.seq.tolist() == [7]


def test_residual_merge_and_all_channel_births_change_only_explicit_option():
    o, t, c = tables(book() + [(6, "09:30:00", 10, "B", 400, 10.)],
                      [(5, "09:30:00", 10, 2, "B", 600, 10.)],
                      [(7, "09:30:02", 10, "B", 100)])
    other = t.assign(seq=4, code="600001", bid_id=20, ask_id=21)
    i = index(o, pd.concat([other, t]), c)
    out = sse_to_szse_tables(o, t, c, window_spec=WINDOW, clock=CLOCK, channel_index=i)
    assert out.order.seq.tolist() == [1, 2, 3, 6]
    assert out.trade.seq.tolist() == [7] and out.cancel.seq.tolist() == [8]
    native = sse_to_szse_tables(o, t, c, window_spec=WINDOW)
    assert native.order.seq.tolist() == [1, 2, 3, 5]
    assert out.diagnostics["clock"] == CLOCK
    assert out.diagnostics["kappa_enabled"] is False


@pytest.mark.parametrize("compression_level", [None, 1])
def test_exclusive_0935_cutoff_and_cache_identity(tmp_path, compression_level):
    o, t, c = tables(book(), [(5, "09:30:00", 10, 2, "B", 600, 10.),
                              (6, "09:35:00", 11, 3, "B", 100, 10.01)])
    i = index(o, t, c)
    assert i.births.tolist() == [5] and i.observed.tolist() == [1, 2, 3, 5]
    out = sse_to_szse_tables(o, t, c, window_spec=WINDOW, clock=CLOCK, channel_index=i)
    assert out.trade.seq.tolist() == [6]
    path = tmp_path/"channel.npz"
    i.save(path, compression_level=compression_level)
    restored = ChannelSequenceIndex.load(path, expected_identity=i.identity)
    np.testing.assert_array_equal(restored.births, i.births)
    np.testing.assert_array_equal(restored.residuals, i.residuals)
    np.testing.assert_array_equal(restored.observed, i.observed)
    bad = dict(i.identity, code_version="other-code")
    with pytest.raises(ValueError, match="identity"):
        ChannelSequenceIndex.load(path, expected_identity=bad)
    mpath = path.with_suffix(".npz.json")
    m = json.loads(mpath.read_text()); m["clock"] = "v2"
    mpath.write_text(json.dumps(m))
    with pytest.raises(ValueError, match="incompatible"):
        ChannelSequenceIndex.load(path)


def test_descriptive_kappa_never_changes_q_and_clocks_cannot_be_combined():
    o, t, c = tables(book(), [(5, "09:30:00", 10, 2, "B", 600, 10.)])
    i = index(o, t, c)
    assert descriptive_kappas([i]) == {5: 1.0}
    with pytest.raises(ValueError, match="requires"):
        sse_to_szse_tables(o, t, c, window_spec=WINDOW, clock=CLOCK)
    with pytest.raises(ValueError, match="combine"):
        sse_to_szse_tables(o, t, c, window_spec=WINDOW, clock=CLOCK, channel_index=i, clock_scale=2.)


def test_conflicting_messages_fail_closed_and_native_gaps_remain():
    o, t, c = tables(book(), [(5, "09:30:00", 10, 2, "B", 600, 10.)])
    i = index(o, t, c)
    assert i.completeness["observed_fraction"] == 4/5
    assert i.map_sequence(np.array([3, 5])).tolist() == [3, 6]
    with pytest.raises(ValueError, match="conflicting"):
        index(o, pd.concat([t, t.assign(bid_id=11)]), c)


def test_equity_clock_counts_all_stock_prefixes_and_observed_positions(tmp_path):
    o, t, c = tables(book(), [(50, "09:30:00", 10, 2, "B", 600, 10.)])
    extra = o.iloc[:1].assign(code="688999", seq=20, order_id=100)
    fund = o.iloc[:1].assign(code="510300", seq=30, order_id=200)
    o = pd.concat([o, extra, fund], ignore_index=True)
    i = build_channel_index(t, o, c, day=DAY, channel_no=5, clock=EQUITY_CLOCK)
    assert i.observed.tolist() == [1, 2, 3, 20, 50]
    assert i.map_sequence(np.array([3, 20, 50])).tolist() == [3, 4, 6]
    assert "observed_fraction" not in i.completeness
    out = sse_to_szse_tables(o.loc[o.code.eq("600000")], t, c, window_spec=WINDOW,
                             clock=EQUITY_CLOCK, channel_index=i)
    assert out.trade.seq.tolist() == [6]
    assert out.order.seq.tolist() == [1, 2, 3, 5]
    path = tmp_path / "equity.npz"
    i.save(path)
    with pytest.raises(ValueError, match="incompatible"):
        ChannelSequenceIndex.load(path)
    assert ChannelSequenceIndex.load(path, expected_clock=EQUITY_CLOCK).identity == i.identity
    with pytest.raises(ValueError, match="identities"):
        sse_to_szse_tables(o.loc[o.code.eq("600000")], t, c, window_spec=WINDOW,
                           clock=CLOCK, channel_index=i)


def test_equity_residual_and_birth_keep_integer_causal_positions():
    o, t, c = tables(book() + [(100, "09:30:00", 10, "B", 400, 10.)],
                      [(50, "09:30:00", 10, 2, "B", 600, 10.),
                       (200, "09:35:00", 11, 3, "B", 100, 10.01)],
                      [(150, "09:30:02", 10, "B", 100)])
    i = build_channel_index(t, o, c, day=DAY, channel_no=5, clock=EQUITY_CLOCK)
    out = sse_to_szse_tables(o, t, c, window_spec=WINDOW, clock=EQUITY_CLOCK, channel_index=i)
    assert out.trade.seq.tolist() == [5] and out.cancel.seq.tolist() == [6]
    assert out.order.seq.tolist() == [1, 2, 3, 4]


def test_equity_mapping_requires_an_observed_source_endpoint():
    o, t, c = tables(book(), [(50, "09:30:00", 10, 2, "B", 600, 10.)])
    i = build_channel_index(t, o, c, day=DAY, channel_no=5, clock=EQUITY_CLOCK)
    with pytest.raises(ValueError, match="observed"):
        i.map_sequence(np.array([4, 49, 51]))


@pytest.mark.parametrize("field,value", [
    ("births", np.array([4])),
    ("residuals", np.array([4])),
    ("observed", np.array([1., 2., 3., 5.5])),
])
def test_index_requires_exact_integer_positions_in_its_source(field, value):
    from dataclasses import replace
    o, t, c = tables(book(), [(5, "09:30:00", 10, 2, "B", 600, 10.)])
    i = index(o, t, c)
    with pytest.raises(ValueError, match="integer|observed"):
        replace(i, **{field: value})


def test_equity_cutoff_requires_cancel_time_or_a_verified_gateway_bound():
    o, t, c = tables(book(), [(5, "09:30:00", 10, 2, "B", 600, 10.)],
                      [(7, "09:35:00", 1, "B", 500)])
    with pytest.raises(ValueError, match="cancel.*cutoff|cancel.*time"):
        build_channel_index(t, o, c.drop(columns="data_time"), day=DAY,
                            channel_no=5, clock=EQUITY_CLOCK)


def test_one_published_add_per_order_identity_is_required():
    o, t, c = tables(book() + [(6, "09:30:00", 10, "B", 400, 10.),
                             (7, "09:30:00", 10, "B", 400, 10.)],
                      [(5, "09:30:00", 10, 2, "B", 600, 10.)])
    with pytest.raises(ValueError, match="duplicate.*order|multiple.*add"):
        build_channel_index(t, o, c, day=DAY, channel_no=5, clock=EQUITY_CLOCK)


def test_native_gap_mapping_rejects_int64_overflow_when_adding_entry_slots():
    maximum = np.iinfo(np.int64).max
    value = ChannelSequenceIndex(DAY, 5, np.array([maximum]), np.array([], dtype=np.int64),
                                 np.array([maximum]), {}, 'source', 'code', clock=CLOCK)
    with pytest.raises(ValueError, match='overflow|range'):
        value.map_sequence(np.array([maximum]))
