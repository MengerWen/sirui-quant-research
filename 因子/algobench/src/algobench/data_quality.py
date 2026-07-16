"""Read-only stock-day diagnostics for standardized Level-2 event samples."""

from __future__ import annotations

from dataclasses import dataclass
from math import gcd
from pathlib import Path
import numpy as np
import pandas as pd


REQUIRED_EVENT_COLUMNS = (
    "etype",
    "seq",
    "channel_no",
    "code",
    "ts",
    "qty",
    "order_id",
    "bid_id",
    "ask_id",
)
OPTIONAL_SIDE_AUDIT_COLUMNS = (
    "side",
    "vendor_aggressor_side_raw",
    "vendor_cancel_side_raw",
)
VENDOR_FORMAL_STATES = (
    "agree",
    "disagree",
    "vendor_n",
    "formal_undetermined",
    "vendor_missing",
)
FIELD_UNAVAILABLE = "字段不可用"


@dataclass(frozen=True)
class StockDayDiagnostics:
    summary: dict[str, object]
    millisecond_histogram: pd.DataFrame


def analyze_stock_day_events(
    events: pd.DataFrame,
    *,
    code: str | None = None,
    date: str | None = None,
    formal_lifecycle: pd.DataFrame | None = None,
) -> StockDayDiagnostics:
    """Measure ordering, timestamp, reference, and quantity integrity.

    Row order is intentionally preserved.  In particular, the sequence audit
    does not sort by ``seq`` before looking for backward steps.
    """

    missing = sorted(set(REQUIRED_EVENT_COLUMNS).difference(events.columns))
    if missing:
        raise ValueError(f"events missing required columns: {missing}")
    if events.empty:
        raise ValueError("stock-day diagnostics require at least one event")

    optional_columns = [
        column for column in OPTIONAL_SIDE_AUDIT_COLUMNS if column in events.columns
    ]
    frame = events.loc[:, [*REQUIRED_EVENT_COLUMNS, *optional_columns]].copy()
    frame["etype"] = frame["etype"].astype(str).str.lower()
    for column in ("seq", "channel_no", "qty", "order_id", "bid_id", "ask_id"):
        values = pd.to_numeric(frame[column], errors="coerce")
        if values.isna().any() or not np.equal(values, np.floor(values)).all():
            raise ValueError(f"events contain non-integer {column} values")
        frame[column] = values.astype("int64")

    observed_codes = sorted(frame["code"].astype(str).str.zfill(6).unique().tolist())
    if len(observed_codes) != 1:
        raise ValueError(f"stock-day diagnostics require one code, got {observed_codes}")
    observed_code = observed_codes[0]
    if code is not None and str(code).zfill(6) != observed_code:
        raise ValueError(f"sample path code {code!r} does not match data code {observed_code!r}")

    timestamp_dtype_unit = _timestamp_dtype_unit(frame["ts"])
    timestamps = pd.to_datetime(frame["ts"], errors="coerce")
    if timestamps.isna().any():
        raise ValueError("events contain invalid ts timestamps")
    observed_dates = sorted(timestamps.dt.date.astype(str).unique().tolist())
    if len(observed_dates) != 1:
        raise ValueError(f"stock-day diagnostics require one date, got {observed_dates}")
    observed_date = observed_dates[0]
    if date is not None and str(date) != observed_date:
        raise ValueError(f"sample path date {date!r} does not match data date {observed_date!r}")

    channels = frame["channel_no"]
    channel_values = sorted(int(value) for value in channels.unique())
    duplicate_sizes = frame.groupby(["channel_no", "seq"], sort=False).size()
    duplicate_sizes = duplicate_sizes[duplicate_sizes.gt(1)]
    seq_backsteps = int(
        frame.groupby("channel_no", sort=False)["seq"].diff().lt(0).sum()
    )
    seq_repeats_in_order = int(
        frame.groupby("channel_no", sort=False)["seq"].diff().eq(0).sum()
    )

    timestamp_ns = _timestamps_as_ns(timestamps)
    millisecond = ((timestamp_ns // 1_000_000) % 1000).astype("int64")
    histogram_counts = np.bincount(millisecond, minlength=1000)
    observed_buckets = np.flatnonzero(histogram_counts)
    histogram = pd.DataFrame(
        {
            "code": observed_code,
            "date": observed_date,
            "millisecond": observed_buckets.astype("int64"),
            "count": histogram_counts[observed_buckets].astype("int64"),
        }
    )
    histogram["share"] = histogram["count"] / len(frame)
    inferred_resolution_ns = _infer_resolution_ns(timestamp_ns, channels.to_numpy())
    timestamp_sizes = pd.Series(timestamp_ns, copy=False).value_counts(sort=False)
    tied_sizes = timestamp_sizes[timestamp_sizes.gt(1)]

    orders = frame[frame["etype"].eq("order")].copy()
    trades = frame[frame["etype"].eq("trade")].copy()
    cancels = frame[frame["etype"].eq("cancel")].copy()
    positive_orders = orders[orders["order_id"].gt(0)]
    order_groups = positive_orders.groupby("order_id", sort=False).agg(
        submission_rows=("order_id", "size"),
        submit_qty=("qty", "first"),
    )
    submitted_order_ids = order_groups.index.to_numpy(dtype="int64")
    eligible = order_groups[order_groups["submission_rows"].eq(1)].copy()
    eligible_ids = eligible.index.to_numpy(dtype="int64")

    bid_refs = trades["bid_id"].to_numpy(dtype="int64")
    ask_refs = trades["ask_id"].to_numpy(dtype="int64")
    trade_refs = np.concatenate([bid_refs, ask_refs])
    cancel_refs = cancels["order_id"].to_numpy(dtype="int64")
    bid_hits = np.isin(bid_refs, submitted_order_ids)
    ask_hits = np.isin(ask_refs, submitted_order_ids)
    trade_hits = np.concatenate([bid_hits, ask_hits])
    cancel_hits = np.isin(cancel_refs, submitted_order_ids)

    traded_by_order = _referenced_quantity(
        pd.concat(
            [
                trades[["bid_id", "qty"]].rename(columns={"bid_id": "order_id"}),
                trades[["ask_id", "qty"]].rename(columns={"ask_id": "order_id"}),
            ],
            ignore_index=True,
        ),
        eligible_ids,
    )
    cancelled_by_order = _referenced_quantity(
        cancels[["order_id", "qty"]],
        eligible_ids,
    )
    traded_qty = eligible.index.to_series().map(traded_by_order).fillna(0).astype("int64")
    cancelled_qty = (
        eligible.index.to_series().map(cancelled_by_order).fillna(0).astype("int64")
    )
    submit_qty = eligible["submit_qty"].astype("int64")
    live_qty = (submit_qty - traded_qty - cancelled_qty).clip(lower=0)
    conservation_failures = submit_qty.ne(traded_qty + cancelled_qty + live_qty)

    trade_ref_hits = int(trade_hits.sum())
    cancel_ref_hits = int(cancel_hits.sum())
    detail: dict[str, object] = {
        "code": observed_code,
        "date": observed_date,
        "events": int(len(frame)),
        "order_events": int(len(orders)),
        "trade_events": int(len(trades)),
        "cancel_events": int(len(cancels)),
        "channel_count": len(channel_values),
        "channel_values": ",".join(str(value) for value in channel_values),
        "channel_constant": len(channel_values) == 1,
        "seq_duplicate_keys": int(len(duplicate_sizes)),
        "seq_duplicate_involved_events": int(duplicate_sizes.sum()),
        "seq_duplicate_extra_events": int((duplicate_sizes - 1).sum()),
        "seq_repeats_in_observed_order": seq_repeats_in_order,
        "seq_backsteps": seq_backsteps,
        "timestamp_dtype_unit": timestamp_dtype_unit,
        "distinct_millisecond_buckets": int(len(observed_buckets)),
        "inferred_resolution_ms": inferred_resolution_ns / 1_000_000,
        "sub_ms_nonzero_events": int(np.count_nonzero(timestamp_ns % 1_000_000)),
        "sub_ms_nonzero_rate": _rate(
            int(np.count_nonzero(timestamp_ns % 1_000_000)), len(frame)
        ),
        "same_timestamp_groups": int(len(tied_sizes)),
        "same_timestamp_involved_events": int(tied_sizes.sum()),
        "same_timestamp_extra_events": int((tied_sizes - 1).sum()),
        "same_timestamp_extra_rate": _rate(int((tied_sizes - 1).sum()), len(frame)),
        "max_events_same_timestamp": int(timestamp_sizes.max()),
        "unique_submitted_order_ids": int(len(order_groups)),
        "duplicate_order_ids": int(order_groups["submission_rows"].gt(1).sum()),
        "invalid_order_id_events": int(orders["order_id"].le(0).sum()),
        "trade_bid_refs_total": int(len(bid_refs)),
        "trade_bid_ref_hits": int(bid_hits.sum()),
        "trade_bid_ref_hit_rate": _rate(int(bid_hits.sum()), len(bid_refs)),
        "trade_ask_refs_total": int(len(ask_refs)),
        "trade_ask_ref_hits": int(ask_hits.sum()),
        "trade_ask_ref_hit_rate": _rate(int(ask_hits.sum()), len(ask_refs)),
        "trade_refs_total": int(len(trade_refs)),
        "trade_ref_hits": trade_ref_hits,
        "trade_ref_hit_rate": _rate(trade_ref_hits, len(trade_refs)),
        "cancel_refs_total": int(len(cancel_refs)),
        "cancel_ref_hits": cancel_ref_hits,
        "cancel_ref_hit_rate": _rate(cancel_ref_hits, len(cancel_refs)),
        "reference_complete": trade_ref_hits == len(trade_refs)
        and cancel_ref_hits == len(cancel_refs),
        "negative_qty_events": int(frame["qty"].lt(0).sum()),
        "conservation_eligible_orders": int(len(eligible)),
        "conservation_failures": int(conservation_failures.sum()),
        "conservation_failure_rate": _rate(
            int(conservation_failures.sum()), len(eligible)
        ),
        "submit_qty_total": int(submit_qty.sum()),
        "traded_qty_total": int(traded_qty.sum()),
        "cancelled_qty_total": int(cancelled_qty.sum()),
        "live_qty_total": int(live_qty.sum()),
    }
    detail.update(
        _side_audit_summary(
            frame,
            timestamps=timestamps,
            formal_lifecycle=formal_lifecycle,
        )
    )
    return StockDayDiagnostics(summary=detail, millisecond_histogram=histogram)


def render_markdown_report(
    summaries: pd.DataFrame,
    millisecond_histogram: pd.DataFrame,
    *,
    sample_root: str | Path,
    generated_at: pd.Timestamp | None = None,
) -> str:
    """Render aggregate diagnostics without persisting event-level rows."""

    if summaries.empty:
        raise ValueError("cannot render an empty data-quality report")
    generated = generated_at or pd.Timestamp.now(tz="Asia/Shanghai")
    total_events = _sum_int(summaries, "events")
    total_trade_refs = _sum_int(summaries, "trade_refs_total")
    total_trade_hits = _sum_int(summaries, "trade_ref_hits")
    total_cancel_refs = _sum_int(summaries, "cancel_refs_total")
    total_cancel_hits = _sum_int(summaries, "cancel_ref_hits")
    total_eligible = _sum_int(summaries, "conservation_eligible_orders")
    total_conservation_failures = _sum_int(summaries, "conservation_failures")
    trade_side_available = int(summaries["trade_vendor_side_status"].eq("available").sum())
    cancel_side_available = int(summaries["cancel_vendor_side_status"].eq("available").sum())
    formal_side_available = int(summaries["vendor_formal_status"].eq("available").sum())
    cancel_side_comparable = _sum_int(summaries, "cancel_vendor_side_comparable")
    cancel_side_agree = _sum_int(summaries, "cancel_vendor_side_agree")
    formal_comparable = _sum_int(summaries, "vendor_formal_comparable")
    formal_agree = _sum_int(summaries, "vendor_formal_agree")
    resolutions = sorted(
        float(value)
        for value in pd.to_numeric(summaries["inferred_resolution_ms"], errors="coerce")
        .dropna()
        .unique()
    )
    overall_histogram = (
        millisecond_histogram.groupby("millisecond", as_index=False)["count"].sum()
        if not millisecond_histogram.empty
        else pd.DataFrame(columns=["millisecond", "count"])
    )
    overall_histogram["share"] = (
        overall_histogram["count"] / max(int(overall_histogram["count"].sum()), 1)
    )

    codes = sorted(summaries["code"].astype(str).unique())
    dates = sorted(summaries["date"].astype(str).unique())
    overview = pd.DataFrame(
        [
            ("股票—日", len(summaries)),
            ("股票", len(codes)),
            ("交易日", len(dates)),
            ("事件", total_events),
            ("order / trade / cancel", f"{_sum_int(summaries, 'order_events')} / {_sum_int(summaries, 'trade_events')} / {_sum_int(summaries, 'cancel_events')}"),
            ("channel 单票恒定股票日", f"{int(summaries['channel_constant'].astype(bool).sum())} / {len(summaries)}"),
            ("seq 重复键 / 倒退", f"{_sum_int(summaries, 'seq_duplicate_keys')} / {_sum_int(summaries, 'seq_backsteps')}"),
            ("重复 order_id / 无效 order_id", f"{_sum_int(summaries, 'duplicate_order_ids')} / {_sum_int(summaries, 'invalid_order_id_events')}"),
            ("data_time 实测分辨率", ", ".join(_format_number(value) for value in resolutions) + " ms"),
            ("sub-ms 非零事件", f"{_sum_int(summaries, 'sub_ms_nonzero_events')} / {total_events}"),
            ("同时间戳额外事件", f"{_sum_int(summaries, 'same_timestamp_extra_events')} / {total_events} ({_percent(_rate(_sum_int(summaries, 'same_timestamp_extra_events'), total_events))})"),
            ("trade bid/ask 引用", f"{total_trade_hits} / {total_trade_refs} ({_percent(_rate(total_trade_hits, total_trade_refs))})"),
            ("cancel order_id 引用", f"{total_cancel_hits} / {total_cancel_refs} ({_percent(_rate(total_cancel_hits, total_cancel_refs))})"),
            ("引用全部完整股票日", f"{int(summaries['reference_complete'].astype(bool).sum())} / {len(summaries)}"),
            ("整数股守恒违反", f"{total_conservation_failures} / {total_eligible} ({_percent(_rate(total_conservation_failures, total_eligible))})"),
            (
                "trade side B/S/N",
                (
                    f"{_sum_int(summaries, 'trade_vendor_side_b')} / "
                    f"{_sum_int(summaries, 'trade_vendor_side_s')} / "
                    f"{_sum_int(summaries, 'trade_vendor_side_n')}"
                    if trade_side_available
                    else FIELD_UNAVAILABLE
                ),
            ),
            (
                "trade N 的 data_time 分布",
                "见 side 审计逐日汇总" if trade_side_available else FIELD_UNAVAILABLE,
            ),
            (
                "cancel side 与订单回填方向一致率",
                (
                    f"{cancel_side_agree} / {cancel_side_comparable} "
                    f"({_percent(_rate(cancel_side_agree, cancel_side_comparable))})"
                    if cancel_side_available
                    else FIELD_UNAVAILABLE
                ),
            ),
            (
                "vendor/formal 主动方逐日一致率",
                (
                    f"{formal_agree} / {formal_comparable} "
                    f"({_percent(_rate(formal_agree, formal_comparable))})"
                    if formal_side_available
                    else FIELD_UNAVAILABLE
                ),
            ),
        ],
        columns=["核查项", "实测结果"],
    )

    details = summaries[
        [
            "code",
            "date",
            "events",
            "channel_count",
            "channel_constant",
            "seq_duplicate_keys",
            "seq_backsteps",
            "inferred_resolution_ms",
            "same_timestamp_extra_rate",
            "trade_ref_hits",
            "trade_refs_total",
            "cancel_ref_hits",
            "cancel_refs_total",
            "conservation_failures",
            "conservation_eligible_orders",
            "conservation_failure_rate",
            "trade_vendor_side_status",
            "trade_vendor_side_b",
            "trade_vendor_side_s",
            "trade_vendor_side_n",
            "trade_vendor_n_time_distribution",
            "cancel_vendor_side_status",
            "cancel_vendor_side_agreement_rate",
            "vendor_formal_status",
            "vendor_formal_agreement_rate",
        ]
    ].copy()
    details.columns = [
        "code",
        "date",
        "events",
        "channels",
        "channel恒定",
        "seq重复键",
        "seq倒退",
        "分辨率ms",
        "同时间戳额外率",
        "trade命中",
        "trade引用",
        "cancel命中",
        "cancel引用",
        "守恒违反",
        "守恒订单",
        "守恒违反率",
        "trade side字段",
        "trade B",
        "trade S",
        "trade N",
        "N data_time分钟分布",
        "cancel side字段",
        "cancel方向一致率",
        "vendor/formal字段",
        "vendor/formal一致率",
    ]
    details["同时间戳额外率"] = details["同时间戳额外率"].map(_percent)
    details["守恒违反率"] = details["守恒违反率"].map(_percent)
    details["cancel方向一致率"] = details["cancel方向一致率"].map(_percent)
    details["vendor/formal一致率"] = details["vendor/formal一致率"].map(_percent)
    details["channel恒定"] = details["channel恒定"].map(lambda value: "是" if value else "否")
    histogram_display = overall_histogram.rename(
        columns={"millisecond": "毫秒余数", "count": "事件数", "share": "占比"}
    )
    histogram_display["占比"] = histogram_display["占比"].map(_percent)
    daily_side = _daily_side_summary(summaries)

    resolution_text = ", ".join(_format_number(value) for value in resolutions)
    feasibility = (
        f"{len(summaries)} 个样本股票日的实测最细粒度集合为 `{resolution_text} ms`。"
        f"因此 `subhuman_latency` 不能可靠区分低于 {max(resolutions):g} ms 的延迟；"
        "等于或高于该尺度的延迟也只能按离散网格解释。同一时间戳内必须继续以 `seq` 定因果顺序，"
        "不能把时间戳相同解释成同时动作或零延迟。"
    )

    lines = [
        "# AlgoBench 数据质量预核查（本地样本，只读）",
        "",
        f"> 生成时间：{generated.isoformat()}",
        f"> 样本根目录：`{Path(sample_root)}`",
        "> 数据动作：只读既有 `events_full.parquet`；本次只写本 Markdown 报告，未写任何逐笔缓存，未连接 Doris。",
        "",
        "## 样本范围",
        "",
        f"共 **{len(summaries)} 个股票—日**，覆盖 {len(codes)} 只股票（{', '.join(codes)}）和 {len(dates)} 个交易日（{dates[0]} 至 {dates[-1]}；实际日期：{', '.join(dates)}）。",
        "",
        _markdown_table(overview),
        "",
        "## 逐股票—日明细",
        "",
        _markdown_table(details),
        "",
        "## side 审计逐日汇总",
        "",
        "trade `N` 按 `data_time` 的分钟桶汇总；vendor/formal 一致率只以 `agree + disagree` 为分母，"
        "`vendor_n`、正式不可判定与字段缺失分别保留，不混入分母。",
        "",
        _markdown_table(daily_side),
        "",
        "## data_time 毫秒余数分布",
        "",
        f"`毫秒余数 = data_time mod 1000ms`。下表按 {len(summaries)} 个股票—日汇总；未出现的毫秒桶省略。",
        "",
        _markdown_table(histogram_display),
        "",
        "## 因子 4 `subhuman_latency` 可行性",
        "",
        feasibility,
        "",
        "## 口径与证据限制",
        "",
        "- 样本是本机在本次任务前已经存在的 legacy `events_full.parquet`。当前 `docs/storage-boundary.md` 禁止新建此类可逆逐笔缓存；诊断脚本只读它们，不复制、不更新。",
        "- `ts` 是 `snapshot.events._copy_common` 对 Doris `data_time` 做 UTC→Asia/Shanghai 时区换算并去除时区后的字段，没有主动降采样；因此毫秒余数用于评估原 `data_time` 的实际精度。",
        "- 这些 legacy 样本保存前已按 `(channel_no, seq)` 排序。`seq_backsteps=0` 只验证持久样本的观察顺序与当前查询排序契约，不能反证排序前采集流从未倒退；重复 `seq` 仍可直接检出。",
        "- trade 引用率的分母是每笔 trade 的 bid_id 与 ask_id 两侧；0 或未在当日该票 order 中出现的 ID 均按未命中。cancel 引用率的分母是全部 cancel。",
        "- 守恒核查只纳入 `order_id` 唯一的提交订单。逐订单令 `live=max(Q0-traded-cancelled,0)`；超减不会被静默修复，而会使 `Q0 != traded+cancelled+live` 并计为违反。",
        f"- 这是 {len(codes)} 只股票 × {len(dates)} 日的样本预核查，不替代全深市、全研究期服务器复核。",
        "- vendor side 只用于交叉验证和 telemetry，不进入 `score_v1` 的任何订单级分数；未来若采纳，必须追加新的预注册 score 版本。",
        "",
    ]
    return "\n".join(lines)


def _referenced_quantity(rows: pd.DataFrame, eligible_ids: np.ndarray) -> dict[int, int]:
    if rows.empty or len(eligible_ids) == 0:
        return {}
    selected = rows[rows["order_id"].isin(eligible_ids)]
    if selected.empty:
        return {}
    totals = selected.groupby("order_id", sort=False)["qty"].sum()
    return {int(order_id): int(qty) for order_id, qty in totals.items()}


def _side_audit_summary(
    frame: pd.DataFrame,
    *,
    timestamps: pd.Series,
    formal_lifecycle: pd.DataFrame | None,
) -> dict[str, object]:
    trades = frame[frame["etype"].eq("trade")]
    cancels = frame[frame["etype"].eq("cancel")]
    orders = frame[frame["etype"].eq("order")]

    trade_detail: dict[str, object] = {
        "trade_vendor_side_status": FIELD_UNAVAILABLE,
        "trade_vendor_side_b": 0,
        "trade_vendor_side_s": 0,
        "trade_vendor_side_n": 0,
        "trade_vendor_side_other": 0,
        "trade_vendor_side_missing": int(len(trades)),
        "trade_vendor_n_time_distribution": FIELD_UNAVAILABLE,
    }
    if "vendor_aggressor_side_raw" in frame.columns:
        vendor_trade = trades["vendor_aggressor_side_raw"].map(_normalise_side_value)
        counts = vendor_trade.value_counts(dropna=True)
        known = int(sum(int(counts.get(side, 0)) for side in ("B", "S", "N")))
        missing = int(vendor_trade.isna().sum())
        other = int(len(vendor_trade) - known - missing)
        n_times = timestamps.loc[vendor_trade.index[vendor_trade.eq("N")]]
        trade_detail.update(
            {
                "trade_vendor_side_status": "available",
                "trade_vendor_side_b": int(counts.get("B", 0)),
                "trade_vendor_side_s": int(counts.get("S", 0)),
                "trade_vendor_side_n": int(counts.get("N", 0)),
                "trade_vendor_side_other": other,
                "trade_vendor_side_missing": missing,
                "trade_vendor_n_time_distribution": _minute_distribution(n_times),
            }
        )

    cancel_detail: dict[str, object] = {
        "cancel_vendor_side_status": FIELD_UNAVAILABLE,
        "cancel_vendor_side_total": int(len(cancels)),
        "cancel_vendor_side_comparable": 0,
        "cancel_vendor_side_agree": 0,
        "cancel_vendor_side_mismatch": 0,
        "cancel_vendor_side_missing_or_unresolved": int(len(cancels)),
        "cancel_vendor_side_agreement_rate": float("nan"),
    }
    if "vendor_cancel_side_raw" in frame.columns and "side" in frame.columns:
        positive = orders[orders["order_id"].gt(0)].copy()
        positive["order_side_audit"] = positive["side"].map(_normalise_side_value)
        unique = positive.groupby("order_id", sort=False).filter(
            lambda group: len(group) == 1
        )
        order_side = unique.set_index("order_id")["order_side_audit"]
        vendor_cancel = cancels["vendor_cancel_side_raw"].map(_normalise_side_value)
        recovered = cancels["order_id"].map(order_side)
        comparable = vendor_cancel.isin(["B", "S"]) & recovered.isin(["B", "S"])
        agrees = comparable & vendor_cancel.eq(recovered)
        mismatches = comparable & vendor_cancel.ne(recovered)
        comparable_count = int(comparable.sum())
        agree_count = int(agrees.sum())
        cancel_detail.update(
            {
                "cancel_vendor_side_status": "available",
                "cancel_vendor_side_comparable": comparable_count,
                "cancel_vendor_side_agree": agree_count,
                "cancel_vendor_side_mismatch": int(mismatches.sum()),
                "cancel_vendor_side_missing_or_unresolved": int(
                    len(cancels) - comparable_count
                ),
                "cancel_vendor_side_agreement_rate": _rate(
                    agree_count, comparable_count
                ),
            }
        )

    formal_detail: dict[str, object] = {
        "vendor_formal_status": FIELD_UNAVAILABLE,
        "vendor_formal_total": 0,
        "vendor_formal_comparable": 0,
        **{f"vendor_formal_{state}": 0 for state in VENDOR_FORMAL_STATES},
        "vendor_formal_agreement_rate": float("nan"),
    }
    if formal_lifecycle is not None:
        states = _unique_formal_vendor_states(formal_lifecycle)
        counts = pd.Series(list(states.values()), dtype="object").value_counts()
        comparable = int(counts.get("agree", 0) + counts.get("disagree", 0))
        agree = int(counts.get("agree", 0))
        formal_detail.update(
            {
                "vendor_formal_status": "available",
                "vendor_formal_total": len(states),
                "vendor_formal_comparable": comparable,
                **{
                    f"vendor_formal_{state}": int(counts.get(state, 0))
                    for state in VENDOR_FORMAL_STATES
                },
                "vendor_formal_agreement_rate": _rate(agree, comparable),
            }
        )
    return {**trade_detail, **cancel_detail, **formal_detail}


def _unique_formal_vendor_states(lifecycle: pd.DataFrame) -> dict[int, str]:
    if "trade_events" not in lifecycle.columns:
        raise ValueError("formal lifecycle is missing trade_events")
    states: dict[int, str] = {}
    for child_events in lifecycle["trade_events"]:
        if child_events is None:
            continue
        for event in child_events:
            seq = int(event["seq"])
            state = str(event["vendor_agrees_formal"])
            if state not in VENDOR_FORMAL_STATES:
                raise ValueError(f"unexpected vendor/formal state: {state!r}")
            if seq in states and states[seq] != state:
                raise ValueError(f"conflicting vendor/formal states for trade seq={seq}")
            states[seq] = state
    return states


def _normalise_side_value(value: object) -> object:
    if value is None or pd.isna(value):
        return pd.NA
    if isinstance(value, (bytes, bytearray)):
        text = value.decode("ascii", errors="ignore")
    else:
        text = str(value)
    normalised = text.strip().upper()
    return normalised if normalised else pd.NA


def _minute_distribution(timestamps: pd.Series) -> str:
    if timestamps.empty:
        return "N=0"
    counts = timestamps.dt.strftime("%H:%M").value_counts().sort_index()
    return "; ".join(f"{minute}={int(count)}" for minute, count in counts.items())


def _daily_side_summary(summaries: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for date, group in summaries.groupby("date", sort=True):
        trade_available = group["trade_vendor_side_status"].eq("available").any()
        cancel_available = group["cancel_vendor_side_status"].eq("available").any()
        formal_available = group["vendor_formal_status"].eq("available").any()
        cancel_comparable = _sum_int(group, "cancel_vendor_side_comparable")
        cancel_agree = _sum_int(group, "cancel_vendor_side_agree")
        formal_comparable = _sum_int(group, "vendor_formal_comparable")
        formal_agree = _sum_int(group, "vendor_formal_agree")
        rows.append(
            {
                "date": date,
                "trade B/S/N": (
                    f"{_sum_int(group, 'trade_vendor_side_b')} / "
                    f"{_sum_int(group, 'trade_vendor_side_s')} / "
                    f"{_sum_int(group, 'trade_vendor_side_n')}"
                    if trade_available
                    else FIELD_UNAVAILABLE
                ),
                "N data_time分钟分布": (
                    _merge_minute_distributions(
                        group["trade_vendor_n_time_distribution"]
                    )
                    if trade_available
                    else FIELD_UNAVAILABLE
                ),
                "cancel方向一致率": (
                    _percent(_rate(cancel_agree, cancel_comparable))
                    if cancel_available
                    else FIELD_UNAVAILABLE
                ),
                "vendor/formal一致率": (
                    _percent(_rate(formal_agree, formal_comparable))
                    if formal_available
                    else FIELD_UNAVAILABLE
                ),
                "vendor N / formal不可判定 / vendor缺失": (
                    f"{_sum_int(group, 'vendor_formal_vendor_n')} / "
                    f"{_sum_int(group, 'vendor_formal_formal_undetermined')} / "
                    f"{_sum_int(group, 'vendor_formal_vendor_missing')}"
                    if formal_available
                    else FIELD_UNAVAILABLE
                ),
            }
        )
    return pd.DataFrame(rows)


def _merge_minute_distributions(values: pd.Series) -> str:
    counts: dict[str, int] = {}
    for value in values:
        text = str(value)
        if text in {FIELD_UNAVAILABLE, "N=0"}:
            continue
        for item in text.split("; "):
            minute, raw_count = item.split("=", 1)
            counts[minute] = counts.get(minute, 0) + int(raw_count)
    if not counts:
        return "N=0"
    return "; ".join(f"{minute}={counts[minute]}" for minute in sorted(counts))


def _timestamps_as_ns(timestamps: pd.Series) -> np.ndarray:
    array = timestamps.array
    if hasattr(array, "as_unit"):
        return np.asarray(array.as_unit("ns").asi8, dtype="int64")
    return np.asarray(pd.DatetimeIndex(timestamps).view("int64"), dtype="int64")


def _timestamp_dtype_unit(series: pd.Series) -> str:
    dtype = series.dtype
    unit = getattr(dtype, "unit", None)
    if unit is not None:
        return str(unit)
    try:
        return str(np.datetime_data(dtype)[0])
    except (TypeError, ValueError):
        return "unknown"


def _infer_resolution_ns(timestamp_ns: np.ndarray, channels: np.ndarray) -> int:
    resolution = 0
    for channel in pd.unique(channels):
        values = timestamp_ns[channels == channel]
        positive = np.diff(values)
        positive = positive[positive > 0]
        if len(positive):
            resolution = gcd(resolution, int(np.gcd.reduce(positive)))
    remainders = np.unique(timestamp_ns % 1_000_000_000)
    if len(remainders) > 1:
        resolution = gcd(resolution, int(np.gcd.reduce(np.diff(remainders))))
    return resolution or 1_000_000_000


def _rate(numerator: int, denominator: int) -> float:
    return float(numerator) / denominator if denominator else float("nan")


def _sum_int(frame: pd.DataFrame, column: str) -> int:
    return int(pd.to_numeric(frame[column], errors="coerce").fillna(0).sum())


def _percent(value: object) -> str:
    number = float(value)
    return "NA" if not np.isfinite(number) else f"{number:.6%}"


def _format_number(value: object) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:g}"


def _markdown_table(frame: pd.DataFrame) -> str:
    def cell(value: object) -> str:
        if value is None or (not isinstance(value, str) and pd.isna(value)):
            return "NA"
        if isinstance(value, (float, np.floating)):
            return _format_number(value)
        return str(value).replace("|", "\\|").replace("\n", " ")

    columns = [str(column) for column in frame.columns]
    lines = [
        "| " + " | ".join(columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    lines.extend(
        "| " + " | ".join(cell(value) for value in row) + " |"
        for row in frame.itertuples(index=False, name=None)
    )
    return "\n".join(lines)
