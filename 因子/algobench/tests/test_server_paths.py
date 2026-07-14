from __future__ import annotations

from algobench.config import load_config
from algobench.paths import ALGOBENCH_ROOT, resolve_path


def test_resolve_path_expands_environment_variables(monkeypatch, tmp_path) -> None:
    dataset_root = tmp_path / "dataset"
    monkeypatch.setenv("SIRUI_DATASET_ROOT", str(dataset_root))

    assert resolve_path("${SIRUI_DATASET_ROOT}") == dataset_root.resolve()


def test_default_config_uses_server_roots(monkeypatch, tmp_path) -> None:
    dataset_root = tmp_path / "dataset"
    output_root = tmp_path / "outputs"
    monkeypatch.setenv("SIRUI_DATASET_ROOT", str(dataset_root))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(output_root))

    cfg = load_config(ALGOBENCH_ROOT / "configs" / "default.yaml")

    assert cfg.dataset_root == dataset_root.resolve()
    assert cfg.output_root == (output_root / "algobench").resolve()
