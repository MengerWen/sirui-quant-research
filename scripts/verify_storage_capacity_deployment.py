"""在已安装策略的账户上验证真实发布、启动拒绝与并发预留。"""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.durable_control import durable_json
from algobench.prescreen_runtime import ObjectPublication
from sirui_storage_budget import CapacityLedger, StoragePlan, StorageBudgetError, installed_policy
from _storage_capacity_runtime import process_start
from cleanup_wangly_s3 import Objects


def test_plan(account, root, peak, task):
    return StoragePlan(dict(schema="sirui-storage-plan-v1", account=account, task_id=task,
        purpose="部署空间验收", consumer="部署验收器", expires_when="验收结束", estimate_evidence="固定合成文件及现场剩余容量",
        roots=[str(root)], remaining_units=1, retained_bytes_per_unit=peak,
        working_set_bytes=0, migration_bytes=0, metadata_bytes=0, system_peak_bytes=0, hot_peak_bytes=0))


def _race(ledger_path, account, root, peak, start, finish, queue):
    ledger = CapacityLedger(ledger_path, account)
    start.wait(20)
    token = None
    try:
        token = ledger.reserve(test_plan(account, root, peak, uuid4().hex),
            owner_pid=os.getpid(), process_start=process_start(os.getpid()))
        queue.put("accepted")
    except StorageBudgetError:
        queue.put("rejected")
    finally:
        finish.wait(30)
        if token:
            ledger.close(token)


def verify(root, control):
    started = time.perf_counter()
    policy = installed_policy()
    if policy is None or not os.environ.get("SIRUI_STORAGE_LEASE"):
        raise StorageBudgetError("真实部署验收必须使用已预留空间的标准 guard")
    account = policy["account"]
    mount = Path("/home") / account / "hdd-store"
    root.relative_to(mount)
    control.relative_to(Path.home())
    control.mkdir(parents=True, exist_ok=True)
    publisher = ObjectPublication(str(mount), policy["publication_prefix"])
    objects = Objects(alias=policy["alias"], bucket=account)
    ledger = CapacityLedger(policy["ledger"], account)
    checks = {}
    with tempfile.TemporaryDirectory(prefix=f"{account}-storage-live-", dir="/tmp") as temp:
        source = Path(temp) / "payload.bin"
        payload = os.urandom(1024); source.write_bytes(payload)
        normal = root / "normal.bin"
        if not objects.absent(normal.relative_to(mount).as_posix()):
            raise StorageBudgetError("部署探针键已经存在")
        publisher.upload(source, normal)
        assert publisher.readback_sha256(normal) == hashlib.sha256(payload).hexdigest()
        objects.delete(objects.head(normal.relative_to(mount).as_posix()))
        checks["normal_put_readback_delete"] = objects.absent(normal.relative_to(mount).as_posix())
        active = next(r for r in ledger.inspect()["leases"] if r["token"] == os.environ["SIRUI_STORAGE_LEASE"])
        source.write_bytes(b"x"*(active["peak"]+1))
        oversized = root / "oversized.bin"
        try:
            publisher.upload(source, oversized)
        except StorageBudgetError:
            checks["actual_bytes_rejected_before_upload"] = objects.absent(oversized.relative_to(mount).as_posix())
        else:
            raise AssertionError("超预算对象未被拒绝")
        source.write_bytes(payload)
        token = os.environ.pop("SIRUI_STORAGE_LEASE")
        try:
            try:
                publisher.upload(source, root / "unleased.bin")
            except StorageBudgetError:
                checks["unleased_publication_rejected"] = objects.absent((root / "unleased.bin").relative_to(mount).as_posix())
            else:
                raise AssertionError("无租约对象未被拒绝")
        finally:
            os.environ["SIRUI_STORAGE_LEASE"] = token

    snapshot = ledger.inspect()
    free = snapshot["sample"]["quota"] - snapshot["sample"]["reserve"] - snapshot["effective_used_bytes"] - snapshot["outstanding_bytes"]
    assert free > 10000
    peak = free*3//5
    context = multiprocessing.get_context("spawn")
    start, finish, queue = context.Event(), context.Event(), context.Queue()
    race_root = mount / "outputs/sirui/storage-reservation-tests" / uuid4().hex
    jobs = [context.Process(target=_race, args=(policy["ledger"], account, race_root/str(i), peak, start, finish, queue)) for i in range(2)]
    for job in jobs: job.start()
    start.set()
    try:
        results = [queue.get(timeout=30) for _ in jobs]
        assert sorted(results) == ["accepted", "rejected"], results
    finally:
        finish.set()
        for job in jobs: job.join(30)
    assert all(job.exitcode == 0 for job in jobs)
    checks["real_process_reservation_race"] = True

    impossible = test_plan(account, race_root / "impossible", snapshot["sample"]["quota"]*2, "impossible")
    path = control / "impossible-plan.json"
    durable_json(path, impossible.document)
    env = dict(os.environ); env.pop("SIRUI_STORAGE_PLAN", None)
    for name, extra in (("missing", []), ("full-period", ["--storage-plan", str(path)])):
        marker = control / (name+"-business-started")
        command = [sys.executable, "-I", str(ROOT/"scripts/run_guarded.py"), "--name", "storage-"+name,
            "--memory-max", "64M", "--cpu-quota", "100%", "--lock-name", "storage-"+name,
            "--manifest-out", str(control/(name+".guard.path")), *extra, "--", sys.executable, "-I", "-c",
            "from pathlib import Path;Path("+repr(str(marker))+").write_text('unexpected')"]
        outcome = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=45)
        (control/(name+".stdout")).write_bytes(outcome.stdout)
        (control/(name+".stderr")).write_bytes(outcome.stderr)
        assert outcome.returncode == 4 and not marker.exists(), (name, outcome.returncode)
        checks[name+"_guard_rejected_before_business"] = True
    assert all(checks.values())
    result = dict(account=account, uid=os.getuid(), checks=checks, all_passed=True,
        wall_seconds=time.perf_counter()-started, competing_reservation_bytes=peak,
        used_doris=False, scoring_calls=0, training_calls=0, synthetic_uploaded_bytes=1024,
        synthetic_objects_remaining=0, revision=subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip())
    durable_json(control/"result.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--control", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.root, args.control), ensure_ascii=False))


if __name__ == "__main__":
    main()
