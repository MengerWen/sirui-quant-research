import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import download_factor_candidates_batch3b as download


def test_fractional_weights_and_exact_component_identity():
    f = download.weight_frame({'600000.XSHG': .4, '000001.XSHE': .6}, '510300.XSHG', '000300.XSHG', '2023-06-30')
    assert f.weight.tolist() == [.4, .6]
    assert f.code.tolist() == ['600000', '000001']
    assert f.etf.tolist() == ['510300', '510300']
    for value in ({}, {'600000.XSHG': np.nan}, {'600000.XSHG': -1}, {'600000.XSHG': 0}):
        with pytest.raises(ValueError):
            download.weight_frame(value, '510300.XSHG', '000300.XSHG', '2023-06-30')


def test_mapping_requires_actual_current_instrument_fields():
    rows = [dict(order_book_id=c + ('.XSHE' if c.startswith('15') else '.XSHG'), underlying_order_book_id=i)
            for c, i in zip(download.probe.prior.ETF_CODES, download.probe.prior.INDICES)]
    ledger = SimpleNamespace(value=dict(results=[dict(request=dict(api='instruments'), status='sampled', instruments=rows)]))
    assert len(download.checked_mapping(ledger)) == 10
    del rows[0]['underlying_order_book_id']
    with pytest.raises(ValueError, match='incomplete'):
        download.checked_mapping(ledger)


def test_signed_part_resume_and_dispatched_gap_are_distinct(tmp_path):
    parts = download.Downloads(tmp_path, 'synthetic')
    parts.value['attempts'].append(dict(request_key='dispatched'))
    parts.save()
    again = download.Downloads(tmp_path, 'synthetic')
    with pytest.raises(ValueError, match='no signed part'):
        again.existing('dispatched')
    assert again.existing('undispatched') is None


def test_june_probe_is_reused_without_an_api_call(monkeypatch):
    monkeypatch.setattr(download, 'frozen_mapping', lambda: {'510300.XSHG': '000300.XSHG'})
    class Parts:
        def __init__(self):
            self.frames = []
            self.value = dict(stages={})
        def existing(self, key):
            return None
        def store(self, frame, key, parameters, stage, **kw):
            self.frames.append((frame, kw))
        def save(self):
            pass
    ledger = SimpleNamespace(value=dict(results=[dict(request=dict(api='index_weights', index='000300.XSHG', date='2023-06-30'),
        status='sampled', rows=1, valid_weights=1, unique_components=1, payload={'600000.XSHG': 1.})]))
    parts = Parts()
    download.download_weights(None, ledger, dict(month_ends=['2023-06-30']), parts, lambda: None)
    assert len(parts.frames) == 1
    assert parts.frames[0][1] == dict(reused_probe=True)


def test_full_readback_then_sha_protects_signed_part(tmp_path):
    parts = download.Downloads(tmp_path, 'synthetic')
    frame = pd.DataFrame({'code': ['600000'], 'weight': [.0375]})
    signed = parts.store(frame, 'synthetic-key', {'date': '2023-06-30'}, 'weights', reused_probe=True)
    assert download.Downloads(tmp_path, 'synthetic').existing('synthetic-key') == signed
    (tmp_path/signed['path']).write_bytes(b'changed')
    with pytest.raises(ValueError, match='signed downloaded part changed'):
        download.Downloads(tmp_path, 'synthetic').existing('synthetic-key')


def test_etf_and_announcement_payload_budgets_are_checked_separately(tmp_path):
    parts = download.Downloads(tmp_path, 'synthetic')
    parts.value['parts'] = [dict(stage='etf_minutes', bytes=10 << 20),
                            dict(stage='announcements', bytes=400 << 20)]
    parts.check_budget()
    parts.value['parts'][1]['bytes'] = (2 << 30)+1
    with pytest.raises(ValueError, match='announcement'):
        parts.check_budget()


def test_bounded_prefix_request_does_not_claim_full_etf_coverage(tmp_path):
    from test_factor_candidates_batch3b_prefix_sample import minutes
    f = minutes().rename(columns={'timestamp': 'datetime', 'rq_code': 'order_book_id'})
    for field in ('open', 'high', 'low'):
        f[field] = f.close
    f['total_turnover'] = f.close*f.volume
    f = f.drop(columns='date').set_index(['order_book_id', 'datetime'])
    class Requests:
        client = SimpleNamespace(get_price=lambda *a, **kw: f)
        def request(self, method, function, **kw):
            assert method == 'get_price' and kw['estimated_rows'] == 240
            return function()
    parts = download.Downloads(tmp_path, 'synthetic')
    download.download_prefix_minutes(Requests(), parts, lambda: None)
    assert parts.value['stages']['prefix_minutes']['complete']
    assert 'etf_minutes' not in parts.value['stages']
    assert len(parts.value['attempts']) == 1
    assert parts.value['parts'][0]['rows'] == 240
