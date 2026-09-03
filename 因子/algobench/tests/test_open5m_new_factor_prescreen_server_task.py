from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pandas as pd
import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SERVER_TASK = REPO_ROOT / "scripts/run_open5m_new_factor_prescreen_server_task.sh"
RUNNER = REPO_ROOT / "scripts/run_open5m_new_factor_prescreen.py"


def _load_runner():
    spec = importlib.util.spec_from_file_location("new_factor_prescreen_runner", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_server_task_is_fixed_to_p0_guarded_business_contract() -> None:
    text = SERVER_TASK.read_text(encoding="utf-8")

    assert "2026-04-01" in text
    assert "2024-01-01" in text and "2026-06-30" in text
    assert "actual_only" in text
    assert "--null-mode" not in text
    assert "--resume" in text and "is forbidden" in text
    assert "run_open5m_new_factor_prescreen.py" in text
    assert "EXPECTED_REVISION" in text
    assert "git status --porcelain" in text
    assert "forward_return" not in text.casefold()
    assert "rank_ic" not in text.casefold()


def test_full_history_gate_precedes_any_output_or_launcher_creation() -> None:
    text = SERVER_TASK.read_text(encoding="utf-8")
    approval_gate = text.index("full_history requires explicit human approval")
    first_creation = min(text.index("mkdir -p"), text.index("launcher.sh"))
    assert approval_gate < first_creation


def test_runner_records_all_seven_actual_only_stages_with_monotonic_clock() -> None:
    text = RUNNER.read_text(encoding="utf-8")
    for stage in (
        "l2_query_extract",
        "parse_normalize",
        "shared_lifecycle_prestate",
        "c1_order_fingerprint",
        "c3_cross_stock_scan",
        "c7_execution_geometry",
        "write_render_validate_hash",
    ):
        assert stage in text
    assert "time.monotonic" in text
    assert "cpu_seconds" in text
    assert "peak_rss_bytes" in text
    assert "read_bytes" in text and "write_bytes" in text
    assert "l2_queries_per_table" in text
    assert "iter_raw_day_by_code" in text
    assert '"channel_no",' in text
    assert "research_nulls" not in text
    assert "_null_histograms" not in text
    assert '"randomization_replicates": 0' in text


def test_runner_query_plan_is_frozen_to_szse_universe_and_minimal_columns() -> None:
    runner = _load_runner()

    plan = runner.build_prescreen_query_plan(
        day="2026-04-01",
        codes=("000001", "300001"),
        table_parallelism=3,
        stream_query_shards_by_table={"order": 2, "trade": 2},
    )

    assert plan.codes == ("000001", "300001")
    assert plan.table_parallelism == 3
    assert plan.order_by_code_only is True
    assert plan.data_time_upper_bound == "2026-04-01 09:35:00"
    assert plan.data_time_intervals_by_table == {}
    assert dict(plan.stream_query_shards_by_table) == {
        "order": 2,
        "trade": 2,
    }
    assert plan.columns_by_table == {
        "order": (
            "seq", "channel_no", "code", "qty", "price", "data_time",
            "side", "order_id", "ord_type",
        ),
        "trade": (
            "seq", "channel_no", "code", "qty", "price", "data_time",
            "bid_id", "ask_id",
        ),
        "cancel": (
            "seq", "channel_no", "code", "qty", "data_time", "order_id",
        ),
    }


def test_prescreen_resource_plan_uses_parallel_query_shards_and_all_replay_cores() -> None:
    runner = _load_runner()
    performance = runner._load_performance_config(
        REPO_ROOT
        / "因子/algobench/configs/intraday_open5m_new_factor_prescreen_single_day_performance_v1.yaml"
    )
    resources = performance["resources"]

    assert resources["parser_backend"] == "pandas"
    assert resources["parser_threads_per_query"] == 1
    assert resources["stream_query_shards_by_table"] == {
        "order": 2,
        "trade": 2,
    }
    assert resources["replay_workers"] == resources["cpu_quota"] == 16
    assert resources["pair_accelerator"] == "cuda"
    assert resources["cuda_device"] == 0


def test_c1_kernel_warmup_uses_the_frozen_registry() -> None:
    runner = _load_runner()
    registry = runner.load_prescreen_registry(
        REPO_ROOT
        / "PLAN/factor_preregister_intraday_open5m_new_factor_prescreen_v1.yaml"
    )

    assert runner._warm_c1_kernels(registry) is None


def test_order_normalization_keeps_only_prescreen_columns() -> None:
    runner = _load_runner()
    raw = pd.DataFrame(
        {
            "seq": [1, 2, 3],
            "channel_no": [7, 7, 8],
            "code": [b"000001", b"000001", b"300001"],
            "qty": [100, 200, 300],
            "price": [0.001, 0.0011, 0.0012],
            "data_time": [
                "2026-04-01 09:29:59.990",
                "2026-04-01 09:30:00.000",
                "2026-04-01 09:34:59.990",
            ],
            "side": [b"B", b"s", b"B"],
            "order_id": [11, 12, 13],
            "ord_type": [b"L", b"l", b"M"],
        }
    )

    result = runner._normalize_orders([raw], "2026-04-01")

    assert tuple(result.columns) == (
        "date",
        "code",
        "channel_no",
        "seq",
        "ts",
        "qty",
        "price",
        "side",
        "order_id",
        "ord_type",
        "price_tick",
        "board",
        "_side_code",
        "_ord_type_code",
    )
    assert result[["code", "side", "ord_type", "price_tick", "board"]].to_dict(
        "records"
    ) == [
        {
            "code": "000001",
            "side": "S",
            "ord_type": "L",
            "price_tick": 11,
            "board": "main",
        },
        {
            "code": "300001",
            "side": "B",
            "ord_type": "M",
            "price_tick": 12,
            "board": "chi_next",
        },
    ]
    assert result["_side_code"].tolist() == [-1, 1]
    assert result["_ord_type_code"].tolist() == [0, 1]


def test_shared_artifact_builder_rejects_nonpositive_worker_count() -> None:
    runner = _load_runner()

    with pytest.raises(ValueError, match="workers must be positive"):
        runner._build_shared_artifacts({}, window_spec=object(), workers=0)


def test_stock_event_stream_is_built_once_before_channel_replay(monkeypatch) -> None:
    runner = _load_runner()
    event_builds = 0
    replayed_channels: list[int] = []

    def fake_build_event_stream(*raw_frames):
        nonlocal event_builds
        assert len(raw_frames) == 3
        event_builds += 1
        return pd.DataFrame({"channel_no": [1, 1, 2], "seq": [1, 2, 1]})

    def fake_prestate(events, **kwargs):
        del kwargs
        replayed_channels.append(int(events["channel_no"].iloc[0]))
        return pd.DataFrame({"channel_no": [events["channel_no"].iloc[0]]})

    monkeypatch.setattr(runner, "build_event_stream", fake_build_event_stream)
    monkeypatch.setattr(
        runner, "_canonical_prescreen_channel_block", lambda events, **kwargs: events
    )
    monkeypatch.setattr(runner, "split_event_windows", lambda events: events)
    monkeypatch.setattr(runner, "build_event_prestate", fake_prestate)
    monkeypatch.setattr(
        runner,
        "classify_execution_geometry_events",
        lambda events, prestate: pd.DataFrame(
            {"channel_no": [events["channel_no"].iloc[0]]}
        ),
    )

    prestate, geometry = runner._build_code_artifacts(
        (pd.DataFrame(), pd.DataFrame(), pd.DataFrame()),
        window_spec=object(),
    )

    assert event_builds == 1
    assert replayed_channels == [1, 2]
    assert prestate["channel_no"].tolist() == [1, 2]
    assert geometry["channel_no"].tolist() == [1, 2]


def test_array_channel_block_matches_canonical_event_semantics() -> None:
    from algobench.event_windows import canonicalize_event_block

    runner = _load_runner()
    raw_order = pd.DataFrame(
        {
            "seq": [1, 2],
            "channel_no": [7, 7],
            "code": pd.Series(["000001", "000001"], dtype="string"),
            "qty": [100, 200],
            "price": [10.0, 10.01],
            "data_time": pd.to_datetime(
                ["2026-04-01 09:29:59", "2026-04-01 09:30:01"]
            ),
            "side": pd.Series(["b", "S"], dtype="string"),
            "order_id": [11, 12],
            "ord_type": pd.Series(["limit", "M"], dtype="string"),
        }
    )
    raw_trade = pd.DataFrame(
        columns=("seq", "channel_no", "code", "qty", "price", "data_time", "bid_id", "ask_id")
    )
    raw_cancel = pd.DataFrame(
        columns=("seq", "channel_no", "code", "qty", "data_time", "order_id")
    )
    events = runner.build_event_stream(raw_order, raw_trade, raw_cancel)
    specs = runner.load_formal_evaluation_specs(
        REPO_ROOT
        / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    )
    window_spec = specs.factor_windows["open5m_v1"]

    expected = canonicalize_event_block(events, window_spec=window_spec)
    actual = runner._canonical_prescreen_channel_block(
        events, window_spec=window_spec
    )

    pd.testing.assert_frame_equal(actual.frame, expected.frame, check_dtype=False)
    assert actual.context_positions.tolist() == expected.context_positions.tolist()
    assert actual.evidence_positions.tolist() == expected.evidence_positions.tolist()
    assert actual.future_positions.tolist() == expected.future_positions.tolist()
    assert actual.event_arrays is not None
    assert actual.event_arrays.kind.tolist() == [0, 0]
    assert actual.event_arrays.evidence.tolist() == [False, True]
    assert actual.event_arrays.side.tolist() == [1, -1]
    assert actual.event_arrays.ord_type.tolist() == [0, 1]
    assert not actual.event_arrays.qty.flags.writeable


def test_order_prestate_alignment_uses_full_composite_key() -> None:
    runner = _load_runner()
    orders = pd.DataFrame(
        {
            "date": ["2026-04-01"] * 3,
            "code": ["000001", "000001", "000002"],
            "channel_no": [1, 2, 1],
            "order_id": [7, 7, 7],
            "side": ["B", "S", "B"],
        }
    )
    prestate = pd.DataFrame(
        {
            "date": ["2026-04-01"] * 3,
            "code": ["000002", "000001", "000001"],
            "channel_no": [1, 2, 1],
            "action_order_id": [7, 7, 7],
            "event_leg": ["order"] * 3,
            "best_bid_tick_pre": [30, 20, 10],
            "best_ask_tick_pre": [31, 21, 11],
            "pre_state_complete_pre": [True, False, True],
        }
    )

    aligned = runner._align_order_prestate(orders, prestate)

    assert aligned["same_side_best_tick_pre"].tolist() == [10, 21, 30]
    assert aligned["prestate_observable"].tolist() == [True, False, True]
