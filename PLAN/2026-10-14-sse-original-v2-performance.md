# 沪市原始委托 v2 的复用与性能实施计划

**目标：** 保持订单、规则、模型参数、固定种子抽样及评价语义，复用已有输入、拟合和逐页结果，提高 16 核环境中的实际吞吐并控制整个账户的内存占用。

**实现：** 扩展现有统计模型与评分入口，使用标准线程池并复用 cgroup 资源观察和准入。估计按有界批次执行，评分逐页调用既有函数、合并精确分母与直方图，AUC 保留必要数值后全局计算；已保存订单页通过输入身份、模型身份与文件哈希验收后接续。

**技术：** NumPy、pandas、SciPy、Arrow、ThreadPoolExecutor、threadpoolctl、现有 run_guarded.py 和 StageAdmission。

## 复用评核

### 前向阶段的完整吞吐验收

前向阶段在 15 个工作进程下实测平均仅约 2.8 核，账户 CPU 限流可以忽略。2026-01-05 的 2,294 个完整股票结果及 2026-04-01 的 1,534 个结果已逐文件记录 SHA-256 后暂停。优化必须保留这些文件，按兼容身份复用。

|入口|契约及成本|处理|
|---|---|---|
|formal_raw_bank_diagnostics._stock_audit_tables|Arrow 股票连续行段；同股多段按源顺序合并，已有完整订单审计测试|抽取为 arrow_stocks 的公共切片入口，复用行段索引|
|formal_exactness.canonical_table_frame|标量保持 pandas 契约、int64 list 保持 Arrow；精确性测试覆盖|直接复用；估计列在工作进程内转换，IPC 只传路径及行段|
|snapshot.scheduler.DailyScheduler|真实查询计划、消费者、字节预算及就绪回收；当前入口会生成 pandas RawDaySlice|复用预算和就绪回收方式；本任务的已保存 Arrow 页使用独立有界描述符队列，避免新增取数或重建查询计划|
|sse_original_v2_forward.forward_stock、forward_scenarios、SSEOrderBook|已有整数统计、20 抽样及未识别类型边界；股票内因果序列|函数主体保持一致；身份同时绑定这些函数和事件规范化/盘口依赖|
|sse_original_v2_replay.stage_inputs、models.estimate_page_path|源哈希、完整本地副本与持久页回退|复用后只解码每个输入页一次，生成共享只读 Arrow 缓存|
|sse_order_validation.match_order、Match|七种类型的撮合、保护限价、成交/挂余/撤余与逐档消耗；既有规则及撮合测试|保留完整参考实现及 Match 契约。为同一盘口的多次抽样增加精确前缀量和价格索引，原函数每次抽样均扫描/复制所有档位，无法共享已验证状态；随机盘口、5 档边界、空盘和超过 int64 的累计量差分验收|

在独立临时目录以真实已完成股票比较固定参考版本与新版本，覆盖 1/4/8/16 进程，计入哈希、读页、索引、IPC、计算、汇总、压缩、发布回读及收尾；所有整数统计、分母、未知状态和异常位置精确相同。CPU 用 scope 累计 CPU 秒除有效墙钟测量，不能用工作进程个数替代。闭合股票在读入原始表之前跳过；完整日期保留原汇总和明细哈希。不得新增 SQL 或重新拟合。

|现有入口|覆盖能力与证据|本次处理|
|---|---|---|
|snapshot.query_plan.QueryPlan.for_research|有界单日范围页、账户查询锁、预算|复用已保存输入，本次性能验收不增加 SQL|
|scripts/sse_original_v2_pages.py::stock_group|已验证的本地 Parquet 条件读取|回放及前向验证优先使用该入口|
|algobench.sse_censored_tick_model.TickHazard|删失概率、分位数、梯度与合成反证测试|复用数学公式，缓存批次概率状态并并行归约|
|algobench.sse_hidden_remainder_model.HiddenRemainder|稀有深度与可见超额分布，沪深参数隔离|复用分组和模型，批量查找订单位置与经验分布|
|algobench.sse_original_v2.OriginalV2|稳定身份随机数、证明值、可行集、20 组样本|保持版本与参数身份，按批次并行并向量化类型集合|
|algobench.sse_order_validation.score_estimates / auc|真值评分、Brier 集合界、精确 rankdata AUC 与校准|逐页复用评分；新增薄汇总器，仅保存全局 AUC 所需数值，避免平均页 AUC|
|algobench.runtime_resources.resource_snapshot / StageAdmission|祖先 cgroup、CPU 和内存准入|直接复用，核需求与整个账户的内存余量同时验收|
|scripts/sse_original_v2_inputs.py::save_payload|30 GB 任务预算、注册哈希、持久化回读|父进程串行发布，复用注册的已关闭文件|
|scripts/sse_original_v2_replay.py::_work|逐股来源身份和结果哈希恢复|保留已完成回放，优化验收只取代表性缓存|
|scripts/sse_original_v2_forward.py / snapshot_audit|逐股独立核对与进程池|保留既有核对结果，评核读取和并发成本|

## 实测基线与进度保护

- 原估计 scope 约 76 GiB；祖先账户约 122 GiB，内存 PSI 的 10 秒窗口约 75%，发生内存回收停顿。scope 本次观测的 OOM 计数为 0，祖先累计 OOM 计数不归因于本任务。
- 8 个深市日期已经完成；2026-01-05 的 27 个订单页已经生成。保存进度清单后停止本任务的旧聚合进程，保留全部文件、拟合参数及运行证据。
- 同机本地合成基线：20,000 行、20 组分位数、13 个 hazard 区间约 1.257 秒。最终加速结论使用 wenjie 的真实缓存页配对测量。

## 实施与验收

1. 扩展原模型的批次状态与有界并行，覆盖区间端点、极低 hazard、尾部参考、分区及线程数变化；证明整数抽样结果与参考版本一致。
2. 向量化原类型评分和隐藏撤余查找，使用参考版本的真实数据输出做逐字段差分；浮点概率和评分采用明确误差界，离散值及计数精确一致。
3. 为估计阶段加入已完成日期跳过、逐页身份验收和接续；评分采用列投影及逐页精确归约，保留必要的全局 AUC 样本和隐藏数量检验行。保存每阶段耗时与资源证据。
4. 本地按明确测试文件回归。每个完整修改分别提交、推送，核对远端后再在 wenjie 部署；检查现有检出的运行引用，保留其他任务的版本。
5. 使用既有公司数据和拟合参数，比较参考版本与 1、4、8、16 核配置的完整页处理，记录输入 SHA、执行 SHA、结果一致性、有效 CPU、吞吐和峰值。测量不重做完整拟合。
6. 核验并复用 8 个完成日和 27 个部分日页，接续剩余任务。完整阶段结束后检查输出合同、结果页身份、资源和查询/存储预算，记录复用数量与新计算数量。

## 交付范围

保持沪深 11 日、3 个留出日和 13 日快照的授权范围；只访问 wenjie。保留 v1 默认入口、深市正式结果、规则和已拟合参数；601 日只保留成本外推。性能证据分别标记内核、完整页和业务阶段，最终报告记录本地提交、GitHub、服务器版本与实际运行四项状态。
