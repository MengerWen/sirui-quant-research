from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from algobench.attention_parallel import resolve_attention_concurrency, run_attention_panel_parallel
from algobench.config import load_config
from algobench.paths import attention_panel_shard_path
from test_attention_panel import CODES, DATES, _install_doris_reader, _write_reference_cache


@pytest.fixture()
def parallel_cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repository = Path(__file__).resolve().parents[3]
    monkeypatch.setenv("SIRUI_REPO_ROOT", str(repository))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(tmp_path / "server_outputs"))
    base = load_config("configs/attention13_m202507.yaml")
    raw = yaml.safe_load(base.path.read_text(encoding="utf-8"))
    output_root = tmp_path / "outputs"
    raw["paths"].update(
        {
            "output_root": str(output_root),
            "lowlat_src": str(base.lowlat_src),
            "snapshot_src": str(base.snapshot_src),
        }
    )
    raw["evaluation"]["periods"] = {"m202507": [DATES[0], DATES[1]]}
    config_path = tmp_path / "attention_parallel.yaml"
    config_path.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    _write_reference_cache(output_root)
    _install_doris_reader(monkeypatch)
    return cfg


def test_workers_resolve_from_config_and_cli_override(parallel_cfg):
    assert resolve_attention_concurrency(parallel_cfg) == 4
    assert resolve_attention_concurrency(parallel_cfg, override=2) == 2
    with pytest.raises(ValueError, match="positive"):
        resolve_attention_concurrency(parallel_cfg, override=0)


def test_multi_worker_shards_are_byte_identical_to_single_worker(parallel_cfg):
    cfg = parallel_cfg
    serial = run_attention_panel_parallel(cfg, dates=DATES, workers=1, force=True)
    assert serial.processed_dates == DATES
    assert serial.failed_dates == ()
    scheduler_manifest = (
        cfg.output_root
        / "attention"
        / f"scheduler_{DATES[0]}_{DATES[-1]}.jsonl"
    )
    scheduler_header = json.loads(
        scheduler_manifest.read_text(encoding="utf-8").splitlines()[0]
    )
    assert scheduler_header["compute_workers"] == 8
    assert scheduler_header["parser_threads_per_stream"] == 8
    for manifest in serial.manifests:
        timing = manifest["stock_day_factor_timing_seconds"]
        assert timing["count"] == len(CODES)
        assert 0 <= timing["p50"] <= timing["p90"] <= timing["p99"] <= timing["max"]
    serial_bytes = {
        day: attention_panel_shard_path(cfg.output_root, day).read_bytes() for day in DATES
    }

    parallel = run_attention_panel_parallel(cfg, dates=DATES, workers=2)
    assert parallel.skipped_dates == DATES
    assert parallel.failed_dates == ()
    parallel_bytes = {
        day: attention_panel_shard_path(cfg.output_root, day).read_bytes() for day in DATES
    }
    assert parallel_bytes == serial_bytes

    sresp = run_attention_panel_parallel(
        cfg,
        dates=DATES,
        workers=1,
        force=True,
        benchmark_sresp=True,
    )
    assert all(manifest["benchmark_sresp"] is True for manifest in sresp.manifests)
    assert {
        day: attention_panel_shard_path(cfg.output_root, day).read_bytes() for day in DATES
    } == serial_bytes


def test_sresp_benchmark_cannot_reuse_cached_shards(parallel_cfg):
    with pytest.raises(ValueError, match="force=True"):
        run_attention_panel_parallel(
            parallel_cfg,
            dates=DATES,
            workers=1,
            benchmark_sresp=True,
        )


def test_one_day_failure_does_not_cancel_other_dates(
    parallel_cfg,
):
    cfg = parallel_cfg
    availability = (
        cfg.output_root
        / "anchors"
        / "raw"
        / "reference"
        / "doris_l2_availability"
        / f"date={DATES[1]}"
        / "availability.parquet"
    )
    availability.unlink()

    result = run_attention_panel_parallel(cfg, dates=DATES, workers=1, force=True)

    assert result.processed_dates == (DATES[0],)
    assert result.failed_dates == (DATES[1],)
    assert result.skipped_dates == ()
    assert attention_panel_shard_path(cfg.output_root, DATES[0]).exists()
    assert not attention_panel_shard_path(cfg.output_root, DATES[1]).exists()
    assert "FileNotFoundError" in result.failures[0].error
