# 沪市 340 列 601 日正式生产执行计划

**目标：** 执行既有生产评估计划任务五，在 wenjie 完成 601 日科学签收、缺口终审、持久回读和本任务临时材料处置。

**执行约束：** 只用 wenjie；main 开发、逐项检查提交推送后同步；冻结参数及 340 列不变。主会话实际记录为 `gpt-6.1-sol / xhigh`。不创建额外监控定时任务，不修改 wangly。

## 顺序与验收

1. 核对本地 main、服务器 `3deaf65f`、无活动计算；对上一轮四侧 BBO、F40 和原生库的 S3 保留源作完整 SHA 回读。
2. 在一小时内经原生对象客户端读取 601 日定参材料，不发 SQL。原指定 `kernel/<日期>/stocks.json.gz` 已不存在，先核对日收据 `kernel_summaries.candidate_edge_count` 与原 `kernel.candidate_edges` 的生成调用及 600930 自检，再使用同义保留字段。F40 逐股审计绑定日收据哈希。上市天数从已签收沪市 L1 参考读取。
3. 取三日全部股票最大候选数为门槛，选择 2–3 只中档股测量；每只一小时，超时停止并归超大。记录墙钟、CPU、scope 峰值及阶段计时。
4. 对候选给出估计、误差及内存依据；601 日完整分 A/B，2025-07-16 固定 A 并复用断点。B 超过 12 小时才评估事件分段改造；验证不通过或来不及时沿用现有路径。
5. 扩展显式日历运行门、尾部资源准入、完整侧断点、F40 独占准备和进度台账。通过相关测试、提交、推送、无引用同步；600930 在目标版本完整复验。
6. 逐项完成正式运行前验收后启动 A，再启动 B；每 20–30 分钟检查资源及进度，交易冻结沿用 guard。相同股票日同因修复后再次失败则登记日缺口，末轮再试一次。
7. 全期核对覆盖、340 列、D9、特殊正 gap、科学日收据和持久回读，释放已到期材料；报告实际累计成本、各轮首因和缺口，提交推送后核对远端祖先关系，确认本任务无活动 scope/helper/timer。

## 函数级复用评核

| 入口 | 决定与边界 | 证据及限制 |
| --- | --- | --- |
| `cleanup_s3_retired_trials.client` / `Objects.request,page,head,hash,account` | 直接复用本账户原生对象读取、分页和内容核验 | 仅本机 MinIO；不输出凭据；按精确任务前缀读取 |
| `read_day_receipt` / 定参 `Runner.collect` 的日收据生成 | 使用已签名 `kernel_summaries` 读取候选；检查缺失与覆盖 | 原逐股正文已退役，日收据仍含逐股科学摘要；须通过 246,161,884 自检 |
| `load_formal_universe` / `anchors.sse_reference.load_reference` | 复用已签收 L1 的上市日与天数 | 只读 manifest 选定的月分片，不接 Doris/RQData |
| `dates,prepare,load_preflight,collect_day,run` | 扩展已有生产入口接受显式 601 日子集 | 目前最多三日、2 GiB；保留运行包、目录和资源身份检查 |
| `CanonicalFactorPipeline` / `SharedCompute` / `ResourceLedger` | 复用跨日供给与统一 16 核、80 GiB 派发预算 | 三日 R03 850.576 秒、10.953 有效核、42.762 GiB；常规 42.72 小时外推不覆盖尾部 |
| `score_stock` / `PairShardExecution` / `run_bbo_side` | 不改科学评分，复用完整侧匹配及断点 | 600839 强制完整侧逐位通过；600930 最大侧 8,288.429 秒 |
| `recover_sse_stock_f40` / `matching_identity` / `cached_f40_matching` | 扩展调度接入，复用独占求解与缓存合同 | 单图 40 B/边加 4 GiB，现有极端峰值 95.8 GiB；独占时不得叠加其他股票 |
| `ReceiptStore` / `merge_factor_sources` / 日压缩清理 | 复用来源及日签收与完整回读；按日释放热副本 | 恢复须绑定原科学身份，不能因新执行版本重算签收日 |
| `run_guarded.py` / `no_references` | 复用冻结、资源计量和完整进程引用检查 | scope 100 GiB、swap 0；不新增业务 ETA 自动终止 |

## 产物登记与预算

任务标识 `sse-factor-production-20261101-01a192e5`。服务器控制根 `/home/wenjie/.local/state/sirui/sse-factor-production-20261101-01a192e5`，600 MiB；热根 `/tmp/wenjie-sse-factor-production-20261101-01a192e5`，8 GiB；S3 根 `/home/wenjie/hdd-store/outputs/sirui/sse-factor-production-20261101-01a192e5`。正式持久包络沿用 60 GB，尾部断点及测量新增先在包络内分项核对；不落盘原始三表或完整候选图。日签收后释放无消费者的热时钟及发布副本，保留唯一规范持久来源。

本地任务目录 `D:/MG/_TaskRuntime/sirui/sse-factor-production-01a192e5/`，测试及操作证据合计 256 MiB；显式 pytest basetemp，完成验收后检查引用再普通删除。正式结论及小型证据在 `reports/2026-11/2026-11-01-sse-factor-production-evidence/`，源代码与报告以已推送 Git 为保留源。逐股筛查全量清单只在服务器压缩保存，报告保留候选表及内容身份。

上一轮四侧 BBO、F40、原生库的唯一 S3 保留源保护到 601 日最终验收后；本轮不清理其他任务遗留材料。所有运行依赖的临时操作脚本先提交推送，不以 stdin/SCP 分发正式源码。只读现场诊断不作为业务运行依赖。

## 启动前登记

| 检查项 | 当前状态 | 完成依据 |
| --- | --- | --- |
| 科学正确性 | H4、中档测量、600930 复用、正式首日通过 | 前轮报告及逐位一致性证据；冻结身份保持原合同 |
| 执行身份 | 通过，计算固定 `293be7f8` | 本地、GitHub、wenjie 目标 SHA，解释器、依赖及原生库恢复验收 |
| 全期规模 | 通过：A 564 日、B 37 日，70 个尾部股日 | 601 日候选、F40 与上市天数清单及 A/B 完整分区 |
| 连续稳定性 | 已有三日与正式首日通过；601 日驻留持续观察 | 复用三日与恢复原件，不重跑核数矩阵 |
| 恢复与容量 | 启动通过，完整终验待完成 | 四侧及 F40 原生完整回读，三类存储预算及其他任务待写量 |
| 工期 | 常规 42.72 小时；B 点估计 9.68 小时、上界情景 22.48 小时 | 给出测量、A/B、恢复和交易冻结的独立边界 |

复查日期为 2026-11-04；未结束的恢复义务继续保留，日期只触发复查。

## Worker 异常定位与恢复

A-r01 在 220 日签收后于 2024-12-13 出现 `BrokenProcessPool`。原始 worker 退出信号和具体股票未捕获；scope 与账户层 OOM/max 增量为零，内核日志权限不足。保留首轮 guard、首因、流水线及签收进度，定位时不重算已签收日。

复用 `quantify_szse_replay_factors` 对 `ProcessPoolExecutor._processes` 的退出码读取；复用 `score_stock(on_phase=...)` 与 `durable_json` 的原有边界，不修改评分源码。现有 `MemoryStages` 只打印隔离单股阶段，不能在 worker 被信号终止后定位股票；生产入口增加每个 worker 一份当前股票状态和标准 `faulthandler`，有界定位才逐阶段记录。普通运行每股仅写开始、结束，文件数按 worker 数有界。源码与运行包、完整侧断点身份保持不变。

故障检查按用户最新要求缩短到一分钟内；完整容量盘点与常规进度汇报保持原有里程碑。先复现失败日，取得实际信号与股票定位，再处理首因并恢复正式 A 批；不循环盲重跑。

隔离检出位于 `D:/MG/_TaskRuntime/sirui/sse-factor-production-01a192e5/frozen-runtime/`，从 `293be7f8` 建立 detached HEAD，采用稀疏检出保留同版本 scripts、algobench、lowlat、snapshot、配置和任务说明；纳入原 256 MiB 本地产物预算。用途是保留本轮已验收的公共依赖，避免同期其他任务的公共模块变动改变断点身份。独立修复提交通过保留父链的合并进入 main 并推送，wenjie 仅快进到其中已发布的冻结运行提交；本任务验收后移除该临时检出。
