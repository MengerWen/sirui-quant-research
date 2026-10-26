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

主会话前半段使用用户允许的 `gpt-6-astra / xhigh`。用户切换模型后，续跑已核对配置和本轮运行记录均为 `gpt-6.1-sol / xhigh`，历史模型记录保留原值；没有子代理或辅助模型调用。服务器运行、性能和逐位验收状态以后续实测凭证为准。

股票基准和日级对照均启用 guard 的 cgroup CPU 进展监测，沿用 600 秒空闲超时、30 秒检查间隔，长时间不输出日志的打分仍有实际 CPU 证据。基线 r01 在 7200 秒时因未启用该监测而触发无进展终止，未生成参考输出；该次消耗的 7197.894 CPU 秒和 32,486,641,664 字节 scope 峰值保存在 [失败运行凭证](2026-10-26-production-pair-sharding-evidence/baseline-r01-watchdog.json)，不纳入有效性能样本。

## r05 长尾与共享计算分段

只读复核覆盖 2024-01-24 至 2025-05-08 的 307 个新计算并签收日，合计业务墙钟 116,375.217 秒，即 32.326 小时，CPU 281.116 核时。每个原始小文件经本机中转后核对字节数和 SHA；索引、单股长尾及日级计时保存在 [r05 长尾证据](2026-10-26-production-pair-sharding-evidence/r05-longtail.json)。遥测已由原生产任务压缩保留，当前文件 SHA 与原签收清单中的历史 SHA 分开记录。没有读取大型总日志，也没有在 wangly 运行计算或同步代码。

每个保留日的最慢 20 股中，第 20 股最多用时 17.096 秒，因此这份快照完整覆盖耗时至少 60 秒的单股长尾，共 137 股日、72 个日期。超过 300 秒的有 16 股日，超过 600 秒的只有 4 股日。普通日中位数为 312.939 秒；不能把并行股票的耗时相加当成整日可节省的墙钟。

| 股票与日期 | 单股秒数 | 共享计算秒数 | 配对打分秒数 | 原始候选对 | 通过门槛对 |
|---|---:|---:|---:|---:|---:|
| 001391 / 2024-12-30 | 13,358.197 | 13,043.178 | 12,374.279 | 2,387,654,560 | 692,866,228 |
| 300059 / 2024-10-10 | 1,710.439 | 1,560.287 | 1,383.059 | 1,532,664,339 | 62,048,820 |
| 002456 / 2024-11-01 | 959.860 | 839.860 | 712.132 | 718,017,656 | 43,683,623 |
| 300059 / 2024-10-09 | 823.584 | 729.089 | 620.966 | 749,734,207 | 34,890,389 |

001391 的共享阶段分解如下。`pair_dispatch_total` 是打分、归约、摘要及指纹等子项的总计，表中不再重复相加；`pair_prepare` 与 `pair_stream_prepare`、`pair_arrow_encode` 与 `pair_batch_encode` 也只各取一次。

| 共享阶段 | 秒数 | 分片处理 |
|---|---:|---|
| 配对打分与响应计算 | 12,374.279 | 各片使用原打分器 |
| 原配对归约 | 163.464 | 可独立赢家分片；group、burst 保持串行 |
| 逻辑指纹 | 102.329 | 原完整扫描串行更新 |
| 候选摘要与替换订单号 | 79.927 | 原完整扫描串行更新 |
| sink 完成与匹配 | 110.267 | 各片返回数值图，原全局匹配只执行一次 |
| Arrow 编码 | 36.440 | 主扫描与各片沿用原批实现 |
| 候选窗枚举及重叠查找 | 42.281 | 主扫描保留原次序；各片只读其撤单锚 |
| 配对输入准备 | 2.365 | 复用准备结果及只读输入 |
| 事件回放 | 23.341 | 保持原路径 |
| 市场冲击、事件窗口、共享精确身份 | 15.576 | 保持原路径 |
| dispatch 内其余开销 | 0.555 | 旧遥测差额 |
| 共享阶段未单列差额 | 92.354 | 共享总计减上述不重复项目；不据此猜测子阶段 |

共享以外，001391 的评分器约 285.484 秒、聚合约 19.869 秒。r05 的 2024-12-30 整日为 13,494.078 秒、1.274 有效核，占这 307 日业务墙钟的 11.60%。这一天的 scope 历史峰值不能作为此次独立单股的峰值，后者由各次新 guard 实测。

原生产配置记录的 burst 归约数量为零，股票样本在这一项均为零值并列；不改变 scope 来制造非零生产案例。非零跨片 burst 使用已有归约夹具验证，生产路径始终执行原串行 burst。当前快照以外的日期、旧结果复用日和最终 T1 配置不具有同等计时证据，全期节省估算须单列这些限制。

## 生产分片的函数级复用决定

| 实现 | 决定与逐位约束 |
|---|---|
| `produce_parallel_structural_pairs` | 复用只读输入冻结、fork 初始化及连续撤单锚切片方式。原入口仅能合并零惩罚支持，不能直接用于生产完整匹配；生产入口单独封装，不放宽原入口约束。 |
| `produce_pair_candidate_stream` / `_iter_candidate_pair_windows` | 各片仍使用原候选窗、门槛和算术。串行主扫描保留完整原批边界，产生计数、指纹、替换订单号及落盘行。 |
| `ArrayLocalBestPairReducer` / `ResponseArrayLocalBestReducer` / `reduce_local_best` | 各片保留原赢家，按连续片号调用原赢家归并。完整并列保留先出现者；评分和排序比较键不变。 |
| `_BurstReducer` / `_ArrayBurstReducer` | 保留串行。跨片连通分量合并会改变对数和、数量和的浮点顺序，不能用分片结果求和代替原归约。 |
| `_BoundedGroupReducer` | 保留串行原遍历，继续使用既有 ordinal、去重和有界选择，不另写一套 top-k 合并算法。 |
| `BboResponseCollector` / `BboEdgeAccumulator` | 分片计算响应和唯一图边；合并原数值图后执行一次原全局匹配。复用原 `_put_edge` 比较，完整并列按片号及片内来源序号稳定处理。事件时间与序号存在歧义时保留原串行 BBO 路径。 |
| `SharedCompute` | 扩展为可跨进程借用的同一资源账本，股票、解析、审计及分片使用同一 CPU/内存额度。已有结构定参文件槽位未覆盖跨日股票与内存，不单独套用。 |
| `--pair-batch-workers` | 现有 3 工作者只并行两个 BBO 收集器与响应评估器；还须从股票池预留 2 核。保留该入口用于有界比较，不以它代替多片生产路径，也不与分片叠加超订。 |

分片开关只改变执行方式。冻结参数、科学 scope、求和、排序及匹配算法保持原契约；所有无法证明逐位合并的部分保留原串行实现。

本次 scope v1 的全部 344 列均由股票消费者直接生成：老库输出、两侧撤单输出和深度匹配输出按冻结映射取列，日级整理只拼接股票行并核对覆盖，不重新做横截面归一化。因此这些列可作股票级逐位对照。比较同时覆盖老库精确身份、输入哈希、两侧撤单审计和深度匹配审计；全日股票池覆盖、日级签收以及最终 T1/v7 的实际集成仍留给 Z3 后的四组合对照。

逐订单审计也纳入股票对照：复用 `read_derived_fragment` 读取完整 Arrow/Parquet 片段，先核对保留清单中的文件 SHA，再比较全部列、空值位图、浮点位表示、整数及触发订单列表。片段的逻辑指纹、行数、schema 和科学元数据一并比较，路径和运行目录名只作执行定位。回归检查包含“声明指纹相同、实际浮点符号位不同”的案例，避免只核对片段声明。

## 调度与默认配置

`production_pair_sharding.enabled` 默认为 `false`。候选时间窗上界和原始输入行数只决定是否分片、分几片；不参与门槛、打分或科学身份。默认至少 25 万原始行、5000 万候选对上界，目标每片 1 亿对，最多 15 个子进程，给原串行扫描留 1 核。每片预留 3 GiB，读取当前 cgroup 剩余内存后再留 10 GiB 余量。

股票、解析、审计和分片共用 `SharedCompute` 的 16 核、80 GiB 计算预约，外层 guard 仍为 100 GiB、swap 0。一个重股可申请最长 30 秒的准入等待：正在运行的工作继续完成，新工作暂缓入场，释放的资源供该重股申请。到期按实际可用资源减片，低于两片则走原路径。异常时释放准入权和已取得的预约；不以独立进程池绕过日内预算。

每个子进程将继承的 Arrow CPU、IO 线程池限制为 1，避免解析阶段的 4 线程设置进入只预约 1 核的分片。实际线程池配置与子进程 CPU 秒一起写入分片记录；原生 BLAS/OpenMP 仍使用正式单线程设置。

`heavy_stock_priority.enabled` 也默认关闭。开启后从已有 L1 日行情读取同日 `num_trades`，按成交笔数降序、代码升序选最多 16 只候选重股，保留该顺序到查询区间。它是开盘消息量的代理变量，不是精确候选量；取到股票后，既有调度器继续按实际原始行数优先派发。缺失活动数据、输入摘要和选中的股票写入日级执行收据。

优先级准备中的股票池及 L1 活动数据读取借用同一 `SharedCompute.extraction` 槽位，Arrow 使用资源配置中的 4 个解析线程；两日重叠时不会另开账本外的解析并发。失败时归还槽位的回归检查与日内共享调度检查已覆盖这一边界。

`scripts/benchmark_production_stock_priority.py` 用同日 2–4 股检查实际到达顺序。它复用 `automatic_stock_priority`、正式 `QueryPlan`、`iter_raw_day_by_code` 和 `frame_exactness_identity`；已有 Doris 页处理基准比较解析后端，不能直接衡量正式优先区间的派发时刻，因此单独封装这一有界入口。普通顺序和自动优先顺序分别在新 guard 中运行，记录准备、取数、输入身份核对的耗时及股票到达时间。输入完整保留在内存，全部到达后才计算哈希，避免把核对耗时计入后续股票的到达等待；产物只含计数、哈希和资源记录。该入口不计算因子，不代替股票级或日级逐位验收。

## Z3 后的日级四组合对照

入口为 `scripts/benchmark_production_pair_days.py`，复用以下既有函数：

| 函数 | 用途与保留的约束 |
|---|---|
| `current_inputs` / `current_selection` | 原样验证匹配的最终 T1、v7 scope、Z3-D 样本 SHA、资源配置和全部业务 Python/shell 的身份。 |
| `collect_factor_days` / `source_adapters` / `complete_current_source` | 运行原四来源计算；顺序且关闭分片时走原顺序入口，其余组合共享日内资源账本。 |
| `ReceiptStore.accept_completed_day` / `finalize_accepted_day` | 原样签收完整日并释放已签收订单组件，不修改 Z4 的 `capacity()`。 |
| `scientific_audits` / `guard_business_acceptance` | 核对候选、替换订单号、精确身份及辅助来源科学证据；验收完整进程耗时、退出状态和 scope 资源。 |
| `frame_bit_comparison` | 比较全部 344 列及日期、代码，逐列核对 dtype、缺失状态和浮点位表示。 |

必须提供 Z3-D 使用的已签收 `input-preflight.json`、资源配置、最终 T1 参数和来源文件、报价核验目录，以及 Z3-D 的完整进程签收样本与 SHA。原 preflight 中的文件位置须仍可读。日期必须在冻结交易日历中连续，共 2 或 3 日；包含周末或休市日的自然日间隔不算交易日缺口。

深市线在 wangly 同步最终代码、完成 Z3 后设置以下变量，再执行：

```bash
source scripts/server-env.sh
# FINAL_CODE_SHA 为本任务最终代码版本；DATES 为用户选定的 2–3 个连续交易日数组。
# 后续只有文档和证据提交时，仍以当前检出 SHA 记录运行，业务源码身份由 Z3-D 再校验。
git merge-base --is-ancestor "$FINAL_CODE_SHA" HEAD
RUN_SHA="$(git rev-parse HEAD)"
# Z3D_INPUT_PREFLIGHT、Z3D_RESOURCE_CONFIG、Z3D_SAMPLE、Z3D_SAMPLE_SHA 指向本次 Z3-D 的实际签收输入。
TASK_NAME="pair-shard-matrix-$(date +%Y%m%d)-r01"
python scripts/benchmark_production_pair_days.py prepare \
  --expected-revision "$RUN_SHA" \
  --seed-preflight "$Z3D_INPUT_PREFLIGHT" \
  --resource-config "$Z3D_RESOURCE_CONFIG" \
  --complete-process-sample "$Z3D_SAMPLE" \
  --expected-sample-sha256 "$Z3D_SAMPLE_SHA" \
  --dates "${DATES[@]}" \
  --state-root "/home/wangly/.local/state/sirui/$TASK_NAME" \
  --output-root "/home/wangly/hdd-store/outputs/sirui/$TASK_NAME" \
  --hot-root "/tmp/wangly-$TASK_NAME" \
  --object-publication-prefix sirui-wangly/wangly \
  --object-publication-mount /home/wangly/hdd-store
bash "/home/wangly/.local/state/sirui/$TASK_NAME/run-matrix.sh"
```

`prepare` 只校验并生成四组命令。生成的脚本依次以四个全新 guard 进程运行“顺序/两日重叠 × 分片关/开”，全部使用 `heavy_task`、16 核、100 GiB、swap 0 和交易窗口冻结。四组除分片开关和日重叠数外使用同一执行配置，重股优先设置也保持相同。任何一组失败即停止，不自动重跑；已完成结果保留。

完成后生成 `comparison.json`，含各日 344 列逐位结果、科学证据摘要、四组完整 guard 记录及阶段资源记录，并上传、SHA 回读。整个对照保留预算为 4 GiB，热暂存共 8 GiB，控制目录 64 MiB；准入另外预留同账户 8 GiB 待签收峰值与 64 GiB 余量。结果供用户决定 Z4 是否启用分片，验收后可按本任务命名空间处理热暂存；持久对照结果至少保留到 Z4 执行配置确定。

耗时先用 `2 × 顺序关闭分片的所选日合计 + 2 × 顺序开启分片的所选日合计` 作保守参考，另计启动、签收与持久回读；两日重叠的收益以实测为准。按 r05 普通日约 300–600 秒估算，2–3 日四组约需 40–120 分钟；包含 001391 长尾日时应单独加入两次不分片长尾，不能套用普通日估算。本会话不执行整日对照。
