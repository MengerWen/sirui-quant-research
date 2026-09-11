**2026-09-12 旧因子当前代码提速分析**

本报告分析旧因子 Open5m raw-bank 的数据读取、事件回放、候选匹配、评分审计、发布、单日调度及日期间调度。结论来自当前源码和已保留的完整运行记录；本次只读取代码与既有证据，没有启动因子计算、性能试跑、部署或全历史任务。

优先方向是：减少 BBO 候选重复访问，缩短完整对象的存活时间，减少身份计算和审计中的数据复制，再改造内存准入与跨日编排。读取时的列裁剪、时间过滤、候选数组化和重股票优先已经部分实现；下一轮应沿现有调用链继续改，避免重复建设。

**1. 版本、计时和适用范围**

本地 HEAD 为 d14a8331de162d0a6f02e5d90f15a3e4fd03161a，公司服务器源码为 d3950ebf3e5d12f20ffbc1f9b1326ba91c359f0c。两者提交差异只涉及报告和证据文件，运行源码一致；服务器已跟踪文件无未提交修改。本地既有三个 PLAN 文件修改及其他研究文件不属于本次交付。

d3950ebf 已有公司 Linux 345 项回归通过记录，但还没有完整单日性能测量。下面采用同一版本 6482b8a2571a2dd5e7154a5d9b57e3d18c4d019c 的普通日和压力日作可复核基准，不能把这些秒数当成 d3950ebf 的实测结果。后续 F40 路径数组化、BBO 事件工作区与循环外提的收益仍需完整日验证。

| 指标 | 普通日 2026-04-22 | 压力日 2026-01-13 |
|---|---:|---:|
| 完整业务墙钟 | 480.603 秒 | 1149.592 秒 |
| CPU 用量 | 6118.608 核秒 | 11406.892 核秒 |
| 全程平均有效核数 | 12.73 | 9.92 |
| 内存峰值 | 40.16 GiB | 68.09 GiB |
| 面板股票数 / 有数据股票数 | 2889 / 2883 | 2883 / 2871 |
| 原始事件数 | 25,851,605 | 41,372,415 |
| 原始时间窗口候选对数 | 960,938,998 | 4,855,912,805 |
| 接受候选对数 | 68,706,893 | 298,961,146 |
| 四类审计表合计行数 | 116,750,829 | 189,179,872 |
| 调度器整日完成回调 | 70.746 秒 | 105.935 秒 |

两日完整性及精确对照通过，300 秒性能门未通过。审计行数是四表求和，不是独立订单数。纯因子业务计时不包含标签。601 日生产、标签和全期评价均未启动。

运行资源边界为 16 核、100 GiB guard、无交换；调度器准入预算为 80 GiB，每输入行预留 30,000 字节。effective_config 中另有 scheduler quota.memory_gib=120，这与实际 100 GiB guard 不同，不能拿它当可使用内存。建议把有效上限和各阶段预算统一校验，消除配置显示与实际保护之间的歧义。

若保持这两次运行的 CPU 工作量不变，即使完全用满 16 核，也分别需要 382.413 秒和 712.931 秒。达到 300 秒至少要减少约 21.6% 和 57.9% 的 CPU 工作量，且这还没有计入串行依赖和 I/O 等限制。这是针对旧基准固定工作量的乐观下界，不是对当前源码的性能预测。

依据：[暂停记录](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-11-old-factor-bank-paused.md:3>)、[已完成优化与验收记录](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-11-old-factor-300s-optimization.md:10>)、[本次只读证据快照](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-11-old-factor-code-performance-review-evidence/existing-run-summary.json>)。

**2. 已经做过的优化，以及目前真正缺少的部分**

| 方向 | 当前代码已有 | 继续提速的位置 |
|---|---|---|
| 少读列 | L2 order/trade/cancel 分别显式读取 9/9/7 列；L1 Parquet 有列投影 | 下游生成的事件状态、审计及跨进程载荷还可收紧 |
| 少读时间 | 因子数据的 SQL 已限制至 09:35 前；标签另有成交时间区间并集 | 保留开盘前订单上下文，不能直接截成 09:30 起 |
| 少用 pandas | Arrow CSV、Numba 回放、pair array view、投影候选列均已使用 | 多次 canonicalize、Python 生命周期账本、Arrow/pandas 往返和 object 审计列 |
| 重股票先算 | 查询有重点股票优先机制；调度 heap 按真实输入行数降序 | 优先级信息较粗，内存整任务预留阻塞了部分重股票 |
| 多核并行 | 16 个计算进程、队列 24；跨日期共用同一个进程池 | 同一时刻仍只消费一天，日终回调同步阻塞下一天 |
| 少重复计算 | 共享评分工件、部分投影身份复用、F40 candidate replay、响应模板共享 | 共享范围、数组表示和对象生命周期仍不统一 |
| 少写与快发布 | 候选流式归约，不写完整 pair Parquet；审计分桶、16 路发布、gzip manifest | 桶完成后尽早发布，减少尾部集中处理和每文件传输开销 |
| 减少启动开销 | forkserver preload、JIT 预热、gc.freeze、进程复用 | 单日启动与提取可进一步重叠，优先级低于计算热点 |

**3. 数据裁剪：先查下游实际生成了什么**

[formal_panel.py](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_panel.py:215>)固定了三张 L2 表的读取列；[SQL 构造](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/io.py:313>)使用显式 SELECT 与日期、股票、时间谓词。两日记录均显示 query_pushdown_fallback=false、discarded_rows=0，每表一次查询，共三路表流。

普通日整段提取约 14.57 秒，压力日约 20.48 秒，已经与股票计算重叠。读取全部交易日后再本地裁剪，不是这两次运行的实际路径。继续减少查询耗时有价值，但不能解释压力日八百多秒的差额。

因子消费者需要 09:35 前的三表数据；下界保留为空，用于恢复开盘前订单和状态。标签消费者只给 trade 加上额外区间，而不是将三表都延长到 09:45。相关合并逻辑在 [consumer_required_time_intervals](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_evaluation_specs.py:137>)。

剩余机会主要有三类：

1. **让消费依赖决定中间列。** 主引擎支持 event_prestate_projected_columns 和 event_prestate_emitted_legs，但 raw-bank 主调用只传了 pair 投影，没有启用前两项。默认生成完整事件 prestate。应先列出 284 个正式输出、4 个诊断输出及全部审计实际读取的状态字段，再确定可省略的生成工作。
2. **保留状态更新，按需物化结果。** 即使评分只读取部分订单行，trade/cancel 仍需驱动簿状态和生命周期。可对全部事件回放，只为需要读取的事件位置生成较宽的状态结果。不能把“不输出此行”写成“不回放此事件”。
3. **减少重型列的对象表示。** prestate 的 Top-N 数组最终会变成逐行 Python list；context/recovery 随后又将这些列表转回数组。可以保留固定宽度数值数组和有效长度，订单行视图只保存位置索引。深度、量能和恢复类消费者确实需要这些字段，不能直接删掉 Top5/Top10。

主路径证据见 [引擎投影入口](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_engine.py:1742>)、[实际调用](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_engine.py:2456>)、[prestate 需求判断](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/event_prestate_accel.py:205>)、[列表物化](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/event_prestate_accel.py:1485>)。

进一步的列缩窄应保留精度合同：订单号、seq 等不能转成 float64；价格与关键运算保持约定的整数单位或 float64。低基数字符串可编码，但 hash、排序和审计必须使用原来的逻辑值、空值与 dtype 语义。

**4. pandas：应移除高频边界转换，而不是按库名整体重写**

输入 CSV 已使用 Arrow 明确指定 dtype，再转 pandas。实际浪费来自同一份数据在不同层重复准备。

当前顺序包括 snapshot 将三表拼接并稳定排序、lowlat standardize 再复制/转换/排序、event window canonicalize 再次标准化。相关入口为 [snapshot events](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/events.py:22>)、[lowlat events](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/lowlat/src/lowlat/events.py:151>) 和 [event windows](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/event_windows.py:140>)。

建议增加内部不可变的 canonical event block：数据第一次经过类型、空值、排序检查后携带这些不变量；内部消费者按索引取视图，外部入口仍执行校验。三个原始流已有排序时，可以研究一次稳定归并，替代多次拼接和排序。必须保留 channel/seq 相同情况下的原表来源次序、event_pos、开盘边界和诊断字段。

生命周期仍是另一处较明确的 Python 热点。当前加速 replay 路径会先计算 prestate，再独立调用 lifecycle；函数名里的 fused 并不代表完整状态和生命周期在同一个编译循环里完成。生命周期会建立 Python 账本、遍历 itertuples，并最终重新构造 DataFrame。两日 lifecycle 累计 worker 墙钟分别约 330.7 和 536.3 秒。

可用整数订单槽位、数值数组、CSR 事件历史表达生命周期，并让同一次编译回放同时更新簿状态和生命周期。已有 prestate 复用应保留；不要重新建一套重复账本。证据见 [formal_event_replay.py](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_event_replay.py:141>)、[formal_lifecycle.py](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_lifecycle.py:501>)。

Arrow 并不保证所有 pandas 转换都零复制；带空值、字符串、嵌套列表和不合适的 chunk 布局均可能需要转换。保留列式缓冲区直到明确的边界，比单独替换 read_csv 更直接。[Arrow 官方说明](https://arrow.apache.org/docs/python/pandas.html#memory-usage-and-zero-copy)。

**5. 候选与匹配：压力日最值得投入的算法部分**

压力日事件量是普通日的约 1.60 倍，原始候选对却约 5.05 倍，接受候选约 4.35 倍。以原始输入行数预测成本会明显漏掉局部事件密度和候选组合数量。

| 阶段累计 worker 墙钟，秒 | 普通日 | 压力日 |
|---|---:|---:|
| pair_score_derive | 262.4 | 1965.2 |
| pair_window_enumeration | 80.7 | 181.2 |
| pair_sink_finish | 236.7 | 410.6 |
| F40 matching_and_cache | 282.5 | 672.2 |
| F40 paths_and_edge_audit | 69.4 | 106.0 |

这些是并发 worker 内计时，部分阶段互相包含，不能相加得到整日耗时，也不能直接当 CPU 核秒。

当前 BBO 已经用数值组键、数组区间、编译累加和事件工作区，并在最后做完整匹配。d3950ebf 又将区间不变量外提，但幅度候选仍逐个访问。旧版 6c18a83a 的压力股票 002202 剖析中，BBO consume 累计 361.49 秒，append_event_ranges 累计 319.55 秒，说明该环节值得继续研究；该剖析不能代表 d3950ebf 的实际收益。

优先研究 **怎样在结果严格相同的前提下减少访问次数**：

- 按事件、方向、替代订单和原订单组建立索引，避免同一适格集合被多次解释或扫描。
- 对重复区间、重复端点复用定位结果，将 source ordinal、订单轴和适格掩码沿整个候选链传递。
- 仅在能证明对全部下游消费者无影响时，跳过被支配候选。证明要包括阈值、原 float64 计算、浮点舍入后的同分情况、原始顺序及最后全局匹配。
- 将独立事件的候选累加切成小任务，随后按原全序合并；完整图匹配仍保留。若改变组合顺序会改变结果，就不能使用该并行方式。

不应把 Top-K、每订单只保留一条、近似匹配当作等价提速。数值等价也不能仅检查几个最终分数。Numba fastmath 允许浮点重排，会影响 NaN、无穷、符号零及结果；当前精确合同下应维持原计算语义。[Numba 官方说明](https://numba.readthedocs.io/en/stable/user/performance-tips.html#fastmath)。

F40 已有候选 replay、连通分量拆分和逐分量匹配，因此这些不能重新列为待建设项。还可减少 replay 过程中 endpoint get_indexer 等重复映射，保留候选原有整数轴；按实测分量内存安排执行；缩短大图 memory_slot 占用阶段。流式分量构造需要的多遍读取未必能直接删掉，必须先证明能够在有界内存中得到相同图。

代码见 [BBO 累加内核](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_bbo_matching.py:252>)、[BBO 分组与资格处理](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_bbo_matching.py:624>)、[F40 replay](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_f40_streaming.py:20>)、[F40 分量匹配](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_f40_streaming.py:223>)。

**6. 哈希、响应模板与审计：完整性应保留，表示方式可以改**

两日 shared_exactness_identity 累计 worker 墙钟为 540.6 / 866.3 秒，pair_fingerprint 为 67.7 / 272.2 秒，response_winner_audit 为 252.2 / 407.5 秒。按输出和审计合同计算身份已经是一项显著业务成本。

当前代码已做过同帧投影身份复用、字符串类别化、行身份共享、分位数复用排序。不能再次把这些措施列成尚未实现。剩下的问题是复杂 object 值仍需递归规范化，以及不同中间表之间的重复复制、组装和编码。

具体改法：

1. 对不可变列缓存规范化 token 和行级编码，让生成者直接提供后续需要的逻辑身份输入。保持当前 v1 类型、列序、行序、空值、列表和字典编码，减少转为 Python 对象再遍历的过程。全表哈希不能从几个投影哈希推导，也不能简单拼接分片 SHA 代替原来的完整 SHA。
2. 响应 winner 直接形成 Arrow 数值列、dictionary 列及 list-offset 列。当前 gather 末尾存在 DataFrame → Arrow → pandas；prepare_raw_bank_audit 又 deepcopy、补键、Arrow → pandas。已有 PreparedRawBankAudit 应扩展为整个链共同持有的不可变对象，计算身份、摘要和写出不再分别组装数据。
3. factor、side、模板等低基数键只编码一次，同一分组索引供多个统计使用；共享量、深度和窗口数组沿响应查询、审计复用。记录把整个 response_template_bank 构建记在第一个响应 spec 上，不能据此认定 f42 那一个因子独占 500～800 秒。
4. 已启用完整审计时，现有 response prelookup 加速开关与 capture 明确不兼容。应开发兼容审计的共享计算路径，不能直接开开关或关闭审计。

代码见 [身份编码](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_exactness.py:29>)、[复杂值规范化](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_exactness.py:136>)、[共享身份生成](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_engine.py:2045>)、[response winner 物化](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_response_audit.py:100>)、[PreparedRawBankAudit](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_derived_fragments.py:179>)。

重复运行级元数据可以改为版本化 schema/manifest 引用；稀疏辅助诊断列可以单独存储后按合同还原。这属于格式演进，优先级低于内部无损优化，且需要读写双方同时支持。284 正式列、4 诊断列及原审计内容都要完整保留。

**7. 重股票优先：已有机制，主要问题是成本预测和内存准入**

查询优先列表来自冻结活动信息，最多 64 只，输出顺序仍带词典序；其实际使用依赖相应输入是否存在。独立于该机制，调度器会按已经收到的 input_rows 降序选择股票，因此重股票先算并非空白能力。

对现有任务起止时间作区间统计：

| 指标 | 普通日 | 压力日 |
|---|---:|---:|
| 首个 worker 开始至最后一个结束 | 375.95 秒 | 1001.14 秒 |
| 只有 7 个或更少 worker 执行的累计时间 | 1.26 秒 | 352.44 秒 |
| 未使用的 16-worker 槽位时间 | 34.97 槽秒 | 4583.81 槽秒 |

worker 正在执行也可能在等锁或 I/O，这张表不是 CPU 利用率表。普通日计算阶段基本占满，继续调股票顺序的空间有限；压力日有明显可改善的低并行区间。

压力日具体任务如下，开始时间以首个 worker 开始为零点：

| 股票 | 输入行数 | 开始，秒 | 执行，秒 | 调度预留，GiB |
|---|---:|---:|---:|---:|
| 002202 | 754,114 | 4.59 | 845.53 | 21.07 |
| 002195 | 947,738 | 4.55 | 818.72 | 26.48 |
| 300058 | 633,792 | 4.62 | 515.29 | 17.71 |
| 000547 | 552,919 | 520.00 | 481.14 | 15.45 |
| 002413 | 415,002 | 823.38 | 174.31 | 11.60 |

前四只按当前公式合计需 80.71 GiB，超过 80 GiB 准入预算。000547 在 300058 结束后立即开始，002413 在 002195 结束后立即开始，与整任务预留释放后才允许进入的代码行为一致。它们提交后的 queue_wait 仅约 0.07 / 0.10 秒，无法体现提交前等待五百或八百秒的问题。该证据支持准入阻塞判断，但不足以把所有空闲都归因于同一原因。

建议：

- 分别记录数据就绪、获准执行、进程开始、阶段转换、结束，补齐提交前等待。独立记录 graph lock 等待、IPC 编解码和阶段内存。
- 用冻结历史耗时、候选密度和分量规模预测成本，输入行数只作回退。调度预测只改变顺序，不进入因子计算或参数标定。
- 将内存预算拆成父进程原始数据、排队传输、活跃回放、候选/图及发布缓冲区。排队任务不应始终按最重计算阶段预留；阶段结束后有可靠释放证据才能归还预算。
- 保留已有小任务回填与防饥饿规则，按预计耗时和峰值内存联合选择下一批，避免同时启动所有最大图。
- 降低单股票峰值和整对象保留时间后，再调整 30,000 字节/行估计。旧峰值 68 GiB 不说明可以直接放开到 100 GiB；改变并发会改变峰值。

代码见 [优先股票列表](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_panel.py:286>)、[准入与回填](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/scheduler.py:1527>)、[输入行数优先 heap](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/scheduler.py:1629>)。

**8. 流式读取还缺少贯穿全链的内存背压**

compute_queue_depth=24 只限制已提交任务数，不限制父进程已经读入的股票。主循环仍继续读取 stream 并放入 buffered heap；上游队列按 DataFrame 条数限额，在约 2889 只股票、三表情况下可达约 8667 条量级，不能约束字节数。streaming_priority_lookahead=1 也只是开始填队列的序号门槛。

两日父进程 raw 缓存公式估计峰值约 2.01 GB / 3.22 GB；这不是 RSS，也未完整覆盖 Python 对象、IPC 副本和 Arrow 池。换成多日后，这类保留会叠加。

应让 SQL/Arrow 批次、三表合流、父进程 heap、IPC 和 worker 共享字节预算。预算不足时暂停上游，并预留足够空间让当前股票的三表继续汇齐；否则过强背压也可能使三表互相等不到结束标记。当前合流等待预定 code 的三表或水位齐备，可能挡住已经齐备的后续股票。可研究按“已完整就绪且优先级最高”交付，保持每股票内部稳定顺序及完整覆盖。

每次 ProcessPool submit 当前仍传入完整 CodeDayInput 和消费者配置。后续可把只读消费者配置放 worker 初始化器，股票数据用不可变共享列块或 Arrow IPC 描述符传递。必须实测总复制、传输及释放成本；forkserver 不会自动消除提交参数的序列化。[Python 官方 ProcessPoolExecutor 文档](https://docs.python.org/3/library/concurrent.futures.html#processpoolexecutor)。

代码见 [三表队列与合流](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/query_plan.py:565>)、[按 code 就绪输出](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/query_plan.py:649>)、[持续读取和缓冲](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/scheduler.py:1613>)。

**9. 日期间调度：对 601 日总吞吐的收益可能比单日排队更大**

当前在 for plan in plans 外创建一个进程池，因此没有每天重建 16 个进程的问题。但一天要等所有股票完成，再同步执行 on_day_complete，之后才进入下一天。extract_workers=8 不代表这条路径自动同时查询八天；默认一日三表对应三条查询流。materialized_day_limit 调大也不会改变这段控制流。

当前两日回调分别占 70.75 / 105.93 秒；压力日还有长时间只剩少数重股票。对于 601 日，下一天可以在这些时段补充有预算的计算工作。

建议使用一个共享 16 核计算池，维护有限个活动日期，初始设计上限可取 2～3 个，是否同时放行由总字节预算决定：

| 时段 | 日期 D | 日期 D+1 |
|---|---|---|
| D 大部分股票已完成 | 继续剩余重股票；逐桶封装发布 | 有预算时提取并启动合适股票 |
| D 最后几只结束 | 完整性检查、读回、提交日 manifest | 持续计算 |
| D 完成 | 释放本日状态 | 获得释放的 CPU/内存预算 |

日期 D+1 不必完整预载；原始数据、图任务和输出上传分别限额。每一天都有独立完整股票集合、错误状态和原子提交，其他日期完成不能掩盖本日缺失。标签模式和输入身份保持原合同。

跨日流水线改善整个 601 日作业的吞吐，不等于单日已通过 300 秒。仍须给每一天保留含排队、发布和校验的完整完成时间；不能用 601 日总时间除以 601 替代原来的独立单日性能门。845 秒的单股票关键路径也不会因换日期调度自动缩到 300 秒。

代码见 [跨日共用池但按日串行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/scheduler.py:1212>)、[同步日完成回调](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/scheduler.py:1346>)。

**10. 发布与独立验收：减少集中尾部和重复读取**

当前发布已使用日分桶、并行线程、对象传输和完整读回。两日 publication copy 累计线程墙钟约 430.8 / 826.8 秒；发布组件总累计约 537.4 / 991.2 秒。这些任务并行，不能与业务墙钟相加。真正阻塞下一天的是前述 70.75 / 105.93 秒回调，其内部还包括元数据和调度记录处理。

建议：

1. 一个桶的预期股票全部完成后立即编码、发布与读回；所有桶及空数据股票覆盖确认后才提交最终 generation/manifest。将按日集中处理变成按桶逐步完成。
2. 根据预计审计行数或字节分桶，避免最后几个重股票集中到少数桶；桶内按固定顺序写 row group，减少整桶读入后 concat 的峰值。
3. 为 Parquet 编码和上传分别分配 CPU、内存及并发预算，避免 16 路发布抢占正在跑的 16 个计算进程。跨日并行后不能简单保留所有阶段各自最大并发。
4. 在既有对象存储客户端路径内评估连接复用、已知长度上传和减少逐文件子进程。此前传输小探针不足以证明某个分片大小一定更快，需稳定的端到端数据支持。
5. 日 manifest 已用 gzip level=1；剩余机会是减少完整 JSON 中间字符串、重复元数据和一次性内存，不是首次启用压缩。

独立验收已按审计类型逐桶读取，但部分路径先对文件做一遍哈希，再解码读取。可在有界内存下让同一份已校验字节缓冲供解码复用，并让独立桶并行验证。验证逻辑要继续独立于生成逻辑，保留篡改/缺失检出能力。验收本身与业务计时边界仍分开记录。

代码见 [日分桶合并发布](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_day_buckets.py:214>)、[审计 fragment 写入](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_derived_fragments.py:505>)、[manifest 编码](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_panel.py:6147>)、[独立诊断读取](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_raw_bank_diagnostics.py:8>)。

**11. 低优先级与暂不建议的方向**

| 方向 | 判断 |
|---|---|
| 再增加查询线程 | 三表读取目前只占约 15～20 秒且已重叠；先解决内存背压及计算热点 |
| 全量切换 Polars/DuckDB | 热点大量在编译候选、图与 Python 对象；应先定位边界和表达方式，再决定局部库选择 |
| 增大计算进程数 | 实际只有 16 核配额；更多进程会增加争用和内存，不会扩大可用 CPU |
| 直接提高内存预算或降低行估计 | 先量出阶段峰值并缩短保留时间，避免把历史峰值误用作新并发下的上界 |
| 提前预热 | 已有 preload 与 gc.freeze；单日可研究提取与预启动重叠，启动仍计入业务时间 |
| 关闭审计、哈希、读回 | 改变当前验收和输出合同，不属于本报告的同口径提速方案 |
| 复用 F40 匹配缓存证明 300 秒 | 可用于获准的生产复用；不能替代要求独立新进程和新 JIT 的完整性能验收 |
| 改 float32 / fastmath | 不符合当前精确浮点与同分处理要求 |
| 提前扩大到 601 日 | 两个完整日尚未通过同版三次性能门，当前应保持原执行边界 |

全期评价代码还可检查日期/股票索引、标签掩码及多因子矩阵的共享，避免每因子重复分组准备。但它尚未启动、缺少现行实测，不应把这部分的潜在收益用于解释当前因子计算性能。

**12. 建议的实施顺序与验证指标**

| 顺序 | 工作内容 | 主要目标 | 判断完成的证据 |
|---|---|---|---|
| 1 | 补齐 ready/admit/start/stage/finish、锁等待、阶段内存及有效资源上限 | 得到可解释的准入与关键路径数据 | 所有等待与缓冲有对应预算和时间，不再只看提交后 queue_wait |
| 2 | 统一 canonical 数组表示，打通 prestate/context/lifecycle 复用；去掉 audit 往返和重复复杂值编码 | 普通日 CPU、单股票内存及审计成本 | 中间工件、身份、全部输出精确一致，完整日 CPU 与峰值下降 |
| 3 | 减少 BBO 重复候选访问，复用候选轴与 F40 映射，缩短大图占用 | 压力日 CPU 和最慢股票 | 完整候选/资格/同分/匹配/审计一致，最慢股票与压力日业务时间下降 |
| 4 | 阶段化内存准入、成本预测及全链字节背压 | 压力日低并行时间 | 准入前等待与低并行区间缩短，峰值和尾部延迟同时受控 |
| 5 | 按桶提前发布和有界跨日流水线 | 601 日总吞吐 | 日级原子性、失败恢复、完整覆盖保持；总完成时间和每日期延迟分别报告 |
| 6 | 启动、manifest、独立验收和全期评价准备复用 | 剩余尾部开销 | 各自边界实测，无额外输出或正确性损失 |

这是一份按依赖关系排列的集中优化方案；具体同合同改动应完成针对性正确性验证后一起做完整日对照，不建议每改一个小开关就重复启动完整运行。高风险的候选跳过和多日编排分别保留清晰的验证边界。

验证至少覆盖：全股票及无数据股票、完整注册列、规范事件排序、候选资格与来源顺序、F40 完整匹配与同分、响应 winner、所有订单审计、逻辑身份、发布读回及恢复身份。对排序/哈希/数值表示改造，要覆盖大整数订单号、相同 seq、空值、符号零、阈值附近浮点、跨批次事件和高密度股票。资源证据继续记录 CPU 核秒、实际峰值、swap、限流、业务墙钟；阶段累计时间只用于定位。

当前源码 d3950ebf 的完整日表现仍未知。任何“还能快多少”的具体百分比都应等完整同口径运行后再给出；本报告的优先级由已测工作量、代码依赖和可减少的重复工作支持，不预先承诺达标。

**证据文件与复核方式**

本次采集时间为 2026-09-11 15:53:37 UTC。[只读采集脚本](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-11-old-factor-code-performance-review-evidence/collect_existing_performance.py>)仅使用标准库读取保留的结果、资源、阶段和调度记录，计算 worker 区间并集/并发分布、准入估计与固定 CPU 工作量下界。它未导入业务引擎、读取 L2 明细或重新计算因子。

[existing-run-summary.json](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-11-old-factor-code-performance-review-evidence/existing-run-summary.json>)记录每份远端来源路径、字节数及 SHA-256，并保留并发阶段口径说明。快照 SHA-256：6a1b9c70066c4b685728c6fa026a1d468c8fc9918823c2b3a53eb6c9cc74f552。

两份基准均位于公司 /home/wenjie/hdd-store/outputs/sirui/old-factor-bank/ 下，目录分别为 full-6482b8a2-20260422-e8c16q24p1-m80k30-pub16-direct-gzip-r01 与 full-6482b8a2-20260113-e8c16q24p1-m80k30-pub16-direct-gzip-r01。完整业务文件继续保留在公司存储，本次只保存小型汇总。
