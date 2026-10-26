# 预因子方法实施与验收记录

**目标：** 执行 `2026-10-25-pre-factor-method-corrections.md` 的 T1–T4，使用既有认证输入完成零新增 Doris 查询的方法验收。

**实现组织：** 保留候选生成及门控，向现有评分链传递第六核；f26/f27 共用节点提取、统计和评分，通过版本选择连接规则。正式生产和全期定参不在范围内。

**技术环境：** Python、NumPy、pandas、Arrow、现有受保护服务器运行入口。

**当前状态：** [r2 计划](2026-10-26-pre-factor-method-corrections-r2.md)的 R1–R4 已完成。相邻 v2 的 G1、G2、G3 均通过；特殊通道、tiny 五股和深市 344 列影响已验收，最终 wenjie 回归 221 项通过。当前结论及版本见 [r2 验收报告](../reports/2026-10/2026-10-26-pre-factor-method-checks-r2.md)。下文 T1–T4 记录对应原计划的分阶段运行，历史数值及原停止状态保留用于追溯。

## 审阅及版本

- 云分支：`df78e773b92dbd34ca07d7ee0459f1325375dc84`；共同祖先：`ef1a07eb95b05c9e997ff520341d4b3c1f7d0391`。
- 合入前 main：`9adb2308d9934a2dde44366fa2c08a55cb950252`；合入后、T1 修正前：`68d8b8febbba91c28d66c9aff2ca68ddb7bba8ed`。
- 云分支六文件无冲突合并；相关测试 29 项通过。保留两边已有提交。
- 规范审阅：分阶段范围约束和实际存储准入已补齐。f26/f27 v2 采用用户确认的严格观察边界：`cluster_end_ts < cutoff - 3.11秒`。
- 主会话及两位只读审阅代理的原始 `turn_context` 均核实为 `gpt-6.1-sol / xhigh`。不调用其他模型。

## 编码前函数级复用评核

### r2 实施评核

| 入口 | 已核对的契约与证据 | r2 决定 |
| --- | --- | --- |
| `ScoreParameters`、`PairScoreSignature.from_parameters`、`pair_score_key` | 参数对象同时服务消费和不消费第六核的因子；现有默认值会掩盖漏传 | 用 `None` 保留缺值身份；在特殊通道价格消费处要求有限正值；复用全部公共评分路径 |
| `_adjacent_aggressive_groups`、`_mutual_aggressive_groups`、`_aggressive_cluster_statistics` | 前两者分别承担 v1 和历史 v2 的拓扑；公共统计已通过 10/26 G1，沪市 238235、深市 47712 个节点 | 新增线性相邻数量门分段，复用公共统计，不改历史分段；用整数纳秒和 Python 整数核对边界 |
| `aggressive_cluster_schema`、`_aggressive_cluster_artifact`、`aggressive_observation_spec`、`cluster_cache_key` | matching 无法区分两个 `match_na` 版本，现有缓存已含 schema | 改由登记 specification 显式映射；schema 和观察口径共同隔离缓存 |
| `build_pre_factor_method_registrations`、范围 loader 与 corrected344 manifest | v5 是历史复现基准，v6/v2 已因 G3 否决 | 扩展既有生成器产生 v7/v3，正式用途拒绝已否决身份，历史复现必须显式选择 |
| `pre_factor_cluster_checks`、`research_sse_marketability_f26`、`sse_cluster_diagnostics` | 10/26 全 cohort 307.99 秒，公开轴使用 14.99–15.46 核；小样本簇阶段受股间不均衡影响 | 复用输入认证、全市场 Q 轴、16 worker、持久发布回读与资源证据；新增相邻诊断及特殊通道对照消费函数 |
| `formal_runtime_corrected344._verify_sources`、`build_runtime_parameters_corrected344` | 正式验证逐字节核对 kernel/structural SHA 及嵌入正文；运行包原始来源路径属于 wangly，wenjie 无法读取；重建运行包会改变既定 SHA | 扩展为作用域内的本地来源定位，继续执行原 SHA 与正文验证；原运行包保持 `7e086abb…`，来源经本机中转后分别核对 `3a34afb0…` 和 `82a5cf2d…`。覆盖损坏拒绝、上下文嵌套及退出恢复 |

本轮验收沿用 r2 计划的零新增查询、分阶段 72/16 股日及两日整市场上限。wenjie 启动前系统盘使用 7173276 KiB、限额 10000000 KiB，余量约 2.70 GiB；控制记录上限 32 MiB，仅进行有界验收。S3 与热暂存准入在业务启动前重新核对。

| 入口 | 覆盖与证据 | 决定及限制 |
| --- | --- | --- |
| `formal_candidate_gates.evaluate_price_gate`；`formal_pairing._candidate_gate_arrays` | 已分别产出市场化 gap 与审计 M；候选门控、报价单位和下溢有现有测试 | 原样复用，不把门控改成随尺度变化 |
| `formal_primitives.positive_exponential_decay[_array]` | 有限非负距离，正尺度；float64 下溢饱和到最小正数 | 直接复用，标量作为已知答案参照 |
| `formal_pairing.score_candidate_components`、`iter_scored_pair_frames` | 物化与有界 store 打分公共入口；现有 pairing、reducers 测试 | 扩展第六核入参及 gap 投影；保持其余分量 |
| `PairScoreSignature`、`PairReducerSink._score_view_signature[_arrays]`、`pair_score_key` | 现有流式投影、分量缓存与逐位一致性测试 | 扩展尺度和实现合同身份，不新增平行打分器 |
| `formal_real_data_calibration._structural_pair_reducer_sink`、`formal_structural_calibration._local_best_pairs` | 定参中的同一配对评分入口 | 同步传递已有第六核，避免生产与定参含义分离 |
| `formal_chains.build_aggressive_clusters`、`regroup_aggressive_clusters`、`_cluster_aggressive_rows` | 正式主动节点、v1 分段及统计；10/25 有界研究记录沪市 238235、深市 47712 个节点 | 复用节点提取与统计正文；分段按版本选择，v1 显式保留 |
| `formal_pairing.match_candidate_edges`、`_ordered_edges` | 既有 mutual_best 一对一与确定性排序 | v2 复用匹配器；候选时间窗内枚举须避免全股票日平方扫描 |
| `formal_aggregation.HorizonSpec`、`factor_observability` | 整数纳秒窗口比较与聚合资格 | v2 固定 3.11 秒并使用严格边界；其他因子沿原规则 |
| `score_aggressive_burst`、`score_child_execution_sequence`、`_cluster_horizon_anchors` | v1 两公式和簇锚点已有测试及真实向量 | 保持统计和评分公式，仅显式选择簇版本 |
| `research_sse_marketability_f26`、`sse_cluster_diagnostics` | 冻结 cohort、来源哈希、S/Q 轴、查询封锁、并行和持久回读 | cluster-v2 复用输入和公共评分；special-lane 阶段待实施 |
| `formal_public_marketability_calibration.collect_public_marketability` | public-entry-v1 独立观测已在当前 main 实现并经 10/25 P75 验收 | 保持已有估计对象，核实登记；不重跑全期定参 |

## 执行顺序与验收

1. T1：接线、投影、缓存及运行身份；已知答案、三路径逐位和门控回归；独立提交推送。
2. T2：v1 统计拆分等价、v2 连接、固定观察期限、两市场新登记和范围文件；边界及截止不变性；独立提交推送。
3. T3：服务器检出及引用检查、实际容量预算、精确同步，使用既有认证输入运行；G1–G3 全部执行。
4. T4：持久回读、清理自有暂存、报告证据及四项分发状态；仅 G1–G3 均通过时登记已实施。

T3b 的两日整市场范围只用于候选及匹配变化统计；完整 344 列评分和 cluster-v2 仍限制为冻结的 16 股日，沪市为 72 股日。阶段分别校验日期、股票范围、查询为零及结果上限。

## 资源与产物

CPU 重阶段总预算 16 核，原生线程每进程 1；guard 100G、swap 0，使用 heavy_task 锁和交易窗口冻结。复用已验收节点和来源，按最重股核对任务粒度及实际有效核数；同一路径只做一次代表样本的进程数一致性。

服务器持久结果上限 1 GiB，诊断上限 128 MiB，热暂存上限 4 GiB，系统盘控制记录上限 32 MiB。消费者为 G1–G3 验收和后续深市补算计划；不保存原始逐笔或可重建订单簿。完整回读后清理本任务热副本，保留输入的既有唯一来源与结果身份，交付后 14 天复查保留材料。

实际准入及收尾读数见下文。本次仅运行有界验收，未启动长期写入。

## T1 本地检查

核心评分、配对及缓存回归 149 项通过。引擎、运行身份及定参入口检查 138 项通过、5 项跳过、21 项失败；在 T1 前的 `68d8b8fe` 隔离检出上，同批测试的通过、跳过数和 21 个失败节点完全相同。失败涉及已有样例的证据窗口、初始撮合要求及本机缺少 numba；不将它们报告为通过。两版完整日志在 `.artifacts/pre-factor-method-checks/`，节点清单在 `reports/2026-10/2026-10-26-pre-factor-method-checks-evidence/t1-local-tests.json`。

为隔离这项对照，临时创建 detached worktree `.artifacts/pre-factor-baseline-68d`，所属任务为本计划；它只运行修正前测试，日志保存于主检出。确认无独有改动后清理。

## 服务器与 T2 公共能力检查

临时对照检出已通过 `git worktree remove` 清理，原位置确认不存在。T1 在 `wenjie/main` 的 `f2af82a8a2ecb9aa78fc120a618170cca0624766` 上通过 213 项测试；实际环境为 `/tmp/wenjie-sirui-server-environment/ca84a8498b019bf0/venv/bin/python`。同步前已核对清洁状态、ignored 材料、worktree 及当前进程的 cwd、fd、maps 引用；ignored 材料保留。

v2 连接复用 `_ragged_window_pairs`，每批最多 250000 条时间候选；用 `_ordered_edges` 分别保留两端最优边，再将其并集交给 `match_candidate_edges(mode='mutual_best')`。两端全局最佳均在并集中，其他边的删去不会改变 mutual_best 结果。每股内存为批大小加节点数的量级，不保存全部候选。

v2 连接、原链评分、v1 观察证书和缓存回归 53 项通过，覆盖与完整枚举匹配器的独立对照、7/3 条候选的小批次、输入倒序及精确边界。

固定期限及原聚合回归 13 项通过。测试日志保留在主检出的 `.artifacts/pre-factor-method-checks/`；服务器测试日志为本地证据目录中的 `t1-server-tests.log`（按既有规则被 Git 忽略），guard 的对象来源 SHA 和完整内容已登记为 JSON。

wenjie 启动前账户摘要：S3 141876596526 字节，配额 644245094400 字节；未观察到其他业务计算，其他活动任务待写入量记为 0。系统盘使用 7170888 KiB、限额 10000000 KiB，约余 2.70 GiB，超过停止线但低于日常 3 GiB 目标；控制记录限定 32 MiB。`/tmp` 为 tmpfs，自有热暂存最多 4 GiB，计入 100G scope；认证共享热页不复制到本任务持久区。S3 预算按最多新增 1 GiB 结果及发布前临时双份核对，配额足够。

业务分发状态：本地 main、GitHub main、wenjie/main 已包含 `b235a5e75eb42ebdd6f89dfa105fd0960468a733`。同步前核对 wenjie 清洁状态及进程 cwd/fd/maps 引用，确认无依赖旧版本的活动业务。此版本服务器相关测试 53 项通过，并完成下述真实数据运行。2026-10-26 07:51 只读核对 wangly 仍在 `5fe63b58b5b1652d4394b97fe504831686657f99/main` 执行 corrected344，未同步或中断。未启动全期定参、补算或正式生产。

T2 正式登记：`factor_preregister_intraday_open5m_raw_bank_v6.yaml` 使用 set26b/set27b、mutual_best、score_v2；深市 scope v2 为 344 列，沪市 scope v2 为 340 列、518 个响应变体登记。历史 v5 登记和两市场旧范围保持原样。新增范围通过既有 loader/validator 读取，旧运行包仍须按原历史范围复现；新范围须有匹配身份的冻结参数后才能用于正式生产。

登记、严格观察、v2 及 v1 链、沪市定参公共入口本机回归 48 项通过、5 项因本机编译能力跳过；真实公开 builder 上追加及改写 09:35:00 后消息的 v2 簇结果逐位不变。

## T3 有界运行与停止条件

`b235a5e75eb42ebdd6f89dfa105fd0960468a733` 提供 cluster-v2 阶段、冻结 v2 配置及并行节点诊断。配置 SHA256 为 `c84f22e2777007440e560da8b32787af2aef880b767c1f256430ffceff147b46`，保持 r14、深市六核、来源及原定义常数；新增 Doris 查询封锁生效。

运行 `pre-factor-cluster-v2-r01`，北京时间 2026-10-26 07:36:59–07:42:08，沪市 72 股日、深市 16 股日全部完成。深市两日 Q 轴准备分别覆盖 2827 股，未压缩为样本序列。

| 验收门 | 实际结果 |
| --- | --- |
| G1 | 通过；逐股节点、簇、原资格、扩展资格及 f26/f27 原资格聚合值与冻结基准完全一致 |
| G2 | 入出度、递增路径及输入倒序逐位检查通过；1/16 worker 重股对照因 G3 停止而未执行，不能判为完整通过 |
| G3 沪市 Q | 右删失节点 27.6601%，正 f26 计数分子 43.3355%，未通过 |
| G3 深市 Q | 右删失节点 8.0378%，正 f26 计数分子 12.8835%，未通过 |
| G3 深市 S | 右删失节点 8.0378%，正 f26 计数分子 12.8842%，未通过 |

G3 要求每组两项均不超过 10%。门判定已持久化并回读，程序按原计划停止，退出 1；没有调整定义或阈值。T3a、T3b 的 special-lane 入口及业务验收尚未实施；T3c 的置换、尺度扰动、分布及秩相关诊断未执行。后续须由用户修订方法判定，本次不能登记“已实施”。

业务端到端 307.991453 秒；guard 完整 308.987590 秒，CPU 1107.574147 秒，平均有效 3.5845 核，内存峰值 14.14 GiB，swap 0、无 OOM。两日整市场公开轴准备分别使用平均 15.4594 和 14.9920 核；小 cohort、股间不均衡、4 频道任务和串行 IO 限制了其他阶段核利用。逐阶段耗时、吞吐和累计峰值见报告及原始 JSON，不将单元测试用时视作业务性能。

## T4 失败证据与存储收尾

持久结果根目录为 `/home/wenjie/hdd-store/outputs/sirui/pre-factor-method-checks-20261026/bounded-r01/`，10 个对象合计 993624 字节；控制目录日志及指针 14845 字节。两份新 guard 另在既有 guard 对象目录保存。最迟复查日 2026-11-09，消费者为方法失败审查及复现。

逐日输入恢复页已按所属任务的清理清单处理。完整结果回读后，两处自有暂存均为空目录，分别 `rmdir` 并复查不存在；保留既有唯一输入、共享认证页及其他任务材料。删除逻辑载荷为 0 字节，不申报物理配额释放。系统盘收尾使用 7172580 KiB；账户整体读数变化不能归因于本次空目录删除。路径、对象清单及 SHA 见[存储凭证](../reports/2026-10/2026-10-26-pre-factor-method-checks-evidence/storage-closeout.json)。

报告和本次门判定、guard、存储证据以独立提交保存。T4 的全部结果交付及方法“已实施”登记仍未满足；不得将这次证据收尾称为原计划全部完成。
