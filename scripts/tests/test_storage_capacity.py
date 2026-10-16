import copy
import json
import multiprocessing
from pathlib import Path
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
from sirui_storage_budget import CapacityLedger, StorageBudgetError, StoragePlan, GIB


def plan(task="one", peak=400, **changes):
    d = dict(schema="sirui-storage-plan-v1", account="wangly", task_id=task,
        purpose="空间验收", consumer="测试读取方", expires_when="验收结束", estimate_evidence="固定字节测试",
        roots=[f"/home/wangly/hdd-store/outputs/sirui/storage-tests/{task}"],
        remaining_units=2, retained_bytes_per_unit=100, working_set_bytes=peak-200,
        migration_bytes=0, metadata_bytes=0, system_peak_bytes=0, hot_peak_bytes=0)
    d.update(changes)
    return StoragePlan(d)


def refreshed(path, *, used=100, quota=1000):
    ledger = CapacityLedger(path, "wangly")
    ledger.refresh(used_bytes=used, quota_bytes=quota, system_available_bytes=5*GIB,
                   hot_available_bytes=8*GIB)
    return ledger


def reserve(ledger, p=None):
    return ledger.reserve(p or plan(), owner_pid=123, process_start="identity")


def test_full_period_and_other_tasks_share_one_capacity(tmp_path):
    ledger = refreshed(tmp_path / "ledger.sqlite3")
    first = reserve(ledger)
    with pytest.raises(StorageBudgetError, match="全期峰值"):
        reserve(CapacityLedger(ledger.path, "wangly"), plan("two"))
    ledger.close(first)
    assert reserve(ledger, plan("two"))


@pytest.mark.parametrize("mutation", [
    {"remaining_units": -1}, {"metadata_bytes": True}, {"migration_bytes": 1.5},
    {"purpose": ""}, {"consumer": ""}, {"estimate_evidence": ""},
    {"roots": ["/home/wenjie/hdd-store/outputs/sirui/tests/a"]},
    {"roots": ["/home/wangly/hdd-store/outputs/sirui"]},
    {"roots": ["/home/wangly/hdd-store/outputs/sirui/tests/../a"]},
    {"remaining_units": 2**63},
])
def test_invalid_scope_or_budget_refuses_admission(mutation):
    with pytest.raises(StorageBudgetError):
        plan(**mutation)


def test_retained_growth_migration_and_working_set_all_count(tmp_path):
    ledger = refreshed(tmp_path / "db")
    p = plan(remaining_units=3, retained_bytes_per_unit=150, migration_bytes=100, metadata_bytes=1)
    assert p.peak_bytes == 751
    with pytest.raises(StorageBudgetError): reserve(ledger, p)


def test_actual_bytes_are_rejected_before_the_external_write(tmp_path):
    ledger = refreshed(tmp_path / "db")
    token = reserve(ledger)
    path = plan().roots[0] / "first"
    nonce = ledger.begin_write(token, path, 350)
    ledger.finish_write(token, path, nonce)
    with pytest.raises(StorageBudgetError, match="实际输出"):
        ledger.begin_write(token, path.with_name("second"), 51)
    assert ledger.inspect()["allocated_bytes"] == 350
    nonce = ledger.begin_write(token, path, 200)
    ledger.finish_write(token, path, nonce)
    assert ledger.inspect()["allocated_bytes"] == 350


def test_uncertain_upload_is_charged_and_cannot_be_silently_retried(tmp_path):
    ledger = refreshed(tmp_path / "db")
    token = reserve(ledger); path = plan().roots[0] / "uncertain"
    ledger.begin_write(token, path, 250)
    assert ledger.inspect()["allocated_bytes"] == 250
    with pytest.raises(StorageBudgetError, match="未确认"):
        ledger.begin_write(token, path, 250)
    with pytest.raises(StorageBudgetError): ledger.confirm_absent(path)
    with pytest.raises(StorageBudgetError): ledger.reconcile_absent(path, verify_absent=lambda p: True)
    ledger.close(token)
    ledger.reconcile_absent(path, verify_absent=lambda p: True)
    assert ledger.inspect()["allocated_bytes"] == 0
    token = reserve(ledger)
    assert ledger.begin_write(token, path, 250)


def test_closed_lease_releases_unspent_space_but_keeps_retained_charge(tmp_path):
    ledger = refreshed(tmp_path / "db"); token = reserve(ledger)
    nonce = ledger.begin_write(token, plan().roots[0] / "result", 200)
    ledger.finish_write(token, plan().roots[0] / "result", nonce)
    ledger.close(token)
    snapshot = ledger.inspect()
    assert snapshot["allocated_bytes"] == 200 and snapshot["outstanding_bytes"] == 0
    with pytest.raises(StorageBudgetError): ledger.begin_write(token, plan().roots[0] / "other", 1)


def test_stale_accounting_does_not_lose_known_writes_or_external_growth(tmp_path):
    ledger = refreshed(tmp_path / "db"); token = reserve(ledger)
    ledger.begin_write(token, plan().roots[0] / "pending", 200)
    ledger.refresh(used_bytes=250, quota_bytes=1000, system_available_bytes=5*GIB, hot_available_bytes=8*GIB)
    assert ledger.inspect()["effective_used_bytes"] == 450
    with pytest.raises(StorageBudgetError): reserve(ledger, plan("two"))


def test_expired_heartbeat_keeps_reservation_after_guard_disappears(tmp_path, monkeypatch):
    ledger = refreshed(tmp_path / "db"); token = reserve(ledger)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 100)
    ledger.refresh(used_bytes=100, quota_bytes=1000, system_available_bytes=5*GIB, hot_available_bytes=8*GIB)
    with pytest.raises(StorageBudgetError, match="有效空间租约"):
        ledger.begin_write(token, plan().roots[0] / "result", 1)
    with pytest.raises(StorageBudgetError): reserve(ledger, plan("other"))


def test_orphan_reconciliation_requires_dead_identity_and_empty_recorded_scope(tmp_path):
    ledger = refreshed(tmp_path / "db"); token = reserve(ledger)
    with pytest.raises(StorageBudgetError):
        ledger.reconcile_dead(token, owner_is_live=lambda *a: False, scope_is_empty=lambda p: True)
    ledger.heartbeat(token, scope="/sys/fs/cgroup/task")
    for live, empty in [(True, True), (False, False)]:
        with pytest.raises(StorageBudgetError):
            ledger.reconcile_dead(token, owner_is_live=lambda *a: live, scope_is_empty=lambda p: empty)
    ledger.reconcile_dead(token, owner_is_live=lambda *a: False, scope_is_empty=lambda p: True)
    assert ledger.inspect()["active_leases"] == 0


def test_live_quota_or_system_pressure_blocks_further_publication(tmp_path):
    ledger = refreshed(tmp_path / "db"); token = reserve(ledger)
    ledger.refresh(used_bytes=700, quota_bytes=1000, system_available_bytes=5*GIB, hot_available_bytes=8*GIB)
    with pytest.raises(StorageBudgetError, match="安全余量"): ledger.heartbeat(token)
    with pytest.raises(StorageBudgetError): ledger.begin_write(token, plan().roots[0] / "result", 1)


def test_cross_task_path_and_account_are_rejected(tmp_path):
    ledger = refreshed(tmp_path / "db"); token = reserve(ledger)
    with pytest.raises(StorageBudgetError, match="白名单"):
        ledger.begin_write(token, plan("other").roots[0] / "file", 1)
    with pytest.raises(StorageBudgetError, match="其他账户"):
        CapacityLedger(ledger.path, "wenjie")
    with pytest.raises(StorageBudgetError, match="重叠"):
        reserve(ledger, plan(peak=200))


def _compete(db, name, gate, queue):
    ledger = CapacityLedger(db, "wangly")
    gate.wait(15)
    try:
        token = reserve(ledger, plan(name))
        queue.put(("accepted", token))
    except StorageBudgetError:
        queue.put(("rejected", None))


def test_two_real_processes_cannot_both_reserve_the_same_free_bytes(tmp_path):
    ledger = refreshed(tmp_path / "db")
    ctx = multiprocessing.get_context("spawn"); gate = ctx.Event(); queue = ctx.Queue()
    jobs = [ctx.Process(target=_compete, args=(str(ledger.path), str(i), gate, queue)) for i in range(2)]
    for job in jobs: job.start()
    gate.set()
    results = [queue.get(timeout=30)[0] for _ in jobs]
    for job in jobs:
        job.join(30)
        assert job.exitcode == 0
    assert sorted(results) == ["accepted", "rejected"]
    assert ledger.inspect()["active_leases"] == 1
