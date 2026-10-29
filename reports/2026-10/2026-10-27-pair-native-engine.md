# 两市场共用配对 C++ 引擎

本任务执行 [结构提速计划](../../PLAN/2026-10-27-factor-speedup.md) E0–E5。离散结果精确比较，结构改写的浮点值按第 2 节比较；同版本确定性仍逐位验收。Python 路径保留，原生开关在验收前默认关闭。本任务只跑合成数据和单股，不运行整日、速度门或正式计算。

## 版本、隔离与资源

- 起点：`a9fe7e5322bc25cf0681e7fc00ed2786488fac05`，GitHub `MengerWen/sirui-quant-research` 的 `main` 已核对。
- 本机 detached worktree：`D:\MG\pair-native-engine-20261027`，用于隔离三条线的修改与测试；成果逐项进入共享 `main` 并推送。最终清理被执行策略拦截，检出保留，详见收尾凭证。
- 服务器 detached 稀疏 worktree 均已完成验收并清理：`/tmp/wenjie-pair-engine-20261027` 最后运行版本为 `3e9448e0c71890c30562b5f93975bb8cdf4dd475`、构建 `native-build-r50`；`/tmp/wangly-pair-engine-20261027` 最后运行版本为 `80577d838029c7c779221c4c64f24714f47a8cf4`、构建 `native-build-r51`。基础检出包含 src/tests/configs/native、lowlat、snapshot、scripts、requirements 及实际导入所需的已登记证据；本线没有更新两市场线的运行目录。创建前两运行目录均干净，HEAD 分别为 `7c7ae17573ffb1ae6cab73a197b4323cf1f0ac9d` 和 `7bbddb1ba18b3ac81d9b607efd0188c7d65b2b5d`。
- 创建前 ext4 配额：wenjie 已用 6,090,224 KiB / 10,000,000 KiB，wangly 6,417,652 KiB / 10,000,000 KiB，均满足保留 3 GiB。`/tmp` 两台均为 tmpfs；代码、编译与有界比较的任务峰值预算各 1 GiB，另计入账户 128 GiB 总内存。当前 `/tmp` 共享可用分别约 367.7 GiB、327.1 GiB，不能代替账户内存限额。构建和比较日志、二进制与派生异常最多 1 GiB/账户；交付后核对引用并清理本线 worktree，持久凭证最多 64 MiB/账户，保留到集成签收后复查。
- 两台均为 GCC 15.2.0、支持 x86-64 与 SSE2。引擎统一采用 x86-64 基线，不使用本机专属指令集和 fast-math，关闭 FMA 收缩。
- 重计算和构建通过 `heavy_task` 串行；100 GiB scope、16 核账户总预算。输入只驻留公司服务器内存；持久结果只留有界派生比较、身份、计数、资源与编译凭证。
- 模型配置及当前 `turn_context` 已核对为 `gpt-6.1-sol / xhigh`。本任务没有译文请求。

## E1：共用容差比较器

### 开发前复用评核

| 现有入口 | 契约与证据 | 决定 |
|---|---|---|
| `scripts/compare_production_pair_stock.py::table_bit_comparison` | Arrow schema、行数、null mask、嵌套 ID 列精确检查；`scripts/tests/test_factor_speed_gate.py` 覆盖分块、字典、股内行序和精度 | 保留原逐位入口。新增包内比较器复用 schema 与分块读取方式，加入浮点容差及完整差异列表。 |
| `formal_exactness.py::canonical_table_frame` | 保留 pandas metadata 声明的 dtype；`test_formal_exactness.py` 覆盖 nullable 整数、分类、字符串和嵌套数组 | 直接复用 Arrow → pandas 规范读取；另保留 Arrow null 与有效 NaN 的区别。 |
| `formal_exactness.py::frame_exactness_identity` / `_canonical_cell` | 值、dtype、缺失身份；嵌套 ID、超 2^53 整数、正负零可辨 | 复用离散列身份与递归精确值编码，不以浮点哈希作为跨版本容差门。 |

比较器默认保留行序；只有调用者明确声明行序无契约、提供完整唯一行键时才按键对齐。浮点存储的计数、判定和选择列由调用者列入 `discrete_columns`，行键始终精确比较。`m` 使用两侧该列有限非零绝对值合并后的中位数，保证比较左右对称；这一定义随比较报告记录。浮点计算按比例缩放后做差，避免极大有限值减法溢出。

边界证据必须给出两侧决定量、边界量或次优量、量级中位数和并列比较键。比较器核对两侧距边界均满足容差，列出该行全部下游变化。边界翻转保留 `passed=false`、`status=review_required`，交用户审；缺失状态、dtype 和行集合变化不归为边界翻转。

### 里程碑状态

比较器实现位于 `因子/algobench/src/algobench/formal_tolerance.py`。包内入口为 `frame_tolerance_comparison`、`table_tolerance_comparison` 和 `DecisionBoundary`；文件入口为 `scripts/compare_factor_tolerance.py`，支持 Parquet、Arrow IPC file/stream。CLI 返回码：通过为 0、缺陷为 1、边界待审为 2；输出使用新文件，不覆盖旧比较凭证。

Windows 隔离测试通过 23 项，覆盖比较器、文件入口和现行速度门比较行为，测试本身 5.13 秒；控制器 6.46 秒、退出码 0。合成 100,000 行、4 列同值比较，原逐位入口 CPU 0.015625 秒 / 墙钟 0.006704 秒，共用容差入口 CPU 0.671875 秒 / 墙钟 0.815597 秒。这是单次冷入口诊断，包含身份构建开销，不是配对引擎性能结论；两者均通过。证据见 [合成比较计时](2026-10-27-pair-native-engine-evidence/e1-synthetic.json)。真实单股比较和边界审阅表见 E4；近边界不会自动放行。

上述 Windows 23 项与后续 20 项定向检查的原始 launcher/控制台记录另有[有界保留副本](2026-10-27-pair-native-engine-evidence/windows-e1-original-tests.json.gz)。它们没有捕获实际运行时的 Git SHA，版本结论以指定 commit 的 Linux guard 为准，不能补写历史执行版本。

调用示例：

```python
from algobench.formal_tolerance import frame_tolerance_comparison
result = frame_tolerance_comparison(reference, candidate,
    key_columns=("order_id",), discrete_columns=("selected",))
assert result["passed"]  # review_required 同样不会通过此门
```

实现提交：`dfb967fb3789829ff78d840a62adc095a901da8a`，已进入本机 `main` 并推送，远端已核对。

wenjie 指定提交在 `heavy_task`、16 核/100 GiB、swap 0 下通过 17 项 Linux 测试：测试 1.47 秒，命令活动墙钟 2.011535 秒，scope CPU 2.011803 秒、scope 墙钟 2.681650 秒、有效核 0.7502，内存峰值 168,038,400 字节、无 swap。测试是小规模串行比较，核利用率不代表原生重股并行表现。[guard 凭证](2026-10-27-pair-native-engine-evidence/wenjie-e1-guard-r01.json)记录实际解释器、源码版本和资源。

wangly 的真实 P75 四股已经复用该比较器完成全股对照，结果见 E4；与独立比较器单元测试的资源记录分开。

## E0：正式生产者和消费者

### 配对链路与函数级复用决定

| 模块、入口 | 输入与保留状态 | 输出、两市场配置及复用决定 |
|---|---|---|
| `formal_pairing._prepare_order_columns`、`_flatten_cancel_columns`、`_build_child_event_csr` | 生命周期、逐订单子事件；int64 身份、ns 时间、CSR 的消费量/成交计数前缀 | 逐股 `_OrderColumns`、`_CancelColumns`、CSR；两市场继续共用 Python 输入准备，不在 C++ 复制事件回放。 |
| `_encode_segments`、`_prepare_spread_lookup`、`_prepare_pair_tick_projection` | 规范事件、撤单 prestate、冻结 quote 元数据；交易区段、价差和 tick 投影 | 保留现有区段与 tick 单位合同，传只读列数组给 C++。 |
| `_iter_candidate_pair_windows`、`formal_pair_counts.complete_enumeration_counts` | 时间/seq 排序轴、同侧同区段索引；撤单连续/交错分片游标 | ns 窗口双端闭合；事件距离 `max(abs(seq差)-1,0)`；原始、基础拒绝、区段和缺失计数。完整枚举审计可用正交范围计数，不必实际扫描全部基础拒绝对。保留此计数算法及一般回退，迁移候选热循环。 |
| `_candidate_record_batch`、`_evaluate_candidate_gates_vectorized` | 撤单和后继位置；同订单排除、同侧、后继提交因果、区段、qty 两参照、普通/特殊价格通道、child CSR | 按现行优先级计数；先数量/价格，再 overlap；cancel_first 或活着/成交过的 replace_first。输出 schema v5。数量平局选 cancelled；普通 lane 可没有硬价格上限；V 证书的 marketability=1。逐项移入原生热循环，现函数留作参照。 |
| `formal_pair_stream.produce_pair_candidate_stream`、`_PairSinkDispatcher` | 逐股输入、投影列、门槛、sink；有界批、统计与事务状态 | 两市场共用生产入口；统计、begin/finish/abort 和观测性保留。当前能直接发送 `PairCandidateBatchView`，不要求编码 Arrow。原生开关接在本线入口。 |
| `CalibrationObservabilitySink`、`PairStreamSummarySink` | 通过门槛的完整边；精确身份、计数、替换订单集合、支持数组 | H2 六核观测；生产科学收据、离散指纹。保留合同与有界状态；原生只替换计算，浮点跨版本用 E1 比较。 |
| `PairScoreSignature`、`PairReductionPlan.from_parameter_specs`、`_score_view_signature_arrays`、`score_candidate_components` | sequence、数量参照、time/qty/price/marketability 的冻结尺度、幂和权重；按签名缓存 | time 为 wall/event 衰减乘积开方，qty 为 exp，price 区分 lane，再乘权重幂；单独签名 qty 门槛、display_only 保留。原生一次读取候选后处理全部签名；原标量/NumPy 路径均作参照。 |
| `LocalBestPairReducer`、`ArrayLocalBestPairReducer` | 每个撤单锚的 score/time/replacement seq/ID 与胜出行 | 先 score 降序，再绝对时间差、后继 seq、ID 升序；完全并列保留先到者；最终按旧单/撤单 seq/后继 ID 排序。数组状态和有界胜出行布局复用，选择热循环迁移。 |
| `_BoundedGroupReducer` | split/merge 锚、最多 `group_max_orders` 的局部候选、全局 first-seen 顺序 | 订单组及充分统计；两市场是否启用由冻结 plan 决定。保留排序和边界，迁移分组循环。 |
| `_BurstReducer`、`_ArrayBurstReducer` | 图节点、并查集、组件 first-seen、几何归约、方向统计 | burst 连通组件证据；不按线程完成顺序归约。以数组实现为参照，移植同一遍历和归约顺序。 |
| transform_reducers、`bind_context` | 原边、订单与撤单查表、market impact 与 depth、参数化 transform | 原生支持的 transform 批量处理；同一签名各 transform 独立错误状态、选择与输出顺序保留。Python transform 不可无声遗漏。 |
| `ResponseBatchEvaluator.evaluate`、`ResponseReductionPlan`、`ResponseArrayLocalBestReducer` | 共享来源、响应查询缓存、kernel/action/rule/output 分组、range index；每个输出的胜出边/动作 | 响应来源构造、impact/template/action 评估及局部最优；按完整 compute_group 分组，保持 tie key 和科学明细。接口保留，热评估与归约逐项原生化。 |
| `BboResponseInputs`、`BboResponseCollector`、`consume_zero_penalty_variants` | BBO 事件 ts/seq、订单生存期、pair action、公开动作、区间最大值、正边图或 support-only 状态 | own/opposite BBO 两类；沪市另有 px/act 两种公开变体，`_PublicDualVariantReducer` 共享窗口后分别收集。零惩罚 supports 和生产全局匹配均纳入，不把一种变体代替另一种。 |
| `formal_bbo_range_index.BboRangeIndex`、`formal_bbo_interval.BboIntervalAccumulator`、`BboEdgeAccumulator` | 时间桶、层次最大值和 successor 上界、事件/替换单唯一边图 | 复用已有严格正边与上界算法；原生化遍历、去重及 winner tie key。全局图是输出所需状态，受内存预算约束。 |
| `formal_structural_calibration.build_f40_candidates`、`_f40_*`、`formal_f40_candidates.linear_candidate_blocks` | 交易 episode、按侧排序的 L 单、搜索窗、价量特征与冻结尺度；首个后继 anchor | F40 正 W 边、best_W 与 wall/event/price 支持、独立匹配切片。复用 episode 准备；候选、打分和有界最佳/图状态迁移。 |
| `_f42_best_responses`、`_range_top_two_edge_indices*` | 对应事件与候选范围、响应两优、时间/seq 和稳定键 | F42 边界与 tie 选择；生产 BBO 与结构路径共用合同，保留既有参照。 |
| `_global_positive_matching_pairs`、`formal_sparse_assignment.rectangular_sparse_assignment`、BBO `.match` | 唯一正边、惩罚、节点编码、稳定独立连通图/切片 | 全局匹配节点 ID；复用现有密/稀疏算法和确定性顺序，不能以局部最佳替代全局匹配。C++ 接管同一图算法及稳定输出。 |
| `formal_parallel_production_pairs`、`formal_parallel_structural_pairs`、`formal_memory_pairs` | 旧分片、SharedCompute 预约、股内输入/有界当前运行重放 | 输入准备、资源账本和可恢复事务复用；原生并行取代复制整股的打分分片；H2/H3 的当前运行重放预算耗尽仍完整重算。 |

深市正式入口由 `formal_engine` 装配 PairReductionPlan，优化模式使用数组局部最佳和响应评估。沪市 `collect_kernels` 的 H2 使用观测 sink，`collect_structural` 的 H3 使用结构 plan、BBO support-only 和 staged F40；px/act 由 `_PublicDualVariantReducer` 或两个独立 reducer 提供。引擎线不改这两个市场装配文件；需要的配置接入写在集成需求中。

### 成本依据与优先级

001391/2024-12-30 旧单股证据版本为 `886f2a14def231e6e235b5362235da8335f56b01`：2,387,654,560 原始窗口对，694,214,003 门槛通过，692,866,228 overlap 后候选；8 个签名、11 个 transform、2 个 BBO spec、6 个 response output。该次记录的 pandas 构建/复制均为 0，不能把本任务收益归因于消除原路径上并未发生的 pandas 转换。

单核 old 总 CPU 13,527.567 秒、墙钟 13,529.968 秒；`pair_score_derive` 累计墙钟 12,573.773 秒，约占单核主体 93%，但该计时包住了 `_consume_response_sources` 中的 BBO/响应评估，不能当作单独指数打分 CPU。其余嵌套墙钟包括 score_reduce 162.727、sink_finish 106.732、summary 80.707、枚举 21.366、overlap 21.039、encode 30.578 秒。计时有嵌套，不直接相加。原始 [单股记录](2026-10-26-production-pair-sharding-evidence/stock-baseline-001391-r02.json)保留完整计数与版本。

深市 P75 日已有记录将配对全链约束在全日 CPU 的 10–15%；沪市 600584 记录为单股 CPU 22.8 秒、结构采集 18.5 秒、BBO 窗口约 8.7 秒。两个单股/阶段诊断不代表其他日期的全日比例。

沪市 PLAN 4.2 全日剖析已交付：`76aba2ab727b0eb268f237f9a6d74fd9dd791fb6`、2025-02-10，每遍 2277 股，所有股票与 Q_equity 进程覆盖。H2/H3 的配对完整边界分别为 50.906 / 89.564 CPU 秒，占函数 self 合计的 5.338% / 5.654%；两遍配对合计 140.469 秒。H3 的 `build_pairs` 324.72 秒含 `build_impacts` 139.15 秒，不能整体算配对成本。原始 [全日汇总](2026-10-27-sse-h2-h3-speed-evidence/full-day-profile-summary-r02.json)签名为 `5be6db58e0c97054a6bacd2b7d628ab1b51470bbb400381e7d7ca5217b85968a`，详细前 50 个 self 函数见市场线报告。它表明必做 C++ 引擎之外仍需市场线处理主要 CPU；不据最重股的 BBO 比例外推全日收益。

迁移按完整门槛/多签名 → BBO/响应和动作准备 → transform/局部状态 → 分组/burst/F40/匹配推进。先处理调用层对象和重复投影，再处理已经在 Numba 中的叶循环；暖态单股不替代全日排名。

深市全日剖析：`a04c1a264fc0f67befbcdccc821773cab394c1e9`、2026-03-19，覆盖 16 个股票 worker 的 2878 次调用；归属 CPU 11,952.021 秒，与 guard 差 0.42%。完整配对生产根 2,289.779 秒、F40 422.489 秒、响应模板库 103.865 秒，合计 2,816.133 秒、占 23.56%。这些是插桩诊断 CPU，不能外推无插桩速度；完整配对根包括准备和收尾，不能用 stream 本身的 1,325.029 秒替代。原始 [汇总](2026-10-27-szse-speed-gate-evidence/full-profile-p75-r03-summary.json)支持优先处理 F40 候选与匹配，其余生产覆盖范围不变。

E0 本身没有修改计算，组件前后 CPU 不适用，没有新增边界翻转；盘点与 E1 Linux 凭证提交为 `ac9664e93a31b3c34e8f6e281869366ce29562de`，已进入 main 并推送。

## E2：原生接口与资源设计

E2 设计提交为 `64f19a933c1f9e1440c60e2cf6bff1aec92394a2`，已进入 main 并推送；设计和实现均遵循用户已定的 C++ 技术路线。

输入以逐股只读列数组表示：身份/序号/ns 时间/CSR 偏移为 int64，side/type/lane/sequence 为小整数，数量、tick 投影和尺度为 float64。Python 持有 ndarray 的所有权，ctypes 的 C ABI 借用连续 buffer；普通调用保留引用到返回，逐股索引句柄则由 Python 绑定保持输入引用到句柄销毁。现有准备、回放、quote 校验与事务入口继续复用。

接口分为可单独核对的原生模块：窗口与门槛、多签名打分、局部最佳、响应/BBO、分组/burst、F40 与匹配。先让每个模块输出现行数组，用 E1 核对；再由逐股执行状态在同一个候选循环内调用它们，释放候选临时列，只保留需要的锚点、充分统计和正边图。最终 DataFrame 只在输出处生成。正边图不能用有损 cap 截断；超预算明确失败或按已经授权的 Python 回退重算，不能静默丢边。

多签名打分在一个逐候选循环中处理全部签名，共用 time/qty/price 分量；C++ 的幂、乘法及 time 开方顺序沿用 Python 参照，不把乘积改写为总指数。普通 exp 与严格正 marketability 的下溢夹紧保持各自合同。sequence 选择、display_only 和单签名 qty 门槛仍独立。初始组件核对允许输出有界 `[signature, component, row]` 数组，后续融合 reducer 后取消这些批级输出。

原生库通过独立构建脚本显式构建，沿用 AdaBoost 脚本的冻结参数、编译日志和不可覆盖 manifest 做法。统一参数为 `-O3 -std=c++20 -fPIC -shared -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off -march=x86-64 -mtune=generic -pthread`。两台服务器分别记录编译器版本、源码 SHA、命令、链接库和 `.so` SHA；运行时验证 manifest、源码、库和 ABI 一致，不在加载时联网或隐式编译。库身份通过执行 metadata 导出，市场线将它并入业务代码身份后再集成；不能仅凭 Python 文件 SHA 接纳原生运行。

执行配置为任务内 `PairNativeExecution`，默认关闭。显式启用时指定构建 manifest、原生线程上限和批工作区字节上限；缺库、坏 manifest、ABI 不符或预算不足均明确失败。Python 参照可通过关闭配置恢复，错误不会被静默吞掉。原生输出预算按行数和签名数预先计算，初始上限 256 MiB，线程工作区另计；不得同时启用旧股内分片和账本外原生并行。

股内并行按连续撤单区间拆分，列数组共享；候选顺序和状态合并按区间编号，不能按完成时刻。独立逐行打分可按连续行段分线程，局部最优按完整稳定键合并。几何和其他浮点归约保留规范输入顺序，避免线程数改变加法顺序。同版本的 1/4/8/16 线程输出逐位检查一次。新增线程只在现有 SharedCompute/ResourceLedger 取得额外 CPU 与内存预约后创建；准入失败退回单线程执行，不创建独立账本。外层仍由 heavy_task 串行调度。

这次是后端数值模块设计，已核对全局与插件技能清单，采用 `architecture-designer` 的约束/失败模式检查、`codebase-design` 的小接口和输出式测试、`domain-modeling` 的已有术语约束；没有改领域定义。视觉原型、网页、演示和艺术方向流程不用于数值引擎；设计按用户已定技术路线记录在本报告，不另建视觉交付或确认步骤。

## E3：实现与组件验收

正式入口为 `formal_pair_stream.produce_pair_candidate_stream`，由 `formal_pair_native_stream.py` 路由到 C++ `CandidateCursor` / `NativePairPlan`。每个候选只在一个 visitor 内经过门槛、分量复用、多签名、local、group、burst、transform、response 和 BBO；不生成候选数值数组、候选 Arrow 或 pandas 表。最终赢家、支持和匹配才展开为现行输出。校准直方图、离散计数、价格抽查及候选指纹在同一遍累计。

### 各 reducer 的复用、提交和 CPU

以下是开发里程碑的指定版本合成测量，比较均在计时外。不同规模、配置和边界不能相加，也不能代替 E4 真实全股 CPU。每项完整改动均已进入本机 main 并推送；相应证据绑定实际运行 commit、源码、动态库和 guard。

| 组件及实际提交 | 对照规模与边界 | Python/Numba CPU 秒 | C++ CPU 秒 | 比较与证据 |
|---|---|---:|---:|---|
| 多签名，`ba22534f` | 250,000 候选、8 签名；单线程数组入口 | 0.056246 | 0.036487 | E1 通过；[r01](2026-10-27-pair-native-engine-evidence/wangly-component-cpu-r01.json) |
| 数量/价格门槛，`bc65a6ae` | 250,000 候选，保留 40,177 | 0.026042 | 0.019928 | 计数和离散列精确；[r04](2026-10-27-pair-native-engine-evidence/wenjie-gates-cpu-r04.json) |
| 枚举到 local 的完整融合，`138ad305` | 415,798 原始、98,365 最终候选、8 签名，含准备及赢家展开 | 0.389004342 | 0.025952896 | E1 通过；[r16](2026-10-27-pair-native-engine-evidence/wangly-fused-local-cpu-r16.json) |
| split/merge 融合，`daded264` | 同规模、8 签名加 3 组，含最终展开 | 0.152012681 | 0.060027409 | E1 通过；[r17](2026-10-27-pair-native-engine-evidence/wenjie-fused-groups-r17.json) |
| burst 融合，`79cad60a` | 同规模、8 签名加 4 组 | 0.132959305 | 0.032410267 | 最大相对误差 1.52e-16，离散相同；[r18](2026-10-27-pair-native-engine-evidence/wenjie-fused-burst-r18.json) |
| 六类标准 transform，`1a11a505` | 同规模，含逐股投影及赢家展开 | 0.194235262 | 0.021169266 | 最大相对误差 1.68e-16，离散相同；[r19](2026-10-27-pair-native-engine-evidence/wenjie-fused-transforms-r19.json) |
| 正式 impact response，`939901d9` | 72,607 原始、16,530 最终候选、5 共用计算组 | 0.839083419 | 0.021970367 | E1 通过；[r22](2026-10-27-pair-native-engine-evidence/wenjie-fused-response-r22.json) |
| BBO 零罚支持融合，`3de3bc86` | 16,530 最终候选、256 事件，含收尾 | 0.013911705 | 0.004895833 | E1 通过；[r25](2026-10-27-pair-native-engine-evidence/wenjie-fused-bbo-r25.json) |
| BBO 完整图和匹配，同上 | 同输入，λ=0.001；2996 正候选，2749 拒绝，247 唯一边 | 0.017366052 | 0.007050232 | 最大相对误差 2.10e-17，离散相同；[r25](2026-10-27-pair-native-engine-evidence/wenjie-fused-bbo-matching-r25.json) |
| legacy queue 融合，`632bb243` | 98,365 最终候选、2 transform | 0.154113661 | 0.027142608 | 分数和离散结果精确；[r26](2026-10-27-pair-native-engine-evidence/wenjie-fused-legacy-r26.json) |
| F40 候选权重，`b2e2a7fe` | 1,000,000 候选 | 0.039304 | 0.015354 | E1 通过；[r05](2026-10-27-pair-native-engine-evidence/wenjie-f40-cpu-r05.json) |
| 矩形稀疏匹配，`151ab8dc` | 221,594 唯一边、500 左节点、2000 真实右节点，含 dummy 与包装 | 0.000813363 | 0.000733583 | 与现行 Python/Numba 和 SciPy 边身份一致；[r06](2026-10-27-pair-native-engine-evidence/wenjie-matching-cpu-r06.json) |
| F42 区间前两名，`91e66628` | 250,000 区间、65,536 点 | 0.048864717 | 0.019084866 | 两名赢家 int64 精确；[r27](2026-10-27-pair-native-engine-evidence/wenjie-f42-interval-r27.json) |

各组件源码、库 SHA、最大误差及全部列比较保留在链接 JSON 和相应 build/guard 中，上述合成样本无离散边界翻转。

函数级实现继续复用 E0 的输入准备和输出合同：group 使用相同 top-k 和 first-seen ordinal；burst 使用相同节点编号、并查集和固定归约次序；六类 transform 的逐股 lookup 复用现有函数；response 借用现行 weighted/RMQ、dense/sparse 强度与触发 CSR，候选内完成动作、规则与赢家；legacy queue 复用原事件投影、两优排除与乘法次序。F40 保留 episode 准备和切片，C++ 接管候选权重及同一稀疏匹配算法；小型密集 SciPy 匹配继续复用。SciPy 来源和许可同时在源码及构建 notice 中保留。

候选统计和校准状态提交为 `dea6b622`；正式融合路由为 `00fbf530` / `56763b7c`；固定逻辑分区为 `bc147435`；沪市六核与双变体适配为 `719a2cae`。summary/audit 没有单独隔离的可靠 CPU 测量，其成本计入完整配对；不把缺失的组件计时写为零。执行计数如批次、缓存命中、窗口准备和候选物化按实际算法记录，与科学候选/门槛/匹配计数分开。

H2 的 `CalibrationObservabilitySink`、`PairStreamSummarySink`、`SpecialGapSink` 与 H3 `_PublicDualVariantReducer` 已进入正式路由；px/act 共享几何并分别保留支持。归档全候选 sink、全候选内存 sink 和可选当前运行候选 replay 不支持无数组融合，会明确拒绝；这些配置须显式走 Python。当前正式 H2/H3 默认调用没有请求该 replay，不将可选存档能力写成已提供。

当前 v3 范围的 `excluded_computation.historical_baselines` 包含 f50，v7 registry 没有 `unexpected_response`；历史 Python 分支保留，不进入本次正式 native plan。21 模板的 `score_response_factor_bank` / `_score_response_factor_bank_indexed_kernel` 已共用一次 Numba 扫描，继续复用。它消费归约后的动作和事件；P75 剖析为 103.865 / 11,952.021 CPU 秒，约 0.87%。配对动作输入和 F42 查询已原生化，模板输出随正式单股和下游归因验收。

### 固定分区、完整图和内存

达到 `minimum_parallel_rows` 时固定分为 16 个连续撤单逻辑分区，否则固定为 1 个。逻辑分区和数学归约次序不随工作线程数改变；线程数仅控制同时执行多少分区。额外线程和每线程状态通过同一 SharedCompute/ResourceLedger 预约，拿不到槽位就按相同分区顺序执行。父任务须另行预约输入、根状态、一个活动分区与收尾，不能只计额外线程内存。

完整图长尾启用 `partition_graph_bytes` 后，分区图达到限额就续接扫描，把全部唯一正边归并到股级 C++ 图。没有抽样、剪枝或有损 cap。局部赢家、group、burst、response、科学计数与审计一直累计；其余状态仅在逻辑分区结束后按固定顺序归并。来源用“逻辑分区起点、分区内 ordinal”精确比较，全分区结束后按实际来源数补齐全股 ordinal；候选指纹按已输出偏移续写。分块大小和线程完成顺序不改变最终来源。

现行单股重股验收配置：native 状态总额 80 GiB、根状态 32 GiB、每活动分区 3 GiB、收尾 40 GiB、临时工作区 8 GiB；父任务预约 48 GiB，共享账本 96 GiB。分区图续接限额为 300059 的 128 MiB、001391 的 512 MiB；较大图批次减少重复归并，仍受每分区 3 GiB 总状态保护，不改变数学选择。100 GiB / swap 0 guard 不变。001391 r50 使用 512 MiB 工作区和 128 MiB 图批次，实际配置与失败状态保留。普通验收为 native 64 GiB、工作区 512 MiB、父任务 28 GiB。生产默认仍为关闭、单线程、8 GiB 状态和 256 MiB 工作区，不能把验收的重股配置当成默认值。

BBO 零罚支持保存有界的 `(old_position, action_ts, action_seq)` 摘要；只有可证明不改善最大值且不下溢时省去窗口乘法，完整图及非零罚不使用该摘要。完整图转交直接写入已准入 NumPy 输出，避免复制一份同尺寸的中间图。分配、扩容和临时共存均检查上限；超限停止该次计算，不丢边。

两台固定分区定向检查各 57 项通过，覆盖 1/4/8/16 线程，最终列式输出字节一致；r50 完整图续接、来源 ordinal、指纹、正式流和 BBO 相关 23 项通过。实际重股核利用率、吞吐、CPU 与峰值必须看 E4，不能用线程请求数或小样本核数代替。

## E4：真实单股

### 范围和证据

深市复用当前 `FormalPanelConsumer`、冻结 T1 runtime、v3 精确范围和 v7 registry，按运行包内容 SHA 选取已登记文件，查询前完成两种模式预检。每股同一份 RAM 输入先走 Python 再走 native。结果比较覆盖正式老库行与全部配对 reducer；深市线拥有的附加取消/深度来源和全部 344 列整日集成不由本任务替代。

沪市复用 `build_public_input`、`collect_kernels`、`collect_structural`、`SpecialGapSink`、现有 `read_day` 与已认证的完整 Q_equity 派生索引。H2/H3 各自构建投影，H3 同时核对 px/act。工程尺度只作为两条实现一致的单股输入，来源 p75-r01 文件 SHA 为 `4856863f8fdc851a7a3dea437b5868badbfb208f1796f9f098f092fa38eaf947`，没有定参或登记修改。

每账户代码、构建、热派生文件预算合计 1 GiB，其中单股派生最多 768 MiB；最终凭证最多 64 MiB。原始行情、可还原行情的输入与完整候选图均不落盘。完整模式结束后保存一行聚合、计数、计时、runtime SHA 与文件 SHA；配对阶段结束另存计数和计时检查点。失败结果列出实际完成阶段。

### 深市 P75 四只重股

r51 代码为 `d20513e90f0b8df7529f4842d8e9c632d9dd4710`，已在 main 和 GitHub 核对。300164、000988、002565 是 P75 shared 边界前三，另含全股重股 300502，日期均为 2026-03-19。

| 股票 | 配对 CPU，Python/native 秒 | 配对墙钟，Python/native 秒 | 响应翻转 | BBO 改变边/来源行 | 正式超限列 | 正式最大相对变化 |
|---|---:|---:|---:|---:|---:|---:|
| 000988 | 13.590 / 19.831 | 13.593 / 6.189 | 1477 | 1606 | 134 | 0.00176460 |
| 002565 | 12.644 / 15.947 | 12.646 / 6.353 | 898 | 346 | 134 | 0.00122997 |
| 300502 | 10.830 / 12.466 | 10.834 / 4.212 | 1614 | 2760 | 134 | 0.00266107 |
| 300164 | 17.820 / 21.390 | 17.822 / 13.681 | 631 | 698 | 131 | 0.00566631 |

全部科学候选计数、基础 local、group、burst 和标准 transform 通过 E1。响应四分数、两份完整 BBO 图、两个匹配解的交叉目标及共同边来源均无未分类缺陷。共同边来源改变分别为 102、18、238、14 例，全部是两侧容差内的近并列。BBO 表同时列换出和换入行，不能把行数当作独立决策数。离散翻转仍为 `review_required`，不自动放行。

逐例表位于证据目录 `review-<code>-r51/response.csv`、`bbo.csv`、`formal.csv`，保留新旧 ID、两侧分数和分差、并列键及下游变化。manifest 记录原文 SHA、参数定义、版本和每张表 SHA。导出入口 `scripts/export_pair_native_review.py` 支持完整图及选中匹配。原始 JSON 的压缩、解压和导出回读均已核对。[证据清单](2026-10-27-pair-native-engine-evidence/wangly-e4-export-r52.json)。

300164 用 Python 选择的 response/BBO 结果替换 native 对应结果，再只运行现有评分器，正式输出全部通过 E1，131 列超限均消失；归因 CPU 11.159 秒、墙钟 10.959 秒。这证明该股的正式变化由这两类近并列选择引起；未执行的其他股归因不写成已通过。

配对 CPU 在这四股增加约 15%–46%，墙钟缩短。000988 的 16 分区扫描累计约 15 CPU 秒、BBO 收尾 2.13 秒，300164 BBO 收尾 9.71 秒。收益受图状态与匹配收尾限制，后续集成仍需总 CPU 验收，不能以墙钟代替。

按完整配对 CPU/墙钟计算，000988、002565、300502、300164 的平均有效核为 3.204、2.510、2.959、1.564，占 16 核的 20.03%、15.69%、18.50%、9.77%；原始窗口吞吐分别为 339.68、562.30、250.57、231.84 万位置/秒。它们含准备、根图归并与匹配收尾，不能把请求 16 线程写成全阶段满核。小股内的串行收尾仍明显，市场线可用股间并行填补，但集成后的账户总量尚未测量。

### 沪市 P75 三只重股

600584、600667、600206 / 2026-06-30 在 r62、代码 `d668d7a6fac73110c94a6fad4d0669ade2d6d2b3` 的最终 C++ 源码上完成复测，H2 六核及 H3 px/act 全部通过，无离散翻转。已核对候选计数、summary、special-gap、逐事件 BBO 支持、压缩支持与权重、F40 紧凑事实和 lineage。[原文清单](2026-10-27-pair-native-engine-evidence/wenjie-export-r65.json)。

| 股票 | H2 配对 CPU，Python/native 秒 | H3 配对 CPU，Python/native 秒 | H3 配对墙钟，Python/native 秒 |
|---|---:|---:|---:|
| 600584 | 5.080 / 4.718 | 15.091 / 18.919 | 15.094 / 1.767 |
| 600667 | 2.145 / 2.510 | 6.113 / 7.950 | 6.114 / 0.841 |
| 600206 | 3.352 / 3.464 | 9.731 / 13.196 | 9.732 / 1.722 |

H3 整体采集 CPU，Python/native 分别为 17.110/22.732、8.552/11.348、11.963/16.456 秒；整体采集墙钟为 17.113/5.580、8.553/4.240、11.964/4.983 秒。H3 配对 CPU 增加约 25%–36%，没有达到总 CPU 提速目标。

600584、600667、600206 的 H2/H3 配对平均有效核分别为 9.643/10.708、8.942/9.454、8.548/7.661；H2 占 16 核的 53.43%–60.27%，H3 为 47.88%–66.93%。相同原始窗口数为 78,249,935、58,065,554、67,489,229，H2 吞吐 1.60/2.07/1.67 亿位置/秒，H3 为 4,428.98/6,905.33/3,918.25 万位置/秒。两种阶段消费项不同，吞吐不能交叉比较。

支持使用 `stock_support_tolerance_comparison` 核对 `reduce_stock_day` 的等权游程编码：权重必须逐位等于整数次数乘 1/N，总次数等于 eligible_observations；按共同观察序位比较并使用按次数加权的 pooled median，不展开全部样本。一般层级权重不能反推次数，会拒绝。普通表格比较器的行集、dtype 和缺失合同不放宽；该入口处理的是同一观察分布在 1 ulp 附近的游程拆分/合并。

### 300059 和 001391 完整图长尾

300059/2024-10-10 的 r53 完整对照已完成，运行代码 `1ded6b790d39fa820db0201d740775b1ef4e4b79`。当前 Python 全股 CPU/墙钟为 1,768.298/1,768.226 秒，native 为 1,614.197/751.982 秒；配对 CPU 为 1,577.281/1,434.555 秒，配对墙钟为 1,577.474/572.476 秒。配对 CPU 降低约 9.05%，全股 CPU 降低约 8.71%。双路径 scope 峰值 55,608,643,584 字节、swap 0，包含仍保留的 Python 参照，不能当作独立 native 生产峰值；Python 阶段峰值 30,894,804,992 字节。原始候选 1,532,664,339、基础门槛后 62,319,479、完整门槛后 62,048,820，全部精确相同。当前 Python 聚合行 SHA 为 `5ba43fb97f04350e0b1cf490b1a341f2c520fcdfecdeac3c94c74cd8b9407a35`，与 r49 的当前代码参照相同，没有使用旧代码历史参照。[原文及 guard 清单](2026-10-27-pair-native-engine-evidence/wangly-e4-export-r59.json)。

300059 的 11,325 处响应翻转、3,449 行 BBO 边/来源变化均为容差内近并列；r58 在相同输入身份上补核 125 处共同边来源四分数，全部通过边界条件，没有未分类缺陷。正式 278 列输出中 139 列超过容差，最大相对变化 0.000422296557；替换成 Python 的响应/BBO 选择后，全部正式列通过 E1。完整结果仍为 `review_required`。[来源补核清单](2026-10-27-pair-native-engine-evidence/wangly-e4-export-r60.json)、[逐例审阅表](2026-10-27-pair-native-engine-evidence/review-300059-r60/manifest.json)。16 个分区实际均运行；最大分区状态 1,109,908,005 字节，4,659 次图续接/扫描，驱动 CPU 343.564 秒，根图归并仍是重要串行成本。

300059 完整配对平均有效核 2.506，占 16 核的 15.66%，原始窗口吞吐 267.73 万位置/秒；整个 native 单股平均约 2.147 核。原生扫描借用账本中的 CPU 槽运行，但完整图归并、收尾和其余 Python 阶段限制了实际利用率。

001391/2024-12-30 的 r50 在完整配对后、F40 稀疏匹配的 512 MiB 工作区保护处退出。失败 scope CPU 14,038.290 秒、墙钟 5,821.543 秒、峰值 55,521,820,672 字节、swap 0；没有形成正式行或配对检查点，不作为完整性能样本或计数验收凭证。验收器在配对结束保存输入身份、科学计数、计时、完整 reducer 字节身份和原生分区遥测，后续阶段失败时也写入结果；r64 使用 8 GiB 工作区。旧参考仅用于计数与性能定位：原始 2,387,654,560、基础门槛后 694,214,003、完整门槛后 692,866,228；旧全股 CPU 13,527.567 秒、配对打分 12,573.773 秒，scope 峰值 39.477 GiB。Python 仅运行最多 32 个撤单且原始窗口上界不超过 1,000,000 位置的子集，没有运行完整 Python 001391。

001391 的 r64 使用代码 `3e9448e0c71890c30562b5f93975bb8cdf4dd475`、8 GiB 工作区和 512 MiB 图批次，完整 native 单股及有界 Python 对照均已完成。原始候选 2,387,654,560、基础门槛后 694,214,003、完整门槛后 692,866,228，16 项科学计数均与历史参考精确相同；basic 拒绝 618,478,650、数量距离拒绝 1,074,961,907、replace-first 活着/成交为 263,252,647/84,060,743。配对 CPU 13,454.305778 秒、墙钟 4,760.160027 秒，平均有效核 2.826440，占 16 核的 17.665%；原始/最终候选吞吐为 501,591/145,555 位置/秒。配对阶段峰值 61,686,992,896 字节，低于 100 GiB guard。[完整配对检查点](2026-10-27-pair-native-engine-evidence/wenjie-native-pair-checkpoint-r64.json.gz)。

完整 native 单股 CPU 13,890.912026 秒、墙钟 5,196.445948 秒；含取数、诊断和有界比较的整个 scope CPU 13,938.716625 秒、墙钟 5,243.955514 秒，平均有效核 2.658054，峰值同上、swap 0。账本峰值 16 槽、预约 99,857,989,632 字节，结束后槽和内存预约归零。正式聚合行 SHA 为 `bcb70de99ca5493441bb71bb9dce17221887f56174899bbb84e2a112690d8bcf`。它没有完整当前 Python 逐值参照，不能声称全股浮点或正式列已跨版本通过；有界逐值范围见下文。旧版全股 CPU 13,527.567 秒与本次不属同一代码，现有证据不支持宣称 001391 总 CPU 提速。[完整单股、检查点及 guard](2026-10-27-pair-native-engine-evidence/wenjie-export-r72.json)。

实际扫描 worker 为 16，16 个逻辑分区按原始窗口工作量切成连续撤单区间，最大分区状态 2,039,599,225 字节，低于每分区 3 GiB。完整图共 9,786 次扫描/续接，驱动归并 CPU 2,645.945 秒；BBO 收尾 CPU 567.695 秒、墙钟 567.760 秒。没有候选数值数组或 Arrow 输出，保留状态 22,244,656,848 字节。它未实现全阶段满核；根图归并和全局匹配仍限制墙钟。旧单股 `pair_score_derive` 12,573.773 秒是不同版本、不同嵌套边界，不能直接作为这次完整配对 CPU 的同口径基线。

r64 的真实有界对照为 32 个撤单、704,886 个原始窗口位置，Python/native CPU 为 3.978992/5.207408 秒，墙钟 3.980080/3.998498 秒。四项 response 输出和两项 BBO 匹配比较未通过离散门：12 处响应翻转、7,202 行 BBO 边/来源变化全部有两侧边界证据，response/BBO 缺陷计数为 0，来源待核数为 0，逐项分类器没有未覆盖的失败比较。[当前逐例表](2026-10-27-pair-native-engine-evidence/review-001391-bounded-r64/manifest.json)。最终 `passed=false`，CLI/guard 退出码 1，错误为 `single-stock tolerance comparison failed`；这是待审离散差异，guard 没有强杀、OOM 或运行异常。不得把退出码改写为 0 或把边界翻转自动放行。r62、r66 候选逐值比较与 r64 完整配对的三表输入身份实际相同，已逐项核对；没有以旧代码的全量浮点输出作逐值参照。

选中匹配的边界证据同时核对全局交叉目标和共同边来源的四分数，不能让大来源偏差在总和中抵消。两项合成检查通过，包含“目标差为零、来源分差超限”反例。`benchmark_pair_native_bbo_review.py` 已在 r58 实际完成 300059 的相同输入来源补核和 300502 的有界补核；只重算探针或已选来源，不重跑完整配对及完整 Python 参照。独立重取的有界对照与绑定原完整匹配的来源补核分别记录输入身份。

### 真实候选逐值验收的复用决定

`benchmark_pair_native_real_components.py` 复用 E3 已验证的 `reference_stock_candidates`、`NativeCandidateCursor.next`、`_candidate_record_batch`、`PairReducerSink._score_view_signature_arrays` 与 `score_many`，在真实输入上接同一份列数组，不新增枚举、门槛或打分算法。上下文和网关复用 `run_szse` / `prepared_axes`，审计与候选/打分 CPU 分开计时。入口提交 `80577d838029c7c779221c4c64f24714f47a8cf4` 已进入本机 main、推送并同步本线 wangly worktree；r66 实际执行通过。

001391/2024-12-30 的 32 个撤单包含 704,886 个原始窗口位置、66,088 个最终候选，逐值比较全部 13 个候选数值字段、候选位置、序列/价格通道、14 项科学计数和 8 签名各 4 个分量。离散值精确，最大相对误差 5.087306385901368e-16，没有边界翻转。Python/native 候选 CPU 为 0.150900/0.021124 秒，打分 CPU 为 0.011590/0.011832 秒；计时不含 E1 比较本身。单线程验收 scope 峰值 8,675,495,936 字节，账本预约全部归还。候选数组只在 RAM 内保留，输出仅含计数、身份、误差与异常。[原文及 guard 清单](2026-10-27-pair-native-engine-evidence/wangly-e4-export-r66.json)。

### 同版本确定性

r52 使用 `1ded6b790d39fa820db0201d740775b1ef4e4b79`，000988、002565、300502 的单进程单线程正序，与双进程请求 16 线程倒序比较通过。每股三张输入表身份相同，正式行、全部 local/transform/group/burst、BBO 支持及匹配、候选指纹字节一致，账本槽全部归还。并发时每股实际准入最多 15 个扫描线程。guard CPU 255.181 秒、墙钟 183.106 秒、峰值 11,369,607,168 字节、swap 0。[确定性证据清单](2026-10-27-pair-native-engine-evidence/wangly-determinism-export-r52.json)。

r58 进一步完成 P75 shared 最重的 300164 与 000988：同一真实输入的单进程单线程正序、双进程多线程倒序，正式行和全部 reducer 字节身份一致。该 guard 同时包含来源补核及有界对照，CPU 306.272 秒、墙钟 256.816 秒、峰值 13,901,619,200 字节、swap 0，不把整 scope 成本算成确定性测试的独立耗时。

附带 Python 子集比较与同代码字节确定性分开判断。r58 的 300502 有界补核为 32 个撤单、71,309 个原始窗口位置，1 处响应翻转、893 行 BBO 边/来源变化均已分类，原待补的共同边来源四分数通过。[原文清单](2026-10-27-pair-native-engine-evidence/wangly-e4-export-r61.json)、[逐例表](2026-10-27-pair-native-engine-evidence/review-300502-bounded-r58/manifest.json)。

### 检查总量及交付边界

准备和检查累计超过 1 小时，已缩为受影响功能的最小检查；没有重复全套测试、冷热网格或全日取数。E4 的真实重股、当前 Python 300059、001391 完整 native 和有界逐值、最重股确定性均已完成；离散边界仍待用户审阅。真实 SSE、300059、最重股确定性及边界表随 `917cfd54ab33b8a6cd65ece8d9e1f1f484bf7f6c` 进入本机 main 并推送，完整 001391 配对检查点随 `640f08f6ff9d4b7e6fdc15ee3ea32a24ac689f82`、完整单股结果随 `0f9e222447c331d1f069fee6f5b6c94c087c7832` 发布；GitHub SHA 均已核对。两台服务器临时检出已清理。本机 worktree 因执行策略保留，是本次未清理项。

### 产物保留

2026-10-27 15:38 UTC 的账户摘要为 wenjie 已用 150,484,012,595 / 644,245,094,400 字节、wangly 已用 277,418,893,347 / 500,000,000,000 字节；另预留其他任务 72 GB 写入和本任务各 64 MiB 凭证。系统盘余量分别约 3.75/3.37 GiB。wangly 已回读核对三份唯一保留源：`/home/wangly/hdd-store/outputs/sirui/pair-native-engine-20261027/retained-r55/receipt.json`（339,128 字节材料，当前 Python 300059 行）、`retained-r56/receipt.json`（2,708,014 字节，P75 四股两路径聚合）、`retained-r63/receipt.json`（18,422,551 字节，300059 完整比较、来源补核、确定性、有界比较、精确构建及 native 聚合）。三份回执 SHA 分别为 `94eb8d4d629c5d9b3dd2908023465a004721800e3a6112247a2c545f48485218`、`848e35109828e6fc72fbf82a21e66b51a65096049d5e136bfa01f744da835a31`、`fd0dbe7e74c50a7273e0916fe220b7d57a719d43af4b596712b6dbf826f75428`。保留用于市场线集成与边界复核，集成签收后复查，最晚人工复查日期 2026-11-27；没有原始行情或完整候选落盘。CSV 从有身份的压缩比较原文和已发布 exporter 重建，Git 保存本次用户审阅副本。

wenjie 的最终三股 H2/H3 比较、有界 001391、精确 `native-build-r50` 和 10 份冻结参数/证明原字节已保存在 `/home/wenjie/hdd-store/outputs/sirui/pair-native-engine-20261027/retained-r70/`，材料共 4,262,828 字节，全部回读 SHA 一致。[回执](2026-10-27-pair-native-engine-evidence/wenjie-retained-r70.json) SHA 为 `c9e6182e39560ef130c8e51211754e87b0497efa51e2446a0da2479015c35548`，含恢复说明，复查条件同上。写入前该账户实时占用为 150,483,928,878 / 644,245,094,400 字节，计入其他任务 72 GB 和本任务 64 MiB 后仍满足预算。001391 完整配对检查点另已保留到 `retained-r71/`，压缩后 4,918 字节，[回执](2026-10-27-pair-native-engine-evidence/wenjie-retained-r71.json) SHA 为 `bb24d609a28fbcfded7c19b86831dd4e9f1f64d8cbe940d94049be981d132333`。完整单股比较、guard 和当前 native 聚合行保存在 `retained-r73/`，材料 1,698,273 字节，[回执](2026-10-27-pair-native-engine-evidence/wenjie-retained-r73.json) SHA 为 `b5b84cb784ec217c6e63b732fbb55cb6f4b0e15068c48585d1cec2d758f305eb`，全部回读一致；公司存储保留聚合原字节，Git 保留有界比较与审阅表。

### 临时检出收尾

真实候选验收凭证已随 `fabfce891e90f39f1675b778212a51eac1e5309a` 进入本机 main 并推送，GitHub SHA 已核对。wangly 的有界候选原文和 guard 另保留在公司存储 `retained-r67/receipt.json`，回执 SHA 为 `a10b8ba689d375d9a61f5eaf5738bde8eca24ebf4d31e171ace05fff9ba35404`，材料共 7,478 字节。

2026-10-27 17:02 UTC 已清理本线 wangly worktree。删除前核对全部 3,372 个文件的属主、设备、大小、mtime、SHA、链接边界及运行引用；没有未提交源码，HEAD 已在 GitHub main 中。删除和移除 worktree 登记均未使用 force。原路径与 Git worktree 登记均已消失，删除后重新回读 retained-r55/r56/r63/r67 的全部 35 个保留文件和四份回执，SHA 一致。删除逻辑字节 501,329,901、清单分配字节 508,461,056，均属 tmpfs；系统盘载荷释放为 0，不把共享 tmpfs 可用量的变化归因于本任务。[清理计划](2026-10-27-pair-native-engine-evidence/wangly-cleanup-plan-r68.json.gz)、[结果凭证](2026-10-27-pair-native-engine-evidence/wangly-cleanup-result-r68.json)。

2026-10-27 18:09 UTC 已按同一流程清理本线 wenjie worktree，核对 3,341 个文件、删除 923 个自有未跟踪文件后，用普通 `git worktree remove` 移除检出和登记；没有 force、独有提交或未保存源码。删除逻辑字节 229,859,112、清单分配字节 236,961,792，均属 tmpfs。删除后重新回读 retained-r70/r71/r73 的全部 16 个文件和三份回执，SHA 一致。[清理计划](2026-10-27-pair-native-engine-evidence/wenjie-cleanup-plan-r74.json.gz)、[结果](2026-10-27-pair-native-engine-evidence/wenjie-cleanup-result-r74.json)。两台的额外清理凭证暂存目录也已移除，持久凭证仍在各自公司存储的 cleanup 前缀。当前源码、精确构建、正式聚合及比较证据可恢复；旧试跑日志、旧二进制和重复检查点的原字节恢复义务已结束。

本机已按 SHA 清单普通删除 74 个自有中间文件，逻辑字节 11,688,737，没有使用 force；包括已由正式组件证据替代的调试记录、旧构建凭证、已发布报告的输入草稿和冻结参数重复副本。必要的 Windows 原始检查记录已压缩保留；冻结参数与 wenjie 的同名副本逐项 SHA 相同，现已随完整单股材料归档到 retained-r70。[本机清理计划](2026-10-27-pair-native-engine-evidence/local-intermediate-cleanup-plan-r69.json)、[结果](2026-10-27-pair-native-engine-evidence/local-intermediate-cleanup-result-r69.json)。系统实际分配空间变化未测量，不以逻辑字节替代。

审阅 CSV 与本机清理 JSON 凭证按原始字节保存；目录内 `.gitattributes` 关闭这些文件的文本换行归一化。核对范围包括工作区文件和 Git blob，清理结果中的计划 SHA 对应原始计划字节。

本机 worktree 的最终清理未执行。准备阶段核对根目录属主、9,311 个文件的大小/mtime/SHA、链接边界和进程命令引用，清单逻辑字节 557,766,529，剩余忽略文件为 410 个 Python/Numba 编译缓存及 pytest 元数据。随后 PowerShell 普通删除请求在工具创建进程前被拒绝，返回 `rejected: blocked by policy`；工具没有提供具体匹配规则或自动审批记录。只读复查确认 410 个文件、完整检出及 Git 登记仍在，实际删除为 0。当前审批策略为 `never`，没有可用的正式审批路径，默认权限和策略均未修改，检出保留。[准备清单](2026-10-27-pair-native-engine-evidence/local-worktree-cleanup-plan-r75.json.gz)、[含被拒命令的结果凭证](2026-10-27-pair-native-engine-evidence/local-worktree-cleanup-result-r75.json)已随 `23b63e1f8cda4d0f984fea156f772faba2e10860` 推送。

## 市场线接入约束

集成由两市场线修改各自入口；本线没有改动 `formal_engine.py`、评分装配、聚合或市场定参编排。需要市场线在股票 worker 内显式构造 `PairNativeExecution(enabled=True, fused_stock=True, build_manifest=..., threads=..., ledger=现有共享账本, ...)`，通过 `pair_native_execution` 包住股票计算。构建身份可在该执行配置内读取 `current_native_library().identity`，纳入业务代码身份；评分 reducer 的结果也提供 `native_pair_engine.identity`，H2 没有评分 reducer 时使用前者。

父任务、root、工作分区、借用索引和最终 NumPy 图的预约须一起进入原资源模型；股内原生并行不能与旧配对分片叠加。重股参数须按实际内存需求准入，不使用有损图上限。构建和库身份失败直接报错，关闭执行配置恢复 Python；不会静默切换或吞错。完整 344 列、沪市各级定参与最终三日端到端速度门由市场线在集成后执行，本任务没有运行这些流程。

## E5：集成就绪

引擎、共用比较器、构建入口和单股验收材料已可供两市场线集成审阅。接入基线为 main 的 `23b63e1f8cda4d0f984fea156f772faba2e10860`；完整 001391 验收材料提交为 `0f9e222447c331d1f069fee6f5b6c94c087c7832`，比较器初始交付为 `dfb967fb3789829ff78d840a62adc095a901da8a`。数值 C++ 源码最后变更于 `2dffd4ab34d9e63fb9f6f06658ae01bd0783171c`。本节交付后停下等待审阅。

开关为 `PairNativeExecution.enabled`，默认 `False`；完整融合还需显式设置 `fused_stock=True`。在股票 worker 内通过 `pair_native_execution(settings)` 启用，传入 `build_manifest`、线程上限、现有共享账本及状态预算。关闭开关即可走保留的 Python 路径；切换配置后从整股入口重算。重股的实际预算见 E3，市场线须按账户总量准入，不能把单股验收配置直接复制到全部并发股票。归档全候选、内存全候选和可选候选 replay 配置继续显式使用 Python。

构建由市场线在自己的已发布检出中执行，先核对容量，并纳入现有 `heavy_task`、16 核/100 GiB、swap 0 的 guard。以下命令创建新的构建目录，已有目录会拒绝覆盖：

```bash
source scripts/server-env.sh
python scripts/build_pair_native.py --output-root "/tmp/$(id -un)-pair-native-$(git rev-parse --short=12 HEAD)"
```

将该目录的 `BUILD.json` 作为 `build_manifest`，同时保留 `.so`、`BUILD.log` 和 `THIRD_PARTY_NOTICE.txt`。ABI 为 1，GCC 15.2.0，冻结参数包含 `-O3 -std=c++20 -fno-fast-math -ffp-contract=off -march=x86-64 -mtune=generic -pthread`。两台实测 C++ 源码 SHA 均为 `da8b2478e5c79a967df811fe0f7e406c312bf42948439dd8fa6bba488aed0eb5`，库 SHA 均为 `37067d1d46a98b1bdf692cf3ab829ae0544b4cd1a41adae0b97e2e38a143bbb4`。精确构建可从 wenjie retained-r70 或 wangly retained-r63 恢复；加载时核对当前源码、库、ABI、冻结参数和许可文件身份。

已验收范围：

- E3 全部组件的合成对照，包括枚举/门槛、多签名、local、group、burst、标准/legacy/response transform、BBO、F40 候选/稀疏匹配和 F42 两优；固定分区的 1/4/8/16 线程输出逐位一致。
- 沪市 600584、600667、600206 / 2026-06-30 的实际 H2 六核、H3 px/act、支持及权重、summary、special-gap、F40 事实和 lineage 均通过 E1，无离散翻转；各级定参归约由沪市线接续。
- 深市 P75 四股及当前代码的 300059 完整两路径，覆盖配对 reducer 和实际 278 列正式输出；响应/BBO 近并列引起的离散与下游变化已逐例列出，保持待审。300164、300059 的选择归因后正式行全部通过 E1。
- 001391 完整 native、16 项科学计数、内存和耗时已核对；同一真实输入的 32 个撤单、704,886 个原始窗口位置、66,088 个候选完成全部候选字段及 8 签名分量逐值核对。12 处响应翻转及 7,202 行 BBO 边/来源变化待审。完整 001391 正式行已保留，未进行完整 Python 浮点对照。
- 真实 P75 五股（含最重的 300164）的单进程/单线程正序与双进程/多线程倒序结果字节一致，账本预约全部归还。

开关继续默认关闭。P75 深市配对 CPU 增加约 15%–46%，沪市 H3 增加约 25%–36%；300059 配对 CPU 降低约 9.05%，001391 没有同版本全股 Python CPU 参照。当前不能据此宣称两市场总 CPU 或速度门已达标。边界翻转交用户审阅；市场线按上述接入约束完成全 344 列、各级归约和最终速度门。

本机提交及 GitHub 推送逐项完成；两台服务器仅同步并运行过本线临时检出，现已清理。公司存储保留源均已回读核对。本机 `D:\MG\pair-native-engine-20261027` 因执行策略拦截而保留，属于明确的未清理项。本任务没有启动全日、正式 601 日运行或测速运行。

## 第二轮：生产条件下的 CPU 诊断与优化

本轮按 PLAN 11.1、11.2、11.5 执行。原生开关继续关闭，不修改市场线文件，不签收任何已有或新增边界翻转。起点 `8f5e7e844f534ad465f9482d27a9942bdb9de6b7`；本机继续使用 `D:\MG\pair-native-engine-20261027`。实际会话记录及配置均为 `gpt-6.1-sol / xhigh`。原会话接口三次因单轮过大无法返回，已改读对应原始 JSONL 的末次交付，并回到本报告和原始凭证核对事实。

截至 2026-10-29，指定样本测量已完成，连续两项候选均没有证明降低总 CPU，已按停止条件结束优化并恢复性能实现。300059 的主要成本为 BBO 更新 623.862052 CPU 秒与驱动归并 588.590182 秒；600584 H3 的 BBO 更新为 13.070395 秒。普通股的原生准备和派发成本也未被小规模配对摊薄。已有结果不支持把损耗统一归于某一个响应步骤或硬件带宽。保留分项计时、工作量计数和检查点能力，性能改动未保留；最终验证、推送、持久证据和清理状态见本节末尾。

### 测量入口与复用评核

开发前已阅读 `CandidateCursor::advance`、`NativeLocalPlan::consume`、`NativePairPlan::consume/consume_responses`、`PairPartition::advance`，以及 `run_native_partitions` 的普通与图续接调用链；复核第一轮 P75、300059 的 CPU、分区和 BBO 收尾记录及固定分区/图续接测试。现有 Python 边界时钟不能分开 C++ visitor 内部阶段，故扩展该公共内核，默认不启用插桩。

诊断模式按最多 1,024 个原始位置一批，沿用原枚举、门槛、审计、打分、结构归约、响应与 BBO 函数，分别累计线程 CPU 和墙钟；保留候选顺序，不逐候选读时钟。批次候选与分数缓冲受分区状态预算约束。单分区/16 分区为显式诊断参数，默认分区策略暂不改变。普通与图续接路径均导出阶段和驱动归并计时。插桩额外遍历和分数复制计入诊断成本；另跑无插桩基线，并要求同分区输出字节一致，不能将插桩 CPU 当作生产 CPU。

`benchmark_pair_native_round2.py` 复用 `run_szse` 的正式消费者上下文、`benchmark_pair_native_sse_stock.run` 的 H2/H3 输入、`compare_streams`、`response_boundaries`、`bbo_boundaries` 及同一容差比较器。重新创建 sink，复用只读输入，不复制枚举或科学算法。Python 派发和收尾在 dispatcher 批次边界测 CPU；响应去重、剪枝沿用 `ResponseBatchEvaluator.telemetry()`。比较原文保留逐例翻转，不将 `review_required` 当作通过。

基线条件为容量 16 的进程池、每股原生线程数 1，比较逻辑分区 1/16；小范围测量时实际在途股票数单列，不能据进程池容量声称占满 16 核，也不能据串行分区对照推断内存带宽争用。长尾股另看股内并行。深市中位股、P90 股、300164 使用 2026-03-19；300059 只用第一轮长尾日期 2024-10-10；沪市使用 2026-06-30。不为选股查询全日 Doris。

两账户 `perf stat -e task-clock -- true` 均报无可用事件，`perf_event_paranoid=4`；不改权限。S3FS 目录读取报 `Permission denied`，同账户已配置的 MinIO 入口可读原保留凭证，后续逐份核对参数与依赖文件。当前 ext4 已用 wenjie 6,164,712 KiB、wangly 6,567,324 KiB，各自 10,000,000 KiB 配额；`/tmp` 为 tmpfs，代码、构建和有界派生材料预算各 1 GiB，完整输入与候选图只驻 RAM，scope 100 GiB、账户 16 核。拟用 `/tmp/wenjie-pair-engine-r2-20261028` 和 `/tmp/wangly-pair-engine-r2-20261028` 的 detached 稀疏检出，重任务沿用 `heavy_task` 排队；不会更新市场线运行检出。最终派生凭证每账户上限 64 MiB，读取方为本轮诊断和边界审阅，验收持久回读后清理临时检出，最晚复查 2026-11-28。

Windows 初步四项上下文、资源账本和构建合同检查通过，另完成相关 Python 语法检查。后续 Linux 构建、插桩确定性、真实单股及比较器结果分别见下文；不能用这些初步检查代替真实测量。

诊断入口 `81c3957ea9c83b3ff4df78b4d65277230c1f1a6b` 已进入本机 main 并推送，`ls-remote` 核对一致。两个预定 `/tmp` detached 稀疏检出均已创建并核对该 SHA，市场线运行检出未更新。wangly 完成 GCC 冻结构建；补齐测试启动的 `PYTHONPATH` 后，两项固定分区/图续接测试通过，覆盖插桩开关及线程数下的输出字节。首次启动的第二项测试因脚本目录未列入导入路径失败，未作为通过记录。wenjie 因沪市任务持有 `heavy_task` 尚未构建，本线等待。

300164 首次预检在查询前发现稀疏检出缺少注册的 `admission-r03/empirical-proof.json`，没有启动评分或形成性能结果；后续将通过 Git 补齐依赖。冻结参数压缩包 SHA `a37471e3299de761a4a88441af4c3d9736c5d1b25a80d991722e92129d413380` 已从 wenjie 的唯一保留源经本机转给 wangly，10 个文件分别按原字节数和 SHA 校验，无行情。沪市 Q_equity 读取复用对象发布接口，在本轮暂存中校验 payload SHA 与完整时钟身份，保持原索引语义。诊断继续补充响应请求/无效组/区间查找/零动作/实际查询计数及逐模式恢复检查点。

选股代理统一为已验收遥测中的事件行数，按 `(事件行数, 股票代码)` 稳定排序，取 `ceil(q*N)` 的秩。深市原文 gzip SHA `132083331129b831e1ac6df0d8f88f5d0d34ce3ba17159768adcf1cc5b20492f`，2,878 只 available 股票中，中位 300076：3,961 事件、17,779 原始窗口、836 接受边；P90 000629：18,200 事件、325,158 原始窗口、8,926 接受边；300164：172,872 事件、31,717,313 原始窗口、1,196,286 接受边。沪市原文 SHA `4856863f8fdc851a7a3dea437b5868badbfb208f1796f9f098f092fa38eaf947`，2,296 股中位为 603322：3,557 事件；600584 为 232,604 事件。只保留选股摘要与来源身份，原大遥测在临时检出内按阶段清理。

测量 sink 保留生产者原有的响应模式、自适应剪枝、赢家审计、候选指纹与 replacement-ID 选项；专门的复制选项回归检查通过。普通股额外保留一次 Python 冷调用，随后暖态 Python 与原生分别计时，避免把进程首次 JIT/加载成本当作每股收益。300059 按用户确认只跑原生单线程单分区与单线程 16 分区两组分项计时，不增加无插桩的完整长尾重复；插桩开销以普通股同分区对照记录，不作为启用原生的签收结论。

300059 的 Python 需重测：相对 r53 的 `1ded6b790d39fa820db0201d740775b1ef4e4b79`，枚举、配对流、reducer、BBO 与匹配文件未改，但 `formal_exactness._hashable_series` 已改变，配对收尾的 `telemetry_details → _response_winner_exactness_evidence → frame_exactness_identities` 会调用它。响应模块另有股票上下文准备的文本转换改动。不能把 1,577.281 秒认作当前代码的实测 CPU。r53 三表输入身份留作核对，当前双路径仍使用同一份内存输入。

`5e47301bfec3f4ba3c70e51f2d393d8783359a98` 已进入本机 main、推送并同步两临时检出。wenjie 的 `build-r04` 已构建，两项固定分区/完整图续接检查通过（5.19 秒）；wangly 的新版构建尚在市场线之后排队。两个运行检出均未更新。本线等待使用同一个 `heavy_task.lock`，只在锁冲突返回码 3 时等待重入，不重跑已执行的业务计算。

### 首个真实样本：603322 / 2026-06-30

代码 `b1b187be781da5db3268f2c91222ecad9ebda89e` 已进入 main 并推送，在 wenjie 临时检出完成。两项测量 sink 回归检查通过；校准状态按原配置创建独立的指纹与直方图。H2/H3 各 20,529 原始窗口位置，Python、原生单线程单分区与单线程 16 分区的科学计数和输出均通过容差比较，同分区插桩前后字节一致；新增边界翻转清单为空。

| 阶段 | Python 暖态 CPU | Python 派发 / 收尾 CPU | 原生 1 分区 CPU | 原生 16 分区 CPU | 插桩 1 / 16 分区 CPU |
|---|---:|---:|---:|---:|---:|
| H2 | 0.006550 | 0.000611 / 0.000695 | 0.023472 | 0.005791 | 0.006244 / 0.006088 |
| H3 | 0.011713 | 0.004135 / 0.001629 | 0.011585 | 0.025870 | 0.011196 / 0.012508 |

这是毫秒级单次初值。首个原生 H2 调用包含库加载；H3 的一次 16 分区调用也有明显波动，不能用这些初值宣称生产收益。H3 插桩 16 分区的 visitor CPU 为：枚举/门槛/审计 0.000657、打分/局部赢家 0.000136、分组/burst/普通 transform 0.000021、响应 0.000021、BBO 0.000711 秒。H2 内部分项尚未通过公共流遥测导出；后续补齐不含 score sink 的导出及准备、扫描归并、收尾、释放 CPU，并对普通小股增加同一输入下的重复测量，以暖态样本中位数比较。

原文 [round2-wenjie-sse-603322-r06.json.gz](2026-10-27-pair-native-engine-evidence/round2-wenjie-sse-603322-r06.json.gz)，压缩字节 25,084，SHA `0febc6526a4bc991238ffdc0fc8d29214e5f1741e91dadf488f44926811de139`。服务器 worktree 为 `/tmp/wenjie-pair-engine-r2-20261028`；该原文及测量改动已随 `4ffd542a3f512dc90205aa4b68066ab8b11e1fe8` 进入本机 main，核对 GitHub 已包含该提交。

### 普通样本分项与长尾资源限制

r08 使用 `4ffd542a3f512dc90205aa4b68066ab8b11e1fe8`。小股同一输入重复六次，剔除第一遍，以下取后五遍中位数；300164、600584 为一次完整对照。600584 H3 沿用 r06 的 `b1b187be781da5db3268f2c91222ecad9ebda89e`，两版本 C++ 相同；r08 对 H2 补齐公共流分项。均为进程池容量 16、实际在途一股、每股一线程；CPU 与墙钟接近，实际约一核，不能作为 16 股同时运行的带宽实测。

| 股票 / 阶段 | Python CPU | Python 派发 / 收尾 CPU | 原生 1 / 16 分区 CPU | 插桩 1 / 16 分区 CPU |
|---|---:|---:|---:|---:|
| 300076 | 0.062411 | 0.010101 / 0.037379 | 0.093416 / 0.094780 | 0.092408 / 0.094222 |
| 000629 | 0.135927 | 0.031203 / 0.052866 | 0.155240 / 0.159578 | 0.158934 / 0.160453 |
| 300164 | 11.460840 | 5.552308 / 4.859023 | 13.169288 / 13.712507 | 13.866474 / 13.482785 |
| 603322 H2 | 0.005146 | 见原文逐次记录 | 0.005347 / 0.005731 | 0.005477 / 0.005849 |
| 603322 H3 | 0.009696 | 见原文逐次记录 | 0.011227 / 0.012096 | 0.011065 / 0.011340 |
| 600584 H2 | 4.688989 | 见原文逐次记录 | 4.152533 / 4.228982 | 4.512440 / 4.454447 |
| 600584 H3 | 14.007023 | 10.040757 / 0.014393 | 17.162474 / 16.526941 | 17.238372 / 16.990200 |

下表为插桩 16 分区 visitor 累计 CPU 秒。顶层准备与收尾之外，驱动含根图归并；各行不跨层相加。

| 股票 / 阶段 | 枚举/门槛/审计 | 打分/local | group/burst/transform | 响应 | BBO 更新 | 驱动归并 | 顶层准备 / 收尾 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 300076 | 0.000414 | 0.000094 | 0.000054 | 0.000720 | 0.000280 | 0.000335 | 0.017799 / 0.063399 |
| 000629 | 0.006788 | 0.000904 | 0.000527 | 0.007256 | 0.001001 | 0.000995 | 0.033195 / 0.082187 |
| 300164 | 0.831739 | 0.110325 | 0.071576 | 0.980877 | 4.243715 | 1.977389 | 0.256740 / 4.710304 |
| 603322 H2 | 0.001104 | 0.000019 | 0.000015 | 0.000017 | 0.000007 | 0.000409 | 0.000470 / 0.001736 |
| 603322 H3 | 0.000649 | 0.000136 | 0.000026 | 0.000022 | 0.000719 | 0.000110 | 0.002333 / 0.005252 |
| 600584 H2 | 3.961901 | 0.081509 | 0.077155 | 0.093511 | 0.027221 | 0.052179 | 0.015329 / 0.015401 |
| 600584 H3 | 2.681057 | 0.671723 | 0.111776 | 0.118291 | 13.135652 | 0.003466 | 见 r06 收尾明细 |

600584 H3 的 local/BBO 收尾分别仅 0.056418/0.000437 秒，主要 CPU 花在逐候选 BBO 更新；300164 则同时存在 BBO 更新、图归并和收尾成本。中位与 P90 深股主要为准备和收尾，减少原生枚举不能消除这些成本。以上是定位结果，尚未据此改算法。

Python 响应评估器原有去重与剪枝确实生效：

| 股票 | 候选边 | 实际查询 | 区间去重节省 | 动作去重节省 | 零动作跳过 | 输出上界剪枝 | 查询前剪枝 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 300076 | 836 | 769 | 384 | 1,471 | 1,930 | 189 | 67 |
| 000629 | 8,926 | 8,268 | 5,368 | 15,690 | 17,667 | 5,337 | 606 |
| 300164 | 1,196,286 | 1,081,015 | 996,140 | 4,373,624 | 2,409,514 | 1,623,730 | 31,551 |

沪市 H2/H3 比较均通过，没有翻转。深市 300076 为 0 处响应翻转、6 行 BBO 改变；000629 为 9 处响应、1 行 BBO；300164 为 631 处响应、698 行 BBO。单分区和 16 分区数量相同，响应/BBO 分类器缺陷计数均为 0、来源待核为 0，全部为容差内近并列。仍为 `passed=false / review_required`，不签收。所有同分区插桩与普通模式的输出字节一致；逐例原文在对应 r08 压缩凭证的 `comparisons`，后续导出审阅表。

300059 r08 的当前 Python 完整配对为 1,527.693060 CPU 秒、1,528.058253 墙钟秒，派发 1,417.356078、收尾 81.750525 CPU 秒。紧随其后的单分区原生在创建阶段触发 `native partition audit output exceeds state budget`：候选指纹缓冲按 1,532,664,339 个原始位置预分配，约 11.42 GiB，大于沿用的 3 GiB 分区预算，未扫描候选。这组明确失败；不提升保护、不裁剪输入。已保存 Python 检查点和 guard 失败凭证；16 分区尚待完成，不将本次失败当作比较器通过或原生耗时结论。

本项补充分项计数复用 `BboState::consume`、`BboGeometry::prepare`、`merge_pair_plan` 以及 `NativePairReducerPlan.bbo_results` 的已有缓存与收尾，不新增 BBO 算法：仅诊断模式统计有效候选、memo 命中、直接计数、下溢计数扫描、最大值更新和窗口访问量；按循环长度累计访问，不逐事件打时钟。测量入口保留每组预算失败并继续其余组，检查点附输入身份。Windows 三项 sink/故障续测检查已通过；Linux 构建与该扩展实测尚待执行。两临时 worktree 仍在上述 `/tmp` 路径，当前均为 r08 的已发布版本；尚未做性能改动。

分项报告与计数扩展 `7f4142c17c8217379b44e5e1fba3e7f229becb46` 已进入本机 main、推送到 GitHub，并同步两临时检出。wenjie 的 r09 构建成功，六项检查中五项通过；直接 C API 测试未设置诊断开关，计数采集标志断言失败，已补齐测试入口，不能将该次写成全通过。wangly 的 r09 构建仍在共享锁之后等待。进程引用核对中，仅发现本次检查 shell 的 cwd；systemd 用户管理器、sd-pam 和 sshd 的 `/proc` 详情受保护，已按命令身份单列，没有更改其权限。

逐例表使用现有 `export_pair_native_review.export` 增加第二轮模式选择，沿用原 CSV 字段、容差分类和 SHA 清单，未改比较规则。两种分区分别保留：

| 股票 | 单分区清单 | 16 分区清单 | 响应 / BBO 行数 |
|---|---|---|---:|
| 300076 | [manifest](2026-10-27-pair-native-engine-evidence/round2-review-300076-native-p1-r08/manifest.json) | [manifest](2026-10-27-pair-native-engine-evidence/round2-review-300076-native-p16-r08/manifest.json) | 0 / 6 |
| 000629 | [manifest](2026-10-27-pair-native-engine-evidence/round2-review-000629-native-p1-r08/manifest.json) | [manifest](2026-10-27-pair-native-engine-evidence/round2-review-000629-native-p16-r08/manifest.json) | 9 / 1 |
| 300164 | [manifest](2026-10-27-pair-native-engine-evidence/round2-review-300164-native-p1-r08/manifest.json) | [manifest](2026-10-27-pair-native-engine-evidence/round2-review-300164-native-p16-r08/manifest.json) | 631 / 698 |

六份清单的源压缩身份、各 CSV 字节与 SHA、回读行数已核对；均保留待审状态。尚未进行市场集成、全日计算或正式测速。

### BBO 工作量补核与参照复用

`366a4682f302a2053e8a86461637c1071d60218b` 的审阅表已进入 main 并推送；累计计数检查 `cde33acb7873a88c544e6e73b2d2246e279892b8` 同样已提交、推送，并同步两临时检出。该版本在两账户各六项 Linux 检查全部通过，包含直接 BBO 计数、固定分区、完整图续接及测量入口检查。两个 r11 均走共享重任务锁；wangly 的 300059 正在当前 Python 对照阶段，不更新其活跃检出。

600584 H3 的 r11 重复三次，剔除第一遍后两遍 CPU 中位数：Python 14.215464 秒（派发 10.156290、收尾 0.014765）；原生 1/16 分区 16.426084/16.068397 秒，插桩为 17.104264/16.778519 秒。16 分区 visitor 的一遍代表值为枚举 2.577946、打分 0.649344、结构 0.110967、响应 0.114162、BBO 更新 13.070395 秒。完整比较通过，同分区字节一致，边界清单为空。scope CPU/墙钟 281.003066/282.405776 秒、平均 0.995033 核、峰值 1,938,767,872 字节、swap 0；该 scope 包含检查、输入准备和各模式，不能当单次配对成本。原始窗口吞吐约 487 万位置/秒，未实现 16 核并发占用。

四个 BBO visitor 各消费 20,868,545 条候选。px 对侧/本侧、act 对侧/本侧的缓存窗口访问分别为 260,165,355、709,071,781、260,167,049、709,072,824 次，合计 1,938,477,009。每个共享几何窗口累计重建 9,637,860 次、命中 30,441,041 次；各状态最大值更新约 970 万次，memo 复用和乘积下溢计数扫描均为 0。现有数据不支持优先优化下溢扫描或延迟最大值更新；候选转为固定旧单边界复用、动作 profile 复用、响应区间定位复用，逐项实测，不预设收益。原文 [r11](2026-10-27-pair-native-engine-evidence/round2-wenjie-sse-600584-r11.json.gz)，SHA `49a5452e08ecef02d2a945e80246015d43fd92a11d0b3294131720834838d60f`；[guard](2026-10-27-pair-native-engine-evidence/round2-wenjie-diagnostic-r11-guard.json)。

长尾后续对照复用既有 `run_szse(expected_inputs=…)`、`read_matching_stock_input`、`stream_bit_identity` 与 `unclassified_bounded_comparisons`。参照入口仅用于同一天的 300059、两组单线程插桩：先核对 frozen runtime SHA、输入三表身份及 Python 相关源码未改，再把新原生与完整参照原生的全部 reducer 输出字节、科学计数和四项 BBO 计数精确核对。字节或计数不同就明确要求重新做 Python 对照，不能从已有容差结果推定新结果通过；原参照的待审翻转也原样保持待审。该方式用于避免只改原生时反复消耗约 25 分钟重算 Python；不复用 r53 的旧版 CPU。五项 Windows 测量与复用保护检查通过。

S3 于 2026-10-28 17:46:53 UTC 核对：wenjie 已用 155,080,567,160 / 644,245,094,400 字节，wangly 为 277,511,904,104 / 500,000,000,000 字节。按本轮各 64 MiB 上限预留，其他活动研究的写入仍需各线自行按其预算控制；不把全部剩余量分配给本轮。两临时检出目前分别约 204/272 MiB，均低于各 1 GiB 暂存预算。

性能对照冻结 `cde33acb7873a88c544e6e73b2d2246e279892b8` 的 Python 科学代码，后续仅叠加本轮原生模块、诊断入口和报告。main 同时接收的市场线输入准备改动保持在主线；通过普通合并保留本轮快照提交的祖先关系，使服务器运行的精确快照也可从 GitHub main 获取。每次分发核对快照是远端 main 的祖先，区别记录快照 SHA 与 main 合入 SHA。参照复用检查对 Python 科学文件仍然严格拒绝变化，不把其他线的改动当作等价假设。

冻结快照 `ec289a142771f743cd06b10951982dcd39a722ff` 已经 `bc980203a7fd013ed5f99f6ab58a0f0cf9a0a120` 合入本机 main 并推送，wenjie 获取该快照后的八项 Linux 检查全部通过。wangly 的 r11 在 `cde33acb` 执行；Python 配对 1,481.892830 CPU 秒、1,482.059847 墙钟秒，派发 1,380.755933、收尾 72.607431 CPU 秒，Python 阶段 scope 峰值 30,859,210,752 字节。三表完整输入身份与 r53 逐项相同；旧 Python 代码变化已按本轮要求重测。单分区再次触发原有预算保护，失败阶段 5.935541 CPU 秒；16 分区完整结果见下节。

r11 的长尾响应计数为：62,048,820 条候选、48,325,692 次实际查询；49,942,643 条批次边归为 5,790,917 个唯一区间，区间去重省 44,151,726；198,850,560 段动作去重省 196,860,457；零动作跳过 120,876,412，输出上界剪枝 49,694,592，查询前剪枝 13,505,212。参照控制文件限定压缩 64 MiB、解压 256 MiB，沿用第一轮来源补核的解压预算；读取后仅保留输入身份、计数、输出摘要和审阅指针，不把整份逐例表留在计算进程。股内 16 线程测量也可用相同的逐位证明复用单线程参照，仍单独报告实际线程数、CPU 与墙钟。五项 Windows 复用检查通过；这些是测量与恢复改动，尚未进行原生性能改动。

[边界案例连续性清单](2026-10-27-pair-native-engine-evidence/round2-boundary-continuity-r16.json) 已核对第一轮与本轮 CSV。300164 的 631 处响应和 698 行 BBO 选择案例全部已列过，没有新增选择案例；响应表完全相同，BBO 表的共同字段（含分数、来源和边界探针）逐项相同，仅增加了测量元数据。两种分区结论一致。本轮新股 300076 的 6 行 BBO、000629 的 9 处响应和 1 行 BBO 均为新增审阅行，仍全部待审。r51 未保存三表完整输入身份，该清单只证明已列案例的连续性，不据此补称跨轮全输入身份相同。各 manifest 与 CSV 字节 SHA 再核通过；本项没有 CPU 实现改动，计时沿用上述各版本原文。

### 完整测量结论：300059 / 2024-10-10

全部指定样本的分项测量现已完成，先报告本节结果，再进行性能改动。300059 r11 的代码为 `cde33acb7873a88c544e6e73b2d2246e279892b8`，运行位置 `/tmp/wangly-pair-engine-r2-20261028`。Python CPU/墙钟为 1,481.892830/1,482.059847 秒，原生单线程 16 分区插桩为 1,473.725070/1,474.107437 秒。两者只差 0.55%，且本轮两次 Python 计时相差约 3%，不据此宣称稳定 CPU 收益。单分区因原有 3 GiB 保护失败，不能作为可采用配置。以下为累计 CPU 秒：

| 层级 | 分项 | CPU 秒 |
|---|---|---:|
| 顶层 | 准备 / 扫描归并 / 收尾 / 释放 | 1.485725 / 1,361.206560 / 109.312590 / 0.279810 |
| 分区 visitor | 枚举、门槛与审计 | 51.248524 |
| 分区 visitor | 打分与 local / 结构归约 | 5.800658 / 3.909042 |
| 分区 visitor | 响应 / BBO 更新 | 82.169170 / 623.862052 |
| 驱动 | 图续接归并、最终分区归并与指纹交接 | 588.590182 |
| 收尾 | local / transform / response 赢家 | 8.889361 / 2.705057 / 6.549733 |
| 收尾 | 遥测 / BBO 导出及匹配 | 1.031421 / 89.989276 |

各层有嵌套，不能跨层累加。两份 BBO 图的导出分别为 8.891934/6.970361 CPU 秒，匹配为 28.783565/45.299261 秒。BBO visitor 合计访问 14,659,482,474 个缓存窗口条目；完整图唯一边为 43,664,741 与 90,700,052。16 个逻辑分区均执行，实际 worker 为 1；共 4,642 次扫描和 4,642 次 flush，驱动每次扫描结束都清空分区图。图续接阈值 128 MiB、分区预算 3 GiB、根状态 32 GiB、收尾 40 GiB 均沿用第一轮；最大分区状态 1,112,286,341 字节，没有裁剪候选。

原生响应为 372,292,920 次区间定位、265,542,424 次规则请求，其中缓存命中 20,388,547、未命中 245,153,877、排除重试 3,794；零一致性规则跳过 230,848,136。与 300164 的高缓存命中不同，长尾缓存命中约 7.68%。Python 的边、区间和动作去重计数见上段；原生规则请求与 Python 边查询口径不同，不能直接相减。普通重股的响应 CPU 仍小于 BBO 与归并，不能把所有损耗归于响应。

本次全部科学计数精确；响应 11,325 处、BBO 3,449 行变化全部为容差内近并列，缺陷与来源待核数均为 0，仍为 `passed=false / review_required`。三表身份与 r53 相同，24 项原生配对输出字节摘要也与 r53 完全相同；与 `review-300059-r60` 的响应和 BBO 审阅表逐字段相同，没有新增案例。两只本轮新股的新增行继续待审。比较范围为配对消费者及 BBO 支持/匹配，本轮未重新执行 F40 和完整正式列；第一轮正式列的边界结论保持原状态。

整个 r11 scope 含构建、检查、输入准备、Python、原生及比较探针，CPU/墙钟为 3,174.006258/3,174.275040 秒，平均 0.999915 核、峰值 47,345,745,920 字节、swap 0。原生配对平均 0.999741 核，占 16 核的 6.248%，原始窗口吞吐约 103.97 万位置/秒。这是单股在途的诊断，未测 16 股并发的内存带宽竞争。`perf` 权限不足，不能据本次计时确认硬件带宽假说。

原文 [r11](2026-10-27-pair-native-engine-evidence/round2-wangly-300059-r11.json.gz)：压缩 7,069,637 字节、解压 84,462,827 字节，SHA `5710016e14328caad2526170cff2b7513f79f9e41a2307b0bf796486d8000fbd`；[guard](2026-10-27-pair-native-engine-evidence/round2-wangly-diagnostic-r11-guard.json)；[逐例清单](2026-10-27-pair-native-engine-evidence/round2-review-300059-native-p16-r11/manifest.json)。基线源码已在本机 main 和 GitHub，报告前一项合入为 `c1b7bd30b14c459bad0d05b55e9c2672555ee939`；本节原文和审阅表同批提交。wenjie 临时检出为 `/tmp/wenjie-pair-engine-r2-20261028`，当前空闲，后续改动仅更新本任务检出。

首项候选复用 `PairPartition` 的原有 `pause_after_row`、`pair_partition_flush_bbo` 和 `_run_streamed_partitions`，只在达到现有图阈值或分区结束时 flush，避免扫描步长到达时提前清空尚未满的图。窗口、分数、完整图唯一键、来源顺序和全部预算保持原合同，收益待实测。现有固定分区与图续接检查已覆盖源码、计数和字节；将补充短扫描步长下的跨步保留检查。连续两项候选无可测收益时停止，科学方法需要变化时停止。

完整诊断快照 `53d781b91869322408d09fb7b95c2ab5d160bde8` 已经 `7ba0d46b20b065917f2c1618b206f3aea14fb950` 合入 main、推送，并核对远端包含。候选一的测量复用只读续接状态与一百万扫描位置的进度边界，在图未满时跨步保留；合成检查把步长缩为 127、图阈值设为 2 MiB，同时核对完整图、来源、计数、指纹、匹配、group 和 burst 的字节。检查通过，CPU 及最终处置见下节。

候选一快照 `18520dc8560d40e4b93fb9980fc1306f65000ada` 已经 `b05a700a2990bcf6fadba7de31d964f30ae0561d` 合入 main 并推送；wenjie 的 20 项 Linux 检查全部通过（2.38 秒）。长尾 CPU 在 wangly 共享锁后完成 r17 复测。

第二项候选针对已测的 600584 H3。复用 `BboGeometry::prepare` 的时间轴与窗口判定：提交、终止的上界只依赖旧单；3.11 秒下界和动作上界只依赖动作时间，均不依赖动作序号。现有实现按 `(旧单, 时间, 序号)` 每次重建都做四次二分查找；两份共享几何各重建 9,637,860 次。分别按各自依赖复用四个精确位置，窗口权重仍随序号逐次重算，不复用权重或放宽边界。已有重复撤单、px/act 共用几何、各幂次、完整图和续接检查用于核对。基准为 r11 的原生 1/16 分区 16.426084/16.068397 CPU 秒，改后 CPU 与比较器待实测；并行验证使用独立账户和冻结检出。

候选二快照 `45ee772b67812411758a8a205fb45a4e2a68e819` 已经 `dbf32915f9238bb63956e0076be93b8ff2d8feb9` 合入 main 并推送；wenjie 构建与 28 项检查全部通过（2.64 秒）。r18 完成 600584 H3 重复测量，r20 在 `18520dc8` 完成近时控制；wangly 的 r17 全程固定在 `18520dc8`，测量中未变更检出。

测量恢复复用 `evaluate_context` 的现有检查点、`compare_contexts` 与 `stream_bit_identity`，将已完成分项先写入检查点，再进入比较器，并明确标为待比较；比较异常时仍能保住完整计时与摘要。重复测量逐遍核对同分区插桩字节，act BBO 支持与匹配复用 `frame_bit_identity` 和数组 SHA 增加独立摘要。五项 Windows 检查通过，含比较器失败后的证据保留。这些是证据和恢复能力改动，不计入原生 CPU 候选的连续无收益次数。wenjie ext4 当前已用 6,883,808 / 10,000,000 KiB，约余 2.97 GiB；后续构建和诊断材料继续放 tmpfs，不在 ext4 新增大材料，也不清理其他线文件。

### 两项候选结果与停止

连续两项候选均未证明减少总 CPU，按 11.5 的停止条件结束优化，不再试第三项。两项性能实现均恢复到完整诊断基线 `53d781b9`，四个内核、绑定、控制器及对应测试文件与该基线逐文件核对一致；保留本轮分项、工作量计数和测量恢复能力，原生默认关闭。

| 候选 / 股票 | 基线总 CPU | 改后总 CPU | 结果 |
|---|---:|---:|---|
| 按图阈值归并，300059 / 2024-10-10 | 1,473.725070，r11 插桩 | 1,574.770400，r17 插桩 | 总 CPU 增加 6.86%，不采用 |
| 窗口边界复用，600584 H3 / 2026-06-30，1 分区 | 16.561832，近时控制 r20 | 16.810991，r18 | 未降低总 CPU，不采用 |
| 同项，16 分区 | 16.378438，近时控制 r20 | 16.609596，r18 | 未降低总 CPU，不采用 |

候选一的驱动归并从 588.590182 降到 516.902774 秒，扫描归并顶层从 1,361.206560 降到 1,322.168128 秒；扫描 4,676 次、实际 flush 4,630 次，少了步长到达时的归并。visitor 枚举、打分、结构、响应、BBO 更新分别为 55.384066、5.836778、4.200287、84.289193、649.958318 秒。收尾从 109.312590 升至 247.720528 秒，其中 BBO 导出与匹配从 89.989276 升至 236.534769 秒，两图导出 12.984233/23.307421，匹配 82.232967/117.712590 秒。已有分项收益被收尾变化抵消，不能据归并下降签收总 CPU。

两次沿用同一 BBO 导出、节点排序和 SciPy 匹配实现，候选没有改匹配算法。r17 复用了 Python 参照，没有先完整执行 Python，进程的初始化与内存分配历史不同；其 memory PSI 也有压力记录。现有计时不能把收尾上升全部归因于归并策略，更不能据此确认为某种硬件瓶颈。继续归因需要单独对齐收尾的冷暖和资源条件；本轮停止扩展。r17 scope 峰值 40,298,680,320 字节、swap 0，因未同时保留完整 Python 参照，不能与 r11 的 47,345,745,920 字节直接当作内存改进对照。

候选二 r18 的 Python 为 14.787192 秒，近时 r20 为 14.458738 秒，原 r11 为 14.215464 秒，显示环境和重复测量存在波动。r18 插桩 1/16 分区为 17.303767/16.940197 秒，r20 为 17.338163/17.199082 秒；插桩分项略降，而无插桩总 CPU 未降，不能据此保留窗口缓存。r18、r20 各重复三次，表中剔除首遍后取中位数。两次 Q_equity 身份、参数来源 SHA 和原生配对输出字节摘要相同；同次比较均使用同一份内存输入。沪市入口未保存跨运行的三表整体 SHA，不补称已完成这项跨次原始输入身份核验。

比较器结果：候选一输入身份、Python 科学代码未变，全部科学计数、BBO 计数和原生配对输出字节与 r11 精确相同，沿用 11,325 处响应与 3,449 行 BBO 的待审清单，无新增案例。候选二及近时控制的配对、校准 summary、px/act 支持均通过 E1，插桩与原生对应输出一致，没有边界翻转。两项均没有修改市场线文件，也没有全日、速度门或正式运行。

原文：[r17](2026-10-27-pair-native-engine-evidence/round2-wangly-300059-r17.json.gz)，SHA `619b8570042f036a148559f137b7aea6efc003708545604af40e6a97faa9c878`；[r18](2026-10-27-pair-native-engine-evidence/round2-wenjie-sse-600584-r18.json.gz)，SHA `1375d4c74c851e787c2ff6246ee58934265b5bd2e7f02e7519e5eb1fb29a740f`；[r20](2026-10-27-pair-native-engine-evidence/round2-wenjie-sse-600584-r20.json.gz)，SHA `6b701526f9f666f54d45aacdc4717c85ac88b43dcf52f89199ff2761b42c9218`。对应三个 guard 凭证同目录保留。源码快照与 main 合入 SHA 分别为 `18520dc8`/`b05a700a`、`45ee772b`/`dbf32915`，均已推送；测量恢复快照 `b332715f` 已经 `6b6c6148` 合入并推送。服务器检出仍在 `/tmp/wangly-pair-engine-r2-20261028` 和 `/tmp/wenjie-pair-engine-r2-20261028`，后续只做恢复核对、持久回读与本任务清理。

本轮没有证实 16 股并发的带宽竞争，也未新起股内 16 线程或全期墙钟试验；第一轮 r53 的股内并行记录仅作背景，不能作为本轮最终版本的新测速结论。已有边界继续未签收，市场线开关保持关闭。

### 最终版本、留存与清理

性能实现恢复快照为 `0c3c48df58c1b4e8971f2be0dc76794dab284577`，已通过普通合并 `c743f4b58ba07a24fa40d3b532bbfa93c86dc5bc` 进入本机 main 并推送，`ls-remote` 核对该 main SHA。两台本任务临时检出均获取并运行该精确快照；各自 8 项 Linux 核对通过（wangly 1.35 秒、wenjie 1.33 秒），覆盖测量检查点、严格参照复用、BBO 工作计数、固定分区和图续接。未再启动 Doris 或性能候选。四个性能文件与 `53d781b9` 一致，C++ SHA 为 `cf847415caf39332a774d6a988d99e10df604b95761d9e930115adf810cd9727`，两台最终库 SHA 均为 `2cff198da21a1874bb0580c94142087a6acec1cabb2bfb4f4d52091509fea2c4`。

逐例翻转最终状态：300076 的 6 行 BBO、000629 的 9 处响应和 1 行 BBO 为本轮新增；300164 的 631/698、300059 的 11,325/3,449（响应/BBO）均已在第一轮列出，连续性已核验，仍全部待审。沪市指定两股及候选二、近时控制没有翻转。没有新增缺陷或来源待核案例；本轮没有签收这些选择变化，也没有完成市场线集成。

公司存储唯一留存前缀为 `/home/<账户>/hdd-store/outputs/sirui/pair-native-engine-20261027/round2-retained-20261029/`。包内保留正式 CPU 原文、必要失败检查点、响应计数、比较器结果、选股摘要、guard 读回及两份测量基线的精确构建；不含原始行情或候选图。`manifest.json` 逐成员登记字节和 SHA，`RESTORE.md` 记录源码、参数、CSV 与输入重取的恢复边界。冻结参数继续唯一引用 wenjie `retained-r70/frozen-parameter-sources.json.gz`，规范包再次回读为 `a37471e3299de761a4a88441af4c3d9736c5d1b25a80d991722e92129d413380`，十个展开文件身份相同。本轮材料用于分项复核与边界审阅，最晚 2026-11-28 复查，未另建永久重复参数包。

| 账户 | 包字节 / 成员数 | 包 SHA-256 | 含清理凭证的总留存字节 |
|---|---:|---|---:|
| wangly | 10,724,672 / 76 | `6e0519796853704cf1fa450885130add04153d0698c83c1f8761a3f45ea13bf5` | 11,042,885 |
| wenjie | 1,135,461 / 93 | `c0bb69cc3eebed0f30512352938e45142d82be7d9cf615bb900bef5f236b2b24` | 1,455,273 |

两包均在上传后及移除 worktree 后完成整包和逐成员回读；五个留存对象最后于 2026-10-28 20:02 UTC 再核 SHA。S3 账户摘要仍为 wangly 277,511,904,104/500,000,000,000 字节、wenjie 155,080,567,160/644,245,094,400 字节，摘要可能延迟，不用该全桶差值代替上述实测新增量。最终 ext4 已用分别为 6,622,776 和 6,569,192 KiB，配额各 10,000,000 KiB；本轮只清理 tmpfs 载荷，不宣称释放 ext4 或 S3 空间。

清理前核对全部文件大小、mtime、SHA、属主、设备和 `/proc` 的 cwd/maps/fd 引用；无任务引用，仅 systemd、sd-pam 和 SSH 会话受保护的读取拒绝有记录。pytest 的内部 current 链接只删除链接本身。wangly 普通删除 2,012 个自有未跟踪文件，wenjie 为 2,038 个，再用无 force 的 `git worktree remove` 移除检出。两个原路径 `/tmp/wangly-pair-engine-r2-20261028`、`/tmp/wenjie-pair-engine-r2-20261028` 及登记均已消失，回读暂存目录也已移除。检出清单的逻辑字节分别为 292,747,023/224,683,709，分配字节为 304,259,072/236,253,184；额外回读暂存清理 32,492,229/3,726,195 逻辑字节。两条市场线的运行检出文件未由本任务更新，规范检出 HEAD 分别仍为 `02feea21c6c67308e1de623ed5fea5ab34ee7301` 和 `90dbdac9f3db3db644ba32b2913408968c26cf61`。

留存及删除凭证：[wangly 最终核对](2026-10-27-pair-native-engine-evidence/round2-wangly-final-closeout.json)、[wenjie 最终核对](2026-10-27-pair-native-engine-evidence/round2-wenjie-final-closeout.json)、[wangly 清理结果](2026-10-27-pair-native-engine-evidence/round2-wangly-cleanup-result.json)、[wenjie 清理结果](2026-10-27-pair-native-engine-evidence/round2-wenjie-cleanup-result.json)，同目录保留两份完整清单、预检和留存回执。Windows 原始检查日志按原字节压缩在 [检查包](2026-10-27-pair-native-engine-evidence/round2-windows-checks.json.gz)，26 个文件共 25,010 字节，包 7,808 字节，SHA `0ff2d4e23f826150eeacc240d947400d8f4cd5cba6a88e6742367a980bb54236`。

本机按要求保留 `D:\MG\pair-native-engine-20261027`。其中 40 个本轮测试夹具、参数重复副本和中间日志的 PowerShell 普通删除请求，在创建进程前被工具返回 `blocked by policy`；工具未给具体匹配规则或自动审批记录。复查 40 个文件全部仍在、SHA 未变，20 个目录仍在，删除为 0，待处理逻辑字节 1,479,368。当前审批策略为 `never`，没有正式审批路径；默认配置未改，也未换方式重试。见[本机计划](2026-10-27-pair-native-engine-evidence/round2-local-cleanup-plan.json)及[拒绝与复查结果](2026-10-27-pair-native-engine-evidence/round2-local-cleanup-result.json)。这部分本机清理未完成，不影响已推送源码、公司存储证据和已完成的服务器清理。

## 第三轮：同算法对照

六只指定股票已完成同算法配对和F40对照，已列的16119处响应/BBO近并列差异全部消失。300059单线程单遍配对CPU由1561.525286降至1218.362283秒，减少21.98%；墙钟由1564.985162降至1220.227531秒，减少22.03%。600584 H2有超过重复波动的4.44%收益；普通样本未普遍提速。

R8满足后执行三项专属优化。最终只保留生产批只读标签复用：600584 H3原生CPU由14.632201降至14.218776秒，仍高于同期Python的13.948812秒。其后两项均无可测总CPU收益，按规则停止。原生开关保持关闭，没有接入市场线。

这是一条共享Python生产编排、替换部分C++叶内核的实验路径。共享NumPy/Numba、准备及收尾完整计入总CPU；它不能被称为纯C++引擎。证据回答这些正式批次和输入下的同算法性能，不代表完整市场或正式下游因子已通过。

### 范围、配置与逐段清单

执行依据是 `PLAN/2026-10-27-factor-speedup.md` 第11.6节R7–R10。清单检查点 `108b0b9a`、对齐完成检查点 `8f6bce40` 均已先行提交并进入GitHub main，随后继续执行。对齐项不计入R8无收益次数。仅使用指定六股，单股在途、单线程、一个生产流；没有001391、全日、线程矩阵或速度门。

本机沿用 `D:\MG\pair-native-engine-20261027`，从当时最新 `origin/main` 的 `f3559ef18bfd362c4db06613aad53f62704fce15` 开始。下表Python入口行号固定在该快照，路径相对 `因子/algobench/`；原生新增接口行号固定在最终源码快照 `2d0cf3463cf5d534f5ada9c48411aec76cb95b98`。`N`为 `native/pair_engine.cpp`，未注明文件的原生Python接口位于 `src/algobench/formal_pair_native.py`。

深市由 `formal_engine` 正式装配plan、响应和BBO collector；speed v6/v7均为 `pair_batch_workers=1`、`production_pair_sharding.enabled=false`。正式模型328有registry时，`_StockDayExecution._build_artifacts` 选择count-proxy批配置。沪市H2只有观测sink，H3为结构plan、px/act双变体和staged F40，两者不经股内分片。实际六股批配置均为2048撤单、1000000原始位置、250000 Parquet行组；8192/2000000是另一默认配置，未在本轮替代正式配置。窗口3.11秒；各市场门槛、科学参数及审计选项取自各自正式上下文。

| 段 | Python生产入口及算法 | 原生对齐路径与复用决定 | 状态 |
|---|---|---|---|
| 输入准备 | `formal_pair_stream.py:865`，`formal_pairing._prepare_order_columns:1087`、`_flatten_cancel_columns:1213`、`_build_child_event_csr:1255`；同股一次准备列数组与 CSR | 共享同一准备函数及CSR；不另建输入模型。 | 一致；共享编排或同算法叶内核 |
| 区段、价差、tick 投影 | `formal_pair_stream.py:902`，`_encode_segments:1334`、`_prepare_spread_lookup:1453`、`_prepare_pair_tick_projection:2851` | 共享区段、价差和tick投影；ctypes连续数组准备计入原生总量。 | 一致；共享编排或同算法叶内核 |
| 撤单块与输出批边界 | `formal_pairing._iter_candidate_pair_windows:1774`、`_iter_grouped_time_pair_windows:1711`；先按 cancel_batch_size，再按 max_pairs_per_batch 对原始遍历位置切块，保留门槛后的候选批 | 同一正式窗口迭代器及批次驱动；workspace不足报错，不内部切批。 | 一致；共享编排或同算法叶内核 |
| 枚举与基础排除 | 同侧同区段时间索引；条件满足时走 grouped-time，完整审计时复用 `formal_pair_counts.complete_enumeration_counts`，一般分支按时间/seq 较短窗口选取并恢复规范位置序 | 共享索引、grouped-time条件与fallback；原数组叶循环用 `formal_pair_native.filter_window:427`。 | 一致；共享编排或同算法叶内核 |
| 数量、价格门槛 | `_candidate_record_batch:3433` 调 `_evaluate_candidate_gates_vectorized:2871`；NumPy 双数量参照、普通/特殊通道、按固定顺序记拒绝数 | `gate_many:509` / N `pair_gate_many_production:2559`；同批、同拒绝顺序、同数学内核。 | 一致；共享编排或同算法叶内核 |
| overlap 与 sequence | `_candidate_record_batch` 用相同 child lookup 查询，保留 cancel_first 与存活/成交过的 replace_first | 直接复用公共批内overlap、sequence与价格可观测性判断。 | 一致；共享编排或同算法叶内核 |
| Arrow / 数组视图 | `formal_pair_stream.py:1137`；所有 sink 有 consume_view 时不编码 Arrow，否则用相同投影 schema | 共享正式view/Arrow分支和投影schema，物化成本完整计入。 | 一致；共享编排或同算法叶内核 |
| 价格审计 | `_merge_price_tick_accumulator` 汇总每个生产批的直方图、lane 与 scalar reconciliation | 共享逐批价格审计、直方图、lane和scalar reconciliation。 | 一致；共享编排或同算法叶内核 |
| H2 观测 | `CalibrationObservabilitySink:2672` 包装 `_StreamingCalibrationSummarySink`；按窗口 mask 后，批量 histogram/support | 共享正式观测sink、mask、histogram及support；本段不宣称移植C++。 | 一致；共享编排或同算法叶内核 |
| 多签名打分 | `PairReducerSink._score_view_signature_arrays:2911`；sequence 投影，按 time/qty/price 键缓存，NumPy 按固定顺序计算 exp/power/multiply，display-only 最后 mask | `score_many:350` / N `pair_score_many_production:2366`；同sequence、缓存键、有效行和运算顺序；生产只读标签减少绑定扫描。 | 一致；共享编排或同算法叶内核 |
| local | `ArrayLocalBestPairReducer` / `LocalBestPairReducer`；score 最大，再 abs_dt、replacement seq、ID，完全并列按正式先后规则；保留胜出行 | 公共数组reducer状态与finish；同批 `local_best_offsets:406`，相同tie键。 | 一致；共享编排或同算法叶内核 |
| split / merge | `_BoundedGroupReducer`，固定 group_max_orders，按时间差、event 差、序号、原始 ordinal 插入，有限状态 | 公共有界状态与finish，同序 `group_update:550`；不分区归并。 | 一致；共享编排或同算法叶内核 |
| burst | `_ArrayBurstReducer`，候选顺序并查集，几何累计与 first-seen 归约 | 公共并查集状态与finish，同序 `burst_union:574`。 | 一致；共享编排或同算法叶内核 |
| 普通 transform | `PairReducerSink.bind_context:2011`、`consume_view:2121`；公共数组/legacy 分支，单 factor 异常单独保留 | 共享正式数组/legacy函数及单factor异常隔离，不另造transform定义。 | 一致；共享编排或同算法叶内核 |
| 响应动作 | `ResponseBatchEvaluator._batch_action_profiles:4606`，按参数签名缓存，公开变体调用 public_response_profiles | 共享正式参数签名及action分组；`response_profiles:627`只替换数组叶循环。 | 一致；共享编排或同算法叶内核 |
| 响应去重与剪枝 | `evaluate:5573`、`_evaluate_signature_frame:5619`；零动作、输出上界、可选 adaptive pilot 都按正式条件；`_time_weighted_batch_lookup:4036` 用整批唯一范围、按 action/winner 连续 run 去重 | 共享正式evaluate/lookup的整批unique、run去重、零动作、adaptive及上界分支。 | 一致；共享编排或同算法叶内核 |
| 响应 RMQ / 排除 | `_time_weighted_batch_rule_range_winners_no_exclusion:3588`；完整 block 的 sparse argmax 加两个边界扫描，最新位置赢同分；触发订单排除时逐区间扫描 | `formal_pair_native_batch.response_range_winners:48`、`response_excluding_winners:69`；N `pair_response_range:2979` / `pair_response_excluding:3002`，同RMQ、边界扫描及排除逻辑。 | 一致；共享编排或同算法叶内核 |
| 响应获胜者与审计 | `_response_group_scores_impl:254`、`ResponseArrayLocalBestReducer`；按原 rule 顺序和本地稳定键选取；正式 candidate state / evidence | 共享批内归约、稳定键、完整证据及finish；`response_group_scores:644`复用同叶算法。 | 一致；共享编排或同算法叶内核 |
| BBO 输入 / 动作分组 | `BboResponseInputs.prepare_pairs:1125`、`prepare_zero_penalty_actions:1177`，按旧单和 action_ts/seq 分组，按各分支合同排序幅度与来源 | 直接复用正式prepare、旧单/action分组、source ordinal及变体身份。 | 一致；共享编排或同算法叶内核 |
| BBO 零罚支持 | `_consume_grouped:1522`、`_consume_actions:1533`；组内幅度最大值、严格正乘积计数 | 共享组内最大幅度、窗口和严格正计数组织；N `pair_bbo_weighted_support:3025`只接公共已计算核。 | 一致；共享编排或同算法叶内核 |
| 沪市 px/act 共用窗口 | `consume_zero_penalty_variants:1367`；`_positive_window_products:1290` 与 `_counted_response_windows:1311`；100000 窗口对阈值，65536 action 块、250ms 桶，保留下溢 fallback | 共享100000窗口对、65536 action块、250ms桶及下溢fallback，保留px/act双输出。 | 一致；共享编排或同算法叶内核 |
| BBO 完整图分支 | `_consume_actions`：候选数 ≥1000000 且允许 range index、核单调、密度 ≥16 时用 `BboRangeIndex`；否则 ≥65536 用 event 分组，余下 direct；interval accumulator 的能力标记也参与分支 | 共享候选数1000000/65536、密度16、单调核及能力标记分支；三个公共累加器接C++写图叶；N `pair_bbo_range_query:3054`保持原树访问、上界与tie。 | 一致；共享编排或同算法叶内核 |
| BBO 正边、同分与全局匹配 | `_product_ranges`、graph 的 (event, side, replacement) 整数键、来源 tie；`.match:571` 规范节点排序，256 节点内 dense，超过用原稀疏 solver | 共享图键、节点序、来源tie及256节点dense/稀疏分支；复用既有相同solver及N `pair_bbo_graph_ranges:2187`等写图接口。 | 一致；共享编排或同算法叶内核 |
| F40 候选 | `formal_structural_calibration._f40_weighted_blocks:707`；p=1 且尺度有限时 `linear_candidate_blocks`，原始候选块 `_F40_CANDIDATE_PAIR_BATCH`，线性上界剪枝，最终 log/exp 在 NumPy 批量计算；否则 ragged fallback | 共享生产p=1分支、原始候选块、线性剪枝及NumPy最终权重；N `pair_f40_linear_features:3118`替换同features循环，其余走共同fallback。 | 一致；共享编排或同算法叶内核 |
| F40 在两市场的边界 | 深市正式评分在配对流之后；沪市 H3 `collect_structural(staged_f40=True)` 只输出 F40 source，候选与匹配在后续 staged 消费 | 深市配对后生产F40、沪市H3 staged F40单列测量；H2无F40。 | 一致；共享编排或同算法叶内核 |
| 指纹与替换单身份 | `PairStreamSummarySink.consume_view:283` 每个实际候选批增量 hash，并合并 sorted unique 替换单 | 共享正式逐批流式hash与替换单身份，不按原始位置预分配。 | 一致；共享编排或同算法叶内核 |
| 股内分片 | 两市场当前关闭；一个生产流到公共 finish | 两市场一个生产流；threads=1，logical_partitions=1；自动分区不再固定16。 | 一致；共享编排或同算法叶内核 |
| 收尾 / 最终输出 | `_PairSinkDispatcher.finish:446` 先纯内存 reducer，再发布 sink；保留 local/group/burst/transform/BBO、统计、异常和 summary | 共享dispatcher.finish、内存reducer/发布事务顺序及全部科学输出；绑定和重建均计入。 | 一致；共享编排或同算法叶内核 |

对齐路径为默认关闭的 `PairNativeExecution.production_algorithms`，要求 `fused_stock=False`、threads=1、logical_partitions为0或1。原批放不进workspace即明确报错，不改变批边界。旧诊断接口仍允许显式指定分区，本轮没有调用；自动分区已改为1。

多签名评分和门槛按同sequence投影、分量缓存、有效行及运算顺序执行。普通exp/log/sqrt/power借用冻结NumPy 2.4.6的float64 ufunc loop；特殊价格衰减沿用 `positive_exponential_decay_array → exponential_array_exact` 的标量libm exp。绑定检查 `numpy_1.24_ufunc_call_info` capsule ABI、dtype和无GIL条件，持有capsule覆盖C++调用；环境不符即拒绝。没有修改科学门槛、打分公式或选择键。

### 计时、复用与等价口径

`scripts/benchmark_pair_native_round3.py` 在相同 `produce_pair_candidate_stream` 边界测无插桩process CPU和墙钟，Python/原生交替并重建sink状态。小股六次、300164和600584三次，各去首遍取中位数；独立再跑一次分段诊断。可测收益采用保守判据：中位数差值大于两侧保留范围宽度之和。300059按计划单次，只有落入Python约3%重复波动内才追加；本次21.98%不触发追加。单次结果不称为重复稳定性证明。

Python科学实现及计时边界已有变动，未复用第二轮CPU，所有指定对照重新计时。深市四股配对的三表原始行序身份、runtime和输出域均与旧参照相同，新Python输出字节也相同。两侧使用同次内存输入；所有非计时流计数、E1表、离散输出、后端重复字节、独立诊断字节、生产批行数及身份哈希通过。跨后端最终输出也逐位相同，沪市包含px/act匹配与支持。

[派生汇总](2026-10-27-pair-native-engine-evidence/round3-final-analysis.json.gz)绑定19份原始测量文件SHA，含28个阶段记录；[完整分段CPU](2026-10-27-pair-native-engine-evidence/round3-stage-cpu.csv.gz)列出993条观测，保留inclusive/exclusive CPU、调用次数、后端和原始来源。缺失分支表示该样本没有触发，不填造CPU；同阈值组件检查覆盖这些分支。判定只用无插桩总量，分段表只作诊断。

### 同算法配对结果

以下均为秒，源码 `318d836cd380a64bb58031e8f3ac4af4e527a03f` / `build-r03`，在两账户实际运行；专属优化结果另列。

| 股票 / 阶段 | Python CPU | 原生CPU | 保留遍范围：Python / 原生 | 判断 |
|---|---:|---:|---|---|
| 300076 | 0.056569 | 0.058166 | 0.056139–0.059206 / 0.057717–0.060716 | 未证实收益 |
| 000629 | 0.128453 | 0.129601 | 0.126129–0.151302 / 0.124796–0.143095 | 未证实收益 |
| 300164 | 11.461921 | 11.621308 | 11.425312–11.498531 / 11.501789–11.740827 | 未证实收益 |
| 300059 | 1561.525286 | 1218.362283 | 单次 | 单次降低21.98% |
| 603322 H2 | 0.005430 | 0.005864 | 0.005324–0.006937 / 0.005353–0.006960 | 未证实收益 |
| 603322 H3 | 0.010159 | 0.011185 | 0.009802–0.010975 / 0.010939–0.012121 | 未证实收益 |
| 600584 H2 | 4.648513 | 4.442221 | 4.619570–4.677457 / 4.422613–4.461828 | 降低4.44%，超过波动 |
| 600584 H3 | 13.939674 | 14.632201 | 13.932184–13.947165 / 14.526161–14.738241 | 增加4.97% |

600584 H2差0.206293秒，大于两侧范围宽度之和0.097103秒；吞吐约449万/470万最终候选每CPU秒。300059扫描1532664339个原始位置、输出62048820条候选、99批，最大输出批998610行；吞吐39736/50928最终候选每CPU秒。原始位置含拒绝项，不与最终候选吞吐混用。

300059独立诊断CPU为Python1468.779866秒、原生1151.007252秒，分别比无插桩遍低约5.9%/5.5%，存在未隔离原因的跨遍漂移；它们不作为第二次无插桩重复。该股BBO事件分组写图Python912.3089秒，普通ranges145.7967秒；原生相应公共组织42.4538/3.4602秒，C++共享 `pair_bbo_graph_ranges` 677.4792秒，另有各绑定准备成本。公共BBO动作组织140.0186/136.8913秒、加权窗口69.6902/69.3897秒、匹配重建56.9676/57.3173秒均未藏到计时边界外。

实际进入C++的成本占比如下，分母均为各自独立原生诊断；共享实现及绑定不计为C++。

| 股票 / 阶段 | Python诊断CPU | 原生诊断CPU | 原生C++ exclusive CPU | 占原生诊断 |
|---|---:|---:|---:|---:|
| 300076 | 0.060632 | 0.064677 | 0.000575 | 0.89% |
| 000629 | 0.142104 | 0.150572 | 0.003784 | 2.51% |
| 300164 | 11.645564 | 11.364691 | 1.190981 | 10.48% |
| 300059 | 1468.779866 | 1151.007252 | 700.230418 | 60.84% |
| 603322 H2 | 0.005609 | 0.005481 | 0.000159 | 2.90% |
| 603322 H3 | 0.011706 | 0.012503 | 0.000327 | 2.61% |
| 600584 H2 | 4.802332 | 4.591263 | 0.594826 | 12.96% |
| 600584 H3 | 14.216809 | 14.699427 | 1.068973 | 7.27% |

300059的BBO ranges占C++诊断时间96.75%。600584 H3主要成本仍为公共BBO：动作分组3.197472秒、加权窗口2.661884秒、counted/pruned准备1.418803秒；对齐版评分绑定1.081265秒高于C++评分0.403398秒，构成R8第一项的依据。

原始凭证为 `round3-wangly-{300076-r03,000629-r01,300164-r01,300059-r01}.json.gz` 及 `round3-wenjie-{603322,600584}-r02.json.gz`。300059完整文件SHA `d2d410b0eaf5f4c2b45ecff6621ef6bfad530689516956a7268895f2b4a08c52`。

### 已列边界逐例核对

| 股票 | 旧响应案例 | 旧BBO行 | 本轮剩余差异 |
|---|---:|---:|---:|
| 300076 | 0 | 6 | 0 |
| 000629 | 9 | 1 | 0 |
| 300164 | 631 | 698 | 0 |
| 300059 | 11325 | 3449 | 0 |

[逐例凭证](2026-10-27-pair-native-engine-evidence/round3-boundary-resolution.json.gz)含16119行，将旧CSV路径、字节SHA、行号、行内容SHA、案例键与当前同输入/runtime/输出域、逐位通过证明绑定。前三股旧1/16分区CSV案例集合也已核对相同，不重复计数。没有待完成股票。早期正式因子下游131/139行未重跑，不将配对域的逐位证明扩成市场集成验收。

### F40独立结果

F40使用正式episode→候选→匹配→路径计算，单线程、side/component worker为1，原图预算48 GiB。深市候选预算1 GiB；沪市按已冻结staged参数和各阶段正式配置运行，不重新定参。F40不计入配对CPU，也不作为R8触发条件。

| 股票 / F40阶段 | Python CPU | 原生CPU | 保留范围：Python / 原生 | 判断 |
|---|---:|---:|---|---|
| 300076 production | 0.025493 | 0.025557 | 0.025470–0.026246 / 0.025472–0.026295 | 未证实收益 |
| 000629 production | 0.064712 | 0.064379 | 0.064053–0.070940 / 0.063599–0.091205 | 未证实收益 |
| 300164 production | 1.822669 | 1.803636 | 1.818558–1.826781 / 1.802185–1.805087 | 超过重复波动 |
| 300059 production | 73.631716 | 69.246582 | 单次 | 单次降低5.96% |
| 603322 episode | 0.001591 | 0.001602 | 0.001551–0.001623 / 0.001590–0.001631 | 未证实收益 |
| 603322 anchor | 0.006119 | 0.006122 | 0.006038–0.006185 / 0.006055–0.006143 | 未证实收益 |
| 603322 cost | 0.006955 | 0.007058 | 0.006934–0.007011 / 0.006982–0.007101 | 未证实收益 |
| 603322 match_1 | 0.019922 | 0.020047 | 0.019754–0.020031 / 0.020019–0.020259 | 未证实收益 |
| 600584 episode | 0.036128 | 0.036436 | 0.035814–0.036442 / 0.036129–0.036743 | 未证实收益 |
| 600584 anchor | 0.110090 | 0.110515 | 0.108674–0.111506 / 0.106083–0.114946 | 未证实收益 |
| 600584 cost | 1.138839 | 1.120988 | 1.138052–1.139626 / 1.120435–1.121540 | 超过重复波动 |
| 600584 match_1 | 9.382078 | 8.023698 | 9.339098–9.425058 / 7.992884–8.054511 | 超过重复波动 |

深市四股在318d836c/build-r03运行，输出matches、scores、evidence、支持及重复/诊断字节全部通过。000629、300164、300059三表身份与配对相同。300076的order/cancel相同，但trade原始行序值SHA不同；未据行数相同推断只是重排，也未复用旧参照。本次该股两后端使用同一份内存输入，其跨运行局限保留。

沪市F40在 `c3e5753d5bc9be4dfec828aadc90c3a7f4f3e121` /build-r01运行，冻结staged参数来源 `/home/wenjie/hdd-store/outputs/sirui/sse-h2-h3-speed-20261027/r11-raw6-r01/f40/f40_stages.json`，SHA `e29f7f830f8597fb4e91dbfcec9217555a646bf60a3d70ecb0c729a6a5f9e959`。候选共享最终NumPy权重；不把后续评分数学对齐改动套到该历史构建。两股四阶段所有支持、离散和字节比较通过。

F40规范事件从 `_SharedArtifactBuild` 向正式producer交接处取得，保留最终可观测性投影；部分sink上下文不能替代完整frame。300059 F40为单次，不能证明重复稳定性。原文为 `round3-wenjie-<深市股票>-f40-r01.json.gz`、`round3-wenjie-<沪市股票>-f40-r02.json.gz`。

### R8专属优化与停止条件

必做对齐全部完成后，600584 H2及300059满足R8，才开始专属优化。每项继续使用规定重复数；仅测受影响的评分/绑定合同、600584 H3及深市普通样本。长尾已有完整对齐证据，标签最大行轴以1000003行组件覆盖，没有为绑定变化重跑300059。累计准备和检查超过一小时后，按规约缩减为这些相关检查。

| 候选及实际源码 | 600584 H3原生CPU中位数 / 范围 | 000629原生CPU中位数 / 范围 | 决定 |
|---|---|---|---|
| 对齐版318d836c | 14.632201 / 14.526161–14.738241 | 0.129601 / 0.124796–0.143095 | 专属优化基线 |
| 生产批只读标签77743304 | 14.218776 / 14.205726–14.231825 | 0.126890 / 0.125521–0.129903 | H3减少0.413425秒，超过前后范围和0.238179秒；保留 |
| 批内价格行校验复用c8ecf4fe | 14.260151 / 13.981618–14.538683 | 0.134865 / 0.131015–0.138922 | 无可测收益，连续计数1 |
| C++按覆盖范围初始化f664eec7 | 14.687818 / 14.540443–14.835194 | 0.127349 / 0.124970–0.131482 | 无可测收益，连续计数2，停止 |

两项未保留候选均与标签版比较；第三项不叠加第二项。每次三表身份及全部输出字节与标签版相同，E1、离散、重复/诊断字节、生产批次哈希通过。同期Python H3分别为13.948812、14.106988、14.082376秒；未把Python跨遍漂移当原生收益。标签版300164为11.144315秒，但对齐版差0.476993秒小于两侧原生范围宽度和0.495218秒，不称为可测优化收益。

最终源码只保留 `_candidate_record_batch` 已有cancel_first/price lane生成的只读int8标签；复用view切片/筛选行轴及原 `score_many` 数学，无评分sink不生成标签，外部输入仍做原通用校验。标签不进入科学schema、Arrow或指纹。实际评分入口命中600584的89/89、000629的1/1、300164的10/10批。标签版H3评分绑定诊断降至0.370899秒，候选物化增至1.203265秒；新增准备成本已计入14.218776秒总CPU。

最终生产源码 `2d0cf3463cf5d534f5ada9c48411aec76cb95b98` 与77743304的src/native逐文件相同；测试补充后续签名、其他sequence、下一批非法值和全部空位位模式的合同。wenjie实际同步最终源码，复用源SHA一致的build-r03，46项Linux检查全过（3.94秒）。原生默认 `enabled=False`、`production_algorithms=False`，两市场配置未修改。

### 检查、运行资源与真实限制

两账户build-r03各完成65项相关Linux检查，4.14/4.26秒，覆盖数学位模式、生产批次、响应RMQ/排除、BBO counted/pruned/下溢、range树与图来源、F40、local/group/burst及测量边界。标签版43项通过（2.48秒），第二项补跑46项通过（18.48秒），第三项46项通过（4.44秒），最终源码46项通过（3.94秒）。Windows只记实际通过的配置、view行轴、ufunc和测量合同检查；Linux专用用例跳过不计通过。

保留实际未通过记录：300076-r01因临时稀疏检出缺正式参数凭证而在取数前退出；F40-r01缺完整canonical frame，未产生F40计时；300076-r02有3行BBO离散差异；math-r02为54通过/11失败。它们均不计验收，通过补齐正式凭证、使用完整交接frame、同数学内核及正确导入路径后，最终对应运行通过。R8第二项测试变量误名导致4通过/42跳过，更正后单独补跑46项全过。测量预期的ContextReady交接异常不等于失败，完成状态以error字段、比较结果和guard退出码共同判断。

复用账户共享heavy_task锁、16核上限、100 GiB guard、swap0；本轮刻意单股单线程以满足R10，不能将约1核使用率写成16核计算加速。取数遵守同日/有界页和正式网关；行情三表及完整候选图只驻内存，没有原始数据落盘。代表scope如下，范围包含准备、各重复及独立诊断，不能当单次配对：

| 运行 | CPU / 墙钟秒 | 平均有效核 | 内存峰值字节 | 规范guard SHA |
|---|---:|---:|---:|---|
| wangly 300059-r01 | 5523.131461 / 5530.211265 | 0.998720 | 37989322752 | 44c099fb1cc20185f795d9cb8e105d312e553693d309f11fd77b7f88ca1925d5 |
| wenjie szse-f40-r01 | 354.456970 / 358.765259 | 0.987991 | 14057074688 | 7000b63e8b5fb1c792b33a150b3031a04c000e576fa0c172197018415c181554 |
| wenjie sse-f40-r02 | 91.429292 / 94.473833 | 0.967774 | 2467397632 | 17c80c3ae4c0886e1f213b56db24336069014420c9d644d7f60e63a62c15fccc |
| wenjie 标签复用 | 295.096507 / 295.984657 | 0.996999 | 5074644992 | 87929647d50ea4906faa7af4c4171559576c6dcb0c5b4aeb89a582e879ecee2c |
| wenjie 校验复用 | 136.594324 / 137.187367 | 0.995677 | 1816088576 | b2c243dce5411d8e732c4cc828cd3c9b5bd6f7999aae9aa605bee1c734e44297 |
| wenjie 初始化 | 145.068187 / 146.137771 | 0.992681 | 1890664448 | 7ed04c0de6c49324285047206d6edc009144c141055d2762e192067da6a038e9 |
| wenjie 最终源码检查 | 4.528484 / 5.713646 | 0.792573 | 1119870976 | 6f86c3ac0418d7c26bc20120924f9c9696d65e20be54a61e72a123fee805dc3e |

上述scope均退出0、swap0、CPU节流0。guard原始字节以 `round3-*-guard.json` 保存，已核对SHA及Git换行规则。主会话配置及实际最新turn_context已核对为 `gpt-6.1-sol / xhigh`；本轮未调用其他模型或翻译入口。

### 留存、清理与四项交付状态

公司存储规范根为 `/home/<账户>/hdd-store/outputs/sirui/pair-native-engine-20261029/`。各包和manifest均完成完整GET/SHA回读，清理后再次核对；保存派生计时、输入/代码/参数身份、比较、必要日志、构建库及许可证，不含行情行或候选图。冻结参数包SHA `a37471e3299de761a4a88441af4c3d9736c5d1b25a80d991722e92129d413380`，展开10文件11615791字节，runtime SHA `5b608dd623287cce07666741b6d158230c8aa43b7323e48d77181dd6bc0c6aeb`；没有重新定参。

| 账户 / 保留包 | 字节 | SHA256 |
|---|---:|---|
| wangly retained-r3-alignment-r01 | 2320644 | 9a9527124e8dee0972b77fcd7f1a0c21fda1d3fba4f4eeb9a563393388851003 |
| wenjie retained-r3-alignment-r01 | 2372538 | 2c88c10fbe3921839ddf3d4125187f35e3150a48a312ba4722a608beb4383b65 |
| wenjie retained-r3-r8-r01 | 772497 | 08a87b8efbf5c032da5bac4523f1b784407f770c9fc384e078202ffbf4473d70 |

wenjie包合计3145035字节，wangly2320644字节，另有小型manifest、guard及清理凭证，两账户均远低于64 MiB预算。manifest原始字节在evidence压缩保存；读者为本轮算法、边界和性能复核，最晚2026-11-29复查。GitHub保留精确源码；恢复构建和冻结输入使用保留包，原始行情仍须按正式网关重新读取。

临时检出峰值清单为wangly90379644字节、wenjie155402520字节，均低于各1 GiB。清理前逐文件SHA、属主、设备、链接、已发布提交、运行引用和可写状态核对；先普通删除429/568个未跟踪及忽略文件，再对干净检出执行不带force的 `git worktree remove`。两个 `/tmp/<账户>-pair-engine-r3-20261029` 路径及注册均已消失。逻辑清理合计245782164字节，目标文件分配合计258600960字节；全盘净空间变化未测量，不能用目标分配替代账户配额净变化。清理后 `quota -w` 原字段blocks/limit分别为wangly 7392956/10000000、wenjie 6701328/10000000；工具另报tmpfs设备stat警告，未将这些系统盘读数当S3容量。

systemd用户管理器maps受权限保护；已核对它早于本轮目录创建，现存unit/timer配置无本轮路径。其他任务进程的cwd、参数、maps和fd无引用，共享venv及配置无本轮路径引用。没有停止其他计算、更新正式市场检出或清理共享Git对象/运行时。清理前后凭证为 `round3-<账户>-cleanup-{preflight,result}.json.gz`；清理回执和删除清单的临时副本在持久凭证核对后移除。本机指定工作目录保留；上一轮40个被拒删除文件及其他任务材料未处理。

| 状态 | 已核对事实 |
|---|---|
| 本机提交 | 最终生产源码2d0cf346已进入本机main；指定检出保留，src/native与已测77743304相同，最终46项检查通过。报告及证据按独立完整改动提交。 |
| GitHub推送 | main的2ca9860de6d01afef8484730db694c46d9648df5包含最终源码；标签、两项无收益比较及恢复提交均可追溯。最终报告及证据提交已核对在远端。共享main并发发布导致的非快进拒绝未记为成功；未强推或改写已发布历史。 |
| 服务器同步 | 两账户对齐测量实际同步318d836c；wenjie专属优化分别同步77743304、c8ecf4fe、f664eec7，最后同步2d0cf346。均先确认GitHub包含对应提交。正式市场检出未更新；本轮临时检出已清理。 |
| 服务器运行 | 指定六股配对、两市场F40、逐例复核和相关组件检查完成；最终源码检查在wenjie实际通过。R8连续两项无收益后停止，无市场线接入、全日运行或部署。 |
