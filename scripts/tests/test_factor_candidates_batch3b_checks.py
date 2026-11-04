import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import verify_factor_candidates_batch3b_checks as checks
from algobench.read_cache import sha256_file


def test_scalar_trade_oracle_uses_exact_ticks_native_identity_and_strict_cutoff():
    frame=pd.DataFrame(dict(code=['510300']*3,channel_no=[1]*3,seq=[1,2,3],
        data_time=['2026-07-03 09:30:01','2026-07-03 09:34:59.999','2026-07-03 09:35:00'],
        price=[2.001,2.002,5.999],qty=[100]*3,side=['B','S','B']))
    value=checks.scalar_flow(pd.concat([frame,frame.iloc[:1]]),'2026-07-03')
    assert value['net_flow']==-.1 and value['positive_amount_ticks']=='400300' and value['unique_rows']==2
    duplicate=frame.iloc[:1].assign(qty=200)
    with pytest.raises(ValueError,match='conflicting'):
        checks.scalar_flow(pd.concat([frame,duplicate]),'2026-07-03')


def test_cross_batch_correlations_use_stock_days_or_dates_as_appropriate(tmp_path,monkeypatch):
    report_dir=tmp_path/'research/factor-candidates/reviews';report_dir.mkdir(parents=True)
    old=tmp_path/'old';old.mkdir()
    old_stock='VAR-OLD-001-01';old_market='VAR-OLD-MARKET-001-01'
    new_stock='VAR-NEW-001-01';new_market='VAR-NEW-MARKET-001-01'
    dates=['2024-01-02']*2+['2024-01-03']*2
    codes=['600000','600001']*2
    frames=[('sse-2024.parquet',pd.DataFrame(dict(date=dates,code=codes,old_stock=[1.,2.,3.,4.]))),
            ('market-2024.parquet',pd.DataFrame(dict(date=['2024-01-02','2024-01-03'],old_market=[10.,20.])))]
    files=[]
    for name,frame in frames:
        path=old/name;frame.to_parquet(path,index=False)
        files.append(dict(path=str(path),sha256=sha256_file(path)))
    manifest=dict(records=[dict(variant_id=old_stock,scope='stock',market_columns=dict(sse='old_stock')),
                           dict(variant_id=old_market,scope='market',shared_market_column='old_market')],files=files)
    path=old/'manifest.json';path.write_text(json.dumps(manifest),encoding='utf-8')
    report=dict(status='verified',accepted=[old_stock,old_market],native_receipts=[dict(name='values-manifest',path=str(path),sha256=sha256_file(path))])
    (report_dir/'2026-11-03-batch2-acceptance.json').write_text(json.dumps(report),encoding='utf-8')
    monkeypatch.setattr(checks.source.common,'REPO',tmp_path)
    monkeypatch.setattr(checks.mp,'get_context',lambda name:None)
    monkeypatch.setattr(checks,'ProcessPoolExecutor',lambda max_workers,mp_context:ThreadPoolExecutor(max_workers=max_workers))
    stock=pd.DataFrame(dict(date=dates,code=codes,**{new_stock:[4.,3.,2.,1.]}))
    market=pd.DataFrame(dict(date=['2024-01-02','2024-01-03'],**{new_market:[20.,10.]}))
    result=checks.correlations(stock,market)
    assert len(result['pairs'])==5 and result['market_shared']
    pair=next(r for r in result['pairs'] if {r['left'],r['right']}=={new_market,old_market})
    assert pair['n']==2 and pair['denominator']=='dates'
    pair=next(r for r in result['pairs'] if {r['left'],r['right']}=={new_stock,old_stock})
    assert pair['n']==4 and pair['denominator']=='stock_days'
    assert all(abs(v-1)<1e-12 for v in result['max_abs_by_new_column'].values())
