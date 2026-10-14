# 深市 328 列单日计算的优化分析

目标是让 2025-11-18 的完整业务进程在 240 秒内成功退出。股票池、328 列、冻结参数、完整候选漏斗、精确匹配及独立持久回读验收保持相同。601 日生产任务保持暂停。

## 当前实测与时间预算

当前分析版本为 `1f47f17da2c17a82034448b3dc82595009a893ee`。完整业务耗时 574.212938 秒，未通过四分钟要求。2875 行、328 列、NaN 位置及老库科学证据与冻结基线精确一致，科学证据 SHA-256 为 `c7cfbce2ad359680d97ec5a390bb0a6e6cf31b35141f62069848747ef61e6335`。

| 范围 | 实测 | 对优化的意义 |
| --- | ---: | --- |
| 完整业务 | 574.213 秒 | 正式验收边界，不能用某个子阶段代替 |
| 老库运行器 | 443.579 秒 | 外层四来源发布、独立验收与合并还增加约 130.634 秒 |
| 股票计算阶段 | 295.674 秒 | 最重股票影响关键路径 |
| 最重股票 301638 | 261.815 秒 | 单个股票已经超过完整日目标，必须减少其计算或精确拆分 |
| 最重股票共享链路 | 214.527 秒 | 优先于优化只有 4.103 秒的末端聚合 |
| 该股票 pair 派生 | 158.371 秒 | 包含 BBO 与 Response 等消费步骤，不能与这些子步骤重复相加 |
| 日桶合并与提交 | 53.752 秒 | 发生在股票全部完成之后，既有 CPU 工作，也有持久发布等待 |
| 日面板写入与清单收尾 | 17.005 秒 | `shard_write` 已包含在此范围内 |
| 老库运行后验证 | 25.977 秒 | 包含状态清单及 F40 引用核验，需要进一步拆分 |
| 独立订单验收 | 49.892 秒 | 32 个组件、98339665 行，读回和科学验证必须保留 |
| 查询 | 30.455 秒 | 与计算重叠，不与股票计算机械相加 |
| 全 scope CPU | 4638.332 CPU 秒 | 平均 8.047 核，不能仅凭配置有 16 个 worker 宣称充分利用 |
| scope 峰值内存 | 47340851200 字节 | 约 44.09 GiB；swap 为 0，有余量但仍须字节准入 |
| 派生暂存峰值 | 2951806416 字节 | 小于 8 GiB；持久对象、系统盘账户配额与 tmpfs 分别核对 |

各阶段有嵌套与重叠，上表不是可加总的流水账。CPU 秒除以 16 约为 290 秒，说明仅消除等待、维持当前工作量仍不够；还需减少重复 CPU 工作。该数值是全 scope 的理想下界估算，不是股票计算阶段的预测。

证据目录：`/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/perf-20251118-20261014T0235Z/optimized-r04`。完整样本 SHA-256 为 `3a50a9f12563a2753808745ac28e989b419196384fce38a31706921d5e1021ed`；科学比较保存在同任务本地暂存 `optimized-r04-equivalence.json`。持久输出仅按任务账户读取，原始 L2 数据留在公司服务器。

## 五份参考记录的适用范围

已阅读 `D:\MG\！Internship\BUILD\汇报\content\daily` 下的五份完整记录，并核对当前实现。历史耗时对应不同日期、列数和业务范围，不能作为本任务的成绩。

| 记录 | 可复用的思路 | 本任务中的适用边界 |
| --- | --- | --- |
| 2026-07-22 | 公共工件只建一次；候选经过内存时完成归约；融合回放；临时明细与持久结果分离 | 当前已采用融合回放、流式 pair 与共享 L2；需继续检查消费者是否重新展开对象、重复准备索引或复制数据 |
| 2026-07-29 | 精确 Response 的范围复用、批量归约、上下界成本核算；本地 spool；score-only 与运行时缓存 | 已有精确查询、列式归约与依赖缓存；重点检查每个批次重复的投影、排序、核计算与 BBO 图处理。历史候选资格和时间窗调整不能照搬 |
| 2026-08-06 | 进度锁、等待与 CPU 工作量对账；列投影、共享 scorer/context；完整日封口后验收 | 当前进度、Numba、派生暂存已在本地，仍需查 IPC、F40 持久引用、清单读写及长尾。保持正式订单审计，不能关闭任务要求的指纹 |
| 2026-09-02 | 一次数值编码、轻量进程输入、边读边算、独立工作重叠 | 可以复用编码和共享调度；当前 Doris 必须使用账户锁串行范围页，不能照搬当时三表并发、IN 股票池、GPU 或取消随机对照的研究调整 |
| 2026-09-03 | 生命周期与回放 primitive 复用；精确连通分量匹配；数组贯穿归并与验证；按消费者投影 | 定标只要充分统计量，而完整评分需要全局匹配和完整证据。可以复用算法、索引和内核，不能将定标的零惩罚最大值归约直接替代正式 BBO 匹配 |

## 全链路机会与函数级复用决定

优先级依据当前实测关键路径、累计工作量及合同约束确定。待测项不作提速承诺。

| 层次与现有函数 | 当前成本或限制 | 复用与评估决定 | 正确性依据 |
| --- | --- | --- | --- |
| 输入与启动：`ModelSources.__init__`、`model_runtime_identity`、`load_cached_quote_tick_validations` | 老库启动约 5.20 秒，完整日预检另记且绑定 revision | 直接复用冻结输入检查；检查同一进程重复读取的配置、固定对象与依赖身份，允许复用已校验的不可变内容 | `test_formal_model328_sources.py`、版本和文件 SHA 绑定 |
| 取数：`QueryPlan.for_research`、`_iter_code_range_pages` | 查询约 30.45 秒，已与股票计算重叠 | 保留单日、串行 SQL、完整页、预算二分和两页内存界；检查页内处理及关键重股票到达时间，不能用并发 SQL 补偿计算慢 | query-plan 范围页、行序、重复行、页预算测试 |
| 调度：`DailyScheduler` 的准入、队列和进程池 | 2868 个任务执行累计 3858.44 秒，引擎累计 3541.43 秒；差额约 317 秒，父进程接收累计约 49.55 秒 | 分开核算 worker 外壳、临时文件、结果序列化及内存回收；复用已有字节准入，评估 4/8/16 核代表样本及尾部忙碌率 | scheduler 与正式面板进程测试；完整 scope CPU、队列及内存证据 |
| 股票内共享：`build_shared_artifacts`、`ArtifactGraph` | 共享累计 1507.96 秒，最重股票 214.53 秒 | 保留依赖闭包与一次构建；检查多个消费者是否重建相同 lifecycle、prestate、动作轴、排序轴与结构参数 | artifact graph、formal engine、生命周期与预状态精确测试 |
| 事件规范化：`canonicalize_event_block`、`split_event_windows`、`build_formal_event_replay` | 转换累计 83.90 秒、窗口准备 40.69 秒、融合回放 312.70 秒（含生命周期与预状态） | 沿用规范事件块和紧凑数组；检查重复窗口切分、类型转换及对象列复制；不改因果顺序与开盘前上下文 | canonical event、fused replay 和字段级 exactness 测试 |
| Pair 生成：`produce_pair_candidate_stream`、`_evaluate_candidate_gates_vectorized` | 枚举累计 42.73 秒，宽批编码 7.42 秒；数量门已前置 | 直接复用有界批次与资格前推；选择批次大小应比较批间固定开销、内存与真实吞吐，不能只追求更小批次 | pair 漏斗、候选次序、数量门、边界及流式等价测试 |
| Pair 投影：`PairReducerSink.consume_view`、`_project_view_sequence`、`_score_view_signature_arrays` | 同一批次有多个 sequence/signature；最重股 baseline profile 投影约 6.46 秒 | 复用当前批次投影与分数分量缓存；进一步核对可共享的有序轴、cancel 位置、指数核与重复索引，保留参数键及原浮点顺序 | pair reducers、signature 身份与 array scorer 测试 |
| Response：`ResponseBatchEvaluator.evaluate`、`_time_weighted_batch_lookup`、`_ordered_group_local_best_offsets` | baseline 最重股票 evaluator 约 33.55 秒；searchsorted 在整个 profile 中累计约 13.24 秒 | 复用已有范围去重、精确查询、排除与批量 winner；先测排序轴或目标位置是否每批重新查找，检查有序扫描与跨规格公共 lookup | response batch arrays、随机纳秒、排除反例与 tie-break 测试 |
| BBO 公共准备：`BboResponseInputs`、`support_groups`、`support_windows`、`_weighted_action_windows` | 两种 BBO 已共享输入，但 `_consume_actions` 与窗口准备在重股占明显 CPU | 优先保留数组上下文，批量处理事件范围、生命周期资格与动作核；测量每事件 Python 分发、searchsorted 与临时数组成本 | BBO response、matching 与完整图边/科学哈希测试 |
| BBO 图：`BboIntervalAccumulator`、`BboRangeIndex.query`、`BboEdgeAccumulator` | 当前重股 own response 54.48 秒、opposite 20.96 秒；96140569 个索引候选仍评估 88676894 次并访问 139201316 个节点 | 比较精确区间直接扫描与索引的真实成本，按候选密度及访问成本选择；任何剪枝都必须严格保留同分与来源顺序 | range index、interval、underflow、rounding tie、原图合并测试 |
| BBO 全局匹配：`rectangular_sparse_assignment` 与图连通分量 | own matching 2.48 秒、opposite 0.29 秒 | 直接复用求解器，当前优先级低于图构建；正式带惩罚的一对一匹配必须保留 | sparse assignment 与 BBO 完整匹配测试 |
| 股票内精确并行：`produce_parallel_structural_pairs`、`structural_cpu_slot` | 已有 2–4 路共享只读输入与 CPU slot；仅支持 local-best/零惩罚结构支持，拒绝 transform/group/burst 与逐候选指纹 | 该实现不能直接服务完整老库。可复用 slot、共享输入与分片轴；若扩展正式评分，须全局合并完整 BBO 图、跨片 group/chain、原顺序哈希，再做一次正式匹配 | `test_parallel_structural_pairs.py`；新增合同差异须独立验证 |
| F40：`build_f40_candidates`、`linear_candidate_blocks`、分量求解及候选内存重放 | baseline 最重股 scorer 中 F40 约 25.10 秒，稀疏求解约 9.80 秒；当前已保留最多 1 GiB 候选重放 | 复用已优化的候选与精确 dense/sparse 分量；细查重复枚举、排序、缓存落盘和读后验证，不能仅按 retained count 推断匹配成本 | streaming matching、continuity、全局最优与候选内存边界测试 |
| F40 持久引用：`cached_f40_matching`、`validate_matching_references`、`_load` | 引用验证串行读 receipt，随后 `_load` 再读 receipt；写入使用挂载临时文件及 rename/fsync | 复用现有身份、边内容 SHA 与恢复合同；测量引用数量及 IO，考虑有界对象发布/并行回读或复用同次已校验 receipt，仍逐个验证完整边证据 | F40 cache 身份、篡改与 resume 测试 |
| 普通 scorer：`ScoringWorkspace.get_or_compute`、`scorer_output` | `other_scorer` 累计 681.85 秒，chain 72.17 秒、cluster 65.42 秒；计时存在嵌套 | 用普通股票与重股票 profile 分离实际函数，检查订单投影、公共链、重复 set_index、groupby、copy 与状态扫描；沿用 workspace 的语义缓存键 | scorer、workspace、chain、cluster 回归及真实逐值比较 |
| 订单上下文与目的：共享 context/mechanism bank | proxy context 178.08 秒、purpose 81.31 秒、response template bank 120.71 秒 | 复用 rolling 索引、动作 profile 与 scorer 矩阵；检查数组重新编码和同一订单链重复遍历 | count proxy/context/response template 及 no-lookahead 测试 |
| 聚合与证据准备：`AggregationContext`、`prepare_raw_bank_audit`、`gather_response_winners` | 聚合累计 516.63 秒，真实数值 aggregation 仅约 27.32 秒；大部分还有证据准备 | 细分 winner gather、科学指纹、摘要、验证及临时写入；完整身份可共用列哈希，保持数值及 null mask 不变 | exactness、raw consensus、f63、response audit 测试 |
| 证据数据表示：`OwnedRawBankAuditInput`、`canonical_table_frame` | 31.11 百万响应赢家，重复规格字符串和触发列表；目前保留 Arrow int64 list | 测量每列解码字节、列表元素数及重复率；评估无损字典、紧凑缓冲和公共事件轴，避免先展开再归约。持久布局变化须统一走公共读取入口 | schema、chunk/slice/null/大整数及 v1 值指纹测试 |
| 暂存：`write_derived_fragment`、`read_derived_fragment` | 11500 个 Arrow 片段约 2.95 GB；IPC zstd 编码后日桶再做 Parquet zstd 编码 | 测量双重编码、压缩解码与元数据成本；评估压缩级别、原生编码与字典，保持 8 GiB 暂存约束和失败恢复 | derived fragments 与 day buckets 的 schema、行数、所有权、失败保留测试 |
| 日桶发布：`merge_day_fragments`、`ArtifactGeneration` | 32 个组件约 1.51 GB；响应桶读取/拼接最长 32.18 秒，总发布最长 50.40 秒 | 复用对象 generation 与完整 SHA 回读；评估桶粒度、编码线程/进程及负载均衡。可测已完成股票桶提前合并、发布与计算重叠，但必须统一 CPU/字节准入及完整日原子提交 | day buckets、artifact commit、对象边界与篡改测试 |
| 独立订单验收：`verify_published_order_audits`、`_verify_order_audit_component` | 12 个进程；响应组件 decode 最长 32.21 秒、verify 最长 11.27 秒，readback 不到 1 秒 | 优先查 Parquet 原生解码、逐股票转换与完整指纹；比较有界桶粒度与进程数，必要时直接验证列式缓冲并复用现有公式。不能跳过持久 GET、SHA、行数或科学条件 | raw-bank diagnostics、response/consensus/f63 audit 及对象篡改测试 |
| 清单：`ReceiptStore`、日 manifest、`resolve_day_manifest` | 日遥测解压后约 970.15 MB；标准 JSON 解析 6.63 秒，解压 1.86 秒 | 继续检查重复大描述与读取次数；优先公共结构去重及紧凑 codec，而非只换 JSON parser。小控制对象用直接对象接口，保留 SHA 绑定 | day manifest、receipt、科学比较与 legacy 读取测试 |
| 四来源：`finalize_direction_day`、`finalize_depth_day`、`publish_source`、源合并 | 原始输入已共享，但各来源出版与最终回执仍依次封口 | 检查辅助来源生成、发布、回读能否与老库独立验收重叠，或按独立来源有界并发；保留各来源终态、恢复和失败传播 | model328 sources、cancel、depth、四来源完整比较测试 |
| 收尾：内存回收、暂存删除、最终 sentinel | 必须计入完整业务，不能把进程退出或清理移到计时之外 | 分开计时回收与 IO；只移除本任务拥有的短期文件，不改变结果回执与失败证据保留 | complete-process sample、guard 与临时目录合同 |

## 后续实施顺序

`PairReducerSink.consume_view` 的评分与数组变换只扫描公共流字段，但完整赢家科学证据还包含全部候选字段。复用原始 `PairCandidateBatchView` 的只读数组与按序列投影缓存，按访问物化评分字段；赢家归约沿用现有比较键，只为最终更新的赢家索引收集其他字段。评分覆盖层保留原有完整字段顺序、dtype 和科学指纹，DataFrame 消费者按需物化完整投影。关键股票诊断中该投影累计 31.32 秒，需要以完整赢家 schema、逐值和指纹比较，以及完整日科学证据检验收益。

`ModelSources` 在老库完成后已有三个辅助来源的面板与科学验收结果，r06 的三个发布阶段分别为 19.10、15.98、34.42 秒。直接复用 `publish_source` 的四文件发布、完整回读和来源回执，以最多三个来源并发封口；每个来源最多四个文件任务，协调线程和文件任务共不超过 15。主调度仍逐来源提交终态；各来源的异常由其自身回调传播，其他成功回执保留。暂存扫描复用 `staging_bytes` 对并发释放文件的容错与符号链接拒绝合同。

`ModelSources` 的共享输入计算结束后，三个辅助来源的科学结果已可独立发布。复用同一个来源提交入口，将辅助发布与 `accept_old` 的独立验收重叠；按 16 核减去验收进程和主线程预留计算文件任务数。在 12 个验收进程时，最多三个辅助来源各执行一个文件任务；验收完成后老库封口继续复用既有发布。完整回执仍由所属来源依次提交，辅助错误不改变老库验收的归属。

NumPy 大数组分配直接复用[官方导入时配置](https://numpy.org/doc/stable/reference/global_state.html)，在业务入口首次导入 NumPy 前默认设置 `NUMPY_MADVISE_HUGEPAGE=0`，资源配置及基准启动记录绑定其实际值。r06 同一版本、同一关键股票的独立对照中，计算从 297.54 秒降至 201.28 秒，系统态 CPU 从 111.02 秒降至 14.53 秒，用户态 CPU 从 182.33 秒变为 183.37 秒。面板值、exactness、完整候选、replacement、calibration 及 label 边界证据一致，科学证据 SHA 为 `6ac7f066373240029a14c2753c0004feb09b0f83779f813d21b00211996686d7`。该证据支持本任务采用普通页分配；服务器全局内核策略不变。诊断记录位于服务器本任务目录的 `hugepage0-profile-summary.json` 和 `hugepage-profile-equivalence.json`，该单股诊断不计为完整日成绩。

`ObjectPublication.upload` 面向已关闭、大小已知的本地派生文件，复用现有 mc 客户端的[文件复制接口](https://docs.min.io/aistor/reference/cli/mc-cp/)。同一份 645968 字节业务证据三次上传对照中，文件复制耗时 1.7514、0.8805、0.9816 秒，输入流上传为 1.2464、1.7124、1.6768 秒；完整 SHA 回读和 uid/gid/mode 元数据一致。上传直接交付文件路径，仍保留原有所有权属性、对象命名空间及失败后暂存合同，完整回读成功后才释放源文件。真实对照位于本任务服务器目录的 `object-upload-diagnostic.json`，端到端收益由下一完整日测量确认。

`formal_panel._atomic_write_parquet/_atomic_write_json`、`ml.artifacts.atomic_write_json`、老库启动/结束控制记录和独立验收的三个汇总表沿用既有字节序列化及 SHA 合同。r07 的日面板写入为 12.88 秒，计算后的验证及结束写入为 13.85 秒；本地暂存和日桶已使用直接对象发布，这些写入仍经过挂载临时文件及 rename。复用 `publish_file` 的关闭文件上传、完整回读和成功后释放，为这些调用提供显式、局部、任务所有的对象暂存路径。面板 SHA 使用同次已验证的本地编码结果，验收保留独立持久读取；失败保留当前任务的暂存证据。

直接对象发布的消费者沿用同一对象定位与读取能力：控制记录使用 `ObjectPublication.read_json`，有绑定 SHA 的日面板和 gzip 清单复用 `stage_verified` 与公共解析器。`resolve_day_manifest` 提供显式对象读取参数，`ModelSources` 的老库和合并共用同一个面板读取入口。验收身份仍记录原始持久路径与完整 SHA，暂存路径只用于解码，避免挂载元数据缓存参与新对象的存在性判断。

完整日独立比较复用同一读取合同：`compare_complete_days` 按样本面板 SHA 回读；`scientific_audits` 按来源回执或计算结果的 SHA 回读面板与来源审计，`collect_evidence` 接收已验证的面板读取入口。比较仍覆盖全部数值、空值、字段、赢家证据及科学身份，持久路径参与原有范围校验。

1. 对当前完整日、关键股票和普通股票补齐函数级 CPU、等待及证据表解码诊断。先确认最重股票 pair 派生的真实成本，以及响应组件的 decode 成本来自原生 Parquet、列表展开还是逐股票转换。
2. 优先减少这些路径中的重复轴准备、重复扫描、Python 分发和重复物化；完整精确算法、共享结果及现有公共内核继续复用。
3. 同时评估持久证据的无损布局、暂存编码及日桶粒度。对于发布/验收重叠，先设计统一的 16 核与字节准入，并保留最后一个完整日提交点。
4. 普通 scorer 与证据摘要的累计 CPU 必须一起降，避免只优化一个股票后全 scope 的 CPU 下界仍高于 240 秒。
5. 每个完整改动通过必要检查后独立提交、推送，再核对服务器 main/目标 SHA 与运行引用，完成同步。微基准用于选择路径，只有全新进程、全新输出与暂存的完整日通过科学比较和 240 秒闸门，才报告目标完成。

临时的性能诊断可以读取本任务已提交证据，但这种复用运行不能计为完整日成绩。所有完整日仍从 Doris 重新读取该日输入。CPU 并发、暂存、对象回读与收尾均计入资源及完整业务验收。
