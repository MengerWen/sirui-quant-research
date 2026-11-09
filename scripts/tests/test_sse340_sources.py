import json
from pathlib import Path
import sys
import subprocess

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sse340_sources as source
from algobench.ml.szse344_contract import load_contract, V2_CONFIG
from algobench.ml.szse344_quotes import summarize_stock_quotes, normalize_quotes


def reference(codes=('600000', '688001')):
    return pd.DataFrame(dict(code=list(codes), date='2024-01-08', listed_date='2020-01-01',
        de_listed_date='', name='证券', limit_up=[11., 12.], limit_down=[9., 8.],
        is_suspended=False, volume=100.))


def test_sse_reference_uses_actual_main_and_star_limits_and_source_halts():
    frame = reference()
    frame.loc[0, ['is_suspended', 'volume']] = [True, 0.]
    result, gaps = source.reference_frame('2024-01-08', frame, frame.code.tolist(),
        pd.bdate_range('2019-01-01', '2024-01-08').strftime('%Y-%m-%d').tolist())
    assert not gaps
    assert result.limit_up.tolist() == [11., 12.]
    assert result.limit_down.tolist() == [9., 8.]
    assert result.halted.tolist() == [True, False]


def test_first_five_sessions_allow_absent_limits_and_require_known_listing_state():
    frame = reference(); frame.loc[1, 'listed_date'] = '2024-01-02'
    frame.loc[1, ['limit_up', 'limit_down']] = np.nan
    calendar = ['2024-01-02', '2024-01-03', '2024-01-04', '2024-01-05', '2024-01-08']
    result, gaps = source.reference_frame('2024-01-08', frame, frame.code.tolist(), calendar)
    assert not gaps and result.new_listing.iloc[1]
    frame.loc[1, 'listed_date'] = '2023-12-29'
    result, gaps = source.reference_frame('2024-01-08', frame, frame.code.tolist(), ['2023-12-29', *calendar])
    assert result is None and gaps[0]['missing_limits']


def test_reference_gap_does_not_inherit_szse_missing_reference_exceptions():
    frame = reference()
    result, gaps = source.reference_frame('2024-01-08', frame, ['600000', '688001', '600001'],
        ['2020-01-01', '2024-01-08'])
    assert result is None and gaps[0]['code'] == '600001' and gaps[0]['missing_row']
    frame.loc[0, 'is_suspended'] = True
    assert source.reference_frame('2024-01-08', frame, frame.code.tolist(), ['2020-01-01', '2024-01-08'])[1]


def test_signed_zero_limits_cover_unlimited_delisting_session():
    frame = reference()
    frame.loc[0, ['limit_up', 'limit_down']] = 0.
    result, gaps = source.reference_frame('2024-01-08', frame, frame.code.tolist(), ['2020-01-01', '2024-01-08'])
    assert not gaps and result.loc[0, 'limit_up'] == 0.
    frame.loc[0, 'limit_down'] = 9.
    assert source.reference_frame('2024-01-08', frame, frame.code.tolist(), ['2020-01-01', '2024-01-08'])[1]


def test_szse_signed_source_contract_is_byte_identical():
    assert load_contract(V2_CONFIG).contract_hash() == '2d813985066d575f231032f8d25379eafcea45b88a2e9962ea668b16c4b21527'


def test_szse_signed_label_accumulator_and_result_manifests_keep_original_bytes():
    root = Path(__file__).resolve().parents[2]
    paths = [
        'reports/2026-11/2026-11-04-model-szse344-labels-v2b-v3-evidence/v3-collection.json',
        'reports/2026-11/2026-11-05-model-szse344-b6-stage1.md',
        'reports/2026-11/2026-11-06-model-szse344-b6-w5-resume2-evidence.json',
        'reports/2026-11/2026-11-07-model-szse344-selection-test.md',
        'reports/2026-11/2026-11-07-model-szse344-selection-test-evidence.json',
        'reports/2026-11/2026-11-08-model-szse344-absolute-returns.md',
        'reports/2026-11/2026-11-08-model-szse344-absolute-returns-evidence.json',
        'reports/2026-11/2026-11-08-model-szse344-absolute-returns-models.md',
    ]
    for path in paths:
        # The separate D23 registration signed new human reports. The
        # original D20 numerical receipt remains the reference.
        revision = '31ce1672cbed55ba89175ea5a565c4a6b0eb8c96' if (
            'absolute-returns' in path and path.endswith('.md')) else 'd20cb2d9'
        original = subprocess.check_output(['git', 'rev-parse', revision+':'+path], cwd=root)
        current = subprocess.check_output(['git', 'hash-object', '--path='+path, path], cwd=root)
        assert current == original, path


def test_sse_and_szse_share_quote_math_and_duplicate_and_0925_contract():
    def quotes(code):
        return pd.DataFrame(dict(code=[code]*3,
            source_event_time=['2024-01-08 09:25:00', '2024-01-08 09:35:30', '2024-01-08 09:35:30'],
            bid_price_1=[10., 11., 11.], ask_price_1=[10.02, 11.02, 11.02],
            bid_qty_1=200., ask_qty_1=200., last_price=10.))
    results = []
    for code in ['000001', '688001']:
        frame = quotes(code)
        result = summarize_stock_quotes(frame, {'limit_up':12., 'limit_down':8.}, day='2024-01-08', code=code)
        assert result.loc[result.window.eq('entry'), 'lookback_seconds'].iloc[0] == 600.
        assert result.loc[result.window.eq('entry'), 'bid_mean'].iloc[0] == 10.5
        results.append(result.drop(columns='code').to_json())
        frame.loc[2, 'bid_price_1'] = 9.
        with pytest.raises(source.ContractError, match='冲突'):
            normalize_quotes(frame, day='2024-01-08', codes=[code])
    assert results[0] == results[1]
