import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from resume_open5m_raw_bank import guarded_command, execute_stage, storage_probe, StorageUnavailable


def test_recovery_keeps_resource_lock_and_moves_control_files(tmp_path):
    original = ["python", "scripts/run_guarded.py", "--memory-max", "100G", "--lock-name", "heavy_task",
                "--name", "old", "--manifest-out", "bucket/pointer", "--log", "bucket/log", "--",
                "python", "scripts/run_open5m_raw_bank.py", "--output-root", "bucket/output"]
    command = guarded_command(original, tmp_path, tmp_path/"guard.py", stage="business")
    assert command[command.index("--manifest-out")+1] == str(tmp_path/"business_guard.path")
    assert command[command.index("--log")+1] == str(tmp_path/"business.log")
    assert command[command.index("--evidence-root")+1] == str(tmp_path/"guard-evidence")
    assert command[command.index("--lock-name")+1] == "heavy_task"
    assert command[command.index("--output-root")+1] == "bucket/output"
    assert command[-1] == "--resume"
    assert "--resume" not in original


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
