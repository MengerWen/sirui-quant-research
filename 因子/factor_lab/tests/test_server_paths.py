from __future__ import annotations

from factor_lab.config import load_config


def test_config_expands_server_environment(monkeypatch, tmp_path) -> None:
    output_root = tmp_path / "outputs"
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(output_root))

    config_path = tmp_path / "server.yaml"
    config_path.write_text(
        "\n".join(
            [
                'snapshot_root: "${SIRUI_OUTPUT_ROOT}/lv2_snapshot_workspace/snapshots"',
                'output_root: "${SIRUI_OUTPUT_ROOT}/factor_lab"',
                'price_scale: 10000',
                'market: "SZ"',
                'universe: ["000001"]',
                'dates: []',
                'factor: "OFI_L1"',
                'grids:',
                '  delta_s: [1]',
                '  W_s: [10]',
                '  h_s: [10]',
            ]
        ),
        encoding="utf-8",
    )

    cfg = load_config(config_path)

    assert cfg.snapshot_root == (output_root / "lv2_snapshot_workspace" / "snapshots").resolve()
    assert cfg.output_root == (output_root / "factor_lab").resolve()
