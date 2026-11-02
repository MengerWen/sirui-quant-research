import gzip
import json
from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from szse683_report_payload import normalized_factor


def inputs():
    dates=['2026-06-29','2026-06-30','2026-07-01','2026-07-02']
    result=[]
    for segment,begin,end in [('full',0,4),('base',0,2),('increment',2,4)]:
        factor=dict(metadata={'factor_id':'f'},diagnostic=False,distribution={'rows':end-begin},shape=[{'count':end-begin}],
            daily_ic=[[i,i+.1] for i in range(begin,end)],daily_health=[[i] for i in range(begin,end)],
            daily_spread=[[i] for i in range(begin,end)],periods=[{'ic':[[end-begin]],'groups':[[[.1]]]}],
            details={'ols':{'n':end-begin},'scatter':{},'distribution':{'mean':.12345678901234567},'group_diagnostics':[[{'stock_days':end-begin}]]})
        summary=dict(dates=dates[begin:end],periods=[dict(start=dates[begin],end=dates[end-1])])
        result.append((segment,gzip.compress(json.dumps(factor).encode()),summary))
    return result


def test_nested_factor_packet_preserves_segments_and_precision():
    packet=json.loads(gzip.decompress(normalized_factor(inputs())))
    assert packet['segments']['base']['slice']==[0,2]
    assert packet['segments']['increment']['slice']==[2,4]
    assert len(packet['periods'])==3
    assert packet['segments']['base']['details']['distribution']['mean']==.12345678901234567
    assert normalized_factor(inputs())==normalized_factor(inputs())


def test_segment_cannot_change_shared_daily_observations():
    rows=inputs();segment,raw,summary=rows[1];factor=json.loads(gzip.decompress(raw));factor['daily_ic'][0][0]=999
    rows[1]=(segment,gzip.compress(json.dumps(factor).encode()),summary)
    with pytest.raises(ValueError,match='daily series'):normalized_factor(rows)
