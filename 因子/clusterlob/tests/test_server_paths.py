from __future__ import annotations

from clusterlob.config import load_config


def test_config_expands_server_environment(monkeypatch, tmp_path) -> None:
    dataset_root = tmp_path / "dataset"
    repo_root = tmp_path / "repo"
    output_root = tmp_path / "outputs"
    monkeypatch.setenv("SIRUI_DATASET_ROOT", str(dataset_root))
    monkeypatch.setenv("SIRUI_REPO_ROOT", str(repo_root))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(output_root))

    config_path = tmp_path / "server.yaml"
    config_path.write_text(
        "\n".join(
            [
                'raw_root: "${SIRUI_DATASET_ROOT}"',
                'snapshot_engine_root: "${SIRUI_REPO_ROOT}/lv2_snapshot_workspace"',
                'output_root: "${SIRUI_OUTPUT_ROOT}/clusterlob"',
                'run_name: "server"',
                'market: "SZ"',
                'price_scale: 10000',
                'universe: ["000001"]',
                'train_dates: []',
                'test_dates: []',
                'cluster:',
                '  k: 3',
                '  window: 100',
                '  min_window: 100',
                'bucket_minutes: 30',
                'event_types_for_cluster: ["L", "U"]',
                'returns_price: "mid"',
                'cache_prepared: false',
                'save: false',
            ]
        ),
        encoding="utf-8",
    )

    cfg = load_config(config_path)

    assert cfg.raw_root == dataset_root.resolve()
    assert cfg.snapshot_engine_root == (repo_root / "lv2_snapshot_workspace").resolve()
    assert cfg.output_root == (output_root / "clusterlob").resolve()
