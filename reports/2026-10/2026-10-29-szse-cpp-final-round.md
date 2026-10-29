# 深市 C++ 最终轮

## 目标与执行边界

执行 `PLAN/2026-10-27-factor-speedup.md` 第 12 节。wangly 上按同一算法逐项移植 C++，以组件交替对照决定取舍，累计后测原三日并按 R4 外推。目标为全期墙钟不超过 32 小时；达标后在最终 SHA 重签 Z3 B/C/D。本轮不启动正式 601 日，不修改门槛、打分或选择规则。

2026-10-29 15:01（北京时间）现场：旧深市线和引擎第三轮均已结束；wangly 只有 init.scope，没有计算 guard scope，也没有 trading timer 或后继计算进程。本机 main 与 GitHub origin/main 同为 `4cf871f47807d45a0e38fe1eb6ce92ab11b7ad97`，wangly 清洁 main 为 `521c509dd45d41b55b30a0ebccf80325767562ba`。同步前完整扫描 cwd、maps、fd 和 Python 导入路径，没有检出引用；systemd 用户管理器和 sd-pam 的 cwd 读取受保护，身份已单列。ignored 运行材料保留。

当前会话 rollout 的 turn_context 确认模型为 `gpt-6.1-sol`、effort 为 `xhigh`；本机配置相符。本轮没有额外模型请求或子代理。

## 基线及已有分段证据

使用最新已签收的 `speed-lifecycle-constant-r01`，代码 `521c509d`、v6、两日在途、Python 配对。三日逐位、E1 与独立回读已通过，零边界翻转。R4 点估计 **46.329598 小时**，CPU/16 为 **32.954 小时**，完整周期 **13.886918 核**；这些结论来自既有原始 readback 和 projection 收据。第 12 节的 47.374 小时属于更早一轮。

P75 日 2026-03-19，来源 worker 实际 process CPU 共 **3234.942250 秒**：主因子 **2938.073929**、撤单方向 **159.470802**、深度 **137.397519**。主因子的逐股边界墙钟合计 **2938.390027 秒**。以下是已有 perf_counter 边界累计，**不能称为函数实际 CPU**；占比的分母是主因子逐股墙钟，父子项不重复相加。cProfile 秒数不参与排序。

| 边界 | 累计墙钟秒 | 主因子逐股占比 | 计算内容 |
|---|---:|---:|---|
| scorer_total | 893.251 | 30.40% | 评分、链与簇、响应模板及公共上下文 |
| aggregation_total | 454.548 | 15.47% | 整股评分矩阵与因子归约 |
| event_replay_total | 378.923 | 12.90% | prestate 236.979 + lifecycle 141.944 |
| pair_dispatch_total + pair_sink_finish | 373.114 | 12.70% | 候选派发、多签名评分、响应与 BBO 收尾 |
| shared_artifact_unattributed | 146.926 | 5.00% | 共享构造未归属部分 |
| shared_exactness_identity | 119.480 | 4.07% | 输入及派生表精确身份 |
| market_impacts_build | 93.351 | 3.18% | 市场冲击 |
| event_conversion | 58.462 | 1.99% | 规范化事件 |
| event_window_prepare | 24.387 | 0.83% | 窗口输入准备 |

来源 CPU 与逐股墙钟接近，但函数层仍可能含等待；实际 CPU 排序使用下文一次 P75 日的 thread_time 诊断。cProfile 只用于调用位置核对。

## 函数级复用评核与实现边界

| 现有入口与调用链 | 输入 → 输出；已有实现与证据 | 决定 |
|---|---|---|
| `formal_engine._StockDayExecution` → `_score_specifications` / `_aggregate_scoring_matrix` / `_reduce_outputs` | 单股 SharedArtifacts → 评分矩阵及 344 列；已有工作区缓存、整股矩阵与逐位三日证据 | 保留编排，按边界 CPU 定位具体 Python 准备函数；不替换已编译循环来赌收益 |
| `formal_chains.build_order_chains` / `build_aggressive_clusters` | 生命周期、配对边、prestate → 链与簇；P75 已有墙钟 83.784 / 82.133 秒，混合 pandas/NumPy/Numba | 保留链与簇算法，仅对主动成交准备使用已验证的 C++ 摘要 |
| `formal_contexts.build_order_context_matrix` | 订单与 prestate → 上下文矩阵；现有数组投影和缓存 | 复用投影，独立测准备成本 |
| `formal_exactness.frame_exactness_identities` → `_hashable_series` | dtype、空值、对象 token → 固定 v1 SHA；数值哈希已有 Numba，字符串有唯一值编码、常量和数值序列专用路径 | 保留 v1 契约及 Python 参照；只针对实测仍逐元素的路径新增独立 native 模块 |
| `snapshot.replay.szse.ReplayPlan.from_tables` | 三表 → 回放计划与诊断；现码已用 `_PlanRows`，不再按旧剖析假设仍构造全部 namedtuple | 保留既有列式访问；仅在新 CPU 证据支持时移植 |
| `formal_pair_native.PairNativeExecution(production_algorithms=True)` | 与 Python 同批边界的单流配对；第三轮六股逐位一致，300059 单次 CPU 降 21.98% | 直接复用第三轮实现；用真实工作量交叉点决定重股分流，不复用旧固定切分 |
| `benchmark_pair_native_round3.stage_clocks`、`profile_factor_processes` | 已有嵌套排除和进程退出收据 | 复用其边界计时与 fork 收尾思路，新增线程 CPU 诊断；不启用 cProfile |
| `run_factor_computation_z3.command/checkpoint`、`benchmark_factor_speed_gate` | heavy_task、16 核/100G、共享 SQL、取数与签收回读 | 继续复用，不另建调度或数据库入口 |

单项对照使用真实同股同输入、同进程交替顺序和中位数，包含转换成本。已是 Numba 的数值哈希和配对叶循环先保留。共享模块修改后补另一市场最小等价检查。F40/F42 候选与匹配由沪市会话负责。

## 资源与产物

沿用已登记的 Z3 控制根、测速根和预算：S3 既有 20 GiB 有界实验留存，热暂存总上限 8 GiB，控制根 64 MiB。新增边界 CPU 收据预计不超过 16 MiB；单独新建本轮控制子目录，不挤占旧控制根的恢复材料。C++ 构建置于 /tmp；冻结 flags 沿用 E2，并记录编译器、源码及 .so SHA。原始公司数据不传回本机。

15:01 配额读数：个人 ext4 已用 7,418,932 / 10,000,000 KiB，约余 2.46 GiB；/tmp 为 tmpfs，当前全机可用 351,153,713,152 字节，仅作路径容量证据，不扩大账户内存配额。S3 启动准入继续通过现有 checkpoint 和当前摘要核对。诊断输出仅用于本轮决策，完整汇总和持久回读后处理临时副本；已有材料不因换会话到期。

## 最终状态

按用户叫停要求，冻结 v16，不再新增优化。验收版本 **`74c1d3b3`**，已在本地 main 提交、推送 GitHub，并同步到 wangly 干净 main 实际运行。348 项最终测试通过，完整股票因子行与 27 组身份逐位一致，最终三日比较及独立回读通过，边界翻转 **`[]`**。

最终 R4 点估计 **50.110748 小时**，保守上界 **75.662255 小时**，CPU/16 为 **33.373462 小时**。32 小时目标未达到；未签最终 Z3 B/C/D，未启动正式 601 日。各项计时和收据见文末最终验收。

## P75 函数 CPU 测量

`39f5676a` 在 wangly 完成 2026-03-19 全部 2,878 个有证据股票及四来源计算、合并与持久 COMMIT；31 个进程的边界收据已汇总。只在函数入口/出口读取 `thread_time`，没有 cProfile 或逐元素回调。此表按 exclusive CPU 排序，扣除已列子函数，分母为该诊断 guard 实际 CPU **3600.788828 秒**。

诊断 guard 自然墙钟 303.404108 秒，内存峰值 45,206,953,984 字节、swap 0；单日平均 11.868 核只作本次诊断资源说明，不代替 R4 完整日周期。计算完成后的订单材料释放因尚存 worker 的路径引用检查退出，原始 guard 保留 exit 1；阶段 CPU 有效，未签为速度门，释放另从既有 COMMIT 恢复，不重算或再采样该日。

| 函数边界 | exclusive CPU 秒 | 本次 guard CPU 占比 | 实现属性与处理范围 |
|---|---:|---:|---|
| `algobench.formal_engine._produce_pair_candidate_source` | 433.776 | 12.05% | 混合 NumPy/Numba/C++ 可选；按 C3 重股分流 |
| `algobench.formal_engine._StockDayExecution._reduce_outputs` | 310.997 | 8.64% | Python/NumPy；包含未另计的目的因子、最大值审计与银行归约 |
| `algobench.formal_exactness.frame_exactness_identities` | 187.952 | 5.22% | Python 编排、Numba 数值 hash 与 hashlib |
| `algobench.event_prestate.build_event_prestate` | 187.790 | 5.22% | Python 数据准备及已编译盘口内核 |
| `algobench.formal_scorers.score_iceberg_like_replenishment` | 185.851 | 5.16% | 正式 v2 F40 staged 路径；候选和匹配属沪市会话 |
| `algobench.formal_scorers.score_response_template` | 178.124 | 4.95% | Python 模板装配及 NumPy/Numba；属本会话 |
| `algobench.formal_engine._SharedArtifactBuild._build_graph` | 145.975 | 4.05% | 共享构造中未另列子函数的 CPU |
| `algobench.formal_event_replay.build_formal_event_replay` | 143.690 | 3.99% | 主要为生命周期构造及未单列部分 |
| `algobench.formal_exactness._hashable_series` | 115.260 | 3.20% | 对象规范化含唯一值路径及逐元素 fallback |
| `algobench.formal_impacts.build_market_impacts` | 93.217 | 2.59% | NumPy/Numba 与 DataFrame 物化 |
| `algobench.formal_chains.build_aggressive_clusters` | 83.721 | 2.33% | Python/NumPy/Numba 混合 |
| `algobench.formal_chains.build_order_chains` | 67.823 | 1.88% | Python/NumPy/Numba 混合 |
| `snapshot.replay.szse.ReplayPlan.from_tables` | 54.289 | 1.51% | 列式计划及诊断；现码已移除旧 namedtuple 主路径 |
| `algobench.formal_engine._StockDayExecution._assemble_result` | 43.878 | 1.22% | Python 结果、诊断和身份装配 |
| `algobench.formal_engine._StockDayExecution._aggregate_scoring_matrix` | 43.538 | 1.21% | NumPy 评分矩阵准备；约 1.2%，优先级低于归约编排 |
| `algobench.formal_contexts.build_order_context_matrix` | 41.935 | 1.16% | NumPy 与 Python；已扣除 frontloaded 子函数 |
| `algobench.formal_engine._StockDayExecution.run` | 40.920 | 1.14% | Python 评分编排与数组准备 |
| `algobench.formal_scorers.score_active_revision_cycle` | 37.790 | 1.05% | Python 评分编排与数组准备 |
| `algobench.formal_scorers.score_state_adaptive_run` | 36.503 | 1.01% | Python 评分编排与数组准备 |
| `algobench.formal_contexts._frontloaded_vectors` | 33.544 | 0.93% | Python 形状分组及 NumPy 固定深度运算；不足 1% |
| `algobench.formal_scorers.score_queue_priority_component` | 29.923 | 0.83% | Python 评分编排与数组准备 |
| `algobench.formal_engine._SharedArtifactBuild._prepare_events` | 24.849 | 0.69% | Python 评分编排与数组准备 |
| `algobench.formal_scorers.score_long_run_saturation` | 24.730 | 0.69% | Python 评分编排与数组准备 |
| `algobench.formal_scorers.score_marketable_fill` | 21.259 | 0.59% | Python 评分编排与数组准备 |
| `algobench.formal_scorers.score_queue_optimizing_run` | 20.234 | 0.56% | Python 评分编排与数组准备 |

原始函数清单与 guard 保存在 [边界 CPU 收据](2026-10-29-szse-cpp-final-round-evidence/p75-boundary-cpu-r02.json)。函数排名与旧 cProfile 不能互换；例如固定深度分组只有 33.544 秒，不作为首项。后续先在真实单股中细分 `_reduce_outputs` 的数值审计与归约，复用 `formal_raw_consensus_audit.maximum_audit` 的输入、成员顺序、并列位图和证据哈希；其逐成员 NumPy 临时数组可一对一移入单个 C++ 循环。保留 Python 参照，组件没有稳定收益则不接默认路径。F40 的 185.851 秒列为交接信息，其候选与匹配仍由沪市会话处理。

Linux 93 项检查和安装自检已通过；本轮没有改变科学规则，没有新的边界翻转。诊断执行版本已在本地、GitHub 和 wangly 核对为 `39f5676a`。该日不再进行第二次全日采样。

## C++ 最大值审计组件

复用 `maximum_audit` 的完整输入和下游摘要、排序、分位数及 SHA 逻辑，仅将 `_maximum_primitives` 的成员循环一对一移到独立 `native/factor_arrays.cpp`。接收原列指针和步长，直接处理连续、列切片和反向视图；不增加矩阵或分区。原 Python 实现保留。相等时沿用 NumPy maximum 的右值语义，保留有符号零；成员序、runner-up、计数、63 位并列集合及证据顺序逐位核对。

冻结构建沿用 `build_pair_native.build`，增加可选库名和 schema 参数，配对构建的默认值保持原合同。构建位于 `/tmp/wangly-szse-cpp-final-20261029/array-build-r01`；完整编译器、flags、源码及动态库 SHA 见 [BUILD](2026-10-29-szse-cpp-final-round-evidence/array-build-r01-BUILD.json)。不需要 Python 开发头文件，未增加依赖。

同一真实输入、同进程、五遍交替 Python/C++；以下为完整审计组件 CPU 中位数，含原生绑定、dtype 转换及所有审计收尾，不含重复核对用的外部摘要计算。

| 股票 / 订单数 | 成员数 | Python 秒 | C++ 秒 | 降幅 |
|---|---:|---:|---:|---:|
| 000629 / 8847 | 63 | 0.003699838 | 0.002016747 | 45.49% |
| 000629 / 8847 | 5 | 0.000955449 | 0.000859390 | 10.05% |
| 000629 / 8847 | 14 | 0.001499113 | 0.001111197 | 25.88% |
| 000629 / 8847 | 15 | 0.001615661 | 0.001132967 | 29.88% |
| 000629 / 8847 | 29 | 0.002165125 | 0.001392185 | 35.70% |
| 300164 / 81469 | 63 | 0.041426650 | 0.033454051 | 19.25% |
| 300164 / 81469 | 5 | 0.011643348 | 0.010528711 | 9.57% |
| 300164 / 81469 | 14 | 0.018552839 | 0.013378999 | 27.89% |
| 300164 / 81469 | 15 | 0.020119522 | 0.013448588 | 33.16% |
| 300164 / 81469 | 29 | 0.026478890 | 0.018220163 | 31.19% |

两股全部审计摘要及证据 dtype/顺序/字节一致；边界翻转为零。五成员的小组收益较小，普通股个别重复有波动，逐遍原值完整保留；完整五组累计仍有明确收益。Linux 原生及另一市场最小回归共 **83 项通过**；本机接线相关 **146 项通过、28 项原生构建检查跳过**，原生检查已在 Linux 实际完成。组件来源：[000629](2026-10-29-szse-cpp-final-round-evidence/array-stock-000629-r01.json)、[300164](2026-10-29-szse-cpp-final-round-evidence/array-stock-300164-r01.json)。不把该组件降幅乘到全期外推，也不为本项单跑三日。

最大值审计在 v8 接线，最终配置为 v16，启用独立数组内核；最终配对按 C3 已测工作量分流。设置随 FormalPanelConsumer 序列化到 worker，在单股入口恢复；本机、Windows 及未启用配置继续使用 Python。构建 manifest、源码及 .so SHA 纳入业务身份。该接线和后续累计三日均已验收，最终配置为 v16。

P75 订单材料释放已通过独立 guard 从已有四来源及 COMMIT 恢复，零查询、零评分，不重跑全日；恢复收据明确 complete_business_timing=false，不补造速度样本。本轮五项修复/构建/组件 guard 均成功，成本见各 guard 原始记录。本组件执行 SHA 为 `d6426909`，已在本地、GitHub、wangly 核对。该组件验证通过，全期速度以累计三日为准。

接线 SHA `ab399c60` 已在本地提交、GitHub 及 wangly 核对。Linux 接线相关 **174 项通过**。000629 / 2026-03-19 在同一批三表输入上运行 Python 与原生两个完整 FormalPanelConsumer：序列化入口记录分别 enabled=false / true；完整因子行的独立字节身份相同，科学候选计数及配对结果比较通过，边界翻转为零。[完整单股接线证据](2026-10-29-szse-cpp-final-round-evidence/array-full-stock-000629-r01.json)。本次是结果与入口验收，不作为额外整轮测速。

函数 CPU 清单已完成，后续不再采样全日。最大值审计、其他组件及 C3 分流均有独立验收；全期外推只使用完整三日，不使用局部降幅推算。准备成本接近一小时后，后续沿用已通过的线程/进程与输入契约，仅补新路径最小检查，不追加线程矩阵、极端日或第二次全日诊断。

## C3 重股工作量分流

复用第三轮生产算法和 `candidate_pair_workload` 的时间窗口上界，直接使用配对已准备的订单与撤单轴。每股只决定一次后端，随后配对、BBO 和响应沿用该选择；普通股继续走 Python。执行为单线程、单流，保留生产批次和标签复用，使用原共享计算账本。原生 fused 股内切分不参与该路径。

同一真实输入、不插桩、Python/C++ 各三遍；组件 CPU 包含调用与转换。000725、000630 使用完整股票；300059 使用原有第三轮样本的 11,140 条撤单前缀，保留完整订单及子事件轴，明确不代表完整股票耗时。

| 样本 | 时间窗口工作量上界 | Python CPU 中位数秒 | C++ CPU 中位数秒 | 判断 |
|---|---:|---:|---:|---|
| 000725 / 2026-06-15 | 48,602,321 | 5.584511 | 5.503883 | 差值小于重复波动，保留 Python |
| 000630 / 2026-06-15 | 64,220,209 | 11.404051 | 11.452776 | 无稳定收益，保留 Python |
| 300059 / 2024-10-10 前缀 | 127,999,345 | 136.445838 | 119.092716 | 降 12.72%，超过两侧极差 |

三组各六次运行的完整配对 bit identity 均只有一个值，所有科学计数、归约表、BBO 和响应比较通过，边界翻转为零。原始三组结果与 guard 见 [000725](2026-10-29-szse-cpp-final-round-evidence/pair-crossover-000725-r01.json)、[000630](2026-10-29-szse-cpp-final-round-evidence/pair-crossover-000630-r01.json)、[300059 前缀](2026-10-29-szse-cpp-final-round-evidence/pair-prefix-128m-r01.json)。组件执行 SHA 分别为 `a6d4ad4f` 和 `1638f40d`，本机、GitHub 与 wangly 均已核对。

分流下界取 **127,999,345**，即首个实测且收益超过重复波动的工作量；交叉区间位于 64,220,209 与 127,999,345 之间，不声称得到数学上的精确拐点。v9 执行配置记录该阈值及原生构建身份。既有三日的最高单股工作量低于此下界，因此不把重股收益计入三日外推。

本机分流和资源规则最小检查 20 项通过。旧引擎合成 fixture 的 9/11 行差异与 exclusive-cutoff 异常，在从 HEAD 原文载入、未加入本轮引擎改动时分别复现；保留失败记录，不以调整时间门槛修测试。正式共享入口及另一市场最小检查继续使用当前可用的可见域 fixture。

接入 SHA `b62e45ce` 已在本地、GitHub、wangly 核对。Linux **178 项通过**；000629 同一三表输入分别运行完整 Python 和强制命中原生分流的入口，27 组比较通过，完整因子行逐位一致，边界翻转为零。[完整入口验收](2026-10-29-szse-cpp-final-round-evidence/pair-route-full-stock-000629-r02.json)。首次测试 guard 因临时启动脚本的路径编码退出，未取数或计算；其 exit 4 原始收据保留，修正编码后测试和单股 guard 均成功，不将失败状态改写为通过。

## 后续组件复用决定

`algorithm_purpose_factors._cancel_price_association` 属于本轮实测 `_reduce_outputs` 的归约阶段。当前函数先复用 pandas 事件去重及报价端点，再以 Python 字典查找 `(order_id, first_cancel_seq)`，逐订单执行同一 250 ms 端点、有限值和 tanh 运算。复用其表准备、窗口与返回契约，保留 Python 数组参照，仅将键查找与端点数值循环一对一移入独立 C++ 函数；不修改 09:35 截止、覆盖判定、截断规则或 tick 尺度。组件在同一真实股票上交替比较后再决定是否接入。

`formal_exactness.frame_exactness_identities` 已复用 Numba 数值哈希、数值序列 token 和字符串唯一值编码。本次只新增对象规范化的 C++ 路径，覆盖整数、浮点、字符串、布尔、列表、元组、字符串键字典、NumPy 数值及 Timestamp；保留相同 v1 JSON token、float.hex、SipHash 键和后续数值混合。数值序列和字符串快路径继续优先；其他类型、过深或过大对象逐格回退 `_canonical_cell`，不改变 dtype、null mask、行序和投影。

原生模块使用不透明的 CPython Stable ABI 函数，未读取对象内存布局；GIL 和借用引用按 [Python 对象接口](https://docs.python.org/3.14/c-api/object.html)、[字典接口](https://docs.python.org/3.14/c-api/dict.html) 与 [PyDLL 文档](https://docs.python.org/3.14/library/ctypes.html)核对。声明与源码均纳入冻结构建身份，不增加 Python 开发头文件依赖。本机相关检查 130 项通过、44 项原生构建检查跳过，Linux 构建、整表及完整股票验收结果见下文。

## 撤单价格关联组件验收

执行 SHA `a0058cf9` 在本机、GitHub、wangly 均已核对，冻结数组构建为 [array-build-r02](2026-10-29-szse-cpp-final-round-evidence/array-build-r02-BUILD.json)。Linux 原生数值、既有目的因子和另一市场最小检查 **97 项通过**。

| 样本 | 生命周期行 / 事件行 | Python 中位数秒 | C++ 中位数秒 | 决定 |
|---|---:|---:|---:|---|
| 000629 | 8,847 / 20,593 | 0.009448223 | 0.008622132 | 中位收益小于 Python 极差，保留 Python |
| 300164 | 81,469 / 205,875 | 0.091283785 | 0.075700682 | 降 17.07%，超过两侧极差，启用 |

两股各五遍交替对照均覆盖完整表准备、键转换、端点及数值收尾。全部值、覆盖与截断数组字节一致，边界翻转为零。[000629](2026-10-29-szse-cpp-final-round-evidence/cancel-price-stock-000629-r01.json)、[300164](2026-10-29-szse-cpp-final-round-evidence/cancel-price-stock-300164-r01.json)。v10 先对生命周期不少于 81,469 行的规模启用该内核，小股沿用 Python；保留最大值审计和 C3 配对分流。完整股票与累计三日均已验收，最终结果见文末。

## 精确对象身份组件验收

执行 SHA `694cb23b` 已在本地、GitHub 和 wangly 核对。两股均在同一进程、同一生命周期及事件表上交替五遍；两侧各预热一次，预热和诊断类型计数不计入组件计时，调用与转换计入。每次比较完整 v1 身份，含 dtype、null mask 和顺序。冻结 [对象构建 r02](2026-10-29-szse-cpp-final-round-evidence/object-build-r02-BUILD.json) 的源码、编译器及 .so SHA 纳入业务身份。

| 样本 / 表 | Python CPU 中位数秒 | C++ CPU 中位数秒 | 变化 |
|---|---:|---:|---|
| 000629 生命周期 | 0.074359747 | 0.024377914 | −67.22% |
| 300164 生命周期 | 0.762138042 | 0.251525209 | −67.00% |
| 000629 事件表 | 0.035547397 | 0.035718095 | 波动内 |
| 300164 事件表 | 0.336284469 | 0.332110825 | 波动内 |

生命周期收益超过两侧极差；事件表没有进入对象 C++ 内核，其数值序列和字符串快路径继续复用。实际命中的 `trade_events`、`cancel_events` 全部由原生编码，无 fallback；两股所有整表 v1 身份相同。边界翻转为零。[000629](2026-10-29-szse-cpp-final-round-evidence/exact-object-r02-stock-000629-r01.json)、[300164](2026-10-29-szse-cpp-final-round-evidence/exact-object-r02-stock-300164-r01.json)。最新原生对象及另一市场最小检查 **18 项通过**，覆盖任意浮点位型、Unicode、超范围整数回退、Timestamp、NumPy 数值、投影和引用平衡；此前通用构建回归 215 项通过。

v11 将该路径与已保留的数组内核及重股配对分流合并。组合完整股票及累计三日结果见下文；全期数值没有使用组件百分比代替实测，未启动正式 601 日。

回放阶段后续复用决定：`formal_lifecycle_accel.clean_lifecycle` 已由 Numba `_replay` 生成精确数量、索引和分类。保留该数值内核、清洁账本准入及所有列合同；C++ 仅替换其成交/撤单子事件列表、字典的 Python 物化循环。C++ 接收相同数组和已规范化 vendor 值，按原事件与角色顺序创建相同 Python 对象；原 Python 循环保留为参照。组件实际没有命中或收益不稳定时，不启用该候选。

## 累计三日：v11 / cpp-speed-batch-r02

执行版本 `99e85791`，2024-03-20、2026-03-19、2026-06-15，两日在途，四来源正式取数、签收、持久回读和明细对照。最大值审计、达到实测规模的撤单价格关联、复杂对象哈希和 C3 重股分流均按 v11 配置提供；本组三日单股配对工作量未达到重股下界，配对实际仍使用 Python。首个运行因临时入口缺少 forkserver 主入口保护而退出，耗时 8.029 秒、CPU 11.199 秒，未进入股票计算；原 exit 1 收据保留。修正入口后以新编号运行，未删除或覆盖原编号。

300164 在同一三表输入上的组合完整股票验收，27 组比较通过、完整因子行字节一致，[组合单股收据](2026-10-29-szse-cpp-final-round-evidence/combined-full-stock-300164-r01.json)。三日各自的完整面板、原始共识、响应赢家、F40 匹配、F63 尺度及科学审计全部逐位相同；E1 三日通过，边界翻转清单为空。[完整回读](2026-10-29-szse-cpp-final-round-evidence/cpp-speed-batch-r02-readback.json)。

| 指标 | 此前最好点 | v11 本轮 |
|---|---:|---:|
| 活动业务墙钟秒 | 1030.998 | 1050.883 |
| 业务测量区间 CPU 秒 | 10540.794 | 10985.862 |
| 完整日周期秒 | 380.810 | 409.051 |
| 完整日周期有效核 | 13.886918 | 14.004808 |
| R4 全期点估计小时 | 46.329598 | **48.119170** |
| R4 保守上界小时 | 79.665738 | 78.916045 |
| CPU/16 诊断小时 | 32.954151 | 34.553169 |

本轮未通过 32 小时门。整轮 CPU 上升 4.22%，墙钟上升 1.93%；未改动的 cancel_directions 与 depth24 在三日中也分别上升约 3%–7%，不足以把整体变化归给某个移植项。生产原有逐股分段累计中，shared_exactness_identity 三日分别从 78.36 / 119.48 / 146.92 秒降至 75.13 / 116.57 / 140.44 秒；其他多个阶段同时上升。该分段是 perf_counter 累计，用于定位，不改称函数 CPU。单项仍按同输入组件对照取舍，不为本轮较高的整轮值逐项重跑三日。

本轮三表输入共 67,952,062 行，按 1050.883 秒业务测量区间为约 64,662 行/秒。完整 guard 业务命令边界为 1055.303 秒，监控 CPU 为 10989.890 秒；峰值内存 64,849,846,272 字节、swap 0、CPU throttled 9.201 秒。区间计数与完整 guard 各保留原口径。

R4 分解：普通日流水线 39.134853 小时，极端历史日 3.748355、普通历史尾部 4.632158、首次库存 0.351416、周期核对 0.083128、全局库存上界 0.166247 小时，启动收尾 10.847 秒。SQL 双槽下限 4.228980 小时、串行回调与释放 3.424796 小时均为嵌套项。当前 CPU/16 诊断值仍高于目标，该值仅作 CPU 诊断；该值含样本明细和 QA 策略转移，不是纯摘要正式计算的物理下限。[R4 投影](2026-10-29-szse-cpp-final-round-evidence/cpp-speed-batch-r02-r4-projection.json)。投影仅增加独立指定既有参考证据目录的参数，R4 公式、分层、历史长尾、冷取数和 QA 口径均未改变；既有投影回归通过。

本轮本地提交、GitHub 推送、wangly 同步及运行均已核对到执行 SHA；读取和后续报告不改变运行记录。Z3 最终 B/C/D 重签尚未进行，没有启动正式 601 日。子事件物化的最终验收见下文。

## 生命周期子事件物化组件验收

冻结 [children-build-r01](2026-10-29-szse-cpp-final-round-evidence/children-build-r01-BUILD.json) 在原 NumPy 数值账本上构建相同 Python 子事件：逐事件、先 bid 后 ask，保留全部键的插入顺序、Python int/bool/Timestamp 类型、vendor 分类及引用生命周期。数值 `_replay`、账本准入和下游身份编码继续使用公共实现。Linux **95 项通过**，含清洁账本、生命周期身份、子事件类型/顺序/引用平衡及另一市场最小检查。

| 样本 | 订单 / 成交行 / 撤单行 | 每轮调用数 | Python 每次 CPU 中位数秒 | C++ 每次 CPU 中位数秒 |
|---|---:|---:|---:|---:|
| 000629 | 8,847 / 5,576 / 1,460 | 5 | 0.020707731 | 0.004222392 |
| 300164 | 81,469 / 55,959 / 21,970 | 1 | 0.230529707 | 0.087259231 |

两股均交替五轮、两侧各预热一次。000629 按每轮五次独立计时的平均成本记录，全部逐次身份保留；300164 为单次完整组件。两组中位差均超过两侧轮间极差，降幅分别为 79.61% 和 62.15%。所有子事件值、字段类型、事件与键顺序相同，边界翻转为零。[000629](2026-10-29-szse-cpp-final-round-evidence/lifecycle-children-stock-000629-r02.json)、[300164](2026-10-29-szse-cpp-final-round-evidence/lifecycle-children-stock-300164-r01.json)。执行版本分别为 `926515c0`、`27388300`，本地、GitHub、wangly 状态均已核对。

000629 首次单调用对照的 JSON 被补测复用的输出路径覆盖；旧运行只保留 [真实 guard](2026-10-29-szse-cpp-final-round-evidence/cpp-lifecycle-children-stock-000629-r01-guard.json) 和 [日志汇总](2026-10-29-szse-cpp-final-round-evidence/lifecycle-children-stock-000629-r01-summary.json)，逐次原值不可恢复，不作为采用依据。补测完整 JSON 已另存并记录 SHA；四个组件入口均拒绝覆盖已有输出。历史记录不补造或改写。

v12 为清洁账本启用该内核，未命中原账本准入的股票继续用原入口。执行 SHA `7ea47340` 的 300164 组合完整股票验收已通过：原生序列化入口包含子事件 manifest，27 组比较通过、完整因子行逐位一致，边界翻转为零。[完整股票收据](2026-10-29-szse-cpp-final-round-evidence/children-full-stock-300164-r01.json)。该 SHA 已核对本地提交、GitHub、wangly 同步和实际运行；本项与其他组件合并进行累计三日验证。

方向归约的复用决定：`formal_aggregation.reduce_count_directional_matrix` 接收既有贡献矩阵和 AggregationContext，固定以全订单数为分母。保留公共类型、形状、有限值、边界、未知方向及结果合同；候选 C++ 将多列矩阵的校验与买卖两侧按行求和合成同一遍扫描，输出仍交由原 Python 投影组装。单列及显式 `preserve_column_sum_order=True` 继续调用 NumPy 参照，不改变其 pairwise 求和次序。布局和真实股票的字节一致性与组件收益见下文。

## 多列方向归约组件验收

执行 SHA `6aef3425` 已核对本地提交、GitHub、wangly 同步和实际运行。冻结 [directional-build-r01](2026-10-29-szse-cpp-final-round-evidence/directional-build-r01-BUILD.json) 沿用统一编译参数。Linux **93 项通过**，覆盖 C/F 连续、切片、反向视图、空行、单列回退、原始有限值/边界/未知方向错误合同及另一市场最小检查。

| 样本 / 布局 | 行 × 列 | Python 中位数秒 | C++ 中位数秒 | 决定 |
|---|---:|---:|---:|---|
| 000629 / C 连续 | 8,847 × 98 | 0.000720632 | 0.001103358 | 保留 Python |
| 300164 / C 连续 | 81,469 × 98 | 0.013305539 | 0.009982376 | 降 24.98%，启用 |
| 000629 / F 连续，投影一 | 8,847 × 7 | 0.000262557 | 0.000143389 | 降 45.39%，启用 |
| 000629 / F 连续，投影二 | 8,847 × 7 | 0.000243797 | 0.000135089 | 降 44.59%，启用 |
| 300164 / F 连续，投影一 | 81,469 × 7 | 0.002345863 | 0.000902030 | 降 61.55%，启用 |
| 300164 / F 连续，投影二 | 81,469 × 7 | 0.002574901 | 0.000955089 | 降 62.91%，启用 |

同输入交替五轮、各预热一次；所有返回向量与分母逐位一致，边界翻转为零。有收益的各组中位差均超过两侧极差。[000629](2026-10-29-szse-cpp-final-round-evidence/directional-stock-000629-r01.json)、[300164](2026-10-29-szse-cpp-final-round-evidence/directional-stock-300164-r01.json)。

v13 仅在已测布局和收益规模启用：C 连续矩阵至少 7,983,962 个单元格；F 连续矩阵为 7 列且至少 8,847 行。未达到该条件、其他布局、单列及显式列求和次序继续走 NumPy。此为执行后端选择，分母、方向、边界和打分均未改变。组合完整股票验收已通过，证据见下文，纳入累计三日验证。


### 字符串精确身份组件结论

执行 `f11f5a25` 的两股字符串对照及 `57e3ab06` 的 000629 补测，只见低唯一值列，完整规范化加哈希没有超过重复波动的收益。保留现有分类字典路径，字符串候选未启用，相关候选生产代码已恢复。原始 [000629](2026-10-29-szse-cpp-final-round-evidence/string-stock-000629-r01.json)、[300164](2026-10-29-szse-cpp-final-round-evidence/string-stock-300164-r01.json) 和 [补测](2026-10-29-szse-cpp-final-round-evidence/string-stock-000629-r02.json) 留存。该轮 Linux 209 项通过，其中含方向归约形状分流的实际原生测试和另一市场最小检查。

方向归约接入版本 `c8b3cffe` 的 300164 完整股票对照：最终因子行逐位一致，27 项身份组一致，边界翻转 0。[完整收据](2026-10-29-szse-cpp-final-round-evidence/directional-full-stock-300164-r01.json)。

### 成交子事件准备的函数级复用

`formal_scorers._native_execution_event_arrays` 通过三次 Python 取字段、类型集合、边界检查和 Timestamp 迭代生成数组；`formal_chains.build_aggressive_clusters` 对每单的同一子事件做主动方筛选、排序及数量求和。这些准备循环尚未编译。保留原数值评分、聚类、统计与物化能力，抽出原主动成交摘要作参照；独立 C++ `trade_payload.cpp` 只读取规范 int/bool/Timestamp 字段，输出同样数组及稳定首尾事件位置。整数超界、非规范类型或时区输入回退。主动成交数量及总和限制在可精确表示的整数范围，避免改变 Python 浮点求和。实际组件结果与最终执行范围见下文。


## 成交数组与主动成交摘要组件验收

执行版本 `57e3ab06`，冻结 [trade-payload-build-r01](2026-10-29-szse-cpp-final-round-evidence/trade-payload-build-r01-BUILD.json)。两股同一进程内各预热一次、交替五轮；下表两个数组调用分别来自同股的实际调用点。

| 股票 / 组件 | 输入数 | Python CPU 中位数秒 | C++ CPU 中位数秒 |
|---|---:|---:|---:|
| 000629 / 数组一 | 9,857 | 0.001916108 | 0.000907869 |
| 000629 / 数组二 | 9,857 | 0.001926249 | 0.000907520 |
| 000629 / 主动摘要 | 5,000 | 0.008397375 | 0.001211257 |
| 300164 / 数组一 | 100,659 | 0.057390130 | 0.028898203 |
| 300164 / 数组二 | 100,659 | 0.053371015 | 0.029761232 |
| 300164 / 主动摘要 | 51,983 | 0.121488743 | 0.030859640 |

每项中位差均超过两侧轮间极差；数组降 44.24%–52.89%，摘要降 74.60%–85.58%。全部数组字节、主动事件原位置、首尾事件及顺序一致，边界翻转 0。[000629](2026-10-29-szse-cpp-final-round-evidence/trade-payload-stock-000629-r01.json)、[300164](2026-10-29-szse-cpp-final-round-evidence/trade-payload-stock-300164-r01.json)。Linux 28 项通过，含 int64、Timestamp 纳秒、稳定同键顺序、数量整数精度、回退及引用平衡，以及另一市场最小检查。

v14 仅在至少 9,857 个执行事件、至少 5,000 行主动摘要输入时启用；其余保留 Python。此为已测收益规模，未改任何打分、科学门槛和选择规则。本地提交、GitHub 推送、wangly 同步及组件实际运行均已核对。已与生命周期子事件、方向归约合并进行第二次测速三日。


### 市场冲击触发订单身份的函数级复用

CPU 清单中 `build_market_impacts` 占全日 2.59%。其按既有事件边界逐组执行 `tuple(dict.fromkeys(int(value)...))`，尚为 Python 循环；数据排序、事件边界、数值强度和所有下游公式已向量化，继续复用。抽出 `_grouped_trigger_order_ids_python` 保留原参照，候选 `event_identity.cpp` 只按相同边界、首次出现顺序构造同样的 Python int tuple，不改分组或消息身份。组件对照包括数组准备与 tuple 分配，验收后的执行范围见下文。


事件身份候选本机 8 项通过，另 2 项原生测试已在 Linux 补验；另 2 项恢复投影测试因本机无 Numba 无法导入，不计通过。第二次测速执行期间仅修改本地候选，wangly 继续使用冻结的 `e2f251c1`，未同步候选代码。


### 数值序列哈希的组件复用检查

既有 `_plain_numeric_sequence_column_hashes` 在 Python 检查和铺平短列表，再调用按唯一数值行去重的 Numba 哈希；`NativeExactObjectLibrary.hashes` 已可直接编码同样的 Python 数值序列。先在真实调用上比较完整准备与哈希，复用已冻结的 object-build-r02，不新增编码内核。另一次独立边界计时区分原函数总 CPU 与 `_sequence_hashes` 编译循环 CPU，用来判断是否满足“准备占大头”的前提；该诊断不进入交替测速，也不替代完整组件结果。此项仅新增对照入口，生产路径保持原样。


## 第二次累计三日测速

执行 SHA **`e2f251c1`**、资源 v14、两日在途，三日仍为 2024-03-20、2026-03-19、2026-06-15，读取 **67,952,062 行**。相对 v11 累计生命周期子事件物化、按规模/布局选择的方向归约、成交数组及主动成交摘要；字符串候选已恢复。启动前同输入 300164 的组合完整因子行及 27 组身份逐位一致。测速三日面板、订单最大值、响应赢家、F40 匹配、F63 及科学审计比较全部逐位通过；三日 E1 检查通过，边界翻转清单 **`[]`**。独立持久回读通过。[完整回读](2026-10-29-szse-cpp-final-round-evidence/cpp-speed-batch-r03-readback.json)、[组合股票](2026-10-29-szse-cpp-final-round-evidence/trade-combined-full-stock-300164-r01.json)。

| 项目 | 结果 |
|---|---:|
| 业务测量活动墙钟 / CPU | 1,029.882552 / 10,602.978406 秒 |
| 完整 guard 命令活动墙钟 / CPU | 1,034.077507 / 10,606.698889 秒 |
| 三日业务吞吐 | 65,980.40 原始行/秒 |
| 完整日周期墙钟 / CPU | 364.458670 / 5,019.307812 秒 |
| 完整日周期有效核 | 13.771953 |
| 峰值 / swap / CPU throttled | 62,301,192,192 字节 / 0 / 3.052271 秒 |
| R4 全期外推 / 保守上界 | **48.321291 / 87.024627 小时** |
| CPU/16 模型下限 | 33.280608 小时 |

相对上一轮 v11，CPU 降 **3.485%**，活动墙钟降 **1.998%**；完整日周期有效核从 14.004808 降至 13.771953。未修改的撤单和深度消费者 CPU 也有下降，不能将总下降全部归因于新移植。普通日流水线外推从 39.134853 降至 38.318103 小时；库存首轮盘点因 P75 实测 9.764088 秒的最大值，外推从 0.351416 增至 1.630060 小时。P75 释放为 35.740363 秒、比较为 104.171789 秒；不删除这些实际等待，也不以热缓存替换。[R4 外推](2026-10-29-szse-cpp-final-round-evidence/cpp-speed-batch-r03-r4-projection.json)。

R4 其余项：极端历史日 3.748355、普通历史尾部 4.532683、周期核对 0.083743、全局库存上界 0.004700 小时，启动收尾 13.131368 秒；SQL 双槽 4.207736、串行回调及释放 5.244620 小时为嵌套项。保守上界中的签收间隔服务上界为 77.021439 小时。旧线最好完整点仍为 46.329598 小时；本轮未达到 32 小时，未重签最终 Z3 B/C/D，未启动正式 601 日。

现有审计计时的回读显示，P75 聚合内部的响应赢家审计墙钟累计 71.249875 秒、F63 16.416069 秒、历史窗口比较 10.581770 秒，其余审计较小。这些是已有 `perf_counter` 累计值，并非新增 CPU 分布；后续以真实组件对照判断其移植价值。CPU 排序仍依据开工的边界 CPU 清单，不使用 cProfile 秒数。

四项状态：本地 `e2f251c1` 已提交；GitHub 已含该 SHA；wangly 干净 main 已同步并实际运行该 SHA；独立回读成功。投影程序沿用 R4 公式，文件和计算版本 SHA 已记录，投影版本为 `b7ebd4c7`。事件身份及数值序列的后续验收见下文。


### 审计短数组摘要的组件结论

保留现有 `value_summary`。执行 `f79fcaa2` 的短数组 C++ 对照在两股完整响应因子/方向摘要中均无收益：000629 Python / C++ 为 0.005682886 / 0.005948142 CPU 秒；300164 为 0.034990773 / 0.035254511 秒。当前 NumPy 参照的短数组调用约 8–10 微秒，收益不足以覆盖调用边界，大数组排序则明显更慢。候选未启用，生产入口保持原实现。[000629](2026-10-29-szse-cpp-final-round-evidence/audit-summary-stock-000629-r01.json)、[300164](2026-10-29-szse-cpp-final-round-evidence/audit-summary-stock-300164-r01.json)。Linux 102 项通过，含完整分位数、求和字节检查、负零/极值回退、精确身份分流和另一市场最小检查。构建和执行记录按原版本留存。

## 事件触发元组与数值序列哈希组件验收

执行版本 `c3254cd0`，Linux 26 项通过，含事件身份元组、市场冲击/恢复契约和另一市场最小检查。冻结 [event-identity-build-r01](2026-10-29-szse-cpp-final-round-evidence/event-identity-build-r01-BUILD.json) 保持精确 Python int、tuple、首次出现顺序和引用所有权。

| 组件 / 股票 | 输入行 / 分组数 | Python CPU 中位数秒 | C++ CPU 中位数秒 | 决定 |
|---|---:|---:|---:|---|
| 触发元组 / 000629 | 20,593 / 15,433 | 0.013846862 | 0.000550864 | Python 极差 0.032322013 秒，先不启用此规模 |
| 触发元组 / 300164 | 205,875 / 154,302 | 0.174724369 | 0.017423682 | 中位差超过两侧极差，降 90.03% |
| 数值序列哈希 / 000629 | 30,864 | 0.005373709 | 0.001694011 | 中位差超过两侧极差，降 68.48% |
| 数值序列哈希 / 300164 | 32,768 | 0.005759065 | 0.001793999 | 中位差超过两侧极差，降 68.85% |

均同输入交替五轮、各预热一次，输出身份逐位一致，边界翻转 0。数值序列样本为实际 `trigger_order_ids`，参照完整组件包含 Python 准备和既有 Numba 编码；独立边界诊断中编译循环仅占 13.31% / 14.02%，准备占 86.69% / 85.98%，满足优先处理准备开销的条件。[元组 000629](2026-10-29-szse-cpp-final-round-evidence/event-identity-stock-000629-r01.json)、[元组 300164](2026-10-29-szse-cpp-final-round-evidence/event-identity-stock-300164-r01.json)、[序列 000629](2026-10-29-szse-cpp-final-round-evidence/sequence-exactness-stock-000629-r01.json)、[序列 300164](2026-10-29-szse-cpp-final-round-evidence/sequence-exactness-stock-300164-r01.json)。

v15 先按已确认规模启用：事件身份至少 154,302 组；数值序列至少 30,864 行，且首个单元格为以 Python int/float 开头的非空 list/tuple。既有 int64 ndarray 专用路径优先，字符串和其他对象保持原入口；C++ 泛型编码仍按原规则回退不支持的对象。000629 元组的每轮多次调用补测见下文；首次单调用中位差未单独作为采用依据。已核对本地、GitHub、wangly 和实际组件执行版本；接入后的组合完整股票已验收。


## 中小规模分流补验

执行 `f79fcaa2`：000629 事件元组改为每轮五次独立调用，交替五轮、逐次计时与验身份。Python / C++ 每次 CPU 中位数 **0.021253353 / 0.000542770 秒**，Python 轮间极差 0.007813847 秒、C++ 0.000022024 秒，中位差超过两侧极差，全部 50 次输出身份一致。[完整补测](2026-10-29-szse-cpp-final-round-evidence/event-identity-stock-000629-r02.json)。

300076 数值序列使用实际 7,148 行 trigger_order_ids，完整 Python / C++ CPU 中位数 **0.001301905 / 0.000411386 秒**，两侧极差分别 0.000058849 / 0.000023259 秒。独立诊断原编译循环占 13.04%，其余准备占 86.96%。所有哈希字节一致、边界翻转 0。[中位样本](2026-10-29-szse-cpp-final-round-evidence/sequence-exactness-stock-300076-r01.json)。

v16 据此将事件元组分流扩大到至少 15,433 组、数值序列扩大到至少 7,148 行；更小输入继续使用参照。这里只调整有相同输出的执行后端范围，不改科学规则。本地、GitHub、wangly 与实际补测版本均已核对；接入版本的组合完整股票及最终三日检查均已完成。


前态复用核对：`event_prestate_accel` 已从 CanonicalEventBlock 复用数值数组，回放循环为 Numba；`_materialize` 继续复用数值列、字典字符串哈希与 Top-N 序列哈希，不能直接按旧 cProfile 秒数改写。新增仅单股的默认关闭边界计时入口，在同一 P75 日样本上区分输入准备、episode 准备、编译回放、表物化和元数据投影的线程 CPU；仅作单股定位，未新增全日剖析或前态数值内核移植。


接入版本 `ebea4ea8` 的 300164 组合完整股票检查通过：因子行逐位一致，27 组身份比较通过、边界翻转 0。Linux 21 项通过，包含沪市独立对象作用域、数值序列路由和可见输入最小检查。首个单股边界记录中，前态总 CPU 0.876757 秒，表物化 0.417377、episode 准备 0.176043、输入准备 0.108201、编译回放 0.106653 秒；该记录未显式预热，可能含首次缓存准备，仅用于定位。预热后的单股补测见下文；原数值回放和表物化实现保持原样。


单股前态在一次相同输入预热后的总线程 CPU 为 0.750638 秒：输入准备 0.108799、episode 准备 0.168775、编译回放 0.102051、表物化 0.305183、元数据投影 0.054159 秒。表物化的子项为数值序列哈希 0.067441、Top-N 列表 0.071467、字符串哈希约 0.003871 秒，其余独占 0.162404 秒；父子项不重复相加。该诊断只定位单股开销，原前态数值内核及表物化未改写。[预热后收据](2026-10-29-szse-cpp-final-round-evidence/prestate-components-stock-300164-r02.json)。


## 最终冻结版本验收

用户要求停止新增优化后，只验证现有 v16。执行 SHA **`74c1d3b3`**；资源文件为 `szse_model328_resources_speed_v16.json`，最终保留的执行范围为：配对工作量至少 127,999,345；撤单价格关联至少 81,469 行；方向归约 C 连续至少 7,983,962 单元格，F 连续 7 列且至少 8,847 行；执行事件数组至少 9,857 行；主动摘要至少 5,000 行；事件元组至少 15,433 组；数值序列至少 7,148 行。最大值审计、复杂对象哈希和清洁账本子事件物化沿用已验入口。独立字符串列与短数组摘要候选未启用。

- **测试**：Linux 348 项通过，包含全部已接入独立原生模块、精确身份、生命周期、归约、目的因子、C3 分流、资源入口及沪市最小等价检查。各 manifest、源码、编译器、flags 和动态库 SHA 由冻结构建核对。[测试日志](2026-10-29-szse-cpp-final-round-evidence/cpp-final-unit-r01.log.txt)、[guard](2026-10-29-szse-cpp-final-round-evidence/cpp-final-unit-r01-guard.json)。
- **完整股票**：同一输入的 300164 Python / 原生组合，完整因子行及 27 组身份逐位一致，边界翻转 0。[完整股票](2026-10-29-szse-cpp-final-round-evidence/final-combined-full-stock-300164-r01.json)。
- **三日**：2024-03-20、2026-03-19、2026-06-15，读取 67,952,062 行。面板、共识订单、响应赢家、F40 匹配、F63 和科学审计逐位比较均通过，三日 E1 通过，边界翻转清单 **`[]`**；独立持久回读通过。[最终回读](2026-10-29-szse-cpp-final-round-evidence/cpp-speed-final-r01-readback.json)。

| 最终指标 | 数值 |
|---|---:|
| 业务测量活动墙钟 / CPU 秒 | 1057.690257 / 10589.610559 |
| 完整 guard 活动墙钟 / CPU 秒 | 1062.028188 / 10593.432380 |
| 业务吞吐，原始行/秒 | 64245.71 |
| 完整日周期墙钟 / CPU 秒 | 454.581328 / 5767.547619 |
| 完整日周期有效核 | 12.687603 |
| 峰值字节 / swap 字节 | 63648772096 / 0 |
| CPU throttled 秒 | 7.972258 |
| R4 点估计 / 保守上界小时 | **50.110748 / 75.662255** |
| CPU/16 模型下限小时 | 33.373462 |

R4 分解：普通日流水线 41.710067，极端历史日 3.748355，普通历史尾部 4.076468，首次库存 0.309275，周期核对 0.090601，全局库存上界 0.172408 小时，启动收尾 12.862565 秒；SQL 双槽 4.248559、串行回调及释放 5.605715 小时是嵌套项。沿用原 R4 分层、冷取数、完整日周期、历史长尾和 QA 口径，没有因叫停放宽目标。[最终外推](2026-10-29-szse-cpp-final-round-evidence/cpp-speed-final-r01-r4-projection.json)。

32 小时目标未达到，最终 Z3 B/C/D 未签，正式 601 日未启动。按用户要求结束本轮，不再新增优化。实现位于 main 并已推送；wangly 实际验收版本为上述 SHA，报告与收据的归档提交不冒充新的计算版本。


最终三日相对上一轮 v14：业务 CPU 下降 0.126%，业务墙钟增加 2.700%；完整日周期有效核由 13.771953 降至 12.687603，普通日流水线外推由 38.318103 增至 41.710067 小时。组件收益没有转化为本轮全期速度门改善；旧线最好完整点仍为 46.329598 小时，不把最终 50.110748 小时称为提速。

收尾现场：wangly 清洁 main 保持验收 SHA `74c1d3b3`；单元、完整股票、测速准备、三日运行、独立回读五个 guard 均 exit 0，未被 guard 杀停。仅有 init.scope，无本轮运行中进程或 guard 定时器；系统的 launchpadlib 缓存清理定时器保留。未创建临时 worktree，不改其他任务的未提交文件。[服务器收尾](2026-10-29-szse-cpp-final-round-evidence/final-server-closeout-r01.json)。本次 25 个核心文件的当前已提交 blob 与验收版本一致，工作区内这些文件没有未提交修改；报告归档提交不改变已记录运行 SHA。[代码核对](2026-10-29-szse-cpp-final-round-evidence/final-core-code-tree-check-r01.json)。
