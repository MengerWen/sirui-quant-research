import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import audit_sse_automatic_cancels as audit
from audit_sse_automatic_cancels import audit_stock


DAY = '2024-01-02'


def frames(orders=(), trades=(), cancels=()):
    result = []
    for rows, fields in ((orders, ['seq', 'order_id', 'qty', 'data_time']),
                         (trades, ['seq', 'bid_id', 'ask_id', 'qty', 'data_time']),
                         (cancels, ['seq', 'order_id', 'qty', 'data_time'])):
        frame = pd.DataFrame(rows, columns=fields)
        frame['channel_no'] = 1
        frame['code'] = '600000'
        frame['data_time'] = pd.to_datetime(DAY + ' ' + frame.data_time.astype(str))
        for field in ('seq', 'order_id', 'bid_id', 'ask_id', 'qty'):
            if field in frame:
                frame[field] = frame[field].astype('int64')
        result.append(frame)
    return result


def test_pure_cancel_identity_and_trade_references_are_distinct():
    value = audit_stock(*frames(trades=[(1, 10, 20, 100, '09:30:00')],
        cancels=[(2, 30, 200, '09:30:01'), (3, 10, 50, '09:30:02')]), DAY)
    assert value['cancel_only_orders'] == 1
    assert value['cancel_without_prior_a_messages'] == 2
    assert value['same_timestamp_prior_trade_without_prior_a'] == 0


def test_same_stamp_requires_prior_trade_and_does_not_prove_remainder_quantity():
    value = audit_stock(*frames(trades=[(2, 10, 20, 100, '09:30:00')],
        cancels=[(1, 20, 50, '09:30:00'), (3, 10, 50, '09:30:00')]), DAY)
    assert value['same_timestamp_prior_trade_without_prior_a'] == 1
    assert value['candidate_native_sequence_adjacent'] == 1
    assert value['candidate_remainder_equality_unknown'] == 1
    assert value['candidate_original_quantity_known'] == 0


def test_later_a_cannot_supply_prior_context():
    value = audit_stock(*frames(orders=[(4, 10, 50, '09:30:01')],
        trades=[(1, 10, 20, 100, '09:30:00')],
        cancels=[(2, 10, 50, '09:30:00')]), DAY)
    assert value['cancel_without_any_a_messages'] == 0
    assert value['cancel_without_prior_a_messages'] == 1
    assert value['same_timestamp_prior_trade_without_prior_a'] == 1


def test_existing_published_remainder_supplies_a_context():
    value = audit_stock(*frames(orders=[(2, 10, 50, '09:30:00')],
        trades=[(1, 10, 20, 100, '09:30:00')],
        cancels=[(3, 10, 50, '09:30:00')]), DAY)
    assert value['cancel_without_prior_a_messages'] == 0
    assert value['same_timestamp_prior_trade_without_prior_a'] == 0


def test_intervening_stock_event_is_reported():
    value = audit_stock(*frames(orders=[(2, 30, 100, '09:30:00')],
        trades=[(1, 10, 20, 100, '09:30:00')],
        cancels=[(3, 10, 50, '09:30:00')]), DAY)
    assert value['same_timestamp_prior_trade_without_prior_a'] == 1
    assert value['candidate_immediate_previous_stock_event_is_trade'] == 0


def test_exclusive_cutoff_and_identity_contract():
    with pytest.raises(ValueError, match='exclusive cutoff'):
        audit_stock(*frames(cancels=[(1, 10, 100, '09:35:00')]), DAY)
    triple = frames(orders=[(1, 10, 100, '09:30:00')], cancels=[(2, 10, 100, '09:31:00')])
    triple[2]['channel_no'] = 2
    with pytest.raises(ValueError, match='one security'):
        audit_stock(*triple, DAY)


def test_registered_object_read_is_verified_in_memory(monkeypatch, tmp_path):
    import hashlib
    from types import SimpleNamespace
    payload = pd.DataFrame({'order_id': [10]}).to_parquet(index=False)
    expected = dict(bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(audit.subprocess, 'run', lambda *a, **kw: SimpleNamespace(stdout=payload))
    frame, receipt = audit.registered_first_stage(Path('/home/wenjie/hdd-store/outputs/example.parquet'),
                                                  expected, tmp_path / 'missing')
    assert frame.order_id.tolist() == [10]
    assert receipt['method'] == 'verified_object_memory'
    expected['sha256'] = '0' * 64
    with pytest.raises(ValueError, match='bytes differ'):
        audit.registered_first_stage(Path('/home/wenjie/hdd-store/outputs/example.parquet'),
                                     expected, tmp_path / 'missing')
