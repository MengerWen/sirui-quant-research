from pathlib import Path
import json
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import check_factor_candidates_round14 as r
import algobench.audits.server_inputs as inputs


def native(hour):
    return dict(code='000001',source_event_time=f'2026-10-23 {hour:02d}:00:54.000',
        source_time_basis='SZ_VENDOR_EVENT_TIMESTAMP_AND_RECEIVE_TIMESTAMP',run_id='ingestion',
        raw_fields_json=json.dumps(dict(fields=[dict(name='timeStamp',value='20261023080054000')])),decoded_json='{}')


def test_force_rechecks_a_known_identity_without_time_filter(monkeypatch):
    row = native(8); key=row['source_time_basis']+'|'+row['run_id']
    monkeypatch.setattr(r.gap,'_CLOCK_OFFSETS',{key:8})
    monkeypatch.setattr(r.gap,'_CLOCK_DAY_RULES',{})
    budget=SimpleNamespace(value={'XSHG':{'bytes_read':0}})
    statements=[]
    def fetch(sql,columns,budget,**kw):
        statements.append(sql)
        assert "date = '2026-10-23'" in sql and 'LIMIT 5' in sql
        assert 'source_event_time >' not in sql and 'source_event_time <' not in sql
        return pd.DataFrame([row])
    monkeypatch.setattr(inputs,'bounded_snapshot_sql',fetch)
    task=dict(date='2026-10-23',market='szse',code='000001',source_time_basis=row['source_time_basis'],run_id='ingestion',old_offset=8)
    proof=r.refresh_identity(task,budget)
    assert len(statements)==1 and proof['current_offset']==0
    assert r.gap._CLOCK_DAY_RULES['2026-10-23'][key]==0
    assert 'raw_fields_json' not in proof['probe']['samples'][0]


def test_one_identity_with_two_offsets_is_blocked(monkeypatch):
    row=native(8);key=row['source_time_basis']+'|'+row['run_id']
    monkeypatch.setattr(r.gap,'_CLOCK_OFFSETS',{key:8})
    monkeypatch.setattr(r.gap,'_CLOCK_DAY_RULES',{})
    monkeypatch.setattr(inputs,'bounded_snapshot_sql',lambda *a,**k:pd.DataFrame([row,native(16)]))
    task=dict(date='2026-10-23',market='szse',code='000001',source_time_basis=row['source_time_basis'],run_id='ingestion',old_offset=8)
    with pytest.raises(ValueError,match='ambiguous/empty'):
        r.refresh_identity(task,SimpleNamespace(value={'XSHG':{'bytes_read':0}}))


def test_original_cached_clock_path_avoids_queries(monkeypatch):
    row=native(8);key=row['source_time_basis']+'|'+row['run_id']
    monkeypatch.setattr(r.gap,'_CLOCK_OFFSETS',{key:8})
    monkeypatch.setattr(r.gap,'_CLOCK_DAY_RULES',{})
    monkeypatch.setattr(inputs,'bounded_snapshot_sql',lambda *a,**k:pytest.fail('cached identity must not query'))
    assert r.gap.verify_page_clocks(pd.DataFrame([row]),'2026-10-23')==[]


def test_clock_output_has_an_explicit_immutable_round_identity(tmp_path, monkeypatch):
    args = SimpleNamespace(root=tmp_path, clock_name='clock-map-r15.json')
    assert r.clock_output(args) == tmp_path/'clock-map-r15.json'
    (tmp_path/'clock-map-r15.json').write_text('{}', encoding='utf-8')
    monkeypatch.setattr(r.support, 'require', lambda *a, **k:pytest.fail('must reject before admission or queries'))
    with pytest.raises(ValueError, match='already exists'):
        r.refresh(args)
    args.clock_name = '../clock-map.json'
    with pytest.raises(ValueError, match='basename'):
        r.clock_output(args)
