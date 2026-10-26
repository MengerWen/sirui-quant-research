# 深市生产重股配对分片

本任务只开展股票级有界对照及执行配置改造。分片默认关闭；Z4、Z3 和沪市全期计算均不由本任务启动。基线生产实现固定 `886f2a14def231e6e235b5362235da8335f56b01`，原 scope v1、冻结运行包 `7e086abb…`。最终 T1 运行包尚未具备，股票级对照不代替 Z3-D 或 Z4 日级签收。

## 股票基线入口的函数复用

| 入口 | 已核对的行为与使用方式 |
|---|---|
| `FormalPanelConsumer._consume` | 正式老库实际消费者，负责输入验证、事件转换、冻结引擎、共享计算、评分、聚合、审计片段和精确身份。直接调用，不启用 cProfile，不重写评分逻辑。保留全部股票载荷、计数和分段计时。 |
| `QueryPlan.for_research` / `iter_raw_day_by_code` | 使用正式列集及 evaluation spec 推导的取数时间窗，单日单股、有界分页、账户共享 SQL、4 线程解析；原始行仅在内存。 |
| `CancellationConsumer` / `DepthConsumer` | 同一原始股票输入顺序计算另外 72 列，依正式 scope 映射成全部 344 列。不会生成整日接受收据。 |
| `local_parameter_sources` / `load_frozen_gate_bundle` | 原运行包保留原字节；以源 SHA 定位经本机中转的参数副本，仍完整核验源正文与运行包。 |
| `scope_sample` / `observe_scope_resources` | 复用 scope CPU、墙钟和峰值采样，区分取数、老库、辅助来源及完整评分边界。 |
| `ObjectPublication` | 股票产物及审计片段上传后完整 SHA 回读，不保存逐边候选或原始行情。 |

基线控制位于 `/home/wenjie/.local/state/sirui/pair-shards-20261026`，持久证据位于 `/home/wenjie/hdd-store/outputs/sirui/pair-shards-20261026`，热派生位于 `/tmp/wenjie-pair-shards-20261026`。本任务控制预算 64 MiB、持久预算 2 GiB、热暂存 8 GiB；控制准入另给已完成提速任务保留 32 MiB，个人系统盘仍至少留 3 GiB。没有其他活动重任务。完整 H2–H5 的 900 MiB 未来控制预留不用于这次有界运行准入；S3 准入保留既有 8 GB 待验收峰值和 64 GB 故障余量。

基线与最佳分片结果供本次逐位核验、Z3 后的日级对照定位使用；参数原来源继续有效。本任务热派生在持久回读和验收后释放，控制及必要异常记录保留；最长复查日为 2026-11-09。删除热副本不影响已保存股票输出和诊断，原始行情只能按来源重新查询。

主会话实际运行记录为用户允许的 `gpt-6-astra / xhigh`；没有子代理或辅助模型调用。服务器运行、性能和逐位验收状态以后续实测凭证为准。
