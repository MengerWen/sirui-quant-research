import sys
from pathlib import Path
from datetime import datetime

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from run_factor_candidates_batch3b_guard import adjusted_quiet_window,window


def test_clock_union_keeps_both_clocks_protected_and_restores_standard_window():
    original=window.QUIET_WINDOW
    with adjusted_quiet_window(90):
        assert window.calendar_expression('freeze')=='Mon..Fri 08:50:00 Asia/Shanghai'
        assert window.calendar_expression('thaw')=='Mon..Fri 09:36:30 Asia/Shanghai'
        for minute,second in [(33,41),(35,0),(36,29)]:
            now=datetime(2026,11,4,9,minute,second,tzinfo=window.BEIJING)
            assert window.seconds_until_allowed(now)>0
        assert window.seconds_until_allowed(datetime(2026,11,4,9,36,30,tzinfo=window.BEIJING))==0
    assert window.QUIET_WINDOW==original


def test_guard_clock_lead_requires_a_bounded_finite_upper_bound():
    for value in (-1,301,float('nan')):
        with pytest.raises(ValueError):
            with adjusted_quiet_window(value):pass
