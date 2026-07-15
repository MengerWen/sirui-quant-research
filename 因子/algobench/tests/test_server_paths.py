from __future__ import annotations

from algobench.config import load_config
from algobench.paths import ALGOBENCH_ROOT, resolve_path


def test_resolve_path_expands_environment_variables(monkeypatch, tmp_path) -> None:
    repo_root = tmp_path / "repo"
    output_root = tmp_path / "outputs"
    monkeypatch.setenv("SIRUI_REPO_ROOT", str(repo_root))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(output_root))

    assert resolve_path("${SIRUI_REPO_ROOT}") == repo_root.resolve()
    assert resolve_path("${SIRUI_OUTPUT_ROOT}") == output_root.resolve()


def test_default_config_uses_server_roots(monkeypatch, tmp_path) -> None:
    output_root = tmp_path / "outputs"
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(output_root))

    cfg = load_config(ALGOBENCH_ROOT / "configs" / "default.yaml")

    assert cfg.output_root == (output_root / "algobench").resolve()
