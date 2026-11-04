from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_factor_candidates_batch3a_round14 as r
from test_factor_candidates_batch3a import sample,DAY


def test_exact_regression_detects_one_bit_and_signed_zero():
    a=pd.DataFrame(dict(code=['000001','000002'],value=[1.,0.]))
    r.exact_frame(a,a.copy())
    b=a.copy();b.loc[0,'value']=np.nextafter(1.,2.)
    with pytest.raises(ValueError,match='float bits'):r.exact_frame(a,b)
    b=a.copy();b.loc[1,'value']=-0.
    with pytest.raises(ValueError,match='float bits'):r.exact_frame(a,b)


def test_page_modes_preserve_frozen_output_and_breadth_counts(monkeypatch):
    refs={(DAY,'szse'):{'000001':dict(open=10.,limit_down=9.,limit_up=11.)}}
    monkeypatch.setattr(r,'_REFS',refs)
    f=sample()
    a=r.reduce_page((DAY,'szse',0,f,'old'))
    b=r.reduce_page((DAY,'szse',0,f,'numpy'))
    r.exact_rows(a['rows'],b['rows'])
    af,ab=r.daily_frames([a],[DAY]);bf,bb=r.daily_frames([b],[DAY])
    r.exact_frame(af[DAY],bf[DAY]);assert ab==bb


def test_clock_refresh_is_scoped_to_its_date(monkeypatch):
    monkeypatch.setattr(r,'_CLOCK',dict(base_rules={'basis|run':8},by_date={DAY:{'basis|run':0}}))
    assert r.current_rules(DAY)=={'basis|run':0}
    assert r.current_rules('2026-10-21')=={'basis|run':8}


def test_spawn_reducer_receives_only_page_reference_records(monkeypatch):
    refs={(DAY,'szse'):{'000001':dict(open=10.,limit_down=9.,limit_up=11.)}}
    monkeypatch.setattr(r,'_REFS',refs)
    f=sample()
    expected=r.reduce_page((DAY,'szse',0,f,'old'))
    results,timing=r.cached_reduce([(DAY,'szse',0,f)],'numpy',2)
    r.exact_rows(expected['rows'],results[0]['rows'])
    assert timing['workers']==2 and timing['cpu_seconds']>0


def test_suspension_annotations_preserve_raw_regression_rows_and_remove_active_counts(monkeypatch):
    refs={'000001':dict(open=10.,limit_down=9.,limit_up=11.)}
    f=sample()
    before=r.reduce_page((DAY,'szse',0,f,'numpy',refs))
    refs['000001']['is_suspended']=True
    after=r.reduce_page((DAY,'szse',0,f,'numpy',refs))
    r.exact_frame(pd.DataFrame([x[0] for x in before['rows']]),pd.DataFrame([x[0] for x in after['rows']]))
    assert all(np.asarray(v).sum()==0 for v in after['rows'][0][1].values())
