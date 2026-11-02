import gzip
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from szse683_report_payload import normalized_factor
from package_szse683_atlas import price_baseline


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


def test_price_delta_reuses_only_hash_bound_labels(tmp_path):
    path=tmp_path/'baseline.tar.gz'
    rows=[dict(path='labels.json',sha256='0'*64),dict(path='identity.json',sha256='1'*64),
        dict(path='labels/2026-07-24.parquet',sha256='2'*64)]
    raw=json.dumps(dict(schema='atlas-price-transfer-v1',files=rows)).encode()
    with tarfile.open(path,'w:gz') as archive:
        member=tarfile.TarInfo('ATLAS_TRANSFER.json');member.size=len(raw);archive.addfile(member,io.BytesIO(raw))
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    assert price_baseline(path,digest)=={'labels/2026-07-24.parquet':'2'*64}
    with pytest.raises(ValueError,match='SHA'):price_baseline(path,'0'*64)


@pytest.mark.parametrize('name',['labels/../outside.parquet','/labels/day.parquet','labels/day\\outside.parquet'])
def test_price_delta_rejects_unsafe_baseline_paths(tmp_path,name):
    path=tmp_path/'baseline.tar.gz'
    raw=json.dumps(dict(schema='atlas-price-transfer-v1',files=[dict(path=name,sha256='1'*64)])).encode()
    with tarfile.open(path,'w:gz') as archive:
        member=tarfile.TarInfo('ATLAS_TRANSFER.json');member.size=len(raw);archive.addfile(member,io.BytesIO(raw))
    with pytest.raises(ValueError,match='unsafe'):price_baseline(path,hashlib.sha256(path.read_bytes()).hexdigest())
