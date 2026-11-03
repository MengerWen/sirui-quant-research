from pathlib import Path
from types import SimpleNamespace
import json

import pytest

import run_sse_public340_factor_production as production
import run_sse_channel_production as adapter


@pytest.mark.parametrize('day,channels',[
    ('2026-09-18',range(1,7)),('2026-09-21',range(1001,1009)),
    ('2026-10-30',range(1001,1009)),
])
def test_exact_date_channel_contract(day,channels):
    production.validate_equity_channels(day,channels)
    production.validate_equity_channels(day,map(str,channels))


@pytest.mark.parametrize('day,channels',[
    ('2026-09-18',range(1001,1009)),('2026-09-21',range(1,7)),
    ('2026-09-21',range(1001,1008)),('2026-09-21',[*range(1001,1009),1]),
])
def test_missing_mixed_and_other_date_channels_fail(day,channels):
    with pytest.raises(ValueError,match='expected=.*observed='):
        production.validate_equity_channels(day,channels)


def test_retained_clock_is_checked_before_loading_indices(tmp_path):
    day='2026-09-21';directory=tmp_path/'clocks'/day;directory.mkdir(parents=True)
    (directory/'clock.json').write_text(json.dumps(dict(date=day,indices={str(i):{} for i in range(1,7)})))
    with pytest.raises(ValueError,match='频道不符'):
        production.ensure_clock(SimpleNamespace(hot=tmp_path,clock_root=None),{},day)


def test_adapter_loads_only_published_clock_functions():
    module=SimpleNamespace(**vars(production));original=module.score_stock
    source=Path(production.__file__).read_text(encoding='utf-8')
    adapter.install_clock_contract(module,source+'\nraise RuntimeError("unrelated top level")\n')
    module.validate_equity_channels('2026-09-21',range(1001,1009))
    assert module.score_stock is original
    assert module.ensure_clock.__globals__ is module.__dict__
    with pytest.raises(ValueError,match='不完整'):
        adapter.install_clock_contract(module,'def ensure_clock(): pass')


def test_full_stream_preserves_new_channel_ids_and_roundtrips(tmp_path,monkeypatch):
    from dataclasses import replace
    from test_sse_trade_side_recovery import sample
    items=[];day='2026-09-21'
    for channel in range(1001,1009):
        item=sample();code=str(600000+channel)
        for frame in (item.order,item.trade,item.cancel):
            frame['channel_no']=channel;frame['code']=code
            frame['data_time']=day+' 09:30:00'
        items.append(replace(item,date=day,code=code))
    monkeypatch.setattr(production,'context_plan',lambda day:SimpleNamespace(codes=[i.code for i in items]))
    monkeypatch.setattr(production,'iter_raw_day_by_code',lambda *a,**k:iter(items))
    monkeypatch.setattr(production,'publication',lambda:None)
    monkeypatch.setattr(production,'publish_file',lambda *a,**k:None)
    monkeypatch.setattr(production,'counter',lambda:{})
    monkeypatch.setattr(production,'delta',lambda *a:{})
    args=SimpleNamespace(hot=tmp_path/'hot',output=tmp_path/'out',clock_root=None)
    proof=production.ensure_clock(args,{},day)
    assert set(proof['indices'])=={str(i) for i in range(1001,1009)}
    assert len(proof['stock_sources'])==8
    assert production.ensure_clock(args,{},day)==proof
