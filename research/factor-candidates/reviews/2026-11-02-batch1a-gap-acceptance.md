# 1a开盘跳空补签记录

执行round5 PLAN E及用户已确认的Claude审核。仅重算GAP-STATE 01/02/03、MARKET-GAP 01/02，r01其他28列和原manifest保持只读。09:35:00前发生过成交（含开盘集合竞价）才使用L1 open；不连米筐，不计算1b或模型。审核及PLAN先提交81eba0ad并推送。

## 函数级复用与存储准入

已读`QueryPlan.for_research/code_range_blocks/code_range_spec`、`snapshot.io.load_table_code_range`及其`bounded_page_io`调用链和分页超预算二分测试。直接复用账户共享SQL、单日代码范围、64 MiB/100万行/120秒页预算和4线程整页解析；通过已有`external_snapshot.external_gateway(history=False)`把snapshot事件字段映射到source_event_time，不改变默认三表schema。`szse_quiet_snapshots.read_snapshots`保留整日所有股票帧，不能直接用于本批长期取数；采用相同逐页接口，读取后立即归约最后一帧，公共原始页不落盘。`audits.server_inputs.bounded_snapshot_sql`只用于一次DESCRIBE，复用共享SQL/字节边界，不把旧SSE专用总查询预算当本批全期上限。

归约输入仅code、source_event_time、total_volume、num_trades、open_price，实际字段以现场schema为准。原始投影内容用`formal_exactness.frame_exactness_identity`留非原始哈希；输出用已验收的原子Parquet完整回读和`durable_json`。日历、r01股票键及L1输入均复用已签收源，不重取。5列复用`history_z`与`industry_relative`的60/40、ddof=1、精确剔除本股中位数；不调用stock_features或其余28列计算。r02另根绑定r01 manifest、原计算代码、预注册与快照输入身份。

wangly 11:32现场无计算/传输进程，主运行副本清洁且为9d916a8f；采用任务专属detached检出，不更新主副本。系统盘6,511,052/10,000,000 KiB，另计100 MiB控制/源码并留1 GiB。原生S3摘要289,819,207,187/500,000,000,000 B，摘要有滞后，先加r01新增约0.95 GB再计本任务4 GiB峰值、其他任务100 GiB包络和故障20 GiB，保守峰值约424 GB。其他任务包络包含米筐未来16 GB传输、在途/迁移和未解释增长；它自己的D8准入不由本任务更改。运行前和阶段边界重查账户进程及本任务字节，出现并发写入时追加实际在途计量，不中断其他任务。

本机专属`D:/MG/_TaskRuntime/sirui/fc-gap-20261102/`，30 MiB预算；server临时检出/tmp/wangly-fc-gap-20261102，控制日志在账户state目录。r02长期只留5列、两市场有效性表、manifest及必要验收摘要；按月恢复中间片在最终回读后删除，原始快照页不持久保存。复查2026-11-09，普通删除前核对路径、属主、链接及运行引用。

## 当前状态

运行前验收：科学规则及复用评核明确，实际schema/试测/全期数值未验证；代码分发身份、账户共享SQL配置和正式规模在启动前绑定。先做完整交易日全窗试测及窄窗+缺帧回补的逐股等价核对，再依据实测确定全期工期与资源。首月以外的连续稳定性不提前称为通过。六族computed及GRAIN-06不入模决定独立执行；本地检测到其他会话pytest时等待，不并发启动测试。
