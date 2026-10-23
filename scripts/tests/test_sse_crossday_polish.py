import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from verify_sse_crossday_polish import choose_sample


def test_crossday_sample_keeps_activity_extremes_and_diagnostic_stocks():
    counts={f'{i:06d}':i for i in range(1,120)}
    counts.update({'000725':800,'301063':400,'300750':700})
    sample=choose_sample(counts,size=12)
    assert {'000001','000725','301063','300750'}<=set(sample)
    assert sample==choose_sample(dict(reversed(list(counts.items()))),size=12)
    assert len(sample)==len(set(sample))
