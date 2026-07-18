# Doris Level-2 Storage Boundary

Parquet 格式本身不被禁止；被禁止的是把 Doris `order`、`trade`、`cancel`
原始行，或仅改列名、dtype、时间格式、排序后仍可逆恢复的逐笔事件，写入任何
Parquet、CSV、Arrow、pickle 或其他磁盘缓存。

## 允许的派生产物

| 类别 | 例子 | 边界依据 |
| --- | --- | --- |
| snapshot | 时间网格盘口快照 | 不能恢复逐笔事件顺序 |
| lifecycle | 订单生命周期、聚合成交/撤单状态 | 订单级聚合结果 |
| feature / flag | 聚类特征、因子、检测标签 | 只保留研究所需派生字段或事件子集 |
| panel / scorecard | 股票日面板、分桶面板、评估表 | 截面或时间聚合结果 |
| model | 聚类中心、模型参数、预测 | 拟合结果 |
| availability / telemetry | 可用性、行数字节数、耗时、RSS | 不含原始行 |
| manifest / report / plot | 状态清单、报告、图表 | 任务元数据或展示结果 |

RQData / Doris l1 等参考数据缓存不属于 Doris Level-2 原始订单簿流，按各自数据
许可和项目规则单独管理；`anchors/raw/reference` 的 `raw` 目录名不表示绕过本边界。

## 已审计项目

- `snapshot`：只落时间网格快照、验证结果和查询遥测；Doris 网关没有磁盘写入。
- `lowlat`：只落生命周期、周期性、运行链、case 子集、统计和报告；不落完整事件流。
- `clusterlob`：禁用 prepared cache；不再落 `order_features.parquet`、
  `event_records.parquet`、`train_events.parquet` 或 `test_events.parquet`，只落聚类订单子集、
  生命周期、OFI、相关性、稳定性、模型和报告。
- `algobench`：只落 lifecycle、flags、panel、anchor、scorecard、模型和报告；attention
  与 formal 调度过程中原始三表只驻留内存。formal 的
  `panel_win0930_1030/l2_availability/date=*/availability.parquet` 仅含
  `code/date/provider/schema_version`，由同一次成功的日级三表读取派生；manifest
  记录候选/实际 code hash、三表行数、每表一次查询及 `l2_replay_count=0`，不得为它
  发起第二次 L2 查询。
- 正式二阶段：只落 `pair_candidates`、`placebo_sufficient`、strict-prior baseline、
  stage-2 raw/idio panel 与 manifest；这些都是不可逆充分统计或股票日聚合，manifest 必须
  声明 `l2_replay_count=0`。禁止为 placebo/idio 再抽一次 L2 或把充分统计扩成可还原逐笔行。
- `factor_lab`：只读取派生 snapshot，并写因子面板、评估结果和报告。
