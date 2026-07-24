# Formal zero-pair / streaming rollout checklist

更新时间：2026-07-24

> **当前 response acceptance 执行覆盖：**
> `2026-07-24-Task12核对与单日正式测速最高效率续跑实施计划.md` 是本轮
> Task 12–14 的唯一执行顺序。三股 exactness 直接读取同一最小 runtime，不创建
> calibration handoff copy；其 output/scratch 位于 `/tmp` 且只证明正确性。
> 完整 2026-04-01 optimized 单日的 output 必须位于 S3FS，scratch 位于 `/tmp`，
> 不得使用旧 `run_single_day_benchmark.sh`。compact evidence 回传并验证后，服务
> 器 raw canary、runtime 和 full-day 结果必须删除。下文 2020–2022 训练期记录仅是
> 历史证据，不覆盖本轮命令、存储或清理规则；Q2 仍停在用户 Gate。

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
| 13 Doris 提取 | `0c3ca6e` | 10:30 SQL 裁剪、三表有界并行、query telemetry |
| 14 单日实测/RUNBOOK | 本提交 | 三模式独立新根实测、精确比较与多日延后说明 |

任务 11 是证据触发项：新版完整日中 enumeration/overlap/Arrow 分别只有
`128.399 / 19.536 / 77.756 worker-s`，不是剩余主要热点，因此未修改候选窗口语义。

## Task 10 真实 active scorer 审计

正式三年 frozen parameters 尚不存在，因此不能伪造“正式参数已批准”。本轮只在
revision `3ef45f5` 上创建未发布的单日 audit overlay，并明确写入
`production_frozen=false`；overlay 已从服务器 checkout 删除，只在 scratch 留证：

```text
/home/wenjie/hdd-store/scratch/sirui/task10-calibration-c11eba7/
params_all_scorers_single_day_audit_only.yaml
```

- registry：55 个 scorer type、64 个受支持 specification、64 个 active；
- 首轮五股全 active scorer 运行触发时间守卫后停止，失败 manifest 永久保留，
  没有将部分结果冒充通过：
  `/home/wenjie/hdd-store/outputs/sirui/algobench/reports/guard/zero_pair_five_all_shadow_3ef45f5_20260721T171714Z_bda8d3c0f6fb4ce68140b589a2e19634.json`；
- 随后完成冻结基线 p50 单股的真实 active scorer 审计：57 computed、7 skipped、
  0 pending，6 个 reduction signature、1 个 group、1 个 burst、15 个 transform；
  output root 为
  `/home/wenjie/hdd-store/outputs/sirui/algobench-zero-pair-final/20260722T021800Z-3ef45f5-one-all-shadow`；
- 两个 accepted batch 完成，Arrow→Pandas 次数为 0；pair score consume
  `52.950s`，response transform `52.033s`；shadow 差异会 fail-closed，本次无差异；
- guard peak `452,399,104 B`，OOM/max/watchdog 为 `0 / 0 / false`。

该结果证明真实 scorer 代码路径和 shadow 契约，不是正式三年参数批准，也不是全市场
scorer 性能或正确性结论。完整单日 scorer 门仍须等待正式参数冻结后执行。

## Gate B 五股证据

固定样本由四只计划指定的重股票与一只冻结基线 p50 股票组成；该历史五股证据
不作为当前 response 优化验收的启动门。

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

## Task 13 Doris 提取 A/B

在 revision `3ef45f5`、同一 `2020-01-02`、同一 2,196 股 universe 上，以独立
100G guard 比较完整日读取、应用端 10:30 裁剪、SQL 10:30 裁剪和三表并行。证据根：

```text
/home/wenjie/hdd-store/scratch/sirui/task13-doris-ab/
```

| 读取方式 | wall | client CPU | client peak | guard peak |
| --- | ---: | ---: | ---: | ---: |
| A 完整三表顺序读，再应用端裁剪 | 397.361s | 404.146s | 5,304,549,376 B | 5,369,708,544 B |
| B SQL `< 10:30:00` 三表顺序读 | 152.965s | 155.403s | 2,374,713,344 B | 2,426,982,400 B |
| C SQL `< 10:30:00` 三表最多三路并行 | 117.723s | 132.370s | 2,352,336,896 B | 2,456,997,888 B |

A 的 order/trade/cancel 完整行数为
`36,170,240 / 23,694,346 / 8,419,273`；应用端裁剪以及 B/C 的对应行数均为
`15,362,713 / 9,424,588 / 2,917,003`。三种方式的裁剪后 canonical hashes 精确相同：

- order：`fa59e5edf1a41788a5c9142a8ea8671baffb8cf8233708cb7e5eb6f87773dba8`；
- trade：`5bfd923c4bb2628a585c72596bb888a910f095738f7a114f152a1fa3075d5fbc`；
- cancel：`408f5de0249480628490e25b23670c34bc3cc6b1031c6f0615d13eef376e8690`。

Doris 可见 CPU 峰值分别为 `683.4% / 606.1% / 658.4%`，RSS 峰值为
`32,203,395,072 / 31,555,305,472 / 32,899,514,368 B`；三轮均无
OOM/max。由此实现同日 canonical `data_time < 10:30:00` 和最多三表并行，并由
CPU quota 拒绝超预算的 `table_parallelism × parser_threads`。正式 telemetry 必须
同时记录 upper bound、并发度和各表 rows/bytes/first-row/elapsed/peak RSS。

## Task 14 最终单日实测

### 身份、运行根与解释边界

三轮均使用 revision `0c3ca6efa0f3102e121dc17972b991cfce09fa59`、完整
`2020-01-02 / train / 2,196` 股 universe、独立新 output root、100G guard，且未
使用 resume：

```text
full/store/legacy:
/home/wenjie/hdd-store/outputs/sirui/algobench-zero-pair-final/20260722T024200Z-0c3ca6e-full-store-legacy
shadow/shadow/shadow:
/home/wenjie/hdd-store/outputs/sirui/algobench-zero-pair-final/20260722T031400Z-0c3ca6e-shadow-shadow-event-shadow
sufficient/stream/fused:
/home/wenjie/hdd-store/outputs/sirui/algobench-zero-pair-final/20260722T034100Z-0c3ca6e-sufficient-stream-event-fused
```

这三轮同时改变了 artifact、pair scoring 和 event replay 模式，是最终模式组合的
观察性比较，不是逐变量因果 A/B；性能不设 PASS/FAIL，也不据此自动切换默认值。

### 绝对资源与阶段时间

| 模式 | wall | CPU / 平均核 | extraction | compute | shard write | day commit |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| full/store/legacy | 1154.305s | 3406.566s / 2.951 | 98.211s | 879.723s | 1.996s | 166.717s |
| shadow/shadow/shadow | 1361.677s | 6008.899s / 4.413 | 102.245s | 1064.267s | 2.285s | 186.317s |
| sufficient/stream/fused | 829.836s | 3437.735s / 4.143 | 104.326s | 519.500s | 4.855s | 197.414s |

| 模式 | peak | swap / throttle | output bytes / files | scratch peak bytes / files | pair files |
| --- | ---: | ---: | ---: | ---: | ---: |
| full/store/legacy | 18,452,070,400 B | 0 B / 0.000s | 4,569,257,714 / 6,724 | 830,786,168 / 4,392 | 6,588 |
| shadow/shadow/shadow | 23,530,426,368 B | 0 B / 0.000s | 4,639,890,006 / 6,788 | 947,808,985 / 6,588 | 6,588 |
| sufficient/stream/fused | 17,522,593,792 B | 0 B / 0.000s | 628,490,557 / 200 | 947,808,985 / 6,588 | 0 |

三轮 OOM/oom_kill/max 都是 0，watchdog 均未触发，scratch orphan 均为 0。L2
telemetry 均为三表、并发 3、exclusive upper bound `2020-01-02 10:30:00`，总计
`27,704,304` 行、`2,652,343,870 B`；query critical path 分别为
`98.021 / 101.790 / 104.160s`。

### sink、正确性和零落盘

所有存在的 sink 都收到 `22,369` 次 consume 和 `660,181,415` 行：

| 模式 / sink | instances | consume | finish | retained bytes |
| --- | ---: | ---: | ---: | ---: |
| full parquet | 2,196 | 3055.214s | 710.566s | 112,512,088 |
| full summary | 2,196 | 441.285s | 1.305s | 112,512,088 |
| shadow calibration | 2,196 | 321.050s | 3.938s | 1,005,775,168 |
| shadow parquet | 2,196 | 2779.487s | 672.469s | 112,512,088 |
| shadow summary | 2,196 | 344.148s | 1.308s | 112,512,088 |
| sufficient calibration | 2,196 | 286.668s | 3.588s | 1,005,775,168 |
| sufficient summary | 2,196 | 368.698s | 1.236s | 112,512,088 |

三模式比较结果保存在
`/home/wenjie/hdd-store/scratch/sirui/task14-final/three_mode_comparison.json`，状态为
`PASS`，文件 SHA-256 为
`bc215e71555e5f14983c4f1d43cde0dcba67bf14fffadfa0afe846fd43d1f1f2`：

- panel 为 2,196 行，除模式进入的 `config_hash` 外 1,221 个业务列逐值相同，
  canonical IPC hash 为
  `f8d874355944561d0238e865924bc291d2fb2207cf8c9d4921f9ea0f9cdfb32a`；
- pair facts hash 为
  `5f80c1fe680b15ab39a5c1c5c8db6a0c5d9a76abac9202bb06885a27379695e7`，
  funnel 仍为 `1,531,997,551 / 678,339,937 / 660,181,415`；
- shadow 与 sufficient 的 calibration entry hash 为
  `b81a4732d2fb1e720a7e69274e82f33fe57da20ead239ea4159ebbb4660d32fa`；
- placebo anchors/orders entry hash 分别为
  `a2ab4155d57bb07a67df9dfe99b2d81907e044764d03c7e55f9f979d988724fa` /
  `b87ecef7fd15a889caaacd6474fe5b8c1fc12fc5389941ef2e2ba60fc3cd5424`；
- query identity hash 为
  `fe0578edbb9fa5bc6173b3837c1d7a06d9a512c76f739b2666900032555e2be4`；
- sufficient 的 materialized stock、Parquet sink、durable pair file、staging file
  均为 0，pair root 与 staging root 均不存在。

full、shadow、sufficient 三份 evidence archive SHA-256 依次为
`140231f21222103c009eb5faab7fb2a185deebe18b16786c032f86e9d431a942`、
`41eb52387b9329274d4c671f7208aca659dc03e367b6651e2ec39d8888ddcd4f`、
`e18b8fd496953e56ff6c0c5a7aefaa9f9febe2ed92646989dce6ec60c3812081`。

正式三年参数仍不存在，所以三轮正式报告均如实记录 `computed=0`，没有把代码路径
审计覆盖层冒充正式评分。完整日 active scorer 门仍保持未通过。

### 三份冻结基线变化（ratio，仅作观察）

每格依次是 `wall / peak memory / output GiB` 的 current/baseline ratio：

| 模式 | 原始正式基线 | generation 失败基线 | 实施起点 reverted-full 基线 |
| --- | ---: | ---: | ---: |
| full/store/legacy | 0.740 / 0.803 / 0.945 | 0.793 / 0.815 / 0.944 | 0.616 / 0.801 / 0.944 |
| shadow/shadow/shadow | 0.873 / 1.024 / 0.959 | 0.936 / 1.039 / 0.958 | 0.726 / 1.022 / 0.958 |
| sufficient/stream/fused | 0.532 / 0.763 / 0.130 | 0.570 / 0.774 / 0.130 | 0.443 / 0.761 / 0.130 |

正式候选模式当前最大的 worker phases 是 `placebo_write 3389.774s`、
`shared_artifact_build_total 2992.016s`、`event_replay_total 1685.552s`、
`event_prestate_build 1363.779s` 和 `pair_dispatch_total 655.419s`。最慢五股按
`worker_total` 是 `000725 47.497s / 300059 40.342s / 000955 36.293s /
002456 30.810s / 300088 27.714s`。这些数值只用于后续人工取舍。

## 发布门与默认值

- [x] 本地 v1/v2/generation reader 兼容回归
- [x] 五股 calibration/summary 零落盘等价
- [x] 完整 `2020-01-02` calibration/summary 零落盘等价
- [x] 完整日 cgroup OOM/max/watchdog 均为 0/0/false
- [x] sufficient pair/staging 物理文件数为 0
- [x] 单股真实 active scorer shadow 代码路径审计
- [x] revision `0c3ca6e` 完整日三模式独立新根实测与精确比较
- [x] 完整日 event replay shadow 逐值比较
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
| 13 Doris | extraction `322.494s`，A/B canonical hash 精确相同 | 已实现 SQL 裁剪和有界三表并行 |

所有真实多日命令均保持 `DEFERRED`。本阶段不得运行四日、20 日或 728 日任务。
