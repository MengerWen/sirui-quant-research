"""公开执行入口的隔离状态、异常和有界内存生命周期。"""
import gc
import weakref

import pytest

from algobench import formal_engine as module
from algobench.formal_artifact_graph import Artifact
from test_szse_replay_book import normalized, sweeping_limit


def build(events, **kwargs):
    return module.build_shared_artifacts(events,
        required_artifacts={Artifact.LIFECYCLE, Artifact.PRESTATE},
        build_pair_stock_context_on_return=False, **kwargs)


@pytest.mark.parametrize('exactness', [False, True])
def test_completed_build_releases_execution_state_without_waiting_for_gc(monkeypatch, exactness):
    instances = []
    original = module._SharedArtifactBuild.run
    def observe(execution):
        instances.append(weakref.ref(execution))
        return original(execution)
    monkeypatch.setattr(module._SharedArtifactBuild, 'run', observe)
    enabled = gc.isenabled()
    gc.disable()
    try:
        artifacts = build(normalized(sweeping_limit()), capture_exactness_evidence=exactness)
        assert instances and all(reference() is None for reference in instances)
        assert artifacts.code == '000001'
        assert not artifacts.lifecycle.empty and not artifacts.event_prestate.empty
        assert bool(artifacts.exactness_evidence) is exactness
    finally:
        if enabled:
            gc.enable()


def test_observer_exception_is_propagated_once():
    calls = []
    error = RuntimeError('observer contract failure')
    def observe(windows, prestate):
        calls.append((windows, prestate))
        raise error
    with pytest.raises(RuntimeError) as caught:
        build(normalized(sweeping_limit()), event_prestate_observer=observe)
    assert caught.value is error
    assert len(calls) == 1 and not calls[0][1].empty


def test_sequential_builds_keep_source_identity_and_artifacts_separate():
    first_events = normalized(sweeping_limit())
    second_events = first_events.copy()
    second_events['code'] = '000002'
    first = build(first_events, capture_exactness_evidence=True)
    second = build(second_events, capture_exactness_evidence=True)
    assert first.code == '000001' and second.code == '000002'
    assert first.canonical_events.code.eq('000001').all()
    assert second.canonical_events.code.eq('000002').all()
    assert first.exactness_evidence['artifacts_sha256'] != second.exactness_evidence['artifacts_sha256']
