from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import yaml

from ..paths import anchor_stock_day_path, anchors_path, quant_seats_path


@dataclass(frozen=True)
class AnchorDiagnosticsResult:
    path: Path
    active_rows: int
    passive_rows: int
    noise_rows: int


def write_anchor_diagnostics(output_root: str | Path) -> AnchorDiagnosticsResult:
    output_root = Path(output_root)
    stock_day_path = anchor_stock_day_path(output_root)
    if not stock_day_path.exists():
        raise FileNotFoundError(stock_day_path)
    day = pd.read_parquet(stock_day_path)
    out_path = anchors_path(output_root) / "anchor_diagnostics.md"
    quant = _read_quant_seats(quant_seats_path(output_root))
    lines = [
        "# Anchor Diagnostics",
        "",
        f"- generated_at: `{pd.Timestamp.now().isoformat(timespec='seconds')}`",
        f"- stock_day_rows: `{len(day)}`",
        f"- codes: `{day['code'].nunique() if 'code' in day else 0}`",
        f"- dates: `{day['date'].nunique() if 'date' in day else 0}`",
        "",
        "## Quant Seats",
        "",
        f"- manual: `{len(quant.get('manual_names', []))}`",
        f"- behavioral: `{len(quant.get('behavioral_names', []))}`",
        f"- default: `{len(quant.get('default_names', []))}`",
        f"- union: `{len(set(quant.get('manual_names', []) + quant.get('behavioral_names', []) + quant.get('default_names', [])))}`",
        "",
        "## Anchor Counts",
        "",
        _count_table(day),
        "",
        "## Active Branches",
        "",
        _active_section(day),
        "",
        "## Noise Branches",
        "",
        _noise_section(day),
        "",
        "## Passive Buyback Distribution",
        "",
        _passive_section(day),
        "",
        "## Conclusion",
        "",
        _conclusion(day),
        "",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return AnchorDiagnosticsResult(
        path=out_path,
        active_rows=_sum(day, "anchor_active"),
        passive_rows=_sum(day, "anchor_passive"),
        noise_rows=_sum(day, "anchor_noise"),
    )


def _read_quant_seats(path: Path) -> dict:
    if not path.exists():
        return {}
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return payload if isinstance(payload, dict) else {}


def _count_table(day: pd.DataFrame) -> str:
    rows = ["| anchor | rows | codes | dates |", "|---|---:|---:|---:|"]
    for col in ["anchor_active", "anchor_passive", "anchor_noise"]:
        hit = day[pd.to_numeric(day.get(col, 0), errors="coerce").fillna(0).eq(1)]
        rows.append(f"| {col} | {len(hit)} | {hit['code'].nunique() if 'code' in hit else 0} | {hit['date'].nunique() if 'date' in hit else 0} |")
    return "\n".join(rows)


def _active_section(day: pd.DataFrame) -> str:
    before_rule = pd.to_datetime(day.get("date"), errors="coerce").lt(pd.Timestamp("2024-07-11"))
    short = pd.to_numeric(day.get("margin_short_ratio"), errors="coerce")
    quant_rows = _sum(day, "lhb_quant_seat")
    margin_coverage = int((before_rule & short.notna()).sum())
    margin_positive = int((before_rule & short.gt(0)).sum())
    p90 = short[before_rule & short.notna()].quantile(0.90) if short[before_rule & short.notna()].notna().any() else pd.NA
    p90_hits = int((before_rule & short.ge(p90)).sum()) if pd.notna(p90) else 0
    return "\n".join(
        [
            f"- lhb_quant_seat rows: `{quant_rows}`",
            f"- pre_2024_07_11 rows: `{int(before_rule.sum())}`",
            f"- margin_short_ratio coverage before rule: `{margin_coverage}`",
            f"- margin_short_ratio positive before rule: `{margin_positive}`",
            f"- margin_short_ratio P90 hits before rule: `{p90_hits}`",
        ]
    )


def _noise_section(day: pd.DataFrame) -> str:
    yaogu = _sum(day, "yaogu_flag")
    buy = pd.to_numeric(day.get("margin_buy_ratio"), errors="coerce")
    p90 = buy.dropna().quantile(0.90) if buy.notna().any() else pd.NA
    buy_hits = int(buy.ge(p90).sum()) if pd.notna(p90) else 0
    return "\n".join([f"- yaogu_flag rows: `{yaogu}`", f"- margin_buy_ratio P90 hits: `{buy_hits}`"])


def _passive_section(day: pd.DataFrame) -> str:
    buyback = day[pd.to_numeric(day.get("buyback_window", 0), errors="coerce").fillna(0).eq(1)].copy()
    if buyback.empty:
        return "No buyback_window rows."
    buyback["_month"] = pd.to_datetime(buyback["date"], errors="coerce").dt.strftime("%Y-%m")
    by_month = buyback.groupby("_month").size().sort_values(ascending=False).head(10)
    rows = ["| month | rows |", "|---|---:|"]
    rows.extend(f"| {month} | {int(value)} |" for month, value in by_month.items())
    return "\n".join(rows)


def _conclusion(day: pd.DataFrame) -> str:
    active = _sum(day, "anchor_active")
    noise = _sum(day, "anchor_noise")
    total = max(len(day), 1)
    pieces = []
    if active / total < 0.001:
        pieces.append("active coverage is sparse; L1 active-axis power is likely limited unless the wide panel is targeted to active-anchor dates/codes or active sources are expanded.")
    if noise / total < 0.001:
        pieces.append("noise coverage is sparse; noise-axis estimates should be treated as coverage-limited.")
    if not pieces:
        pieces.append("anchor coverage appears sufficient for first-pass L1 tests.")
    return " ".join(pieces)


def _sum(day: pd.DataFrame, col: str) -> int:
    return int(pd.to_numeric(day.get(col, 0), errors="coerce").fillna(0).sum())
