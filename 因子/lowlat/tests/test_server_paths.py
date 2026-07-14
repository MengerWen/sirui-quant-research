from __future__ import annotations

import importlib


def test_defaults_follow_server_environment(monkeypatch, tmp_path) -> None:
    dataset_root = tmp_path / "dataset"
    output_root = tmp_path / "outputs"
    monkeypatch.setenv("SIRUI_DATASET_ROOT", str(dataset_root))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(output_root))

    from lowlat import paths

    importlib.reload(paths)

    assert paths.DEFAULT_DATASET_ROOT == dataset_root.resolve()
    assert paths.DEFAULT_OUTPUT_ROOT == (output_root / "lowlat").resolve()
