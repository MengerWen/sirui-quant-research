# 六核计算恢复与准备阶段提速实施计划

> **执行者：** 在本会话按 executing-plans 顺序实施，模型 gpt-6.1-sol / xhigh，不创建定时监控或子代理。

**Goal:** 修复只读容量检查的暂时故障处理，保留 22 个 v6 已签收日；以真实单日业务耗时为标准，复用既有高效实现降低六核准备开销，并在本会话持续监控续跑。

**Architecture:** 公共回放 v6 与既有六核估计器不改变科学含义。扩展当前 benchmark 的准备阶段剖析，复用现有编译回放、范围页、共享候选分片、精确归约、scheduler、对象发布及 guard。旧 4c95ae1 普通/压力日 25.504/55.895 秒是比较基线，不能绕过新合同恢复旧语义。

**Tech Stack:** Python、pandas、Numba、cProfile、pytest、DailyScheduler、ObjectPublication、guard。

函数级复用决定：`Campaign.check_storage` 继续调用 `Objects.page/account`，对可恢复只读传输/服务错误至多三次；权限、内容、预算和科学异常直接失败。其他数据库 SQL 不加重试。`Campaign.collect` 保留业务异常原文，guard 原因单列。`profile_open5m_calibration_stock` 面向结构/F40、依赖冻结参数并生成结构材料，不能用于六核准备；因此扩展已有 `benchmark_open5m_kernel_shards.prepare_context/run` 输出函数累计时间，沿用现有输入身份和原生取数，仅记录函数名及计数，不保存输入。旧/新 `CalibrationStockDayConsumer` 共用候选和层次归约，重点核对新增 ReplayPlan/visible 准备；回放热循环优先复用公共数组或编译能力，先剖析后修改，不平行创建状态机。

步骤：
1. 故障复现：对容量请求暂时超时、权限错误、重试耗尽和收尾错误保留补测试；看见失败后小范围修复，验证、独立提交推送。
2. 扩展既有 benchmark 的仅准备剖析模式，记录性能验收不适用；提交推送后，确认服务器无运行依赖再从 GitHub 同步。使用原压力股及有签收的普通股，只取有界三表输入，输出累计函数时间和实际资源。
3. 根据热点复用既有代码，添加契约差异测试；整数、订单身份、分类、前后态及六核充分统计与参考精确一致。以普通/压力完整日和适用的 4/8/16 并行配置验收，记录端到端、核数、内存及吞吐。
4. 依据科学源码身份与数值等价验收决定复用或重算，保留已签收材料；正式续跑后保持当前会话活跃，检查日级签收、退出和新异常，修复后再续跑，不创建自动化或定时唤醒。

空间沿用原 v6 任务总预算：持久 16 GiB、热 8 GiB、系统盘 50 MiB，预留 64 GiB。剖析与对照新增持久不超过 64 MiB、热临时不超过 512 MiB，计入上述预算；原始行只在公司服务器内存。诊断消费者为本次热点定位和等价验收，阶段后保留必要汇总与身份，2026-10-28复查。正式运行上限 100 GiB/16 核，交易窗口保护不变。

进一步复用：`ReplayPlan.from_events/from_tables` 与 `szse_visible_tables` 共享同源规范事件，避免将事件拆回三表后两次重新构造。`cancel_phase_prescreen_market.attach_numeric_events` 已有经过值域检查的只读紧凑数组能力，将其移至公共 `event_windows` 并保留原导入接口，六核直接复用，避免重复字符串解释；盘前和排他截止仍由原 canonicalize/window 合同检查，同日期核验采用原生时间比较。分类器、盘口状态机与估计器不新增分支。

纯计算调度复用 `SchedulerSettings.streaming_dispatch_after_extraction` 与 `streaming_compute_workers_after_extraction`：混合阶段保持最多12计算进程、parser4，完整频道证据取数结束后使用16进程，队列32且所有排队任务仍计入32 GiB工作估计预算。既有16名CPU槽控制股票内分片与其他股票的合并CPU需求。容量边界和科学异常停止规则不放宽。

单日取数后16核模式可以对照64 GiB工作估计，其他模式仍至多32 GiB；排队和运行中的股票共同计入预算，单日原始输入、解释器与IPC另留余量，总scope100 GiB硬限制不变。对照实测无超额且充分统计、候选指纹相同后才选择长跑配置。
