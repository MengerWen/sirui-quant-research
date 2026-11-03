import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from atlas_market import market_settings, market_metadata, SSE_CONTRACT, evaluation_manifest_sha256
from szse683_atlas_prices import CONTRACT, CLOCKS
from prepare_sse683_atlas_prices import (coverage_sources, labels_for_coverage,
                                        factor_price_coverage, safe_member)


def test_market_binding_preserves_signed_szse_contract():
    assert hashlib.sha256(json.dumps(CONTRACT, sort_keys=True).encode()).hexdigest() == (
        'bf6acdbeff11d6b589f8520c08858e623e9a681da842417a2df762f9b8ee8c74')
    assert market_settings('XSHE')['columns'] == 344
    with pytest.raises(ValueError, match='SHA256'):
        market_settings('XSHG')
    sse = market_settings('XSHG', 'a'*64)
    assert sse['columns'] == 340 and sse['stock_days'] == 1560216 and sse['slots'] == 3072
    assert sse['contract']['schema'] == 'sse683-observational-returns-v1'
    assert {k:v for k,v in SSE_CONTRACT.items() if k != 'schema'} == {
        k:v for k,v in CONTRACT.items() if k != 'schema'}
    sse['contract']['exits']['10m'] = 'changed'
    assert CONTRACT['exits']['10m'] == SSE_CONTRACT['exits']['10m'] == '09:46 VWAP'


def test_evaluation_manifest_binds_sse_collection_scope():
    from algobench.formal_sse_production import production_manifest
    manifest = production_manifest()
    assert evaluation_manifest_sha256('XSHG',dict(scope_sha256=manifest['scope_sha256'],runtime_sha256='runtime')) == manifest['content_sha256']
    assert evaluation_manifest_sha256('XSHE',dict(feature_manifest_sha256='existing')) == 'existing'
    with pytest.raises(ValueError,match='scope'):
        evaluation_manifest_sha256('XSHG',dict(scope_sha256='changed'))


def test_coverage_audit_uses_signed_factor_keys_and_sealed_suspensions():
    from audit_sse683_atlas_prices import signed_codes, suspended_codes
    from algobench.formal_model328_manifest import content_hash
    from prepare_sse683_atlas_prices import sealed_reader
    import io
    codes=['600000','600001']
    assert signed_codes('2024-01-02',reversed(codes),content_hash(codes)).code.tolist()==codes
    with pytest.raises(ValueError,match='股票键'):
        signed_codes('2024-01-02',codes+codes[:1],content_hash(codes))
    frame=pd.DataFrame(dict(code=['600000','600001','600002'],bars=[0,0,240],is_suspended=[True,False,False]))
    assert suspended_codes(frame)=={'600000'}
    class Objects:
        def request(self, method, key):
            assert method=='GET' and key=='/wenjie/data/manifest.json'
            return io.BytesIO(b'{}')
    read=sealed_reader(Objects())
    assert read(Path('/home/wenjie/hdd-store/data/manifest.json'),hashlib.sha256(b'{}').hexdigest())==b'{}'
    with pytest.raises(ValueError,match='SHA'):
        read(Path('/home/wenjie/hdd-store/data/manifest.json'),'0'*64)


def test_sse_metadata_follows_frozen_scope_and_shared_szse_metadata():
    from algobench.formal_sse_calibration import scope_manifest
    from algobench.formal_corrected344_manifest import (
        CURRENT_METHOD_REGISTRY, CURRENT_METHOD_SCOPE, load_corrected344_manifest)
    import evaluate_szse_model328_factors as core
    scope = scope_manifest(method_version=3)
    rows = market_metadata('XSHG')
    assert [r['factor_id'] for r in rows] == scope['columns']
    assert len(rows) == 340 and sum(r['source'] == 'depth' for r in rows) == 20
    registrations = {r['column']: r for r in scope['registrations']}
    for row in rows:
        assert row['domain'] in ([0., 1.], [-1., 1.])
        assert row['scope_sha256'] == scope['content_sha256']
        if row['factor_id'] in registrations:
            expected = registrations[row['factor_id']]
            assert row['category'] == expected['category']
            assert row['definition_sha256'] == expected['definition_sha256']
    assert market_metadata('XSHE') == core.metadata(load_corrected344_manifest(CURRENT_METHOD_SCOPE),
        registry_path=CURRENT_METHOD_REGISTRY, expected_count=344)


def test_sealed_coverage_selects_market_and_validates_origin(tmp_path):
    day = '2026-06-30'
    frame = pd.DataFrame([
        dict(date=day, rq_code='600000.XSHG', run_id='new', path='stocks/XSHG/000/day.parquet', status='returned'),
        dict(date=day, rq_code='600001.XSHG', run_id='new', path=None, status='missing'),
        dict(date=day, rq_code='000001.XSHE', run_id='old', path='stocks/day.parquet', status='prior')])
    selected, sources = coverage_sources(frame, day, {'new': tmp_path},
        {'new': {'stocks/XSHG/000/day.parquet': {'sha256': 'a'*64}}})
    assert selected.rq_code.tolist() == ['600000.XSHG', '600001.XSHG']
    assert len(sources) == 1 and sources[0]['sha256'] == 'a'*64
    with pytest.raises(ValueError, match='未封存'):
        coverage_sources(frame, day, {}, {})
    with pytest.raises(ValueError, match='越界'):
        safe_member(tmp_path, '../outside.parquet')


def test_minute_absence_and_invalid_marks_remain_separate():
    day = '2026-06-30'
    coverage = pd.DataFrame([dict(rq_code='600000.XSHG', status='returned'),
                             dict(rq_code='600001.XSHG', status='missing')])
    bars = pd.DataFrame([dict(rq_code='600000.XSHG', date=day,
        timestamp=pd.Timestamp(f'{day} {clock}'), open=10., high=12., low=9., close=11.,
        volume=0. if clock == '09:46' else 100., total_turnover=1000.) for clock in CLOCKS])
    labels = labels_for_coverage(coverage, bars, day)
    keys = pd.DataFrame(dict(date=[day]*3, code=['600000', '600001', '600002']))
    result = factor_price_coverage(keys, labels, {'600001'})
    assert result['missing_minutes_suspended'] == ['600001']
    assert result['missing_minutes_other'] == ['600002']
    assert result['invalid_marks_with_minutes'] == {'10m': 1, 'lunch': 0, 'close': 0}
    assert np.isnan(labels.loc[0, 'ret_10m'])
    assert labels.loc[0, 'ret_close'] == pytest.approx(.1)
    assert labels.loc[1, ['ret_10m', 'ret_lunch', 'ret_close']].isna().all()
    with pytest.raises(ValueError, match='实际股票集合'):
        labels_for_coverage(coverage, bars.iloc[:0], day)


def test_matrix_day_uses_market_slots_and_exchange(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import evaluate_szse683_atlas as atlas
    day = '2026-06-30'
    receipt = dict(run_identity_sha256='identity', status='accepted', date=day,
        columns=['factor'], business_correctness_passed=True, resource_passed=True,
        artifacts=[dict(role='panel', sha256='panel')])
    class Publisher:
        def read_json(self, path, with_sha256=False):
            return receipt, 'receipt'
    class Store:
        root = tmp_path
        hot_root = tmp_path/'hot'
        identity_hash = 'identity'
        identity = dict(stock_keys_sha256={day: 'keys'})
        publisher = Publisher()
        def _base(self, day, stage):
            return Path('bank')
        def read_json(self, path):
            return dict(receipt_sha256='receipt', run_identity_sha256='identity')
    panel = pd.DataFrame(dict(date=[day, day], code=['600000', '600001'], factor=[1., 2.]))
    monkeypatch.setattr(atlas, 'source_panel_frame', lambda *args: panel)
    def validate(frame, columns, *, exchange, **kwargs):
        assert exchange == 'XSHG'
        return frame
    monkeypatch.setattr(atlas, 'validate_factor_panel', validate)
    np.save(tmp_path/'matrix.npy', np.full((6, 1), np.nan))
    (tmp_path/'matrix-days').mkdir()
    (tmp_path/'keys').mkdir()
    monkeypatch.setattr(atlas, 'STATE', dict(dates=['2026-06-29', day], slots=3,
        exchange='XSHG', scratch=tmp_path,
        collection=SimpleNamespace(columns=['factor'], store_for=lambda _: Store())))
    assert atlas.matrix_day(1)['rows'] == 2
    result = np.load(tmp_path/'matrix.npy')[:, 0]
    np.testing.assert_equal(result, [np.nan, np.nan, np.nan, 1., 2., np.nan])
    atlas.STATE['collection'].campaign_days={day:dict(receipt_sha256='changed',panel_sha256='panel',stock_days=2)}
    with pytest.raises(ValueError,match='联合凭证'):atlas.matrix_day(1)
