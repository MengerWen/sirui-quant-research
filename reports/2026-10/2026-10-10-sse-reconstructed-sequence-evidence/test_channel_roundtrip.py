from pathlib import Path
import importlib.util
import json
import sys
import pandas as pd

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
sys.path.insert(0,str(Path(__file__).parent))
from algobench.sse_channel_sequence import ChannelSequenceIndex
from channel_roundtrip import prepare,split_stocks,roundtrip_from_environment
from collect_inputs import sha,write

def test_channel_publication_and_source_decomposition(tmp_path,monkeypatch):
    day='2026-06-30';raw=tmp_path/'raw';raw.mkdir();out=tmp_path/'pub'
    def row(seq,code,**more):return dict(seq=seq,code=code,channel_no=2011,data_time=pd.Timestamp(day+' 09:30:00'),received_time=pd.Timestamp(day+' 09:30:00'),**more)
    order=pd.DataFrame([row(1,'000001',order_id=11,qty=10,price=10.,side='S',ord_type='L'),
        row(2,'000002',order_id=21,qty=10,price=10.,side='S',ord_type='L'),
        row(3,'000001',order_id=12,qty=10,price=10.,side='B',ord_type='L'),
        row(5,'000002',order_id=22,qty=20,price=10.,side='B',ord_type='L'),
        row(7,'000001',order_id=13,qty=10,price=9.99,side='B',ord_type='L')])
    retransmission=order.iloc[[0]].copy()
    retransmission['received_time']+=pd.Timedelta(milliseconds=1)
    order=pd.concat([order,retransmission],ignore_index=True)
    trade=pd.DataFrame([row(4,'000001',bid_id=12,ask_id=11,qty=10,price=10.,side='B'),row(6,'000002',bid_id=22,ask_id=21,qty=10,price=10.,side='B')])
    cancel=pd.DataFrame(columns=['seq','code','channel_no','data_time','received_time','order_id','qty','side'])
    for table,f in [('order',order),('trade',trade),('cancel',cancel)]:
        path=raw/(table+'.parquet');f.to_parquet(path,index=False)
        write(raw/(table+'-complete.json'),dict(files=[dict(path=str(path),sha256=sha(path))]))
    write(raw/'receipt.json',dict(date=day))
    prepare(raw,out,day)
    idx=ChannelSequenceIndex.load(out/'channel-2011.npz')
    assert idx.births.tolist()==[3,4] and idx.residuals.tolist()==[5]
    diff=pd.read_parquet(out/'difference-channel-2011.parquet')
    assert (diff.delta==0).all() and (diff.unexplained==0).all()
    assert len(diff)==7
    publication=pd.concat([pd.read_parquet(out/(t+'.parquet')) for t in ['order','trade','cancel']])
    assert sorted(publication.seq.tolist())==list(range(1,7))
    assert publication.code.nunique()==2
    summary=json.loads((out/'summary.json').read_text())
    assert summary['retransmissions']==[dict(table='order',duplicate_positions=1,removed_rows=1)]
    local=tmp_path/'hot';logs=tmp_path/'logs'
    monkeypatch.setenv('SIRUI_R10_RAW',str(raw))
    monkeypatch.setenv('SIRUI_R10_LOCAL_PUBLICATION',str(local))
    monkeypatch.setenv('SIRUI_R10_PUBLICATION',str(local))
    monkeypatch.setenv('SIRUI_R10_ADAPTER_LOG_DIR',str(logs))
    split_stocks(out)
    from algobench.cancel_phase_panel import WINDOW
    for mode in ['R10','R10-native']:
        monkeypatch.setenv('SIRUI_R10_MODE',mode)
        for code in ['000001','000002']:
            inputs=[f.loc[f.code.eq(code)].drop(columns='received_time').drop_duplicates() for f in [order,trade,cancel]]
            def fail(*args,**kwargs):raise AssertionError('valid publication must adapt without fallback')
            converted=roundtrip_from_environment(*inputs,date=day,code=code,window_spec=WINDOW,fallback=fail)
            for result,source in zip(converted,inputs):assert list(result.columns)==list(source.columns)
            assert len(converted[1])==len(inputs[1]) and converted[2].empty
            record=json.loads((logs/f'{day}-{code}.json').read_text())
            assert record['status']=='ok' and record['mode']==mode
            if mode=='R10':
                sequences=sorted(pd.concat([f.seq for f in converted]).tolist())
                assert sequences==sorted(pd.concat([f.seq for f in inputs]).tolist())
