import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from verify_sse_crossday_polish import choose_sample
from verify_sse_crossday_polish import merge_phases


def test_crossday_sample_keeps_activity_extremes_and_diagnostic_stocks():
    counts={f'{i:06d}':i for i in range(1,120)}
    counts.update({'000725':800,'301063':400,'300750':700})
    sample=choose_sample(counts,size=12)
    assert {'000001','000725','301063','300750'}<=set(sample)
    assert sample==choose_sample(dict(reversed(list(counts.items()))),size=12)
    assert len(sample)==len(set(sample))


def test_phase_resume_requires_all_six_vectors_and_same_inputs():
    import pytest
    rows=[]
    for phase,keys in [('public',['px_S','px_H','act_S','act_H']),('clock',['px_Q']),('native',['native'])]:
        row=dict(code='000001',phase=phase,status='completed',vectors={k:[1.,2.] for k in keys},
            timings={},wall_seconds=2.,cpu_seconds=2.)
        if phase!='native':row['comparison']={'events':{'hash':'same'}}
        rows.append(row)
    result=merge_phases('000001',rows)
    assert len(result['vectors'])==6
    assert result['cpu_seconds']==6.
    assert merge_phases('000001',rows[:2])['status']=='error'
    rows[1]['comparison']={'events':{'hash':'changed'}}
    with pytest.raises(ValueError,match='input identity'):
        merge_phases('000001',rows)
