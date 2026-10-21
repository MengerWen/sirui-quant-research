# 2026-10-21 沪深排队余量、f16 与 DM 口径实施验收

**深市默认定义：** A 改动 144 个有效列，C 改动 20 个有效 DM 列；DM 合同中的另 4 列仍禁用。数值定义从 `442d132265af2e4d2cf642b6b5123f87f9b0ca35` 生效，完整的 144 列注册边界从 `ec7d8c0c` 生效。逐列新旧身份、真实注册哈希和变化股票数见 [szse-definition-identities.csv](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/szse-definition-identities.csv)。

**深市结构参数与 F40 定参：** 必须使用包含 `442d1322` 的代码，实际交接采用包含 `ec7d8c0c` 的最新 main。A 改变了 p03 的科学身份，不能沿用旧 p03 观测身份启动结构采集或冻结。六核冻结后，再从该版本启动结构/F40 定参；本轮未启动这些任务。

**深市因子生产版本：** 使用包含 `ec7d8c0c` 的 main，并配套按新 p03 身份验收的参数包。本轮代码收尾版本为 `ec898efe13ab23aadde71c4ef85a0033452cf25b`；它包含 A、B、C 和完整注册。冻结 R19 仅用于这次固定参数的定义比较，不能作为新定义的生产参数准入。本轮没有启动沪市生产、沪市定参或深市因子生产。

本报告承接 [W0](2026-10-21-open5m-queue-f16-dm-decisions.md)。业务计算全部在 wenjie，日期为 2026-06-30，明确使用 `szse-matching-episodes-v6`，排除 302132。有效股票 2,888 只，每只保留 native、px、act 三遍结果，共 8,664 个成功引擎任务。全部固定答案对照通过，98 项相关测试通过。计算安排存在下文披露的启动顺序偏差和前期失败开销，不能把本轮整体称为一次无中断的十五分钟运行。

**W1：A、C 的实现与注册。**

A 复用 `formal_impacts` 的数组和标量入口。原生输入由已有 ReplayPlan 提供初始撮合量及是否挂出；公开输入使用 `visible_initial_quantity`、`visible_has_add`。插队数量为申报量减初始撮合量，仅实际挂出的正余量进入排队冲击。进场即全部成交的新单排队冲击为零。主动成交仍可产生其他成交冲击，不能把“没有排队冲击”解释为“没有市场冲击”。

`formal_engine` 和 `StructuralCalibrationConsumer` 均向公共冲击入口传入 ReplayPlan。结构路径为 `build_market_impacts(liquidity_only=True)` → `liquidity_shock_strength` → `build_recovery_primitives` / `p03_depletions`。p03 观测身份从 `strongest_kernel_weighted_shock_observable_recovery_v2` 更新为 `strongest_kernel_weighted_resting_residual_shock_recovery_v3`。默认和定参入口不提供旧口径开关；公共低层 API 的 `queue_definition='historical_submission_v1'` 只供显式历史复现。

C 复用 `project_depth_match_events`：默认保留“初始成交量大于零，或者曾挂出”的订单，排除零成交且从未挂出的申报。DM 分母为 `v6_executed_or_displayed_orders`，公式身份为 `dm-v2-economic-domain`。`order_domain='historical_all_submissions'` 及 `depth_match_contract(historical=True)` 是显式历史接口，不进入默认候选或定参路径。

| 定义 | 历史身份 | 当前身份 |
| --- | --- | --- |
| 排队稀释 | `submission-queue-v1` | `resting-residual-queue-v2` |
| DM 订单域 | `all-submissions-domain-v1` | `v6-economic-order-domain-v2` |
| 原生注册 SHA-256 | `8357a638363811d6f516ff8a872ed6bbf58170b5ce1178a1d05f4d5ead194fab` | `2bed7d92effbbe97e96f95d41007e830f01aa29eab0b5114bf1a1e24023bf44c` |
| DM 注册 SHA-256 | `ea355191f1bfc677fab7191df8f01d3c2a9534c0acd414e6b988dd797144819d` | `f0c80f4b8ae98ad10040e8a7caeedcccd3284ad4740225a5ff9a5d0b9bf5e3bf` |

A 的有效列边界如下。表中编号均指当前注册中的源列，保留其既有名称、方向、分母和窗口；完整列名以逐列 CSV 为准。

| 范围 | 列登记 |
| --- | --- |
| 直接消费者 | f38、f41、f43_qdformal_c、f51，双向共 8 列 |
| union、族及状态传播 | f54–f85、f87–f98，双向共 88 列，含 f54 union、f55 breadth 及后续状态投影 |
| 目的与后续传播 | f100、f101、f103、f106–f108、f118–f119、f121–f133、f135，双向共 44 列 |
| 有方向约束的传播 | f110、f114 仅 buy；f111、f115 仅 sell，共 4 列 |
| 合计 | 144 列；eventmatch 列和上述反方向结构性零列不改身份 |

C 的 20 个有效列为 dm01_exact、dm02_confirmed、dm05_lot_floor、dm06_soft_under、dm07_fresh_match、dm08_adaptive_repeat、dm09_two_level、dm10_excess_cancel、dm11_recent、dm12_persistent，各含 buy/sell。dm03_price_room_buy/sell、dm04_price_cap_buy/sell 随 DM 合同升级身份，但继续禁用，未进入有效候选和本轮 352 个源列。登记证据见 [registry.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/registry.json)。

函数级复用决定及资源预算见 [实施计划](../../PLAN/2026-10-21-open5m-queue-f16-dm-implementation.md)。未修改回放目录、`event_prestate*.py`、BBO 匹配算法或公开输入替换层。六核采集仍不读取排队稀释或 DM 分母，未出现与 W0 矛盾的调用链。

**W2：沪市 f16。**

从 `22c9078e6e3d17680ec0e131444dd7c2fac66033` 起，公开输入的 queueimp_same、frontkeep 不再要求新单挂出。即成交新单的前排量为零，同价判断使用最深成交价 pX 与旧单价格比较。`priorityworse` 的挂单约束保持原合同；priceprio 也未改。对应沪市源列、经 union 传播的列和 p105 等上游依赖均更新注册元数据。

全市场中，两个沪市版本的 priceprio、priorityworse 与 r2 各自保存值逐位一致，共 23,104 个股票—列—版本检查。证据见 [f16-stable-components.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/f16-stable-components.json)。

**W3：测试、三股双扰动与 p03 冒烟。**

wenjie 的 guarded 测试覆盖排队数组/标量/liquidity 投影、全成/部分成/无成交合成场景、显式历史口径、DM 经济域、f16 即成交新单、结构参数身份和公开输入注册，共 **98 passed，11 warnings，3.05 秒**。9 条为合成用例中布尔映射 fillna 的 Pandas FutureWarning，2 条为既有非法时间验证用例的格式告警；无失败。完整命令及 guard 见 [final-tests-guard.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/final-tests-guard.json)，输出见 [final-tests.log](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/final-tests.log)。

300577、000725、000001 的原始隐藏字段分别替换为 `(0, M)` 和 `(-987654321, UNPUBLISHED)` 两组值。公开输入投影一致；A 的全部市场冲击列一致；B 在真实候选上的同价、前排量和改善比原语一致。px、act 均通过。这里只核验本轮变更涉及的路径，不宣称新增了一次全市场最终因子扰动证明；未为扰动增加引擎遍数。逐项记录见 [summary.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/summary.json)。

p03 在同三股、同日使用结构消费者参数入口及 `liquidity_only=True` 的正式公共路径：

| 股票 | 正耗尽样本数 | 正样本中位数 | 进场即全成订单数 | 其中排队冲击候选数 |
| --- | ---: | ---: | ---: | ---: |
| 000001 | 3,698 | 9,900 | 1,469 | 0 |
| 000725 | 298,717 | 171,000 | 118,673 | 0 |
| 300577 | 197 | 2,000 | 110 | 0 |

本次 `theta_wall=1.9476383052001007`、`theta_events=24785.500802472394` 是结构消费者的既有默认参数，用于冒烟；上表中位数是样本统计，不是新冻结参数。没有运行 601 日结构采集或冻结。完整结果见 [p03.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/p03.json)。

**W4：全市场固定答案对照。**

全部比较直接使用本次三遍结果及 r2 保存向量，没有重跑原生历史默认、W7 或旧 v3。有限浮点按 uint64 位模式比较，双方 NaN 视为一致。

| 检查 | 范围 | 结果 |
| --- | --- | --- |
| 不受 A/C 影响的深市列 vs r2 native | 188 列 × 2,888 股 | 全部逐位一致 |
| A 的深市列 vs r2 W7 余量敏感性向量 | 144 列 × 2,888 股 | 全部逐位一致 |
| C 的深市 DM vs 统一域答案 | 20 列，指定 16 股；其余股票 vs r2 native | 全部逐位一致 |
| 第 1、2 类沪深一致性 | 86 列 × 2,888 股 × px/act | 496,736 项全部逐位一致 |
| 数据合同 | v6，显式排除 302132 | 2,888 股可用，无新增拒绝 |

三类深市检查合计覆盖全部 352 列、1,016,576 个股票—列值。A 的 144 列均有真实数值变化；C 的 20 列均有真实变化，但单列受影响股票数为 2–8 只。原来的 8 股 DM 差异消失，未把 16 股参考集合误报成 16 股都发生数值变化。零差异清单见 [mismatches.csv](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/mismatches.csv)，深市新旧变化统计见 [native-reference-comparisons.csv](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/native-reference-comparisons.csv)。

沪市两个 f16 同价分量与深市新默认的订单级差异如下；px、act 的归因计数相同。每笔变化按首个命中的原因归类，两个分量分别计数，不能相加后称为独立订单数。

| 分量 | pX / 原委托价使同价判定不同 | 一侧缺少对应撤单候选 | 已保存候选量相同但最终分数不同 |
| --- | ---: | ---: | ---: |
| queueimp_same | 2,799 | 1,891 | 2 |
| frontkeep | 848 | 754 | 0 |

第一桶直接确认最深成交价与原委托价造成的同价谓词差异。第二桶表示公开域与原生域的一侧没有对应撤单候选，不能强行归为 pX。最后 2 笔在已保存的候选价格、前排量、基础边分数层未发现差异，保守保留为“后续匹配/可观测性归约”桶，绝对分数差合计 `0.6416531932367244`。代码中的 `_matched_pair_output` 将边分数同时回填撤单端和重挂端，再按订单取最大值；本次诊断按撤单端索引，不能完整解释同一订单作为前一条边重挂端的贡献。因此这 2 笔只定位到最终双端归约层，现有汇总证据不能再细分，不声称已找到唯一根因，也不据此修改引擎算法。证据见 [f16-attribution.csv](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/f16-attribution.csv) 和 [formal_scorers.py](../../因子/algobench/src/algobench/formal_scorers.py)。

A 的全部 144 列、两个沪市版本的相对差、受影响比例和截面秩相关，逐列列于 [source-comparisons.csv](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/source-comparisons.csv)。相对差定义为 `|沪市−深市| / max(|深市|, s)`，s 为深市有限绝对值中位数；s 为零时改用正绝对值中位数，全零时取 1。受影响比例按逐位不等计数。示例：

| 源列（buy） | 版本 | 相对差中位数 | P99 | 最大值 | 受影响占比 | 截面秩相关 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| f38_adaptive_c | px | 0.374659 | 1.830726 | 7.903368 | 97.3684% | 0.979706 |
| f38_adaptive_c | act | 0.402714 | 1.886767 | 7.903378 | 97.6108% | 0.980480 |
| f43_qdformal_c | px / act | 0 | 0.058780 | 0.348611 | 31.5443% | 0.999916 |
| f100_maker_depletion_refill | px / act | 0.040852 | 0.178127 | 0.382429 | 98.4765% | 0.995957 |

union A 按共同公开订单域对齐，共 14,079,004 笔订单。相关为订单级 Pearson；族赢家按 L/P/C/R 的最大分数取族，全零为无赢家。

| 比较 | 本轮订单相关 | 本轮族赢家变化 | r2 订单相关 | r2 族赢家变化 |
| --- | ---: | ---: | ---: | ---: |
| U_A_px vs 深市新默认 | 0.9127681310 | 2,458,758 / 17.4640053% | 约 0.912874 | 约 17.6178% |
| U_A_act vs 深市新默认 | 0.9125219777 | 2,463,776 / 17.4996470% | 约 0.912637 | 约 17.6494% |

与 r2 的约 0.913、17.6% 相比，相关基本持平、略降，族赢家变化比例小幅下降；不能把新定义解读为已经消除了跨市场 union 差异。

已更新 [逐列 CSV](2026-10-21-sse-visible-v3-columns.csv) 和 [替换规则 CSV](2026-10-21-sse-visible-v3-substitution-rules.csv)，保留六位股票代码、当前注册身份、验收范围、新默认提交和生产参数准入说明。

**W5：其余挂单条件复核，仅报告。**

占比使用 W4 native 同一遍产生的订单分数及目的分支贡献，分子为 `initial_quantity>0 且从未挂出` 的订单贡献之和，分母为同一分支全部订单贡献之和；不是订单数量比例，也不是收益解释比例。通常订单域 14,079,004 笔，其中即成交未挂出 4,292,553 笔；f132 采用既有 refill/withdrawal 联合域，分别为 13,626,908 和 4,170,807 笔。没有为 W5 增加引擎或回放。

| 因子 | 原设计原文与测量对象 | 即成交未挂出贡献占比 | 建议 |
| --- | --- | ---: | --- |
| f13_refresh | “它捕捉同价格替换，可能是数量调整、刷新暴露量或某种防御性动作。”同价替换是主条件，文字兼含暴露量刷新，语义有边界。 | 1.3054932% | 保守按报价刷新解释；如未来收紧，要求作为刷新结果的新单实际挂出，单独版本化。 |
| f33_bbofollow | “每次撤单重挂后，新价格与新的本方最优价保持稳定相对距离”；原文称“动态维护目标报价位置”。 | 4.9766416% | 测挂出的目标报价，建议后续对新单加入实际挂出条件。 |
| f40_iceberg | “订单成交后，很快出现同方向、同价或近价、相似数量的新订单，反复补充显示量”。 | 21.2715879% | 旧单成交可作触发；补量新单应有显示量。后续独立定义审议，不在本轮修改。 |
| f42 own targetrepair | “在目标价格层重新部署。”测目标报价修复。 | 10.5832298% | 重新部署的结果应实际挂出，建议后续独立版本收紧。 |
| f42 opp targetrepair | 同上，测对手方向目标报价修复。 | 10.9744133% | 同上。 |
| f99 / p02 | “补量/冰山式供给”，设计式为 Refresh × passive。 | 0% | 既有被动供给门槛与设计一致，保持。 |
| f100 / p03 | “深度耗尽后补单”，设计式为 Refresh × passive × Trigger。 | 0% | 既有挂出补深度分支与设计一致；A 只改变耗尽触发及其参数身份。 |
| f104 / p07 | “刷新陈旧报价”，取 f13/f33/f42own/f42opp 的最大刷新贡献再乘陈旧性。 | 10.8313275% | 设计对象是报价；若收紧，应协调其上游刷新分支并独立版本化。 |
| f132 补量部分 | p35 refill-minus-withdrawal 中的 p03 补量贡献；不是用净值当分母。 | 0% | 保持实际挂出补深度合同；本轮未改补量门槛。 |

f13/f33/f40/f42 引文分别来自 [最初构建因子](../../PLAN/最初构建因子.md) 的对应设计段；f99/f100/f104 引文及 p02/p03/p07 设计式来自 [批量构建实施计划 §8.2](../../PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md)。f132 的组件映射见 [raw bank v5](../../PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml) 的 p35。分数及分母明细见 [native-immediate-contributions.csv](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/native-immediate-contributions.csv)。本轮没有把 B 的专门决定推广到这些因子。

**计算安排、实际成本与限制。**

三遍是三个独立进程任务，不是一个进程顺序跑完一股；同股共享一次准备的回放和公开输入。使用 16 worker、`cpu.max=1600000 100000`、`memory.max=100G`、swap=0，全部通过 `run_guarded.py`。全部股票一次性进入全市场队列，没有代表股阶段。排序读取 r2 已测单股各版本 CPU，先提交重股准备，再在同股按版本成本降序派发。

必须说明实际顺序与用户要求的差别：准备过程异步，轻股先准备完就先开始引擎。因此“000725 等最重引擎最先开始”没有严格实现，不能把“先提交重股准备”写成“重股引擎先启动”。续跑记录中 300083 的引擎约第 39.56 秒开始，000725 三遍约第 101.80–101.97 秒开始。这里保留真实执行记录，不以额外全市场重跑补造顺序证据。恢复结果的相对秒数属于各自执行时钟，不能跨批次混排；[execution-clock-index.csv](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/execution-clock-index.csv) 给出全部任务的执行批次，[dispatch-order.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/dispatch-order.json) 给出各批次前 16 个任务。`performance.json` 原先按混合相对秒数选出的 first_16 仅为原始导出字段，启动顺序以这份分批证据为准。

| 计量范围 | 墙钟 / CPU | 核利用率或解释 |
| --- | --- | --- |
| 完成全部剩余任务的脚本阶段 | 1,048.567 秒 / 17.476 分钟 | 结束于向持久结果发布之前；含恢复已有结果 |
| 同阶段计算池 | 墙钟 1,011.695 秒，CPU 16,151.819 秒 | 平均 15.9645 核 |
| 同阶段完整 guard | 墙钟 1,148.636 秒，CPU 16,198.216 秒 | 平均 14.1021 核；含启动、持久化和最终比较；峰值 65.70 GiB |
| 计算池最后 300 秒 | 平均 15.9835 核 | 16 核配额的 99.8971%；窗口截止于计算池结束，不冒称包含最终 S3 发布 |
| 全部 8,664 个成功引擎 | CPU 14,606.850 秒 | 包含恢复使用的已完成任务，未重复成功引擎 |
| 全部成功单遍任务包装 | CPU 16,030.250 秒 | 含加载、诊断和同遍 W3/W5 等包装；与引擎 CPU 嵌套，不相加 |
| 已有 cgroup 计数的市场尝试 | CPU 至少 25,851.566 秒 | 含失败和中断开销；两次 SIGTERM scope 计数缺失，不能作为精确总 CPU |
| 从首次市场启动到三遍结果完整保存 | 约 55.995 分钟 | 北京时间 21:39:29–22:35:28，包含中断、修复间隔和续跑；随后只读保存结果完成对照 |

000725 三个引擎任务同股并行，开始时间相差不足 0.17 秒：

| 版本 | 引擎墙钟秒 | 引擎 CPU 秒 | 包装任务墙钟秒 | 包装任务结束于续跑第几秒 |
| --- | ---: | ---: | ---: | ---: |
| native | 578.249 | 577.254 | 588.206 | 690.011 |
| px | 685.984 | 685.119 | 689.811 | 791.615 |
| act | 687.576 | 686.659 | 691.480 | 793.453 |

000725 最慢一遍在脚本阶段结束前约 255 秒完成，结合计算池尾部采样，没有出现只剩它而大量空核的尾部。全部单遍计时见 [engine-timing.csv](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/engine-timing.csv)，资源采样和范围定义见 [performance.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/performance.json)、[resources.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/resources.json)。

实际成本明显超过预估，主要已确认开销如下：

- 初期准备/序列化和恢复身份核验发生中断；一次类型归一化错误发生于引擎启动前。其可测 guard CPU 为 192.313 秒。另两次主动 SIGTERM 的 guard 未留下 cgroup 终值，CPU 不可恢复；不能填零，也不能声称获得本轮所有尝试的精确总 CPU。
- 一次市场 scope 达到 100 GiB guard 上限后退出 137，计 CPU 9,461.037 秒、墙钟 947.120 秒；其中 system CPU 5,159.755 秒。`memory.events.max=1`，无 OOM kill、无 swap。共享大输入在并行任务中的驻留和复制造成了额外内存及系统开销。
- 每个引擎只加载本版本输入、压缩三股扰动留存、任务结束释放分配器内存后，续跑峰值降到 65.70 GiB。恢复沿用 279 个已完成引擎结果，再完成 8,385 个；成功结果总数严格为 8,664。前期被中断的未完成尝试仍产生开销，不能说整个任务只有 8,664 次引擎启动尝试。恢复身份的数值 AST 等价、同源缓存/参数/v6/列集核验见 [resume-equivalence.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/resume-equivalence.json)。
- 三遍数值保存后，注册清单漏登记 f135 使自动汇总报差；修正为完整 144 列后，只重读保存向量，固定答案对照归零，没有重跑引擎。导出阶段另有一次缺失 CPU 计数求和错误，同样只修复汇总。相关退出码保留于 performance/execution 证据，不把退出 1 的原始 guard 改写为成功。
- 成功引擎 CPU 14,606.850 秒本身比 r2 的 10,849.385 秒约高 34.6%。本次包含新增同遍诊断、不同并行内存负载和输入布局，缺少逐项独立剖析，不能把全部增加归因于 A/B/C 数值公式。没有设速度门，也没有为速度比较另跑引擎。

**代码、参数、输入和回放身份。**

| 项目 | 当前现场证据 |
| --- | --- |
| A/C 数值起点 | `442d132265af2e4d2cf642b6b5123f87f9b0ca35` |
| B 数值起点 | `22c9078e6e3d17680ec0e131444dd7c2fac66033` |
| 已保存引擎执行代码 | 279 遍为 `a3c152b7`；8,385 遍为 `bd2f6d54c494e5bfd6e6b2420b0c4fa9b83c822a`，数值等价核验后复用 |
| 完整 A 注册 | `ec7d8c0c`，包含 f135；排除不消费稀释强度的 eventmatch 和结构性零方向 |
| 收尾源码 | `ec898efe13ab23aadde71c4ef85a0033452cf25b` |
| 数值 scientific source SHA-256 | `cb99ab446fa3b50c28f718c24c8f26df807fa97bbf9e98855658d128bc3ba865`（bd2 保存身份） |
| 固定回放 | `szse-matching-episodes-v6`；observable immediate residual、limit terminal price、post-event hold；fix_a/fix_c=true |
| 固定参数 | R19 `runtime_parameters.json`；SHA-256 `d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc`，只作定义验收 |
| r2 保存向量 | `sse-visible-substitution-acceptance-r2-20261021/full.json.gz`；SHA-256 `8174191bef582f9894c1192992a3ac54b2ff13f232ed8fcd825498158e1f777b` |
| 本轮规范结果头 | `market/full.json.gz`；SHA-256 `620cbf9350f04c0aa59dc1f67e981ae55f18a82d8891ca72480fab458d06e05d`，46 个有界分片 |
| 输入 | wenjie 已认证三表 manifest，60 个原始分片、567,670,432 字节；逐分片哈希通过，无新增 Doris 查询 |
| 执行环境 | 已认证本地 Python 3.14 venv；NumPy 2.4.6、Pandas 2.3.3、PyArrow 25.0.0、Numba 0.66.0、llvmlite 0.48.0 |

完整路径、包身份和缓存清单见 [execution.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/execution.json)。主会话配置与实际 turn 均核对为 `gpt-6.1-sol / xhigh`，无子代理、业务模型请求或模型研究。应用内部未提供逐调用覆盖/审计的辅助入口不在该证据证明范围，不能把默认设置称为强制白名单；见 [model-audit.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/model-audit.json)。

**存储及四项交付状态。**

持久根为 `/home/wenjie/hdd-store/outputs/sirui/open5m-queue-f16-dm-20261021`，清理回执盘点为 106 个文件、39,850,779 字节，约 38.00 MiB（不含回执自身及后续调度时钟、最终同步记录），低于 64 MiB 预算。规范三遍向量、46 个分片、分支充分统计、身份、计时、测试和异常回执保留；原始认证缓存和 r2 唯一来源保留。17 个汇总交付文件共 8,301,952 字节，下载时逐个核对 SHA-256，本地 evidence 不包含原始表、逐笔数据或订单分数长表。

只清理本任务 `/tmp/wenjie-open5m-queue-20261021`。删除前确认绝对边界、UID、无符号链接/他人文件、无本任务文件运行引用；60 个认证分片、46 个结果分片、17 个交付文件及参数哈希通过。`lsof` 其他挂载的 stat 告警逐个核对与目标目录无祖先/后代关系后留档，目标目录无打开引用。普通 `rm -r -- <确切路径>` 独立执行，无强制参数；删除后另行确认目录不存在、规范结果及交付 SHA 仍通过、本任务无运行 scope。删除 2,998 个热临时文件、649,683,054 字节；本轮没有创建 worktree。复查日 2026-11-21。证据见 [closeout-prepared.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/closeout-prepared.json)、[closeout.json](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/closeout.json)。

| 状态 | 结论 |
| --- | --- |
| 本地提交 | A/C、B、验收与注册均在本地 main，源码至 `ec898efe`；报告、证据和逐列 CSV 随本次文档交付提交。用户及其他任务的未提交文件未暂存。 |
| GitHub 推送 | 每个本任务完整改动提交前 fetch 并快进 main，分别推送并核对远端目标 SHA；源码 `ec898efe` 已确认在 origin/main。最终文档提交号由交付回复给出。 |
| wenjie 同步 | `/home/wenjie/src/sirui-quant-research` main 已快进到 `ec898efe` 后完成收尾核验；最终文档提交再快进，现场状态由交付回复给出。 |
| 业务运行 | wenjie 三遍向量、三股扰动、p03 冒烟、98 项测试和只读结果对照完成；所有固定答案对照通过。没有 IC、收益标签、模型研究、601 日结构定参或参数冻结。 |

wangly 未连接、未同步、未改动、未重启。只读取另一任务已有 [monitor-20261021T130448Z.json](2026-10-21-kernel-p75-60s-evidence/monitor-20261021T130448Z.json)：其北京时间 21:04:48 回执记录运行代码 `64bbcf065c7b10a46267d5d9c5d5ffcef2cd71ff`、六核 178/601 日、16 核/100G。它是当时的记录，不代表本报告交付时的实时进度。该任务六核完成后，结构/F40 阶段必须使用前述新 p03 定义版本。
