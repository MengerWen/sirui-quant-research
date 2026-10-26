# 2026-10-26 正式生产审计实施记录

## 函数级复用评核

`run_open5m_t1_structural_check.SpecialGapCounter.consume_view` 已在 Z1 的 8,538 个股票日核验特殊通道正 gap 计数。正式生产沿用同一条件，在 `PairReducerSink.consume_view` 的既有批次中计数；不另设候选遍历，也不增加会阻断股内分片的 sink。`formal_parallel_structural_pairs.merge_shards` 按互不重叠的撤单锚求和。缺少所需字段的历史候选投影明确标为未完成计数，不能当作零。

`pre_factor_cluster_checks.summarize_value` 的 G3 统计已经通过方法验收：节点分母取全部正式主动成交节点；正 f26 分子取生命周期质量合格、计数基数合格、有限且大于零的原评分。正式入口复用同一聚合上下文、相邻簇缓存和严格 3.11 秒观察掩码，在可用性掩码置零前统计，保留四个可加总量。无需重建事件、候选或簇。日和月按分子、分母加总后计算比例，不平均股票比例。

审计只保存每股票日的紧凑计数及日/月汇总，随既有签收证据保留，纳入 Z4/H5 原有预算；不新增逐订单或逐边持久载荷。其用途是 Z3/Z5 回归门、沪市零 gap 门及 D9 月度门。新增统计的真实耗时与核利用率由 Z3-D/H4 完整运行记录核验，单元测试不替代真实验收。

## 范围与运行包入口的复用评核

`load_feature_manifest` 已按冻结登记重建并校验 328、344 v1 和 344 v3 的完整定义；`scoped_registry` 已负责裁剪旧来源的输出和依赖。生产取数入口与离线验收共用这两项能力，根据已验证范围选择 v5 或 v7，避免两个入口各自固定登记。历史 328 与 344 v1 的调用保留原登记。

`benchmark_corrected344_factors` 已包含 601 日工作量收据核对、P75 选择、四来源计算、合并、发布、回读和完整 guard 验收。Z3 继续使用该入口，增加范围身份核对。正常运行要求范围与运行包一致；仅 Z3-C 允许显式使用冻结的旧运行包和 v3 范围，并把该模式写入预检、运行身份、计算配置及验收。参数通过 `FormalRunSpec`、可序列化 `FormalPanelConsumer` 和 `_cached_engine` 显式传递；引擎校验旧包原字节 SHA，且只允许 2026-03-19。该例外不授权正式全期生产。资源、候选遍历和四来源调度保持现有实现；完整绑定校验在启动和工作进程缓存初始化时执行，逐股票仅检查日期。

## 验证与边界

范围绑定的 Windows 定向回归 39 项通过，pytest 22.73 秒，完整命令 24.937 秒。覆盖旧 328/v1 与当前 v3 的登记选择、篡改拒绝、Z3-C 原包身份、引擎日期限制、工作进程序列化及两种范围的独立验收。日志为 `scope-binding-unit-r05.log`。`5763a07c9bdf1cbccd0f74265dae1f27a24ff661` 已在本机 main 提交、推送并核对 GitHub；wenjie 完成运行引用、未保存文件与配额检查后同步该版本，Linux 64 项回归全部通过，包含依赖 numba 的完整引擎测试。guard 与 sentinel 退出码均为 0，业务 32.554 秒、CPU 31.506 秒、平均 0.968 核、内存峰值 333,832,192 字节、swap 0。原始证据见 `scope-binding-linux-launch.json`、`scope-binding-linux-result.json`。本次没有 SQL 或真实因子计算，真实 Z3 B/C/D 尚未运行。

Windows 定向回归 73 项通过、3 项 Linux 专用检查跳过，pytest 8.68 秒，完整命令 10.828 秒。覆盖计数跨批次累加、未知历史投影、股内分片计数合并、节点身份精度、原始正评分与质量掩码、月度分母加权及 10% 边界；真实引擎测试确认簇只构造一次，审计不改变评分输出。日志见 `2026-10-26-factor-computation-evidence/production-audit-unit-r02.log`。

当前交付为股票级统计能力；日/月证据持久化和派发停止门须在生产启动器接入后验收。wangly 的 Z2 r03 继续固定在 `8fef5cad`，不在运行中更新检出。

`099b03cc0a8b20a19a7b0ba6479fae3395e257d0` 已在本机 main 提交、推送并核对 GitHub。wenjie 无运行引用、清洁状态和配额检查通过后同步该版本，Linux 76 项检查全部通过，包含本地锁和 fork 分片检查。guard 退出码 0，业务 7.940 秒，CPU 6.959 秒，平均 0.867 核，峰值内存 267,898,880 字节，swap 0；测试规模小且含串行检查，不作为正式 16 核吞吐证据。同步与原始 guard 见 `production-audit-linux-launch.json`、`production-audit-linux-result.json`。本次未发 SQL，H1 仍保持来源缺口停止状态。
