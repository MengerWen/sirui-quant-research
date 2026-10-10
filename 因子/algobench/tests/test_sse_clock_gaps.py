import numpy as np
import pandas as pd
import pytest
from algobench.sse_clock_gaps import compact_observations,reference_clocks,cumulative_reference,diagnose_gaps

DAY='2026-06-30'


def points(times,seq,channel=1,code='600000'):
    return pd.DataFrame(dict(data_time=pd.Timestamp(DAY+' 09:30:00')+pd.to_timedelta(times,unit='s'),
                             seq=seq,channel_no=channel,code=code))


def test_timestamp_extrema_remain_causal_and_recompact_without_losing_batch_minima():
    f=points([0,0,1,300],[10,20,30,999])
    p=compact_observations(f,DAY)
    assert p.seq.tolist()==[20,30] and p.seq_min.tolist()==[10,30]
    pd.testing.assert_frame_equal(p,compact_observations(p,DAY))


def test_r100_changes_only_within_second_shape():
    r=points([0,.1,1,2,299.9],[100,190,200,300,30090],code='000001')
    c=reference_clocks(r,DAY)
    np.testing.assert_array_equal(c['R100'][::10],c['R1s'])
    assert cumulative_reference(.1,c)==pytest.approx(90.)
    assert cumulative_reference(.1,c,'R1s')==pytest.approx(10.)
    assert np.all(np.diff(c['R100'])>=0)


def test_r100_zero_shape_second_uses_uniform_unchanged_total():
    r=points([0,1,2,3,299.9],[100,200,200,300,29990],code='000001')
    c=reference_clocks(r,DAY)
    assert 1 in c['zero_shape_seconds']
    np.testing.assert_allclose(np.diff(c['R100'][10:21]),np.repeat((c['R1s'][2]-c['R1s'][1])/10,10))


def test_gap_endpoints_use_previous_batch_max_and_next_batch_min():
    target=points([0,0,.1,.1,1.8,1.8,299.9],[10,20,30,40,50,60,4000])
    r=points([0,299.9],[100,30090],code='000001')
    d=diagnose_gaps(target,r,day=DAY)
    gap=d['channels']['1']['gaps'][0]
    assert gap['sequence_before_max']==40 and gap['sequence_after_min']==50 and gap['sequence_jump']==10
    assert gap['seconds']==pytest.approx(1.7) and gap['R100']==pytest.approx(170.)


def test_reference_outside_causal_window_fails():
    c=reference_clocks(points([0,299.9],[100,30090],code='000001'),DAY)
    for time in (-.1,300.1,np.nan):
        with pytest.raises(ValueError,match='outside'):cumulative_reference(time,c)
