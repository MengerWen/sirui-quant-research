import pytest

from measure_sse_cpu_boundaries import BoundaryTimer


def test_nested_cpu_is_not_counted_twice(monkeypatch):
    clock = iter([0., 1., 3., 5.])
    monkeypatch.setattr('measure_sse_cpu_boundaries.time.thread_time', lambda: next(clock))
    timer = BoundaryTimer()
    child = timer.wrap('child', lambda: 17)
    parent = timer.wrap('parent', child)
    with timer.capture() as functions:
        assert parent() == 17
    assert functions['child'] == dict(calls=1, cpu_seconds=2., exclusive_cpu_seconds=2.)
    assert functions['parent'] == dict(calls=1, cpu_seconds=5., exclusive_cpu_seconds=3.)


def test_exception_releases_capture_and_unmeasured_calls_preserve_behavior():
    timer = BoundaryTimer()
    def fail():
        raise ValueError('contract error')
    call = timer.wrap('failure', fail)
    with pytest.raises(ValueError), timer.capture() as functions:
        call()
    assert functions['failure']['calls'] == 1
    with pytest.raises(ValueError):
        call()
    with timer.capture() as functions:
        assert timer.wrap('ok', lambda: 'result')() == 'result'
    assert set(functions) == {'ok'}


def test_collector_boundary_capture_restores_shared_functions_after_error(monkeypatch):
    from algobench import formal_impacts as impacts
    from profile_sse_public_inputs import boundary_call
    original=impacts.build_market_impacts
    def fail():
        impacts.build_market_impacts(None)
    with pytest.raises(TypeError):
        boundary_call(fail)
    assert impacts.build_market_impacts is original
