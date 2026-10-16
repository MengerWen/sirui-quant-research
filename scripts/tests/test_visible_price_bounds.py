from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_visible_price_bounds import qualify_reference


def test_reference_keeps_unknown_and_unlimited_states_separate():
    calendar = pd.bdate_range('2026-06-01', '2026-06-30').strftime('%Y-%m-%d').tolist()
    frame = pd.DataFrame([
        dict(code='000001', board_type='MainBoard', special_type='Normal', listed_date='1991-04-03',
             prev_close='10.01', limit_down='9.01', limit_up='11.01'),
        dict(code='000002', board_type='MainBoard', special_type='ST', listed_date='1991-04-03',
             prev_close='10.', limit_down='9.5', limit_up='10.5'),
        dict(code='300001', board_type='ChiNext', special_type='ST', listed_date='2009-10-30',
             prev_close='10.', limit_down='8.', limit_up='12.'),
        dict(code='301999', board_type='ChiNext', special_type='Normal', listed_date='2026-06-29',
             prev_close='10.', limit_down=None, limit_up=None),
        dict(code='000003', board_type='MainBoard', special_type='Normal', listed_date='1991-04-03',
             prev_close='10.', limit_down=None, limit_up=None),
    ])
    result, exceptions = qualify_reference(frame, calendar)
    assert exceptions == []
    assert result.band_status.tolist() == ['known','known','known','no_daily_band','unknown']
    assert result.set_index('code').loc['301999', 'listing_session'] == 2


def test_ratio_exception_is_reported_without_replacing_reference_prices():
    frame = pd.DataFrame([dict(code='000001', board_type='MainBoard', special_type='Normal',
        listed_date='1991-04-03', prev_close=10., limit_down=8.99, limit_up=11.)])
    result, exceptions = qualify_reference(frame, ['2026-06-30'])
    assert result.limit_down.iloc[0] == 8.99
    assert exceptions[0]['actual_down_tick'] == 899
    assert exceptions[0]['expected_down_tick'] == 900
