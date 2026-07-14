from __future__ import annotations

import importlib


def test_cli_defaults_follow_server_environment(monkeypatch, tmp_path) -> None:
    dataset_root = tmp_path / "dataset"
    output_root = tmp_path / "outputs"
    monkeypatch.setenv("SIRUI_DATASET_ROOT", str(dataset_root))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(output_root))

    from snapshot import cli, io, paths

    importlib.reload(paths)
    importlib.reload(io)
    importlib.reload(cli)
    args = cli.make_parser().parse_args([])

    assert args.dataset_root == str(dataset_root.resolve())
    assert args.output_root == str((output_root / "lv2_snapshot_workspace").resolve())
