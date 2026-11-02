from pathlib import Path
from types import SimpleNamespace
import json
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_factor_candidates_round7 as checks


def signed(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(value=value, sha256=checks.canonical_hash(value))))


def test_minute_receipt_and_payload_both_require_content_identity(tmp_path):
    day, code = '2026-07-06', '300059'
    clock = [*pd.date_range(day+' 09:31', periods=120, freq='min'),
             *pd.date_range(day+' 13:01', periods=120, freq='min')]
    path = tmp_path/'source.parquet'
    pd.DataFrame(dict(rq_code=code+'.XSHE', timestamp=clock,
                      volume=1, total_turnover=10, close=10.)).to_parquet(path)
    receipt = tmp_path/'checks/XSHE'/day/'summary.json'
    value = dict(passed=True, date=day, market='XSHE',
                 parts=[dict(path=str(path), sha256=checks._sha256_file(path))])
    signed(receipt, value)
    sample = checks.minute_sample(tmp_path, day, code, 'XSHE', {})
    assert sample['volume'] == 240 and sample['turnover'] == 2400
    frame = pd.read_parquet(path)
    frame.loc[0, 'volume'] = 2
    frame.to_parquet(path)
    with pytest.raises(ValueError, match='payload content'):
        checks.minute_sample(tmp_path, day, code, 'XSHE', {})
    value['passed'] = False
    with pytest.raises(ValueError, match='signature'):
        receipt.write_text(json.dumps(dict(value=value, sha256='unchanged')))
        checks.verify_signature(receipt)


def test_daily_check_filters_one_stock_day_from_signed_existing_input(tmp_path):
    folder = tmp_path/'inputs'
    folder.mkdir()
    rows = [dict(date=d, code=c, volume=100, total_turnover=1000., close=10.)
            for d in checks.DAYS for c in checks.STOCKS]
    path = folder/'2026-07.parquet'
    pd.DataFrame(rows).to_parquet(path)
    (folder/'manifest.json').write_text(json.dumps(dict(complete=True, provider='DorisL1',
        files=[dict(month='2026-07', path=str(path), sha256=checks._sha256_file(path))])))
    result = checks.daily(SimpleNamespace(root=tmp_path))
    assert len(result['rows']) == 24
    assert result['database_queries'] == 0
    assert all(row['volume'] == 100 for row in result['rows'])


def test_occupied_rqdata_connection_never_initializes_another_client(monkeypatch):
    monkeypatch.setattr(checks, 'active_rqdata_peers', lambda: [dict(pid=101, established_tcp=1)])
    monkeypatch.setattr(checks, 'load_paced_client', lambda _: pytest.fail('second RQData connection'))
    result = checks.shares(SimpleNamespace())
    assert result['status'] == 'deferred'
    assert result['opened_connection'] is False and result['requests'] == 0


def test_minute_sample_rejects_missing_bars_even_with_valid_signature(tmp_path):
    day = '2026-07-06'
    path = tmp_path/'source.parquet'
    pd.DataFrame(dict(rq_code=['300059.XSHE'], timestamp=[pd.Timestamp(day+' 15:00')],
                      volume=[1], total_turnover=[10], close=[10.])).to_parquet(path)
    signed(tmp_path/'checks/XSHE'/day/'summary.json',
           dict(passed=True, date=day, market='XSHE',
                parts=[dict(path=str(path), sha256=checks._sha256_file(path))]))
    with pytest.raises(ValueError, match='240-bar'):
        checks.minute_sample(tmp_path, day, '300059', 'XSHE', {})
