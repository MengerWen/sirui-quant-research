# Formal zero-pair / streaming rollout checklist

更新时间：2026-07-22

## 当前结论

候选边零全量落盘的 Gate B 已在 revision `c11eba7` 的五股与完整
`2020-01-02` 上通过。`sufficient/stream` 与 `shadow/store` 的候选 funnel、
逐股逻辑 fingerprint、replacement IDs、校准 local-best、placebo 和 1,221 个
业务 panel 列逐值相等；前者没有创建 `pair_candidates` 或 staging 目录。

这是一项正确性结论，不是性能 PASS/FAIL，也不是切换默认值的批准。安全默认仍为
`full/store/legacy`。正式三年 frozen parameters 尚未生成；本轮用于真实 scorer
代码路径审计的单日参数覆盖层明确标记为 `production_frozen=false`，不会提交、发布
或用于研究结果。

## 实施 revision

| 任务 | revision | 结论 |
| --- | --- | --- |
| 0 新基线 | `ed21727` | 回退后单日基线冻结 |
| 1 telemetry | `7e25756` | 未归因阶段和 sink 计时齐备 |
| 2 模式规划器 | `7b05fdd` | full/shadow/sufficient 与 store/shadow/stream fail-closed |
| 3 无文件摘要 | `f243df9` | summary/fingerprint/replacement IDs 无文件归约 |
| 4 取消非审计 Parquet | `b289788` | sufficient/stream 不挂 Parquet sink |
| 5 延迟 generation | `0620904` | 非审计模式不创建 pair generation/staging |
| 6 证据契约 | `c11eba7` | 五股和完整日比较字段已冻结；本文件记录实测结果 |
| 7 按日提交/释放 | `8cc57d9` | day callback 后释放重 payload |
| 8 日级 bucket | `97f238b` | 派生小工件文件数由 bucket 数决定 |
| 9 列式 calibration | `26e8fe2` | typed arrays、精确 hash、确定性 local-best |
| 10 scorer 批次复用 | `3ef45f5` | 共享 feature view、response 冲击索引、零 Arrow→Pandas |
| 12 融合事件回放 | `452f091` | `legacy/shadow/fused`、逐值 shadow、默认保持 legacy |

任务 11 是证据触发项：新版完整日中 enumeration/overlap/Arrow 分别只有
`128.399 / 19.536 / 77.756 worker-s`，不是剩余主要热点，因此未修改候选窗口语义。

## Gate B 五股证据

固定股票：`000725,300803,002503,300773,002811`。前四只是计划指定的重股票，
`002811` 是冻结基线 p50 股票。

- shadow root：`20260721T152900Z-c11eba7-five-shadow`；
- sufficient root：`20260721T153200Z-c11eba7-five-sufficient-stream`；
- funnel：`74,937,118 / 33,549,187 / 32,709,455`（raw / overlap / accepted）；
- 最大 accepted batch：`226,266`；
- 逐股候选 map hash：`7e8fa47617de48d70ced9cc32a0faa78f507aa4aa60ff56b33a028dce4536d93`；
- replacement map hash：`a8d5c88497b344ab3f537a64d49e7b536ccdbc1cb6632b4357ad9d0dd148a1c2`；
- shadow 与 sufficient 的全部 local-best、10 个 placebo 数据文件 SHA-256 相同；
- sufficient：`materialized_stock_count=0`，pair/staging 文件数均为 0；
- calibration 与 summary 各 `5` 个 sink、`293` 次 consume、`32,709,455` 行。

## Gate B 完整单日证据

### 身份和运行根

- revision：`c11eba7b0dbb557f48975305561f67fac5eed926`；
- 日期/phase：`2020-01-02 / train`；
- universe fingerprint：`c8349a5b6128a9c86022e1ed60e7dc78cd3f936859638081313ae4588496ccaf`；
- shadow root：`20260721T153600Z-c11eba7-full-shadow`；
- sufficient root：`20260721T163500Z-c11eba7-full-sufficient-stream`；
- 资源：CPU quota 16、extract 2、compute 16、queue 32、parser 4、
  materialized day 2、worker internal thread 1、MemoryMax 100G。

### 完整等价比较

- 输出 panel：2,196 行、1,222 列；除模式必然进入的 `config_hash` 外，
  其余 1,221 列 dtype、顺序、空值和数值逐值相同；
- funnel：`1,531,997,551 / 678,339,937 / 660,181,415`；
- accepted batches：`22,369`；最大 batch `244,315`，bound respected；
- 逐股候选 fingerprint map 完全相同，日 map hash
  `bb8e89f0968e382e50534e34cf1a9aa8526e83170e1ad93088bc84688c239dcf`；
- replacement ID map 完全相同，日 hash
  `ba83c01ad8f09846267d10c41f8de6f89e99055db35b51abffecf5dc2ec23108`；
- 2,196 份 calibration manifest 逐字段比较无差异，归一化 map hash
  `22c39d4303441f9d30298613d0412c81e4d94fa649e571f4329ffb750e438c58`；
- 2,196 份 placebo manifest 逐字段比较无差异，归一化 map hash
  `9b006d4c6eb0fde56f66b5d58eda74d7b413c351bf0b31f34c12e38f4b696c68`；
- shadow：Parquet sink `2,196` 个、materialized stock `2,196`、pair root 存在；
- sufficient：Parquet sink 不存在、materialized stock `0`、pair root 不存在、
  `.pair-candidate-staging` 不存在。

### 单次运行观察（不设性能门槛）

| 模式 | guard wall | daily extraction | daily compute | scope peak | OOM/max/watchdog |
| --- | ---: | ---: | ---: | ---: | --- |
| shadow/store | 3422.352s | 346.873s | 3029.715s | 24,207,708,160 B | 0 / 0 / false |
| sufficient/stream | 1248.793s | 322.494s | 895.209s | 23,265,878,016 B | 0 / 0 / false |

`sufficient/stream` 的 pair sink 只有 summary 与 calibration，二者都消费
`660,181,415` 行；没有 Parquet consume/write/finish。上述相对变化只记录该次运行，
不得写成性能 PASS/FAIL。

## 发布门与默认值

- [x] 本地 v1/v2/generation reader 兼容回归
- [x] 五股 calibration/summary 零落盘等价
- [x] 完整 `2020-01-02` calibration/summary 零落盘等价
- [x] 完整日 cgroup OOM/max/watchdog 均为 0/0/false
- [x] sufficient pair/staging 物理文件数为 0
- [ ] 正式三年 frozen parameters 与人工参数批准
- [ ] 完整日所有正式 scorer 的 store/shadow 等价
- [ ] 用户审阅单日三模式结果并决定是否改默认值
- [ ] 用户另行授权真实多日服务器测试

未勾选项不妨碍保留和显式使用 `sufficient/stream`，但阻止自动切换默认值或进入
真实多日生产。回滚参数始终是：

```text
--train-artifact-mode full
--pair-scoring-mode store
--event-replay-mode legacy
```

## 条件任务判定

| 任务 | 证据 | 判定 |
| --- | --- | --- |
| 11 候选窗口 | enumeration + overlap + Arrow 不是主要热点 | 未触发，保持现有枚举器 |
| 12 event replay | prestate `1329.692s` + lifecycle `401.846s` 是最大纯计算热点 | 已触发并实现 `legacy/shadow/fused` |
| 13 Doris | extraction `322.494s`，相对 compute `895.209s` 已不可忽略 | 执行单日 SQL 裁剪/并行 A/B 后决定 |

所有真实多日命令均保持 `DEFERRED`。本阶段不得运行四日、20 日或 728 日任务。
