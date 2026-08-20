from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from algobench.cancel_lag_distribution import (
    finalize_cancel_lag_day,
    load_cancel_lag_study_config,
)
from algobench.cancel_lag_fast import (
    build_cancel_lag_fast_sql,
    build_fast_task_records,
    reduce_cancel_lag_day_in_doris,
)


DAY = "2026-01-05"
CONFIG = (
    Path(__file__).resolve().parents[1]
    / "configs"
    / "open5m_cancel_lag_2026h1_v1.yaml"
)


def _stdout(*, orphan: int = 0) -> str:
    rows = [
        "order_stats\tszse\t10\t5",
        "order_stats\tsse\t20\t8",
        "cancel_stats\tszse\t4\t3",
        "cancel_stats\tsse\t5\t4",
        "trade_stats\tszse\t6\t0",
        "trade_stats\tsse\t7\t9",
        "channel_count\tszse\t2",
        "channel_count\tsse\t3",
        "histogram\tszse\t10\t2",
        "histogram\tszse\t20\t1",
        "histogram\tsse\t0\t1",
        "histogram\tsse\t20\t3",
        "multi_cancel\tszse\t1",
    ]
    if orphan:
        rows.append(f"orphan_cancel\tszse\t{orphan}")
    return "\n".join(rows) + "\n"


def test_generated_sql_is_read_only_exact_and_preserves_context_diagnostics() -> None:
    sql = build_cancel_lag_fast_sql(DAY, ["000001", "600000"])

    assert "INSERT" not in sql.upper()
    assert "DELETE" not in sql.upper()
    assert "UPDATE" not in sql.upper()
    assert "'000001', '600000'" in sql
    assert "milliseconds_diff(c.data_time, o.data_time)" in sql
    assert "o.seq<c.seq" in sql
    assert "data_time<'2026-01-05 09:35:00'" in sql
    assert "data_time>='2026-01-05 09:30:00'" in sql
    assert "MIN_BY(data_time, seq) AS submit_time" in sql
    assert "a.submit_time >= '2026-01-05 09:30:00'" in sql
    assert "b.submit_time >= '2026-01-05 09:30:00'" in sql


def test_fast_rows_restore_dense_grid_and_existing_atomic_finalizer(
    tmp_path: Path,
) -> None:
    result = reduce_cancel_lag_day_in_doris(
        DAY,
        ["000001", "600000"],
        runner=lambda _sql: (_stdout(), 0.25, 512),
    )

    assert result.histograms["szse"][1] == 2
    assert result.histograms["szse"][2] == 1
    assert result.histograms["sse"][0] == 1
    assert result.qualities["sse"]["trade_missing_ref_count"] == 9
    assert result.qualities["szse"]["multi_cancel_order_count"] == 1
    assert result.input_rows_by_market == {"szse": 20, "sse": 32}

    config_hash = load_cancel_lag_study_config(CONFIG).config_hash
    records = build_fast_task_records(
        result, ["000001", "600000"], config_hash=config_hash
    )
    finalize_cancel_lag_day(
        DAY, records, output_root=tmp_path, config_hash=config_hash
    )
    quality = pd.read_parquet(tmp_path / f"quality/daily/date={DAY}.parquet")
    combined = pd.read_parquet(
        tmp_path / f"daily/market=combined/date={DAY}.parquet"
    )

    assert int(combined["cancel_message_count"].sum()) == 7
    assert int(quality.loc[quality["market"].eq("combined"), "stock_count"].iloc[0]) == 2


def test_fast_quality_gates_fail_closed() -> None:
    with pytest.raises(ValueError, match="fast quality gates failed"):
        reduce_cancel_lag_day_in_doris(
            DAY,
            ["000001", "600000"],
            runner=lambda _sql: (_stdout(orphan=1), 0.25, 512),
        )
