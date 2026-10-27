"""运行配置的值校验、序列快照及历史调用兼容。"""
from dataclasses import FrozenInstanceError
import inspect

import pytest

from algobench.formal import (
    FormalDependencies, FormalExecution, FormalPanelSpec, FormalResources,
    FormalRunSpec, FormalScope, run_panel, run_windows,
)
from algobench.formal import panel


def test_scope_and_run_options_copy_caller_sequences():
    codes = ['000001']
    evaluations = ['first']
    scope = FormalScope(codes=codes)
    spec = FormalRunSpec(cfg=object(), scope=scope, evaluation_ids=evaluations)
    codes.append('000002')
    evaluations.append('second')
    assert spec.scope.codes == ('000001',)
    assert spec.evaluation_ids == ('first',)
    with pytest.raises(FrozenInstanceError):
        spec.resume = True


@pytest.mark.parametrize('factory,kwargs,match', [
    (FormalResources, {'workers': 0}, 'workers'),
    (FormalScope, {'start':'2026-07-01','end':'2020-01-02'}, 'range'),
    (FormalScope, {'phase':'unknown'}, 'phase'),
    (FormalExecution, {'event_replay_mode':'unknown'}, 'event_replay_mode'),
    (FormalExecution, {'pair_scoring_mode':'unknown'}, 'pair_scoring_mode'),
    (FormalExecution, {'stock_scoring_mode':'unknown'}, 'stock_scoring_mode'),
    (FormalExecution, {'order_audit_storage':'unknown'}, 'order_audit_storage'),
])
def test_invalid_options_fail_before_execution(factory, kwargs, match):
    with pytest.raises(ValueError, match=match):
        factory(**kwargs)


def test_execution_modes_normalize_like_historical_entry():
    value = FormalExecution(event_replay_mode=' LEGACY ', pair_scoring_mode=' STORE ')
    assert value.event_replay_mode == 'legacy'
    assert value.pair_scoring_mode == 'store'


@pytest.mark.parametrize('legacy,new,class_name', [
    ('run_formal_panel', 'run_panel', FormalPanelSpec),
    ('run_formal_windows', 'run_windows', FormalRunSpec),
])
def test_legacy_entry_preserves_defaults_and_injected_dependencies(monkeypatch, legacy, new, class_name):
    original = getattr(panel, legacy)
    cfg, loader, scheduler = object(), object(), object()
    captured = []
    def run(spec):
        captured.append(spec)
        return 'completed'
    monkeypatch.setattr(panel, new, run)
    assert original(cfg, workers=4, codes=['000001'], universe_loader=loader,
                    scheduler_factory=scheduler, resume=True) == 'completed'
    spec = captured[0]
    assert isinstance(spec, class_name) and spec.cfg is cfg
    assert spec.resources.workers == 4 and spec.scope.codes == ('000001',)
    assert spec.dependencies.universe_loader is loader
    assert spec.dependencies.scheduler_factory is scheduler
    assert spec.resume is True
    # 旧入口的未指定值必须准确传递，不能因分组丢掉某个生产选项。
    overridden = {'cfg','workers','codes','universe_loader','scheduler_factory','resume'}
    for name, parameter in inspect.signature(original).parameters.items():
        if name in overridden:
            continue
        owner = next((group for group in (spec.resources, spec.scope, spec.execution, spec.dependencies)
                      if hasattr(group, name)), spec)
        actual = getattr(owner, name)
        expected = parameter.default
        if isinstance(expected, (tuple, list)):
            expected = tuple(expected)
        assert actual == expected, name


def test_new_execution_entry_has_one_configuration_argument():
    assert tuple(inspect.signature(run_panel).parameters) == ('spec',)
    assert tuple(inspect.signature(run_windows).parameters) == ('spec',)


@pytest.mark.parametrize('legacy,new', [
    ('run_formal_panel', 'run_panel'), ('run_formal_windows', 'run_windows'),
])
def test_stock_matrix_mode_reaches_grouped_execution(monkeypatch, legacy, new):
    monkeypatch.setattr(panel, new, lambda spec: (spec.execution.stock_scoring_mode,
        spec.execution.order_audit_storage, spec.execution.share_depth_replay))
    assert getattr(panel, legacy)(object(), stock_scoring_mode=' MATRIX ', order_audit_storage=' BOTH ',
        share_depth_replay=True) == ('matrix', 'both', True)


def test_shared_replay_setting_requires_an_explicit_boolean():
    with pytest.raises(TypeError, match='share_depth_replay'):
        FormalExecution(share_depth_replay=1)


def test_runtime_dependencies_are_explicitly_separate_from_research_scope():
    dependency = object()
    spec = FormalPanelSpec(cfg=object(), dependencies=FormalDependencies(scheduler_factory=dependency))
    assert spec.dependencies.scheduler_factory is dependency
    assert spec.scope.phase == 'all'
