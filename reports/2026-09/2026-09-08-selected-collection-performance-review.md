# 2026-09-08 旧因子定标计算效率审阅

仍有明确的提速空间。建议先处理 F42 窗口展开、lifecycle 的 attrs 深复制、分组索引重复取数、候选列投影，再处理启动与发布的串行开销。现有证据不足以保证这些修改一定能把完整单日压到 60 秒，也不支持“当前条件下不可能达标”的结论。

本次是性能审阅：读取了“26.9.8 旧因子定标”的完整可用任务记录、本地业务调用链、服务器 r05 证据及独立 profile，并做了两项本地合成微基准。没有修改生产代码，没有部署、恢复阶段 A 或运行阶段 B。微基准只证明局部机制，不能作为正式性能成绩。

**审阅版本与任务范围**

- 审阅完成时本地 HEAD：`63948f2220f79f4397242a3928c9926feac88c57`，分支 main；入口记录的基线为 `ca250fa300796788f19719751f9d902bd088c1d3`。两者差异已核对，涉及独立 depth-match 路径，不改变本报告涉及的采集调用链。
- 服务器只读核验 HEAD：`ed5059296ed5536aecacd29af8fc2fac5d4b4cd0`，当时 checkout clean。
- 最快完整单日的业务 revision：`9714b120890bd0b68f82ac9a346933d30781925c`。
- 本地保留 CONTEXT.md 修改及其他任务未跟踪文件。NumericOrderPrestate 和深度回放选项已包含在上述 HEAD，位于独立深度接口，不是当前采集调用的 build_event_prestate_accelerated；本次不把它当作已验收的采集优化。
- 阶段 A 只采集授权清单中的 2026-04-22，包含 2889 股票日、25,851,605 条原始事件；2883 只股票有证据，6 只无证据均需记账。保留 Open5m 及必要开盘前上下文，复用六通用核、F85、Z12。
- 阶段 B 才执行 200 日补算、F40 跨日冻结、九参数汇总和 runtime 发布。阶段 B 尚未授权；全时期因子计算和 300 秒验收也不在本次范围。

调用链为：完整业务外层计时 → selected-date 入口与依赖检查 → 单日子进程 → DailyScheduler 读取和分派 → StructuralCalibrationConsumer → 事件规范化、共享回放、生命周期与候选归约 → F16/F31/F42/RV/p03 支持及 F40 事实/raw gap → 日级支持归并和归档 → receipt/input_receipt、完整性校验和进程退出。主要入口见 [run_open5m_selected_date_calibration.py:548](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_selected_date_calibration.py:548>)、[run_open5m_real_data_calibration.py:743](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_real_data_calibration.py:743>)、[formal_real_data_calibration.py:728](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_real_data_calibration.py:728>)。

**实测意味着什么**

五轮完整业务耗时依次为 200.941299059、131.994688910、122.808575274、125.564823983、120.952396510 秒。r05 相比首轮约快 1.66 倍，仍没有一轮通过 60 秒。交接证据记录 r02–r05 的 17 批、13,987,883 行支持值与权重相对基线逐位一致；本次读取该差分记录，没有重新跑全量差分。

| r05 指标 | 数值 | 解读 |
|---|---:|---|
| 完整业务 wall | 120.952396510 s | 正式单日成绩 |
| 累计 cgroup CPU | 1197.210390 CPU s | 包含该资源边界内 CPU 工作 |
| 首只任务开始至末只任务结束 | 79.786510 s | 根据 task 时间戳重建 |
| 累计 worker_execution | 1121.374868 worker s | 是任务持续时间之和，不是 CPU 采样 |
| 计算区间平均任务占用 | 14.0547 个 worker | 并非长期只有一个 worker |
| 满 16 个任务的时间 | 43.840899 s | 仍可改善利用率，但收益有限 |
| 完整业务中位于上述任务区间外的时间 | 41.165887 s | 启动、初始化、编译、归并、发布、退出等，尚需拆开测量 |
| setup_and_metadata | 9.330697 s | **已包含**下行编译时间 |
| replay_kernel_compile | 8.575914 s | 在业务计时内 |
| source_read_and_scheduler | 87.558176 s | 含读取与计算重叠、事实归档等 |
| date_merge_and_write | 8.190529 s | 一部分归并、写入和验证，不是全部发布开销 |

如果 CPU 工作仍为 1197.21 秒，在 16 核下，即使没有等待，工作量下界约为 74.83 秒。要进入 60 秒，至少需减少约 237.21 CPU 秒，即 19.81%；这是按现有 CPU 工作量估算的必要条件，实际还要给串行阶段留时间。不能只靠增加队列或重新排列任务达到目标。

002361 的任务开始于计算区间第 27.861536 秒，结束于第 69.062721 秒，执行 41.201184 秒；末只任务在第 79.786510 秒才结束。这只重票值得优化，但其 41 秒不能直接视为最后的串行拖尾，也不能直接从 120.95 秒中扣掉。

另有两个计时字段容易误导优化方向：

- `collector_f42` 全日只有约 0.043 秒，只记录已有 F42 结果的拼接。F42 主计算已经在候选消费期间发生，记在 `pair_score_derive` 内；后者全日累计 121.296 worker 秒，002361 上为 24.962 秒。
- `pair_arrow_encode` 全日为 38.105 worker 秒，但当前 dispatcher 支持 array view，传入 `encode_arrow=False`。这个字段也包含数组切片、列派生、字符串常量展开等，不能将它全部归因于 Arrow 序列化。见 [formal_pair_stream.py:1042](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_pair_stream.py:1042>) 和 [formal_pairing.py:3308](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_pairing.py:3308>)。

**建议按以下顺序实施**

1. **把 F42 的“逐扁平位置二分”改成区间顺序展开，并共享 own/opp 的公共工作。优先级最高，预计收益大，改动成本中等。**

   代码位置：[formal_bbo_matching.py:258](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_bbo_matching.py:258>)、[formal_structural_calibration.py:664](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_structural_calibration.py:664>)、[formal_pair_reducers.py:2112](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_pair_reducers.py:2112>)。

   当前已做同旧单、方向、动作时间和序号的幅度归约，并共享 prepare_pairs/prepare_support 缓存。这些优化应保留。剩余问题是两个 collector 各自遍历同一 starts/stops，分别展开组合，随后用 own/opp 条件排除其中一部分。

   `_ragged_window_pairs` 对每一个展开后的组合位置调用向量 searchsorted，将扁平位置映射回区间；随后创建 preceding、mask 和多个索引数组。002361 profile 中，该生成器累计 4.998 秒，其中其 searchsorted 为 3.861 秒。全部 searchsorted 虽有 61,444 次调用，但分组候选的 59,926 次小查询合计仅约 0.081 秒，不能混为一谈。

   建议分两步：先仅替换整数索引展开，对每个输出块定位首末区间，以裁剪后的区间长度 repeat 或编译顺序填充索引；保持相同展开顺序、批次上限和跨批边界。再让 own/opp 共用一次有界枚举和公共资格筛选，依据实际 BBO 变化侧路由到各自 best/计数。

   本地合成诊断：6000 个区间、1,789,556 个组合、块上限 250,000，交替执行各五次，中位数由 **50.45 ms → 24.98 ms（2.02 倍）**。七组有效输入的逐块输出完全一致，包含空区间、零长度、单区间跨块、随机区间。新展开不改变浮点计算，但该探针没有替代正式异常输入测试及真实日包差分。

   更进一步可按 bid_changed 预建有序事件子轴，避免生成随后必然被另一侧筛掉的组合。必须映射回原 event ID，保留生命周期、时间/序号端点与缺失掩码。浮点响应仍保持 `strength * kernel * amplitude` 的乘法顺序；不能直接启用 fastmath、重写指数代数式、截断小权重或取消候选计数。Numba 适合先编译整数展开；将 exp/power 一并编译需要另做逐位验证。

2. **把 PreparedPairCandidateInputs 从 lifecycle.attrs 移到显式对象引用。收益明确，成本较低。**

   代码位置：[formal_engine.py:1698](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_engine.py:1698>)、[formal_engine.py:1846](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_engine.py:1846>)、[formal_engine.py:1993](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_engine.py:1993>)。

   `_prepare_direct_pair_inputs` 已返回 `(lifecycle, prepared)`，但 build_lifecycle 丢弃第二个返回值，再从 attrs 找回。prepared 内含订单、撤单和 child CSR 数组。Pandas 在取列、astype、切片等操作中传播 attrs，导致这些数组及对象重复深复制。

   独立 profile 中 deepcopy 累计 2.652 秒，NumPy 数组 deepcopy 有 1224 次；__finalize__ 的主要调用者是取列的 _box_col_values，贡献 1.674 秒。这是读取实际 profile 和源代码共同支持的热点。该时间与下游函数累计时间有重叠，不能重复加总。

   建议在 graph 闭包或 SharedArtifacts 的专用字段中保留 prepared，直接传入候选生成器；DataFrame.attrs 只保存小型 schema/窗口身份等元数据。优先在源头改，不能先复制整个 DataFrame 再清 attrs，因为复制成本已经发生。也不要全局修改 Pandas deepcopy 行为。

   验证重点是 prepared 的对象生命周期、只读约定和合法数据身份，逐位对照 F16、F31、F42 支持及 F40 事实。不能为了省复制一并丢掉价格单位、窗口 hash 等必要元数据。

3. **缓存分组索引的排序键数组，消除每条撤单一次的整组 gather。收益明确，成本低。**

   代码位置：[formal_pairing.py:1477](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_pairing.py:1477>)、[formal_pairing.py:1564](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_pairing.py:1564>)。

   `_GroupedOrderIndex.window` 每次执行 `orders.submit_ts_ns[time_positions]`；这是高级索引，会重新生成整组数组。当前 _OrderGroup 只缓存位置，不缓存对应的时间值。存在 event_radius 时，序号索引也有同类问题。

   建议建组时保存只读 time_values/seq_values，查询时直接二分；进一步可在同组撤单上批量计算左右边界。索引位置与时间键应同时保留，确保最终候选仍按原 canonical 顺序返回。当前无 event gate 的实际路径以时间数组为主要收益来源。

   002361 上 window 调用 29,963 次，自身耗时约 1.344 秒。局部合成诊断使用 60,000 条订单、3000 次边界查询，缓存数组包含在计时内；五次中位数 **133.18 ms → 8.64 ms（15.42 倍）**，左右边界完全一致。这个倍率只适用于所测查询机制，不代表配对或全日能快 15 倍。

4. **给定标候选流指定必要列，并按消费者需求缩小 PairStockContext。预期收益中等，成本中等。**

   代码位置：[formal_real_data_calibration.py:754](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_real_data_calibration.py:754>)、[formal_pair_stream.py:965](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_pair_stream.py:965>)、[formal_pairing.py:3420](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_pairing.py:3420>)、[formal_engine.py:1957](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_engine.py:1957>)、[formal_response_engine.py:2853](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_response_engine.py:2853>)。

   StructuralCalibrationConsumer 已投影 prestate，却没有传 `pair_candidate_projected_columns`，候选流因此默认生成完整 V5 schema。工厂中包含逐行重复的 config/policy/quote hash、布尔常量和部分不被本次支持采集消费的解释字段。数组 view 已存在，下一步应减少列本身的生成，而不是再提“用数组替换 Arrow”。

   先汇总本次评分 signature、local-best reducer、F42 及必要诊断的列依赖，显式投影所需列；固定 hash 能按合同转入 batch/run metadata 时，只保留一次。资格检查、价格单位检查和必要诊断必须照常执行，不能因为某结果列不再输出就不计算对应门控。

   build_pairs 对 reducer 无条件建立通用 PairStockContext，其中 lifecycle、order_prestate、cancel_prestate 又构造成列式查找，F42 自己还准备 BboResponseInputs。profile 上 build_pair_stock_context 1.084 秒，两个 IntColumnarLookup.from_frame 合计 1.047 秒。应根据 F16/F31 reducers 的真实需求缩小 lookup，或让它们复用已有数组；不能直接删除 context，因为 local-best reducer 和 cancel anchor 仍可能依赖它。

   先做低风险列投影，再评估 context 拆分；其收益与 attrs 修复有重叠，应在 attrs 优化后重新 profile。

5. **保留回放输出的数值数组，减少 nullable 标量装箱和 Top-5 list 往返。覆盖全市场，成本中高。**

   代码位置：[event_prestate_accel.py:1419](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/event_prestate_accel.py:1419>)、[event_prestate_accel.py:1453](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/event_prestate_accel.py:1453>)、[formal_recovery.py:22](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_recovery.py:22>)。

   回放内核已编译。其输出仍被 _materialize 逐行转成 Python int/pd.NA，以及逐行 Top-5 列表；p03 的 _visible_submitted_depth 又逐行取 len，再 np.stack 回二维数组。大数组 → Python 对象 → 大数组的往返适用于很多股票，不只是002361。

   先用数值缓冲区加缺失 mask 构造 nullable 列，保留既有 dtype。再设计本次共享采集适用的数组投影，直接把 Top-5 价格和有效深度计数传给 p03/F16 所需步骤。需要保留不足五档、缺失盘口、市场单参考价、重复事件腿和因果顺序。

   r05 的 event_prestate_build 全日累计129.750 worker秒，但其中包含真实盘口回放，不能声称全部可以省掉。p03累计81.998 worker秒也包含编译内核和必要业务。对这些阶段应分别计量“回放”和“物化/输入准备”。

   本地另一任务的 NumericOrderPrestate 仅面向 order-only 深度接口；本次还需要 trade/cancel 行及不同状态，不能直接套用或把该深度接口的优化作为本次采集的已验证收益。

6. **压缩启动和发布的重复工作，尤其是日包重复解码校验。潜在 wall 收益可观，需先拆分计时。**

   代码位置：[run_open5m_real_data_calibration.py:794](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_real_data_calibration.py:794>)、[run_open5m_real_data_calibration.py:388](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_real_data_calibration.py:388>)、[run_open5m_real_data_calibration.py:416](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_real_data_calibration.py:416>)、[run_open5m_selected_date_calibration.py:323](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_selected_date_calibration.py:323>)、[run_open5m_selected_date_calibration.py:754](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_selected_date_calibration.py:754>)。

   当前单日新产物在子进程末尾 load_reusable_day_pack 校验一次；父进程 _publish_child_day 在修改 receipt 前后分别再调一次；collection-only 最终 _validate_completed_day 再调一次。每次不仅验包 SHA，还重新读 Arrow batch、计算每段支持 hash、检查数值与权重。父进程两次校验之间只修改 receipt/input_receipt，并未改 day_pack 内容。

   建议区分不可变数据包的语义校验与可变 receipt 的身份校验。同一次业务发布中，已验证的数据包可携带绑定包内容 hash 的验证结果；receipt 更新只核对实际变化的绑定，最终保留一次针对持久化内容的完整校验。跨运行 resume 仍须验证实际字节，不能只信路径、mtime 或旧 success 标记。F40 已有“内容解码一次、后续验证实际字节 hash”的机制，日包可采用相同分层思路。

   day_pack.arrow 仍在正式 scratch/pending 写后 os.replace 到 output，而两根在 S3FS 上。它不是 F40 大归档的旧目录搬运问题；后者已优化。可评估本地生成并向目标 pending 上传一次、校验后发布，保留最终存储验证及崩溃恢复合同。当前日包约62.9MB，是否值得改需用独立 write/hash/rename 计时判断。

   8.576秒回放编译在读数之前串行执行。可在业务计时内将数据库读取的安全准备与编译重叠，或固定可复用编译策略；不能让最终验收偷偷多出预热，也不能在已有活动线程时随意 fork。当前已做父进程编译与fork继承，不应重复把它列作尚未实现的优化。若保留每轮空缓存，优先研究计时内重叠与实际未预编译 signature；若改部署编译缓存，需建立新的固定缓存口径并记录构建成本。

   完整业务中约41.17秒位于实际任务执行区间之外，但不能把它全称为发布浪费。建议新增导入、父进程预检、子进程预检、JIT、归档、支持归并、上传、语义验证、receipt、退出的低开销计时，再决定下一项。

7. **调度与查询分片放在计算优化之后，避免单凭“重票”调参。收益待测，成本中等。**

   代码位置：[scheduler.py:1493](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/scheduler.py:1493>)、[scheduler.py:1577](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/scheduler.py:1577>)、[query_plan.py:42](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/query_plan.py:42>)、[run_open5m_real_data_calibration.py:824](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_real_data_calibration.py:824>)。

   已有16 compute worker、64队列、按缓冲区input_rows排堆的机制。lookahead=1使前期可选任务很少，但读取跑在计算前面时，已有缓冲堆会按大票优先，不能说当前完全没有优先调度。002361、002580都在末批小票前结束，现有证据不支持“先把两只重票挪到队首就能省几十秒”。

   可在保持universe完整覆盖的前提下，用已有 priority_codes/互不重叠查询分片，让重票更早到达；小票可研究有限批量提交以摊薄每任务开销，保留逐股票receipt、失败定位与内存释放。数据库CPU、网络、parser与worker需要分开观测，不把读取和计算重叠的79.96/69.75秒直接相加，也不把全部elapsed_seconds当纯数据库延迟。

   先看优化后CPU与队列空闲。当前平均任务占用14.05/16，且进程组CPU工作已经超过60秒所能提供的960 CPU秒，因此增加worker或盲目扩队列不是首选；固定16核预算也不能自行放宽。

8. **精确归并与阶段 B 的缓存布局仍可优化，但不应抢在上述热点之前。**

   代码位置：[formal_calibration_quantiles.py:137](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_calibration_quantiles.py:137>)、[run_open5m_real_data_calibration.py:544](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_real_data_calibration.py:544>)、[calibrate_open5m_f40_stages.py:68](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/scripts/calibrate_open5m_f40_stages.py:68>)、[calibrate_open5m_f40_stages.py:98](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/scripts/calibrate_open5m_f40_stages.py:98>)、[formal_f40_stages.py:301](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_f40_stages.py:301>)。

   日级支持当前已是紧凑数组，独立组也已用最多8线程并行归并。剩余 _merge_equal 会拼接本已排序的run再全量稳定排序；可评估编译的多路精确归并，以及已合并run的分位数快速入口。比较条件必须保留每层等股票日/等日期的归一化顺序、重复值math.fsum语义、补偿累计和右连续逆CDF，不能用普通sum/cumsum或近似分位数直接替换。r05整个归并写入段只有8.19秒，优化上限应据此判断。

   阶段B已复用raw gap、保存episode缓存、cost使用best_only、match用lambda阈值、匹配只执行一次，独立连通分量及稀疏/稠密策略也已有相关实现与回归。不要再次建议引入这些已有措施。anchor阶段将search_wall设为0，只提取不受待定界截断的首个合法后继，因此本次未发现它全量生成未来候选的情况。

   真正仍可评估的是：anchor/cost/match每阶段读取同一episode归档时，重复验证、解包、从Parquet恢复DataFrame及重建有序订单索引。可保留按事实hash和episode参数标识的有界本地数值缓存，在跨阶段复用；只复用不受search cap/lambda影响的输入和索引，阶段专有支持与匹配receipt仍独立。旧的阶段依赖顺序不能合并。

   _day_stage目前写一遍完成顺序的stock_audit.jsonl，随后又按股票排序重写；进度每16票向正式根atomic_write_json。若这些路径处于S3FS，可借用阶段A的本地热进度+周期持久化方式，最后输出确定性audit。三日并行仍受同一总worker和内存预算约束，不能为每个阶段各开一套16核池。这些是阶段B静态审阅意见，没有阶段B实测或加速承诺。

**验证和实施顺序**

第一批建议只做 attrs 显式引用、分组索引键缓存、ragged整数展开和候选列投影。它们能缩短热点，业务语义改动较小，容易逐项归因。第二批再做own/opp融合、数值prestate接口，以及启动/发布重排。

可复用已有回归：F42 action-group逐位对照、下溢和penalty边界、候选3.11秒端点、生命周期排除、重复事件与批次顺序；见 [test_formal_bbo_matching.py:137](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/tests/test_formal_bbo_matching.py:137>)、[test_formal_bbo_matching.py:169](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/tests/test_formal_bbo_matching.py:169>)、[test_formal_pairing.py:233](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/tests/test_formal_pairing.py:233>)、[test_formal_structural_calibration.py:290](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/tests/test_formal_structural_calibration.py:290>)。新增投影需验证所有必要业务字段与异常输入行为，并覆盖空区间、超大单区间、重复时间戳/序号和不同批次边界。

正式收益必须回到同一代表日、2889股票、相同输入身份与资源预算；核对支持值/权重逐位一致、F40事实、覆盖、receipt、无证据股票、guard与进程退出。部署最终revision后需连续两次完整业务都不超过60.000秒，较慢的一次决定是否通过。单票profile和本地微基准均不得替代。

**证据路径与局限**

服务器基础目录：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks`。

- 完整r05：`collect-2026-04-22-9714b12-r05/business_timing.json`、`run_summary.json`、`evidence/profile_summary.json`。
- 调度重建：同目录 `daily_evidence/date=2026-04-22/scheduler_manifest.jsonl`。按worker_started_at/worker_finished_at重建，不把queue_wait的累计值当wall。
- profile：`profile-2026-04-22-002361-ed50592-d01/profile.prof`。本次读取了pstats调用者关系。该诊断仅覆盖002361，采集约33.686秒，之后收尾失败、guard为1；profile可用于定位，不能视为成功完整运行。
- 本地微基准数据：[JSON](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-08-selected-collection-performance-review-probes.json>)。Python3.13.7、NumPy2.5.2、Windows，随机种子20260908；与服务器Python/NumPy环境不同。使用实际源函数AST提取原ragged实现，比较局部区间展开；索引探针复现window中的取数及左右二分，不代表完整候选生成器。两项都交替测五次并报中位数。
- 运行背景：[暂停交接记录](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-08-selected-collection-stage-a-handoff.md>)、[单日台账](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-08-selected-collection-60s-ledger.md>)。

本次没有新的真实全日性能数据，没有把重叠的profile时间相加，没有将任一局部倍率外推为端到端收益。现有证据最支持的下一步是减少重复数组处理和无用物化，并为启动/发布补齐分段计时。
