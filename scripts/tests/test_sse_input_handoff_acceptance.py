import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify_sse_input_handoff as h


def raw_input(residual=True):
    day = '2026-06-30'
    def rows(kind, records):
        columns = ['seq','channel_no','code','qty','data_time','received_time','side']
        columns += ['bid_id','ask_id','price'] if kind == 'trade' else ['order_id']
        if kind == 'order':
            columns += ['price','ord_type']
        values = []
        for record in records:
            value = dict(channel_no=5, code='600000', **record)
            value['data_time'] = pd.Timestamp(day+' '+value.pop('time'))
            value['received_time'] = value['data_time']
            values.append(value)
        return pd.DataFrame(values, columns=columns)
    orders = [dict(seq=1,time='09:29:58',order_id=1,side='B',qty=500,price=9.99,ord_type='L'),
              dict(seq=2,time='09:29:58',order_id=2,side='S',qty=600,price=10.,ord_type='L'),
              dict(seq=3,time='09:29:58',order_id=3,side='S',qty=2000,price=10.01,ord_type='L')]
    if residual:
        orders += [dict(seq=6,time='09:30:00',order_id=10,side='B',qty=400,price=10.,ord_type='L')]
    trades = [dict(seq=5,time='09:30:00',bid_id=10,ask_id=2,side='B',qty=600,price=10.)]
    cancels = [dict(seq=7,time='09:30:02',order_id=10,side='B',qty=100)] if residual else []
    return rows('order',orders), rows('trade',trades), rows('cancel',cancels)


def built_input(raw):
    clock = h.a.build_channel_index(raw[1], raw[0], raw[2], day='2026-06-30',channel_no=5,clock=h.a.EQUITY_CLOCK)
    events = h.a.build_event_stream(*raw)
    replay = h.a.reconstruct_eligible(events, window_spec=h.SPEC)
    value, diagnostics = h.a.build_public_input(events,window_spec=h.SPEC,channel_index=clock,reconstruction=replay)
    return value, replay, clock


def test_selection_preserves_boards_extremes_known_cases_and_input_order():
    counts = pd.Series({**{f'600{i:03d}':i for i in range(60)},
                        **{f'688{i:03d}':i for i in range(60)}, '600421':100})
    selected, independent = h.select_codes(counts, 8)
    assert {'600000','600059','688000','688059','600421'} <= set(selected)
    assert h.select_codes(counts.iloc[::-1], 8) == (selected, independent)
    assert len(independent) == 8


@pytest.mark.parametrize('residual',[False,True])
def test_independent_reference_checks_logical_birth_residual_and_lifecycle(monkeypatch,residual):
    monkeypatch.setattr(h,'DAY','2026-06-30')
    raw = raw_input(residual)
    value, _, clock = built_input(raw)
    result = h.independent_check(raw,value,clock)
    assert result['differences'] == 0
    assert result['compared']['logical_birth_prestate'] == len(h.BOOK_FIELDS)
    assert result['compared']['lifecycle'] == 4
    if residual:
        assert result['compared']['merged_residual_poststate'] == 2*len(h.BOOK_FIELDS)
    selected = value.event_prestate.event_leg.eq('order')
    value.event_prestate.loc[selected,'best_bid_qty_pre'] = 9999
    with pytest.raises(ValueError,match='independent public input differs'):
        h.independent_check(raw,value,clock)


def test_rule_diagnostic_keeps_uncertain_type_and_recognizes_actual_execution(monkeypatch):
    monkeypatch.setattr(h,'DAY','2026-06-30')
    value, replay, _ = built_input(raw_input(False))
    result = h.rule_information(replay,value)
    assert result['counts']['checked'] == 1
    assert result['counts']['actual_marketability_TRUE'] == 1
    assert result['counts']['original_limit_type_UNKNOWN'] == 1
    assert result['promotion_to_original_attributes'] is False
    assert result['context_limitations']['daily_price_band_unavailable'] == 1


def test_worker_constructs_inputs_and_independent_receipt_without_factor_scoring(monkeypatch):
    from algobench.formal_engine import FormalFactorEngine
    def forbidden(*args,**kwargs):
        raise AssertionError('本轮不得执行正式因子评分')
    monkeypatch.setattr(FormalFactorEngine,'run_stock_day',forbidden)
    monkeypatch.setattr(h,'DAY','2026-06-30')
    raw = raw_input(True)
    _, _, clock = built_input(raw)
    monkeypatch.setattr(h,'TABLES',dict(zip(('order','trade','cancel'),raw)))
    monkeypatch.setattr(h,'GROUPS',{name:frame.groupby('code').indices for name,frame in h.TABLES.items()})
    monkeypatch.setattr(h,'CLOCKS',{5:clock})
    monkeypatch.setattr(h,'PHASES',{'600000':h.a.PhaseStatus(present=True)})
    monkeypatch.setattr(h,'INDEPENDENT',{'600000'})
    result = h.stock_worker('600000')
    assert result['status'] == 'passed', result
    assert result['independent']['status'] == 'passed'
    assert result['input_handoff']['parameter_validation'] == 'not_performed'


def test_completed_day_reuse_requires_receipt_hash_and_exact_execution(tmp_path):
    path = tmp_path/'day.json'
    execution = {'revision':'exact','source_hashes':{'input':'source'}}
    value = dict(execution=execution,status_counts={'passed':2})
    h.save(path,value)
    h.save(path.with_suffix('.identity.json'),dict(sha256=h.a.sha(path)))
    assert h.accepted_day(path,execution) == value
    with pytest.raises(ValueError,match='identity differs'):
        h.accepted_day(path,{'revision':'other'})
    path.write_text('{}')
    with pytest.raises(ValueError,match='content differs'):
        h.accepted_day(path,execution)
