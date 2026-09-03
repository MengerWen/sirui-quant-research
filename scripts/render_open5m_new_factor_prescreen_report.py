#!/usr/bin/env python3
"""Render the fixed Page A-F actual-only mechanism prescreen report."""

from __future__ import annotations

import argparse
import hashlib
from html import escape
import json
import os
from pathlib import Path
from typing import Mapping, Sequence

import pandas as pd


MACHINE_FILES = (
    "quality.json",
    "candidate_summary.parquet",
    "shape_bins.parquet",
    "actual_summary.parquet",
    "daily_persistence.parquet",
    "top_modes.parquet",
    "PRESCREEN_RESULT.json",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _mapping(value: object, *, name: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping")
    return {str(key): item for key, item in value.items()}


def _json_table(value: Mapping[str, object], *, source: str) -> str:
    frame = pd.DataFrame(
        [{"field": key, "value": json.dumps(item, ensure_ascii=False)} for key, item in value.items()]
    )
    return _frame_table(frame, source=source)


def _frame_table(frame: pd.DataFrame, *, source: str) -> str:
    return (
        f'<div class="machine-table" data-source="{escape(source)}">'
        + frame.to_html(index=False, border=0, classes="data", na_rep="")
        + "</div>"
    )


def _validate_shape_conservation(shape: pd.DataFrame) -> None:
    required = {
        "candidate_id",
        "date",
        "period",
        "stratum",
        "coordinate",
        "count",
        "total",
        "mass",
    }
    missing = sorted(required.difference(shape.columns))
    if missing:
        raise ValueError(f"shape bins are missing columns: {missing}")
    for _, group in shape.groupby(
        ["candidate_id", "date", "period", "stratum"], sort=True, dropna=False
    ):
        totals = pd.to_numeric(group["total"], errors="coerce")
        counts = pd.to_numeric(group["count"], errors="coerce")
        masses = pd.to_numeric(group["mass"], errors="coerce")
        if (
            totals.isna().any()
            or counts.isna().any()
            or masses.isna().any()
            or totals.nunique() != 1
            or int(counts.sum()) != int(totals.iloc[0])
            or abs(float(masses.sum()) - 1.0) > 1e-9
        ):
            raise ValueError("shape-bin conservation failed")


def render_report(*, run_root: str | Path, output_html: str | Path) -> Path:
    root = Path(run_root).expanduser().resolve()
    paths = {name: root / name for name in MACHINE_FILES}
    missing = [name for name, path in paths.items() if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"prescreen report inputs are missing: {missing}")

    quality = _mapping(
        json.loads(paths["quality.json"].read_text(encoding="utf-8")),
        name="quality",
    )
    result = _mapping(
        json.loads(paths["PRESCREEN_RESULT.json"].read_text(encoding="utf-8")),
        name="PRESCREEN_RESULT",
    )
    candidate_summary = pd.read_parquet(paths["candidate_summary.parquet"])
    shape = pd.read_parquet(paths["shape_bins.parquet"])
    actual_summary = pd.read_parquet(paths["actual_summary.parquet"])
    daily = pd.read_parquet(paths["daily_persistence.parquet"])
    top = pd.read_parquet(paths["top_modes.parquet"])
    _validate_shape_conservation(shape)
    required_actual = {"candidate_id", "coordinate", "actual", "actual_mass", "rank"}
    missing_actual = sorted(required_actual.difference(actual_summary.columns))
    if missing_actual:
        raise ValueError(f"actual summary is missing columns: {missing_actual}")

    hashes = pd.DataFrame(
        [
            {"machine_file": name, "sha256": _sha256(path)}
            for name, path in paths.items()
        ]
    )
    periods = (
        shape.groupby(["candidate_id", "period", "coordinate"], sort=True)[
            ["count", "total"]
        ]
        .sum()
        .reset_index()
    )
    result_summary = {
        "schema_version": result.get("schema_version"),
        "workflow_status": result.get("workflow_status"),
        "candidates": result.get("candidates", []),
    }
    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>新因子机制预查</title>
<style>
:root{{--ink:#17202a;--muted:#667085;--line:#d0d5dd;--panel:#f8fafc;--accent:#2457d6}}
body{{font-family:Arial,"Microsoft YaHei",sans-serif;color:var(--ink);margin:0;background:#eef2f6}}
main{{max-width:1400px;margin:auto;padding:24px}}
header,.page{{background:white;border:1px solid var(--line);border-radius:12px;padding:22px;margin-bottom:18px}}
.banner{{font-weight:800;color:#9b1c1c;letter-spacing:.04em}}
.contract{{color:var(--muted)}}
table{{border-collapse:collapse;width:100%;font-size:13px}}
th,td{{border-bottom:1px solid var(--line);padding:7px;text-align:right}}
th:first-child,td:first-child{{text-align:left}}
.machine-table{{overflow:auto;margin:12px 0 20px}}
.trace{{font-family:monospace;color:var(--muted);font-size:12px}}
</style>
</head>
<body><main>
<header>
<h1>新因子机制预查</h1>
<p class="banner">NO FORWARD-RETURN LABELS USED</p>
<p class="contract">只报告真实数据的原生形状、跨日稳定性、覆盖率和人工决策状态。任务不生成随机对照，也不读取 09:35 后收益。</p>
</header>
<section class="page" id="page-a">
<h2>Page A · 数据口径与质量门</h2>
{_json_table(quality, source="quality.json")}
{_frame_table(candidate_summary, source="candidate_summary.parquet")}
</section>
<section class="page" id="page-b" data-shared-x="true">
<h2>Page B · 原生形状</h2>
<p class="contract">保留机器表中的原生坐标，不做 KDE 平滑。</p>
{_frame_table(shape, source="shape_bins.parquet")}
</section>
<section class="page" id="page-c" data-shared-x="true">
<h2>Page C · 实际分布摘要</h2>
<p class="contract">按真实样本频数排序；本页不提供随机基线、超额或显著性判断。</p>
{_frame_table(actual_summary, source="actual_summary.parquet")}
</section>
<section class="page" id="page-d">
<h2>Page D · 逐日持续性</h2>
{_frame_table(daily, source="daily_persistence.parquet")}
</section>
<section class="page" id="page-e">
<h2>Page E · 分时期与混淆分层</h2>
{_frame_table(periods, source="shape_bins.parquet")}
</section>
<section class="page" id="page-f">
<h2>Page F · Top 模态与停止结论</h2>
{_frame_table(top, source="top_modes.parquet")}
{_json_table(result_summary, source="PRESCREEN_RESULT.json")}
<h3>机器表哈希</h3>
{_frame_table(hashes, source="candidate_summary.parquet")}
</section>
</main></body></html>
"""
    target = Path(output_html).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(html, encoding="utf-8")
    os.replace(temporary, target)
    return target


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--output-html", type=Path)
    args = parser.parse_args(argv)
    output = args.output_html or args.run_root / "mechanism_prescreen.html"
    print(render_report(run_root=args.run_root, output_html=output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
