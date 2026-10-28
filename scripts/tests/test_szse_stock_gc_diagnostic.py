import gc
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from diagnose_szse_stock_gc import measured_call, scheduler_factory


@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('suspend', [False, True])
def test_measurement_preserves_result_callbacks_and_original_gc_state(tmp_path, enabled, suspend):
    previous = gc.isenabled()
    callbacks = tuple(gc.callbacks)
    try:
        gc.enable() if enabled else gc.disable()
        result = object()
        def operation():
            assert gc.isenabled() == (enabled and not suspend)
            cycle = []
            cycle.append(cycle)
            del cycle
            gc.collect()
            return result
        path = tmp_path / 'gc.json'
        assert measured_call(operation, path, suspend=suspend) is result
        report = json.loads(path.read_text(encoding='utf-8'))
        assert report['succeeded'] and report['enabled_after'] == enabled == gc.isenabled()
        assert report['generations'][2]['collections'] >= 1
        assert report['generations'][2]['collected'] >= 1
        assert 0 <= report['collection_cpu_seconds'] <= report['process_cpu_seconds']
        assert tuple(gc.callbacks) == callbacks
        with pytest.raises(FileExistsError):
            measured_call(lambda: None, path)
    finally:
        gc.enable() if previous else gc.disable()


def test_failure_keeps_evidence_and_restores_gc(tmp_path):
    previous = gc.isenabled()
    callbacks = tuple(gc.callbacks)
    path = tmp_path / 'failed.json'
    def fail():
        raise RuntimeError('stock failed')
    with pytest.raises(RuntimeError, match='stock failed'):
        measured_call(fail, path, suspend=True)
    assert gc.isenabled() == previous and tuple(gc.callbacks) == callbacks
    assert not json.loads(path.read_text(encoding='utf-8'))['succeeded']


def test_scheduler_wraps_only_the_selected_profile_consumer(monkeypatch, tmp_path):
    import algobench.formal_raw_bank_startup as startup
    rows = []
    scheduler = SimpleNamespace(register=lambda *args, **kwargs: rows.append((args, kwargs)))
    monkeypatch.setattr(startup, 'raw_bank_scheduler_factory', lambda: lambda *a, **kw: scheduler)
    factory = scheduler_factory(object(), suspend=True)
    ordinary = object()
    profiled = SimpleNamespace(profile_output=tmp_path / 'stock_profile.pstats')
    factory.register('ordinary', ordinary)
    factory.register('profiled', profiled, depends_on_success_of=('ordinary',))
    assert rows[0][0] == ('ordinary', ordinary)
    assert rows[1][0][1].handler is profiled
    assert rows[1][0][1].report_path == tmp_path / 'stock_profile.gc.json'
    assert rows[1][0][1].suspend
    assert rows[1][1]['depends_on_success_of'] == ('ordinary',)
