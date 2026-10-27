# 沪市 H2+H3 定参与全期墙钟速度门

目标是按 `PLAN/2026-10-26-factor-computation.md` 完成正式两遍协调入口，并使启动至运行包验收的 601 日外推活动墙钟不超过 43,200 秒。本轮只允许 wenjie 有界测速和回归，正式 601 日尚未获准启动。wangly 不访问。

## 函数级复用评核

编码前已阅读下列实现、调用方、配置、相关测试与原运行报告。

| 入口 | 决定、契约与已有证据 |
|---|---|
| `formal_sse_inputs.load_memory_day / iter_memory_days` | 直接复用三表单日范围页、账户 SQL 限额及 4 线程解析；原始行只驻留 RAM。H1 九表规范化行内容一致。下一日预取已有两槽 16 GiB 实现，是否开启由本轮全期外推决定。 |
| `factor_computation_sse_phases.read_day` | 复用 H1 的 601 日不可变投影、完整 SHA、缺失和排除状态；不补默认码。 |
| `run_sse_adapter_acceptance.channel_indices / build_public_input` | 复用六频道 Q_equity 和原生公开 v5 输入。正式每遍重建输入；不能复用 pilot 的跨遍输入和当日参数交接。 |
| `formal_sse_calibration.collect_kernels / collect_structural` | 复用已有五核候选、独立公开入场第六核、双 λ42、结构支持和紧凑 F40 事实。仅显式扩展 v3 范围绑定，旧默认保留供历史复现。单日已有全 2,296 股支持与 F40 逐位证据。 |
| `run_open5m_kernel_calibration_szse_history` 的收据身份、发布和恢复 | 复用原子持久发布、SHA 回读和完成日恢复约束。`Campaign` 本身固定 wangly、深市股票池及历史 P75 准入，不能直接作为沪市协调器；新增沪市编排连接既有计算函数。 |
| `calibrate_hierarchical_kernel_scales / bind_marketability` | 直接复用股票日→日期→全期中位数、m/ln2、空正支持失败；第一遍全期冻结后才进入第二遍。 |
| `merge_worker_payloads / _write_day_pack_arrow / _global_supports / _depth_statistics` | 复用日级股票等权、日期等权的精确右连续支持及深度分层回退。保存逐股支持身份作优化逐位参照；不另写分位数算法。 |
| `calibrate_open5m_f40_stages.calibrate_f40_stages` | 直接复用 episode→anchor→cost→match_1 全期依赖和精确归约；日包使用原 `f40_sources.json`/receipt 契约。 |
| `formal_structural_binding.resolve_stock_metadata / resolve_stock_structural_scales` | 复用每股票日来源与深度解析，覆盖完整时点股票池。既有深市运行包验证固定 XSHE/344 与深市回放，沪市需要独立 schema 和 v3 来源校验，不能伪装成深市包。 |
| `formal_production_audit.aggressive_censoring_counts / sum_censoring_counts` | 复用 D9 分子和节点口径、月度合并及 10% 停止门。D7 错误保留现场并阻止后续日期。 |
| `SharedCompute` | 保留公共 CPU/内存账本；开启跨日或解析重叠时，各同时阶段合计受 16 核约束。没有证据前不默认开启重叠。 |

已读 P75、独立第六核、H0/H1、提速及生产分片报告。82.006481 秒只覆盖已恢复原始热页、预编译及 Q 索引条件，第二遍复用同日输入，且额外 P05 收尾为 8.532027 秒。该记录不能用作本轮全期速度门。H1 单路取数三日 163.691086 秒，两遍外推约 18.218 小时；热认证日的 2/3 路收益不能代表冷取数。

## 测量与留存约束

先用所有 601 日已有参考材料的低成本代理分层，以历史 CPU 记录回测日数；不发 COUNT 或聚合 SQL。冷日期每档不同，以工作量匹配后的行/秒和逐 SQL 返回时间评估账户并发；从 2 开始，不足 10% 即取上一档。测速子集第二遍显式使用已签收工程尺度，仅作计时和逐位对照，不能发布为正式冻结参数。

测速独立根拟定为 `/home/wenjie/hdd-store/outputs/sirui/sse-h2-h3-speed-20261027/`；控制根 `/home/wenjie/.local/state/sirui/sse-h2-h3-speed-20261027/`；派生热暂存 `/tmp/wenjie-sse-h2-h3-speed-20261027/`。初始持久预算 8 GB、待签收峰值 8 GB、故障余量 64 GB；沿用 PLAN 第 5 节：最新账户摘要 + 摘要后已知写入 + 本阶段包络 + 8 GB + 64 GB ≤ 644,245,094,400 字节。控制预算 64 MiB，系统盘至少保留 3 GiB 加尚未写入控制预算，热派生 ≤16 GiB 并计入 guard。实际准入须在运行前更新。

保留基线、最终候选的支持/事实、科学收据及计时至正式配置确定，最长复查日 2026-11-09。每轮比较后释放没有消费者的加工热副本，保留可复建配方及删除凭证。准备与检查累计超过 1 小时或预计正式工期的十分之一时，按比例规约缩为最小等价检查；全部正式日签收和停止门不缩减。

## 当前状态

2026-10-27：本轮主会话配置及原始 turn_context 均为 `gpt-6.1-sol / xhigh`。wenjie 初查 main 为 `a15f70c065401e2caed5709fcecca83e9a63d682`，无活动 guard scope；个人配额可用约 4.02 GB。尚未同步本轮代码，尚未执行新 Doris 查询或测速。

配置提交 `4bf3cedf72887fa0354f51f1e2db5199673b50b6` 已推送并从 GitHub main 读回。v2 配置仅改 schema 与范围；结构配置相对 v7 仅改 XSHG、沪市原生回放/schema/范围，并移除深市专用源缺口登记。Windows 配置与协调合同 7 项通过（`coordinator-unit-r03.log`）。此前数值批次的 6 项失败发生于既有适配器时间列，Windows 不提供最终数值签收；Linux 复验待执行。

协调器调用原采集器，新增 RAM 日输入的连接层、日收据和恢复。支持包沿用 `_write_day_pack_arrow`，六组归约直接使用 `_global_support` 和 `_depth_statistics`；股票与日期权重顺序不变。pilot 的 `cleaned/support_identity` 原函数体移到共享记录模块，pilot 保持同名导入，避免新入口加载只用于旧认证的 Unix 依赖。沪市 v3 结构入口额外导出既有 reducer 的特殊通道正 gap 审计计数；深市不调用该入口。
