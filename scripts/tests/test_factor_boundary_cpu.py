import importlib.util
from pathlib import Path


def test_boundary_cpu_excludes_children_and_generator_consumer_wait(monkeypatch):
    path = Path(__file__).resolve().parents[1] / '_factor_boundary_cpu.py'
    spec = importlib.util.spec_from_file_location('boundary_cpu_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    clock = iter((0., 1., 4., 6., 10., 12., 20., 23.))
    monkeypatch.setattr(module.time, 'thread_time', lambda: next(clock))
    child = module.timed(lambda: None, 'child')

    def parent():
        child()
    module.timed(parent, 'parent')()
    assert module._rows['child']['cpu_seconds'] == 3.
    assert module._rows['parent']['exclusive_cpu_seconds'] == 3.

    def source():
        yield 1
    iterator = module.timed(source, 'generator')()
    assert next(iterator) == 1
    assert list(iterator) == []
    row = module._rows['generator']
    assert row['cpu_seconds'] == 5.
