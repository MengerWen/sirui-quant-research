# 2026-10-09 通用 Doris 取数入口与迁移契约审计

建议为后续任务提供共同执行政策：单日查询、按返回量估算的 code 范围分页、同一时刻一条数据库查询、客户端有界解析和分组。L2 逐笔、L1 日线及历史参考数据保留各自数据契约。优化一个校准 runner 的解析器，并不会使其他正式任务自动采用同样的行为。

本审计的源码基线为 `85284a8d8a8f36903436e90b90484586339cb246`；源码行号及文中的“当前”均指该已发布版本。扫描排除 reports/ 冻结源码和 tests/。交付版本的公共读取入口、修复范围和现场实测以[最终验收报告](../2026-10-09-general-compute-efficiency.md)为准。

## 1. 规则与入口覆盖范围

根目录 [AGENT.md](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/AGENT.md#L11>) 要求单日 date='YYYY-MM-DD'、每页约一百万行以内、code 范围、避免 LIMIT … OFFSET 和大 IN、客户端排序/聚合/类型转换；避开北京时间 08:50–09:35；账户 16 核、128G，guard 100G；数据不得外发。AGENT.md:20 声称网关和日线入口已实现上述规则且同时仅一条查询，但当前源码不能支持该声明覆盖全部默认入口。

| 入口 | 已核实行为 | 后续统一方案的边界 |
|---|---|---|
| QueryPlan.create，query_plan.py:205–259 | code_range_page_size 默认 None；table_parallelism 可为 1–3；允许 priority_codes、ORDER BY code、stream shards | 新任务使用显式分页与单查询准入；旧参数不能简单与新增默认值合并 |
| build_select_sql，io.py:384–427 | range 为单日、code 上下界，无 IN/ORDER BY；非 range 仍为多股票 IN + ORDER BY code,channel_no,seq | 旧 SQL 入口仍在，需要明确 legacy 范围 |
| iter_table_by_code，io.py:564–666 | 依赖 code 连续分组的有序输入；拒绝 range spec；查询完成前可产出股票帧 | 无 ORDER BY 结果不能直接送入这个迭代器；范围页应收齐后客户端分组 |
| read_table_for_code/read_day_code，io.py:918–944 | 单股兼容接口仍走有序 SQL；空帧保留 spec.columns | 单股范围页可复用，但须明确客户端事件排序和空帧契约 |
| _iter_code_range_pages，query_plan.py:889–1045 | 第 906 行固定 tables=tuple(TABLE_COLUMNS)，没有沿用 plan.tables；第 931–952 行允许三表并发 | trade-only range 可能额外取 order/cancel；仅某 runner 设置 1 不能证明公共入口单查询 |
| load_raw_day，query_plan.py:527–591 | 范围计划仍累计完整日 frames | 分页不等于最终留存有界；适用于明确需要完整日的兼容消费者 |
| DailyScheduler，scheduler.py:860–883 | 只有显式池、三表且并发 3 或范围页，才进入 streaming；trade-only 仍走 materialized；非三表 streaming_memory_budget 被拒绝 | 单表或任意请求表集的 streaming 需要单独支持 |
| 执行准入 | io.py 未发现全局查询锁；scheduler.py:41 默认 extract_workers=2，settings 支持跨日提取 | 单查询准入应覆盖从启动到排空、wait；同账户多个进程/任务须共同协调 |

源码：[io.py](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/lv2_snapshot_workspace/src/snapshot/io.py#L384>)、[QueryPlan](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/lv2_snapshot_workspace/src/snapshot/query_plan.py#L205>)、[范围加载器](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/lv2_snapshot_workspace/src/snapshot/query_plan.py#L889>)、[scheduler 准入](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/lv2_snapshot_workspace/src/snapshot/scheduler.py#L860>)。

## 2. SQL 页面、解析批次与内存

mysql CLI 已使用 --batch --raw --quick --skip-column-names；stdout 经 1MiB BufferedReader 进入 Arrow open_csv。当前已经逐批解析，不需要为流式读取切换 PyMySQL。一次 SQL 的 code/time 范围是页面，parser chunk 是这条 SQL 内的解析批次，两者不能互相代替。

load_table_code_range 在页面内收齐 parts，concat，再按显式股票池过滤、stable argsort(code)、拆股票帧。固定 300 股票仅是校准 09:30–09:35 窗口的起始估计，不能作为完整日、不同表和不同市场的行数上限。code_range_pages 按股票数量和数值间隔划分；CODE_RANGE_MAX_GAP=1000 也不能排除范围内的池外数据。read_rows/retained_rows/discarded_rows 可以量化额外返回量。

建议利用本来就要读取的数据记录每页行数、字节、最大单股密度和投影宽度，据此估算后续页面，不发 COUNT 预扫描。预测不能保证当前日绝对不超标，须记录偏差并缩小后续计划。若单只股票仍超页面目标，可评估完整覆盖、互不重叠的同日 data_time 子区间。不得使用无 ORDER BY 结果的最后一行 code/time 作游标，也不得丢掉算法所需盘前状态或历史上下文。

Queue(maxsize=1) 只限制排队对象数。消费者当前页、队列下一页、producer 正在构建的再下一页可同时存在，不能据此证明注释所称“最多两页”。预算应包括 raw bytes、Arrow、pandas、concat/分组临时数组、排队页、在建页、worker 输入及序列化副本。100G guard 应看账户/进程树，而非仅页数。

## 3. buffered read_csv / groupby 验收契约

这是待测候选的验收要求，不代表已经实现或通过测试。

| 契约 | 已核实源码行为 | 候选必须保持 |
|---|---|---|
| 安全与列 | DorisQuerySpec 结构化输入；order/trade/cancel 与列白名单；投影必须有 code；先验证日期、代码、同日时间窗 | 校验失败不启动 mysql；不接受任意 SQL；列顺序与投影一致 |
| 类型 | Arrow 显式 string(code/side/ord_type)、timestamp(ns)、float64(price)、int32(channel_no)，其余 int64 | 不靠首批推断。seq/order_id/bid_id/ask_id 测超过 2^53 的值，避免 float 中转损失 |
| NULL | Arrow 仅用 \N 作为 NULL，strings_can_be_null=True；code NULL 整页报错；pandas 另有 keep_default_na=True | 后端各自契约明确；NULL code 不静默丢弃；空字符串、\N、字面 NULL/NA 区分；nullable 整数转 pandas 的精度/dtype 单测 |
| code | 六位数字，保留前导零；range 规范化为 string、zfill，再过滤池外代码 | 保住 000001、300001、600xxx、688xxx；公共解析器不能限制为深市；read/retained/discarded 闭合 |
| 行序与索引 | range SQL 无序；本地 stable 按 code 分组，保留单股本次返回相对行序，重置 index | groupby 保留组内行序与 dtype，按约定股票顺序交付；重复 key 不去重，分组不代替事件排序 |
| 事件顺序 | events.py:24–34 本地按 channel_no,seq stable 排序；snapshot.py:65–67 再排并校验 ts 单调 | 完整单股帧后执行算法所需排序；不同网络到达顺序应按明确事件键比较业务结果 |
| 空数据 | stream 无行不产出；range 返回 {}；single-code 空帧有 columns；计划可交付各腿空帧 | 零字节成功、零保留行、空腿、整页空、非交易日保持 |
| 错误/清理 | 独立 stderr drain，保留最多 64KiB；非零 exit 报错；login/database 信息脱敏；提前关闭 ordered iterator 会 terminate/kill/wait | EOF 后检查 returncode，不发布半页或成功标记；短读、解析失败、大 stderr、提前关闭均回收子进程 |
| 取消与窗口 | range finally stop.set 后 worker.join，可能等正在读取页完成；窗口检查仅在新查询前 | 长阶段提前避开 08:50；不能把新 SQL 等待等同自动暂停纯计算或取消正在运行查询 |
| 时间 | 裸 DATETIME 是交易所本地时间，下游不加 8 小时；带时区值才转换上海并去标签 | 保住秒以下精度、排除上界、区间缺口、盘前输入；不擅自 utc=True |

候选 groupby 可替代整体 code stable argsort 与二次拆帧，但要保持以上输出契约并量化复制量。它不必然更快，需要对实际页面测试。buffered read_csv 可先快速排空一页、确认 mysql 成功，再解析；raw bytes 与解析结果共同驻留的峰值必须预算，不能无限 read()。

[Arrow 官方 CSV 文档](https://arrow.apache.org/docs/python/csv.html#incremental-reading) 指出 incremental reader 总是单线程。现有 open_csv(use_threads=True) 与 arrow_threads=8 不证明八个解析线程已工作。read_csv 多线程解析值得测，但不能只看配置宣称提速。索引、SQL 范围与 driver 资料见 [官方资料笔记](<D:/MG/！Internship/26 Summer/❗思瑞投资/.artifacts/2026-10-09-doris-efficiency-primary-sources.md>)。

SSE 额外契约：events.py:53–57 保留 code 以 6 开头的 trade/cancel 源方向，深市则清空这两类方向。SSEOrderBook 用 B/S 识别主动腿，允许主动成交在原生 A 残量到达前出现；对被动腿、FIFO、价格及数量守恒严格检查。优化不得移除源 side、误过滤上交所代码或改写合法事件顺序。

源码：[Arrow 类型/NULL](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/lv2_snapshot_workspace/src/snapshot/io.py#L782>)、[拆分契约](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/lv2_snapshot_workspace/src/snapshot/io.py#L853>)、[事件与 SSE 方向](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/lv2_snapshot_workspace/src/snapshot/events.py#L53>)、[SSE 严格检查](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/lv2_snapshot_workspace/src/snapshot/sse_orderbook.py#L37>)。

## 4. 生产调用与具体迁移问题

| 模块及源码行 | 当前调用 | 迁移时保留/调整 |
|---|---|---|
| run_open5m_kernel_calibration_szse_history.py:305 | 三表、09:30–09:35、page_size=300、table_parallelism=1、预热计算池 | 本次实测入口；页大小和五分钟窗不推广为所有任务默认输入 |
| attention_panel.py:276 | QueryPlan.create(day,expected_codes) 默认旧 SQL | 显式未来入口；保住 TABLE_COLUMNS 与逐日股票完整性 |
| formal_panel.py:2534/4017 | priority_codes、投影、时间区间；FORMAL_L2_TABLE_PARALLELISM=3（213 行） | 优先消费移客户端；分页与 priority/ORDER/shards 当前互斥。查询审计、manifest、第 5527 行附近强校验 ==3 须同步调整 |
| formal_label_pipeline.py:449 | trade-only，无范围页 | 只请求 trade，missing legs 空帧；先解决 range 请求表与单表 streaming |
| intraday_label_pipeline.py:341、build_open5m_intraday_labels.py:189 | trade-only、盘前/锚点段和目标段分离 DataTimeInterval | 保留各窗口与缺口；不能改成全日或遗漏锚点盘前成交 |
| prescreen_inputs.py:39、run_c7_exact_depth_pattern.py:155、run_open5m_depth_match_panel.py:126 | SZSE 池、投影、cutoff、ORDER BY code、可配置 shards | 保住各自 09:35:00/09:35:10 截点和盘前状态；客户端调度替代数据库排序/分片并发 |
| run_open5m_cancel_lag.py:331 | 三表、09:35 截止、并发 3、ORDER BY code | 保住生命周期盘前输入、订单关联和重复 key 处理 |
| run_open5m_real_data_calibration.py:826 | 三表并发常量、ORDER BY code | 显式范围页和单日 canary，不能沿用旧默认取完整池 |
| snapshot.cli:149；read_day_code；lowlat/events.py:138 | 默认计划或单股兼容读取 | 单股调试与未来生产入口边界明确，保住 code 归一化和三腿 |
| anchors/rqdata_fetch.py:1196 | 可选 L2 availability 读取完整候选池 order | 范围页后本地存在性判断；复用验收缓存，避免每次扫描全部逐笔 |
| compare_open3m_interday_count_factors.py:354；readiness/absence/SSE audits | 直接 iter_table_by_code/make_query_spec | 审计读取也接执行政策，按授权输入范围本地统计 |

这里记录现有入口边界，未修改以上 runner。此次可提供 future-task 入口；历史任务逐项接入并验收，不能因公共读取器提速而宣称全部迁移。

主要源码：[正式面板](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/%E5%9B%A0%E5%AD%90/algobench/src/algobench/formal_panel.py#L2534>)、[正式标签](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/%E5%9B%A0%E5%AD%90/algobench/src/algobench/formal_label_pipeline.py#L449>)、[日内标签](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/%E5%9B%A0%E5%AD%90/algobench/src/algobench/intraday_label_pipeline.py#L341>)、[availability](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/%E5%9B%A0%E5%AD%90/algobench/src/algobench/anchors/rqdata_fetch.py#L1193>)。

## 5. 日线与 L1 要保留独立 adapter

_doris_daily_bar.py:16–55 每日执行 BARS_SQL 和 MARKET_SQL。前者是原始日线；后者仍有 COUNT、SUM、percentile_approx、CASE、ABS、REGEXP、GROUP BY。逐日串行和窗口等待不等于 SQL 只取数。建议日线只读一次，本地生成池过滤与市场汇总；单日几千只股票可能已低于页面目标，不必照搬 L2 的 300 股票，但需记录结果量。

汇总迁移应保留 med_range/med_abs_gap 的 volume>0 且 prev_close>0 条件、med_prev_close 的 volume>0 条件，以及总量单位、NULL、counts 和排序。percentile_approx 与本地精确 median 不一定同值，不能换算法后声称逐值不变。

run_l1_fetch → anchors/l1_fetch → anchors/l1_io 是另一链路。run_l1_query 接 SQL 字符串，subprocess.run(capture_output=True,text=True) 收完整结果并返回 string 列；未见公共静默窗口等待或结构化 SQL 校验。其 builder 使用 BETWEEN、<=、ORDER BY、最新证券 JOIN+MAX、换手率 JOIN。月度缓存批次可以保留，数据库查询需分日。

| L1 数据 | 迁移须保留的含义 |
|---|---|
| trading_days | 单日 metadata adapter 无 code，不能强塞 L2 TableName；非交易日空结果正常，在客户端组合日期 |
| instrument_daily 最新证券 | 截至 end 的 latest per instrument，保留退市证券；只查 end 当天可能丢记录，需完整历史或验收增量缓存 |
| daily_bar/ST | 单日原始字段、本地规范化，保留月度 parquet/manifest、PIT 股票池和 ST 日期 |
| share_structure/turnover | 分日两表，本地唯一键 JOIN；同日流通 A 股分母、单位、无效分母和重复键检查 |
| adjustment_factor | 稀疏事件历史截至 adj_end；build_adjusted_daily 使用 backward merge_asof 与 anchor_date，不能只取当天因子 |
| 文本/NULL | L1 name 等自由文本的 mysql 转义、header、NULL 规则；不能套 L2 --raw 的数字/时间/枚举安全假设 |

应共享执行政策，保留 L1/L2 各自 schema、类型、转义、历史覆盖和归一化。不得扩展现有 TABLE_COLUMNS 时破坏 attention_panel 断言。此审计未迁移 L1 历史缓存。

源码：[日线](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/scripts/_doris_daily_bar.py#L16>)、[run_l1_fetch](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/scripts/run_l1_fetch.py#L43>)、[L1 query/builders](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/%E5%9B%A0%E5%AD%90/algobench/src/algobench/anchors/l1_io.py#L68>)、[历史复权 as-of](<https://github.com/MengerWen/sirui-quant-research/blob/85284a8d8a8f36903436e90b90484586339cb246/%E5%9B%A0%E5%AD%90/algobench/src/algobench/anchors/l1_fetch.py#L188>)。

## 6. 手写 mysql 重点清单

| 当前源码 | SQL/执行特征 | 后续处理 |
|---|---|---|
| run_open5m_cancel_phase_panel.py:148/270 | 三表 UNION ALL、CAST、IN、ORDER BY code/channel/seq/etype；独立 Popen | 取原始页，本地转换与合并；保住 etype tie-break 和生命周期 |
| cancel_lag_fast.py:81/394 | COUNT/SUM/GROUP BY 与订单/成交/撤单 JOIN，SQL bundle | 本地聚合/关联，不能只替换 driver |
| order_qty_distribution.py:80/269 | CTE、精确量分布、重复 key 聚合、UNION/ORDER BY | 本地直方图与质量指标，保住非法量、未知 side/type、重复额外行 |
| three_second_gate_audit.py:33 → run_l2_three_second_gate_audit.py:208 | JOIN、NTILE、window ORDER BY、计数/直方图 | 计算移客户端，验收分位 tie-break 和窗口定义 |
| audit_intraday_interval_completeness.py:51 | 多日期 IN、COUNT/DISTINCT、MIN/MAX、GROUP/ORDER | 逐日原始列或复用完成产物，本地统计证据 |
| freeze_formal_response_canary_inventory.py:186 | code 计数、条件 SUM、GROUP/ORDER，另有 QueryPlan | canary 规则重现，SQL 聚合分支纳入清单 |
| audit_sse_factor_inputs.py:45 | official_snapshot_history_raw、mdtime 过滤/排序 | AGENT 指定官方快照源 l2.snapshot；先核对 schema/含义，不假定两表等价 |
| render_intraday_feasibility_resume_launcher.py:298/321 | SELECT 1、EXISTS(...LIMIT 1) 探针 | 探针也受同一查询准入和窗口约束 |
| bench_parse_backends / benchmark_doris_query_shapes / benchmark_doris_streaming | 诊断基准专用入口 | harness 也遵守授权、窗口和并发；不自动变为生产入口 |

这些均为后续迁移清单，本次没有迁移它们。

## 7. 实测口径与优先验证

load_table_code_range 的 elapsed_seconds 与 peak_rss 在 io.py:749–752 的 finally 写入，随后才 concat/filter/argsort/group。因此现有 QueryTelemetry 漏掉这一段耗时和峰值。first_row_seconds 实为首字节时间；process_peak_rss_bytes 是 Python 主进程历史 ru_maxrss，未含 mysql 和 worker，不等于本次页面或账户当前内存。

wenjie 实测应固定代码版本、输入身份、日窗、股票页和投影，对完整调用外层计时，再记录 drain、parse、to_pandas、filter/group、交付；记录返回行数/字节、池外比例、CPU、全进程树/账户峰值及真实数据库并发。同一原始输入检验结果等价，业务输出按明确事件键比较。EXPLAIN/profile 如需运行，是主任务授权后的现场验证；本审计没有执行。

优先验证案例：

1. 三表与 trade-only 范围页实际 SQL 次数为 3/1，未请求腿为空；全空页仍覆盖期望股票。
2. 多 plan/线程/进程同时读取时实际查询仅 1；gate 持有到子进程 wait，失败后正确释放。
3. code 无序交错、跨短块、NULL/池外/非法代码，组内相对行序、索引、dtype、统计一致。
4. >2^53 的整数及 NULL、price、秒以下时间、空字符串与字面 NULL/NA，精度和后端规则明确。
5. 空查询、空腿、零保留行、解析错误、有效数据后非零 exit、大 stderr、提前关闭，不发布半页、不留 mysql、不泄漏登录参数。
6. SSE B/S 连续成交、竞价无方向、合法主动成交后 A 残量、被动 FIFO，输入字段及结果保持。
7. 全日 trade-only、开盘三表、盘前+目标段，验证投影和窗口；单只高活跃、稀疏池、不同页大小下不丢/重复行。
8. 阻塞消费者，让 producer 在建页与 worker 持有输入同时存在，验证字节预算和峰值，而非只看 maxsize。
9. 日线汇总样本条件与单位；近似分位与精确 median 的差异明确。
10. L1 退市证券、稀疏复权、ST 日期、重复 share key/无效分母，单日读取与月度缓存/manifest 语义保持。
11. 08:49:59/08:50/09:34:59/09:35 准入，长阶段提前延迟；纯计算不是由 SQL wait 自动暂停。
12. 校准、标签、正式面板各选一条消费主路径验收，单页 parser 微基准不等于全部端到端加速。

现有 test_doris_io.py 覆盖空查询、跨块 NULL side、脱敏、取消、range 无序分组；test_query_plan.py 的 range 案例主要为三表。trade-only range、全局单查询、完整分组耗时/峰值及上述 L1/SSE 迁移契约需新增或组合覆盖。本次未运行测试。

## 8. 最小迁移顺序建议

1. 先提供公共执行准入、静默窗口、读取字节预算及完整计时/峰值口径，不改变所有旧 runner。数据库并发 1 与客户端解析/计算并行分别配置。
2. 提供明确的 future-task 构造入口：显式股票池、所需 tables、投影、同日时间窗、范围页面和读取策略。验收请求表集、空腿、预算与类型契约。
3. 在 wenjie 用同一输入比较 streaming/open_csv 与 buffered/read_csv、argsort 与 groupby。只将通过结果等价和资源验收的组合写入未来任务推荐配置。
4. 后续接入单表标签与三表正式消费者时，逐项迁移 priority/order/shards、manifest/审计断言与 streaming 准入；每个消费者独立验收。
5. L1 adapter 与手写 SQL 计算任务另行迁移，保留稀疏历史、退市证券、近似分位和复杂窗口口径。不为此次提速宣称所有旧入口已符合统一政策。

## 9. 源码快照

日期 2026-10-09，本地工作目录源码；未查询 Git 状态/提交号。主任务实施后的新源码可能不同，以下 SHA-256 识别本报告分析的快照：

| 文件 | SHA-256 |
|---|---|
| snapshot/io.py | 426FBE29AFEA58863E6F6369C431232FFC03AE3BBD31840402BD5E7B0687F59C |
| snapshot/query_plan.py | 252C73263574724717CA33F14A9A19532727E0C13EB4A627A05C0ADD33270767 |
| snapshot/scheduler.py | E2D524AD18080B5E9D185FE4CA1143A0B82F87B30440948CF03D5FC2A9C29556 |
| snapshot/events.py | D2AECCF56D69CA8F7D2776843E21726206E299D127ED11C72F11A0FCF694EEA3 |
| scripts/_doris_daily_bar.py | 185D107DDC6D332C59D7CB8C24A181C7E6D61D6F113E6712CE5D3F7B62C5FE58 |
| scripts/run_l1_fetch.py | 80651FACCD071C5C097F4A84D716AF1473737010AC70645BF3BA30D17CFC70AE |
| anchors/l1_io.py | 40F1E85CE0B2D19777C570F888C8DF5047F7E6102B2312EDDDB1D85D7E87B16B |
| anchors/l1_fetch.py | 57CA93C19A336FB10AA21AD0BA8681D86D0858A7A6AFB5C71DE86F26D113091F |
| algobench/formal_panel.py | 048D94CF1E7747C9A64BD56FA8EA42FC61F04DE3B0F36ACE96D93FB7AF23614C |

交付为审计与建议。代码实施、推送、wenjie 同步、现场实测通过和历史入口覆盖率，应由主任务分别记录。
