# Factor Notebooks

每个因子使用一个 notebook。研究时只需要复制 `FACTOR_TEMPLATE.ipynb`，然后修改两个位置：

1. `FACTOR_NAME`
2. `因子实现逻辑` 单元里的 `compute_factor(snap, *, delta_s, W_s, ctx)`

`compute_factor` 只需返回：

```python
["code", "dt", "raw_factor"]
```

如果你已经在函数里保留了 `date / segment_id / mid_price / micro_price`，框架会直接使用；否则 notebook API 会按 `code, dt` 从快照补齐。后续标签、预处理、评价、出图全部调用共享代码。

## 输出方式（重要）

- **默认 `save=False`：不写任何文件。** 面板（panel）、指标（metrics）、图都留在内存的 `result` 上：
  - `result.metrics`：完整指标表；`primary_metrics(result.metrics)`：主规格。
  - `result.panels[(Δ, W)]`：各网格的因子面板（DataFrame，不落盘）。
  - `result.show()`：把约 4 张 dashboard 图**内联画在 notebook 里**（不存 png，重复运行只重画、不堆文件）。
- 只有显式 `save=True` 时，才会把 panels / `metrics.csv` / `report.md` / 约 4 张 dashboard png 写到 `outputs/`。

## 图表（已合并，不再是 35 张散图）

- `factor_health`：原始/标准化分布 + QQ + 日内均值波动（2×2）。
- `predictiveness_<label>`：因子vs收益 hexbin、分桶曲线、十分组、IC/RankIC/多空 随 horizon 衰减（2×3）。
- `mid_vs_micro_summary`：mid 与 micro 两套标签对比（1×3）。
- 统一样式：浅网格、小标记、中文字体（Microsoft YaHei）。

当前已提供：

- `OFI_L1.ipynb`：最优档 OFI 示例，也是第一个因子 notebook。
- `FACTOR_TEMPLATE.ipynb`：新因子模板。
