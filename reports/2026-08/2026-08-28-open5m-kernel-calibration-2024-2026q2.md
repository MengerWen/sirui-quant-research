# 2024—2026Q2 旧因子连续核重新定标验收报告

## 结论

2024-01-02 至 2026-06-30 的 601 个交易日已完成定标并生成唯一冻结参数 bundle。业务校验、逐日文件哈希、季度审计归档哈希、guard 退出状态和 PLAN 聚焦测试均通过。全量 AlgoBench 套件在当前服务器 HEAD 上存在 10 个与本次定标无直接关系的失败，已逐项分类并保留完整日志，因此本报告不把全量套件表述为通过。

本任务只完成候选样本定标与参数冻结，没有将参数接入正式旧因子消费者，也没有计算因子值、IC、模型或回测。

## Revision 身份

- 业务运行 revision：`4c95ae1e05dbb31b6aec5a61754378fa6d66642e`。
- 验收时服务器 HEAD：`8193b93b68cd8e8183ed11472a984f876b81d734`，checkout clean。该 HEAD 含业务运行之后的其他提交。
- 最终报告提交前本地 HEAD：`3959a6a6c740ba8f97f60f482106c4b7ac835a20`。
- 业务配置 hash：`988702569319ced1fac915a32fe100272e02e753d0f21d9d36d9dc8ce1f03b23`。
- 输入 manifest hash：`aa363ea17adacd9523c4ac837a5c23671fab03551b998aff4039046306222336`。
- source universe 身份 hash：`66310b62beafbf1f84fb04c6b8ab31f386e4f0687f6c1e2c54d10c87d9bb00dd`。

服务器 HEAD 与业务 revision 的差异不影响已完成运行：result、bundle、guard 原始清单和逐日回执均固定记录业务 revision。

## 数据与科学口径

- 日期：601 日；2024 年 242 日、2025 年 243 日、2026 年上半年 116 日。
- point-in-time 深市普通 A 股源总体：1,719,612 个股票日。
- 未评分、未 matching 的合格候选边：23,727,442,201 条。
- 候选门：`seq_both`、共享参数、inclusive `3_110_000_000ns`、事件数门 `null`。
- 估计器：股票日中位数 → 日期中位数 → 全时期中位数；只使用有限正距离，`theta = m / ln(2)`，`p=1`。
- 没有读取收益或标签，没有读取旧定标结果作为输入或 fallback。
- 复用 242 日、重新计算 359 日。复用来源为 revision `993c26c...` 的 240 日、`41a33b0...` 的 1 日和 `4c95ae1...` 的 1 日；所有复用均通过配置、总体、保留策略、回执和输出哈希校验。
- 保留 10 个季度审计日的候选归档，总计 6,101,923,840 字节；其余日期只保留充分统计量和指纹。

## 冻结参数

| 参数 | 全时期中位数 m | theta | 已定义股票日 | 正值数 | 零值数 |
|---|---:|---:|---:|---:|---:|
| `theta_wall_seconds` | 1.35 | 1.9476383052001007 | 1,708,483 | 23,455,641,541 | 271,800,660 |
| `theta_events` | 17,180 | 24,785.500802472394 | 1,708,645 | 23,718,379,822 | 9,062,379 |
| `theta_qty` | 0.07410797215372183 | 0.1069152039165119 | 1,644,682 | 1,582,293,543 | 22,145,148,658 |
| `theta_price_ticks` | 4 | 5.7707801635558535 | 1,703,216 | 16,826,332,080 | 1,274,426,385 |
| `theta_bbo_ticks` | 3 | 4.328085122666891 | 1,704,318 | 18,100,758,465 | 0 |
| `theta_marketability_ticks` | 2 | 2.8853900817779268 | 216,804 | 4,664,121 | 5,622,019,615 |

六项参数的已定义日期数均为 601，`missing_count` 均为 0。bundle 只有一套共享 scales，不含 selection、stability、分年份或分 sequence 参数。

## 正确性证据

- `OPEN5M_KERNEL_CALIBRATION_RESULT.json` 状态为 `complete`，期望和完成日期数均为 601。
- 601 个回执的日期、配置、候选指纹、股票日 Parquet、日期 Parquet 和 SHA-256 全部复核通过。
- 10 个季度归档均存在且内容哈希与回执一致。
- bundle 文件 SHA-256：`821ff7f2424f1bdaa52e7d4ffa3e75f8fff0dfe8b88c9034a898691a580791cd`。
- bundle 逻辑 SHA-256：`dc14376fc4206bb1a36e649d649065eb58c51b82fb968269fe0ba7a64ce1bf5d`。
- 日期中位数 SHA-256：`f559afa80bceb7a1eff49ae6fcbfcc6d1fd6d81df0affe5c743a9d767a5351eb`。
- Parquet schema 中没有 return、label、target、future 或 IC 字段。
- guard `exit_code=0`、sentinel `exit_code=0`、watchdog 未触发、scope OOM/high/max 事件增量均为 0。
- `BUSINESS_VALIDATION.json` 状态为 `PASS`；最终 `SHA256SUMS` 已执行 `sha256sum --check` 并全部通过。

SHA-256 只证明证据文件未被改动；业务正确性由日期、总体、口径、层次归约、计数、schema 和跨文件身份检查共同支持。

## 测试

- PLAN 指定的 8 个定标测试文件：`170 passed in 29.08s`，服务器当前 HEAD、本地 `/tmp` basetemp。
- 业务 revision 上此前聚焦检查：`49 passed in 11.99s`；该次只有会话输出，未保存独立日志。
- 当前服务器 HEAD 的全量 AlgoBench：`1710 passed, 2 skipped, 10 failed in 1434.46s`。

10 个全量失败的分类：

- 2 个 `formal_engine` 测试由 scratch 文件系统不支持硬链接导致；换到本地 `/tmp` 后 PLAN 聚焦套件通过。
- 2 个测试单独运行通过，属于套件顺序或全局状态污染。
- 6 个测试单独运行仍失败，涉及下游 scorer/response、RF screening 和历史标签恢复 revision 契约，超出本定标任务范围。

完整失败栈、退出码和分类保存在 RUN_ROOT；因此全量套件是明确的证据不足项，而不是被忽略的成功条件。

## 实测性能

- 全时期 guard wall time：17,798.203 秒，即 4.944 小时。
- 复用校验、359 个新日期计算和最终归约合计：49.577 秒/新计算日；该比值包含复用导入和最终归约，不是纯冷计算单日耗时。
- 按全部 601 日摊销：29.614 秒/日。
- 平均有效 CPU：6.913 cores；CPU usage：123,035.233 秒。
- scope 峰值内存：102,730,760,192 字节，约 95.7 GiB；低于 100G guard 限额。
- scope swap 峰值为 0；OOM/high/max 增量均为 0。
- 普通完整总体日 2025-04-02：业务 25.504 秒，guard 31.843 秒，满足 50 秒目标。
- 极端完整总体日 2024-12-30：业务 55.895 秒，guard 61.452 秒，未满足 50 秒目标；该日 709,616,285 条边中，股票 `001391` 单独占 692,866,228 条。
- 极端股票 `001391` 优化后：业务 33.982 秒，guard 39.211 秒。

因此不能宣称“所有单日都小于 50 秒”。普通完整总体日满足要求，异常极端日完整总体仍超出 5.895 秒；全时期实际运行则通过安全复用把新增计算日的含管理开销均值控制在 49.577 秒。

## 机械外推及实际误差

- 普通日业务时间 × 601：15,327.699 秒（4.258 小时）。
- 极端日业务时间 × 601：33,592.827 秒（9.331 小时）。
- 实际全时期 guard：17,798.203 秒（4.944 小时）。
- 普通日输出字节 × 601：41,737,042,995 字节；该值没有应用最终“充分统计量＋季度归档”保留策略。

这些都是机械外推，不校正每日事件密度、季度归档、复用校验或最终归约。实际 RUN_ROOT 文件大小约 3.65 GB，跨复用来源的 10 个季度归档约 6.10 GB，没有保留全时期逐边明细。

## 未经人工逐项批准的运行默认值

用户明确批准了“充分统计量＋指纹＋季度审计归档”和 100G guard。以下运行参数由实现与性能测试选择，未逐项请求人工批准：`extract_workers=2`、`compute_workers=16`、`compute_queue_depth=32`、`parser_threads=4`、watchdog timeout 7200 秒、check interval 30 秒、16 个 interleaved 计算分片，以及仅在内部阈值触发多进程路径。它们不改变冻结的科学口径。

## 清理

- 删除旧 OOM 失败临时目录 `/tmp/sirui-open5m-kernel-calibration/2c760b7f7a0348f5f0cca9c5`，回收 9,365,141,144 字节；不可恢复。
- 删除本次验证创建的独立 pytest basetemp；不可恢复。
- 保留小型失败证据目录、所有成功 benchmark、正式 output、季度审计 scratch、launcher、guard、result、comparison 和 SHA256SUMS。

## 路径

- RUN_ROOT：`/home/wenjie/hdd-store/outputs/sirui/formal_kernel_calibration_open5m_2024_2026q2_v2_4c95ae1e05db`
- 新任务 scratch：`/home/wenjie/hdd-store/scratch/sirui/formal_kernel_calibration_open5m_2024_2026q2_v2_4c95ae1e05db`
- 正式结果入口：`/home/wenjie/hdd-store/outputs/sirui/formal-results/open5m-kernel-calibration-2024-2026q2`
- 最终 result：`RUN_ROOT/OPEN5M_KERNEL_CALIBRATION_RESULT.json`
- 冻结 bundle：`RUN_ROOT/FROZEN_KERNEL_SCALE_BUNDLE.json`
- 业务验收：`RUN_ROOT/BUSINESS_VALIDATION.json`
- 性能比较：`RUN_ROOT/ONE_DAY_CALIBRATION_BENCHMARK_COMPARISON.json`
- 测试分类：`RUN_ROOT/TEST_VALIDATION.json`
- guard 指针：`RUN_ROOT/guard_manifest.json`
- 证据清单：`RUN_ROOT/FINAL_EVIDENCE_MANIFEST.json`
- 证据哈希：`RUN_ROOT/evidence/SHA256SUMS`

