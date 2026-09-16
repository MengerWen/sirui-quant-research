import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from resume_open5m_raw_bank import (
    cleanup_acceptance_bytes, guarded_command, execute_stage, storage_probe,
    StorageUnavailable,
)


@pytest.mark.parametrize("source_memory_max", ["100G", "110000000000", "123480309760"])
def test_recovery_keeps_resource_lock_and_moves_control_files(tmp_path, source_memory_max):
    original = ["python", "scripts/run_guarded.py", "--memory-max", source_memory_max, "--lock-name", "heavy_task",
                "--name", "old", "--manifest-out", "bucket/pointer", "--log", "bucket/log", "--",
                "python", "scripts/run_open5m_raw_bank.py", "--output-root", "bucket/output"]
    command = guarded_command(original, tmp_path, tmp_path/"guard.py", stage="business")
    assert command[command.index("--manifest-out")+1] == str(tmp_path/"business_guard.path")
    assert command[command.index("--log")+1] == str(tmp_path/"business.log")
    assert command[command.index("--evidence-root")+1] == str(tmp_path/"guard-evidence")
    assert command[command.index("--lock-name")+1] == "heavy_task"
    assert command[command.index("--memory-max")+1] == "123480309760"
    assert command[command.index("--memory-swap-max")+1] == "0"
    assert command[command.index("--cpu-quota")+1] == "1600%"
    assert command[command.index("--output-root")+1] == "bucket/output"
    assert command[-1] == "--resume"
    assert "--resume" not in original


def test_business_recovery_uses_fixed_sixteen_worker_schedule(tmp_path):
    original = ["python", "scripts/run_guarded.py", "--memory-max", "100G",
                "--lock-name", "heavy_task", "--name", "old", "--manifest-out", "pointer",
                "--log", "log", "--", "python", "scripts/run_open5m_raw_bank.py",
                "--output-root", "bucket/output", "--extract-workers", "8",
                "--compute-workers", "16", "--publication-workers", "16"]
    command = guarded_command(original, tmp_path, tmp_path/"guard.py", stage="business")
    assert command[command.index("--extract-workers")+1] == "8"
    assert command[command.index("--compute-workers")+1] == "16"
    assert command[command.index("--publication-workers")+1] == "8"
    assert command[command.index("--audit-workers")+1] == "8"
    assert command[command.index("--compute-queue-depth")+1] == "24"
    assert command[command.index("--materialized-day-limit")+1] == "2"
    assert command[command.index("--compute-ramp-initial-workers")+1] == "16"
    assert command[command.index("--prefetch-queue-depth")+1] == "2"
    assert command[command.index("--day-callback-cpu-tokens")+1] == "0"
    assert command[command.index("--parser-threads")+1] == "1"
    assert "--overlap-day-callbacks" in command
    assert command[command.index("--memory-high-watermark-gib")+1] == "88"
    assert command[command.index("--memory-resume-watermark-gib")+1] == "80"
    assert "--streaming-dispatch-after-extraction" in command


def test_set_option_relocates_existing_or_missing_intermediate_path():
    from resume_open5m_raw_bank import set_option

    command = ["python", "runner.py", "--scratch-root", "old"]
    set_option(command, "--scratch-root", "/tmp/run/scratch")
    set_option(command, "--audit-retention-outbox", "/tmp/run/outbox")
    assert command[command.index("--scratch-root") + 1] == "/tmp/run/scratch"
    assert command[command.index("--audit-retention-outbox") + 1] == "/tmp/run/outbox"
    assert command.count("--scratch-root") == command.count("--audit-retention-outbox") == 1


def test_production_root_has_unambiguous_sirui_output_root(tmp_path):
    root = tmp_path / "outputs" / "sirui" / "old-factor-bank" / "run"
    assert root.parent.name == "old-factor-bank"
    assert root.parent.parent == tmp_path / "outputs" / "sirui"


def test_production_environment_fixes_cpu_memory_and_native_threads(tmp_path):
    from resume_open5m_raw_bank import production_environment
    inherited = {"SIRUI_CPU_QUOTA": "8", "SIRUI_MEM_QUOTA_GIB": "128", "SAFE_SETTING": "keep"}
    env = production_environment(tmp_path / "repo", tmp_path / "output", tmp_path / "hot", environ=inherited)
    assert env["SIRUI_CPU_QUOTA"] == "16"
    assert env["SIRUI_MEM_QUOTA_GIB"] == "115"
    assert env["SAFE_SETTING"] == "keep"
    for name in ("NUMBA_NUM_THREADS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                 "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "BLIS_NUM_THREADS"):
        assert env[name] == "1"
    assert env["SIRUI_PROGRESS_HOT_ROOT"] == str(tmp_path / "hot/progress")
    assert inherited == {"SIRUI_CPU_QUOTA": "8", "SIRUI_MEM_QUOTA_GIB": "128", "SAFE_SETTING": "keep"}


def test_failed_business_preserves_exit_code_and_error_locally(tmp_path):
    status = {}
    with pytest.raises(RuntimeError, match="退出码"):
        execute_stage([sys.executable, "-c", "raise OSError('bucket quota exceeded')"],
            stage="business", repo=tmp_path, env=os.environ.copy(), control=tmp_path, status=status)
    saved = json.loads((tmp_path/"production_status.json").read_text())
    assert saved["business_exit_code"] == 1
    assert "bucket quota exceeded" in (tmp_path/"business_launcher.log").read_text()


def test_failed_quota_probe_has_durable_local_reason(tmp_path):
    mount = tmp_path/"mount"
    output = mount/"output"
    business = ["--object-publication-mount", str(mount), "--output-root", str(output),
                "--object-publication-prefix", "quota/wenjie"]
    def fail(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, json.dumps(dict(error=dict(cause=dict(error=dict(
            Code="XMinioAdminBucketQuotaExceeded"))))).encode(), b"")
    with pytest.raises(StorageUnavailable, match="QuotaExceeded"):
        storage_probe(business, tmp_path, runner=fail)
    saved = json.loads((tmp_path/"storage_probe.json").read_text())
    assert saved["error_codes"] == ["XMinioAdminBucketQuotaExceeded"]
    assert saved["status"] == "failed"


def test_cleanup_acceptance_falls_back_to_object_client_on_fuse_permission_error(tmp_path):
    mount = tmp_path / "mount"
    path = mount / "outputs" / "acceptance.json"
    business = ["--object-publication-mount", str(mount),
                "--object-publication-prefix", "quota/wenjie"]
    payload = b'{"passed":true}'

    def denied(_):
        raise PermissionError("stale FUSE ownership")

    def object_read(argv, **kwargs):
        assert argv == ["mc", "cat", "quota/wenjie/outputs/acceptance.json"]
        return subprocess.CompletedProcess(argv, 0, payload, b"")

    actual, source = cleanup_acceptance_bytes(
        path, business, runner=object_read, reader=denied)
    assert actual == payload
    assert source["read_via"] == "object_client"


def test_cleanup_controller_stops_batch_on_first_failed_day(tmp_path, monkeypatch):
    import retire_open5m_raw_bank_audits as cleanup

    run_root = tmp_path / "run"
    run_root.mkdir()
    days = ["2024-01-02", "2024-01-03", "2024-01-04"]
    (run_root / "run_identity.json").write_text(json.dumps({"dates": days}))
    inventory = {
        "schema_version": "raw-bank-retention-inventory-v1",
        "estimated_delete_files": 3, "estimated_delete_bytes": 30,
        "estimated_long_term_delete_files": 0, "estimated_long_term_delete_bytes": 0,
        "days": [{"date": day, "state": "details_ready"} for day in days],
    }
    monkeypatch.setattr(cleanup, "build_retention_inventory", lambda *a, **k: inventory)
    monkeypatch.setattr(cleanup, "_persistent_filesystem", lambda path: "ext4")
    monkeypatch.setattr(cleanup, "_published_exists", lambda *a: False)
    monkeypatch.setattr(cleanup, "_read_manifest", lambda root, day, token: {
        "date": day, "factor_window_token": token, "pending_calibration_count": 0,
    })
    calls = []

    def retire(root, manifest, **kwargs):
        calls.append(manifest["date"])
        raise ValueError("identity drift")

    monkeypatch.setattr(cleanup, "retire_day", retire)
    args = SimpleNamespace(
        run_root=run_root, outbox_root=tmp_path / "outbox",
        inventory_path=tmp_path / "inventory.json", status_path=tmp_path / "status.json",
        mode="release", start=None, end=None, window_token="win_0930_0935",
        object_publication_mount=tmp_path, object_publication_prefix="company/bucket",
        allow_pending_publication=True, workers=1, limit=0,
        outbox_hard_limit_bytes=1024,
        prepare_workers=1, native_threads=1, io_workers=1, stop_request=None,
        control_publication_root=None, prepare_only=False,
        memory_admission_bytes=92 * 1024**3, prepare_memory_bytes=4 * 1024**3,
    )
    with pytest.raises(ValueError, match="identity drift"):
        cleanup.run(args)
    assert calls == [days[0]]
    status = json.loads(args.status_path.read_text())
    assert status["status"] == "failed" and status["current_date"] == days[0]


def test_tmpfs_requires_remote_commit_before_release(tmp_path, monkeypatch):
    import retire_open5m_raw_bank_audits as cleanup
    monkeypatch.setattr(cleanup, "_persistent_filesystem", lambda path: "tmpfs")
    args = SimpleNamespace(outbox_root=tmp_path / "outbox", allow_pending_publication=True)
    with pytest.raises(ValueError, match="verified remote publication"):
        cleanup.run(args)


def test_cpu_admission_accounts_for_native_threads(tmp_path, monkeypatch):
    import retire_open5m_raw_bank_audits as cleanup
    monkeypatch.setattr(cleanup, "_persistent_filesystem", lambda path: "tmpfs")
    args = SimpleNamespace(outbox_root=tmp_path / "outbox", allow_pending_publication=False,
                           workers=16, prepare_workers=8, native_threads=2)
    with pytest.raises(ValueError, match="16-core budget"):
        cleanup.run(args)


def test_cleanup_all_mode_skips_dates_without_production_artifacts():
    import retire_open5m_raw_bank_audits as cleanup

    inventory = {"days": [
        {"date": "2024-11-28", "state": "details_ready"},
        {"date": "2024-11-29", "state": "missing"},
        {"date": "2024-12-02", "state": "missing"},
    ]}

    assert cleanup._selected_rows(inventory, "all") == [inventory["days"][0]]


def test_publication_inventories_only_days_with_committed_v2_results(tmp_path, monkeypatch):
    import hashlib
    import retire_open5m_raw_bank_audits as cleanup
    run_root = tmp_path / "run"
    run_root.mkdir()
    (run_root / "run_identity.json").write_text(json.dumps({"dates": ["2024-01-02", "2024-08-01"]}))
    outbox = tmp_path / "outbox" / "committed"
    outbox.mkdir(parents=True)
    payload = json.dumps({"schema_version": cleanup.SCHEMA, "date": "2024-01-02"}).encode()
    (outbox / "retention.json").write_bytes(payload)
    (outbox / "local_commit.json").write_text(json.dumps({"receipt_sha256": hashlib.sha256(payload).hexdigest()}))
    seen = []
    def inventory(root, dates, **kwargs):
        seen.extend(dates)
        return {"days": []}
    monkeypatch.setattr(cleanup, "build_retention_inventory", inventory)
    monkeypatch.setattr(cleanup, "_persistent_filesystem", lambda path: "tmpfs")
    args = SimpleNamespace(run_root=run_root, outbox_root=outbox.parent,
                           inventory_path=tmp_path / "inventory.json", status_path=tmp_path / "status.json",
                           mode="publish", start=None, end=None, window_token="win_0930_0935",
                           object_publication_mount=tmp_path, object_publication_prefix="company/bucket",
                           allow_pending_publication=False, workers=16, prepare_workers=4, native_threads=1,
                           io_workers=8, limit=0, stop_request=None, control_publication_root=None,
                           memory_admission_bytes=92 * 1024**3, prepare_memory_bytes=4 * 1024**3,
                           outbox_hard_limit_bytes=16 * 1024**3)
    assert cleanup.run(args) == 0
    assert seen == ["2024-01-02"]
