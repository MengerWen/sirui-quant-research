# 沪市 v5 适配器实施计划

目标：原生沪市 v2 回放直接提供公开事实、因子输入及 Q_equity 时钟，以深市公开路径回环和真实沪市单日非生产冒烟验收。

范围：仅 wenjie，2026-06-30。深市排除已登记缺口 302132。遵守交易冻结、16 核、100G、swap 0。所有实际运行均使用 run_guarded.py。用户已固定实现方案，直接在共享 main 实施；无需另开设计选择或 worktree。无定参、因子生产、IC、收益研究或前态 Numba 移植。

## 函数级复用与验证依据

|入口|决定与合同|已有证据及限制|
|---|---|---|
|snapshot.replay.options.ReplayOptions.resolve|扩展沪市默认至 v2；深市仍 v6|原生默认与截止闭合测试；历史显式 v1 保留|
|sse_reconstruction.reconstruct_sse_orders|复用原生剩余簿、LogicalOrder 与 checkpoints；增加闭合诊断|r2/r3 W5 逐单认证；生产提速 9,163 股票日逐位不变|
|sse_visible_v3.public_order_facts|以其 12 列 schema 和开盘后执行口径新增沪市投影|v5 公共定义、r2 W5；不读取隐藏委托属性|
|event_prestate.build_event_prestate|直接复用已认证沪市前后态；适配器只补逻辑入场动作|r3 及提速轮认证；保留 Python 顺序盘口|
|formal_lifecycle 的公共整数账本|复用生命周期归约，不进行深市语义盘口回放|公共字段、数量守恒与子事件合同|
|sse_visible_input.substitute_public_input|原样复用 v5 替换层|纯成交 pX、L、Qv、t0；引擎不改|
|snapshot.io / bounded_page_io|扩展快照阶段码投影取数|账户锁、单日区间、分页预算、4 线程解析；r3 Q1 为独立对照|
|sse_channel_sequence.build_channel_index|复用 Q_equity 和身份校验|全通道三表重建；κ 仅描述|
|run_sse_visible_v3_acceptance / run_sse_visible_substitution|复用哈希缓存、冻结参数、分层抽样、引擎调用与深市参考|不新取历史数据；公开输入需独立逐表比较|
|verify_sse_production_efficiency.frame_digest|复用类型、缺失、列序、attrs 与后态指纹|全量股票日比较只保留哈希、计数及最多 30 个异常样本|
|ProcessPoolExecutor / formal_worker_memory|沿用 r3 16 进程、线程 1、重股优先和任务后内存归还|不做 4/8/16 矩阵；实际 scope 核数、吞吐和墙钟验收|

## 顺序与提交边界

1. A0（30 分钟）：当前 main 的三个测试文件完整复测；按提交核对失败入口；同环境只切换 Numba 可用标记以复现八个症状。修正测试的运行前提，保留全部科学断言。
2. A1：默认解析 v2，所有调用方传递选择，历史认证显式 v1，新增截止诊断；运行受影响测试后独立提交。
3. A2：从 v2 LogicalOrder 构造公开事实；对齐开盘前、纯成交、残余及截止边界，独立提交。
4. A3：补逻辑入场事件和动作前态，复用公共生命周期与替换层；formal 只修改沪市分支，独立提交。
5. A4：阶段码取数与回放前排除、缺失时事件兜底；06-30 与 r3 Q1 逐行比较，独立提交。
6. A5：从逐片 SHA 验证的三表构建 06-30 Q_equity；更新时钟文档，独立提交。
7. 验收工具独立提交；A6 全市场两层输入比较、30 股两版本引擎（45 分钟）；A7 全沪市 px、30 股 act 非生产冒烟（60 分钟）；A8 五股 344 列深市逐位回归（15 分钟）。缺输入时记录阻塞并继续其他项。仅缓存分片哈希失败整轮停止。
8. 报告记录各项 SHA、数据覆盖、差异归因、缺失率与分布、分阶段时间、实际存储及删除凭证。报告预算 30 分钟，开发约 3 小时，服务器计算累计不超过 2 小时。

## 存储准入

唯一任务目录 `/home/wenjie/hdd-store/outputs/sirui/sse-adapter-20261023`：保留运行身份、哈希、计数、差异摘要、有界异常、计时、冒烟分布及缺失率，预计最终不超过 64 MiB、发布峰值 128 MiB。完整因子向量只在内存或本任务热暂存中保留，完成汇总和回读验收后删除。阶段码与通道索引有正式适配器读取方，作为明确输入单独登记，不重复保存认证三表。

热根 `/tmp/wenjie-sse-adapter-20261023`，tmpfs，预计额外峰值 4 GiB，包含在 100G scope 内；使用已有有界分片和哈希验证，逐阶段清理。个人 ext4 开始占用 6,655,732 / 10,000,000 KiB，余量约 3.19 GiB，不在 ext4 展开数据。wenjie 初检无其他业务进程；wangly 不访问。S3FS 合成 df 不作为可靠配额；运行前用指定任务前缀的小文件写入、完整回读、删除核验当前路径，实际字节逐阶段登记。最终复查日 2026-11-23。原始缓存、认证 q1、参考向量与其他任务材料均有独立消费者，保留。

## A0 初始证据

`bf545f95e57f21c188cedc38ef0916ac4b2247b0` 在 wenjie 三文件 63 passed（26.53 秒）。仅将 NUMBA_EVENT_PRESTATE_AVAILABLE 设为 False，列出的八项全部按原症状失败（0.41 秒）。不是 10-19 默认切换引起：None 返回自 f3efdfe8（09-05），DM 对 None 报错自 eb7cf980（09-08）；六个跨市场对照用例自 100337b1，检查点用例分别自 f3efdfe8、68b3ddbf。八项缺少可选 Numba 的前提标记；采用明确条件 skip，服务器环境继续完整执行，不改变生产逻辑或测试科学口径。
