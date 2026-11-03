"""空槽分摊守恒，并明确区分有任务排队和无模型准入。"""
from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from analyze_szse344_queue_idle import analyze


def test_empty_input_stage_accounts_for_all_slots():
    result=analyze([],0.,10.)
    assert result['idle_model_slot_seconds']==160
    assert result['idle_allocation']==[dict(phase='input_fill',slot_seconds=160.,percent=100.)]


def test_active_slots_and_queue_deficit_are_not_double_counted():
    def event(t,phase,state,**extra):return dict(t=t,phase=phase,state=state,tid=1,**extra)
    events=[event(0,'queue','cohort_start',id='a'),event(0,'queue','model_initialized',id='a',path=0),
            event(0,'queue','advance_queued',id='a',path=0),event(1,'advance','start'),
            event(3,'advance','end',wall=2.,cpu=2.),event(3,'queue','advance_completed',id='a',path=0)]
    result=analyze(events,0.,4.,slots=2)
    assert result['occupied_model_slot_seconds']==2
    assert result['idle_model_slot_seconds']==pytest.approx(6)
    rows={row['phase']:row for row in result['idle_allocation']}
    assert rows['dispatch_or_slot_budget']['slot_seconds']==1
    assert sum(row['percent'] for row in rows.values())==pytest.approx(100.)
