import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from algobench.formal_factor_production_scope import production_scope, validate_scope, load_scope, validate_scope_universe
from algobench.formal_model328_manifest import content_hash

ROOT = Path(__file__).resolve().parents[3]
CALENDAR = (ROOT / '因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt').read_text().splitlines()


def scope(dates=None, exchange='XSHE', runtime_sha='a'*64):
    dates = dates or ['2026-11-02', '2026-11-03']
    return production_scope(dates, [dict(date=day, stock_days=1, stock_keys_sha256=content_hash(['000001'])) for day in dates],
        exchange=exchange, runtime_sha256=runtime_sha, calibration_dates=CALENDAR, inputs_sha256='b'*64)


@pytest.mark.parametrize('exchange', ['XSHE', 'XSHG'])
def test_production_calendar_extends_frozen_calibration_without_mutating_it(exchange):
    document = scope(exchange=exchange)
    original = copy.deepcopy(document)
    assert validate_scope(document, runtime_sha256='a'*64, calibration_dates=CALENDAR,
        exchange=exchange, selected_date='2026-11-02') == document['dates']
    assert document == original and len(CALENDAR) == 601


@pytest.mark.parametrize('change', [dict(runtime_sha256='c'*64), dict(calibration_dates=['2026-07-01']),
    dict(exchange='XSHG'), dict(selected_date='2026-07-01')])
def test_scope_rejects_changed_parameters_calibration_market_or_unadmitted_day(change):
    options = dict(runtime_sha256='a'*64, calibration_dates=CALENDAR, exchange='XSHE')
    options.update(change)
    with pytest.raises(ValueError):
        validate_scope(scope(), **options)


def test_scope_rejects_missing_duplicate_and_changed_stock_coverage():
    for days in ([], ['2026-11-02']*2, ['2026-11-03', '2026-11-02']):
        with pytest.raises(ValueError):
            production_scope(days, [], exchange='XSHE', runtime_sha256='a'*64,
                calibration_dates=CALENDAR, inputs_sha256='b'*64)
    document = scope()
    document['coverage']['2026-11-02']['stock_days'] = 2
    with pytest.raises(ValueError):
        validate_scope(document, runtime_sha256='a'*64, calibration_dates=CALENDAR, exchange='XSHE')
    frame = pd.DataFrame([dict(date='2026-11-02', code='000002')])
    with pytest.raises(ValueError):
        validate_scope_universe(scope(), frame, ['2026-11-02'])


@pytest.mark.parametrize('production_dates', [['2026-07-01'], ['2026-07-01', '2026-07-03']])
def test_startup_uses_production_calendar_and_retains_calibration_identity(tmp_path, monkeypatch, production_dates):
    import algobench.formal_raw_bank_startup as startup
    import algobench.formal_reference as reference
    runtime = dict(kernel_calibration=dict(dates=CALENDAR), bundle_content_sha256='bundle')
    runtime_path = tmp_path/'runtime.json'
    runtime_path.write_text(json.dumps(runtime))
    raw = runtime_path.read_bytes()
    document = scope(production_dates, runtime_sha=hashlib.sha256(raw).hexdigest())
    path = tmp_path/'scope.json'; path.write_text(json.dumps(document))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    args = SimpleNamespace(date='2026-07-01', exchange='XSHE', production_scope=path,
        production_scope_sha256=digest, runtime_parameters=runtime_path, output_root=tmp_path/'bank',
        feature_manifest=None, diagnostic_stock=None, local_temp_root=tmp_path/'temp', scratch_root=tmp_path/'scratch',
        f40_reuse_root=[], build_labels=False, resume=False, expected_revision='revision')
    cfg = SimpleNamespace(output_root=tmp_path/'reference', raw={'runtime':{'price_scale':10000}},
        path=tmp_path/'config', lowlat_src=tmp_path, snapshot_src=tmp_path, config_hash='config')
    registry = SimpleNamespace(formal_factor_ids=['f'], diagnostic_factor_ids=[], label_family_id='label')
    binding = SimpleNamespace(factor_window_id='window', evaluation_id='evaluation', label_family_id='label')
    specs = SimpleNamespace(evaluation=lambda _:binding)
    calendar = ['2026-07-01'] if len(production_dates) == 1 else ['2026-07-01', '2026-07-02', '2026-07-03']
    monkeypatch.setattr(startup, 'load_formal_dates', lambda cfg, **kwargs:calendar)
    monkeypatch.setattr(reference, 'load_formal_universe', lambda *a, **k:pd.DataFrame([dict(date='2026-07-01',code='000001')]))
    monkeypatch.setattr(startup, 'resolve_scheduler_settings', lambda *a:SimpleNamespace(derived_publication_workers=1))
    monkeypatch.setattr(startup, 'file_identity', lambda p:{'path':str(p),'file_sha256':'d'*64})
    monkeypatch.setattr(startup, 'python_runtime_identity', lambda *a:{'test':True})
    monkeypatch.setattr(startup, 'object_publication_identity', lambda *a:None)
    monkeypatch.setattr(startup, 'scheduler_arguments', lambda *a:{})
    monkeypatch.setattr(startup, 'native_allocation_environment', lambda *a:{})
    monkeypatch.setattr(startup, 'asdict', lambda value:{})
    result = startup.startup_record(cfg,args,runtime,registry,tmp_path/'registry',specs,tmp_path/'specs')
    assert result['date_schedule']['execution_dates'] == ['2026-07-01']
    assert result['calibration_dates_sha256'] == content_hash(CALENDAR)
    assert runtime_path.read_bytes() == raw
    if len(production_dates) > 1:
        monkeypatch.setattr(startup, 'load_formal_dates', lambda cfg, **kwargs:calendar[:-1])
        with pytest.raises(ValueError, match='accepted L1 calendar'):
            startup.startup_record(cfg,args,runtime,registry,tmp_path/'registry',specs,tmp_path/'specs')
    path.write_text('{}')
    with pytest.raises(ValueError, match='SHA-256'):
        load_scope(path, expected_sha256=digest, runtime_path=runtime_path, runtime=runtime, exchange='XSHE')
