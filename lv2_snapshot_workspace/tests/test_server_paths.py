from __future__ import annotations

import importlib
from pathlib import Path

import pytest


def test_defaults_follow_server_environment(monkeypatch, tmp_path) -> None:
    repo_root = tmp_path / "repo"
    output_root = tmp_path / "outputs"
    scratch_root = tmp_path / "scratch"
    monkeypatch.setenv("SIRUI_REPO_ROOT", str(repo_root))
    monkeypatch.setenv("SIRUI_DB_LOGIN_PATH", "l2")
    monkeypatch.setenv("SIRUI_DB_NAME", "l2")
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(output_root))
    monkeypatch.setenv("SIRUI_SCRATCH_ROOT", str(scratch_root))
    monkeypatch.setenv("SIRUI_CPU_QUOTA", "16")
    monkeypatch.setenv("SIRUI_MEM_QUOTA_GIB", "128")

    from snapshot import paths

    importlib.reload(paths)

    assert paths.REPO_ROOT == repo_root.resolve()
    assert paths.PROJECT_ROOT == (repo_root / "lv2_snapshot_workspace").resolve()
    assert paths.DEFAULT_OUTPUT_ROOT == (output_root / "lv2_snapshot_workspace").resolve()
    assert paths.DEFAULT_SCRATCH_ROOT == (scratch_root / "lv2_snapshot_workspace").resolve()
    assert paths.DB_LOGIN_PATH == "l2"
    assert paths.DB_NAME == "l2"
    assert paths.CPU_QUOTA == 16
    assert paths.MEM_QUOTA_GIB == 128


@pytest.mark.parametrize("name", ["SIRUI_CPU_QUOTA", "SIRUI_MEM_QUOTA_GIB"])
def test_resource_quota_must_be_positive(monkeypatch, name) -> None:
    monkeypatch.setenv(name, "0")
    from snapshot import paths

    with pytest.raises(ValueError, match=name):
        importlib.reload(paths)
    monkeypatch.delenv(name)
    importlib.reload(paths)


def test_server_env_declares_quotas_without_machine_probes() -> None:
    script = Path(__file__).resolve().parents[2] / "scripts" / "server-env.sh"
    text = script.read_text(encoding="utf-8")

    assert "SIRUI_CPU_QUOTA" in text
    assert "SIRUI_MEM_QUOTA_GIB" in text
    assert "/home/wenjie/hdd-store/scratch/sirui" in text
    assert "nproc" not in text
    assert "free " not in text
