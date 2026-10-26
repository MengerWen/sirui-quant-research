# 2026-10-26 正式生产审计实施记录

## 函数级复用评核

`run_open5m_t1_structural_check.SpecialGapCounter.consume_view` 已在 Z1 的 8,538 个股票日核验特殊通道正 gap 计数。正式生产沿用同一条件，在 `PairReducerSink.consume_view` 的既有批次中计数；不另设候选遍历，也不增加会阻断股内分片的 sink。`formal_parallel_structural_pairs.merge_shards` 按互不重叠的撤单锚求和。缺少所需字段的历史候选投影明确标为未完成计数，不能当作零。

`pre_factor_cluster_checks.summarize_value` 的 G3 统计已经通过方法验收：节点分母取全部正式主动成交节点；正 f26 分子取生命周期质量合格、计数基数合格、有限且大于零的原评分。正式入口复用同一聚合上下文、相邻簇缓存和严格 3.11 秒观察掩码，在可用性掩码置零前统计，保留四个可加总量。无需重建事件、候选或簇。日和月按分子、分母加总后计算比例，不平均股票比例。

审计只保存每股票日的紧凑计数及日/月汇总，随既有签收证据保留，纳入 Z4/H5 原有预算；不新增逐订单或逐边持久载荷。其用途是 Z3/Z5 回归门、沪市零 gap 门及 D9 月度门。新增统计的真实耗时与核利用率由 Z3-D/H4 完整运行记录核验，单元测试不替代真实验收。

## 日/月保存与派发门的复用评核

逐股计数沿用引擎的 `pair_reduction_telemetry` 和 `aggressive_censoring`，独立验收从已验证日清单提取紧凑记录，随现有 `acceptance.json` 发布并由来源收据绑定 SHA。`ReceiptStore.load`、对象 JSON 完整回读及 `write_json` 负责恢复与持久校验；不再保存一份独立逐股文件，也不向系统盘摘要增加逐股正文。每月仅保存四个可加总量、每日来源 SHA、覆盖与比例，最多约 23 个交易日的小型记录。

v3 生产入口现已接入 `prepare/run --method v3`。两步都核对指定 Z3-D 样本及 SHA、业务代码、科学身份和资源配置；首次执行要求原生对象前缀为空，重启要求运行身份完全一致。登记的源缺口仍进入完整日期调度，按已有缺口合同签收。每日独立执行方法审计、日库存 HEAD 和系统盘/控制/热暂存检查；日库存累计，每 50 日及终日重核全部已签收日，月审计与运行身份、attempt、进度等可变文件独立计量。满十个新算日记录包含日边界工作的工期外推，未修改 `capacity()` 的容量公式。路径与旧运行兼容、摘要释放和续跑调度的 Windows 回归为 75 通过、1 项 Linux 专用检查跳过，见 [日志](2026-10-26-factor-speed-evidence/v3-unit-r03.log)。真实 Z3-D 和生产配置连续日验收另见[提速报告](2026-10-26-factor-computation-speed.md)，此回归不表示已运行 Z4。

月度累计按规范日期顺序恢复，重建时读取已签收日验收的原始 SHA，不采信未校验的月汇总。当天汇总保存并回读后才判断停止条件；源缺口和无原料股票日保留明确状态，未知计数不置零。D9 超过 10% 或沪市特殊通道正 gap 边非零时，抛出停止错误，保留已经验收的当天结果，不派发下一日。旧范围不启用新口径；新范围缺计数、错消息轴或漏股票均失败。工作量为每股常数操作及当月最多 23 个日汇总，不增加候选计算或数据库查询。

## f27 正式评分注册

`PreregisterCatalog.supported_specifications` 根据评分器支持的 matching 枚举筛选记录。v7 的 `f27_adjacent_v2` 已登记为 `match_na`，评分器原支持集合只有 v1 的 `match_local_best`，导致完整 v3 原始因子汇总缺少 f27。`score_child_execution_sequence` 与 `_aggressive_cluster_artifact` 已按 specification ID 选择并缓存相邻 v2 方法，因此扩展同一评分器的支持枚举，保留两份登记各自的数学合同，不新增评分实现或计算遍历。回归核对 v1/v3 的 f27 均被选择，v3 完整评分及日审计能完成。

## 范围与运行包入口的复用评核

v3 全期启动复用 `run_corrected344_factor_production.prepare/run`、`ReceiptStore`、四来源适配、`finalize_accepted_day`、`registered_day_inventory` 和存储重试。旧 r08 模式保留；当前模式校验 scope v3/v7、T1 完整运行包与 Z3-D 原始验收 SHA，以 `business_code_identity` 固定目标代码。新根按 PLAN 的 `corrected344-v3-production-<UTC>/factor-bank` 规则校验，完整日清理仍需原签收、逐对象身份、引用检查与条件删除。日期派发包含登记源缺口，不以整日跳过代替 D4。

留存盘点沿用已签收日逐对象 HEAD，月度审计属于会更新的小型全局文件，单独计量以免破坏不可变日库存。日边界同时核对账户、系统盘、控制和热暂存；第五日起外推完整 601 日持久量，第十日起报告完整日耗时。新 attempt 只在已验证为空的新根初始化，续跑仍核对科学身份和已登记来源。完整吞吐以 Z3-D 与正式前十日记录为准，不增加科学计算遍历。

f27 的共享依赖核对：`score_child_execution_sequence` 两个版本均通过 `_aggressive_cluster_artifact` 读取生命周期、事件前态及订单前态，未读取撤挂候选。评分器依赖据此去除 `Artifact.PAIRS`；否则 v2 的 `match_na` 会被误判为缺少流式撤挂归约。其余评分器的流式覆盖拒绝门保留，回归同时检查当前范围的执行计划及实际评分。

`load_feature_manifest` 已按冻结登记重建并校验 328、344 v1 和 344 v3 的完整定义；`scoped_registry` 已负责裁剪旧来源的输出和依赖。生产取数入口与离线验收共用这两项能力，根据已验证范围选择 v5 或 v7，避免两个入口各自固定登记。历史 328 与 344 v1 的调用保留原登记。

`benchmark_corrected344_factors` 已包含 601 日工作量收据核对、P75 选择、四来源计算、合并、发布、回读和完整 guard 验收。Z3 继续使用该入口，增加范围身份核对。正常运行要求范围与运行包一致；仅 Z3-C 允许显式使用冻结的旧运行包和 v3 范围，并把该模式写入预检、运行身份、计算配置及验收。参数通过 `FormalRunSpec`、可序列化 `FormalPanelConsumer` 和 `_cached_engine` 显式传递；引擎校验旧包原字节 SHA，且只允许 2026-03-19。该例外不授权正式全期生产。资源、候选遍历和四来源调度保持现有实现；完整绑定校验在启动和工作进程缓存初始化时执行，逐股票仅检查日期。

## 验证与边界

Linux r03 在已同步的 `a51a8c0110023a6b7abab90b6ea642b689cd6620` 上通过全部 97 项检查（39.23 秒），包含当前 v3 完整原始因子评分、f27 登记与流式执行、日/月审计、源缺口和正式启动器回归。guard 退出码 0；业务 40.069 秒、CPU 39.427 秒、平均 0.984 核、内存峰值 391,430,144 字节、swap 0。原始启动与结果见 `daily-audit-linux-r03-launch.json`、`daily-audit-linux-r03-result.json`。合成测试的串行耗时不作为真实生产吞吐，Z3 B/C/D 仍待执行。

f27 共享依赖检查的 Windows 67 项回归通过（23.46 秒，完整命令 25.890 秒），见 `f27-artifacts-unit-r01.log`。Linux r02 的 96 项通过、1 项流式依赖检查失败已保留在 `daily-audit-linux-r02-result.json`，修正后另做完整评分验收。

f27 登记修复的 Windows 定向回归 26 项通过、1 项缺少 numba 跳过，pytest 23.85 秒、完整命令 26.218 秒，见 `f27-registration-unit-r02.log`。包含较广引擎测试的 r01 为 46 项通过、1 项跳过、1 项因本地缺少 numba 失败；完整引擎由 Linux 正式环境验证。日/月审计首次 Linux 检查为 66 项通过、1 项因 f27 未进入评分器而失败，原始现场见 `daily-audit-linux-r01-result.json`；此记录不作为通过凭证。

范围绑定的 Windows 定向回归 39 项通过，pytest 22.73 秒，完整命令 24.937 秒。覆盖旧 328/v1 与当前 v3 的登记选择、篡改拒绝、Z3-C 原包身份、引擎日期限制、工作进程序列化及两种范围的独立验收。日志为 `scope-binding-unit-r05.log`。`5763a07c9bdf1cbccd0f74265dae1f27a24ff661` 已在本机 main 提交、推送并核对 GitHub；wenjie 完成运行引用、未保存文件与配额检查后同步该版本，Linux 64 项回归全部通过，包含依赖 numba 的完整引擎测试。guard 与 sentinel 退出码均为 0，业务 32.554 秒、CPU 31.506 秒、平均 0.968 核、内存峰值 333,832,192 字节、swap 0。原始证据见 `scope-binding-linux-launch.json`、`scope-binding-linux-result.json`。本次没有 SQL 或真实因子计算，真实 Z3 B/C/D 尚未运行。

Windows 定向回归 73 项通过、3 项 Linux 专用检查跳过，pytest 8.68 秒，完整命令 10.828 秒。覆盖计数跨批次累加、未知历史投影、股内分片计数合并、节点身份精度、原始正评分与质量掩码、月度分母加权及 10% 边界；真实引擎测试确认簇只构造一次，审计不改变评分输出。日志见 `2026-10-26-factor-computation-evidence/production-audit-unit-r02.log`。

日级审计从独立验收进入既有来源收据；`ProductionAuditJournal` 在逐日生产循环末尾复核当天原始验收 SHA、保存月度累计并执行停止门。月度记录按规范日期从已签收日恢复，超过 10% 或沪市正 gap 非零时，保留失败汇总且禁止下一日。旧范围继续原有行为；新范围正式启动与真实日/月验收尚未完成。wangly 的 Z2 r03 继续固定在 `8fef5cad`，不在运行中更新检出。

日/月审计 Windows 测试见 `daily-audit-unit-r01.log`（49 项通过、1 项缺少 numba 跳过）和 `daily-audit-unit-r02.log`（33 项通过、1 项缺少 numba 跳过）。覆盖未知计数、完整股票覆盖、观察口径与消息轴、月度分母汇总、10% 边界、月间隔离、先保存再停止、原始验收 SHA 篡改、恢复和旧范围兼容。两个测试集有重叠，不合并报告总项数。完整 v3 引擎与 Linux 验证另行记录。

`099b03cc0a8b20a19a7b0ba6479fae3395e257d0` 已在本机 main 提交、推送并核对 GitHub。wenjie 无运行引用、清洁状态和配额检查通过后同步该版本，Linux 76 项检查全部通过，包含本地锁和 fork 分片检查。guard 退出码 0，业务 7.940 秒，CPU 6.959 秒，平均 0.867 核，峰值内存 267,898,880 字节，swap 0；测试规模小且含串行检查，不作为正式 16 核吞吐证据。同步与原始 guard 见 `production-audit-linux-launch.json`、`production-audit-linux-result.json`。本次未发 SQL，H1 仍保持来源缺口停止状态。

跨日签收补充：v3 可选择至多两个在途日，共享一个 CPU/计算内存预算和热暂存监测器。每日日/月审计仍顺序执行，失败后不派发新日期，所有在途未签收前缀记录到 `production_pipeline.json`。共享 worker 的最终关闭移到窗口收尾，已签收日清理继续检查精确目标及其他任务的 bank 命令引用。功能回归与真实样本状态见提速报告；未启动 Z4。

本次提速最终实现 `831531529f167a0b687645cd0ec27d84e2587aef` 已在 wenjie 通过 Linux 355 项定向回归，包含上述启动、留存释放、共享调度、库存及失败收尾路径；guard 退出 0、swap 0。账户 SQL 默认 2，沪市三认证日九表身份及深市两日定参支持/科学收据的真实对照均通过。**生产配置连续 2–3 日的 344 列对照未完成**：wangly 仍被 Z2 r05 占用，最终 T1 运行包与匹配当前业务代码的 Z3-D 签收未具备。v3 生产仍默认 `--overlap-days 1`，该项不以单元测试或定参对照替代；详细收益、原始记录及交付状态见[提速报告](2026-10-26-factor-computation-speed.md)。
