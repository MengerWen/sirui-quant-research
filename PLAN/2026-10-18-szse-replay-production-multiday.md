# 深市回放生产化与三日复核实施计划

**目标：**将已确认的 A+C 回放和独立 B 时间合同接入生产数值内核，复核 2024-07-08、2025-06-30、2026-06-30 全部深市股票。默认行为与冻结面板保持现状，不训练、不做全历史重算。

**实现范围：**版本选择由不可变参数传入 `build_event_prestate`、加速入口、`FormalFactorEngine`、深度匹配和撤单相位入口。审计簿继续作为独立参照。B 的持有、网格和 250ms 终点使用同次回放的后态，事件评分仍使用前态。同频道后续原生消息提供截止块闭合证明；缺证据则保留未发布状态。

## 开发前函数级复用评核

|入口|已核对的合同、调用与证据|决定|
|---|---|---|
|`algobench.szse_replay.ReplayPlan.from_tables`、`SZSEReplayBook`|初始量、自动撤余、M 实际成交价、FIFO 与数量账本；`scripts/tests/test_szse_replay_book.py`；10-17 两份全市场报告|复用分类及审计簿，扩展可核查的频道闭合证明；生产调用不进入 `replay_context`|
|`algobench.event_prestate.build_event_prestate`|证据行前态、context 初始化、FIFO、投影、`_capture_post`；原加速与审计全量前态 34,546,789 行逐位通过|扩展显式参数；保留默认路径；复用审计后态字段合同|
|`algobench.event_prestate_accel._compiled_replay_impl`、`_prepare_inputs`、`_materialize`|数值订单槽、Fenwick 深度、FIFO、后态深度检查点、融合生命周期；现有前态及深度测试|在同一内核加入延后发布和 M 余量价格、后态输出，避免新增另一套生产簿|
|`FormalFactorEngine`、`build_shared_artifacts`、`build_formal_event_replay`|配置身份、懒构建、共享前态与生命周期、fused 入口|贯穿显式参数及结果元数据；复用现有评分和归约|
|`build_window_states_v2`、`grid_from_causal_quote_rows`、`_cancel_price_association`|审计已有 `_temporal_quote_rows`、`_endpoint_quote_rows`；B 保持 z10、首撤起点、250ms 边界及公式；`test_szse_replay_factor_contract.py`|复用状态注入位置，按结果上的显式合同读取后态|
|`project_depth_match_events`、`compute_cancel_phase_directions_stock_day`|深度匹配复用数值回放及完整后态检查点；48 列相位只依赖生命周期|深度使用相同版本；相位保留同次计算并登记版本|
|`initial_block_audit`、`audit_szse_replay_validation.audit_stock`|首笔紧邻、原生序号连续、严格成交、闭合后交叉及数量守恒；10-17 全量检查约 15 核|扩展日期和预建计划的参数，复用核验逻辑|
|`diagnose_szse_snapshots.align_positions`、`fit_snapshot_offset`、`audit_stock`|成交三元组区间、静默窗、偶数网格训练/奇数留出；10-17 记录|参数化日期及闭合计划，复用统计，不为核验重复读取大表|
|`column_inventory`、`compare_column`、`comparison_rows`|冻结 328 + 附加 20，平均秩、有限交集、缺失变化、三档；容差 rtol=1e-10、atol=1e-12|直接复用列合同和统计；新增跨日分档差异汇总|
|`QueryPlan.for_research`、`snapshot.io`、`load_raw`|单日范围页、账户 SQL 锁、预算及已有缓存 SHA|2026-06-30 三表仅读既有认证缓存；前两日三表内存逐页消费；三日仅允许 snapshot 新查询；不新写原始三表缓存|
|`run_guarded.py`、`run_windows_pytest.py`、`save_receipt`|16 核/100G、独立本地测试进程、压缩收据及持久回读|直接复用资源和发布入口|

## 实施与验收顺序

1. 实现不可变版本参数、同频道闭合证明及生产前态/后态。合成例覆盖 L 多档撮合、M 留簿影响后续 U、未知引用、截止证明和无证明、投影、默认分支。
2. 贯穿引擎与各消费入口，验证 B 的状态持有、网格和首撤终点。运行相关 Windows 测试后，按本项文件提交并推送 main；核对 GitHub SHA，wenjie 检查运行引用后快进同步。
3. 在 wenjie 先运行原生测试和 30 股 4/8/16 进程计时，记录 CPU、墙钟、吞吐、实际核数、内存和输出字节，外推单日及全期成本。全期仅作估计。
4. 2026-06-30 全部股票对照审计前态、后态及 348 列。状态逐位精确，因子沿既有浮点容差。差异修复后续跑；确实无法定位时不进入三日复核。
5. 三日分别计算五版本，原回放对照可用的冻结 328 列。未定位的冻结差异仅使该日影响比较作废，其他日期继续；面板缺日明确跳过基线项。复用计算中产出的状态和结果做规则、快照及影响归约。
6. 报告各板块成交区间可匹配率、偏移留出及代码批次关系、闭合率和未闭合量、逐列六组对比与跨日分档差异、成本及分批建议。
7. 检查派生产物与到期暂存，保存回读及清理凭证；报告逐项提交推送并同步 wenjie。wangly 不访问、不修改。

## 资源、来源与生命周期

- 模型：本会话实际 `turn_context` 已核对为 `gpt-6.1-sol / xhigh`；不启用子代理、训练或额外模型请求。应用未暴露控制的内部辅助调用不纳入强制设置证明。
- 本地：主目录 main；既有其他任务修改保留。服务器现场 main 为 `6c8bdd9f796538ec8aaacff4159b1c50df95b0c9`，工作区清洁，未见研究计算；每次同步前重新检查运行引用。
- 2026-06-30 原始唯一来源为 `/home/wenjie/hdd-store/outputs/sirui/sse-reconstructed-seq-20261010/szse-input/*-complete.json` 及其已认证页，读取时核对 SHA。不复制或清理共享缓存。
- 系统盘现场已用 7,775,748/10,000,000 KiB，余约 2.12 GiB。除必要源码和 Git 对象外不在其写入。热暂存使用经核查的 `/tmp/wenjie-szse-production-20261018`，tmpfs 可用 375,235,960,832 字节；实际驻留、原生编译缓存和 worker 合计受 100G guard 限制。启动前重查路径、属主及并行任务。
- CPU 重阶段按 16 个单线程 worker；解析阶段使用公共网关 4 线程，混合阶段最多 12 个计算进程。共享输入优先 fork，只持有公共读取允许的有界页；新日期不持久化逐笔原始行。
- 规范输出前缀 `/home/wenjie/hdd-store/outputs/sirui/szse-replay-production-multiday-20261018`；只保存股票日五版本数值、来源、汇总、异常和资源收据。初始预算最终 128 MiB、压缩/签收峰值 256 MiB，本地证据 64 MiB；30 股实测后修订。S3 实时硬余量未取得，不用合成 df 推断容量，不启动长期写入。
- 快照暂存仅服务本次规则/偏移核验，逐日签收后到期；前态、后态与逐事件表只驻留内存。股票日数值和必要异常保留至 2026-10-25 复查。自有热暂存在正式结果持久回读后清理，保留来源 SHA、结果和失去原字节恢复能力的说明。
- 报告为 `reports/2026-10/2026-10-18-szse-replay-production-multiday.md`，同名 `-evidence/` 仅接收允许导出的派生材料，记录业务 SHA、测试、推送、服务器同步与实际运行的分别状态。

## 重股票尾部的公共计算复用

30 股试跑中，29 股完成后仍有一只重股票计算。复用 `formal_pair_batch_execution.PairBatchExecution`、`pair_batch_execution` 和其非阻塞共享锁；已核对该模块、配对归约调用及既有逐值一致性测试。只在共享未完成股票计数恰好为 1 时启用三个配对 worker，其余股票一律保持单线程；此时至少 15 个股票计算槽已空闲，不与 16 个在途股票叠加。逐组合保存实际配对 worker 设置，完整任务同时报告这段尾部对利用率的影响。

F40 多版本计算复用 `formal_f40_cache._frame_hash`、既有完整缓存身份和审计 `matching_reuse` 的 64 MiB 逐股驻留合同。已核对 `match_f40_sources`、`cached_f40_matching`、候选统计补齐调用，以及 `test_szse_factor_reuse.py` 的独立返回所有权和依赖失效测试。复用点放在完整匹配和候选统计补齐之后，由 `F40Execution.matching_memo` 显式传入；默认调用仍沿原入口，评分和匹配算法不变。键包含股票日、精确行序及 dtype、全部结构参数和 tick 单位，命中返回独立副本，未签收或超预算结果不保留，不持久化匹配边。

资源证据读取复用 `build_open5m_real_data_calibration_result.resolve_guard_report`。已核对 `run_guarded._publish_manifest` 的文本指针格式及该解析器对直接 JSON 的支持；导出同时绑定指针和真实 guard manifest 的 SHA，保留实际 CPU、内存和业务命令耗时。

新查询的三表来源身份复用 `formal_exactness.frame_exactness_identity`，在已驻留内存的三表上记录字段、dtype、行序、缺失与内容身份。该公共函数已用于本任务状态和快照身份；不增加查询或原始文件，身份计算计入取数准备耗时。

已签收日期的续跑复用 `read_receipt`、`sha`、`summarize_szse_replay_factors.load_records` 的清单、分片校验和股票唯一性检查。入口先核对科学代码、参数、列清单和五版本开关，再校验因子、比较及诊断来源和基线状态；完整日期直接返回签收结果，不依赖原始行或测试/编译暂存，不触发查询和重算。暂存清理后以三个日期的实际续跑验证这一入口。

证据 CSV 复用 `export_szse_snapshot_diagnosis.csv` 的确定性 gzip（mtime=0）合同，补充可选 `float_format`，保留统计量 17 位输出和已有调用的默认格式。重复导出相同统计时，压缩字节及内容身份可保持稳定。
