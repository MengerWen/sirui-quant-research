from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

import algobench.formal_pairing as pairing
from algobench.formal_placebo import (
    empty_placebo_sufficient,
    write_placebo_sufficient,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "benchmark_formal_artifact_writes.py"


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "benchmark_formal_artifact_writes",
        SCRIPT,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_cli_contract_and_unrecognized_inputs_fail_closed(tmp_path: Path) -> None:
    module = _load_module()
    args = module.build_parser().parse_args(
        [
            "--pair-store",
            str(tmp_path / "raw-order.parquet"),
            "--placebo-root",
            str(tmp_path / "raw-l2"),
            "--destination-root",
            str(tmp_path / "destination"),
            "--codec",
            "zstd",
            "--zstd-level",
            "3",
            "--writer-concurrency",
            "2",
            "--commit-layout",
            "day-v2",
            "--repeat",
            "3",
            "--result-json",
            str(tmp_path / "result.json"),
        ]
    )

    assert args.codec == "zstd"
    assert args.writer_concurrency == 2
    assert args.commit_layout == "day-v2"
    assert args.repeat == 3
    with pytest.raises(ValueError, match="recognized derived pair store"):
        module.run_benchmark(args)


def test_parser_rejects_invalid_bounded_settings() -> None:
    module = _load_module()
    parser = module.build_parser()
    common = [
        "--pair-store",
        "pair.parquet",
        "--placebo-root",
        "placebo",
        "--destination-root",
        "destination",
        "--codec",
        "snappy",
        "--commit-layout",
        "stock-v2",
        "--result-json",
        "result.json",
    ]

    with pytest.raises(SystemExit):
        parser.parse_args([*common, "--writer-concurrency", "0"])
    with pytest.raises(SystemExit):
        parser.parse_args([*common, "--repeat", "0"])


@pytest.mark.parametrize(
    ("commit_layout", "expected_files", "expected_manifests", "expected_markers"),
    (
        ("stock-v1", 7, 2, 2),
        ("stock-v2", 5, 2, 0),
        ("day-v2", 4, 1, 0),
    ),
)
def test_replay_is_bounded_versioned_and_logically_equal(
    tmp_path: Path,
    commit_layout: str,
    expected_files: int,
    expected_manifests: int,
    expected_markers: int,
) -> None:
    module = _load_module()
    frame = pd.DataFrame(
        {
            "channel_no": [2014],
            "cancel_order_id": [1],
            "cancel_seq": [100],
            "cancel_ts": pd.to_datetime(["2024-01-02 09:30:10"]),
            "replacement_order_id": [2],
            "replacement_submit_seq": [101],
            "replacement_submit_ts": pd.to_datetime(
                ["2024-01-02 09:30:10.100"]
            ),
            "side": ["B"],
            "sequence_mode": ["cancel_first"],
            "cancel_event_qty": [100.0],
            "cancel_remaining_before": [100.0],
            "replacement_submit_qty": [100.0],
            "old_price_tick": [100.0],
            "directed_price_change_ticks": [1.0],
            "cancel_spread_ticks_pre": [np.nan],
            "schema_version": ["pair_candidates_v2"],
            "date": ["2024-01-02"],
            "code": ["000001"],
        }
    )
    for column, values in pairing.derive_pair_candidate_columns(frame).items():
        frame[column] = values
    pair_path = tmp_path / "pair.parquet"
    placebo_root = tmp_path / "placebo"
    result_json = tmp_path / "result.json"
    pairing.write_pair_candidates(frame, pair_path)
    write_placebo_sufficient(empty_placebo_sufficient(), placebo_root)

    report = module.run_benchmark(
        argparse.Namespace(
            pair_store=pair_path,
            placebo_root=placebo_root,
            destination_root=tmp_path / "destination",
            codec="zstd",
            zstd_level=3,
            writer_concurrency=2,
            repeat=2,
            commit_layout=commit_layout,
            result_json=result_json,
        )
    )

    assert report["schema_version"] == "formal_artifact_write_benchmark_v2"
    assert len(report["repeats"]) == 2
    assert report["configuration"]["commit_layout"] == commit_layout
    assert all(
        all(repeat["validations"].values()) for repeat in report["repeats"]
    )
    assert all(repeat["final_files"] == expected_files for repeat in report["repeats"])
    assert all(
        repeat["system_call_counts"]["manifest_publish"] == expected_manifests
        and repeat["system_call_counts"]["marker_write"] == expected_markers
        for repeat in report["repeats"]
    )
    assert all(
        repeat["data_bytes"]
        == sum(
            component["bytes"] for component in repeat["components"].values()
        )
        for repeat in report["repeats"]
    )
    assert {
        "data_encode_seconds",
        "data_write_seconds",
        "manifest_publish_seconds",
        "readback_validation_seconds",
        "control_residual_seconds",
    } <= report["median"]["phase_seconds"].keys()
    assert all(
        repeat["components"]["pair_candidates"]["max_batch_rows"]
        <= repeat["components"]["pair_candidates"]["row_group_limit"]
        for repeat in report["repeats"]
    )
    persisted = json.loads(result_json.read_text(encoding="utf-8"))
    assert persisted["median"] == report["median"]
