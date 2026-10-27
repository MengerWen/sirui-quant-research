# 两市场共用配对 C++ 引擎

本任务执行 [结构提速计划](../../PLAN/2026-10-27-factor-speedup.md) E0–E5。离散结果精确比较，结构改写的浮点值按第 2 节比较；同版本确定性仍逐位验收。Python 路径保留，原生开关在验收前默认关闭。本任务只跑合成数据和单股，不运行整日、速度门或正式计算。

## 版本、隔离与资源

- 起点：`a9fe7e5322bc25cf0681e7fc00ed2786488fac05`，GitHub `MengerWen/sirui-quant-research` 的 `main` 已核对。
- 本机 detached worktree：`D:\MG\pair-native-engine-20261027`，用于隔离三条线的修改与测试；完整改动逐项进入共享 `main`、推送后再继续。
- 服务器 detached 稀疏 worktree：`/tmp/wenjie-pair-engine-20261027`、`/tmp/wangly-pair-engine-20261027` 当前均为 `1ff67c63abf076eb8f27ffff5afa55191f09a21f`，构建为 `native-build-r49`。基础检出包含 src/tests/configs/native、lowlat、snapshot、scripts、requirements 及实际导入所需的已登记证据；本线没有更新两市场线的运行目录。创建前两运行目录均干净，HEAD 分别为 `7c7ae17573ffb1ae6cab73a197b4323cf1f0ac9d` 和 `7bbddb1ba18b3ac81d9b607efd0188c7d65b2b5d`。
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

Windows 隔离测试通过 23 项，覆盖比较器、文件入口和现行速度门比较行为，测试本身 5.13 秒；控制器 6.46 秒、退出码 0。合成 100,000 行、4 列同值比较，原逐位入口 CPU 0.015625 秒 / 墙钟 0.006704 秒，共用容差入口 CPU 0.671875 秒 / 墙钟 0.815597 秒。这是单次冷入口诊断，包含身份构建开销，不是配对引擎性能结论；两者均通过。证据见 [合成比较计时](2026-10-27-pair-native-engine-evidence/e1-synthetic.json)。真实单股尚未验证；当前没有真实数据的边界翻转记录。合成边界用例正确返回待审，不自动放行。

调用示例：

```python
from algobench.formal_tolerance import frame_tolerance_comparison
result = frame_tolerance_comparison(reference, candidate,
    key_columns=("order_id",), discrete_columns=("selected",))
assert result["passed"]  # review_required 同样不会通过此门
```

实现提交：`dfb967fb3789829ff78d840a62adc095a901da8a`，已进入本机 `main` 并推送；远端 `refs/heads/main` 已核对。初次 HTTPS 推送遇到 TLS EOF，单次使用 HTTP/1.1 完成，未修改 Git 配置。

wenjie 指定提交在 `heavy_task`、16 核/100 GiB、swap 0 下通过 17 项 Linux 测试：测试 1.47 秒，命令活动墙钟 2.011535 秒，scope CPU 2.011803 秒、scope 墙钟 2.681650 秒、有效核 0.7502，内存峰值 168,038,400 字节、无 swap。测试是小规模串行比较，核利用率不代表原生重股并行表现。[guard 凭证](2026-10-27-pair-native-engine-evidence/wenjie-e1-guard-r01.json)记录实际解释器、源码版本和资源。

wangly 已同步本线稀疏 worktree；`heavy_task` 锁繁忙，guard 拒绝启动，未运行测试、未产生业务结果。此项排队，不阻塞后续本机工作。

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

当前迁移优先级保持完整门槛/多签名 → BBO/响应和动作准备 → transform/局部状态 → 分组/burst/F40/匹配。先消除调用层对象和重复投影，再处理已经在 Numba 中的叶循环。深市完整 self 汇总仍以其正式报告后续签收为准，不拿暖态单股替代全日排名。

深市完整剖析随后已签收：`a04c1a264fc0f67befbcdccc821773cab394c1e9`、2026-03-19，覆盖 16 个股票 worker 的 2878 次调用；归属 CPU 11,952.021 秒，与 guard 差 0.42%。完整配对生产根 2,289.779 秒、F40 422.489 秒、响应模板库 103.865 秒，合计 2,816.133 秒、占 23.56%。这些是插桩诊断 CPU，不能外推无插桩速度；完整配对根包括准备和收尾，不能用 stream 本身的 1,325.029 秒替代。原始 [汇总](2026-10-27-szse-speed-gate-evidence/full-profile-p75-r03-summary.json)据此将 F40 候选与匹配提前到下一项，其他覆盖范围不变。

E0 本身没有修改计算，组件前后 CPU 不适用；没有新增跨版本输出和边界翻转。E1 的提交与服务器位置见上节。E0 报告 SHA 在下一次里程碑补记。

## E2：原生接口与资源设计

E0 盘点和 E1 Linux 凭证已随 `ac9664e93a31b3c34e8f6e281869366ce29562de` 进入本机 main 并推送。E2 在本节记录后直接实施；当前没有等待设计审批。

输入以逐股只读列数组表示：身份/序号/ns 时间/CSR 偏移为 int64，side/type/lane/sequence 为小整数，数量、tick 投影和尺度为 float64。Python 持有 ndarray 的所有权，ctypes 的 C ABI 借用连续 buffer；普通调用保留引用到返回，逐股索引句柄则由 Python 绑定保持输入引用到句柄销毁。现有准备、回放、quote 校验与事务入口继续复用。

接口分为可单独核对的原生模块：窗口与门槛、多签名打分、局部最佳、响应/BBO、分组/burst、F40 与匹配。先让每个模块输出现行数组，用 E1 核对；再由逐股执行状态在同一个候选循环内调用它们，释放候选临时列，只保留需要的锚点、充分统计和正边图。最终 DataFrame 只在输出处生成。正边图不能用有损 cap 截断；超预算明确失败或按已经授权的 Python 回退重算，不能静默丢边。

多签名打分在一个逐候选循环中处理全部签名，共用 time/qty/price 分量；C++ 的幂、乘法及 time 开方顺序沿用 Python 参照，不把乘积改写为总指数。普通 exp 与严格正 marketability 的下溢夹紧保持各自合同。sequence 选择、display_only 和单签名 qty 门槛仍独立。初始组件核对允许输出有界 `[signature, component, row]` 数组，后续融合 reducer 后取消这些批级输出。

原生库通过独立构建脚本显式构建，沿用 AdaBoost 脚本的冻结参数、编译日志和不可覆盖 manifest 做法。统一参数为 `-O3 -std=c++20 -fPIC -shared -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off -march=x86-64 -mtune=generic -pthread`。两台服务器分别记录编译器版本、源码 SHA、命令、链接库和 `.so` SHA；运行时验证 manifest、源码、库和 ABI 一致，不在加载时联网或隐式编译。库身份通过执行 metadata 导出，市场线将它并入业务代码身份后再集成；不能仅凭 Python 文件 SHA 接纳原生运行。

执行配置为任务内 `PairNativeExecution`，默认关闭。显式启用时指定构建 manifest、原生线程上限和批工作区字节上限；缺库、坏 manifest、ABI 不符或预算不足均明确失败。Python 参照可通过关闭配置恢复，错误不会被静默吞掉。原生输出预算按行数和签名数预先计算，初始上限 256 MiB，线程工作区另计；不得同时启用旧股内分片和账本外原生并行。

股内并行按连续撤单区间拆分，列数组共享；候选顺序和状态合并按区间编号，不能按完成时刻。独立逐行打分可按连续行段分线程，局部最优按完整稳定键合并。几何和其他浮点归约保留规范输入顺序，避免线程数改变加法顺序。同版本的 1/4/8/16 线程输出逐位检查一次。新增线程只在现有 SharedCompute/ResourceLedger 取得额外 CPU 与内存预约后创建；准入失败退回单线程执行，不创建独立账本。外层仍由 heavy_task 串行调度。

这次是后端数值模块设计，已核对全局与插件技能清单，采用 `architecture-designer` 的约束/失败模式检查、`codebase-design` 的小接口和输出式测试、`domain-modeling` 的已有术语约束；没有改领域定义。视觉原型、网页、演示和艺术方向流程不用于数值引擎；设计按用户已定技术路线记录在本报告，不另建视觉交付或确认步骤。

## E3–E5 状态

### E3：多签名打分与稳定选择的组件验收

E2 设计提交为 `64f19a933c1f9e1440c60e2cf6bff1aec92394a2`。原生首批模块提交为 `a7b164541682ec200cedead594b3ae097923027b`；比较器的容差内诊断内存控制为 `329b581c1db2db73a179a804e4665ea6d1ddab8b`；合成 CPU 对照入口为 `ba22534f8d6ed4127be77d7673c503357f0ca330`。上述提交均进入本机 main 并已推送、核对远端；本线服务器检出已分别同步到 CPU 对照版本，市场线运行检出没有修改。

已接入、默认关闭的模块为：8 个分量输入的一次多签名打分、grouped-time 窗口的有界数量过滤、按完整整数键的局部最佳选择。打分保持逐项 exp/乘法/开方顺序，按 sequence 和分量参数复用；原生额外线程通过现有 ResourceLedger 预约，不能取得槽位时使用 1 线程。模块只是首批组件，完整候选门槛和全部 reducer 还没有合入一个 C++ 候选循环。

两服务器在 GCC 15.2、同一套冻结参数上构建，产出的 `.so` 字节相同：`7a7740058cf821db2447c7d922b16c5bb43709fa17f049b830ef8f1c7320b2ae`；源码 SHA 为 `25fc8151e2bd0ef67119f663cb06d58f0772669f0088476af9525e0eb0d7c3ad`。构建 manifest 记录在 [wenjie](2026-10-27-pair-native-engine-evidence/wenjie-build-r01.json)、[wangly](2026-10-27-pair-native-engine-evidence/wangly-build-r01.json)。加载器检查冻结参数、源码、库和 ABI，显式错误不静默回退。

Windows 关闭开关的回归为 65 项通过、19 项原生检查跳过；随后增加的完整 stream sink 检查在 Linux 执行。wenjie 原生组件 23 项通过（3.58 秒）；wangly 加比较器共 40 项通过（4.77 秒）。覆盖 3 种数量参照、3 种幂、3 种 sequence、含价/去价、共享分量、特殊通道下溢、有界窗口续接、拒绝计数、stream 胜出行/分组、稳定大整数键、资源归还和 1/4/8/16 线程逐位一致。两台证据分别见 [wenjie guard](2026-10-27-pair-native-engine-evidence/wenjie-components-guard-r01.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-components-guard-r01.json)。当前合成组件没有边界翻转；真实单股尚未验证。

CPU 对照在 wangly 的 `ba22534f`、heavy_task / 16 核 / 100 GiB 下运行：250,000 合成候选、8 个签名。参照是当前 `_score_view_signature_arrays`，复用同批 component_cache；不是复制 DataFrame 的旧入口。

| 配置 | CPU 秒 | 墙钟秒 | 有效核 | 候选/秒 |
|---|---:|---:|---:|---:|
| 当前 Python/NumPy 数组参照 | 0.056246 | 0.056246 | 1.0000 | 4,444,776 |
| C++ 1 线程 | 0.036487 | 0.036485 | 1.0000 | 6,852,126 |
| C++ 4 线程 | 0.052271 | 0.023086 | 2.2642 | 10,829,127 |
| C++ 8 线程 | 0.085269 | 0.036775 | 2.3187 | 6,798,101 |
| C++ 16 线程 | 0.057958 | 0.011505 | 5.0376 | 21,729,489 |

单线程 CPU 约降 35.1%；较高线程数在这个小批上增加了线程启动和资源准入开销，16 线程没有满核，不能据此给重股并行放行。默认仍为 1 线程，待实际重股测量后选择并行粒度。全部线程配置的分量均通过 E1，且与 1 线程逐位相同。原始精确数值见 [组件计时与比较](2026-10-27-pair-native-engine-evidence/wangly-component-cpu-r01.json)，[完整 guard](2026-10-27-pair-native-engine-evidence/wangly-component-cpu-guard-r01.json)峰值内存 435,011,584 字节、无 swap。该结果不外推完整配对流或全日速度。

### E3：BBO 零惩罚支持与局部选择

BBO 支持模块提交为 `e1f73b70c3b19f13d6d2a79908b7eb4584fa20e7`，索引检查与遍历融合提交为 `7bba2dfafa28647b2f81d561b71a9c8f7ee16a15`，均已在本机 main 提交、推送并核对 GitHub。C++ 在同一遍历内完成 BBO 资格、响应时间核、强度、各变体最大值和严格正乘积计数，支持 own/opposite、买卖方向、共享变体及单独 collector。区间计数/剪枝和动作准备继续复用原实现；有惩罚生产图、全局匹配尚未迁移。

wenjie 与 wangly 的 r03 均在该提交上通过 45 项原生检查，分别 1.22、1.23 秒；涵盖新增的越界索引在解引用前拒绝。两台编译结果一致：源码 SHA `5c7194a9248c9f8f6fe5ee0fad717fb5d50814101406e9696b4db1a9f90d003a`，库 SHA `acb43cf8f652845483cb252d965cca35e18226e1baa346a1cfea852f3b8c7d9c`。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r03.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r03.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-bbo-guard-r03.json)。只更新了本线 /tmp 检出。

| 模块与实际运行版本 | 合成规模 | 参照 CPU 秒 | 原生 CPU 秒 | 比较 |
|---|---|---:|---:|---|
| BBO 支持，`7bba2dfa` | 1,000,000 窗口、2 变体 | 0.010489 | 0.007952 | 支持值按 E1 通过；每变体正乘积计数均为 1,499,385 |
| 稳定局部选择，`e1f73b70` | 250,000 候选、10,870 赢家 | 0.004812 | 0.001652 | 胜出位置逐位一致 |

BBO 组件 CPU 约降 24.2%，局部选择约降 65.7%。两项是预热后的有界合成模块对照；局部选择函数从 `e1f73b70` 到 `7bba2dfa` 没有变动，没有把旧版本计时标成重测。各项参照保留当前 NumPy/Numba 数组实现。边界翻转为空；没有真实股票的边界结论。[BBO 对照](2026-10-27-pair-native-engine-evidence/wenjie-bbo-cpu-r03.json)、[局部选择对照](2026-10-27-pair-native-engine-evidence/wenjie-local-best-cpu-r02.json)、[wenjie r03 guard](2026-10-27-pair-native-engine-evidence/wenjie-bbo-guard-r03.json)保留版本、资源和完整比较结果；r03 scope CPU 2.984190 秒、峰值 192,401,408 字节、无 swap。

### E1：存储索引、大整数和跨行边界证据

`8f8794c64d24dbd48736a7fbe938470ba50714df` 保留 Arrow 实际存储的 pandas index 列，按位置对齐 null mask；整数/布尔直接逐值比较，不以摘要相等跳过值检查。离散身份同时编码精确整数 buffer 和缺失掩码。Windows 更新检查 20 项通过；`DecisionBoundary.downstream_rows` 可声明一例翻转影响的其他输出行，报告同时列出这些行中容差内的浮点变化。跨行证据提交为 `14e0a3ec070b9ad90bf816b376ef79832aabb8ac`，已在本机 main 并推送；GitHub `192f711e` 已包含该提交。wenjie 在指定 `14e0a3ec` 上通过同批 20 项 Linux 检查，测试 0.50 秒，见 [guard 凭证](2026-10-27-pair-native-engine-evidence/wenjie-e1-final-guard-r01.json)。

需要由用户转达深市线：`formal_exactness.frame_exactness_identity` 对 `int64[pyarrow]` 的 nullable 大整数有精度缺口。合成的 `[18014398509481985, null]` 与 `[18014398509481986, null]` 得到相同 values/null 摘要，见 [复现证据](2026-10-27-pair-native-engine-evidence/nullable-integer-identity-probe.json)。共用比较器已独立防止误放行；原身份函数归深市线，本线没有修改。深市线修复时须保留已有 v1 身份合同，逐项确认哪些入口实际使用 nullable Arrow 整数，不能据此直接声称既有生产结果受影响。

### E3：数量与价格门槛

`bc65a6ae49b14057c9a7770c2293814b41b605b9` 已进入本机 main、推送并在两台本线检出同步。C++ 的单遍门槛内核覆盖数量参照选择、可观测性、数量门槛、普通/特殊价格通道、marketability、价格硬门槛及各级拒绝分类。输入单位准备与输出遥测继续共用现行 Python 入口，标量核对、raw-gap 直方图及计数不另写一套实现。

两台 r04 各通过 69 项原生检查，wenjie 1.75 秒、wangly 1.78 秒。新增 24 组组合覆盖数量门槛 None/0/0.1/1、价格门槛 None/0/5、带/不带 tick 投影；逐项检查所有门槛数组、离散结果和完整价格遥测，边界翻转为空。两台编译的源码 SHA 均为 `f707ce962ee6373ecd94a4c8e9248da446f19191cf66fb9940b408a7093b900b`，库 SHA 均为 `0df24d0b3f15510c957d337c7fe3d0c7a9cb3a583f57d8cfcd1817bd29fed3a4`。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r04.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r04.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-gates-guard-r04.json)。

250,000 合成候选在当前数量/价格合同下保留 40,177 行；当前 Python 数值路径 CPU 0.026042 秒、墙钟 0.026051 秒，原生为 CPU 0.019928 秒、墙钟 0.019929 秒，组件 CPU 约降 23.5%。计时保留共同的 tick 准备、遥测和 64 例标量核对，比较在计时之外。[全部字段与计时](2026-10-27-pair-native-engine-evidence/wenjie-gates-cpu-r04.json)、[wenjie guard](2026-10-27-pair-native-engine-evidence/wenjie-gates-guard-r04.json)记录指定版本；scope CPU 3.978890 秒、峰值 218,546,176 字节、无 swap。

Windows 的候选流/门槛相关批次为 45 通过、3 项旧冻结参照 dtype 不同；这 3 项在已发布 `9e71edf8` 模块上逐项复现，差异是旧参照默认 `datetime64[s/us]` 与当前规范候选 `datetime64[ns]`。没有关闭 dtype 检查或改写科学输出；构造候选和窗口枚举函数的 AST 与基线一致。当前 Python 对照及原生门槛逐值核对通过，旧冻结参照测试不能充当本次通过凭证。[环境与复现记录](2026-10-27-pair-native-engine-evidence/gates-windows-baseline.json)。

### E3：工作区与线程配置

评分批工作区控制与线程任务配置传递已在 `3864e8d36dfea88c37eda20d274df399b738e404` 进入本机 main 并推送。超预算批次按连续区间借用 Arrow/NumPy buffer，不复制整个批次，保持原候选顺序、外部批次数和候选总数；评分输出仍受配置上限约束。两个现有线程池入口显式复制任务上下文，沿用同一资源账本。Windows 51 通过、68 原生项跳过；wenjie 指定提交通过 119 项（5.61 秒），包含 1 行/3 行切分、赢家和分组核对、完整整数身份及线程任务开关传递，见 [guard](2026-10-27-pair-native-engine-evidence/wenjie-tiling-guard-r02.json)。这是执行合同修复，不单列 CPU 提速。

### E3：F40 候选与权重

`b2e2a7fe9d1235c7f25d106857c7444c0a83cd49` 已进入本机 main、推送并核对两台本线检出。F40 候选复用 `_f40_weighted_blocks`、`linear_candidate_blocks` 的窗口顺序、完整候选计数和保守上界；C++ 将候选检查与 W 权重放在同一遍历，输出为匹配所需的 episode/order/W 向量。输入准备、首个合法后继 anchor、正边筛选与独立匹配切片共用原函数。原线性内核已是 Numba，新增实现合并权重分量与中间向量的扫描；匹配尚待迁移。

Windows 关闭开关的 F40/结构/原生批次为 74 通过、93 原生项跳过。wenjie 与 wangly 指定版本各通过 167 项，分别 20.56/22.41 秒。新增组合覆盖 p=1/0.5/2、完整/最佳候选、0/0.1/0.5/1 门槛、97 行跨块续接、非有限输入和内存拒绝；候选身份、full_count、attrs 与 anchors 一致，W 按 E1 通过，边界翻转为空。两台构建源码 SHA 均为 `a8d40bdadea6a12e062bd0745a51d6d554207ec3dbcf1e9cc5c68f83018a7207`、库 SHA 均为 `91255e39ce000cbaa06c8c1a0d5b71f4a383563e421e1e0e7c56c6a9e3c117c1`。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r05.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r05.json)、[两机检查之 wangly guard](2026-10-27-pair-native-engine-evidence/wangly-f40-guard-r05.json)。

1,000,000 合成候选的当前线性 Numba/NumPy 参照 CPU 0.039304 秒、墙钟 0.039305 秒；C++ 为 CPU 0.015354 秒、墙钟 0.015355 秒，组件 CPU 约降 60.9%。完整计数与保留量均为 1,000,000；比较在计时外执行，见 [完整比较](2026-10-27-pair-native-engine-evidence/wenjie-f40-cpu-r05.json)和 [wenjie guard](2026-10-27-pair-native-engine-evidence/wenjie-f40-guard-r05.json)。这不是 F40 全链或真实单股提速结果。

### E3：候选统计与校准直方图状态

`dea6b6224cc698dadd1a726f6ac6613ce94acfe4` 已进入本机 main 并推送。wenjie 本线 worktree 已同步该版本，构建 `native-build-r28`；沪、深两个合成入口检查通过（2 项，0.51 秒）。复用评核覆盖 `PairStreamSummarySink`、`PairCandidateBatchView.pandas_row_hash_bytes`、`formal_numeric_hash` 和校准 sink 的 `export_state/merge_state`：字符串和输入列按现行算法逐股预哈希，C++ 共用原逐列组合公式，只导出每个 accepted row 的 8 字节指纹；不输出候选数值中间数组。校准直方图在 visitor 内累计，theta_qty 对唯一原距离用现行 numpy.log1p 后重新合并，保留当前统计定义。

检查覆盖两市场全宽 int64 身份、原生浮点列的逐行指纹、数量直方图值与次数、序列计数及价格审计计数自洽；全部逐位一致，无边界翻转。本节尚无独立 CPU 前后比较；该状态将随正式 stream 适配测量，不能据两项检查推定 E4 通过。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r28.json)、[检查记录](2026-10-27-pair-native-engine-evidence/wenjie-candidate-audit-r28.txt)。guard 为 `pair-engine-candidate-audit-r28_20261027T114608Z_66215ac28e404e00826add4dfdb73408.json`，位于 wenjie 的既定 guard 目录。wangly 本线 worktree 仍在 `91e66628`，本项尚未同步或运行。

### E3：正式 stream 的融合入口

`00fbf530036877978d5dfe87c06461edf6e36afc` 接入正式 `produce_pair_candidate_stream`；`56763b7c6b680d9575a4c99306a7e51fc5386435` 补齐赢家重建和 BBO 整股执行适配，均已进入本机 main 并推送。新增 `fused_stock=False`，只有 `enabled=True` 且 `fused_stock=True` 才走无候选数值数组的正式入口；原 Python 路径完整保留。绑定只借用逐股列，所有 reducer 在同一 visitor 更新；最终赢家再调用公共候选列工厂和评分投影重建输出。summary 直接消费逐行 uint64 指纹，H2 校准通过现行 `export_state/merge_state` 协议收尾。

wenjie 在指定版本、r28 库上完成 6 项最小入口检查（1.31 秒）：summary、六类标准 transform、impact response、H2 校准、px/act BBO 整股支持。科学候选计数、订单集合、最终赢家 schema/离散值、BBO 正值/拒绝/图计数与价格距离直方图等价，浮点通过 E1；同版本重跑的指纹逐位一致，无边界翻转。初始参照夹具缺少完整响应上下文；随后本线赢家工厂漏传 signature；两项均已修正，失败 guard 与最终通过记录可追溯。[最终检查](2026-10-27-pair-native-engine-evidence/wenjie-formal-stream-r31.txt)。最终 guard 为 `pair-engine-formal-stream-r31_20261027T115549Z_630a51ec214d4e028652d7104366c2ff.json`。

执行统计按实际算法记录：原生批次数代表续接调用；Arrow/DataFrame 候选物化为零；标量价格抽查为逐股前 64 个数量门槛通过项。BBO 的 action_diagnostics 标记 `native_fused_window_cache_v1`，报告原生窗口准备和命中次数，保留 requested_whole_day_actions/requested_action_diagnostics。它们不作为科学计数伪装成旧批缓存统计。当前没有独立正式入口 CPU 前后测量，仍须 E4 指定股票给出。归档型 sink 暂不支持 native fusion，明确报错；需要逐候选留存的配置仍选择 Python 参照入口。

### E2：股内并行实施细化

复用评核包括 `candidate_pair_workload`、`contiguous_workload_cuts`、`merge_local_frames`、既有 production/structural 分片入口以及 C++ 的 `update_group_candidate`、`burst_union_one` 和 `put_bbo_edge`。旧 production 分片把分组、burst 和部分 BBO 留在串行扫描，不能满足全流融合；新实现固定 16 个逻辑撤单分区，按原始窗口工作量切连续轴，实际并发由 SharedCompute 准入决定。1/4/8/16 线程使用同一分区、同一归并次序，不随资源改变浮点折叠顺序。

每个活动分区借用原始列、独立更新有界 reducer 状态；根状态按分区顺序合并最终赢家、top-k、burst 分量、完整 BBO 图和统计。各分区仅保留 reducer 状态及有界 uint64 审计输出，不保留候选数值数组。完整图保持全部合格唯一边。额外线程和状态预算由现有账本预约；无可用槽时顺序处理相同逻辑分区。输入、每线程状态、哈希输出与最终转交的峰值都须纳入 E4 内存证据。此节为实施设计，尚无股内并行验收结果；不以配额或线程数量代替实测核利用率。

### E3：固定逻辑分区与共享账本准入

`bc1474357ed8068cb952c7df8ec831aae340f796` 已进入本机 main、推送，两台本线 worktree 同步并构建 `native-build-r32`。重股按输入工作量固定为 16 个连续撤单分区，小股低于 `minimum_parallel_rows` 时固定为 1 个；分区选择不依赖线程数。C++ 分区借用输入，独立完成全流，根状态按分区次序归并 local/transform/response 赢家、split/merge top-k、burst 分量和完整 BBO 图。额外线程通过已有 `_thread_slots` 向 SharedCompute 预约完整分区预算；无额外槽时顺序执行相同逻辑分区。

两台各 57 项定向检查通过（wenjie 3.87 秒、wangly 3.85 秒）：候选游标、audit、6 个正式入口以及 1/4/8/16 线程。合成输入下的候选/门槛计数、分组、burst 与当前 Python 参照通过 E1；同一原生代码在四档线程数下，最终 schema 和列式输出序列化字节完全一致，账本槽全部归还。无边界翻转。该检查验证结果与资源准入逻辑，尚未测定重股实际核利用率或 CPU 收益；E4 保留实测要求。[wenjie](2026-10-27-pair-native-engine-evidence/wenjie-fixed-partitions-r32.txt)、[wangly](2026-10-27-pair-native-engine-evidence/wangly-fixed-partitions-r32.txt)、[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r32.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r32.json)。guard 分别为 `pair-engine-fixed-partitions-r32_20261027T120436Z_a2012cfbc4a448d1ba2b6cf114672dee.json`、`pair-engine-fixed-partitions-r32_20261027T120438Z_0bbd1ae49cbb4c6383347aa5aad34c60.json`。

### E3：沪市正式双变体与 special-gap 诊断适配

`719a2cae26f7e193b4bc50d44b18e48e0700a0d4` 已进入本机 main 并推送，wenjie 本线 worktree 同步、构建 `native-build-r33`。复用评核回到 `collect_kernels`、`SpecialGapSink`、`_PublicDualVariantReducer.bind_context/finish` 与 `collect_structural`：H2 的诊断结果直接接收 visitor 的全流 special-positive-gap 计数；H3 把同一 sink 的 px/act 收集器同时绑定到 C++，沿用现行 `finish`、支持归约及全局匹配，共用 BBO 几何窗口。没有修改沪市线的文件。

10 项定向检查通过（2.25 秒），新增实际 dual reducer 的 px/act 入口和实际 SpecialGapSink，而非用两个独立单变体测试代替。覆盖科学计数、全部 accepted row 的 gap 审计、两变体 BBO 支持与正值计数、固定分区和线程字节检查。E1 通过，无边界翻转。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r33.json)、[检查](2026-10-27-pair-native-engine-evidence/wenjie-sse-dual-adapter-r33.txt)。guard 为 `pair-engine-sse-dual-adapter-r33_20261027T121300Z_b762dc688d5b4b79b1bce89d885bbcc7.json`。wangly 仍在 r32，尚未同步本项。另补 audit/cursor 的寿命约束；根状态、审计和活动分区在总状态预算中分别限额。

### E4：真实单股验收准备

新增 `benchmark_pair_native_stock.py` 复用 `FormalPanelConsumer`、`read_matching_stock_input`、QueryPlan 网关、正式运行参数与既有 pair producer；通过任务内观察器截取正式 stream 的结果，在内存中核对 local、group、burst、transform、BBO 与正式输出。不会生成日签收、上传到既有分片任务或落盘原始行情。保留比较 JSON 和资源摘要，控制材料总额仍为每账户 64 MiB；单股派生文件临时合计上限 768 MiB，本线 `/tmp` worktree、构建和验收热文件合计不超过 1 GiB。每例核验与证据保存后清理该例派生文件，避免多例累积。消费者的 summary 审计沿用当前正式能力。

深市 P75 重股由原全日剖析日志当前核实：shared 边界最重三只为 300164（30.702 秒）、000988（30.696）、002565（29.857）；另选全股耗时靠前的 300502。剖析计时存在并发放大，仅用于选样。沪市用已登记 P75 重股 600584、600667、600206。两市场仍只取各股；沪市完整 Q_equity 使用既有 `sse-stage1-20261011/integrity/equity-2026-06-30-channel-*.npz` 派生索引，不重建整日频道流。阶段状态从已签收的同日 phases 派生投影核对。

300059/2024-10-10 将在当前代码 Python 入口完整重算，同输入再跑原生。001391/2024-12-30 只完整跑原生，Python 比较限定最多 32 个撤单且原始窗口上界不超过 100 万位置；若单撤单本身越界则拒绝该子集。原始候选、门槛、最终候选、内存峰值、CPU、墙钟与实际并发分别留证。首个 300164/2026-03-19 guard 已完成原始单股读取，随后因稀疏检出未包含已登记的兼容性 proof 文件而在参数校验阶段退出，未进入评分；无原始数据落盘。已补入既有 proof 的精确路径，并把运行参数校验前移到查询前。失败 guard 为 `pair-engine-szse-p75-300164-r34_20261027T122411Z_fedb945bbaef4161ae82cc9fe79fdf46.json`，7 项正式入口检查在该 guard 内通过。临时稀疏检出从 56 MiB 增至 81 MiB，仍在既定包络内。随后 r35 在引擎初始化时拒绝了验收器沿用的 v1 范围：当前 T1 运行包要求 v3 的精确 feature manifest。验收器现按运行包 content_sha256 选择唯一已登记范围及配套 v7 registry，并在取数前完成两种模式的完整引擎初始化；不改运行包、登记文件或校验条件。r35 guard 为 `pair-engine-szse-p75-300164-r35_20261027T122846Z_1405174d12c74739becd75c4866e7429.json`。真实单股评分与比较尚未完成。

### 待完成工作

### E3：确定性矩形稀疏匹配

`151ab8dc3611252dd7bcd8cd4fff89174fee336b` 已进入本机 main、推送并经两台 GitHub fetch 核对；本线两台 /tmp 检出均同步并运行该提交。复用评核以 `formal_sparse_assignment._rectangular_assignment` 的 generation-tag 工作区与 reached-column 扫描为准，它已是 Numba 内核。C++ 保留增广顺序、浮点运算顺序、最低列有符号零规则、无解错误和完整 CSR 验证，避免为追求速度换用不同的匹配语义；SciPy 原许可证保留在源码与构建产物 notice 中，加载时核对 notice 身份。

Windows 22 通过、102 原生项跳过。wenjie/wangly 各通过 124 项（3.99/4.27 秒），包括最大/最小化、同分、相邻浮点、次正规数、长增广链、无解、输入不变和预算拒绝；匹配行/列与当前实现、SciPy 均逐位一致，边界翻转为空。两台源码 SHA 均为 `a00ba45e0b5e22471df9d706e0c5f47e364e13b42ffe154d3c4b6d592b0eb119`、库 SHA 均为 `9c3bf92eb8e9ef6f1e17ef38e502b6487764c0d6bee7a44d477731a5c74fb362`。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r06.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r06.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-matching-guard-r06.json)。

221,594 条合成唯一边、500 个左节点和 2,000 个真实右节点（另有 dummy 列）的完整包装器 CPU：当前 Numba 0.000813363 秒，C++ 0.000733583 秒，约降 9.8%；墙钟分别 0.000814749/0.000734018 秒。这是一个小组件对照，不外推全局图构造和匹配总收益。[计时](2026-10-27-pair-native-engine-evidence/wenjie-matching-cpu-r06.json)、[guard](2026-10-27-pair-native-engine-evidence/wenjie-matching-guard-r06.json)保留完整证据。

### E3：候选统计与校准直方图状态

`dea6b6224cc698dadd1a726f6ac6613ce94acfe4` 已进入本机 main 并推送。wenjie 本线 worktree 已同步该版本，构建 `native-build-r28`；沪、深两个合成入口检查通过（2 项，0.51 秒）。复用评核覆盖 `PairStreamSummarySink`、`PairCandidateBatchView.pandas_row_hash_bytes`、`formal_numeric_hash` 和校准 sink 的 `export_state/merge_state`：字符串和输入列按现行算法逐股预哈希，C++ 共用原逐列组合公式，只导出每个 accepted row 的 8 字节指纹；不输出候选数值中间数组。校准直方图在 visitor 内累计，theta_qty 对唯一原距离用现行 numpy.log1p 后重新合并，保留当前统计定义。

检查覆盖两市场全宽 int64 身份、原生浮点列的逐行指纹、数量直方图值与次数、序列计数及价格审计计数自洽；全部逐位一致，无边界翻转。本节尚无独立 CPU 前后比较；该状态将随正式 stream 适配测量，不能据两项检查推定 E4 通过。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r28.json)、[检查记录](2026-10-27-pair-native-engine-evidence/wenjie-candidate-audit-r28.txt)。guard 为 `pair-engine-candidate-audit-r28_20261027T114608Z_66215ac28e404e00826add4dfdb73408.json`，位于 wenjie 的既定 guard 目录。wangly 本线 worktree 仍在 `91e66628`，本项尚未同步或运行。

### E3：正式 stream 的融合入口

`00fbf530036877978d5dfe87c06461edf6e36afc` 接入正式 `produce_pair_candidate_stream`；`56763b7c6b680d9575a4c99306a7e51fc5386435` 补齐赢家重建和 BBO 整股执行适配，均已进入本机 main 并推送。新增 `fused_stock=False`，只有 `enabled=True` 且 `fused_stock=True` 才走无候选数值数组的正式入口；原 Python 路径完整保留。绑定只借用逐股列，所有 reducer 在同一 visitor 更新；最终赢家再调用公共候选列工厂和评分投影重建输出。summary 直接消费逐行 uint64 指纹，H2 校准通过现行 `export_state/merge_state` 协议收尾。

wenjie 在指定版本、r28 库上完成 6 项最小入口检查（1.31 秒）：summary、六类标准 transform、impact response、H2 校准、px/act BBO 整股支持。科学候选计数、订单集合、最终赢家 schema/离散值、BBO 正值/拒绝/图计数与价格距离直方图等价，浮点通过 E1；同版本重跑的指纹逐位一致，无边界翻转。初始参照夹具缺少完整响应上下文；随后本线赢家工厂漏传 signature；两项均已修正，失败 guard 与最终通过记录可追溯。[最终检查](2026-10-27-pair-native-engine-evidence/wenjie-formal-stream-r31.txt)。最终 guard 为 `pair-engine-formal-stream-r31_20261027T115549Z_630a51ec214d4e028652d7104366c2ff.json`。

执行统计按实际算法记录：原生批次数代表续接调用；Arrow/DataFrame 候选物化为零；标量价格抽查为逐股前 64 个数量门槛通过项。BBO 的 action_diagnostics 标记 `native_fused_window_cache_v1`，报告原生窗口准备和命中次数，保留 requested_whole_day_actions/requested_action_diagnostics。它们不作为科学计数伪装成旧批缓存统计。当前没有独立正式入口 CPU 前后测量，仍须 E4 指定股票给出。归档型 sink 暂不支持 native fusion，明确报错；需要逐候选留存的配置仍选择 Python 参照入口。

### E2：股内并行实施细化

复用评核包括 `candidate_pair_workload`、`contiguous_workload_cuts`、`merge_local_frames`、既有 production/structural 分片入口以及 C++ 的 `update_group_candidate`、`burst_union_one` 和 `put_bbo_edge`。旧 production 分片把分组、burst 和部分 BBO 留在串行扫描，不能满足全流融合；新实现固定 16 个逻辑撤单分区，按原始窗口工作量切连续轴，实际并发由 SharedCompute 准入决定。1/4/8/16 线程使用同一分区、同一归并次序，不随资源改变浮点折叠顺序。

每个活动分区借用原始列、独立更新有界 reducer 状态；根状态按分区顺序合并最终赢家、top-k、burst 分量、完整 BBO 图和统计。各分区仅保留 reducer 状态及有界 uint64 审计输出，不保留候选数值数组。完整图保持全部合格唯一边。额外线程和状态预算由现有账本预约；无可用槽时顺序处理相同逻辑分区。输入、每线程状态、哈希输出与最终转交的峰值都须纳入 E4 内存证据。此节为实施设计，尚无股内并行验收结果；不以配额或线程数量代替实测核利用率。

### E3：固定逻辑分区与共享账本准入

`bc1474357ed8068cb952c7df8ec831aae340f796` 已进入本机 main、推送，两台本线 worktree 同步并构建 `native-build-r32`。重股按输入工作量固定为 16 个连续撤单分区，小股低于 `minimum_parallel_rows` 时固定为 1 个；分区选择不依赖线程数。C++ 分区借用输入，独立完成全流，根状态按分区次序归并 local/transform/response 赢家、split/merge top-k、burst 分量和完整 BBO 图。额外线程通过已有 `_thread_slots` 向 SharedCompute 预约完整分区预算；无额外槽时顺序执行相同逻辑分区。

两台各 57 项定向检查通过（wenjie 3.87 秒、wangly 3.85 秒）：候选游标、audit、6 个正式入口以及 1/4/8/16 线程。合成输入下的候选/门槛计数、分组、burst 与当前 Python 参照通过 E1；同一原生代码在四档线程数下，最终 schema 和列式输出序列化字节完全一致，账本槽全部归还。无边界翻转。该检查验证结果与资源准入逻辑，尚未测定重股实际核利用率或 CPU 收益；E4 保留实测要求。[wenjie](2026-10-27-pair-native-engine-evidence/wenjie-fixed-partitions-r32.txt)、[wangly](2026-10-27-pair-native-engine-evidence/wangly-fixed-partitions-r32.txt)、[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r32.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r32.json)。guard 分别为 `pair-engine-fixed-partitions-r32_20261027T120436Z_a2012cfbc4a448d1ba2b6cf114672dee.json`、`pair-engine-fixed-partitions-r32_20261027T120438Z_0bbd1ae49cbb4c6383347aa5aad34c60.json`。

### E3：沪市正式双变体与 special-gap 诊断适配

`719a2cae26f7e193b4bc50d44b18e48e0700a0d4` 已进入本机 main 并推送，wenjie 本线 worktree 同步、构建 `native-build-r33`。复用评核回到 `collect_kernels`、`SpecialGapSink`、`_PublicDualVariantReducer.bind_context/finish` 与 `collect_structural`：H2 的诊断结果直接接收 visitor 的全流 special-positive-gap 计数；H3 把同一 sink 的 px/act 收集器同时绑定到 C++，沿用现行 `finish`、支持归约及全局匹配，共用 BBO 几何窗口。没有修改沪市线的文件。

10 项定向检查通过（2.25 秒），新增实际 dual reducer 的 px/act 入口和实际 SpecialGapSink，而非用两个独立单变体测试代替。覆盖科学计数、全部 accepted row 的 gap 审计、两变体 BBO 支持与正值计数、固定分区和线程字节检查。E1 通过，无边界翻转。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r33.json)、[检查](2026-10-27-pair-native-engine-evidence/wenjie-sse-dual-adapter-r33.txt)。guard 为 `pair-engine-sse-dual-adapter-r33_20261027T121300Z_b762dc688d5b4b79b1bce89d885bbcc7.json`。wangly 仍在 r32，尚未同步本项。另补 audit/cursor 的寿命约束；根状态、审计和活动分区在总状态预算中分别限额。

### E4：真实单股验收准备

新增 `benchmark_pair_native_stock.py` 复用 `FormalPanelConsumer`、`read_matching_stock_input`、QueryPlan 网关、正式运行参数与既有 pair producer；通过任务内观察器截取正式 stream 的结果，在内存中核对 local、group、burst、transform、BBO 与正式输出。不会生成日签收、上传到既有分片任务或落盘原始行情。保留比较 JSON 和资源摘要，控制材料总额仍为每账户 64 MiB；单股派生文件临时合计上限 768 MiB，本线 `/tmp` worktree、构建和验收热文件合计不超过 1 GiB。每例核验与证据保存后清理该例派生文件，避免多例累积。消费者的 summary 审计沿用当前正式能力。

深市 P75 重股由原全日剖析日志当前核实：shared 边界最重三只为 300164（30.702 秒）、000988（30.696）、002565（29.857）；另选全股耗时靠前的 300502。剖析计时存在并发放大，仅用于选样。沪市用已登记 P75 重股 600584、600667、600206。两市场仍只取各股；沪市完整 Q_equity 使用既有 `sse-stage1-20261011/integrity/equity-2026-06-30-channel-*.npz` 派生索引，不重建整日频道流。阶段状态从已签收的同日 phases 派生投影核对。

300059/2024-10-10 将在当前代码 Python 入口完整重算，同输入再跑原生。001391/2024-12-30 只完整跑原生，Python 比较限定最多 32 个撤单且原始窗口上界不超过 100 万位置；若单撤单本身越界则拒绝该子集。原始候选、门槛、最终候选、内存峰值、CPU、墙钟与实际并发分别留证。首个 300164/2026-03-19 guard 已完成原始单股读取，随后因稀疏检出未包含已登记的兼容性 proof 文件而在参数校验阶段退出，未进入评分；无原始数据落盘。已补入既有 proof 的精确路径，并把运行参数校验前移到查询前。失败 guard 为 `pair-engine-szse-p75-300164-r34_20261027T122411Z_fedb945bbaef4161ae82cc9fe79fdf46.json`，7 项正式入口检查在该 guard 内通过。临时稀疏检出从 56 MiB 增至 81 MiB，仍在既定包络内。随后 r35 在引擎初始化时拒绝了验收器沿用的 v1 范围：当前 T1 运行包要求 v3 的精确 feature manifest。验收器现按运行包 content_sha256 选择唯一已登记范围及配套 v7 registry，并在取数前完成两种模式的完整引擎初始化；不改运行包、登记文件或校验条件。r35 guard 为 `pair-engine-szse-p75-300164-r35_20261027T122846Z_1405174d12c74739becd75c4866e7429.json`。真实单股评分与比较尚未完成。

### 待完成工作

### E3：split/merge 跨批有界状态

`2f4b52d43b7398f9b3fb75b82c3de2318d186438` 已进入本机 main、推送并在两台本线检出运行。函数级复用以 `_bounded_state_update_impl` 为准：保留固定槽布局、先后键、重复订单选择和全局 first-seen ordinal。C++ 接管插入/移动循环，Python 继续提供现有锚点位置和最终输出展开；没有增加另一套分组定义。既有 Numba 是参照，后续融合可直接复用此状态更新。

Windows 51 通过、108 原生项跳过。两台分别 159 通过（6.37/6.42 秒）；覆盖 split/merge、2/5/8 槽、跨批重复、NaN/inf/有符号零排序键、超 2^53 身份，保留行及全部状态字节一致。两台源码 SHA 为 `6d547c54c1677de64a39cc0f2d819d63e825f8975e74aab670c21ab7f106c0fa`、库 SHA 为 `63708dad2744e393b1089af1ad7af16066ca276180abbd16da2a5f00b348feda`。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r07.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r07.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-groups-guard-r07.json)。

250,000 合成候选、2048 组、每组最多 5 槽：当前 Numba 状态更新 CPU 0.004174970 秒，C++ 0.002468596 秒，约降 40.9%；墙钟 0.004176769/0.002468849 秒。状态分配包含在两侧计时，输入准备和最终分组评分不在此组件边界内。全部状态浮点位和离散字段一致，边界翻转为空。[计时](2026-10-27-pair-native-engine-evidence/wenjie-groups-cpu-r07.json)、[guard](2026-10-27-pair-native-engine-evidence/wenjie-groups-guard-r07.json)。

### E3：候选统计与校准直方图状态

`dea6b6224cc698dadd1a726f6ac6613ce94acfe4` 已进入本机 main 并推送。wenjie 本线 worktree 已同步该版本，构建 `native-build-r28`；沪、深两个合成入口检查通过（2 项，0.51 秒）。复用评核覆盖 `PairStreamSummarySink`、`PairCandidateBatchView.pandas_row_hash_bytes`、`formal_numeric_hash` 和校准 sink 的 `export_state/merge_state`：字符串和输入列按现行算法逐股预哈希，C++ 共用原逐列组合公式，只导出每个 accepted row 的 8 字节指纹；不输出候选数值中间数组。校准直方图在 visitor 内累计，theta_qty 对唯一原距离用现行 numpy.log1p 后重新合并，保留当前统计定义。

检查覆盖两市场全宽 int64 身份、原生浮点列的逐行指纹、数量直方图值与次数、序列计数及价格审计计数自洽；全部逐位一致，无边界翻转。本节尚无独立 CPU 前后比较；该状态将随正式 stream 适配测量，不能据两项检查推定 E4 通过。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r28.json)、[检查记录](2026-10-27-pair-native-engine-evidence/wenjie-candidate-audit-r28.txt)。guard 为 `pair-engine-candidate-audit-r28_20261027T114608Z_66215ac28e404e00826add4dfdb73408.json`，位于 wenjie 的既定 guard 目录。wangly 本线 worktree 仍在 `91e66628`，本项尚未同步或运行。

### E3：正式 stream 的融合入口

`00fbf530036877978d5dfe87c06461edf6e36afc` 接入正式 `produce_pair_candidate_stream`；`56763b7c6b680d9575a4c99306a7e51fc5386435` 补齐赢家重建和 BBO 整股执行适配，均已进入本机 main 并推送。新增 `fused_stock=False`，只有 `enabled=True` 且 `fused_stock=True` 才走无候选数值数组的正式入口；原 Python 路径完整保留。绑定只借用逐股列，所有 reducer 在同一 visitor 更新；最终赢家再调用公共候选列工厂和评分投影重建输出。summary 直接消费逐行 uint64 指纹，H2 校准通过现行 `export_state/merge_state` 协议收尾。

wenjie 在指定版本、r28 库上完成 6 项最小入口检查（1.31 秒）：summary、六类标准 transform、impact response、H2 校准、px/act BBO 整股支持。科学候选计数、订单集合、最终赢家 schema/离散值、BBO 正值/拒绝/图计数与价格距离直方图等价，浮点通过 E1；同版本重跑的指纹逐位一致，无边界翻转。初始参照夹具缺少完整响应上下文；随后本线赢家工厂漏传 signature；两项均已修正，失败 guard 与最终通过记录可追溯。[最终检查](2026-10-27-pair-native-engine-evidence/wenjie-formal-stream-r31.txt)。最终 guard 为 `pair-engine-formal-stream-r31_20261027T115549Z_630a51ec214d4e028652d7104366c2ff.json`。

执行统计按实际算法记录：原生批次数代表续接调用；Arrow/DataFrame 候选物化为零；标量价格抽查为逐股前 64 个数量门槛通过项。BBO 的 action_diagnostics 标记 `native_fused_window_cache_v1`，报告原生窗口准备和命中次数，保留 requested_whole_day_actions/requested_action_diagnostics。它们不作为科学计数伪装成旧批缓存统计。当前没有独立正式入口 CPU 前后测量，仍须 E4 指定股票给出。归档型 sink 暂不支持 native fusion，明确报错；需要逐候选留存的配置仍选择 Python 参照入口。

### E2：股内并行实施细化

复用评核包括 `candidate_pair_workload`、`contiguous_workload_cuts`、`merge_local_frames`、既有 production/structural 分片入口以及 C++ 的 `update_group_candidate`、`burst_union_one` 和 `put_bbo_edge`。旧 production 分片把分组、burst 和部分 BBO 留在串行扫描，不能满足全流融合；新实现固定 16 个逻辑撤单分区，按原始窗口工作量切连续轴，实际并发由 SharedCompute 准入决定。1/4/8/16 线程使用同一分区、同一归并次序，不随资源改变浮点折叠顺序。

每个活动分区借用原始列、独立更新有界 reducer 状态；根状态按分区顺序合并最终赢家、top-k、burst 分量、完整 BBO 图和统计。各分区仅保留 reducer 状态及有界 uint64 审计输出，不保留候选数值数组。完整图保持全部合格唯一边。额外线程和状态预算由现有账本预约；无可用槽时顺序处理相同逻辑分区。输入、每线程状态、哈希输出与最终转交的峰值都须纳入 E4 内存证据。此节为实施设计，尚无股内并行验收结果；不以配额或线程数量代替实测核利用率。

### E3：固定逻辑分区与共享账本准入

`bc1474357ed8068cb952c7df8ec831aae340f796` 已进入本机 main、推送，两台本线 worktree 同步并构建 `native-build-r32`。重股按输入工作量固定为 16 个连续撤单分区，小股低于 `minimum_parallel_rows` 时固定为 1 个；分区选择不依赖线程数。C++ 分区借用输入，独立完成全流，根状态按分区次序归并 local/transform/response 赢家、split/merge top-k、burst 分量和完整 BBO 图。额外线程通过已有 `_thread_slots` 向 SharedCompute 预约完整分区预算；无额外槽时顺序执行相同逻辑分区。

两台各 57 项定向检查通过（wenjie 3.87 秒、wangly 3.85 秒）：候选游标、audit、6 个正式入口以及 1/4/8/16 线程。合成输入下的候选/门槛计数、分组、burst 与当前 Python 参照通过 E1；同一原生代码在四档线程数下，最终 schema 和列式输出序列化字节完全一致，账本槽全部归还。无边界翻转。该检查验证结果与资源准入逻辑，尚未测定重股实际核利用率或 CPU 收益；E4 保留实测要求。[wenjie](2026-10-27-pair-native-engine-evidence/wenjie-fixed-partitions-r32.txt)、[wangly](2026-10-27-pair-native-engine-evidence/wangly-fixed-partitions-r32.txt)、[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r32.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r32.json)。guard 分别为 `pair-engine-fixed-partitions-r32_20261027T120436Z_a2012cfbc4a448d1ba2b6cf114672dee.json`、`pair-engine-fixed-partitions-r32_20261027T120438Z_0bbd1ae49cbb4c6383347aa5aad34c60.json`。

### E3：沪市正式双变体与 special-gap 诊断适配

`719a2cae26f7e193b4bc50d44b18e48e0700a0d4` 已进入本机 main 并推送，wenjie 本线 worktree 同步、构建 `native-build-r33`。复用评核回到 `collect_kernels`、`SpecialGapSink`、`_PublicDualVariantReducer.bind_context/finish` 与 `collect_structural`：H2 的诊断结果直接接收 visitor 的全流 special-positive-gap 计数；H3 把同一 sink 的 px/act 收集器同时绑定到 C++，沿用现行 `finish`、支持归约及全局匹配，共用 BBO 几何窗口。没有修改沪市线的文件。

10 项定向检查通过（2.25 秒），新增实际 dual reducer 的 px/act 入口和实际 SpecialGapSink，而非用两个独立单变体测试代替。覆盖科学计数、全部 accepted row 的 gap 审计、两变体 BBO 支持与正值计数、固定分区和线程字节检查。E1 通过，无边界翻转。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r33.json)、[检查](2026-10-27-pair-native-engine-evidence/wenjie-sse-dual-adapter-r33.txt)。guard 为 `pair-engine-sse-dual-adapter-r33_20261027T121300Z_b762dc688d5b4b79b1bce89d885bbcc7.json`。wangly 仍在 r32，尚未同步本项。另补 audit/cursor 的寿命约束；根状态、审计和活动分区在总状态预算中分别限额。

### E4：真实单股验收准备

新增 `benchmark_pair_native_stock.py` 复用 `FormalPanelConsumer`、`read_matching_stock_input`、QueryPlan 网关、正式运行参数与既有 pair producer；通过任务内观察器截取正式 stream 的结果，在内存中核对 local、group、burst、transform、BBO 与正式输出。不会生成日签收、上传到既有分片任务或落盘原始行情。保留比较 JSON 和资源摘要，控制材料总额仍为每账户 64 MiB；单股派生文件临时合计上限 768 MiB，本线 `/tmp` worktree、构建和验收热文件合计不超过 1 GiB。每例核验与证据保存后清理该例派生文件，避免多例累积。消费者的 summary 审计沿用当前正式能力。

深市 P75 重股由原全日剖析日志当前核实：shared 边界最重三只为 300164（30.702 秒）、000988（30.696）、002565（29.857）；另选全股耗时靠前的 300502。剖析计时存在并发放大，仅用于选样。沪市用已登记 P75 重股 600584、600667、600206。两市场仍只取各股；沪市完整 Q_equity 使用既有 `sse-stage1-20261011/integrity/equity-2026-06-30-channel-*.npz` 派生索引，不重建整日频道流。阶段状态从已签收的同日 phases 派生投影核对。

300059/2024-10-10 将在当前代码 Python 入口完整重算，同输入再跑原生。001391/2024-12-30 只完整跑原生，Python 比较限定最多 32 个撤单且原始窗口上界不超过 100 万位置；若单撤单本身越界则拒绝该子集。原始候选、门槛、最终候选、内存峰值、CPU、墙钟与实际并发分别留证。首个 300164/2026-03-19 guard 已完成原始单股读取，随后因稀疏检出未包含已登记的兼容性 proof 文件而在参数校验阶段退出，未进入评分；无原始数据落盘。已补入既有 proof 的精确路径，并把运行参数校验前移到查询前。失败 guard 为 `pair-engine-szse-p75-300164-r34_20261027T122411Z_fedb945bbaef4161ae82cc9fe79fdf46.json`，7 项正式入口检查在该 guard 内通过。临时稀疏检出从 56 MiB 增至 81 MiB，仍在既定包络内。随后 r35 在引擎初始化时拒绝了验收器沿用的 v1 范围：当前 T1 运行包要求 v3 的精确 feature manifest。验收器现按运行包 content_sha256 选择唯一已登记范围及配套 v7 registry，并在取数前完成两种模式的完整引擎初始化；不改运行包、登记文件或校验条件。r35 guard 为 `pair-engine-szse-p75-300164-r35_20261027T122846Z_1405174d12c74739becd75c4866e7429.json`。真实单股评分与比较尚未完成。

### 待完成工作

### E3：burst 连通归并与几何状态

`0908d9d7bb75f099f5da041704788a6a5430256a` 已进入本机 main、推送，并在两台本线检出构建运行。移植 `_burst_union_batch` 的路径压缩、较小节点保留、状态合并、逐边 log 累加和零值/无效标记；节点准备、最终成员展开与输出评分继续复用原函数。Windows 51 通过、109 原生项跳过；两台各 160 通过（wenjie 5.91、wangly 6.13 秒），含跨批归并、NaN/inf/负数/零/次正规数、最终 burst 证据及评分内存切分。离散状态精确、浮点按 E1 通过，边界翻转为空。

250,000 合成边、8192 节点的当前 Numba CPU 为 0.002378067 秒，C++ 为 0.002557925 秒，增加约 7.6%；墙钟 0.002379337/0.002558082 秒。这是独立包装器和状态分配的组件结果，不能计为提速；统一候选循环仍需验证能否消除绑定与检查开销。两台源码 SHA `40c28bde5bcc1e9fc3e7019b9cf2499f9a389c1134614ac77bb4a5a6ee229723`、库 SHA `b2ea4c176ad5dd0310950334567bd7a6a96ebb9c1c5d460ad29dc6dd69609d52` 一致。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r08.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r08.json)、[CPU 与比较](2026-10-27-pair-native-engine-evidence/wenjie-burst-cpu-r08.json)、[wenjie guard](2026-10-27-pair-native-engine-evidence/wenjie-burst-guard-r08.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-burst-guard-r08.json)。wenjie 首次准入锁繁忙，未构建或测试；后按 heavy_task 排队执行，未中断市场线任务。

### E3：响应动作特征、时间核与多签名通道

`bd3589b50a5e69adeaa3020e54a06426a8b12d71` 已进入本机 main、推送；两台通过 GitHub fetch 核对并运行。复用评核覆盖 `_replacement_features`、`_response_time_kernel_hybrid_exact`、`ResponseBatchEvaluator._batch_action_profiles`：C++ 接管数值热循环，输入 lookup、公开 px/act/v3/v5 的 `public_response_profiles`、原因字符串与动作审计继续共用现有入口。时间核保留边界、严格事件距离、负间隔的秒/微秒取整及两个 exp 相乘后开方的顺序；没有用指数合并替代。

Windows 64 通过、119 原生项跳过；两台各 183 通过（wenjie 5.13、wangly 5.27 秒）。新增检查覆盖公开/原生动作的全部数组、审计和原因，p=0.5/1/2、ns 与负间隔、缺失 lookup 及共享参数。两台源码 SHA `5430bf79176538dcc0aae2798deafcfa82b078026b3b905f880218e2932d6949`、库 SHA `fc01ec60123426c58df5d8a712c90e7a7fe5e94a7cc744eeb16adf7085f015ef` 一致。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r09.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r09.json)、[wenjie guard](2026-10-27-pair-native-engine-evidence/wenjie-response-guard-r09.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-response-guard-r09.json)。

| 250,000 合成行的组件 | 当前参照 CPU 秒 | C++ CPU 秒 | 结果 |
|---|---:|---:|---|
| 动作特征与原因码 | 0.015108989 | 0.014416017 | 约降 4.6% |
| 响应时间核 | 0.007929001 | 0.003965935 | 约降 50.0% |
| 三组动作通道，含共同 lookup | 0.047319894 | 0.098356575 | 增加约 107.9%，需继续处理 |

三项 E1 均通过，最大相对误差均为 0，离散差异与边界翻转为空；比较在计时外。[原始计时与逐列比较](2026-10-27-pair-native-engine-evidence/wangly-response-cpu-r09.json)保留实际运行记录。

`d924446884745192b1c9e7b93cf9e5eca59159e4` 增加跨签名的价格、数量、排队分量复用，已进入本机 main、推送并在 wangly 本线检出运行。250,000 行、三组部分共享参数、含共同 lookup 的动作通道 CPU 为当前参照 0.047302564 秒、C++ 0.034842175 秒，约降 26.3%；墙钟 0.047317997/0.034844043 秒。受影响的 10 项检查通过（115 项未选，0.87 秒），全部通道 E1 通过、最大相对误差 0、无离散差异和边界翻转。分量复用不改变参数、公式和签名输出顺序。

本次源码 SHA `87f087a72e9a78fd2807ba2dfde89ebd5caa315794038979e70e8b399f34875b`，库 SHA `6315920d10a742127f76fd7f3c72c837a7f667829c81dce961c3c4db19ef90ea`。[构建](2026-10-27-pair-native-engine-evidence/wangly-build-r10.json)、[计时与比较](2026-10-27-pair-native-engine-evidence/wangly-response-cpu-r10.json)、[guard](2026-10-27-pair-native-engine-evidence/wangly-response-guard-r10.json)保留实际版本与资源记录；首次 heavy_task 繁忙后按锁排队，未改动市场线运行检出。

### E3：候选统计与校准直方图状态

`dea6b6224cc698dadd1a726f6ac6613ce94acfe4` 已进入本机 main 并推送。wenjie 本线 worktree 已同步该版本，构建 `native-build-r28`；沪、深两个合成入口检查通过（2 项，0.51 秒）。复用评核覆盖 `PairStreamSummarySink`、`PairCandidateBatchView.pandas_row_hash_bytes`、`formal_numeric_hash` 和校准 sink 的 `export_state/merge_state`：字符串和输入列按现行算法逐股预哈希，C++ 共用原逐列组合公式，只导出每个 accepted row 的 8 字节指纹；不输出候选数值中间数组。校准直方图在 visitor 内累计，theta_qty 对唯一原距离用现行 numpy.log1p 后重新合并，保留当前统计定义。

检查覆盖两市场全宽 int64 身份、原生浮点列的逐行指纹、数量直方图值与次数、序列计数及价格审计计数自洽；全部逐位一致，无边界翻转。本节尚无独立 CPU 前后比较；该状态将随正式 stream 适配测量，不能据两项检查推定 E4 通过。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r28.json)、[检查记录](2026-10-27-pair-native-engine-evidence/wenjie-candidate-audit-r28.txt)。guard 为 `pair-engine-candidate-audit-r28_20261027T114608Z_66215ac28e404e00826add4dfdb73408.json`，位于 wenjie 的既定 guard 目录。wangly 本线 worktree 仍在 `91e66628`，本项尚未同步或运行。

### E3：正式 stream 的融合入口

`00fbf530036877978d5dfe87c06461edf6e36afc` 接入正式 `produce_pair_candidate_stream`；`56763b7c6b680d9575a4c99306a7e51fc5386435` 补齐赢家重建和 BBO 整股执行适配，均已进入本机 main 并推送。新增 `fused_stock=False`，只有 `enabled=True` 且 `fused_stock=True` 才走无候选数值数组的正式入口；原 Python 路径完整保留。绑定只借用逐股列，所有 reducer 在同一 visitor 更新；最终赢家再调用公共候选列工厂和评分投影重建输出。summary 直接消费逐行 uint64 指纹，H2 校准通过现行 `export_state/merge_state` 协议收尾。

wenjie 在指定版本、r28 库上完成 6 项最小入口检查（1.31 秒）：summary、六类标准 transform、impact response、H2 校准、px/act BBO 整股支持。科学候选计数、订单集合、最终赢家 schema/离散值、BBO 正值/拒绝/图计数与价格距离直方图等价，浮点通过 E1；同版本重跑的指纹逐位一致，无边界翻转。初始参照夹具缺少完整响应上下文；随后本线赢家工厂漏传 signature；两项均已修正，失败 guard 与最终通过记录可追溯。[最终检查](2026-10-27-pair-native-engine-evidence/wenjie-formal-stream-r31.txt)。最终 guard 为 `pair-engine-formal-stream-r31_20261027T115549Z_630a51ec214d4e028652d7104366c2ff.json`。

执行统计按实际算法记录：原生批次数代表续接调用；Arrow/DataFrame 候选物化为零；标量价格抽查为逐股前 64 个数量门槛通过项。BBO 的 action_diagnostics 标记 `native_fused_window_cache_v1`，报告原生窗口准备和命中次数，保留 requested_whole_day_actions/requested_action_diagnostics。它们不作为科学计数伪装成旧批缓存统计。当前没有独立正式入口 CPU 前后测量，仍须 E4 指定股票给出。归档型 sink 暂不支持 native fusion，明确报错；需要逐候选留存的配置仍选择 Python 参照入口。

### E2：股内并行实施细化

复用评核包括 `candidate_pair_workload`、`contiguous_workload_cuts`、`merge_local_frames`、既有 production/structural 分片入口以及 C++ 的 `update_group_candidate`、`burst_union_one` 和 `put_bbo_edge`。旧 production 分片把分组、burst 和部分 BBO 留在串行扫描，不能满足全流融合；新实现固定 16 个逻辑撤单分区，按原始窗口工作量切连续轴，实际并发由 SharedCompute 准入决定。1/4/8/16 线程使用同一分区、同一归并次序，不随资源改变浮点折叠顺序。

每个活动分区借用原始列、独立更新有界 reducer 状态；根状态按分区顺序合并最终赢家、top-k、burst 分量、完整 BBO 图和统计。各分区仅保留 reducer 状态及有界 uint64 审计输出，不保留候选数值数组。完整图保持全部合格唯一边。额外线程和状态预算由现有账本预约；无可用槽时顺序处理相同逻辑分区。输入、每线程状态、哈希输出与最终转交的峰值都须纳入 E4 内存证据。此节为实施设计，尚无股内并行验收结果；不以配额或线程数量代替实测核利用率。

### E3：固定逻辑分区与共享账本准入

`bc1474357ed8068cb952c7df8ec831aae340f796` 已进入本机 main、推送，两台本线 worktree 同步并构建 `native-build-r32`。重股按输入工作量固定为 16 个连续撤单分区，小股低于 `minimum_parallel_rows` 时固定为 1 个；分区选择不依赖线程数。C++ 分区借用输入，独立完成全流，根状态按分区次序归并 local/transform/response 赢家、split/merge top-k、burst 分量和完整 BBO 图。额外线程通过已有 `_thread_slots` 向 SharedCompute 预约完整分区预算；无额外槽时顺序执行相同逻辑分区。

两台各 57 项定向检查通过（wenjie 3.87 秒、wangly 3.85 秒）：候选游标、audit、6 个正式入口以及 1/4/8/16 线程。合成输入下的候选/门槛计数、分组、burst 与当前 Python 参照通过 E1；同一原生代码在四档线程数下，最终 schema 和列式输出序列化字节完全一致，账本槽全部归还。无边界翻转。该检查验证结果与资源准入逻辑，尚未测定重股实际核利用率或 CPU 收益；E4 保留实测要求。[wenjie](2026-10-27-pair-native-engine-evidence/wenjie-fixed-partitions-r32.txt)、[wangly](2026-10-27-pair-native-engine-evidence/wangly-fixed-partitions-r32.txt)、[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r32.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r32.json)。guard 分别为 `pair-engine-fixed-partitions-r32_20261027T120436Z_a2012cfbc4a448d1ba2b6cf114672dee.json`、`pair-engine-fixed-partitions-r32_20261027T120438Z_0bbd1ae49cbb4c6383347aa5aad34c60.json`。

### E3：沪市正式双变体与 special-gap 诊断适配

`719a2cae26f7e193b4bc50d44b18e48e0700a0d4` 已进入本机 main 并推送，wenjie 本线 worktree 同步、构建 `native-build-r33`。复用评核回到 `collect_kernels`、`SpecialGapSink`、`_PublicDualVariantReducer.bind_context/finish` 与 `collect_structural`：H2 的诊断结果直接接收 visitor 的全流 special-positive-gap 计数；H3 把同一 sink 的 px/act 收集器同时绑定到 C++，沿用现行 `finish`、支持归约及全局匹配，共用 BBO 几何窗口。没有修改沪市线的文件。

10 项定向检查通过（2.25 秒），新增实际 dual reducer 的 px/act 入口和实际 SpecialGapSink，而非用两个独立单变体测试代替。覆盖科学计数、全部 accepted row 的 gap 审计、两变体 BBO 支持与正值计数、固定分区和线程字节检查。E1 通过，无边界翻转。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r33.json)、[检查](2026-10-27-pair-native-engine-evidence/wenjie-sse-dual-adapter-r33.txt)。guard 为 `pair-engine-sse-dual-adapter-r33_20261027T121300Z_b762dc688d5b4b79b1bce89d885bbcc7.json`。wangly 仍在 r32，尚未同步本项。另补 audit/cursor 的寿命约束；根状态、审计和活动分区在总状态预算中分别限额。

### E4：真实单股验收准备

新增 `benchmark_pair_native_stock.py` 复用 `FormalPanelConsumer`、`read_matching_stock_input`、QueryPlan 网关、正式运行参数与既有 pair producer；通过任务内观察器截取正式 stream 的结果，在内存中核对 local、group、burst、transform、BBO 与正式输出。不会生成日签收、上传到既有分片任务或落盘原始行情。保留比较 JSON 和资源摘要，控制材料总额仍为每账户 64 MiB；单股派生文件临时合计上限 768 MiB，本线 `/tmp` worktree、构建和验收热文件合计不超过 1 GiB。每例核验与证据保存后清理该例派生文件，避免多例累积。消费者的 summary 审计沿用当前正式能力。

深市 P75 重股由原全日剖析日志当前核实：shared 边界最重三只为 300164（30.702 秒）、000988（30.696）、002565（29.857）；另选全股耗时靠前的 300502。剖析计时存在并发放大，仅用于选样。沪市用已登记 P75 重股 600584、600667、600206。两市场仍只取各股；沪市完整 Q_equity 使用既有 `sse-stage1-20261011/integrity/equity-2026-06-30-channel-*.npz` 派生索引，不重建整日频道流。阶段状态从已签收的同日 phases 派生投影核对。

300059/2024-10-10 将在当前代码 Python 入口完整重算，同输入再跑原生。001391/2024-12-30 只完整跑原生，Python 比较限定最多 32 个撤单且原始窗口上界不超过 100 万位置；若单撤单本身越界则拒绝该子集。原始候选、门槛、最终候选、内存峰值、CPU、墙钟与实际并发分别留证。首个 300164/2026-03-19 guard 已完成原始单股读取，随后因稀疏检出未包含已登记的兼容性 proof 文件而在参数校验阶段退出，未进入评分；无原始数据落盘。已补入既有 proof 的精确路径，并把运行参数校验前移到查询前。失败 guard 为 `pair-engine-szse-p75-300164-r34_20261027T122411Z_fedb945bbaef4161ae82cc9fe79fdf46.json`，7 项正式入口检查在该 guard 内通过。临时稀疏检出从 56 MiB 增至 81 MiB，仍在既定包络内。随后 r35 在引擎初始化时拒绝了验收器沿用的 v1 范围：当前 T1 运行包要求 v3 的精确 feature manifest。验收器现按运行包 content_sha256 选择唯一已登记范围及配套 v7 registry，并在取数前完成两种模式的完整引擎初始化；不改运行包、登记文件或校验条件。r35 guard 为 `pair-engine-szse-p75-300164-r35_20261027T122846Z_1405174d12c74739becd75c4866e7429.json`。真实单股评分与比较尚未完成。

### 待完成工作

### E3：响应窗口、触发排除与动作缓存

`1095237b8d6dc4e992721662f3f0a8e421244971` 已进入本机 main、推送，并在两台本线 `/tmp` 检出同步、构建和运行。复用评核以 `_time_weighted_batch_lookup`、`_time_weighted_range_winners_impl`、`_time_weighted_excluding_winners_impl` 为准：借用现有 weighted/RMQ 和 dense/sparse StrengthColumn，不复制整套索引；C++ 合并窗口边界、最晚同分赢家、完整 int64 触发订单排除及精确时间核。固定容量缓存仅保存未排除的动作赢家与原始分数，触发命中后按现行 Numba 窗口重查规则处理；容量不足只增加重算。查询与索引保留内存分别计入批预算和 evaluator retained_bytes，句柄销毁后释放缓存。

Windows 默认关闭检查 46 通过、126 原生项跳过；两台各 190 通过（wenjie 5.02 秒、wangly 4.89 秒）。新增覆盖 int32/int64 RMQ、dense/sparse 强度、0/224/65536 字节缓存预算、无冲击规则、空窗、被剪枝候选、超 2^53 触发订单、错误输入和四线程共用句柄。冷/热及不同缓存容量的赢家和冲击序号精确一致；合成原始分数最大相对误差为 0，边界翻转为空。

250,000 合成候选、2053 个冲击、3 条规则：当前 Python/Numba 完整查询 CPU 0.066048762 秒、墙钟 0.066051800 秒；C++ 冷入口含索引检查和缓存分配为 0.058900833/0.058901230 秒，约降 10.8%；热入口为 0.054891708/0.054892369 秒，约降 16.9%。本例缓存保留 58,720,592 字节，不能用这组重复动作分布代替真实重股性能。两台源码 SHA `2cfa9203f50562103057384791f941a1fba86d7cf1566b6bc954eee08d0af717`、库 SHA `4213c34f5f74cb8216fd792cb8b0fc2d8a0b517eeaeaade1015606bcac7f3e35` 相同。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r11.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r11.json)、[计时与比较](2026-10-27-pair-native-engine-evidence/wangly-response-query-cpu-r11.json)、[wenjie guard](2026-10-27-pair-native-engine-evidence/wenjie-response-query-guard-r11.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-response-query-guard-r11.json)保留完整记录。

### E3：响应规则选择

`9bd59211a516aa9567eeaf3b668e3c25b9ba30fa` 已进入本机 main、推送，并在两台本线检出运行。复用 `_response_group_scores_impl` 的 1/2 规则合同：乘一致性后截断、无冲击处理、零动作、上界，以及分数/冲击序号/来源码的同分顺序。普通与紧凑响应路径共用该原生入口，关闭开关仍使用现有 Numba。

Windows 默认关闭检查 46 通过、128 原生项跳过；两台各 192 通过（wenjie 4.71 秒、wangly 5.00 秒）。新增 NaN/inf/正负零、超 2^53 序号与相同分数的规则选择检查；分数最大相对误差为 0，离散结果一致，边界翻转为空。250,000 合成行的现行 Numba CPU 0.001577775 秒、墙钟 0.001578698 秒，C++ 独立入口为 0.002582125/0.002583731 秒，CPU 增加约 63.7%。此结果不计作收益，单循环融合须再测包含调用与数组分配的整体边界。

两台源码 SHA `85f65f2ee3c46e8679b6b987fd98a448ccdfd5d4a60fecf043364855a7506d63`、库 SHA `4d628473432d31606ef3fdacef3145f88502c0a9bed25aa3c0ac6b5a4c6bafa9` 相同。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r12.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r12.json)、[计时与比较](2026-10-27-pair-native-engine-evidence/wenjie-response-group-cpu-r12.json)、[wenjie guard](2026-10-27-pair-native-engine-evidence/wenjie-response-group-guard-r12.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-response-group-guard-r12.json)保留完整证据。

### E3：候选统计与校准直方图状态

`dea6b6224cc698dadd1a726f6ac6613ce94acfe4` 已进入本机 main 并推送。wenjie 本线 worktree 已同步该版本，构建 `native-build-r28`；沪、深两个合成入口检查通过（2 项，0.51 秒）。复用评核覆盖 `PairStreamSummarySink`、`PairCandidateBatchView.pandas_row_hash_bytes`、`formal_numeric_hash` 和校准 sink 的 `export_state/merge_state`：字符串和输入列按现行算法逐股预哈希，C++ 共用原逐列组合公式，只导出每个 accepted row 的 8 字节指纹；不输出候选数值中间数组。校准直方图在 visitor 内累计，theta_qty 对唯一原距离用现行 numpy.log1p 后重新合并，保留当前统计定义。

检查覆盖两市场全宽 int64 身份、原生浮点列的逐行指纹、数量直方图值与次数、序列计数及价格审计计数自洽；全部逐位一致，无边界翻转。本节尚无独立 CPU 前后比较；该状态将随正式 stream 适配测量，不能据两项检查推定 E4 通过。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r28.json)、[检查记录](2026-10-27-pair-native-engine-evidence/wenjie-candidate-audit-r28.txt)。guard 为 `pair-engine-candidate-audit-r28_20261027T114608Z_66215ac28e404e00826add4dfdb73408.json`，位于 wenjie 的既定 guard 目录。wangly 本线 worktree 仍在 `91e66628`，本项尚未同步或运行。

### E3：正式 stream 的融合入口

`00fbf530036877978d5dfe87c06461edf6e36afc` 接入正式 `produce_pair_candidate_stream`；`56763b7c6b680d9575a4c99306a7e51fc5386435` 补齐赢家重建和 BBO 整股执行适配，均已进入本机 main 并推送。新增 `fused_stock=False`，只有 `enabled=True` 且 `fused_stock=True` 才走无候选数值数组的正式入口；原 Python 路径完整保留。绑定只借用逐股列，所有 reducer 在同一 visitor 更新；最终赢家再调用公共候选列工厂和评分投影重建输出。summary 直接消费逐行 uint64 指纹，H2 校准通过现行 `export_state/merge_state` 协议收尾。

wenjie 在指定版本、r28 库上完成 6 项最小入口检查（1.31 秒）：summary、六类标准 transform、impact response、H2 校准、px/act BBO 整股支持。科学候选计数、订单集合、最终赢家 schema/离散值、BBO 正值/拒绝/图计数与价格距离直方图等价，浮点通过 E1；同版本重跑的指纹逐位一致，无边界翻转。初始参照夹具缺少完整响应上下文；随后本线赢家工厂漏传 signature；两项均已修正，失败 guard 与最终通过记录可追溯。[最终检查](2026-10-27-pair-native-engine-evidence/wenjie-formal-stream-r31.txt)。最终 guard 为 `pair-engine-formal-stream-r31_20261027T115549Z_630a51ec214d4e028652d7104366c2ff.json`。

执行统计按实际算法记录：原生批次数代表续接调用；Arrow/DataFrame 候选物化为零；标量价格抽查为逐股前 64 个数量门槛通过项。BBO 的 action_diagnostics 标记 `native_fused_window_cache_v1`，报告原生窗口准备和命中次数，保留 requested_whole_day_actions/requested_action_diagnostics。它们不作为科学计数伪装成旧批缓存统计。当前没有独立正式入口 CPU 前后测量，仍须 E4 指定股票给出。归档型 sink 暂不支持 native fusion，明确报错；需要逐候选留存的配置仍选择 Python 参照入口。

### E2：股内并行实施细化

复用评核包括 `candidate_pair_workload`、`contiguous_workload_cuts`、`merge_local_frames`、既有 production/structural 分片入口以及 C++ 的 `update_group_candidate`、`burst_union_one` 和 `put_bbo_edge`。旧 production 分片把分组、burst 和部分 BBO 留在串行扫描，不能满足全流融合；新实现固定 16 个逻辑撤单分区，按原始窗口工作量切连续轴，实际并发由 SharedCompute 准入决定。1/4/8/16 线程使用同一分区、同一归并次序，不随资源改变浮点折叠顺序。

每个活动分区借用原始列、独立更新有界 reducer 状态；根状态按分区顺序合并最终赢家、top-k、burst 分量、完整 BBO 图和统计。各分区仅保留 reducer 状态及有界 uint64 审计输出，不保留候选数值数组。完整图保持全部合格唯一边。额外线程和状态预算由现有账本预约；无可用槽时顺序处理相同逻辑分区。输入、每线程状态、哈希输出与最终转交的峰值都须纳入 E4 内存证据。此节为实施设计，尚无股内并行验收结果；不以配额或线程数量代替实测核利用率。

### E3：固定逻辑分区与共享账本准入

`bc1474357ed8068cb952c7df8ec831aae340f796` 已进入本机 main、推送，两台本线 worktree 同步并构建 `native-build-r32`。重股按输入工作量固定为 16 个连续撤单分区，小股低于 `minimum_parallel_rows` 时固定为 1 个；分区选择不依赖线程数。C++ 分区借用输入，独立完成全流，根状态按分区次序归并 local/transform/response 赢家、split/merge top-k、burst 分量和完整 BBO 图。额外线程通过已有 `_thread_slots` 向 SharedCompute 预约完整分区预算；无额外槽时顺序执行相同逻辑分区。

两台各 57 项定向检查通过（wenjie 3.87 秒、wangly 3.85 秒）：候选游标、audit、6 个正式入口以及 1/4/8/16 线程。合成输入下的候选/门槛计数、分组、burst 与当前 Python 参照通过 E1；同一原生代码在四档线程数下，最终 schema 和列式输出序列化字节完全一致，账本槽全部归还。无边界翻转。该检查验证结果与资源准入逻辑，尚未测定重股实际核利用率或 CPU 收益；E4 保留实测要求。[wenjie](2026-10-27-pair-native-engine-evidence/wenjie-fixed-partitions-r32.txt)、[wangly](2026-10-27-pair-native-engine-evidence/wangly-fixed-partitions-r32.txt)、[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r32.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r32.json)。guard 分别为 `pair-engine-fixed-partitions-r32_20261027T120436Z_a2012cfbc4a448d1ba2b6cf114672dee.json`、`pair-engine-fixed-partitions-r32_20261027T120438Z_0bbd1ae49cbb4c6383347aa5aad34c60.json`。

### E3：沪市正式双变体与 special-gap 诊断适配

`719a2cae26f7e193b4bc50d44b18e48e0700a0d4` 已进入本机 main 并推送，wenjie 本线 worktree 同步、构建 `native-build-r33`。复用评核回到 `collect_kernels`、`SpecialGapSink`、`_PublicDualVariantReducer.bind_context/finish` 与 `collect_structural`：H2 的诊断结果直接接收 visitor 的全流 special-positive-gap 计数；H3 把同一 sink 的 px/act 收集器同时绑定到 C++，沿用现行 `finish`、支持归约及全局匹配，共用 BBO 几何窗口。没有修改沪市线的文件。

10 项定向检查通过（2.25 秒），新增实际 dual reducer 的 px/act 入口和实际 SpecialGapSink，而非用两个独立单变体测试代替。覆盖科学计数、全部 accepted row 的 gap 审计、两变体 BBO 支持与正值计数、固定分区和线程字节检查。E1 通过，无边界翻转。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r33.json)、[检查](2026-10-27-pair-native-engine-evidence/wenjie-sse-dual-adapter-r33.txt)。guard 为 `pair-engine-sse-dual-adapter-r33_20261027T121300Z_b762dc688d5b4b79b1bce89d885bbcc7.json`。wangly 仍在 r32，尚未同步本项。另补 audit/cursor 的寿命约束；根状态、审计和活动分区在总状态预算中分别限额。

### E4：真实单股验收准备

新增 `benchmark_pair_native_stock.py` 复用 `FormalPanelConsumer`、`read_matching_stock_input`、QueryPlan 网关、正式运行参数与既有 pair producer；通过任务内观察器截取正式 stream 的结果，在内存中核对 local、group、burst、transform、BBO 与正式输出。不会生成日签收、上传到既有分片任务或落盘原始行情。保留比较 JSON 和资源摘要，控制材料总额仍为每账户 64 MiB；单股派生文件临时合计上限 768 MiB，本线 `/tmp` worktree、构建和验收热文件合计不超过 1 GiB。每例核验与证据保存后清理该例派生文件，避免多例累积。消费者的 summary 审计沿用当前正式能力。

深市 P75 重股由原全日剖析日志当前核实：shared 边界最重三只为 300164（30.702 秒）、000988（30.696）、002565（29.857）；另选全股耗时靠前的 300502。剖析计时存在并发放大，仅用于选样。沪市用已登记 P75 重股 600584、600667、600206。两市场仍只取各股；沪市完整 Q_equity 使用既有 `sse-stage1-20261011/integrity/equity-2026-06-30-channel-*.npz` 派生索引，不重建整日频道流。阶段状态从已签收的同日 phases 派生投影核对。

300059/2024-10-10 将在当前代码 Python 入口完整重算，同输入再跑原生。001391/2024-12-30 只完整跑原生，Python 比较限定最多 32 个撤单且原始窗口上界不超过 100 万位置；若单撤单本身越界则拒绝该子集。原始候选、门槛、最终候选、内存峰值、CPU、墙钟与实际并发分别留证。首个 300164/2026-03-19 guard 已完成原始单股读取，随后因稀疏检出未包含已登记的兼容性 proof 文件而在参数校验阶段退出，未进入评分；无原始数据落盘。已补入既有 proof 的精确路径，并把运行参数校验前移到查询前。失败 guard 为 `pair-engine-szse-p75-300164-r34_20261027T122411Z_fedb945bbaef4161ae82cc9fe79fdf46.json`，7 项正式入口检查在该 guard 内通过。临时稀疏检出从 56 MiB 增至 81 MiB，仍在既定包络内。随后 r35 在引擎初始化时拒绝了验收器沿用的 v1 范围：当前 T1 运行包要求 v3 的精确 feature manifest。验收器现按运行包 content_sha256 选择唯一已登记范围及配套 v7 registry，并在取数前完成两种模式的完整引擎初始化；不改运行包、登记文件或校验条件。r35 guard 为 `pair-engine-szse-p75-300164-r35_20261027T122846Z_1405174d12c74739becd75c4866e7429.json`。真实单股评分与比较尚未完成。

### 待完成工作

### E3：BBO 完整图的哈希、事件与直接区间更新

`ebf97716f338cf787d9cbbfc8c7cc506bb0d8f6f` 已进入本机 main、推送并在两台本线检出运行。函数级复用覆盖 `_put_edge_impl`、rehash、直接/按事件/索引区间累加、分片图归并，以及正式生产使用的 `_accumulate_intervals`。C++ 保留完整整数哈希键、第一条同分来源、source ordinal、直接区间与区间外哈希分区，不截断正边图。容量分配、区间几何和最终小图 SciPy 匹配继续复用当前实现；大图使用已迁移的矩形稀疏匹配。此组件没有改变 BBO 候选定义或 lambda42。

Windows 244 通过、139 原生项跳过；两台各 383 通过（wenjie 16.48 秒、wangly 16.86 秒）。新检查覆盖 1/17/250000 行分块、扩容、完整哈希桶布局、区间内外分流、跨批来源、int64 两端 ID、索引与区间混合批次及最终匹配。完整图字段逐值、来源顺序精确，所有浮点最大相对误差为 0，边界翻转为空。两台源码 SHA `95298de36d629a46089c4aeb2ffe79fbbff2b2f1c3a49411fe2d4aaba1acfb73`、库 SHA `d86a7d2b446d83579cddcbe1f6450f4a899f0d8c4abf5a3b9e94272f8860e6d9` 相同。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r13.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r13.json)、[wenjie guard](2026-10-27-pair-native-engine-evidence/wenjie-bbo-graph-guard-r13.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-bbo-graph-guard-r13.json)。

初次完整包装器计时含输入准备、状态分配及扩容：直接区间 CPU 0.126172230/0.755406318 秒（参照/C++）。随后同版本三次重测区间 CPU 分别为参照 0.20518/0.28786/0.19746 秒、C++ 0.29682/0.48955/0.17488 秒；剖析中一次 C++ 完整调用为 0.01270 秒，参照为 0.52706 秒，扩容/复制占用明显波动。该现场不足以判定区间内核存在稳定的 6 倍回退，也不能用一次冷分配给出固定收益。[初次计时](2026-10-27-pair-native-engine-evidence/wangly-bbo-graph-cpu-r13.json)、[分配与调用剖析](2026-10-27-pair-native-engine-evidence/wangly-bbo-interval-profile-r13.json)、[诊断 guard](2026-10-27-pair-native-engine-evidence/wangly-bbo-interval-profile-guard-r13.json)保留实际记录。

`169373981933c1f8eb35e66e1febbfdfe1d6994d` 只调整合成计时边界，不改生产实现：分别记录完整分配入口和已预留、触及内存的状态更新，后者保留 5 次测量和中位数。两台受影响的 33 项 BBO 检查再次通过（112 未选，1.74/1.85 秒）。每项两遍共处理 500,000 个候选，保留 24,153 条唯一边；比较均通过，最大相对误差 0，离散差异和边界翻转为空。

| 已分配状态更新，CPU 秒 | wenjie 参照/C++ | wangly 参照/C++ |
|---|---:|---:|
| 完整哈希图 | 0.015632809 / 0.005676526 | 0.015689522 / 0.006051461 |
| 按事件归并后入图 | 0.004474106 / 0.003942512 | 0.004915264 / 0.003742728 |
| 直接区间与哈希回退 | 0.011638607 / 0.007830624 | 0.011503760 / 0.007690823 |

状态更新分别约降 61%–64%、12%–24%、33%。含分配的区间入口此次为 wenjie 0.016016405/0.016496940 秒、wangly 0.095228971/0.039242516 秒，说明分配边界仍有明显波动；真实单股端到端必须包含它。哈希/事件图保留约 48.39 MB，区间与回退约 88.47 MB。全部 5 次采样、墙钟、有效核与分配入口见 [wenjie 计时](2026-10-27-pair-native-engine-evidence/wenjie-bbo-graph-cpu-r14.json)、[wangly 计时](2026-10-27-pair-native-engine-evidence/wangly-bbo-graph-cpu-r14.json)；[wenjie guard](2026-10-27-pair-native-engine-evidence/wenjie-bbo-state-guard-r14.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-bbo-state-guard-r14.json)记录指定版本与资源。

### E3：候选统计与校准直方图状态

`dea6b6224cc698dadd1a726f6ac6613ce94acfe4` 已进入本机 main 并推送。wenjie 本线 worktree 已同步该版本，构建 `native-build-r28`；沪、深两个合成入口检查通过（2 项，0.51 秒）。复用评核覆盖 `PairStreamSummarySink`、`PairCandidateBatchView.pandas_row_hash_bytes`、`formal_numeric_hash` 和校准 sink 的 `export_state/merge_state`：字符串和输入列按现行算法逐股预哈希，C++ 共用原逐列组合公式，只导出每个 accepted row 的 8 字节指纹；不输出候选数值中间数组。校准直方图在 visitor 内累计，theta_qty 对唯一原距离用现行 numpy.log1p 后重新合并，保留当前统计定义。

检查覆盖两市场全宽 int64 身份、原生浮点列的逐行指纹、数量直方图值与次数、序列计数及价格审计计数自洽；全部逐位一致，无边界翻转。本节尚无独立 CPU 前后比较；该状态将随正式 stream 适配测量，不能据两项检查推定 E4 通过。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r28.json)、[检查记录](2026-10-27-pair-native-engine-evidence/wenjie-candidate-audit-r28.txt)。guard 为 `pair-engine-candidate-audit-r28_20261027T114608Z_66215ac28e404e00826add4dfdb73408.json`，位于 wenjie 的既定 guard 目录。wangly 本线 worktree 仍在 `91e66628`，本项尚未同步或运行。

### E3：正式 stream 的融合入口

`00fbf530036877978d5dfe87c06461edf6e36afc` 接入正式 `produce_pair_candidate_stream`；`56763b7c6b680d9575a4c99306a7e51fc5386435` 补齐赢家重建和 BBO 整股执行适配，均已进入本机 main 并推送。新增 `fused_stock=False`，只有 `enabled=True` 且 `fused_stock=True` 才走无候选数值数组的正式入口；原 Python 路径完整保留。绑定只借用逐股列，所有 reducer 在同一 visitor 更新；最终赢家再调用公共候选列工厂和评分投影重建输出。summary 直接消费逐行 uint64 指纹，H2 校准通过现行 `export_state/merge_state` 协议收尾。

wenjie 在指定版本、r28 库上完成 6 项最小入口检查（1.31 秒）：summary、六类标准 transform、impact response、H2 校准、px/act BBO 整股支持。科学候选计数、订单集合、最终赢家 schema/离散值、BBO 正值/拒绝/图计数与价格距离直方图等价，浮点通过 E1；同版本重跑的指纹逐位一致，无边界翻转。初始参照夹具缺少完整响应上下文；随后本线赢家工厂漏传 signature；两项均已修正，失败 guard 与最终通过记录可追溯。[最终检查](2026-10-27-pair-native-engine-evidence/wenjie-formal-stream-r31.txt)。最终 guard 为 `pair-engine-formal-stream-r31_20261027T115549Z_630a51ec214d4e028652d7104366c2ff.json`。

执行统计按实际算法记录：原生批次数代表续接调用；Arrow/DataFrame 候选物化为零；标量价格抽查为逐股前 64 个数量门槛通过项。BBO 的 action_diagnostics 标记 `native_fused_window_cache_v1`，报告原生窗口准备和命中次数，保留 requested_whole_day_actions/requested_action_diagnostics。它们不作为科学计数伪装成旧批缓存统计。当前没有独立正式入口 CPU 前后测量，仍须 E4 指定股票给出。归档型 sink 暂不支持 native fusion，明确报错；需要逐候选留存的配置仍选择 Python 参照入口。

### E2：股内并行实施细化

复用评核包括 `candidate_pair_workload`、`contiguous_workload_cuts`、`merge_local_frames`、既有 production/structural 分片入口以及 C++ 的 `update_group_candidate`、`burst_union_one` 和 `put_bbo_edge`。旧 production 分片把分组、burst 和部分 BBO 留在串行扫描，不能满足全流融合；新实现固定 16 个逻辑撤单分区，按原始窗口工作量切连续轴，实际并发由 SharedCompute 准入决定。1/4/8/16 线程使用同一分区、同一归并次序，不随资源改变浮点折叠顺序。

每个活动分区借用原始列、独立更新有界 reducer 状态；根状态按分区顺序合并最终赢家、top-k、burst 分量、完整 BBO 图和统计。各分区仅保留 reducer 状态及有界 uint64 审计输出，不保留候选数值数组。完整图保持全部合格唯一边。额外线程和状态预算由现有账本预约；无可用槽时顺序处理相同逻辑分区。输入、每线程状态、哈希输出与最终转交的峰值都须纳入 E4 内存证据。此节为实施设计，尚无股内并行验收结果；不以配额或线程数量代替实测核利用率。

### E3：固定逻辑分区与共享账本准入

`bc1474357ed8068cb952c7df8ec831aae340f796` 已进入本机 main、推送，两台本线 worktree 同步并构建 `native-build-r32`。重股按输入工作量固定为 16 个连续撤单分区，小股低于 `minimum_parallel_rows` 时固定为 1 个；分区选择不依赖线程数。C++ 分区借用输入，独立完成全流，根状态按分区次序归并 local/transform/response 赢家、split/merge top-k、burst 分量和完整 BBO 图。额外线程通过已有 `_thread_slots` 向 SharedCompute 预约完整分区预算；无额外槽时顺序执行相同逻辑分区。

两台各 57 项定向检查通过（wenjie 3.87 秒、wangly 3.85 秒）：候选游标、audit、6 个正式入口以及 1/4/8/16 线程。合成输入下的候选/门槛计数、分组、burst 与当前 Python 参照通过 E1；同一原生代码在四档线程数下，最终 schema 和列式输出序列化字节完全一致，账本槽全部归还。无边界翻转。该检查验证结果与资源准入逻辑，尚未测定重股实际核利用率或 CPU 收益；E4 保留实测要求。[wenjie](2026-10-27-pair-native-engine-evidence/wenjie-fixed-partitions-r32.txt)、[wangly](2026-10-27-pair-native-engine-evidence/wangly-fixed-partitions-r32.txt)、[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r32.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r32.json)。guard 分别为 `pair-engine-fixed-partitions-r32_20261027T120436Z_a2012cfbc4a448d1ba2b6cf114672dee.json`、`pair-engine-fixed-partitions-r32_20261027T120438Z_0bbd1ae49cbb4c6383347aa5aad34c60.json`。

### E3：沪市正式双变体与 special-gap 诊断适配

`719a2cae26f7e193b4bc50d44b18e48e0700a0d4` 已进入本机 main 并推送，wenjie 本线 worktree 同步、构建 `native-build-r33`。复用评核回到 `collect_kernels`、`SpecialGapSink`、`_PublicDualVariantReducer.bind_context/finish` 与 `collect_structural`：H2 的诊断结果直接接收 visitor 的全流 special-positive-gap 计数；H3 把同一 sink 的 px/act 收集器同时绑定到 C++，沿用现行 `finish`、支持归约及全局匹配，共用 BBO 几何窗口。没有修改沪市线的文件。

10 项定向检查通过（2.25 秒），新增实际 dual reducer 的 px/act 入口和实际 SpecialGapSink，而非用两个独立单变体测试代替。覆盖科学计数、全部 accepted row 的 gap 审计、两变体 BBO 支持与正值计数、固定分区和线程字节检查。E1 通过，无边界翻转。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r33.json)、[检查](2026-10-27-pair-native-engine-evidence/wenjie-sse-dual-adapter-r33.txt)。guard 为 `pair-engine-sse-dual-adapter-r33_20261027T121300Z_b762dc688d5b4b79b1bce89d885bbcc7.json`。wangly 仍在 r32，尚未同步本项。另补 audit/cursor 的寿命约束；根状态、审计和活动分区在总状态预算中分别限额。

### E4：真实单股验收准备

新增 `benchmark_pair_native_stock.py` 复用 `FormalPanelConsumer`、`read_matching_stock_input`、QueryPlan 网关、正式运行参数与既有 pair producer；通过任务内观察器截取正式 stream 的结果，在内存中核对 local、group、burst、transform、BBO 与正式输出。不会生成日签收、上传到既有分片任务或落盘原始行情。保留比较 JSON 和资源摘要，控制材料总额仍为每账户 64 MiB；单股派生文件临时合计上限 768 MiB，本线 `/tmp` worktree、构建和验收热文件合计不超过 1 GiB。每例核验与证据保存后清理该例派生文件，避免多例累积。消费者的 summary 审计沿用当前正式能力。

深市 P75 重股由原全日剖析日志当前核实：shared 边界最重三只为 300164（30.702 秒）、000988（30.696）、002565（29.857）；另选全股耗时靠前的 300502。剖析计时存在并发放大，仅用于选样。沪市用已登记 P75 重股 600584、600667、600206。两市场仍只取各股；沪市完整 Q_equity 使用既有 `sse-stage1-20261011/integrity/equity-2026-06-30-channel-*.npz` 派生索引，不重建整日频道流。阶段状态从已签收的同日 phases 派生投影核对。

300059/2024-10-10 将在当前代码 Python 入口完整重算，同输入再跑原生。001391/2024-12-30 只完整跑原生，Python 比较限定最多 32 个撤单且原始窗口上界不超过 100 万位置；若单撤单本身越界则拒绝该子集。原始候选、门槛、最终候选、内存峰值、CPU、墙钟与实际并发分别留证。首个 300164/2026-03-19 guard 已完成原始单股读取，随后因稀疏检出未包含已登记的兼容性 proof 文件而在参数校验阶段退出，未进入评分；无原始数据落盘。已补入既有 proof 的精确路径，并把运行参数校验前移到查询前。失败 guard 为 `pair-engine-szse-p75-300164-r34_20261027T122411Z_fedb945bbaef4161ae82cc9fe79fdf46.json`，7 项正式入口检查在该 guard 内通过。临时稀疏检出从 56 MiB 增至 81 MiB，仍在既定包络内。随后 r35 在引擎初始化时拒绝了验收器沿用的 v1 范围：当前 T1 运行包要求 v3 的精确 feature manifest。验收器现按运行包 content_sha256 选择唯一已登记范围及配套 v7 registry，并在取数前完成两种模式的完整引擎初始化；不改运行包、登记文件或校验条件。r35 guard 为 `pair-engine-szse-p75-300164-r35_20261027T122846Z_1405174d12c74739becd75c4866e7429.json`。真实单股评分与比较尚未完成。

### 待完成工作

### E3：完整候选游标

`efaf6eb79bcdb69d05759295e1f8032deab2afb0` 已进入本机 main、推送并在两台本线检出运行。`NativeCandidateCursor` 借用逐股列、时间/分组窗口索引和 child CSR；C++ 在 `CandidateCursor.advance` 的同一候选遍历中完成基础条件、segment、完整数量/价格门槛、严格前驱存续/成交判定和 13 个数值列。门槛复用已有 `gate_one`，批门槛接口也调用同一函数；时间差保留天/秒/微秒/ns 的运算顺序。非规范时间轴只保留当前撤单的有界规范位置索引。后续 reducer 直接作为该循环内的 visitor，数组接口用于 E3 数值核对。

现阶段窗口索引仍由 Python 复用既有分组与 searchsorted 准备；新游标尚未接管正式 stream 的全部遥测、哈希和 sink 收尾。临时 canonical window 限于工作区的 1/4，核对数组限于其余 3/4，输出按原始扫描量有界。没有将该数组入口称为最终无物化引擎。

Windows 默认关闭检查 73 通过、155 原生项跳过；两台各 260 通过（wenjie 4.95 秒、wangly 4.72 秒）。新增 48 组配置覆盖两个市场代码、规范/乱序时间轴、有/无事件上限、完整/分组审计、数量 None/0.1/1 与价格 None/0/5；每组分别按 7/127/10000 原始位置续接。候选身份和顺序、完整审计计数、数量/价格拒绝、门槛接受、CSR live/traded 与 13 个数值列均通过，最大相对误差为 0；不同续接上限的数值位一致，边界翻转为空。

5000 个合成订单、715 个撤单、415,798 个原始窗口候选，完整门槛保留 35,729，重叠后保留 31,258。含窗口准备和有界输出数组的当前 Python/Numba CPU 为 0.025007256 秒、墙钟 0.025007952 秒，C++ 数组核对入口为 0.033054505/0.033052355 秒，CPU 增加约 32.2%。该边界包含未取消的输出分配与拼接，不能计为最终引擎的性能收益；无候选数组的 reducer 融合后须再测完整单股。

两台源码 SHA `e7100710c4e3a8c56eb014ee87bf3cc0a0bfbc0a7eb241b4bfbdbfde4f3e49fb`、库 SHA `07fdabfc9b425032c6eefc84b22d0fdf356f50e49c9496e13fd9933594c9509f` 相同。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r15.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r15.json)、[完整比较与计数](2026-10-27-pair-native-engine-evidence/wangly-candidate-cpu-r15.json)、[wenjie guard](2026-10-27-pair-native-engine-evidence/wenjie-stock-candidate-guard-r15.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-stock-candidate-guard-r15.json)保留指定版本与资源。

### E3：候选统计与校准直方图状态

`dea6b6224cc698dadd1a726f6ac6613ce94acfe4` 已进入本机 main 并推送。wenjie 本线 worktree 已同步该版本，构建 `native-build-r28`；沪、深两个合成入口检查通过（2 项，0.51 秒）。复用评核覆盖 `PairStreamSummarySink`、`PairCandidateBatchView.pandas_row_hash_bytes`、`formal_numeric_hash` 和校准 sink 的 `export_state/merge_state`：字符串和输入列按现行算法逐股预哈希，C++ 共用原逐列组合公式，只导出每个 accepted row 的 8 字节指纹；不输出候选数值中间数组。校准直方图在 visitor 内累计，theta_qty 对唯一原距离用现行 numpy.log1p 后重新合并，保留当前统计定义。

检查覆盖两市场全宽 int64 身份、原生浮点列的逐行指纹、数量直方图值与次数、序列计数及价格审计计数自洽；全部逐位一致，无边界翻转。本节尚无独立 CPU 前后比较；该状态将随正式 stream 适配测量，不能据两项检查推定 E4 通过。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r28.json)、[检查记录](2026-10-27-pair-native-engine-evidence/wenjie-candidate-audit-r28.txt)。guard 为 `pair-engine-candidate-audit-r28_20261027T114608Z_66215ac28e404e00826add4dfdb73408.json`，位于 wenjie 的既定 guard 目录。wangly 本线 worktree 仍在 `91e66628`，本项尚未同步或运行。

### E3：正式 stream 的融合入口

`00fbf530036877978d5dfe87c06461edf6e36afc` 接入正式 `produce_pair_candidate_stream`；`56763b7c6b680d9575a4c99306a7e51fc5386435` 补齐赢家重建和 BBO 整股执行适配，均已进入本机 main 并推送。新增 `fused_stock=False`，只有 `enabled=True` 且 `fused_stock=True` 才走无候选数值数组的正式入口；原 Python 路径完整保留。绑定只借用逐股列，所有 reducer 在同一 visitor 更新；最终赢家再调用公共候选列工厂和评分投影重建输出。summary 直接消费逐行 uint64 指纹，H2 校准通过现行 `export_state/merge_state` 协议收尾。

wenjie 在指定版本、r28 库上完成 6 项最小入口检查（1.31 秒）：summary、六类标准 transform、impact response、H2 校准、px/act BBO 整股支持。科学候选计数、订单集合、最终赢家 schema/离散值、BBO 正值/拒绝/图计数与价格距离直方图等价，浮点通过 E1；同版本重跑的指纹逐位一致，无边界翻转。初始参照夹具缺少完整响应上下文；随后本线赢家工厂漏传 signature；两项均已修正，失败 guard 与最终通过记录可追溯。[最终检查](2026-10-27-pair-native-engine-evidence/wenjie-formal-stream-r31.txt)。最终 guard 为 `pair-engine-formal-stream-r31_20261027T115549Z_630a51ec214d4e028652d7104366c2ff.json`。

执行统计按实际算法记录：原生批次数代表续接调用；Arrow/DataFrame 候选物化为零；标量价格抽查为逐股前 64 个数量门槛通过项。BBO 的 action_diagnostics 标记 `native_fused_window_cache_v1`，报告原生窗口准备和命中次数，保留 requested_whole_day_actions/requested_action_diagnostics。它们不作为科学计数伪装成旧批缓存统计。当前没有独立正式入口 CPU 前后测量，仍须 E4 指定股票给出。归档型 sink 暂不支持 native fusion，明确报错；需要逐候选留存的配置仍选择 Python 参照入口。

### E2：股内并行实施细化

复用评核包括 `candidate_pair_workload`、`contiguous_workload_cuts`、`merge_local_frames`、既有 production/structural 分片入口以及 C++ 的 `update_group_candidate`、`burst_union_one` 和 `put_bbo_edge`。旧 production 分片把分组、burst 和部分 BBO 留在串行扫描，不能满足全流融合；新实现固定 16 个逻辑撤单分区，按原始窗口工作量切连续轴，实际并发由 SharedCompute 准入决定。1/4/8/16 线程使用同一分区、同一归并次序，不随资源改变浮点折叠顺序。

每个活动分区借用原始列、独立更新有界 reducer 状态；根状态按分区顺序合并最终赢家、top-k、burst 分量、完整 BBO 图和统计。各分区仅保留 reducer 状态及有界 uint64 审计输出，不保留候选数值数组。完整图保持全部合格唯一边。额外线程和状态预算由现有账本预约；无可用槽时顺序处理相同逻辑分区。输入、每线程状态、哈希输出与最终转交的峰值都须纳入 E4 内存证据。此节为实施设计，尚无股内并行验收结果；不以配额或线程数量代替实测核利用率。

### E3：固定逻辑分区与共享账本准入

`bc1474357ed8068cb952c7df8ec831aae340f796` 已进入本机 main、推送，两台本线 worktree 同步并构建 `native-build-r32`。重股按输入工作量固定为 16 个连续撤单分区，小股低于 `minimum_parallel_rows` 时固定为 1 个；分区选择不依赖线程数。C++ 分区借用输入，独立完成全流，根状态按分区次序归并 local/transform/response 赢家、split/merge top-k、burst 分量和完整 BBO 图。额外线程通过已有 `_thread_slots` 向 SharedCompute 预约完整分区预算；无额外槽时顺序执行相同逻辑分区。

两台各 57 项定向检查通过（wenjie 3.87 秒、wangly 3.85 秒）：候选游标、audit、6 个正式入口以及 1/4/8/16 线程。合成输入下的候选/门槛计数、分组、burst 与当前 Python 参照通过 E1；同一原生代码在四档线程数下，最终 schema 和列式输出序列化字节完全一致，账本槽全部归还。无边界翻转。该检查验证结果与资源准入逻辑，尚未测定重股实际核利用率或 CPU 收益；E4 保留实测要求。[wenjie](2026-10-27-pair-native-engine-evidence/wenjie-fixed-partitions-r32.txt)、[wangly](2026-10-27-pair-native-engine-evidence/wangly-fixed-partitions-r32.txt)、[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r32.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r32.json)。guard 分别为 `pair-engine-fixed-partitions-r32_20261027T120436Z_a2012cfbc4a448d1ba2b6cf114672dee.json`、`pair-engine-fixed-partitions-r32_20261027T120438Z_0bbd1ae49cbb4c6383347aa5aad34c60.json`。

### E3：沪市正式双变体与 special-gap 诊断适配

`719a2cae26f7e193b4bc50d44b18e48e0700a0d4` 已进入本机 main 并推送，wenjie 本线 worktree 同步、构建 `native-build-r33`。复用评核回到 `collect_kernels`、`SpecialGapSink`、`_PublicDualVariantReducer.bind_context/finish` 与 `collect_structural`：H2 的诊断结果直接接收 visitor 的全流 special-positive-gap 计数；H3 把同一 sink 的 px/act 收集器同时绑定到 C++，沿用现行 `finish`、支持归约及全局匹配，共用 BBO 几何窗口。没有修改沪市线的文件。

10 项定向检查通过（2.25 秒），新增实际 dual reducer 的 px/act 入口和实际 SpecialGapSink，而非用两个独立单变体测试代替。覆盖科学计数、全部 accepted row 的 gap 审计、两变体 BBO 支持与正值计数、固定分区和线程字节检查。E1 通过，无边界翻转。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r33.json)、[检查](2026-10-27-pair-native-engine-evidence/wenjie-sse-dual-adapter-r33.txt)。guard 为 `pair-engine-sse-dual-adapter-r33_20261027T121300Z_b762dc688d5b4b79b1bce89d885bbcc7.json`。wangly 仍在 r32，尚未同步本项。另补 audit/cursor 的寿命约束；根状态、审计和活动分区在总状态预算中分别限额。

### E4：真实单股验收准备

新增 `benchmark_pair_native_stock.py` 复用 `FormalPanelConsumer`、`read_matching_stock_input`、QueryPlan 网关、正式运行参数与既有 pair producer；通过任务内观察器截取正式 stream 的结果，在内存中核对 local、group、burst、transform、BBO 与正式输出。不会生成日签收、上传到既有分片任务或落盘原始行情。保留比较 JSON 和资源摘要，控制材料总额仍为每账户 64 MiB；单股派生文件临时合计上限 768 MiB，本线 `/tmp` worktree、构建和验收热文件合计不超过 1 GiB。每例核验与证据保存后清理该例派生文件，避免多例累积。消费者的 summary 审计沿用当前正式能力。

深市 P75 重股由原全日剖析日志当前核实：shared 边界最重三只为 300164（30.702 秒）、000988（30.696）、002565（29.857）；另选全股耗时靠前的 300502。剖析计时存在并发放大，仅用于选样。沪市用已登记 P75 重股 600584、600667、600206。两市场仍只取各股；沪市完整 Q_equity 使用既有 `sse-stage1-20261011/integrity/equity-2026-06-30-channel-*.npz` 派生索引，不重建整日频道流。阶段状态从已签收的同日 phases 派生投影核对。

300059/2024-10-10 将在当前代码 Python 入口完整重算，同输入再跑原生。001391/2024-12-30 只完整跑原生，Python 比较限定最多 32 个撤单且原始窗口上界不超过 100 万位置；若单撤单本身越界则拒绝该子集。原始候选、门槛、最终候选、内存峰值、CPU、墙钟与实际并发分别留证。首个 300164/2026-03-19 guard 已完成原始单股读取，随后因稀疏检出未包含已登记的兼容性 proof 文件而在参数校验阶段退出，未进入评分；无原始数据落盘。已补入既有 proof 的精确路径，并把运行参数校验前移到查询前。失败 guard 为 `pair-engine-szse-p75-300164-r34_20261027T122411Z_fedb945bbaef4161ae82cc9fe79fdf46.json`，7 项正式入口检查在该 guard 内通过。临时稀疏检出从 56 MiB 增至 81 MiB，仍在既定包络内。随后 r35 在引擎初始化时拒绝了验收器沿用的 v1 范围：当前 T1 运行包要求 v3 的精确 feature manifest。验收器现按运行包 content_sha256 选择唯一已登记范围及配套 v7 registry，并在取数前完成两种模式的完整引擎初始化；不改运行包、登记文件或校验条件。r35 guard 为 `pair-engine-szse-p75-300164-r35_20261027T122846Z_1405174d12c74739becd75c4866e7429.json`。真实单股评分与比较尚未完成。

### 待完成工作

### E3：候选、多签名与局部最优的无数组融合

`138ad30503c9a4e0f76a8750aa1ab9e029f31207` 已进入本机 main、推送并在两台本线检出运行。`NativeLocalReducerPlan` 将多签名打分与稳定局部最优直接接到 `CandidateCursor.advance`；每个候选只在栈上保存数值，签名间复用分量，随即更新每个撤单锚点的赢家。批评分接口与融合入口共用 `score_candidate` 和同一参数验证。只导出最终赢家位置与四个分量，没有候选评分数组；输入由游标租约保活，存在 reducer 时拒绝旁路读取或提前销毁游标。

Windows 默认关闭检查 73 通过、191 原生项跳过；两台各 264 通过（wenjie 4.54 秒、wangly 4.73 秒）。融合检查覆盖两市场、规范/乱序时间、7/127/10000 位置续接，以及 8 个含/去价、数量参照、p、sequence、权重和 display_only 签名；候选计数及最终胜出身份一致。同版本不同续接上限的输出逐位一致。按 E1 核对四个分量，合成最大相对误差 `1.5193762499692908e-16`，边界翻转为空。

5000 个合成订单、715 个撤单、415,798 个窗口候选；门槛保留 112,754，重叠后 98,365。8 个签名的“窗口准备→枚举→门槛→派生→打分→局部最优→赢家展开”当前数组参照 CPU 0.389004342 秒、墙钟 0.389044780 秒，融合 C++ 为 0.025952896/0.025950944 秒，组件边界 CPU 约降 93.3%。原生赢家与签名状态保留 326,752 字节，另借用逐股输入和窗口索引；该数值不是进程总峰值。此输入使用同侧单 segment、数量门槛 1、无价格硬门槛，双方配置相同；不与上一条不同 segment/价格配置的候选计时直接相减，也不外推全配对流。

两台源码 SHA `f00e4791f42ee03d6368caaf2ad115c72bc56bbfabb4c1a14ab36338bdc3fa98`、库 SHA `734bab30ca93aa71916a36546c4bde40819bbc8846acac684f3b05ecd193f7a0` 相同。[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r16.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r16.json)、[完整比较与 CPU](2026-10-27-pair-native-engine-evidence/wangly-fused-local-cpu-r16.json)、[wenjie guard](2026-10-27-pair-native-engine-evidence/wenjie-fused-local-guard-r16.json)、[wangly guard](2026-10-27-pair-native-engine-evidence/wangly-fused-local-guard-r16.json)保留指定版本与资源。该融合入口尚未接管正式 stream 的全部消费者。

### E3：split/merge 与候选循环融合

`daded264d102b69b75b08bb8ccdc25d82d645a19` 已进入本机 main、推送；两台本线 worktree 已同步该版本，构建为 `native-build-r17`。复用评核覆盖 `_BoundedGroupReducer._materialize_state` 和 `pair_group_update`：批接口与融合 visitor 共用 `update_group_candidate`，最终展开共用 `_bounded_group_frame`。固定槽按完整撤单锚点和新单位置索引，每个签名的源序号只随其 sequence 选中的候选递增；没有候选评分或分组中间数组。状态在分配前按撤单、新单、签名和组大小核算，不合预算时报错。

Windows 71 通过、193 原生项跳过；两台各 264 通过（wenjie 13.13 秒、wangly 13.25 秒）。新增三组 split/merge 检查覆盖两种时间轴、sequence、含/去价签名、2/3/5 槽、7/127/10000 位置续接，逐组比较内部帧与切片；同版本续接上限变化逐位一致。14 项比较器检查通过，最大相对误差 `1.6377661703682433e-16`，离散差异和边界翻转为空。

5000 个合成订单、715 个撤单、415,798 个窗口候选、98,365 个最终候选，8 签名加三组分组的“窗口准备→候选→门槛→打分→局部最优与分组→最终展开”参照 CPU 0.152012681 秒、墙钟 0.152025886 秒，融合 C++ 为 0.060027409/0.060027281 秒，CPU 约降 60.5%。状态保留 5,830,889 字节，另借用逐股输入和窗口索引；该数值不是进程峰值。不将此组件收益外推为完整配对流。

源码 SHA `13d8fe4da68a4c288ec37164e571e9ba228ba04ce3a5438e90c6426d0d1dfc8c`，库 SHA `7a52fc018d7dae6a5ff5db76223ae69ba86d86e11eaf70aea7f8734e88e75c87`。[完整比较与 CPU](2026-10-27-pair-native-engine-evidence/wenjie-fused-groups-r17.json)、[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r17.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r17.json)及两台测试日志保留实际结果。heavy_task guard 分别为 `pair-engine-fused-groups-r17_20261027T101024Z_142a7389e62f4eee8c1bb634be934cec.json`、`pair-engine-fused-groups-r17_20261027T101024Z_035c44253a2b40bea65f6c1118b3935a.json`，位于各账户 `hdd-store/outputs/sirui/algobench/reports/guard/`。

### E3：burst 与候选循环融合

`79cad60a5e9d8be6cbc822fca587083ad6c9bf7e` 已进入本机 main、推送，两台本线 worktree 已同步。wenjie 的 `native-build-r18` 已构建并验收；wangly 尚在 heavy_task 队列中，不能将同步写成已运行。复用评核以 `_ArrayBurstReducer.consume/finish` 与 `pair_burst_union` 为准：批接口和 visitor 共用 `burst_union_one`，最终成员、数量和几何均值仍由现行 `finish` 收尾。节点直接使用逐股撤单/新单轴，省去逐批 unique 与字典映射。累计顺序独立于 advance 上限，未增加候选中间数组；所有节点状态先核算预算，导出只在最终收尾发生。

Windows 71 通过、197 原生项跳过；wenjie 268 通过（10.60 秒）。新增两市场、规范/乱序时间轴、四个含 sequence/p/去价签名的 burst 证据比较，7/127/10000 位置续接输出逐位一致。5000 合成订单、715 撤单、98,365 最终候选，8 签名局部最优加四组 burst 的完整组件参照 CPU 0.132959305 秒、墙钟 0.132962750 秒，融合为 0.032410267/0.032409318 秒，CPU 约降 75.6%。原生状态保留 1,698,936 字节，另借用逐股输入和窗口索引。E1 比较通过，最大相对误差 `1.5193762499692908e-16`，无离散差异或边界翻转；该结论不代替真实重股检查。

源码 SHA `bec9dfeada664fe8ad6e9394fb2ce586cefffc3c6d11971b84e04ead83f1a998`，库 SHA `f81d0b9fe1eb22ca7573daeafc58701042447a28858d140edc04d16c2a326822`。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r18.json)、[完整比较与 CPU](2026-10-27-pair-native-engine-evidence/wenjie-fused-burst-r18.json)。wenjie guard 为 `pair-engine-fused-burst-r18_20261027T101533Z_5adc6c6bd3c9498aab4fed6ec22510cb.json`，保存在该账户 `hdd-store/outputs/sirui/algobench/reports/guard/`。

### E3：六类标准 transform 与候选循环融合

`1a11a505c9308145ebcb80e06ebacfe43879b278` 已进入本机 main、推送，wenjie 本线检出同步、构建 `native-build-r19` 并运行。复用评核覆盖 `build_pair_stream_array_transform`、`_marketability_by_order`、`_execution_speed_by_order`、`_columnar_numeric_values` 和 `_take_int_lookup_values`。逐股 lookup、可成交性、执行速度与紧急重报的生命周期时间核继续调用现有函数；C++ 只计算每个候选的同价刷新、进攻/节省价格、改善排队、撤单后转市价和紧急重报分数，保留原乘法顺序。基础与 transform 共用 `update_local_winner` 的有限性、范围和稳定比较键。辅助列与赢家状态一起核算预算，最终仅导出赢家，不生成候选 transform 数组。

Windows 71 通过、201 原生项跳过；wenjie 272 通过（11.01 秒）。两市场、规范/乱序时间轴、NaN/负/零/正排队值和完整生命周期投影均核对；7/127/10000 位置续接结果逐位一致。5000 合成订单、715 撤单、98,365 最终候选，含六类投影和赢家展开的完整组件参照 CPU 0.194235262 秒、墙钟 0.194256304 秒，融合为 0.021169266/0.021167139 秒，CPU 约降 89.1%。原生状态与辅助列保留 417,386 字节，另借用逐股输入和窗口索引。E1 全部通过，最大相对误差 `1.679229217074977e-16`，无离散差异或边界翻转。

源码 SHA `c6967b8ed81fe949937c82172030680a03365c683adbf26caf5f32acaf684aa6`，库 SHA `1973d89f4ea4e9fab17c1083a514ffd040acf65a3f317f58c2cb42dc8bd4a882`。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r19.json)、[完整比较与 CPU](2026-10-27-pair-native-engine-evidence/wenjie-fused-transforms-r19.json)。guard 为 `pair-engine-fused-transforms-r19_20261027T102256Z_9943340801fb42ec83508210487ae5e3.json`，位于 wenjie 的 `hdd-store/outputs/sirui/algobench/reports/guard/`。wangly 的 r18 仍在排队；本节不声称其已运行 r19。正式响应与 legacy queue transform 仍待候选循环融合。

### E3：正式 impact response 的无数组融合

`3aacb5b1ad93d28f82c66ddf172325b72b00722e` 的引擎实现与 `939901d9d5ae0f6b7d6896c8bae64e3afaadb2a7` 的可观测输入用例已进入本机 main、推送；两台本线检出当前为后者，沿用相同源码的 `native-build-r21`。`NativeResponseBundle` 借用现行 evaluator 构造的逐股强度、CSR 和 weighted/RMQ，`NativePairReducerPlan` 在候选 visitor 内直接计算动作通道、规则查询、来源选择和局部赢家。p=1/微秒对齐沿用现行 weighted 选择，其余情况走 C++ 完整时间核窗口；批查询与 visitor 共用 `ResponseIndex.query_rule`。纯单的 px/act、v3/v5 动作定义保持现有规则。索引与辅助列按租约保活，借用期间拒绝销毁；候选响应数组、字典和 DataFrame 均不生成。

通用索引 `f1efee8a177b2b1c6ce7770a00c9cd61a5f17c0b` 在 wenjie 253 项相关检查通过（9.68 秒），覆盖 p=0.5/1/2、ns 时间戳、完整 int64 触发排除、下溢零值并列和冷热缓存。同一引擎源码的两台组合回归各 311 通过、2 项在当前 Python 参照中失败（13.28/13.46 秒）：合成 act 输入缺失对手价，NaN 导致 `_scan_impact_chunk` 的空数组 argmax。失败日志原样保留；这不是边界翻转，也没有将其判为 native 通过。可观测输入的 15 项针对检查随后在两台通过（2.67/2.68 秒，213 项未选），覆盖原生、px/act、v3/v5、三种 p，7/127/10000 位置续接逐位一致。缺失 act 输入的现行参照错误单独保留，真实单股须再核对是否触发；未据此改变动作方法或缺失定义。

1000 个合成订单、143 撤单、72,607 窗口候选、16,530 最终候选，五个共用计算组的完整响应组件参照 CPU 0.839083419 秒、墙钟 0.839118667 秒，融合为 0.021970367/0.021967497 秒，CPU 约降 97.4%。原生状态、固定容量缓存与辅助列保留 58,834,363 字节；本例 cache hit/miss/retry 为 21,942/1,050/0。E1 通过，最大相对误差 `0`，无离散差异和边界翻转。完整候选仍未连入正式 stream，不能用该组件结果宣称引擎已集成。

源码 SHA `b2b26327389611fc4b923cd968791e4d90531969e4a48c5cbff8d9532f458eef`，库 SHA `d773cbfeb081c3885fab791ca4cbe8af68e230f3ac184a927379d3952d9ad5b4`。证据：[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r21.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r21.json)、[CPU 与比较](2026-10-27-pair-native-engine-evidence/wenjie-fused-response-r22.json)、[参照失败日志](2026-10-27-pair-native-engine-evidence/wenjie-fused-response-test-r21.txt)、两台 r22 测试日志。r22 guard 分别为 `pair-engine-fused-response-r22_20261027T103911Z_ab50c4d26cec4e16b01e5a09d3c3c1f3.json`、`pair-engine-fused-response-r22_20261027T103911Z_4553795361de4b87b79eb6ed6c17f3ee.json`，位于各账户 `hdd-store/outputs/sirui/algobench/reports/guard/`。

wangly 的 burst r18 已在排队结束后完成：268 通过、12.19 秒，库身份与 wenjie 一致；guard 为 `pair-engine-fused-burst-r18_20261027T102928Z_639b3aec1ab846009b27f1ccb36d6032.json`。此前待运行状态以该实际记录补齐。

### E3：BBO 窗口、支持与完整图的候选循环融合

`b45df62771bc7e89c703a324798eb729505ce386` 的融合实现、`1467b1cb2f23ec664a7b53ba93948f9b0b469cb7` 的绑定修正及 `3de3bc86cdd61554afdff1257a06a8c4e198900d` 的图增长检查已进入本机 main、推送。wenjie 本线检出为后者，沿用相同 C++ 的 `native-build-r23`；wangly 尚在该构建轮次的 heavy_task 队列，不能宣称已完成该轮。

复用评核覆盖 `BboResponseInputs`、`public_response_profiles`、`_linear_response_features`、`_product_ranges`、`BboEdgeAccumulator.match`。事件轴和逐股投影继续复用；支持批入口与 visitor 共用 `bbo_response_weight`，完整图批入口与分块图共用 `put_bbo_edge`。同一 old/action/own/kernel 的窗口只准备一次，px/act 共用几何；零门槛支持累计全部严格正计数，只有幅度超过既有最大值时更新事件支持。下溢不能用正值下界证明时逐项核对。缓存不足时完整重算，不截断窗口。正惩罚与匹配路径保留每条合格唯一边，按 4096 边块增长，哈希扩容单独预算临时峰值；没有复制整张边图。最终全局匹配复用已验收的现行入口。

Windows 272 通过、235 原生项跳过。wenjie 的相同 C++ 组合回归 492 项通过；15 项响应绑定因本线重构的变量引用失败，修正后 28 项响应/BBO 检查通过（4.58 秒）。随后 BBO 14 项定向检查通过（1.18 秒，228 项未选），覆盖 own/opposite、支持与完整匹配、p=0.5/1/2、px/act、0/默认缓存、三种续接上限、两变体共用窗口和超过 4096 边的增长。缓存关闭、续接上限变化的最终支持、计数与匹配逐位一致。

| 1000 合成订单、143 撤单、16,530 最终候选 | 参照 CPU 秒 | 融合 CPU 秒 | 参照/融合墙钟秒 |
|---|---:|---:|---:|
| 零门槛支持，256 个 BBO 事件 | 0.013911705 | 0.004895833 | 0.013913063 / 0.004895046 |
| λ=0.001 完整图与匹配 | 0.017366052 | 0.007050232 | 0.017366635 / 0.007048868 |

两条路径严格正候选均为 2996；完整图拒绝 2749、保留 247 条唯一边。支持路径保留 107,505 字节，匹配路径在最终转交前保留 438,265 字节；另借用逐股输入。窗口准备 245 次、命中 6247 次。本例组件 CPU 分别约降 64.8% 和 59.4%，不是 600584 或全日收益。E1 通过，最大相对误差 `2.097324930686836e-17`，无离散差异或边界翻转。

源码 SHA `e59a9844af76dbde4ddad51dcfc8e5a8553c74590489dc079d232706bb8aa074`，库 SHA `0f50aebeb704049db15bdd1dfd87e624f1036e4342719e4ac81cbf3edc1ae04c`。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r23.json)、[支持比较与 CPU](2026-10-27-pair-native-engine-evidence/wenjie-fused-bbo-r25.json)、[完整图比较与 CPU](2026-10-27-pair-native-engine-evidence/wenjie-fused-bbo-matching-r25.json)、[定向检查日志](2026-10-27-pair-native-engine-evidence/wenjie-fused-bbo-test-r25.txt)。r25 guard 为 `pair-engine-fused-bbo-r25_20261027T110325Z_3a781a775753404d978fecbf8a31422f.json`，位于 wenjie 的 `hdd-store/outputs/sirui/algobench/reports/guard/`。

当前 bundle 对 whole_day_actions/record_action_diagnostics 明确拒绝，尚未提供这些执行统计的 native 适配；不能据此放行 H2/H3 整体集成。最终图转交沿用现行全局匹配，输出预算单独检查。原生没有收集独立 BBO 组件时钟时，telemetry 显式登记 `component_clock_collected=False`，组件耗时以本节独立边界计时为准。

### 检查总量复核

本轮开发与检查周转已超过一小时，按规约缩到每项改动的最小等价检查：不扩展合成参数网格，不增加整日；新 C++ 共用哈希改动只补两市场组件回归，绑定和用例修正只重跑受影响项。BBO 增长检查用于确认分块边图没有丢边。E4 指定真实单股、股内核利用率、进程数与股票顺序检查仍保留，不能用组件检查替代。

### E3：legacy queue transform 与候选循环融合

`632bb243457e714d3c0de7314bc6c95b64d1b93d` 已进入本机 main、推送；wenjie 本线检出同步、构建 `native-build-r26` 并运行。复用评核覆盖 `build_pair_stream_array_transform` 的 legacy 分支、`_queue_order_actions`、`_latest_better_price_order`、`_effective_queue_price` 与 `_hybrid_kernel`：现行 factory 不导出逐股辅助列，原生投影继续调用上述公共检索和时间核，按每个撤单预备两个不同订单的最新合格动作。候选 visitor 按新单 ID 选择未被排除的第一/第二动作，保留 `(shock_strength*time)*(base_score*queue_improvement)` 的乘法顺序；零动作与缺失状态按现行数组路径处理，sequence 在进入 transform 前筛选。

wenjie 45 项融合相关检查通过（8.33 秒，199 项未选），包含其他 reducer 的回归、规范/乱序时间轴、正值/零/缺失排队量、两种 sequence、两个队列尺度、两级动作排除与 7/127/10000 位置续接。5000 合成订单、715 撤单、98,365 最终候选，两个 legacy transform 的完整组件参照 CPU 0.154113661 秒、墙钟 0.154126769 秒，融合为 0.027142608/0.027141860 秒，CPU 约降 82.4%。保留状态及辅助列 314,684 字节，另借用逐股输入。E1 通过，最大相对误差 `0`，无离散差异或边界翻转；不同续接上限逐位一致。

源码 SHA `09f161f5535e173a46ba65e39b920fee92bf54a9af2dbdd804fac2ad919b96e6`，库 SHA `093ea5a1859e14a986b8120a6396fa1dcc1247342c720d4d6de752e64c487e87`。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r26.json)、[比较与 CPU](2026-10-27-pair-native-engine-evidence/wenjie-fused-legacy-r26.json)。guard 为 `pair-engine-fused-legacy-r26_20261027T111316Z_27846f96a3bb443db5f9357fba650e9d.json`，位于 wenjie 的 `hdd-store/outputs/sirui/algobench/reports/guard/`。wangly 的 r23 仍排队，未将该账户同步或运行状态写成完成。

### E3：F42 区间前两名选择

`91e6662866ec57baa9a7a459160ec77f4558d5cb` 已进入本机 main、推送；两台本线检出均同步该版本、构建 `native-build-r27`。修改共享结构采集文件前核对了最近提交与 main 工作区，只修改本线归属的 `_range_top_two_edge_indices` 分派。复用评核以 `_range_top_two_edge_indices_impl`、`_insert_top_two`、`_f42_best_responses` 为准：保留当前二名选择、较小 edge index 的并列键及有限性规则，C++ 只迁移区间树循环；F42 窗口准备、模糊并列复核和最终响应计算共用原函数。原 Numba/Python 参照保留。

Windows 48 通过、243 原生项跳过（24.05 秒）。wenjie 五项定向检查通过（1.82 秒），覆盖空/单点/非二次幂轴、相邻浮点与非有限优先值、独立穷举排序、预算拒绝，以及 100 组合成 F42 最终响应与 ragged oracle 的逐位检查。wangly 在最新库上补齐 56 项融合、F42 与通用响应检查（10.40 秒），此前排队轮次的绑定失败已由当前版本实测补齐；不是据同步状态推定通过。

250,000 个合成区间、65,536 个点，当前参照 CPU 0.048864717 秒、墙钟 0.048868019 秒，C++ 为 0.019084866/0.019083574 秒，CPU 约降 60.9%。两名赢家均为 int64，E1 全部精确一致，离散身份 SHA 同为 `9d70b1a6e5aed48761622270af7eba369bc15ade61032f87c2e4b3cee99d39a0`，无边界翻转。

源码 SHA `47a5a2721abebac907a8115b891ca7eae67f80a60a277fa5be9d5451e6de136e`，库 SHA `a149b4a9e785837bf2f6712dae1b2ae0b5f2b4d6292364dfa9dfc5785dc968ba`。[比较与 CPU](2026-10-27-pair-native-engine-evidence/wenjie-f42-interval-r27.json)、[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r27.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r27.json)、[wangly 补齐检查](2026-10-27-pair-native-engine-evidence/wangly-fused-catchup-test-r27.txt)。guard 分别为 `pair-engine-f42-interval-r27_20261027T112134Z_2101fbe2ef934b58a7deccc6f1f83383.json`、`pair-engine-fused-catchup-r27_20261027T112202Z_3273a6d3066645aa9e9d4571d0e19a94.json`，位于各账户 `hdd-store/outputs/sirui/algobench/reports/guard/`。

### E3：候选统计与校准直方图状态

`dea6b6224cc698dadd1a726f6ac6613ce94acfe4` 已进入本机 main 并推送。wenjie 本线 worktree 已同步该版本，构建 `native-build-r28`；沪、深两个合成入口检查通过（2 项，0.51 秒）。复用评核覆盖 `PairStreamSummarySink`、`PairCandidateBatchView.pandas_row_hash_bytes`、`formal_numeric_hash` 和校准 sink 的 `export_state/merge_state`：字符串和输入列按现行算法逐股预哈希，C++ 共用原逐列组合公式，只导出每个 accepted row 的 8 字节指纹；不输出候选数值中间数组。校准直方图在 visitor 内累计，theta_qty 对唯一原距离用现行 numpy.log1p 后重新合并，保留当前统计定义。

检查覆盖两市场全宽 int64 身份、原生浮点列的逐行指纹、数量直方图值与次数、序列计数及价格审计计数自洽；全部逐位一致，无边界翻转。本节尚无独立 CPU 前后比较；该状态将随正式 stream 适配测量，不能据两项检查推定 E4 通过。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r28.json)、[检查记录](2026-10-27-pair-native-engine-evidence/wenjie-candidate-audit-r28.txt)。guard 为 `pair-engine-candidate-audit-r28_20261027T114608Z_66215ac28e404e00826add4dfdb73408.json`，位于 wenjie 的既定 guard 目录。wangly 本线 worktree 仍在 `91e66628`，本项尚未同步或运行。

### E3：正式 stream 的融合入口

`00fbf530036877978d5dfe87c06461edf6e36afc` 接入正式 `produce_pair_candidate_stream`；`56763b7c6b680d9575a4c99306a7e51fc5386435` 补齐赢家重建和 BBO 整股执行适配，均已进入本机 main 并推送。新增 `fused_stock=False`，只有 `enabled=True` 且 `fused_stock=True` 才走无候选数值数组的正式入口；原 Python 路径完整保留。绑定只借用逐股列，所有 reducer 在同一 visitor 更新；最终赢家再调用公共候选列工厂和评分投影重建输出。summary 直接消费逐行 uint64 指纹，H2 校准通过现行 `export_state/merge_state` 协议收尾。

wenjie 在指定版本、r28 库上完成 6 项最小入口检查（1.31 秒）：summary、六类标准 transform、impact response、H2 校准、px/act BBO 整股支持。科学候选计数、订单集合、最终赢家 schema/离散值、BBO 正值/拒绝/图计数与价格距离直方图等价，浮点通过 E1；同版本重跑的指纹逐位一致，无边界翻转。初始参照夹具缺少完整响应上下文；随后本线赢家工厂漏传 signature；两项均已修正，失败 guard 与最终通过记录可追溯。[最终检查](2026-10-27-pair-native-engine-evidence/wenjie-formal-stream-r31.txt)。最终 guard 为 `pair-engine-formal-stream-r31_20261027T115549Z_630a51ec214d4e028652d7104366c2ff.json`。

执行统计按实际算法记录：原生批次数代表续接调用；Arrow/DataFrame 候选物化为零；标量价格抽查为逐股前 64 个数量门槛通过项。BBO 的 action_diagnostics 标记 `native_fused_window_cache_v1`，报告原生窗口准备和命中次数，保留 requested_whole_day_actions/requested_action_diagnostics。它们不作为科学计数伪装成旧批缓存统计。当前没有独立正式入口 CPU 前后测量，仍须 E4 指定股票给出。归档型 sink 暂不支持 native fusion，明确报错；需要逐候选留存的配置仍选择 Python 参照入口。

### E2：股内并行实施细化

复用评核包括 `candidate_pair_workload`、`contiguous_workload_cuts`、`merge_local_frames`、既有 production/structural 分片入口以及 C++ 的 `update_group_candidate`、`burst_union_one` 和 `put_bbo_edge`。旧 production 分片把分组、burst 和部分 BBO 留在串行扫描，不能满足全流融合；新实现固定 16 个逻辑撤单分区，按原始窗口工作量切连续轴，实际并发由 SharedCompute 准入决定。1/4/8/16 线程使用同一分区、同一归并次序，不随资源改变浮点折叠顺序。

每个活动分区借用原始列、独立更新有界 reducer 状态；根状态按分区顺序合并最终赢家、top-k、burst 分量、完整 BBO 图和统计。各分区仅保留 reducer 状态及有界 uint64 审计输出，不保留候选数值数组。完整图保持全部合格唯一边。额外线程和状态预算由现有账本预约；无可用槽时顺序处理相同逻辑分区。输入、每线程状态、哈希输出与最终转交的峰值都须纳入 E4 内存证据。此节为实施设计，尚无股内并行验收结果；不以配额或线程数量代替实测核利用率。

### E3：固定逻辑分区与共享账本准入

`bc1474357ed8068cb952c7df8ec831aae340f796` 已进入本机 main、推送，两台本线 worktree 同步并构建 `native-build-r32`。重股按输入工作量固定为 16 个连续撤单分区，小股低于 `minimum_parallel_rows` 时固定为 1 个；分区选择不依赖线程数。C++ 分区借用输入，独立完成全流，根状态按分区次序归并 local/transform/response 赢家、split/merge top-k、burst 分量和完整 BBO 图。额外线程通过已有 `_thread_slots` 向 SharedCompute 预约完整分区预算；无额外槽时顺序执行相同逻辑分区。

两台各 57 项定向检查通过（wenjie 3.87 秒、wangly 3.85 秒）：候选游标、audit、6 个正式入口以及 1/4/8/16 线程。合成输入下的候选/门槛计数、分组、burst 与当前 Python 参照通过 E1；同一原生代码在四档线程数下，最终 schema 和列式输出序列化字节完全一致，账本槽全部归还。无边界翻转。该检查验证结果与资源准入逻辑，尚未测定重股实际核利用率或 CPU 收益；E4 保留实测要求。[wenjie](2026-10-27-pair-native-engine-evidence/wenjie-fixed-partitions-r32.txt)、[wangly](2026-10-27-pair-native-engine-evidence/wangly-fixed-partitions-r32.txt)、[wenjie 构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r32.json)、[wangly 构建](2026-10-27-pair-native-engine-evidence/wangly-build-r32.json)。guard 分别为 `pair-engine-fixed-partitions-r32_20261027T120436Z_a2012cfbc4a448d1ba2b6cf114672dee.json`、`pair-engine-fixed-partitions-r32_20261027T120438Z_0bbd1ae49cbb4c6383347aa5aad34c60.json`。

### E3：沪市正式双变体与 special-gap 诊断适配

`719a2cae26f7e193b4bc50d44b18e48e0700a0d4` 已进入本机 main 并推送，wenjie 本线 worktree 同步、构建 `native-build-r33`。复用评核回到 `collect_kernels`、`SpecialGapSink`、`_PublicDualVariantReducer.bind_context/finish` 与 `collect_structural`：H2 的诊断结果直接接收 visitor 的全流 special-positive-gap 计数；H3 把同一 sink 的 px/act 收集器同时绑定到 C++，沿用现行 `finish`、支持归约及全局匹配，共用 BBO 几何窗口。没有修改沪市线的文件。

10 项定向检查通过（2.25 秒），新增实际 dual reducer 的 px/act 入口和实际 SpecialGapSink，而非用两个独立单变体测试代替。覆盖科学计数、全部 accepted row 的 gap 审计、两变体 BBO 支持与正值计数、固定分区和线程字节检查。E1 通过，无边界翻转。[构建](2026-10-27-pair-native-engine-evidence/wenjie-build-r33.json)、[检查](2026-10-27-pair-native-engine-evidence/wenjie-sse-dual-adapter-r33.txt)。guard 为 `pair-engine-sse-dual-adapter-r33_20261027T121300Z_b762dc688d5b4b79b1bce89d885bbcc7.json`。wangly 仍在 r32，尚未同步本项。另补 audit/cursor 的寿命约束；根状态、审计和活动分区在总状态预算中分别限额。

### E4：真实单股验收准备

新增 `benchmark_pair_native_stock.py` 复用 `FormalPanelConsumer`、`read_matching_stock_input`、QueryPlan 网关、正式运行参数与既有 pair producer；通过任务内观察器截取正式 stream 的结果，在内存中核对 local、group、burst、transform、BBO 与正式输出。不会生成日签收、上传到既有分片任务或落盘原始行情。保留比较 JSON 和资源摘要，控制材料总额仍为每账户 64 MiB；单股派生文件临时合计上限 768 MiB，本线 `/tmp` worktree、构建和验收热文件合计不超过 1 GiB。每例核验与证据保存后清理该例派生文件，避免多例累积。消费者的 summary 审计沿用当前正式能力。

深市 P75 重股由原全日剖析日志当前核实：shared 边界最重三只为 300164（30.702 秒）、000988（30.696）、002565（29.857）；另选全股耗时靠前的 300502。剖析计时存在并发放大，仅用于选样。沪市用已登记 P75 重股 600584、600667、600206。两市场仍只取各股；沪市完整 Q_equity 使用既有 `sse-stage1-20261011/integrity/equity-2026-06-30-channel-*.npz` 派生索引，不重建整日频道流。阶段状态从已签收的同日 phases 派生投影核对。

300059/2024-10-10 将在当前代码 Python 入口完整重算，同输入再跑原生。001391/2024-12-30 只完整跑原生，Python 比较限定最多 32 个撤单且原始窗口上界不超过 100 万位置；若单撤单本身越界则拒绝该子集。原始候选、门槛、最终候选、内存峰值、CPU、墙钟与实际并发分别留证。首个 300164/2026-03-19 guard 已完成原始单股读取，随后因稀疏检出未包含已登记的兼容性 proof 文件而在参数校验阶段退出，未进入评分；无原始数据落盘。已补入既有 proof 的精确路径，并把运行参数校验前移到查询前。失败 guard 为 `pair-engine-szse-p75-300164-r34_20261027T122411Z_fedb945bbaef4161ae82cc9fe79fdf46.json`，7 项正式入口检查在该 guard 内通过。临时稀疏检出从 56 MiB 增至 81 MiB，仍在既定包络内。随后 r35 在引擎初始化时拒绝了验收器沿用的 v1 范围：当前 T1 运行包要求 v3 的精确 feature manifest。验收器现按运行包 content_sha256 选择唯一已登记范围及配套 v7 registry，并在取数前完成两种模式的完整引擎初始化；不改运行包、登记文件或校验条件。r35 guard 为 `pair-engine-szse-p75-300164-r35_20261027T122846Z_1405174d12c74739becd75c4866e7429.json`。真实单股评分与比较尚未完成。

### 待完成工作

剩余 E4 包括深市其他 P75 重股、两只完整图长尾、真实进程/股票次序确定性，以及配对选择变化的下游归因。沪市三只 P75 股的 H2/H3 已通过 E1；深市 300164 已完成完整对照和近并列交叉得分，翻转待用户审阅。完整图长尾采用较大分区和根状态预算继续运行。

当前 `open5m_corrected_344_scope_v3.json` 的 `excluded_computation.historical_baselines` 明确包含 f50；当前 v7 注册清单没有 `unexpected_response`。因此它保留历史 Python 分支，不进入本次正式 native 计划，也不加载历史延迟基准。响应模板库继续复用 `score_response_factor_bank` / `_score_response_factor_bank_indexed_kernel` 的 21 模板共用 Numba 扫描；它消费已归约的动作和事件，不重复枚举原始配对。市场线 P75 原始剖析中该银行为 103.865 / 11,952.021 CPU 秒，约 0.87%，见 `2026-10-27-szse-speed-gate-evidence/full-profile-p75-r03-summary.json`。原生已覆盖其配对动作输入及 F42 区间查询，模板库输出继续随完整正式单股与下游归因一起验收。

市场线后续集成须在执行配置中显式构造 `PairNativeExecution(enabled=True, build_manifest=..., ledger=共享账本, threads=...)`，通过 `pair_native_execution` 包住当前股票计算；并将 `native_pair_engine.identity` 纳入业务代码身份。默认 `PairNativeExecution()` 关闭开关。此处只是待完整引擎交付时的接入约束，尚未提供 E5 集成放行。

本机和两台服务器 worktree 仍保留，用于继续 E3/E4；尚未达到任务结束清理条件。没有运行整日、正式计算或速度门，也没有将组件结果写成 E5“集成就绪”。

### E4：深市 P75 首股的真实对照与待核边界

`551ad4026754aedbc76ee098d0b30ddd9ba4b463` 已在本机 main、GitHub 和 wangly 本线 worktree 核实。300164/2026-03-19 使用当前正式消费者、同一份内存输入完成 Python 与 native 全股对照；没有整日运行。取数为 94,942 条 order、55,959 条 trade、21,971 条 cancel。原始候选 31,717,313、门槛通过 1,201,658、最终接受 1,196,286；所有科学候选计数逐位相同。基础 local、group、burst 和普通 transform 通过 E1。

响应赢家和 BBO 匹配存在离散差异，正式输出有 131 个浮点列超出 E1。目前不能判定验收通过：所选响应分数相对差异最高约 4.51e-16，BBO 匹配分数最高约 4.16e-14，但仍需在两条路径上交叉计算替代选择的分差，逐例分类并列出下游变化。边界翻转待核，不能把接近分数作为已证明的翻转。

组件 CPU：Python 配对 19.720 秒、native 25.183 秒；对应墙钟 19.721 / 17.443 秒，native 融合遍历本身 2.813 秒墙钟。整股 Python 57.041 CPU 秒、56.728 秒墙钟；native 42.815 CPU 秒、35.062 秒墙钟。scope 内存峰值分别约 3.53 / 6.70 GiB。16 个逻辑分区和实际线程准入已记录，尚不能据此宣称用满 16 核。配对组件 CPU 收益尚未达到目标。

复用评核发现：`_candidate_record_batch` 已支持现成 child 查询索引；native 最终赢家重建原来逐次传 CSR，导致反复建立整股索引。正式 producer 已建立同一个索引，现直接复用，避免新增另一套 child 查询实现。另提供最多一百万对的显式验收候选轴，仍走同一个 C++ 门槛与打分 visitor，用于有界交叉比较；正式枚举默认路径不变。后续测量核对此项收益。

运行 guard 为 `pair-engine-szse-p75-300164-r36_20261027T123040Z_e41e62bdf60c4e569d485fbd2f2c552a.json`；原始结果暂存在 `/tmp/wangly-pair-engine-20261027/e4-szse-300164-r36.json`，无原始公司数据落盘。本节描述实测状态，E4 未完成，默认 native 仍关闭。服务器 worktree：`/tmp/wangly-pair-engine-20261027`、`/tmp/wenjie-pair-engine-20261027`。

### E4：有界边界核对与沪市单股入口

`fe2de6472bd29909f5020d096a446483db626f24`（child 索引复用）、`f83dba4b856ec14ee45d31a5e9e46d41812d1157`（交叉得分诊断）和 `41840bf0ad2fd3b930a81d5c73ddaf610f1f6481`（完整图诊断列压缩）均已进入本机 main 并推送 GitHub。wangly 本线 worktree 已同步后者。9 项受影响检查通过，压缩诊断后追加的匹配目标比较检查也通过。

300164 的 r38 真实对照已完成：631 处响应赢家变化均经过四个分数交叉核对，两个后端各自的赢家与替代项分差均在 1e-12 内，探针所选分数与全股分数一致。两张完整 BBO 图的边键逐位一致、全图分数通过 E1；两组匹配在两边图上的总目标值均一致。仍有 14 处匹配来源锚点需要单独交叉得分，正式输出的变化亦保留待审。因此该结果仍未通过验收，不自动放行近并列翻转。

r38 配对 CPU 为 Python 16.700 秒、native 24.815 秒，墙钟 16.701 / 16.783 秒；诊断额外复制完整图的边键和分数，Python 约 0.213 CPU 秒、native 约 0.323 CPU 秒，均单列记录。整股 CPU 35.390 / 42.791 秒，墙钟 35.355 / 34.746 秒。此轮 Python 已使用缓存后的编译代码，不能把首轮编译成本当成收益；索引复用尚未解决组件 CPU 偏高的问题。保留单股函数剖析以定位开销，不扩大测试网格。

沪市验收入口复用 `read_matching_stock_input`、`build_public_input`、`collect_kernels`、`collect_structural`、`SpecialGapSink`、`read_day` 和 `ChannelSequenceIndex.load`。单股原始输入仅在内存中保留；Q_equity 直接读取既有认证派生索引，不用单股重建市场时钟。H2 和 H3 独立构建各自投影，分别与 Python 参照比较；H3 使用实际双变体 reducer，额外比较 F40 紧凑事实、支持、来源及科学计数。工程尺度只作为本次单股对照的一致输入，读取既有 p75-r01 源文件并核对 SHA，不进行定参或登记修改。

边界诊断每种执行最多保留 2 GiB 的完整边键与分数，单股两种执行最多 4 GiB，计入父任务 28 GiB 预约；不持久化候选图。任务 100 GiB guard、64 GiB native 状态上限及磁盘保留上限不变。r37 在旧 512 MiB 诊断限额触发后正常停止，未被误记为通过。r38 guard 为 `pair-engine-szse-p75-300164-r38_20261027T130354Z_a605817c6c1b4004b75dcbaf7aaa7760.json`；结果在 `/tmp/wangly-pair-engine-20261027/e4-szse-300164-r38.json`。E4 仍在进行。

### E1 / E4：单股支持的压缩表示比较

沪市 600584/2026-06-30 已完成 H2 和 H3 两种实现的真实单股运行，全部候选计数、H2 六核摘要、普通 reducer、BBO 逐事件正支持及 F40 紧凑事实通过 E1。H3 仅在压缩支持行数上失败：Python 的 BBO 分布为 19,672 个浮点游程，native 为 19,668 个。已有逐事件支持比较通过，原因是相邻浮点值在 1 ulp 内合并或拆分，不能把游程数当作观察数。

新增共用 `stock_support_tolerance_comparison` 专供 `reduce_stock_day` 的等权单股支持：逐位验证每段权重等于整数次数乘 1/N，次数总和必须等于 eligible_observations；按两边整数累计次数的公共观察序位比较，不展开全量样本。浮点仍使用原 E1 的 1e-12 和按观察次数加权的 pooled finite nonzero absolute median。一般层级加权支持不能反推次数，会明确拒绝。原表格比较器的 schema、行集和离散标准不变，没有修改科学支持或阈值。

r39 CPU / 墙钟：H2 配对 Python 4.846 / 4.847 秒，native 4.560 / 0.477 秒；H3 配对 Python 13.911 / 13.912 秒，native 17.765 / 1.707 秒。整次 H2 采集分别 5.221 / 5.222 和 4.916 / 0.833 秒；H3 采集分别 15.919 / 15.920 和 23.288 / 7.230 秒。此轮包括尚未分解的首次 native 收尾开销，CPU 收益未通过，不把墙钟加速代替 CPU 总量验收。后续使用单股函数剖析定位。r39 guard：`pair-engine-sse-p75-600584-r39_20261027T130736Z_5793d5f3621f4d99bf006a87a81b0a21.json`。

### E4：沪市 P75 三只重股完成单股对照

`9340ebf65e15398933c8c3c6cc139d0a9d93b6a7` 已进入本机 main、GitHub，wenjie 本线 worktree 已同步。600584、600667、600206 / 2026-06-30 均完成 H2 六核采集和 H3 px/act 双变体采集，全部单股比较通过。支持比较按精确观察次数核对压缩编码；17 项共用比较器检查通过。本组无离散边界翻转。原始结果分别为 `/tmp/wenjie-pair-engine-20261027/e4-sse-<code>-r41.json`；guard 为 `pair-engine-sse-p75-stocks-r41_20261027T131721Z_0c9a08bdcae043c88ec4e78b06a4e339.json`。这不是整日定参、正式运行或测速运行。

300164 的 r40 补齐了 14 处 BBO 来源锚点的四分数交叉核对：全部为两边各自容差内的近并列，探针与全股所选来源分数一致；目前响应 631 例和 BBO 两组匹配均无未分类差异，仍须用户审阅翻转及下游正式列变化。r40 的自定义 thread_time 剖析在跨线程等待中出现不可能的累计秒数，不能作为函数 CPU 证据；总量 process_time、scope CPU 及墙钟记录有效。后续函数剖析改为内置墙钟，收尾各阶段直接采样进程 CPU，不从异常剖析时钟推断 CPU。

复用评核：`bbo_graph_chunks` 已是有界完整图出口，正式 `bbo_results` 又分配最终数组并逐块复制一次。新增带行跨度的同一图出口，让每块直接写入已准入的最终 NumPy 数组，保留原分块出口供组件验收和探针使用。整数键、分数和来源次序逐字节复制，不改边的选择、门槛或匹配方法。新增跨 4,096 行内部块及 4,093 行外部块的缓冲区保护检查；收尾直接记录图转交、匹配及各类赢家重建的 CPU 和墙钟。

### E3：BBO 零罚支持的跨批动作状态复用

真实 H3 CPU 证据显示，单窗口缓存仍反复计算同一可观测动作。复用评核检查 `BboGeometry.prepare`、`BboState.consume` 的零罚支持最大值与下溢计数分支，以及 Python `BboResponseCollector` 的整股动作归并。候选本身仍由同一 visitor 流动；新增按 `(old_position, action_ts, action_seq)` 精确整数键保留的有界动作摘要，保存两种反应的正窗口次数、最小正权重和已观察最大幅度。候选不改善最大幅度且全部乘积可证明不下溢时，直接累计整数次数；其余继续原窗口和原乘法。状态达到限额后使用原窗口路径，不改变科学结果。完整图及非零罚路径不使用该摘要。既有 BBO 检查已覆盖缓存关闭/开启的分数与计数字节一致性，此项沿用这些检查，不扩大测试网格。

### E2 / E4：完整图重股的内存准入与参照恢复

完整图重股保持 16 个逻辑分区和相同归并顺序，允许显式配置根状态、每分区状态和收尾图转交预算。并发上限同时受线程请求、全部分区状态总额和共享账本约束；不能用固定 16 线程均分后的小预算截断科学图。001391 与 300059 的单股验收采用 80 GiB 原生状态总额、32 GiB 根状态份额、12 GiB 每分区、44 GiB 收尾总额，父任务预约 56 GiB，账本 96 GiB；100 GiB / swap 0 guard 不变。分区池最多容纳 4 个完整分区，其他股票仍使用普通 16 线程设置。实际核利用、峰值和耗时以运行凭证为准。

每种完整模式结束后立即保存一行正式因子聚合（Parquet）、科学计数、计时、运行参数 SHA 和行文件 SHA。它们用于后续阶段失败时恢复已完成参照；不持久化原始行情、全候选或赢家输入表。异常结果列出实际完成的模式，不把已经完成的 Python 参照与尚未完成的 native 比较混为一项完成状态。300059 的 r42 已完成 Python 计算后，在 native 分区预算处停止；该轮没有可恢复的完整聚合参照，须在此保存规则下重算。001391 的 r46 也在同一预算保护处停止，尚无完整原生验收结果。

BBO 动作摘要仅用于可确认存在多次撤单的旧订单；连续同一动作直接使用当前状态，不逐候选查询哈希表。原窗口与原乘法仍处理不能证明安全省略的项。新增含重复撤单的缓存关闭/开启字节比较，用于核对摘要只省计算、不改分数或计数。

### E2：完整图分区的有界归并设计

完整图长尾不在每个分区内保留整段图。每个分区继续按原撤单/后继轴处理一次候选，保留局部赢家、group、burst、响应和审计；BBO 唯一边状态达到显式字节限额后续接，把当前完整唯一边归并到股级 C++ 图，再清空分区图。不是抽样或剪枝：全部合格边都经过同一个 max / 同分比较，科学计数和每分区来源次数仍累计到结束。

归并由主线程串行执行，分区扫描仍并行；其他 reducer 只在逻辑分区完成后按固定顺序归并。BBO 来源排序保留“逻辑分区起点、分区内来源序号”，全分区结束后按实际来源次数补齐原始全股序号；同分且动作键相同的边按该来源顺序取最早项。这样，分块大小、工作线程数和分区完成先后不会改变最终匹配。候选指纹输出按每分区已输出位置续写，不能在续接时覆盖前一块。

复用 `CandidateCursor.advance`、`put_bbo_edge`、`merge_pair_plan`、既有完整图和共享账本。新增的是游标续接点及只归并 BBO 图的内部接口；不另建配对器、门槛或匹配方法。每分区图初始限额 128 MiB；最后一对候选带来的窗口上界仍计入分区总状态保护。根图和最终 NumPy 转交继续单独准入；任何上限失败都停止该次运行，不截断图。默认普通路径保持现有批次；完整图长尾显式开启此执行方式。设计已写入，继续实施。

### E4：300059 完成当前 Python 参照，F40 工作区待复测

r49 使用 `1ff67c63abf076eb8f27ffff5afa55191f09a21f`。Python 全股墙钟 1,801.003 秒、CPU 1,800.575 秒，配对流墙钟 1,606.184 秒、CPU 1,605.707 秒，进程峰值 30,837,563,392 字节。科学计数为原始候选 1,532,664,339、基础门槛后 62,319,479、完整门槛后 62,048,820。正式聚合参照和身份已保存，行文件 SHA 为 `5ba43fb97f04350e0b1cf490b1a341f2c520fcdfecdeac3c94c74cd8b9407a35`。native 已完成配对，后续 F40 稀疏匹配触发 512 MiB 工作区保护；该轮没有完整 native 正式输出，不能记为 E4 通过。

单股重股验收显式把临时工作区上限设为 8 GiB；它是按实际分配计费的上限，不预分配该容量，100 GiB guard 和共享资源总额保持不变。绑定的拒绝信息记录所需字节与配置字节。配对完成后立即保存计数和计时检查点，避免后续评分失败掩盖已完成阶段。普通配置和生产默认值不变。两台临时 worktree 路径仍为 `/tmp/wenjie-pair-engine-20261027`、`/tmp/wangly-pair-engine-20261027`；001391 r50 尚在完整原生运行，E4 尚未完成。
