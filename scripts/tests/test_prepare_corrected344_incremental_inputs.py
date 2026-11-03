import copy
import hashlib
import json
from pathlib import Path
import sys

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / '因子/algobench/src')]
import prepare_corrected344_incremental_inputs as m


@pytest.mark.parametrize('day,code,listed,prices,activity,notice', [
    ('2026-09-30','301139','2022-07-08',('3.31','0.8','0.91','1.27','0.75'),
     ('28660561.4','32900761','7288'),'2026-09-21'),
    ('2026-10-23','002731','2014-11-04',('0.77','0.34','0.31','0.38','0.3'),
     ('15987041.39','49274841','8669'),'2026-10-16'),
])
def test_incremental_quote_catalog_corroborates_the_delisting_first_day_and_preserves_frozen_entries(
        tmp_path, day, code, listed, prices, activity, notice):
    import yaml
    from algobench.formal_price_units import QuoteTickContractError
    from algobench.formal_quote_tick_evidence import (
        DEFAULT_EXEMPTION_CATALOG, RQDataTickSizeEvidence,
        build_formal_quote_tick_daily_validations, load_rule_3315_exemption_catalog,
    )
    universe = pd.DataFrame([dict(date=day, code=code, exchange='XSHE', security_type='CS',
                                  listed_date=listed, de_listed_date='')])
    bars = pd.DataFrame([dict(order_book_id=code+'.XSHE', date=day,
        **dict(zip(('prev_close','open','close','high','low'),prices)), limit_up='0', limit_down='0',
        **dict(zip(('total_turnover','volume','num_trades'),activity)))])
    bars.attrs['bounded_query_evidence'] = dict(policy='single-date-code-range-v1')
    rq = lambda codes: RQDataTickSizeEvidence(tick_sizes={code:0.01}, version='3.5.3.1',
        basic_path='/runtime/basic.py', basic_sha256='e4d7ecc7186fc7d16ce86e4365d1a9cb5fad854426bc893ba566f4e2a7cc3372',
        license_source='server_secure_runtime', credential_present=False)
    options = dict(daily_bar_provider=lambda *args: bars, rqdata_loader=rq)
    with pytest.raises(QuoteTickContractError, match=day+'.*exemption_unresolved'):
        build_formal_quote_tick_daily_validations(universe, [day], **options)
    frozen = DEFAULT_EXEMPTION_CATALOG.read_bytes()
    result = m.extend_exemption_catalog(DEFAULT_EXEMPTION_CATALOG, ROOT / m.EXEMPTION_SUPPLEMENT,parent_last='2026-06-30')
    merged = tmp_path / 'merged.yaml'; merged.write_text(yaml.safe_dump(result, allow_unicode=True), encoding='utf-8')
    original = load_rule_3315_exemption_catalog()
    extended = load_rule_3315_exemption_catalog(merged)
    assert {k:extended.reasons[k] for k in original.reasons} == original.reasons
    assert DEFAULT_EXEMPTION_CATALOG.read_bytes() == frozen
    payload = build_formal_quote_tick_daily_validations(universe, [day], exemption_catalog_path=merged, **options)[day]
    assert payload['status'] == 'passed'
    assert payload['exemption_counts']['delisting_consolidation_first_day'] == 1
    assert payload['source_evidence']['rule_3315_explicit_exemptions'][0]['source_notice_date'] == notice
    with pytest.raises(ValueError, match='unique post-parent'):
        m.extend_exemption_catalog(DEFAULT_EXEMPTION_CATALOG, DEFAULT_EXEMPTION_CATALOG,parent_last='2026-06-30')
    with pytest.raises(ValueError, match='unique post-parent'):
        m.extend_exemption_catalog(DEFAULT_EXEMPTION_CATALOG, ROOT / m.EXEMPTION_SUPPLEMENT,parent_last='2026-10-30')


def calendar():
    return json.loads((ROOT / 'lv2_snapshot_workspace/src/trading_holidays.json').read_text())


def test_incremental_calendar_uses_registered_holidays_and_protects_parent():
    assert len(m.incremental_dates(calendar(), '2026-07-01', '2026-10-30',parent_last='2026-06-30')) == 82
    for start, end in [('2026-06-30', '2026-07-01'), ('2026-07-02', '2026-07-01'),
                       ('2026-07-04', '2026-07-06'), ('2026-10-01', '2026-10-07')]:
        with pytest.raises(ValueError):
            m.incremental_dates(calendar(), start, end,parent_last='2026-06-30')
    with pytest.raises(ValueError):
        m.incremental_dates({'years': {}}, '2026-07-01', '2026-07-02',parent_last='2026-06-30')


def test_incremental_input_root_keeps_the_parent_and_its_ancestors_untouched(tmp_path):
    parent = tmp_path / 'parent' / 'factor-bank'
    for target in (parent, parent / 'inputs', parent.parent):
        with pytest.raises(ValueError):
            m.independent_root(target, parent)
    assert m.independent_root(tmp_path / 'inputs', parent) == tmp_path / 'inputs'


def day_frames():
    base = pd.DataFrame({'order_book_id': ['000001.XSHE', '300001.XSHE'],
                         'date': ['2026-07-01'] * 2, 'is_st': ['0', '1']})
    return {table: base.copy() for table in ('daily_bar', 'instrument_daily', 'st_status')}


def test_day_membership_requires_all_three_tables_and_real_statuses():
    frames = day_frames()
    before = copy.deepcopy(frames)
    assert m.validate_l1_day('2026-07-01', frames) == ['000001', '300001']
    for table in frames:
        changed = copy.deepcopy(frames)
        changed[table] = changed[table].iloc[:1]
        with pytest.raises(ValueError):
            m.validate_l1_day('2026-07-01', changed)
    for bad in ('', 'NULL', '2'):
        changed = copy.deepcopy(frames)
        changed['st_status'].loc[0, 'is_st'] = bad
        with pytest.raises(ValueError):
            m.validate_l1_day('2026-07-01', changed)
    for name in frames:
        pd.testing.assert_frame_equal(frames[name], before[name])


def test_equity_filter_preserves_raw_fields_and_excludes_other_security_families():
    frame = pd.DataFrame({'order_book_id': ['000001.XSHE', '300001.XSHE', '600001.XSHG', '159001.XSHE'],
                          'date': ['2026-07-01'] * 4, 'raw': ['a', 'b', 'c', 'd']})
    assert m.equity_rows(frame).raw.tolist() == ['a', 'b']
    assert any(lo <= '009999' <= hi for lo, hi in m.RANGES)
    assert any(lo <= '303999' <= hi for lo, hi in m.RANGES)


def test_instrument_union_preserves_delisted_stock_and_adds_new_listing():
    def row(code, day, listed, delisted=None):
        return dict(order_book_id=code + '.XSHE', date=day, exchange='XSHE', board_type='Main',
                    name=None, status='Active', special_type='', listed_date=listed, de_listed_date=delisted)
    early = pd.DataFrame([row('000001', '2026-07-01', '1991-04-03', '2026-07-01')])
    late = pd.DataFrame([row('001999', '2026-07-02', '2026-07-02')])
    result = m.latest_instruments([early, late], '2026-07-01', '2026-07-02')
    assert set(result.code) == {'000001', '001999'}
    assert result.set_index('code').loc['000001', 'de_listed_date'] == '2026-07-01'
    changed = pd.DataFrame([row('001999', '2026-07-03', '2026-07-02')])
    changed.loc[0, 'board_type'] = 'ChiNext'
    with pytest.raises(ValueError, match='dated transition'):
        m.latest_instruments([late, changed], '2026-07-01', '2026-07-03')


def test_retained_input_reference_rejects_foreign_paths_before_reading(tmp_path):
    files = m.RetainedInputs.__new__(m.RetainedInputs)
    files.root = tmp_path / 'owned'
    files.publisher = object()
    for target in (tmp_path / 'foreign.parquet', files.root / '..' / 'foreign.parquet', Path('relative.parquet')):
        with pytest.raises(ValueError, match='owned namespace'):
            files.keep(target)


def test_frozen_scale_resolution_covers_each_metadata_transition_without_fitting(monkeypatch):
    import algobench.formal_structural_binding as binding_module
    calls = []
    def resolve(binding, code, date):
        calls.append((code, date))
        return {'depth_scale': 1.0}
    monkeypatch.setattr(binding_module, 'resolve_stock_structural_scales', resolve)
    binding = dict(bundle=dict(parameter_groups=dict(f85_depth_scale=dict(values=dict(
        stock_metadata_history={'000001': [{'date': '2026-06-30'}, {'date': '2026-07-04'}]})))))
    before = copy.deepcopy(binding)
    result = m.frozen_scales(binding, ['000001', '001999'], ['2026-07-01', '2026-07-06', '2026-07-07'])
    assert calls == [('000001', '2026-07-01'), ('000001', '2026-07-06'), ('000001', '2026-07-07'),
                     ('001999', '2026-07-01'), ('001999', '2026-07-07')]
    assert set(result) == {'000001', '001999'} and binding == before


def test_reference_membership_keeps_delisting_day_and_classifies_unresolved_absence():
    universe = pd.DataFrame([
        dict(date='2026-07-10', code='000001', de_listed_date=''),
        dict(date='2026-07-10', code='300029', de_listed_date='2026-07-10'),
        dict(date='2026-07-17', code='000001', de_listed_date=''),
        dict(date='2026-07-17', code='002898', de_listed_date=''),
    ])
    before = universe.copy(deep=True)
    rows = m.reconcile_membership(universe, {'2026-07-10': ['000001'], '2026-07-17': ['000001']})
    assert rows[0]['stock_days'] == 2 and rows[0]['delisted_on_target_date'] == ['300029']
    assert rows[0]['unresolved_missing'] == []
    assert rows[1]['stock_days'] == 2 and rows[1]['unresolved_missing'] == ['002898']
    pd.testing.assert_frame_equal(universe, before)
    with pytest.raises(ValueError, match='formal lifecycle universe'):
        m.reconcile_membership(universe, {'2026-07-10': ['000001', '001999'], '2026-07-17': ['000001']})


def test_source_identity_keeps_existing_origin_and_rejects_parameter_or_calendar_drift():
    origin, execution = 'a' * 40, 'b' * 40
    identity = dict(controller_revision=origin, dates=['2026-07-01'], runtime_sha256='frozen')
    assert m.bind_source_identity(identity, identity.copy(), resume=True,
        origin_revision=origin, execution_revision=execution) == identity
    for changed in ({**identity, 'runtime_sha256': 'changed'}, {**identity, 'dates': ['2026-07-02']}):
        with pytest.raises(ValueError):
            m.bind_source_identity(identity, changed, resume=True, origin_revision=origin, execution_revision=execution)
    with pytest.raises(ValueError):
        m.bind_source_identity(identity, None, resume=True, origin_revision=origin, execution_revision=execution)


def test_no_event_annotation_uses_the_existing_absence_gate_and_retains_listed_stock(tmp_path, monkeypatch):
    class Files:
        def __init__(self, root): self.root = root
        def keep(self, path):
            raw = Path(path).read_bytes()
            return dict(path=str(path), sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw))
        def existing(self, relative):
            path = self.root / relative
            return json.loads(path.read_text()) if path.exists() else None
        def json(self, relative, value):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value) + '\n')
            return self.keep(path)
    universe = pd.DataFrame([dict(date='2026-07-17', code='002898', de_listed_date='')])
    coverage = m.reconcile_membership(universe, {'2026-07-17': []})
    calls = []
    def zero(day, code, table):
        calls.append((day, code, table))
        return dict(row_count=0, query_sha256='f' * 64, queries=[])
    monkeypatch.setattr(m, 'count_raw_rows', zero)
    files = Files(tmp_path / 'zero')
    result, reference = m.annotate_absences(files, universe, coverage, ['2026-07-17'], 'identity', 'a' * 40, 'b' * 40)
    assert result.code.tolist() == ['002898']
    assert result.daily_bar_absence_reason.tolist() == ['suspended_no_l1_events']
    assert 'daily_bar_absence_reason' not in universe
    assert len(calls) == 3
    m.annotate_absences(files, universe, coverage, ['2026-07-17'], 'identity', 'a' * 40, 'b' * 40)
    assert len(calls) == 3
    monkeypatch.setattr(m, 'count_raw_rows', lambda *_: dict(row_count=1, query_sha256='f' * 64, queries=[]))
    with pytest.raises(ValueError, match='raw L2 rows are present'):
        m.annotate_absences(Files(tmp_path / 'present'), universe, coverage, ['2026-07-17'], 'identity', 'a' * 40, 'b' * 40)


def test_quote_input_reuses_target_bars_and_passes_the_real_hash_bound_reader(tmp_path, monkeypatch):
    from algobench.formal_model328_manifest import content_hash
    from algobench.formal_quote_tick_cache import load_cached_quote_tick_validations
    import algobench.formal_quote_tick_collection as collection
    import algobench.formal_quote_tick_evidence as evidence
    from build_szse_model328_quote_validation import history_dates

    class Files:
        root = tmp_path
        artifacts = {}
        def keep(self, path, expected=None):
            raw = Path(path).read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if expected is not None and digest != expected:
                raise ValueError('signed input changed')
            item = dict(path=str(path), sha256=digest, bytes=len(raw))
            self.artifacts[str(path)] = item
            return item
        def existing(self, relative):
            path = self.root / relative
            if not path.exists():
                return None
            self.keep(path)
            return json.loads(path.read_text())
        def json(self, relative, value):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value, sort_keys=True) + '\n')
            return self.keep(path)
        def parquet(self, relative, frame):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            frame.to_parquet(path, index=False)
            return self.keep(path)
        def frame(self, artifact):
            self.keep(artifact['path'], artifact['sha256'])
            return pd.read_parquet(artifact['path'])

    class Publisher:
        def target(self, path):
            return str(Path(path).resolve())
        def readback_sha256(self, path):
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()
        def read_json(self, path, *, optional=False, with_sha256=False):
            if optional and not Path(path).exists():
                return None
            raw = Path(path).read_bytes()
            value = json.loads(raw)
            return (value, hashlib.sha256(raw).hexdigest()) if with_sha256 else value

    files, publisher = Files(), Publisher()
    files.publisher = publisher
    dates, codes = ['2026-07-01', '2026-07-02'], ['000001', '300001']
    universe = pd.DataFrame([dict(date=day, code=code) for day in dates for code in codes])
    def bars(day):
        return pd.DataFrame([dict(order_book_id=code + '.XSHE', date=day, close='1.00') for code in codes])
    target = [bars(day) for day in dates]
    for day, frame in zip(dates, target):
        artifact = files.parquet(Path('quotes/l1-bars') / day / 'bars.parquet', frame)
        files.json(Path('source-days') / day / 'COMPLETE.json',
                   dict(artifacts=dict(daily_bar=artifact), queries=[dict(table='daily_bar', date=day)]))
    fetched = []
    def fetch(day, requested):
        assert requested == codes
        fetched.append(day)
        return bars(day), dict(date=day, policy='single-date-code-range-v1')
    def validate(universe, requested, *, daily_bar_provider):
        frame = daily_bar_provider('2026-05-01', dates[-1], codes)
        assert len(frame) == len(history_dates(dates)) * len(codes)
        proof = frame.attrs['bounded_query_evidence']
        result = {}
        for day in requested:
            value = dict(status='passed', failures=[], target_date=day, expected_stock_count=len(codes),
                         source_evidence=dict(bounded_query_evidence=proof))
            result[day] = {**value, 'validation_hash': content_hash(value)}
        return result
    monkeypatch.setattr(collection, 'read_daily_bars', fetch)
    monkeypatch.setattr(evidence, 'build_formal_quote_tick_daily_validations', validate)
    result = m.build_quotes(files, universe, dates, target, history_dates, publisher, 'input-identity')
    assert result['raw_input_file_count'] == 2 * len(history_dates(dates))
    assert not set(dates) & set(fetched)
    cached = load_cached_quote_tick_validations(universe, dates, root=tmp_path / 'quotes', window_token='win_0930_0935')
    assert set(cached) == set(dates)
    queries = len(fetched)
    m.build_quotes(files, universe, dates, target, history_dates, publisher, 'input-identity')
    assert len(fetched) == queries
    first = tmp_path / 'quotes/l1-bars' / fetched[0] / 'bars.parquet'
    first.write_bytes(first.read_bytes() + b'changed')
    with pytest.raises(ValueError, match='signed input changed'):
        m.build_quotes(files, universe, dates, target, history_dates, publisher, 'input-identity')


@pytest.mark.parametrize('offset,window,accepted',[
    (1.68,60,True),(1.68,1,False),(-0.001,60,False),(0.999,1,True),(60,60,False),
])
def test_readiness_uses_exchange_closing_window(monkeypatch,offset,window,accepted):
    from types import SimpleNamespace
    import pandas as pd
    from snapshot import query_plan
    day='2026-07-01'
    plans=[]
    def plan(*args,**kwargs):
        plans.append(kwargs)
        return object()
    monkeypatch.setattr(query_plan.QueryPlan,'for_research',plan)
    def stocks(*args,**kwargs):
        for code in ('600000','600519'):
            frame=pd.DataFrame(dict(data_time=[day+' 09:30:00',
                str(pd.Timestamp(day+' 15:00:00')+pd.Timedelta(seconds=offset))]))
            yield SimpleNamespace(code=code,order=frame,trade=frame,cancel=frame)
    monkeypatch.setattr(query_plan,'iter_raw_day_by_code',stocks)
    bars=pd.DataFrame(dict(order_book_id=['600000.XSHG','600519.XSHG'],volume=['1','1']))
    if accepted:
        value=m.l2_readiness(day,bars,probe_codes=('600000','600519'),
            closing_trade_window_seconds=window)
        assert len(value['stocks'])==2
        assert value['closing_trade_window']['end']==str(pd.Timestamp(day+' 15:00:00')+pd.Timedelta(seconds=window))
    else:
        with pytest.raises(ValueError,match='closing trade watermark'):
            m.l2_readiness(day,bars,probe_codes=('600000','600519'),
                closing_trade_window_seconds=window)
    assert 'data_time_intervals_by_table' in plans[0]


def test_retained_inputs_parallel_readback_preserves_identity_and_rejects_corruption(tmp_path):
    from types import SimpleNamespace
    files=object.__new__(m.RetainedInputs)
    files.root=tmp_path/'inputs';files.mount=tmp_path;files.artifacts={}
    raw={files.root/str(i):(str(i)*10).encode() for i in range(8)}
    files.publisher=SimpleNamespace(readback_sha256=lambda path:hashlib.sha256(raw[Path(path)]).hexdigest())
    files.objects=SimpleNamespace(head=lambda key:dict(bytes=len(raw[tmp_path/key])))
    references=[dict(path=str(path),sha256=hashlib.sha256(value).hexdigest()) for path,value in raw.items()]
    result=files.keep_many(references)
    assert [row['path'] for row in result]==[row['path'] for row in references]
    assert list(files.artifacts)==[row['path'] for row in references]
    assert sum(row['bytes'] for row in result)==80
    raw[next(iter(raw))]=b'corrupt'
    with pytest.raises(ValueError,match='signed incremental input changed'):
        files.keep_many(references)
