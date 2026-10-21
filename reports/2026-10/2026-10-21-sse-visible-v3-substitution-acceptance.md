# 沪市可见 v3 输入替换正确性验收

本轮因认证缓存的订单引用缺失停止，未完成全市场验收。不是耗时超限。302132 在 2026-06-30 的五分钟窗口共有 5 笔成交，其中 4 笔缺少买方订单引用；显式 v6 原生回放按完整引用合同拒绝该股票日。未补发 Doris 查询，未删除该股、填零、改用降级回放或修改受保护的回放模块。

停止前完成了五股默认参考核对、残留钩子审计和部分实现修正。最新候选完成 300577 的原生、px、act 三次主构造及四次真实缓存扰动复跑。不能据此宣称 30 股、28 股或全市场通过。

## 执行身份与停止依据

| 项目 | 身份或结果 |
| --- | --- |
| 业务候选 | `e71c621170eded402da30eba7399c9b85f782853` |
| 五股默认核对版本 | `64038bc74fae6b56323bbb9672bd4bd1935344b4` |
| 历史默认及旧 v3 参考 | `1bc8b4ed8a7a43a2f13530718a0738f2b36d0a51` |
| 日期、账户 | 2026-06-30；wenjie |
| 回放 | `szse-matching-episodes-v6`，显式配置 |
| 撤单合同 | `szse-observable-immediate-residual-v1` |
| 末段闭合、时态 | `szse-limit-terminal-price-v1`；`post-event-hold-grid-lag-v1` |
| 参数 | 冻结 R19；SHA256 `d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc`；只验定义，不重新定参 |
| 资源 | run_guarded.py；16 进程池、1600% CPU、100G、原生线程 1；保留交易窗口冻结 |
| 本轮速度门 | 无；未设置单股、倍率或全市场墙钟门槛 |
| 模型 | 会话记录为 `gpt-6.1-sol / xhigh`；业务代码模型调用 0；未启动子代理 |

认证三表清单及分片哈希核验通过，文件并未消失；其内容不足以对 302132 执行本轮要求的完整 v6。该股缓存含 order/trade/cancel 各 956/78/9 行，4 个未知成交引用均落在因子窗口，回放计划未形成公开订单分类；这不表示原始经济订单数量为零。当前现场证据见 [cache-coverage.json.gz](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/cache-coverage.json.gz)。

这与历史登记一致：[10-16 G0 审计](2026-10-16-sse-visible-g0-audit.md) 已注明 302132 原始引用缺失不可用，[10-16 订单变换](2026-10-16-sse-visible-order-transform.md) 也将它排除在通过分母之外。既有认证文件的存在不能替代本轮全市场 v6 输入合同。按用户“认证缓存不可用时停止”的条款停止；恢复全市场验收需要补齐并认证该缺口，或由用户另行改变验收范围。

三表路径、完整哈希、解释器及参数身份见 [config.json](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/config.json)。原始数据留在公司服务器；交付只含因子向量、计数和运行元数据。

## W1：五股默认路径

`64038bc7` 下，000725、300750、000001、000333、300577 的保存参考 352 列全部一致。有限浮点值比较 uint64 位模式，双方缺失视为一致；不使用数值容差。

正式 344 列清单与这份参考不是同一列集：共有 340 列，保存参考还含 12 个扩展源列，缺少 dm03、dm04 的四列。为此在只读 `1bc8b4ed` 检出上，用该版本的公共 DM 投影和归约补算五股四列；20 个值也逐位一致。合计正式范围 1,720 个股票列比较全部通过。证据见 [default-comparison.csv](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/default-comparison.csv)、[历史补核回执](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/historical-depth-trace.json.gz)。旧 352 列参考保持原样。

**版本边界：**共享代码随后继续更新。最新业务候选 `e71c6211` 在 300577 上再次与原生参考逐位一致；其余四股未在最新候选上重测。五股阶段结果不能写成最新候选五股全部通过。后续完整验收仍需重核。

## W2：钩子清理审计

审计固定到 `e71c6211`，扫描 127 个共享模块，登记 74 个相关条件分支、26 处 active_policy() 调用及 4 个响应评分器构造入口。逐项路径、函数、行号、条件、保留理由和默认路径影响见：

- [分支审计表](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/hook-audit.csv)
- [active_policy 调用清单](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/active-policy-calls.csv)
- [剪枝入口清单](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/pruning-entry-points.csv)
- [相对 dac44001 删除的 12 个 v3 回调调用点](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/removed-v3-hooks.csv)

公开输入已接管前态、生命周期及事件属性投影。引擎中的 v3 评分、union、上下文和专用响应回调由输入或默认关闭的显式选项接管；本轮还移除了历史流式包装器里的 v3 scope、prepare_pairs、classic_scales 和 classic_profiles 接口。保留的可见上下文分支用于 v1/v2 候选证书、缓存分域、历史生命周期和三值响应。ContextVar 默认是 None，v1/v2 需显式激活；v3 的 activate() 入口现在明确拒绝执行，要求使用 FactorInput。历史类中的独立规则计算仍供历史规则核对使用，不能作为当前引擎入口。

生产 PairReducerSink 和统一响应评分器都使用 ResponseBatchEvaluator 的默认剪枝。两处 enable_edge_pruning=False 仅在历史 v1/v2 包装器内，原生和输入替换入口不经过它们。固定候选和参数验证中的 policy 条件属于原生合同，也在表中单列，不误记成可见结果钩子。默认输出的实测边界按 W1 披露，未用静态审计替代最新版本五股重测。

## W3、W4：类别对照和四成员差异

最新候选在 300577 上，第 1、2 类 86 列（含 16 个 DM 列）对原生 v6：px、act 均逐位一致。30 股尚未完成。

历史只读检出重现了 300577 保存的两个旧 v3 引擎和相位向量。对照按逻辑分类 v2 判断，旧向量不作为正确性标准。

| 成员或原语 | 已确认的规则与实现 | 当前证据及未完成项 |
| --- | --- | --- |
| f40 | LC 中的补单节点必须有 A。分阶段 F40 必须在全局匹配前筛候选，不能仅在通用 pair sink 中筛选 | 最新候选只向匹配器传入 351 个有挂单订单；136 个 episode、77 条匹配，纯成交补单匹配为 0。双版本订单得分总和均为 29.444630363478815，与旧参考一致；两源列恢复一致 |
| f43 eventmatch | 规格明确即时完成订单 ahead=0；前排 trigger_qty>0 时 queue=(0+trigger_qty−0)/trigger_qty=1。V 类型和未知 ahead 不能替代这条可观测规则 | 旧正分订单 40，新 45；得分总和 10.851569856373196 → 13.72475049637613。已登记旧 V/ahead 表达的问题；28 股逐边归因未完成 |
| f51 | 第 4 类代理要求 pA/pX、即时 ahead=0，并保留五环。旧 V 类型被 `_same_side_bbo_distance` 的 L/U 资格检查拒绝，不能完成规定的成交价代理 BBO 环 | 正分订单 75 → 108；旧双版本总分 16.564602664284067，最新 px/act 为 24.563085397092877 / 24.622861127172314。已登记旧 BBO 环类型错误；其余响应项尚未逐边分解 |
| f38、f43 classic 及共用响应 | 纯成交单虽以 L/pX 进入评分，却未进入显示队列；A 的显示队列新增量是 Qv−初始成交量。单一 qty=Qv 不能同时表达申报量和显示新增量 | 新增默认关闭的 public_order_behavior 盘口冲击选项，只让有 A 的显示余量产生 queue_dilution_strength。原生调用不传此选项。f38 的纯成交响应分支总分与旧参考相同，显示响应部分改变；逐边归因未完成 |

这条盘口冲击选项补充上一轮规则映射：输入仍以 Qv 表达生命周期和配对数量；队列冲击使用显示余量。涉及列为 visible_has_add、visible_initial_quantity、qty 和 queue_dilution_strength，以及消费该冲击的响应列。不能把虚拟限价类型视为“有显示挂单”的证明。

在当前 300577 对照中，每版本仍有 52/352 源列不同，缺失变化 0；其中新增 f41 差异也消费同一统一响应原语。尚未把所有差异逐边归因，不标为 W4 通过。完整逐列结果见 [legacy-300577-comparison.csv](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/legacy-300577-comparison.csv)。28 股全列对照因缓存停止而未执行。

## W5：完整性及全市场状态

公开后态表会覆盖成交腿上的订单有效价格和金额参考价格；成交价字段保留公开执行价。新增回归测试覆盖两种隐价格编码，避免筛选 price_tick 时改变后续字段覆盖范围。

在 300577 真实缓存上，固定原生 v6 盘口和分类，对原始纯成交委托价格及订单类型施加 `(0, M)`、`(-987654321, UNPUBLISHED)` 两组编码，并扰动生命周期、前态及后态中的对应价格引用。完整公开事件、生命周期、前态和后态持有表逐位相同。px、act 分别对两组编码实际重跑，332 个引擎和相位列逐位不变；20 个 DM 列复用同一公开投影，未在扰动输入上单独重算，因此不计为动态复跑通过。组装的 352 列向量一致，不能替代 DM 动态核验。共三次主构造、四次扰动构造，未把七次运行记成三次。证据见 [integrity-r2.json.gz](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/integrity-r2.json.gz) 和 [验证范围说明](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/integrity-verification-scope.json)。

这仅是单股结果。全市场三口径、全市场 86 列、E2 的分板块/方向统计、逐列相对差及截面秩相关、union A 的全市场订单相关和赢家变化均未完成，报告不提供外推数字。单股已选响应边及模板赢家的纯成交贡献见 [sample-branch-contributions.csv](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/sample-branch-contributions.csv)；边证据与最终订单得分不混为同一分母。

[逐列 CSV](2026-10-21-sse-visible-v3-columns.csv) 保留 540 个注册身份、352 个源列，更新为单股验证、缓存阻塞、全市场未通过。全市场误差和秩相关留空。

## W6：耗时与 BBO 后续优化证据

| 股票 | 原生引擎 CPU 秒 | 版本 |
| --- | ---: | --- |
| 000725 | 292.456585 | 64038bc7 |
| 300750 | 17.025109 | 64038bc7 |
| 000001 | 9.802059 | 64038bc7 |
| 000333 | 11.937108 | 64038bc7 |
| 300577 | 8.641161 | 64038bc7 |

五股 guard 端到端墙钟 440.405709 秒、CPU 504.728149 秒、平均有效核数 1.146053、峰值内存 25,317,171,200 B、swap 0。进程池配置 16，但仅有五股，尾部由 000725 主导；这不是全市场并行效率验收。

最新 300577 三次主引擎 CPU 秒为 native 0.409039、px 0.282039、act 0.281385；公开适配各约 0.014 秒。四次扰动引擎另用约 0.270–0.275 CPU 秒/次。DM 投影、初始编译、认证输入读取及准备计入 worker 和 guard 总耗时，不能把复用回放后的单次引擎耗时当端到端。完整数值见 [engine-timing.csv](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/engine-timing.csv) 和各 guard 回执。

000725 本次只有原生完整耗时，分阶段及 scorer 计时保存在 [stage-000725-native.json](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/stage-000725-native.json)。px、act 完整阶段和全市场墙钟/平均核数未测。

BBO 专项证据沿用已保存的 faed89ef 历史采样，单列为 [historical-bbo-profile.csv](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/historical-bbo-profile.csv)：000725 px 的主要采样栈落在 BboResponseCollector、append_event_ranges 和 _reserve，指向完整匹配图的边展开、去重存储扩容与重建。栈为嵌套采样，计数不能相加成占比；该次运行受上一轮 60 秒门截断，不能报告为本轮完整 CPU 耗时。以后优化须保留完整精确图、同分顺序和源序号，并同时验证深市与沪市。**本轮未改 BBO 算法，也未完成新口径完整 profile。**

## 测试、发布和保留范围

`e71c6211` 上，public input、F40、market impacts、response engine/actions 及 v3 脚本相关测试 **114 passed**；两条警告来自故意传入无效时间的既有验证测试。见 [tests-r4.log](2026-10-21-sse-visible-v3-substitution-acceptance-evidence/tests-r4.log)。未宣称全仓测试或业务全市场通过。

本任务提交并推送了验收入口、历史核对工具、F40 挂单资格、公开显示冲击及后态完整覆盖。每次提交前 fetch 并快进 main，只暂存本任务文件。共享 main 中其他任务发布的回放优化仅随已发布版本同步；本任务未修改 replay/ 或 event_prestate*.py。

本地提交、GitHub 推送、wenjie 同步分别核验；业务最新实际运行 SHA 为 e71c6211，状态为上述部分验证后因缓存缺口停止。报告发布后的 main SHA 仅表示文档和证据同步，不表示重新运行或全市场验收。最终分发回执另存服务器任务目录。

wangly 未连接、未同步、未运行。只读取另一任务已有 [暂停进度回执](2026-10-21-kernel-throughput-recovery-evidence/paused-business-progress.json)：40/601 日，记录版本 `f11761af82e4f84feb83feddfe613e5cb736942f`；不将该回执称为 wangly 当前 HEAD。

函数级复用、存储预算和执行步骤见 [PLAN](../../PLAN/2026-10-21-sse-visible-v3-substitution-acceptance.md)。本轮遵循 shuorenhua、Code、diagnosing-bugs；未创建界面、图片或排版设计。临时只读历史检出在回执和哈希保存后清理，认证缓存、冻结参数和运行环境保留。停止后的新增业务运行数为 0。
