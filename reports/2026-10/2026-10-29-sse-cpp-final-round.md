# 沪市 C++ 最终轮

按 `PLAN/2026-10-27-factor-speedup.md` 第 12 节推进，目标为 H2+H3 全期外推不超过 12 小时。本轮只运行有界样本，不启动正式 601 日。H2、H3 的原生分流分别按组件实测交叉点确定；没有交叉点的一遍沿用 Python。

## 开工核对

- 本会话执行记录：`gpt-6.1-sol / xhigh`。不调用翻译模型，不续跑历史子代理。
- 本机研究仓库为 `main`，开工时 HEAD 与 origin/main 均为 `4cf871f47807d45a0e38fe1eb6ce92ab11b7ad97`。其他任务的未提交文件保留，提交限定本项路径。
- 两个引用会话均已读取。旧沪市线处于 idle，wenjie 无其活动 guard scope 或 trading timer。另有信号补测任务，保留其进程、检出和定时器。
- wenjie 正式检出开工为 `17e9a30313398c4799b308644e207b0b60343889`，工作区清洁；逐进程检查 cwd、fd、maps 未发现业务进程引用该检出。引擎线临时路径不纳入本轮清理。
- 当前基线采用旧线最后完整点：`r11-public-copy-r01`，v6 为 **12.6097185775 小时**，CPU/16 为 **10.3343654177 小时**。SH7 尚未完成。

## 复用决定和检查范围

| 函数或入口 | 现有能力与限制 | 本轮决定 |
|---|---|---|
| `read_day_receipt`、`ObjectPublication.read_json` | 自动识别 gzip 日收据，支持对象 SHA；原始三表不必落盘 | 直接复用当前三日的规范来源 |
| `build_public_input` | 已记录 reconstruction、facts、prestate、input_construction 的 process CPU，构建另有六个子项 | 直接复用，不用 cProfile 秒数排序 |
| `collect_structural` | 已记录 artifacts、structural_supports、f40_source 等组件 CPU；artifact 子项只有墙钟 | 复用现有组件，缺失子项用明确函数边界补测 |
| `Calibration.run`、`profile_worker_call` | 单日诊断可在两遍后结束；原诊断使用逐调用 cProfile | 新诊断脚本复用完整编排，仅在显式运行时替换诊断回调，用 thread_time 记录函数边界 |
| `BoundaryTimer` | 现有 cProfile 入口无法提供无逐调用跟踪的 exclusive CPU | 新增诊断专用薄包装，嵌套 CPU 扣除子项；异常仍原样传播；生产默认路径不加载 |
| `linear_candidate_blocks`、`rectangular_sparse_assignment` | 已是 Numba；候选最终 log/exp 由 NumPy 完成 | 保留参照；先测数据准备与调用边界，再决定 C++ 项 |
| `benchmark_sse_day_cycles`、`benchmark_sse_f40_cycles`、v6 外推 | 已有 R4 完整交接周期及来源/周期 CPU 较大值保护 | 累计有效改动后复用，组件单项不跑整轮 |

本轮遵循 Code、brainstorming、executing-plans 的复用、分步验证和契约检查要求。用户已确定工作顺序、授权持续执行；沿用现有第 12 节，不增加设计确认、功能分支或例行 worktree。检查只覆盖本项及共用模块受影响的另一市场最小等价。

## 不插桩计时的现有证据

原始收据摘要见 `2026-10-29-sse-cpp-final-round-evidence/initial-cpu-receipts.json`，包含完整来源及逐份 SHA。测速三日为 2024-02-22、2025-02-10、2026-06-10。

| 日期 | 遍 | 完整日进程树 CPU 秒 | 股票 CPU 秒 | 公开输入 CPU 秒 | 结构 artifacts CPU 秒 | 支持采集 CPU 秒 | Q_equity CPU 秒 | 输入身份 CPU 秒 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 2024-02-22 | H2 | 243.200 | 194.185 | 112.525 | — | — | 12.591 | 7.591 |
| 2025-02-10 | H2 | 291.232 | 238.329 | 136.942 | — | — | 11.008 | 10.123 |
| 2026-06-10 | H2 | 397.936 | 329.877 | 175.714 | — | — | 19.004 | 13.309 |
| 2024-02-22 | H3 | 381.684 | 330.273 | 130.608 | 99.009 | 26.531 | 10.383 | 7.507 |
| 2025-02-10 | H3 | 434.854 | 382.345 | 153.248 | 117.160 | 29.389 | 8.994 | 10.017 |
| 2026-06-10 | H3 | 658.903 | 575.729 | 207.405 | 220.111 | 37.668 | 25.457 | 14.231 |

公开输入是已有实际 CPU 中最大的可归属部分。D9 原收据的 17.26/19.68/25.87 秒为各股票累计墙钟，artifact_wall_seconds 也只作墙钟证据，均不冒充真实 CPU。现有身份 worker 的 scope CPU 与进程树 CPU 边界不同，不相加。

## CPU 分布签收

`669f856a` 的 `r12-boundary-cpu-r02` 完成 2025-02-10 两遍，默认生产入口不加载边界包装。两遍完整日进程树为 369.301368 / 504.350229 CPU 秒，合计 **873.651597 秒**；股票分别为 269.045629 / 446.851592 秒。下表用边界的 exclusive thread CPU 排序，占比的分母为上述两遍完整日 CPU。父进程、取数、身份、Q_equity、未包装的公开字段拼接及收尾仍在分母内，不把函数表当成全部 CPU 的无遗漏分解。

| 函数 / 边界 | CPU 秒 | 两遍日 CPU 占比 | 阶段与输入输出 | 当前实现 |
|---|---:|---:|---|---|
| `collect_structural` 的其他子阶段 | 173.583 | 19.87% | H3；公共输入 → 共享产物、F40 来源、谱系与变体支持；已扣除表中单列的支持原语 | Python 编排、pandas、配对 Numba/NumPy；仍是聚合边界 |
| `clean_lifecycle` | 63.153 | 7.23% | H2/H3；事件与前态 → 生命周期列 | Numba 内核与 pandas 准备、结果组装 |
| `collect_kernels` 的其他子阶段 | 53.331 | 6.10% | H2；公共输入 → 配对支持，已扣独立入场核 | 配对 Numba/NumPy 与编排 |
| `build_certified_sse_prestate` | 48.788 | 5.58% | H2/H3；认证事件 → 前后态投影 | Numba 与列数组 |
| `reconstruct_eligible` | 45.393 | 5.20% | H2/H3；原生事件 → 已认证回放 | Numba 与公共输入准备 |
| `build_event_stream` | 35.711 | 4.09% | 三张内存表 → 标准事件 | pandas、字符串和列转换 |
| `_certified_source_block` | 25.040 | 2.87% | 认证回放 → 因子事件窗 | pandas/NumPy |
| `monitor_censoring` | 22.432 | 2.57% | H3；公共订单与前态 → D9 计数 | 共享簇、评分与可观察性入口 |
| `collect_public_marketability` | 16.835 | 1.93% | H2；公共订单 → 独立入场支持 | pandas/NumPy |
| `assert_public_input` | 13.972 | 1.60% | 两遍；公共事实与因子输入 → 契约校验 | pandas/NumPy |
| `stock_event_stream` 的额外处理 | 13.179 | 1.51% | 截窗、去重及事件行轴；不重复计上列事件构建 | pandas/NumPy |
| `p03_depletions` | 12.755 | 1.46% | H3；事件与冲击 → depletion 支持 | Numba 与列准备 |
| `_numeric_public_order_facts` | 6.909 | 0.79% | 认证整数投影 → 公共订单事实 | NumPy/pandas |
| `complete_v32` | 6.754 | 0.77% | H3；报价 → v32 支持 | NumPy/pandas |
| `summarize_public_input` | 6.100 | 0.70% | 公共输入 → 交接摘要 | pandas/NumPy |
| `build_f16_priority_primitives` | 5.779 | 0.66% | H3；边、撤单前态与订单前态 → 优先级数组 | Python 字典查找与 NumPy |
| `simple_path_bottlenecks` | 2.217 | 0.25% | H3；完整边表 → 正瓶颈支持 | Numba 与 pandas 准备 |
| `two_sided_best_depth` | 0.278 | 0.03% | H3；订单前态 → 双侧深度 | NumPy |

Q_equity 和行序无关身份沿用上一表的无插桩进程树计时。诊断两遍的科学结果与当前规范来源逐位通过：H2 2,274 组、H3 20,466 组持久支持数组；逐股状态、输入身份、核支持、变体、D9 和特殊车道计数全部一致，2,273 股 F40 来源为归档字节一致。证据：`daily-cpu-boundaries-r02.json`。诊断完整 CPU 含启动和不同现场负载，不据它与历史单轮的差额宣称优化收益。

F40 的四阶段直接复用当前 v6 的 scope CPU 与 R4 周期，分母为完整全期 CPU 595,259.448059 秒，不能与上述单日占比混加：

| F40 阶段 / 入口 | 全期 CPU 秒 | 全期 CPU 占比 | R4 有效核 | 输入输出与实现 |
|---|---:|---:|---:|---|
| match / `match_f40_sources` | 72,798.765 | 12.23% | 15.003 | episode、订单 → 匹配与路径支持；Numba 候选、稀疏 LAP、Python/NumPy 组装 |
| anchor / `_prepare_f40_source`、`build_f40_candidates` | 20,538.120 | 3.45% | 10.433 | 原事实与 episode → 搜索支持及准备表；Numba/NumPy/pandas |
| cost / `build_f40_candidates` | 18,601.824 | 3.12% | 15.169 | 准备表 → best-W 支持；Numba/NumPy |
| episode / `build_f40_trade_episodes` | 8,024.470 | 1.35% | 9.446 | 原事实 → episode 间隔支持；NumPy/pandas |

`d1c050ac` 的 `r12-f40-boundary-r01` 对同日 16 股的 cost、match 做独立函数边界诊断，无 cProfile、无 side/component 并行。任务 CPU 为 81.823508 秒；股票 cost / match 合计为 9.140791 / 71.904383 秒。exclusive 边界：matching 57.843899、线性 features 15.839135、候选包装 1.246315 秒；matching 仍包含尚未单列的图构建与求解，不将其称为纯求解器成本。样本含当日重股 600120、600839。它只用于定位，采用决定仍须同进程交替组件比较。证据：`f40-cpu-boundaries-r01.json`。

按成本先处理 F40 重股的候选与匹配，再处理公开输入的准备和组装；F16 只占 0.66%，可作为一对一 C++ 组件，但不能单独解释 12 小时门槛。回放、市场冲击等深市归属文件需要改动时，记录需求交用户转达。

F40 组件对照复用 `prepared_source` 的冻结参数与来源身份核对、`read_f40_prepared_source` 的数值读取、`_collect_f40_frames` 的生产阶段、`frame_bit_identity` 与 `support_identity` 的精确比较。现有 round3 入口在原始单股取数后重建上下文，旧 profile 入口每种配置只测一次；新增 `benchmark_sse_f40_native.py` 只补同进程交替重复与准备表复用。三只股票为同日普通股 603322、重股 600120 和 600839；cost/match 各一轮预热加三轮保留计时。全部原始候选批边界、阈值、匹配节点顺序和 NumPy 最终权重保持生产定义，进出原生的转换包含在阶段 CPU 中。每只股票不并行，结果预计低于 1 MiB，热准备表低于 1 GiB，重用现有 16 核/100 GiB guard 与共享锁。

诊断 guard 成功退出，完整墙钟 260.022260 秒、CPU 890.230818 秒、内存峰值 10,414,809,088 字节；该时间包括容量清单、启动、两遍、回读与收尾，只作诊断成本。首个 r01 在容量阶段因输出转存退出而阻塞，已停止，guard 为 143；没有 SQL、股票结果或成功验收。r02 的服务器本地控制台记录和原失败凭证均保留，未改 guard 策略。`strace` 的只读附加被系统拒绝，未更改权限；管道状态由 `/proc` 核对。

## 后续组件评核

### H2/H3 重股分界的测量口径

直接复用共享 `candidate_pair_workload` / `estimate_candidate_pairs` 的对称 3.11 秒窗口上界。沪市入口以公共生命周期的 submit_ts 与前态 cancel 时钟提供同一数值轴，重复撤单保留，左右端点包含，原有候选门槛不变。该代理只决定执行后端；它是窗口工作量上界，不冒充已接受配对数。`formal_sse_pair_dispatch.sse_pair_workload` 的空轴、重复、端点、乱序订单和缺失时间检查已通过。

单股入口复用 `benchmark_pair_native_round3.run_stock`、正式 SSE context 和原生同算法实现，新增薄包装只安装本任务 24 SQL / 512 MiB 的取数预算、记录入口代理并持久回读结果。第三轮样本 603322、600584 的两遍各做六次交替对照，第一轮作预热，其余五轮取中位数和范围；进出原生的转换计入 CPU。原生配对源码及阈值不修改，不跑整轮测速或进程矩阵。生产配置分界待实测确定，H3 没有交叉点就整遍走 Python。

### F40 组件取舍

整体沿用配对原生开关的 `r12-f40-native-r01` 全部逐位通过，但三股六项没有超过重复波动的 CPU 收益，因此不将该整体开关接入 F40。普通股 603322 的 cost / match 中位数为 Python 0.023978 / 0.094674 秒、原生 0.024049 / 0.088620 秒；600120 为 1.454455 / 11.833041 对 1.468691 / 12.750671；600839 为 2.242529 / 24.194832 对 2.271357 / 24.563321。

类型化 CSR 求解器的整段 match `r12-f40-typed-r01` 三股全部逐位一致；600839 中位数由 32.625855 降至 29.313952 秒，但差额小于当轮未改动阶段的波动，不能据整段结果单独签收。

按第 12.3 条只比较被替换函数：`r12-solver-only-r01` 在同一进程中保留每股最大的实际 CSR 组件，交替运行 Numba 原函数和 C++；输入转换包含在 C++ 调用内，图只驻内存，持久保留 dtype、shape、SHA。一次预热后取三次中位数：

| 股票 | 组件边数 | Python CPU 秒 | C++ CPU 秒 | 降幅 | 两侧重复范围（秒） |
|---|---:|---:|---:|---:|---|
| 603322 | 173,784 | 0.003434 | 0.002472 | 28.01% | 0.003420–0.003517 / 0.002457–0.002573 |
| 600120 | 33,620,221 | 0.738871 | 0.545958 | 26.11% | 0.737524–0.757187 / 0.544162–0.561943 |
| 600839 | 53,185,664 | 10.434031 | 8.179726 | 21.61% | 10.408292–10.492097 / 8.009598–8.212798 |

三项差额均超过两侧重复波动，指派逐位一致，新增边界翻转为零。保留该组件，接入沪市 F40 的显式冻结构建路径 `--f40-assignment-build`；配对开关仍独立关闭。库 ABI、源码、编译器、冻结参数、动态库与许可证 SHA 纳入业务身份；R4 周期额外绑定相同库身份，禁止借用 Python 求解器的旧周期。Python 参照与未启用路径保留。构建直接复用共享 `build_pair_native.build` 的独立库参数。

首份类型化库的 Linux 检查为 3 项通过，覆盖 int32/int64 的 38 个小图、并列与不可行图。本机相关三组检查为 100 通过、2 缺少 Numba 失败、2 跳过；受影响的 F40 周期重用检查另有 10 项通过。一个 pytest 默认临时目录权限错误改用本任务独有 basetemp 后，该配置用例通过，未修改权限或清理他人临时目录。

集成代码 `61a0f13c4da29e0257bc41695f852f48e4f88c6a` 在 wenjie **118 项全部通过**，包含原结构原语的另一市场最小等价、int32/int64 native 指派、生产 dispatch、上下文退出后恢复 Python，以及 F40 周期库身份拒绝混用。guard 退出为 0；详见 `assignment-build-and-checks-r01.json`。独立库 SHA 为 `4b681fe13e0839bdc3520f3f1efa0c82985567cb830b8480f8362a86480b3c4f`，四份构建文件共 29,747 字节已保存到同名输出根 `r12-assignment-build-r01/` 并逐文件回读 SHA。运行仍使用已核对的 `/tmp` 构建，持久副本用于恢复。

证据分别为 `f40-aligned-components-r01.json`、`f40-typed-components-r01.json` 和 `r12-solver-only-r01.json`，均绑定原始结果与 guard SHA。现阶段没有新三日外推，不将组件降幅折算为已达标。

### 共享函数的进一步归因

单股 `r12-impact-boundary-r01` 因 2025-02-10/channel 4 的历史时钟 manifest 不存在而退出；原生对象入口已确认不存在，没有 collector 结果。采用第三轮已登记样本 2026-06-30 的 600584、603322 做有界组件测量，六个时钟 manifest 启动前均存在；不重跑另一个全日采样。

`r12-impact-boundary-r02` 两条 collector 路径的科学身份一致。600584 的 market impacts 为 0.375209 CPU 秒，其中公共状态检查 0.000252、队列稀释 0.031459、成交压力 0.010797、两种 rolling RMS 合计 0.003448；603322 总计 0.005429 秒。主要成本仍在该函数的 pandas 准备与 NumPy 编排，不据高调用次数推断校验循环是主因。该文件归深市线，本轮没有修改。诊断结果见 `r12-impact-boundary-r02.json`。

稀疏匹配的 Python 参照为 `formal_sparse_assignment._rectangular_assignment`，已是 Numba；`rectangular_sparse_assignment` 完成 canonical CSR、有限非零代价等检查。现有 C++ `pair_sparse_assignment` 沿用相同 LAPJVsp 算法，但绑定 `sparse_assignment` 将原生 int32 CSR 复制为 int64，C++ 又扫描全部边作一次检查。候选方向是在独立 `native/calibration_assignment.cpp` 中沿用已对齐的求解循环和许可证，接受原 CSR 的 int32/int64；校验继续使用原 Python 入口，避免复制与重复边扫描。此处只改变调用边界和输入表示，不改最短增广路径、并列次序或浮点操作。组件对照保留全部求解 CPU 及输入转换成本，指派逐位一致，按上节结果接入。原配对源码不修改。

## 资源与产物

沿用沪市测速命名空间、20 GB 产物包络、16 CPU/64 GiB 计算账本、16 GiB 原始日预算、100 GiB guard。新诊断单日预计新增不超过 1 GB 持久派生产物和 4 GB 热暂存；控制摘要不超过 8 MiB。原始三表仅驻内存。当前规范来源、Python 基线与 codec-r02 保留。诊断派生载荷在科学比较、报告与 SHA 回读完成后复核到期，本轮不清理其他任务材料。

wenjie 开工系统盘配额读数为 6,708,080/10,000,000 KiB，保留至少 1 GiB；工具另报 tmpfs stat 警告。`/tmp` 为 tmpfs，现场约用 9.0 GiB，热数据同时计入账户内存。完整写任务启动前仍复用容量准入核对 S3、控制目录和热目录。

## 当前状态

| 环节 | 状态 |
|---|---|
| 本机提交 | CPU 诊断、组件与集成均在 main；最新数值集成为 `61a0f13c` |
| GitHub 推送 | wenjie 的新鲜 fetch 已确认 origin/main 包含 `61a0f13c`；共享 main 的后续提交不改写历史 |
| wenjie 同步 | 当前正式检出为 `61a0f13c`，同步前通过完整运行引用检查 |
| wenjie 运行 | CPU 分布、F40 组件逐位对照及 118 项集成检查完成；尚无新三日速度门，601 日未启动 |

新增边界翻转：上述 C++ 指派与 F40 组件均为零。后续继续 H2/H3 工作量交叉点、移植组件、三日 R4 和最终 SH7；当前尚未达到目标，不暂停。


后续检查按比例原则缩为被改函数、对应实股与另一市场最小等价，不做线程数矩阵或额外全日采样。下一步先在第三轮股票上用同一生产工作量估计确定 H2/H3 分界，再累计其他有收益组件。F40 的 anchor 完整周期仅约 10.43 核，可评估已有三日在途、十三计算 worker 的配置；只有同一输入逐位一致且利用率证据支持时才采用调度调整。

本轮热目录、诊断派生产物和一个本机 pytest 独有目录仍待按阶段复核清理；构建热副本供后续测量使用。未清理任何引擎线或其他任务目录。
