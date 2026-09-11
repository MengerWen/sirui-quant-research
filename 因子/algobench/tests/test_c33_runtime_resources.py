from dataclasses import replace
import pytest
from algobench.runtime_resources import resource_snapshot, StageAdmission, GIB
from algobench.c33_contract import C33RuntimeConfig


def test_ancestor_quota_cpuset_affinity_and_fractional_cpu(tmp_path):
    root = tmp_path / 'cgroup'
    leaf = root / 'account' / 'task'
    leaf.mkdir(parents=True)
    proc = tmp_path / 'proc'
    proc.write_text('0::/account/task\n')
    (root / 'account/cpu.max').write_text('250000 100000')
    (leaf / 'cpu.max').write_text('800000 100000')
    (root / 'account/cpuset.cpus.effective').write_text('0-3')
    (leaf / 'cpuset.cpus.effective').write_text('1-3')
    for directory, maximum in [(root / 'account', 120), (leaf, 100)]:
        (directory / 'memory.current').write_text(str(20 * GIB))
        (directory / 'memory.high').write_text(str(maximum * GIB))
        (directory / 'memory.max').write_text('max')
    args = dict(task_cpu_limit=16, cgroup_root=root, proc_cgroup_path=proc, affinity={0, 1, 2})
    assert resource_snapshot(**args)['effective_cpu_cores'] == 2
    assert resource_snapshot(**dict(args, task_cpu_limit=1))['effective_cpu_cores'] == 1
    (root / 'account/cpu.max').write_text('50000 100000')
    result = resource_snapshot(**args)
    assert result['effective_cpu_cores'] == .5
    admit = StageAdmission(lambda: result, task_limit_bytes=90 * GIB, reserve_bytes=8 * GIB, per_worker_bytes=GIB)
    assert admit(10) == 1


def test_live_pressure_reduces_dispatch_and_reserves_tmpfs_buffers():
    snapshot = dict(effective_cpu_cores=16, memory=[dict(cgroup_path='/task', memory_current_bytes=60 * GIB, headroom_bytes=40 * GIB)])
    admit = StageAdmission(lambda: snapshot, task_limit_bytes=90 * GIB, reserve_bytes=8 * GIB,
                           per_worker_bytes=4 * GIB, fixed_bytes=2 * GIB)
    assert admit(16) == 7
    snapshot['memory'][0].update(memory_current_bytes=80 * GIB, headroom_bytes=20 * GIB)
    assert admit(16) == 2
    snapshot['memory'][0].update(memory_current_bytes=88 * GIB, headroom_bytes=12 * GIB)
    with pytest.raises(MemoryError):
        admit(16)


def test_runtime_rejects_oversubscription_and_research_overrides():
    with pytest.raises(ValueError):
        replace(C33RuntimeConfig(), relation_workers=17)
    with pytest.raises(ValueError):
        replace(C33RuntimeConfig(), publication_pending_bytes=50 * GIB)
    with pytest.raises(ValueError):
        replace(C33RuntimeConfig(), internal_threads=2)


def test_fractional_runtime_keeps_one_worker_under_shared_guard_quota():
    runtime = replace(C33RuntimeConfig(), cpu_limit=.5, query_threads=1, replay_workers=1,
                      market_workers=1, relation_workers=1, wave_workers=1, publication_workers=1)
    assert runtime.cpu_limit == .5
    with pytest.raises(ValueError):
        replace(runtime, replay_workers=2)
