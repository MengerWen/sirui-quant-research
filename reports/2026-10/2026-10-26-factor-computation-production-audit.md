# 2026-10-26 正式生产审计实施记录

## 函数级复用评核

`run_open5m_t1_structural_check.SpecialGapCounter.consume_view` 已在 Z1 的 8,538 个股票日核验特殊通道正 gap 计数。正式生产沿用同一条件，在 `PairReducerSink.consume_view` 的既有批次中计数；不另设候选遍历，也不增加会阻断股内分片的 sink。`formal_parallel_structural_pairs.merge_shards` 按互不重叠的撤单锚求和。缺少所需字段的历史候选投影明确标为未完成计数，不能当作零。

`pre_factor_cluster_checks.summarize_value` 的 G3 统计已经通过方法验收：节点分母取全部正式主动成交节点；正 f26 分子取生命周期质量合格、计数基数合格、有限且大于零的原评分。正式入口复用同一聚合上下文、相邻簇缓存和严格 3.11 秒观察掩码，在可用性掩码置零前统计，保留四个可加总量。无需重建事件、候选或簇。日和月按分子、分母加总后计算比例，不平均股票比例。

审计只保存每股票日的紧凑计数及日/月汇总，随既有签收证据保留，纳入 Z4/H5 原有预算；不新增逐订单或逐边持久载荷。其用途是 Z3/Z5 回归门、沪市零 gap 门及 D9 月度门。新增统计的真实耗时与核利用率由 Z3-D/H4 完整运行记录核验，单元测试不替代真实验收。

## 验证与边界

Windows 定向回归 73 项通过、3 项 Linux 专用检查跳过，pytest 8.68 秒，完整命令 10.828 秒。覆盖计数跨批次累加、未知历史投影、股内分片计数合并、节点身份精度、原始正评分与质量掩码、月度分母加权及 10% 边界；真实引擎测试确认簇只构造一次，审计不改变评分输出。日志见 `2026-10-26-factor-computation-evidence/production-audit-unit-r02.log`。

当前交付为股票级统计能力；日/月证据持久化和派发停止门须在生产启动器接入后验收。wangly 的 Z2 r03 继续固定在 `8fef5cad`，不在运行中更新检出。

`099b03cc0a8b20a19a7b0ba6479fae3395e257d0` 已在本机 main 提交、推送并核对 GitHub。wenjie 无运行引用、清洁状态和配额检查通过后同步该版本，Linux 76 项检查全部通过，包含本地锁和 fork 分片检查。guard 退出码 0，业务 7.940 秒，CPU 6.959 秒，平均 0.867 核，峰值内存 267,898,880 字节，swap 0；测试规模小且含串行检查，不作为正式 16 核吞吐证据。同步与原始 guard 见 `production-audit-linux-launch.json`、`production-audit-linux-result.json`。本次未发 SQL，H1 仍保持来源缺口停止状态。
