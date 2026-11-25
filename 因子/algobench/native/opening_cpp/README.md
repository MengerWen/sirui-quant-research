# 沪深开盘共享 C++ 内核

基线为 `23243398d60f2874c62a9a4bf945f0a58526a9c9`。沪市 340 列、深市 344 列和两市定参在原有入口消费同一份 C++ 实现。热点用内联函数与模板，市场适配层从各自的回放、订单账本和报价轴读数据，并保持原有签名、决胜键和结果归并顺序。

## 两市模块去重矩阵

SSE 和 SZSE 分别指 `experiments/sse340_cpp` 与 `experiments/szse344_cpp`。净删为同组 `.cpp/.hpp` 删除数减新增数，包含迁移、转发和接线，负数代表该组净增。生产源码净删 **386 行**，含 119 行独立测试后，C++ **+2,175 / −2,442，净删 267 行**。

| 原位置 | 函数及新单一事实源 | 净删 | 两市保留的契约 |
| --- | --- | ---: | --- |
| SZSE `opening_math.hpp`、`opening_numpy_tanh_coefficients.hpp`，SSE 评分、归因和深度，沪深定参深度支持 | `opening_math.hpp` 的 `CompensatedSum`、`numpy_pairwise_sum`、`frozen_dot`、`numpy_tanh`、SVML 向量包装与同目录系数 | −15 | 深市原路径保留兼容头，冻结构建沿用已有系数与许可路径。沪市 Windows 合同构建沿用原数学替身，Linux 用原冻结 SVML。 |
| SSE `opening_matching_resources.hpp`、沪深 `opening_candidates.cpp` 和沪市定参 `observations.cpp` | `opening_matching_resources.hpp` 的 `OpeningBlockQueue`、`run_opening_workers`、`score_opening_blocks`、`OpeningWorkerLease`、`OpeningGraphBudget`、`SharedByteBudget`，`opening_bbo.hpp` 的 `OpeningBboWindow::clip_times/covered/upper_bound/decay_argument` | −58 | 保留沪市时钟映射、`side ^ factor`、带诊断的每方向支配剪枝，以及深市替换块统一窃取、缓存覆盖证明、AVX512 乘积筛选和超预算回退。预算兑现时点和稳定归并由各市场图管理器保有。 |
| SSE `opening_assignment.hpp`、两市 `opening_f40_matching.cpp`、SZSE `opening_candidates.cpp` 的 BBO 稠密路由（行数记在上一行） | `opening_assignment.hpp` 的 `solve_opening_dense`，沿用 SciPy 的实边、每行独占零值虚边、最大化指派和行轴检查 | 17 | 沪市保留工作区预留。两市各自决定何时选稠密或稀疏，以及 F40 和 BBO 候选的业务排序与秩重映射。 |
| 两市 `opening_f40.cpp` | `opening_f40_scan.hpp` 的 `score_f40_tile` 与 `largest_blocks_first`，共享原有 `pair_f40_finite_linear_features` → 冻结 log → 逐道归一化 → 冻结 exp | 7 | 沪市按侧调用，深市跨侧划分完整 episode。保留各自的列轴、分块、正边输出、边预算及 DSU 合并。 |
| SSE `frozen_cancel_phase.cpp`、两市 `opening_cancel_phase.cpp/.hpp` | `opening_cancel_phase.cpp/.hpp` 的 `reduce_phase_events` 与 C ABI `opening_cancel_phase_reduce_v1` | −32 | 两市分别按本市场事件、有效委托、滞后格点和 owner 入口准备参数，结果共用原 PocketFFT、点积与频域归约。 |
| 两市 `opening_window_states.cpp/.hpp` | `opening_window_states.hpp` 的 `best_quote`、`require_scales`、`reduce_window_states` | 148 | 沪市由公开账本取报价、保留 `OpeningPricePath`。深市从预态或自身重放取观测，保留成交方向推导和空输入返回。 |
| 两市 `opening_aggressive.cpp/.hpp` | `opening_aggressive.hpp` 的 `require_scales`、`reduce` 和簇内 `score` | 84 | 市场各自确定可见委托、即时吃单、可计数订单与首尾锚点。公共实现使用各市场的序号、时间和订单 ID 排序。 |
| 两市 `opening_impacts.cpp/.hpp` | `opening_impacts.hpp` 的 `advance_impact_volatility`、`impact_strengths`、`context_history`、`score_context` 与 `reduce_purpose_market` | 253 | 各自形成盘口快照、执行权重和订单用途输入。保留公开挂单与市价/本方最优的价格语义、深市整数微价格及沪市审计遮罩。 |
| 两市 `opening_cancel_lifecycle.cpp/.hpp` | `opening_cancel_lifecycle.hpp` 的 `cancel_lifecycle_horizons` 和 `cancel_lifecycle_exponent` | −14 | 保留沪市逐单子事件评分和深市批量 SVML、无效订单标记、价格格点及余量投影。 |
| 两市 `opening_chains.cpp/.hpp` | `opening_chains.hpp` 的 `chain_root` 与 `chain_saturation` | −9 | 保留链节点可见性、间隔方差口径、响应锚点和沪市 active revision。 |
| 两市 `opening_response_templates.cpp/.hpp` | `opening_response_templates.hpp` 的 `template_action_strength`，复用已有 `causal_window.hpp` | 5 | 保留沪市对 NaN 排队量的拒绝及深市排除市价修复，市场各自产生因果窗口、比较赢家并按原业务规则出列。 |
| 新测试 | `tests/opening_cpp_test.cpp` | −119 | 通过正式 C++ 入口验证补偿归约、符号零、特殊值、预算、线程释放、指派、裁剪、FFT C ABI 和窗口掩码。 |

### 市场适配层盘点

- 沪市 `sse_page_envelope*`、`sse_clock_map*`、`sse_opening_replay*`、`sse_opening_depth*`、`sse_native.hpp` 分别保存 SHPAGES1、EQUITY_CLOCK、`sse-native-resting-v2`、深度观测及原 ABI。`opening_runtime.cpp`、`opening_scope.hpp`、`opening_scored_orders*`、`opening_attribution*` 固定 v3 的 340 列及逐单证据。`page_*`、`driver*`、`stage4a_*`、`build-linux.sh`、`run_guarded_day.sh` 负责原有 I/O 与流水线。`contract_fixture.cpp`、`stage2*`、`stage3*`、`stage4b_extreme_check.cpp` 继续作为冻结合同夹具。
- 深市 `opening_replay*`、`opening_prestate.hpp`、`opening_depth*` 负责 ReplayPlan、可见性与盘口状态。`page_cli.cpp`、`page_core*`、`page_stock_stream*`、`opening_scored_orders*`、`opening_attribution*` 继续负责 344 列、四来源、逐单审计和进程接口。`score_cli.cpp` 与 `score_probe*` 保留独立评分探针。原 `NUMPY-TANH-LICENSE.txt` 仍由现有冻结构建复制。
- 两市定参的 `calibration*`、`runtime.cpp`、`main.cpp`、`observations.cpp`、`f40.cpp` 和离线合同夹具维持各自取数、观测与参数包。沪市 `inputs.cpp`、`frozen_contract.hpp`、`book_support.cpp`、`fixture.cpp` 保留沪市冻结输入和公共盘口。深市 `normalization.cpp`、`depth_support.cpp`、`reductions.cpp` 保留深市口径。两市共用原 `calibration_*_support`、`calibration_assignment` 与深市 `reductions.cpp` 中已复用的归约。两套 book/depth support 直接读共享配对和，正式定参构建分别继承各自开盘回放与 F40 接入。
- `szse344_cpp_driver` 继续调用新编译的 `szse344_page_probe`。CMake 的 `B2_REAL_PROBE` 指向新版原生探针。已有 Python 构建仍解析原系数、许可和 C++ 源路径。它的 `BUILD.json` 记录原显式源码列表，未覆盖新增的传递头，复验使用当前源码完整编译。

### 公共内核卡片

| 卡片 | B4 复用点 |
| --- | --- |
| `single_pass_replay_v1` | 保留深市逐股一次回放和稠密 slot，沪市保留独立公开账本。共享窗口、冲击和激进簇直接接受各市场现有记录。 |
| `response_query_v1` | 接续 `impact_query_v1.hpp` 已验证的排除索引，两市分别维持自己的窗口和同分合同。 |
| `response_pruning_v1` | 保留 `causal_window.hpp` 及事件裁剪，共享冲击八道指数和模板 action strength。 |
| `f40_assignment_v1` | 保留 `CsrBuilderV1`、`solve_v1` 和稀疏指派，稠密 SciPy 路径与特征子批次从同一实现调用。 |
| `bbo_sweep_v1` | `OpeningBboWindow` 原样使用 `defeats_window_v1`，保留 `component_csr_v1` 与跨连通分量归并。 |
| `extreme_parallel_bbo_impact_v1` | 保留重股冲击响应分片、线程本地状态、订单排除与固定合并。 |
| `bbo_dynamic_workstealing_v1` | 保留统一块序、动作缓存、共享原子预算、F40 借核和重报扩容，通过共享的取块和工位管理运行。 |

## 离线验收

`opening_cpp` 作为独立 CMake 入口生成 `libopening_cpp.so` 和单测。现有消费方把公共内核编译进自己的目标，原产物名称、进程入口和 C ABI 沿用。深市撤单相位适配文件继续对接冻结构建的原源文件清单。

依赖使用 Debian 12 WSL2 `SiruiGuardA3Systemd` 内的 GCC 12.2.0、Arrow 25.0.0、NumPy 2.4.6 SVML 和 ILP64 OpenBLAS、PocketFFT `33ae5dc`、SciPy 1.18.0 LSAP、OpenSSL 3。数学构建使用 `-O3 -fno-fast-math -ffp-contract=off`。测试进程通过 `env -i PATH=/nonexistent` 启动，仅注入原生库搜索路径、线程数与工作树内的临时目录。

本节记录本工作树离线夹具以及 `git archive 23243398d` 单独构建的沪深对照。夹具涵盖合同、发布回读和重股长尾，本次计时覆盖这些离线负载的调用边界。

| 消费入口 | 无 Python 环境的结果 | 本地原始凭证 |
| --- | --- | --- |
| 独立 `opening_cpp` | `opening_cpp_contract` 1/1，0.13 s | `ctest-opening.log` |
| 沪市 Stage 2a–2d | 4/4。Stage 2d 核对 10 个整股样本、3,400 个因子、3,400 个来源值、1,420 个代理及 40 个审计指纹。 | `ctest-sse-small.log` |
| 沪市 Stage 3 stream/offline 和 Stage 4A | 3/3。6 股 × 340 列独立回读。核对六组时钟载荷、串行/异步发布，破坏回读时拦截 COMMIT，随后续跑和独立验证通过。 | `ctest-sse-small.log` |
| 深市 `szse344_driver` 与新版 `szse344_page_probe` | `szse344-offline-chain` 1/1，168.76 s。真实原生探针复核三股 344 列、四来源以及冻结 Python 身份与审计。 | `ctest-szse-driver.log` |
| 沪市定参 | `sse_calibration_offline` 1/1，8.01 s。两日三股，核对 1,058 个匹配身份及 binary64 权重，校验恢复、拒绝错钟和五种对象篡改。 | `ctest-sse-cal.log` |
| 深市定参 | `szse_calibration_offline` 1/1，2.52 s。双日冻结内核、结构尺度、F40 参考和参数回读。 | `ctest-szse-cal.log` |

`ldd.log` 检查 41 个 ELF，`ldd-benchmark.log` 检查 4 个补测 ELF。45 个 ELF 的 `libpython` 和缺失动态库均为 0。`source-and-elf-sha256.log` 记录 Debian 12.15、GCC 12.2.0、OpenSSL 3.0.22、基线归档和主要 ELF 的 SHA-256。正式数学内核按 `-Wall -Wextra -Werror` 编译。独立深市基线仅对 GCC 12 的 AVX512 全掩码 sqrt 误报使用 `-Wno-maybe-uninitialized`，候选将该诊断的抑制限定在原 SVML 包装头。

沪市定参的 `observations.cpp` 同时接上 Stage 4B 已有的 BBO 缓存和诊断参数。用一个动作缓存槽保留基线定参的最近动作复用，继续只取逐方向最大支持值。


### 沪市重股对照

基线为独立归档中的 `libsse340_page_core.so`，经 `SSE340_STAGE4B_BASELINE_LIBRARY` 传给 Stage 4B。测试使用同进程 ABBA，绑定 16 个不同物理核，OpenBLAS 单线程。`sse340_stage4b_extreme` 用时 78.94 s，总计 **8/8 CTest**。

| 负载 | 逐位对照 | 墙钟均值，基线 → B4 | 核秒，基线 → B4 | 采样峰值 RSS，基线 → B4 |
| --- | --- | ---: | ---: | ---: |
| 倾斜 BBO | 1/4/8/16 线程各 757,239 字段，其中 152,192 浮点，0-ULP | 0.157909 → 0.159384 s | 1.888718 → 1.880333 | 142,952 → 138,904 KiB |
| F40 扫描与指派 | 1/8 线程各 50,442,308 字段，其中 16,814,100 浮点，0-ULP | 0.336220 → 0.334837 s | 0.851326 → 0.857933 | 677,860 → 677,460 KiB |
| 弹性重报 | 344,083 字段，其中 175,152 浮点，9 工位，0-ULP | 0.049502 → 0.047885 s | 0.397611 → 0.389959 | 28,796 → 28,836 KiB |
| 完整逐单评分 | 1/16 线程各 1,053,961 字段，其中 522,776 浮点，0-ULP | 7.229059 → 7.182170 s | 16.648795 → 16.375574 | 804,212 → 772,028 KiB |

BBO 的两次基线墙钟为 0.154769、0.161050 s，两次 B4 为 0.158332、0.160435 s。均值相差 1.475 ms，落在基线单轮波动内。原 Stage 4B 的重报计时对照为基线单工位、B4 九工位，表中采用同预算同工位的补测，数字为三轮 ABBA 均值，RSS 为三轮最高值。证据为 `ctest-sse-extreme.log` 与 `sse-equal-repost.log`。


### 深市 S2c 重股对照

`s2c_dynamic_workstealing_check` 在同一进程加载独立 `23243398d` 基线和 B4。核对 BBO 的无工位入口及 1/4/8/16 线程、F40 的 1/8 线程、完整评分的 1/16 线程和中途释放 6 槽的弹性重报。10 组共核对 38,160,933 字段，其中 15,901,891 个 binary64 位型逐位一致。完整评分覆盖 110,640 个订单、4,704,000 个 F40 候选、3,939,713 条 BBO 保留边、2,960 个 BBO 匹配和 1,404,530 个模板分配。弹性重报最高借用 8 个工位。验收检查各路径退出时归还全部工位。最终复验 10 分 44.082 秒，退出码 0，见 `s2c-verify-receipt.log`。

| 负载 | 墙钟均值，基线 → B4 | 核秒，基线 → B4 | 凭证 |
| --- | ---: | ---: | --- |
| 倾斜 BBO，2.05 GiB，16 线程 | 27.3975 → 26.1467 s | 247.9065 → 239.5101 | `s2c-bbo-warmed.log` |
| F40 8 线程，包含指派 | 2.4947 → 2.4732 s | 3.0696 → 3.0175 | `s2c-bench.log` |
| 完整评分 16 线程 | 8.2340 → 8.1264 s | 92.2314 → 91.2044 | `s2c-bench.log` |

倾斜 BBO 的首轮 ABBA 为 22.4980 → 25.0637 s。同序链接复测中，基线自身从 20.8868 到 25.5941 s。两版逐次记录均为 16 工位、37 块、1,024 个动作缓存槽、双因子各 145,120 次缓存命中、4 路指派、100,646,368 个评分候选和 8,538,342 条保留边。最终同序链接，先预热一轮，随后 ABBA 与 BAAB 各一轮，确保每版在各次序位置各出现一次。最终每版 4 次计时，基线与 B4 的当轮 RSS 最高值分别为 801,332 和 804,892 KiB。F40 候选内核的均值为 0.1708 → 0.1695 s。完整评分的进程高水位为 1,206,656 KiB。配对核验中没有发现可复现的性能回退。

本次验收的基线源归档 SHA-256 为 `a2ef366cb150158a8e810e3d262a6753c0a3e6dede90fc9d9d1ab00699373d43`。`.local-build/` 保留独立归档、冻结依赖、各消费方构建、离线产物和逐轮日志，供总控合入核对后回收。
