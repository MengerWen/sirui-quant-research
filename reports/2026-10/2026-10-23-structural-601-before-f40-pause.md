# 601 日结构计算完成与 F40 前暂停交接

2026-10-23 23:42:48（北京时间），2024-01-02 至 2026-06-30 的 601 个日期已全部签收，六组结构核心参数已冻结并通过验收。业务、guard 均退出 0，scope 为 inactive/not-found，无存活计算进程、交易窗口定时器或 OOM。F40 的 episode、anchor、cost、match_1、matching gates 和 lambda40 定参均等待效率优化后的启动指令；没有发布完整八组运行参数。只在本会话检查进度，定时监控已撤销。

本次复用 592 日，补算最后 9 日；原始 501 日及续跑来源 592 日的包、收据、输入收据哈希和载荷大小逐项保持一致。[日级交付核对](2026-10-23-structural-best-continuation-evidence/daily-601-signoff-audit.json)绑定最终清单与日期序列。全期 1,719,612 个股日中，有证据 1,714,612 个、无证据 4,999 个、已登记数据源缺口 1 个（2026-06-30 / 302132）；另保留 1 个既定截断块及 3400 未公开量。没有放宽回放、权重、覆盖或来源合同。

实际业务版本为 wangly main 的 `982ff67a58a3a6b3de692b0e92cc1128f6168248`，采用选定数值实现 `5902a0a120c5ee12353b82163d603b0731d331b5`。科学代码 SHA 为 `75cd6700734b3fbe884d67ca2b57694b4702bda694cd24a5ca7697b6654cd8b5`。该版本已在 GitHub 发布并于运行前同步；业务完成后保留这个可复现的运行检出。交付资料在本地 main 单独提交推送。既有兼容声明及全部证明文件的绑定哈希已核对。

正式结果位于 `sirui-server-wangly:/home/wangly/hdd-store/outputs/sirui/corrected-replay-344-recalibration-20261020/structural-601-v7-r01`：

- `FROZEN_STRUCTURAL_CORE_BUNDLE.json`：f16_priority_scales、f31_bottleneck_threshold、f85_depth_scale、lambda42、lambda_RV、p03_depletion_scale；文件 SHA 为 `86af476daffd7609c89c98b6a8285b2bf012c3bff1b041dfc98ff02867f63a19`。
- `STRUCTURAL_COLLECTION_COMPLETE.json`：601 日覆盖、全部日包、支持非空、精确右连续加权归约、参数组和来源合同验收通过。
- `PAUSED_BEFORE_F40.json`：明确暂停边界、未启动 F40、待处理参数组和后续启动要求；SHA 为 `eb39a98996ae7c77547d7f744a487850f37c897e8c3137ed9464e991aaee6f97`。
- `daily_supports/manifest.json`：最终清单 SHA 为 `4e634642446e0c8dc4c7ac26965ee0098802e92a8faa1df84b075dfcb9f06327`。

[最终验收与资源凭证](2026-10-23-structural-best-continuation-evidence/core-601-final-audit.json)保留 guard、完成标记、包和结果哈希。最后 9 日的计算及发布合计 895.138 秒，中位数 94.222 秒，最大 169.603 秒；处理 269,100,259 条事件，包含发布的吞吐约 300,624 条/秒。r06 完整命令耗时 2898.779 秒，包含来源准入、9 日计算、收尾和核心冻结；核心归约窗口约 1654.244 秒。scope 全过程平均使用 3.361 核、峰值内存 28,032,008,192 字节，16 核 / 100G 上限内无 OOM。日级计算使用 16 个 worker，核心全期加权归约存在明显串行耗时，不能将全过程称为满 16 核利用。

正式保留日包 16,859,571,898 字节、F40 紧凑事实 111,340,496,454 字节，共 128,200,068,352 字节；相对原 501 日新增 29,554,443,135 字节，低于原 52,760,881,920 字节包络。r06 工作暂存为空且无孤儿。未签收的 r05 单日材料保留于 `failed_day_attempts/r05-2026-06-17`，其中事实正文 262,679,237 字节、完整 SHA 为 `3fe9fd256ec5f79235778e6e675fc5a6f386c54774d1cc0037776290ce2cff5b`；对应运行诊断和暂存留作审计，保留用途不扩大到正式复用。

入口完成摘要与终态进度将复用显示重置为空/0；实际 592 日复用数量以来源清单逐项哈希对照为准。核心 bundle 的 complete 状态仅表示上述六组，不代表 F40 或完整运行参数已完成。F40 优化应继续使用现有唯一日包和紧凑事实，在正式定参启动前另行核算阶段工作集及全期存储峰值。
