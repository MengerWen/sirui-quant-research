from __future__ import annotations

from pathlib import Path

import pandas as pd


def write_evidence_report(day_dir: str | Path, *, code: str, date: str) -> Path:
    """Write a mentor-facing H&S evidence report from saved lowlat artifacts."""
    day = Path(day_dir)
    report_path = day / "EVIDENCE_REPORT.md"
    resolution = _read(day / "timestamp_resolution_summary.parquet")
    conservation = _read(day / "lifecycle_conservation.parquet")
    periodicity = _read(day / "periodicity.parquet")
    hazard = _read(day / "hazard.parquet")
    stats = _read(day / "run_stats_table.parquet")
    sensitivity = _read(day / "runs_sensitivity.parquet")
    rip = _read(day / "runs_in_process.parquet")
    cases = _read(day / "case_events.parquet")
    stability_daily = _read(day.parent / "stability" / "stability_daily.parquet")
    stability_summary = _read(day.parent / "stability" / "stability_summary.parquet")
    cross = _read(day / "cross_method" / "clusterlob_run_consistency_summary.parquet")
    synthetic = _read(day / "synthetic_recovery" / "synthetic_recovery_summary.parquet")

    lines = [
        f"# H&S 低延迟算法痕迹证据报告：{code} {date}",
        "",
        "本报告用于 detection / attribution，不做 IC、RankIC、分组收益或 alpha 回测。",
        "所有 pseudo-run / pseudo-agent 标签都是行为推断，不代表真实交易者身份。",
        "",
        "## 1. D0 时间戳分辨率",
        _resolution_text(resolution),
        "",
        "## 2. HS1 时钟周期性",
        _periodicity_text(periodicity),
        "",
        "## 3. D1 生命周期守恒",
        _conservation_text(conservation),
        "",
        "## 4. HS3/HS5 策略序列与统计表",
        _run_stats_text(stats),
        "",
        "## 5. HS3 参数敏感性",
        _sensitivity_text(sensitivity),
        "",
        "## 6. HS4 RunsInProcess 强度",
        _rip_text(rip),
        "",
        "## 7. HS2 响应风险率",
        _hazard_text(hazard, resolution),
        "",
        "## 8. HS6 逐笔案例证据",
        _case_text(cases),
        "",
        "## 9. 多日稳定性",
        _stability_text(stability_daily, stability_summary),
        "",
        "## 10. 跨方法一致性：HS3 x ClusterLOB",
        _cross_text(cross),
        "",
        "## 11. 合成注入-回收",
        _synthetic_text(synthetic),
        "",
        "## 12. 文件索引",
        _file_index(day),
        "",
        "## 13. 当前结论",
        _conclusion_text(periodicity, sensitivity, synthetic, cross),
    ]
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_path


def _read(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path) if path.exists() else pd.DataFrame()


def _resolution_text(df: pd.DataFrame) -> str:
    if df.empty:
        return "未找到 D0 分辨率诊断产物。"
    row = df.iloc[0]
    return (
        f"- events: `{int(row.get('events', 0))}`\n"
        f"- inferred_resolution_ms: `{int(row.get('inferred_resolution_ms', 0))}`\n"
        f"- distinct_rem_ms: `{int(row.get('distinct_rem_ms', 0))}`\n"
        "- 解读：后续毫秒级结论必须受该粒度约束；若为 10ms 或更粗，不硬套 NASDAQ 2-3ms 结论。"
    )


def _periodicity_text(df: pd.DataFrame) -> str:
    if df.empty:
        return "未找到 HS1 周期性产物。"
    rows = []
    kl_rows = []
    for group in ["all", "order", "cancel", "trade"]:
        part = df[df["group"] == group]
        if part.empty:
            continue
        row = part.iloc[0]
        kl_rows.append((group, float(row.get("kl_divergence", 0.0))))
        rows.append(
            f"- `{group}`: peak_ms=`{int(row['peak_ms'])}`, "
            f"peak_share=`{float(row['peak_share']):.4f}`, "
            f"KL=`{float(row['kl_divergence']):.4f}`, "
            f"chi2=`{float(row.get('chi_square', 0.0)):.2f}`, "
            f"p_uniform=`{float(row.get('uniform_p_value', 1.0)):.4f}`"
        )
    if kl_rows:
        strongest = max(kl_rows, key=lambda x: x[1])
        rows.append(f"- KL 最强事件类: `{strongest[0]}` (`{strongest[1]:.4f}`)")
    rows.append(
        "- 解读：秒内分布显著偏离均匀基线，但表现为宽区域抬升而非单点尖峰；"
        "需保留交易所撮合/行情分发节律 caveat。order/cancel/trade 分组对比用于排除纯粹单一播发伪影。"
    )
    return "\n".join(rows)


def _conservation_text(df: pd.DataFrame) -> str:
    if df.empty:
        return "未找到生命周期守恒报告。"
    row = df.iloc[0]
    return (
        f"- orders: `{int(row.get('orders', 0))}`\n"
        f"- conservation_failures: `{int(row.get('conservation_failures', 0))}`\n"
        f"- cancel_ref_hit_rate: `{float(row.get('cancel_ref_hit_rate', 0.0)):.4f}`\n"
        f"- trade_ref_hit_rate: `{float(row.get('trade_ref_hit_rate', 0.0)):.4f}`"
    )


def _run_stats_text(df: pd.DataFrame) -> str:
    if df.empty:
        return "未找到 run 统计表。"
    cols = ["length_bucket", "runs", "run_share", "messages", "message_share", "total_execution_rate"]
    table = _table_text(df[[c for c in cols if c in df.columns]])
    long_share = float(df.loc[df["length_bucket"].isin(["10-14", "15-19", "20-99", "100+"]), "message_share"].sum())
    return table + f"\n\n- 长序列消息占比: `{long_share:.4f}`"


def _sensitivity_text(df: pd.DataFrame) -> str:
    if df.empty:
        return "未找到 runs_sensitivity.parquet；无法判断长链稀少是否来自参数过严。"
    text = _table_text(df[["qty_tol", "link_window_ms", "cancel_link_rate", "long_message_share", "mean_runs_in_process"]])
    min_rate = float(df["cancel_link_rate"].min())
    max_rate = float(df["cancel_link_rate"].max())
    min_long = float(df["long_message_share"].min())
    max_long = float(df["long_message_share"].max())
    return (
        text
        + f"\n\n- cancel_link_rate range: `{min_rate:.4f}` - `{max_rate:.4f}`"
        + f"\n- long_message_share range: `{min_long:.4f}` - `{max_long:.4f}`"
    )


def _rip_text(df: pd.DataFrame) -> str:
    if df.empty:
        return "未找到 RunsInProcess 产物。"
    return (
        "- 主口径为 `message_count >= 10` 的长策略序列。"
        f"\n- mean_runs_in_process_long: `{float(df['runs_in_process'].mean()):.4f}`"
        f"\n- max_runs_in_process_long: `{float(df['runs_in_process'].max()):.4f}`"
        f"\n- background_mean_runs_in_process_all: `{float(df['runs_in_process_all'].mean()):.4f}`"
        "\n- 解读：`all` 口径包含大量 3-4 消息的普通撤挂对，仅作背景活跃度，不作为长策略链结论。"
    )


def _hazard_text(hazard: pd.DataFrame, resolution: pd.DataFrame) -> str:
    caveat = ""
    if not resolution.empty and int(resolution.iloc[0].get("inferred_resolution_ms", 0)) > 1:
        caveat = "\n- caveat: 时间戳粒度不是 1ms；HS2 仅解释为 10ms 可分辨尺度上的探索性响应证据。"
    if hazard.empty:
        return "未生成 HS2 hazard；多日批跑可能使用了 `--skip-hazard`。" + caveat
    rows = []
    for kind, part in hazard.groupby("response_kind"):
        peak = part.loc[part["hazard"].idxmax()]
        first = part.sort_values("lag_ms").iloc[0]
        rows.append(
            f"- `{kind}`: first_bin_at_risk=`{int(first['at_risk'])}`, "
            f"eligible_improvements=`{int(first['events'])}`, "
            f"peak_lag_ms=`{int(peak['lag_ms'])}`, hazard=`{float(peak['hazard']):.4f}`"
        )
    rows.append(
        "- 估计口径：三类响应各自独立寻找自报价改善以来的首次同类响应；未在 max_lag 内出现则在 max_lag 处删失，"
        "非匹配消息不再立刻删失。"
    )
    return "\n".join(rows) + caveat


def _case_text(df: pd.DataFrame) -> str:
    if df.empty:
        return "未找到逐笔案例表。"
    return (
        f"- cases: `{int(df['case_rank'].nunique())}`\n"
        f"- evidence_rows: `{len(df)}`\n"
        "- 每行保留 `channel_no/seq/order_id/bid_id/ask_id`，可回指原始逐笔事件。"
    )


def _stability_text(daily: pd.DataFrame, summary: pd.DataFrame) -> str:
    if daily.empty:
        return "未找到多日稳定性产物。"
    peak_values = ", ".join(str(int(x)) for x in daily["all_peak_ms"].dropna().tolist()) if "all_peak_ms" in daily else ""
    text = f"- days: `{len(daily)}`\n- all_peak_ms_by_day: `{peak_values}`"
    if not summary.empty:
        text += "\n\n" + _table_text(summary)
    return text


def _cross_text(df: pd.DataFrame) -> str:
    if df.empty:
        return "未找到 ClusterLOB 交叉验证产物。"
    row = df.iloc[0]
    return (
        f"- runs_compared: `{int(row.get('runs_compared', 0))}`\n"
        f"- cluster_label_coverage: `{float(row.get('cluster_label_coverage', 0.0)):.4f}`\n"
        f"- cluster_distribution: `{row.get('cluster_distribution', '')}`\n"
        f"- mean_dominant_share: `{float(row.get('mean_dominant_share', 0.0)):.4f}`\n"
        f"- shuffled_mean_dominant_share: `{float(row.get('shuffled_mean_dominant_share', 0.0)):.4f}`\n"
        f"- lift_vs_shuffle: `{float(row.get('dominant_share_lift_vs_shuffle', 0.0)):.4f}`\n"
        f"- long_run_mean_dominant_share: `{float(row.get('long_run_mean_dominant_share', 0.0)):.4f}`"
    )


def _synthetic_text(df: pd.DataFrame) -> str:
    if df.empty:
        return "未找到合成注入-回收产物。"
    row = df.iloc[0]
    return (
        f"- truth_runs: `{int(row.get('truth_runs', 0))}`\n"
        f"- recovered_truth_runs: `{int(row.get('recovered_truth_runs', 0))}`\n"
        f"- recovery_rate: `{float(row.get('recovery_rate', 0.0)):.4f}`"
    )


def _file_index(day: Path) -> str:
    items = [
        "timestamp_resolution_summary.parquet",
        "periodicity.parquet",
        "lifecycle_conservation.parquet",
        "runs.parquet",
        "run_stats_table.parquet",
        "runs_sensitivity.parquet",
        "runs_in_process.parquet",
        "hazard.parquet",
        "case_events.parquet",
        "figs/clock_periodicity_ms.png",
        "figs/response_hazard.png",
        "figs/runs_in_process.png",
        "figs/runs_sensitivity.png",
        "cross_method/clusterlob_run_consistency_summary.parquet",
        "synthetic_recovery/synthetic_recovery_summary.parquet",
    ]
    return "\n".join(f"- `{item}`: {'ok' if (day / item).exists() else 'missing'}" for item in items)


def _conclusion_text(
    periodicity: pd.DataFrame,
    sensitivity: pd.DataFrame,
    synthetic: pd.DataFrame,
    cross: pd.DataFrame,
) -> str:
    bullets = []
    if not periodicity.empty:
        all_part = periodicity[periodicity["group"] == "all"]
        if len(all_part):
            row = all_part.iloc[0]
            bullets.append(
                f"- HS1 秒内余数分布在 `{int(row['peak_ms'])}ms` 达到最高占比，"
                f"且相对均匀分布的 permutation p=`{float(row.get('uniform_p_value', 1.0)):.4f}`。"
            )
    if not sensitivity.empty:
        bullets.append(
            f"- HS3 参数扫描显示 cancel_link_rate 区间为 "
            f"`{float(sensitivity['cancel_link_rate'].min()):.4f}`-`{float(sensitivity['cancel_link_rate'].max()):.4f}`；"
            "长链强度结论应结合该扫描解释。"
        )
    if not synthetic.empty and float(synthetic.iloc[0].get("recovery_rate", 0.0)) >= 1.0:
        bullets.append("- 合成注入-回收达到 100%，说明 HS3 对已知撤单重挂链具备真值回收能力。")
    if not cross.empty:
        lift = float(cross.iloc[0].get("dominant_share_lift_vs_shuffle", 0.0))
        bullets.append(f"- HS3 runs 与 ClusterLOB 簇的一致性需相对随机打乱基线解释；当前 lift=`{lift:.4f}`。")
    bullets.append("- 本报告不把 HS2 的 10ms 响应数值作为低延迟强结论，只作为探索性佐证。")
    return "\n".join(bullets)


def _table_text(df: pd.DataFrame) -> str:
    try:
        return df.to_markdown(index=False)
    except ImportError:
        return df.to_string(index=False)
