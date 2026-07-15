from __future__ import annotations

from pathlib import Path

import pandas as pd


def write_report(
    *,
    output_root: Path,
    factor: str,
    universe: list[str],
    dates: list[str],
    metrics: pd.DataFrame,
    plot_count: int,
) -> Path:
    report_dir = output_root / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    path = report_dir / f"{factor}_report.md"
    primary = metrics[
        (metrics["delta_s"].eq(1))
        & (metrics["W_s"].eq(10))
        & (metrics["h_s"].eq(10))
        & (metrics["label"].eq("mid"))
    ] if not metrics.empty else pd.DataFrame()
    lines = [
        f"# {factor} 因子报告",
        "",
        "## 样本",
        f"- universe: `{', '.join(universe)}`",
        f"- dates: `{', '.join(dates[:5])}{' ...' if len(dates) > 5 else ''}`",
        f"- 产出图表数量: `{plot_count}`",
        "",
        "## Phase A 说明",
        "Phase A 当前默认 universe 只有 1 只股票，因此截面 IC 不可用；主结论暂用 pooled IC 与时序 IC 做烟雾测试。扩展到 Phase B 篮子且满足 `min_xs_names` 后，同一框架会自动启用截面 IC、截面分组收益与多空换手。",
        "",
        "## Primary 规格",
        "`Delta=1s, W=10s, h=10s, label=mid`。",
        "",
    ]
    if not primary.empty:
        lines += ["| ic_mode | IC | Rank_IC | n_obs | LS_ret_bps | net_LS_bps | monotonic |", "|---|---:|---:|---:|---:|---:|---:|"]
        for _, row in primary.iterrows():
            lines.append(
                f"| {row['ic_mode']} | {_fmt(row['IC'])} | {_fmt(row['Rank_IC'])} | {int(row['n_obs']) if pd.notna(row['n_obs']) else ''} | {_fmt(row['LS_ret_bps'])} | {_fmt(row['net_LS_bps'])} | {_fmt(row['monotonic'])} |"
            )
    else:
        lines.append("Primary 指标未产生有效样本。")
    lines += [
        "",
        "## 方向解读",
        "`OFI_L1` 原始方向为净买压越大越预测未来上涨。本步骤目标是框架验收，不追求强 alpha；若短 horizon 的 mid pooled/time-series IC 为正或弱正，即视为方向合理的初步迹象。",
        "",
        "## Phase B 路径",
        "按任务书第 11 节生成深市 20 只左右篮子快照，将 `configs/default.yaml` 的 `universe` 改为篮子列表，`dates` 留空后重跑 `factor_lab.cli run`。届时截面 IC 与分组多空会自然成为主口径。",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def write_run_notes(
    *,
    output_root: Path,
    universe: list[str],
    dates: list[str],
    command: str,
    elapsed_s: float,
    issues: list[dict[str, str]],
    metrics: pd.DataFrame,
    filename: str = "RUN_NOTES.md",
) -> Path:
    path = output_root.parent / filename
    primary = metrics[
        (metrics["delta_s"].eq(1))
        & (metrics["W_s"].eq(10))
        & (metrics["h_s"].eq(10))
        & (metrics["label"].eq("mid"))
    ] if not metrics.empty else pd.DataFrame()
    lines = [
        "# RUN_NOTES",
        "",
        f"- command: `{command}`",
        f"- elapsed_s: `{elapsed_s:.2f}`",
        f"- universe: `{', '.join(universe)}`",
        f"- dates_count: `{len(dates)}`",
        f"- dates_head: `{', '.join(dates[:10])}`",
        "",
        "## 数据问题",
    ]
    if issues:
        for item in issues:
            lines.append(f"- {item.get('code')} {item.get('date')}: {item.get('issue')}")
    else:
        lines.append("- 未发现缺失快照或空连续竞价样本。")
    lines += ["", "## Phase A 主指标快照"]
    if not primary.empty:
        lines += primary.to_markdown(index=False).splitlines()
    else:
        lines.append("Primary 指标未产生有效样本。")
    lines += [
        "",
        "## 默认处理",
        "- 仓库与产物路径分别由 `SIRUI_REPO_ROOT`、`SIRUI_OUTPUT_ROOT` 解析，不依赖本机绝对路径。",
        "- 单票 Phase A 的分布、关系、池化分组图用于端到端链路验证；截面 IC 与真实多空换手等待 Phase B 篮子数据。",
        "- `received_time` 未读取，所有时间均使用快照 `dt`。",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _fmt(value: object) -> str:
    if pd.isna(value):
        return ""
    return f"{float(value):.6g}"
