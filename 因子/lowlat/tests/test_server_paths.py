from __future__ import annotations

import importlib


def test_defaults_follow_server_environment(monkeypatch, tmp_path) -> None:
    repo_root = tmp_path / "repo"
    output_root = tmp_path / "outputs"
    monkeypatch.setenv("SIRUI_REPO_ROOT", str(repo_root))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(output_root))

    from lowlat import paths

    importlib.reload(paths)

    assert paths.REPO_ROOT == repo_root.resolve()
    assert paths.DEFAULT_SNAPSHOT_SRC == (repo_root / "lv2_snapshot_workspace" / "src").resolve()
    assert paths.DEFAULT_OUTPUT_ROOT == (output_root / "lowlat").resolve()
