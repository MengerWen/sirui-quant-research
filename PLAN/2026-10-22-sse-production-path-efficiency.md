# 沪市生产路径提速实施计划

**目标：** 四天全部沪市 A 股股票日的前态、v1/v2 订单事实、深度检查点逐位不变；只在 wenjie 运行，不查 Doris、不计算因子。

**实现：** 保持公开接口、默认版本、科学定义与严格错误。SSE 子类维护有序活跃价位；重建复用相邻事件报价；列式准备连续竞价时钟及时间对象。第 4 项按实测第二次回放 CPU 占比 15% 判定，开发上限 60 分钟。

**复用评核（编码前）：**

|入口|调用、合同与证据|决定|
|---|---|---|
|snapshot.orderbook.OrderBook._add_level / _reduce_order|SSE 增单、被动成交和撤单均通过 _add_level；基类 depth 重复排序，r3 最重股 sorted 13.67 秒|仅扩展 SSEOrderBook；bisect 维护价位，不反向依赖 algobench|
|snapshot.sse_orderbook.SSEOrderBook.apply_source_event|前态、重建、检查点共用严格状态机；test_sse_replay.py、test_sse_cutoff_closure.py 覆盖原生余量、FIFO、v1/v2|保留状态机，复用连续时钟列并保留行对象兼容入口|
|algobench.sse_reconstruction.reconstruct_sse_orders|formal_lifecycle 调用；LogicalOrder、checkpoints、diagnostics 均为验收对象；现有 quote 每事件读四次 depth|相邻前后态共享不可变报价；callback 可修改书簿时保留重新取价|
|algobench.event_prestate._DepthIndex / build_event_prestate / build_depth_checkpoints|有序价位及累计量索引，前态还有 FIFO、近期成交、eligibility；r3 前态 CPU 55.03 微秒/事件|借鉴索引思想，继续复用公开入口；只修改沪市循环准备|
|scripts.measure_sse_production_r3.source / measured_phase / scope_sample|16 fork 进程、r2 单股耗时降序、线程 1；墙钟包括调度及输入窗口准备|直接复用测速，不优化 canonical_tables|
|scripts.certify_sse_native_replay_r2.stage_day / remove_day；scan_sse_matching_timestamps_r3.canonical_tables|读取前校验每片 SHA；核对属主、链接、引用后逐日清理并写收据|直接复用；新工具仅补完整输出规范哈希和异常位置，既有认证投影不覆盖全部字段|

**步骤和决定：** V0 在未改生产源码的 main 保存 SHA 和四天规范哈希（计算 ≤15 分钟），确定参考；第 1/2/3 项各随测试独立提交推送，最重股局部计时估算各项贡献；Windows 用 run_windows_pytest.py 执行指定沪深回归，决定服务器准入；V2 四天全量精确比较（≤15 分钟），不等先定位，30 分钟不能恢复即回退本项；V3 只跑两天正式 16 进程口径及一次 600584 profile（≤15 分钟），决定净收益及第 4 项。共享回放若执行也单独提交和验收。总服务器计算 ≤45 分钟，开发约 1.5 小时，报告 ≤20 分钟。

**分发与协调：** main 工作目录，不建分支；改 event_prestate 前 fetch/ff，提交前再 fetch。每次服务器同步先检查进程 cwd、maps、fd、工作区和 commit，不在运行中更新源码。只提交本任务路径。主会话配置和运行记录核对为 gpt-6.1-sol / xhigh，不派生代理、不调用翻译模型。

**存储：** 复用 r2/r3 已核验缓存，唯一来源不改。任务 S3 前缀 `/home/wenjie/hdd-store/outputs/sirui/sse-production-efficiency-20261022`，热暂存 `/tmp/wenjie-sse-production-efficiency-20261022`。只保留压缩哈希、计时、profile、测试与清理收据，目标 ≤5 MiB；逐日输入 ≤4 GiB、事件及 16 worker 沿用 r3 峰值 33.02 GiB 估计，guard 16 核/100G/swap0，线程 1，交易冻结默认启用。热输入最后消费者签收、持久证据回读成功后删除。原始输入恢复来源仍有效；不保存完整派生结果。当前 ext4 配额余量约 3.2 GiB，/tmp 为 tmpfs，已有其他任务材料原样保留；本次持久新增数 MB，不扩展长期计算和存储。

**验收记录：** 执行跨 10-22/10-23。三项实现各自提交、推送；四日 9,163 股票日比较不等为 0，两个严格报错股票日保持一致。第 4 项使用未插桩重建 CPU 减去完整报价耗时下界，非报价保守上界 14.32%，低于 15%，不实施。检查点以 top_n=10 比较固定首两档；默认 top_n=2 的等价性由未改动的前缀选择逻辑和补充单元测试核对。V0 计算 16.63 分钟，超单项预算 1.63 分钟；所有 guard 墙钟 54.93 分钟，超总预算 9.93 分钟，原始失败及续跑记录如实保留。完整基准哈希只保存在 S3；本地交付控制证据，转运文件用后删除。实际峰值 37.24 GiB，S3 保留 4.66 MiB，热根目录已清理。完整结果、预算差异和分发状态见 [效率报告](../reports/2026-10/2026-10-23-sse-production-path-efficiency.md)。
