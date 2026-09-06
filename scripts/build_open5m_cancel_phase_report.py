#!/usr/bin/env python3
"""Write a phase factor evaluation report and 24 inspectable notebooks."""
import argparse
import json
from pathlib import Path
import nbformat as nbf
import pandas as pd
from run_open5m_cancel_phase_panel import cancel_phase_columns, atomic_json, file_hash


def build_report(evaluation, output, revision):
    evaluation, output = Path(evaluation), Path(output)
    summary = pd.read_parquet(evaluation / "period_summary.parquet")
    coverage = pd.read_parquet(evaluation / "coverage.parquet")
    spreads = pd.read_parquet(evaluation / "decile_spread_summary.parquet")
    redundancy = json.loads((evaluation / "redundancy.json").read_text())
    manifest = json.loads((evaluation / "evaluation_manifest.json").read_text())
    dates = manifest["dates"]
    scope = "2024—2026Q2" if len(dates) == 601 else "2026H1"
    output.mkdir(parents=True, exist_ok=True)
    text = (f"# 24 个撤单相位因子：{scope} 评价\n\n"
            f"因子 revision：`{revision}`；评价 revision：`{manifest.get('evaluation_revision')}`。"
            f"研究区间为 {dates[0]} 至 {dates[-1]}，共 {len(dates)} 个交易日。\n\n"
            "本次属于冻结定义的小规模有效性筛查。相位周期、核带宽和方法设计曾参考截至 2026H1 的材料，"
            "因此本区间不属于盲样本或最终样本外确认。结果不能单独证明可交易性或未来收益。\n\n"
            "IC 和 Rank IC 使用每日横截面成对非缺失样本，至少 30 只股票；ICIR 使用每日 Rank IC 的样本标准差，不年化。"
            "分组收益为等权十分组 top-minus-bottom 毛收益，未计交易成本；t 值为朴素统计。\n\n"
            "## 总体、季度和逐月结果\n\n" + summary.to_markdown(index=False) + "\n\n"
            "## 覆盖率\n\n" + coverage.groupby("formal_column")["finite_fraction"].mean().to_markdown() + "\n\n"
            "## 分组毛收益\n\n" + spreads.to_markdown(index=False) + "\n\n"
            f"## 因子冗余\n\n完整样本有效秩：{redundancy['effective_rank']}。相关矩阵和特征值见 evaluation 文件。"
            "这些统计只描述相关关系，因子去留由人工决定。\n")
    path = output / ("2026-09-06-cancel-phase-2024-2026q2-evaluation.md" if len(dates) == 601
                     else "2026-09-05-cancel-phase-2026h1-evaluation.md")
    path.write_text(text, encoding="utf-8")
    return path


def build_phase_notebooks(output, registry_hash, scope="2026H1"):
    output = Path(output)
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("phase notebook root must be fresh")
    output.mkdir(parents=True, exist_ok=True)
    entries = []
    for i, col in enumerate(cancel_phase_columns()):
        path = output / f"cph-{i + 1:02}.ipynb"
        book = nbf.v4.new_notebook(cells=[
            nbf.v4.new_markdown_cell(f"# {col}\n\n{scope} 有效性筛查；非盲样本。毛收益未计交易成本。"),
            nbf.v4.new_code_cell("from pathlib import Path\nimport pandas as pd\nEVALUATION = Path('../evaluation')\n" + f"FACTOR = {col!r}\n"),
            *[nbf.v4.new_code_cell(f"table = pd.read_parquet(EVALUATION / '{name}.parquet')\ntable.loc[table.formal_column.eq(FACTOR)]")
              for name in ("period_summary", "daily_ic", "coverage", "stability", "decile_spread")],
        ])
        nbf.validate(book)
        nbf.write(book, path)
        entries.append(dict(formal_column=col, relative_path=path.name, sha256=file_hash(path)))
    atomic_json(output / "NOTEBOOK_INDEX.json", dict(factor_count=24, registry_hash=registry_hash, notebooks=entries))
    return output / "NOTEBOOK_INDEX.json", tuple(output / entry["relative_path"] for entry in entries)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("evaluation", "output", "revision"):
        p.add_argument("--" + name, required=True)
    args = p.parse_args()
    build_report(**vars(args))
