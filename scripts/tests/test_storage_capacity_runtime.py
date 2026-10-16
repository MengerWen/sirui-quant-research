import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
import _storage_capacity_runtime as runtime
import sirui_storage_budget as budget
import algobench.prescreen_runtime as publication
from test_storage_capacity import plan, refreshed


@pytest.mark.parametrize("script", ["storage_capacity.py", "verify_storage_capacity_deployment.py"])
def test_isolated_base_python_can_start_control_entrypoints(script):
    result = subprocess.run([sys.executable, "-I", str(ROOT/"scripts"/script), "--help"],
                            capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_missing_budget_refuses_before_any_remote_or_business_call(monkeypatch):
    monkeypatch.setattr(runtime, "installed_policy", lambda: {"account": "wangly"})
    monkeypatch.delenv("SIRUI_STORAGE_PLAN", raising=False)
    def unexpected(*a, **k): raise AssertionError("未声明预算时不能访问远端或启动任务")
    monkeypatch.setattr(runtime, "StorageRuntime", unexpected)
    with pytest.raises(budget.StorageBudgetError, match="必须声明"):
        runtime.prepare_storage(SimpleNamespace(storage_plan=None, storage_read_only=False))


def test_read_only_cannot_reuse_parent_write_token_or_s3_log(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "installed_policy", lambda: {"account": "wangly"})
    monkeypatch.delenv("SIRUI_STORAGE_PLAN", raising=False)
    with pytest.raises(budget.StorageBudgetError, match="系统盘"):
        runtime.prepare_storage(SimpleNamespace(storage_plan=None, storage_read_only=True,
            log=Path("/home/wangly/hdd-store/outputs/sirui/log"), manifest_out=tmp_path / "guard"))


def test_other_account_plan_cannot_reach_reservation(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "installed_policy", lambda: {"account": "wenjie"})
    p = tmp_path / "plan.json"; p.write_text(json.dumps(plan().document))
    with pytest.raises(budget.StorageBudgetError, match="其他账户"):
        runtime.prepare_storage(SimpleNamespace(storage_plan=p, storage_read_only=False))


def test_uninstalled_policy_does_not_silently_accept_budget_declaration(monkeypatch):
    monkeypatch.setattr(runtime, "installed_policy", lambda: None)
    with pytest.raises(budget.StorageBudgetError, match="先安装"):
        runtime.prepare_storage(SimpleNamespace(storage_plan="any", storage_read_only=False))


def test_public_upload_is_stopped_before_transport_when_claim_fails(tmp_path, monkeypatch):
    from contextlib import contextmanager
    monkeypatch.setattr(publication, "installed_policy", lambda: None)
    source = tmp_path / "source"; source.write_bytes(b"result")
    publisher = publication.ObjectPublication(str(tmp_path), "company/bucket")
    calls = []
    @contextmanager
    def denied(path, size):
        calls.append((path, size))
        raise budget.StorageBudgetError("额度不足")
        yield
    monkeypatch.setattr(publication, "publication_claim", denied)
    monkeypatch.setattr(publication.subprocess, "run", lambda *a, **k: pytest.fail("不能上传"))
    monkeypatch.setattr(publication.os, "getuid", lambda: 1007, raising=False)
    monkeypatch.setattr(publication.os, "getgid", lambda: 1007, raising=False)
    with pytest.raises(budget.StorageBudgetError): publisher.upload(source, tmp_path / "remote")
    assert calls == [(tmp_path / "remote", 6)] and source.read_bytes() == b"result"


def test_copy_publication_is_stopped_before_target_changes(tmp_path, monkeypatch):
    from contextlib import contextmanager
    source = tmp_path / "source"; source.write_bytes(b"result")
    target = tmp_path / "target"
    @contextmanager
    def denied(*a):
        raise budget.StorageBudgetError("额度不足")
        yield
    monkeypatch.setattr(publication, "publication_claim", denied)
    with pytest.raises(budget.StorageBudgetError): publication.publish_file(source, target)
    assert source.read_bytes() == b"result" and not target.exists()


def test_real_ledger_checks_actual_closed_file_before_object_transport(tmp_path, monkeypatch):
    ledger = refreshed(tmp_path / "ledger")
    token = ledger.reserve(plan(), owner_pid=123, process_start="test")
    policy = {"account": "wangly", "ledger": str(ledger.path)}
    monkeypatch.setattr(budget, "installed_policy", lambda: policy)
    monkeypatch.setattr(publication, "installed_policy", lambda: None)
    monkeypatch.setenv("SIRUI_STORAGE_LEASE", token)
    monkeypatch.setattr(publication.os, "getuid", lambda: 1007, raising=False)
    monkeypatch.setattr(publication.os, "getgid", lambda: 1007, raising=False)
    calls = []
    class Publisher(publication.ObjectPublication):
        def target(self, path): return "company/bucket/result"
    publisher = Publisher(str(tmp_path), "company/bucket")
    monkeypatch.setattr(publication.subprocess, "run", lambda *a, **k: calls.append(a) or SimpleNamespace(returncode=0))
    source = tmp_path / "source"; source.write_bytes(b"a"*200)
    target = plan().roots[0] / "result"
    publisher.upload(source, target)
    assert ledger.inspect()["allocated_bytes"] == 200 and len(calls) == 1
    source.write_bytes(b"a"*401)
    with pytest.raises(budget.StorageBudgetError): publisher.upload(source, target)
    assert len(calls) == 1 and source.stat().st_size == 401


def test_guard_parser_requires_explicit_storage_mode_options():
    spec = importlib.util.spec_from_file_location("capacity_test_guard", ROOT / "scripts/run_guarded.py")
    module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; spec.loader.exec_module(module)
    args = module._build_parser().parse_args(["--name", "capacity", "--memory-max", "1G",
        "--manifest-out", "guard.path", "--storage-read-only", "--", "true"])
    assert args.storage_read_only and args.storage_plan is None


def test_guard_admission_failure_never_starts_business(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("capacity_admission_guard", ROOT / "scripts/run_guarded.py")
    guard = importlib.util.module_from_spec(spec); sys.modules[spec.name] = guard; spec.loader.exec_module(guard)
    monkeypatch.setenv("SIRUI_SCRATCH_ROOT", str(tmp_path / "scratch"))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(tmp_path / "output"))
    monkeypatch.setattr(guard, "installed_policy", lambda: None)
    monkeypatch.setattr(guard, "_discover_parent_slice", lambda: tmp_path)
    monkeypatch.setattr(guard, "_preflight_parent", lambda *a: {})
    monkeypatch.setattr(guard, "_manifest_base", lambda *a: {})
    monkeypatch.setattr(guard, "_trading_manifest", lambda *a: {})
    def refused(args): raise budget.StorageBudgetError("空间不足")
    monkeypatch.setattr(guard, "prepare_storage", refused)
    monkeypatch.setattr(guard, "_probe_systemd", lambda: pytest.fail("预算拒绝后不能启动 scope"))
    pointer = tmp_path / "guard.path"
    assert guard.main(["--name", "budget-refusal", "--memory-max", "1G", "--trading-window", "off",
        "--manifest-out", str(pointer), "--", "never-executed"]) == 4
    outcome = json.loads(Path(pointer.read_text(encoding="utf-8").strip()).read_text(encoding="utf-8"))
    assert outcome["termination_reason"] == "storage_capacity"


def test_quota_adapter_keeps_personal_and_bucket_spaces_separate(monkeypatch):
    import cleanup_wangly_s3
    class Objects:
        def __init__(self, **kwargs): assert kwargs["bucket"] == "wenjie"
        def account(self):
            return dict(name="wenjie", size=100, details={"quota": {"quota": 1000, "quotatype": "hard"}})
    monkeypatch.setattr(cleanup_wangly_s3, "Objects", Objects)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="/dev/sdi2 100 1000 1000  5 0 0\n"))
    monkeypatch.setattr(runtime.shutil, "disk_usage", lambda p: SimpleNamespace(free=777))
    sample = runtime.quota_snapshot({"account": "wenjie", "alias": "s3"})
    assert sample["system_available_bytes"] == 900*1024 and sample["hot_available_bytes"] == 777
    assert sample["quota_bytes"] == 1000 and sample["used_bytes"] == 100
