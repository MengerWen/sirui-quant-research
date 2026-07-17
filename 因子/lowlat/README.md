# lowlat

Hasbrouck–Saar 低延迟订单流痕迹检测包。项目只做检测和归因，不做 IC、RankIC、分组收益
或 alpha 回测。

## 数据契约

- 单票 `evidence` 是调试入口；批量路径使用共享 `snapshot.QueryPlan` 和日级调度器。
- 每个日期三张原始表各查询一次，结果只在内存中按 code 分发；不按股票重复查询。
- 日期和 code 来自命令行或经审核的 universe 配置，不从 Doris 发现。
- 原始 Doris 行和标准化事件不落盘；生命周期、runs、周期性证据、清单和报告是允许保存的
  派生产物。
- 输出根目录为 `$SIRUI_OUTPUT_ROOT/lowlat`。

## 命令

```bash
# 单票调试
python -m lowlat.cli evidence --code 000001 --date 2024-01-02 --save

# 日级共享抽取；不加 --execute 时只生成清单
python -m lowlat.cli batch-evidence \
  --dates 2024-01-02,2024-01-03 \
  --codes 000001,000002,600000 \
  --execute --extract-workers 16 --compute-workers 16

# 汇总已保存的派生证据
python -m lowlat.cli aggregate --save
```

`--extract-workers` 是同时在飞的交易日数，受全仓显式 CPU/内存配额限制；它不是 code
batch size。全历史、全产品扩展在存储容量核算完成前保持禁用。
