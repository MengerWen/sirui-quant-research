# Wave 4 Step 1 沪市因子与定参剖析

**沪市因子最费 CPU 的路径是冲击响应候选。极端股的 F40 精确求解与定参的串行候选扫描拖长了墙钟。** 600930 因子单股冲击响应耗时 75.173 秒，平均用 13.27 核。F40 卖侧求解耗时 84.091 秒，平均用 2.16 核。定参的 600930 在进入结构 BBO 前连续 94.186 秒只用约 1 核，结构 BBO 随后用到 15.57 核。

- **W4-A** 因子切入 BboReplacementWeights::prepare，定参切入 OpeningBboWindow::prepare。极端定参中后者独占 442.49 核秒。F42 自侧卖方向还要核对赢家更新与窗口尾部调度。
- **W4-B** 切入 opening_candidates.cpp:678/706/797 的冲击响应查询、impact_query_v1.hpp:78/97 的候选排除、pair_engine.cpp:2384/3029 的 F40 增广与定价，以及 observations.cpp:418/432 的定参串行候选。
- **W4-C** 异步边界在 FastDay::publish。P75 的内存建钟与评分已重叠 682.599 毫秒，频道钟的编码、上传和验签等整日评分完成后才做。快路径的 source_publish_ms 已包含频道钟工作。

五次采样包含两只沪市单股、一个格 2 全市场日和两个独立的格 4 定参日。七月定参选用 07-16 单日，便于直接观察 600930 尾部。正式仓基线为 44eb98d08，相对 13a63e161 只新增 Wave 3.5V 报告。使用系统 GCC 15.2.0、Oracle libmysqlclient.so.24、Arrow 25、LIVE=ON、Track S 五宏和 -O3 -g。临时构建添加了计时探针与评分计时包装。正式源码未编辑。原生 sirui_guard 配置为 16 核、100 GiB、零 swap，Doris 账户并发限额为 2。

gprofng 每 10 毫秒采样用户态与系统态核秒。包含核秒沿调用树累计，同一个样本可出现在多个函数下。文件占比按函数的 DWARF 归属汇总，内联热点行可以来自其他文件。1 秒有效核来自 cgroup CPU 增量，阶段有效核按区间重叠加权。机器证据含应用的 1 秒活跃线程、逐线程增量及完整函数名。线程退出后的未观察增量由 cgroup 总量覆盖。

| 样本 | 守护墙钟 s | 采样核秒 | 守护核秒 | 平均有效核 | 峰值 GiB | 采样退出 |
| --- | --- | --- | --- | --- | --- | --- |
| 格 2 · 10-30 / 600839 | 42.072 | 377.51 | 380.849 | 9.052 | 7.04 | 08:10:26 |
| 格 2 · 07-16 / 600930 | 247.005 | 1,804.98 | 1,814.414 | 7.346 | 33.86 | 08:17:49 |
| 格 2 · 10-29 全市场 | 35.433 | 349.33 | 353.066 | 9.964 | 7.61 | 08:18:31 |
| 格 4 · 10-29 | 25.358 | 159.34 | 162.591 | 6.412 | 5.78 | 08:19:20 |
| 格 4 · 07-16 | 248.735 | 1,267.39 | 1,275.164 | 5.127 | 34.29 | 08:23:34 |

## 格 2 · 2024-10-30 / 600839

773,000 行，单股评分 40.789 秒。F40 匹配 6.552 秒，F42 匹配 9.018 秒，其余 25.219 秒。Wave 3.5V 五连日同股的其余 48.7 秒发生在共享工位。两轮对照时须保留并发条件。本轮单股通过冻结位型签收和独立 S3 回读。

score_responses 的递归回调独占 133.93 核秒。调用它的冲击响应 visit_candidate_window 包含 193.60 核秒。候选扫描见 opening_candidates.cpp:246/256，递归剪枝和候选调用见同文件 678/706/797。内联排除查询在 impact_query_v1.hpp:78/97。

| 关注文件 | 独占核秒 | 占单股采样核秒 | 最密集源码行 |
| --- | --- | --- | --- |
| opening_attribution.cpp | 0.00 | 0.00% | — |
| opening_scored_orders.cpp | 0.60 | 0.16% | 318（0.06）、353（0.05）、220（0.03） |
| opening_candidates.cpp | 271.65 | 71.96% | 246（11.78）、915（11.43）、256（8.63） |
| opening_impacts.cpp | 0.73 | 0.19% | 81（0.16）、374（0.14）、245（0.06） |
| opening_chains.cpp | 0.15 | 0.04% | 150（0.03）、172（0.01）、262（0.01） |
| opening_response_templates.cpp | 0.92 | 0.24% | 201（0.17）、179（0.09）、202（0.07） |

表中零值表示该文件没有可归属的独占样本。派发与组合函数的下游成本按实际实现文件计入。

### Top 25 函数

| # | 函数 | 独占核秒 | 包含核秒 | 独占占比 | 函数归属 | 样本最密集行 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | sse340::score_responses / λ1.1.1 | 133.93 | 155.24 | 35.48% | opening_candidates.cpp | impact_query_v1.hpp:97、impact_query_v1.hpp:78 |
| 2 | sse340::collect_bbo_replacement_shard [clone .isra.0] | 43.76 | 75.09 | 11.59% | opening_candidates.cpp | opening_candidates.cpp:915、span:302 |
| 3 | &lt;static&gt;@0x98e81 (&lt;libm.so.6&gt;) | 28.10 | 28.10 | 7.44% | [libm.so.6] | — |
| 4 | sse340::visit_candidate_window / λ1.1.1.1 [clone .constprop.0] | 24.87 | 193.60 | 6.59% | opening_candidates.cpp | opening_candidates.cpp:246、opening_candidates.cpp:256 |
| 5 | sse340::score_opening_reposts / λ1 | 23.71 | 27.80 | 6.28% | opening_candidates.cpp | opening_candidates.cpp:246、opening_candidates.cpp:268 |
| 6 | price_f40_assignment / λ1.1 | 12.13 | 12.25 | 3.21% | pair_engine.cpp | pair_engine.cpp:3029、pair_engine.cpp:3026 |
| 7 | sse340::score_responses | 11.87 | 168.77 | 3.14% | opening_candidates.cpp | opening_candidates.cpp:637、causal_window.hpp:18 |
| 8 | sse340::clip_bbo_window | 7.82 | 7.82 | 2.07% | opening_candidates.cpp | stl_algo.h:1994、stl_iterator.h:1340 |
| 9 | sse340::BboReplacementWeights::prepare [clone .isra.0] | 7.78 | 8.28 | 2.06% | opening_candidates.cpp | opening_bbo.hpp:31、stl_algobase.h:258 |
| 10 | scan_f40_vectors | 6.44 | 6.44 | 1.71% | pair_engine.cpp | avx512fintrin.h:13896、avx512fintrin.h:12994 |
| 11 | sse340::collect_bbo_replacement_shard / λ1 | 5.03 | 18.85 | 1.33% | opening_candidates.cpp | stl_vector.h:1280、span:302 |
| 12 | __svml_exp8_ha | 5.00 | 5.01 | 1.32% | [libsse340_page_core.so] | — |
| 13 | sse340::score_pair | 4.73 | 9.21 | 1.25% | opening_candidates.cpp | opening_candidates.cpp:126、opening_candidates.cpp:111 |
| 14 | solve_sparse_assignment [clone .constprop.0] | 4.19 | 4.28 | 1.11% | pair_engine.cpp | stl_vector.h:1264、pair_engine.cpp:2683 |
| 15 | algobench::bbo_sweep::ReplacementWinnersV1::consume_avx512 [clone .isra.0] | 4.14 | 4.14 | 1.10% | bbo_replacement_outer_v1.hpp | predefined_ops.h:122、avx512fintrin.h:15526 |
| 16 | match_side / F40ScoredTile 回调 | 4.04 | 4.04 | 1.07% | std_function.h | opening_f40_matching.cpp:283、span:302 |
| 17 | solve_sparse_assignment [clone .constprop.0] | 3.97 | 3.97 | 1.05% | pair_engine.cpp | stl_vector.h:1263、stl_vector.h:1264 |
| 18 | exp | 3.67 | 7.49 | 0.97% | [libm.so.6] | — |
| 19 | pow | 3.45 | 11.37 | 0.91% | [libm.so.6] | — |
| 20 | __svml_log8_ha | 3.20 | 3.20 | 0.85% | [libsse340_page_core.so] | — |
| 21 | sse340::hybrid_decay | 2.98 | 9.99 | 0.79% | opening_candidates.cpp | opening_candidates.cpp:58、opening_candidates.cpp:56 |
| 22 | match_side / F40ScoredTile 回调 | 2.66 | 2.66 | 0.70% | std_function.h | opening_f40.hpp:36、opening_f40.hpp:34 |
| 23 | opening_cpp::opening_math::unary | 2.65 | 7.62 | 0.70% | opening_math.hpp | avx512fintrin.h:9342、opening_math.hpp:112 |
| 24 | &lt;static&gt;@0x197030 (&lt;libc.so.6&gt;) | 2.50 | 2.50 | 0.66% | [libc.so.6] | — |
| 25 | std::__introsort_loop / λ1.1.1.1 | 2.42 | 2.42 | 0.64% | stl_algo.h | stl_algo.h:1838、stl_algo.h:1839 |

## 格 2 · 2025-07-16 / 600930

单股评分 245.426 秒。F40 匹配 90.899 秒，F42 匹配 56.496 秒，其余 98.031 秒。冲击响应占其余墙钟的 76.7%。本轮单股通过冻结位型签收和独立 S3 回读。其他较长阶段包括重报与配对 8.349 秒、F41 链边 4.045 秒、响应模板 3.997 秒、回放 2.415 秒和市场状态与上下文 1.734 秒。

- **F40 卖侧** 扫描 2.215 秒，构图 2.947 秒，精确求解 84.091 秒。去除买侧并发和两端各 0.2 秒后，卖侧求解区间共 155.33 采样核秒，price_f40_assignment 最大内层回调 74.41 核秒，solve_sparse_assignment 61.32 核秒。定价热行在 pair_engine.cpp:3026/3028/3029，求解在 pair_engine.cpp:2384 和 stl_vector.h:1264。构图窗口主要落在 match_side 的 F40 tile 回调和 scan_f40_vectors。求解阶段的可用并行度远低于扫描。
- **F42 自侧卖** 扫描 31.391 秒，区间平均用 6.99 核。其余方向扫描结束后的尾段采到 141.66 核秒。BboReplacementWeights::prepare 独占 52.29，ReplacementWinnersV1::consume_avx512 独占 27.40，collect_bbo_replacement_shard 独占 17.96。热行在 opening_bbo.hpp:31、opening_candidates.cpp:1104/1105/915 和 bbo_replacement_outer_v1.hpp:125。沪市已采用替换单外层遍历、AVX-512 赢家更新，尾段还采到 __svml_exp8_ha 4.52 和 __svml_log8_ha 1.63 核秒。沪市评分入口未启用深市的 early_bbo 前置分块，F40 与 F42 先后执行。
- **冲击响应** 75.173 秒的单独阶段采到 997.19 核秒，递归回调独占 620.38，libm.so.6 的无符号内部入口 159.72，候选窗口遍历 76.52。查重复查询、宽窗口剪枝与衰减缓存时，保留排除两个触发订单、时间因果约束和同分取更晚事件的行为。

| 阶段 | 开始（北京时间） | 结束（北京时间） | 墙钟 ms | 区间有效核 |
| --- | --- | --- | --- | --- |
| 重报与配对 | 08:13:47.090 | 08:13:55.439 | 8,348.701 | 13.997 |
| F41 链边 | 08:13:55.647 | 08:13:59.691 | 4,044.526 | 1.001 |
| 冲击响应 | 08:14:00.041 | 08:15:15.214 | 75,173.162 | 13.273 |
| F40 匹配完整区间 | 08:15:15.385 | 08:16:46.284 | 90,898.883 | 2.864 |
| F40 卖侧扫描 | 08:15:15.465 | 08:15:17.680 | 2,215.191 | 14.680 |
| F40 卖侧构图 | 08:15:17.680 | 08:15:20.627 | 2,946.536 | 14.706 |
| F40 卖侧求解 | 08:15:20.627 | 08:16:44.718 | 84,090.743 | 2.162 |
| F42 匹配完整区间 | 08:16:46.421 | 08:17:42.917 | 56,495.587 | 7.460 |
| F42 自侧卖扫描 | 08:16:57.056 | 08:17:28.447 | 31,390.978 | 6.989 |
| F42 自侧卖求解 | 08:17:34.119 | 08:17:36.256 | 2,136.999 | 9.268 |
| 响应模板 | 08:17:42.917 | 08:17:46.913 | 3,996.640 | 1.000 |
| 市场状态与上下文 | 08:17:46.987 | 08:17:48.721 | 1,733.739 | 0.979 |

分方向有效核来自该时段整个 scope，方向之间可能重叠。窗口过滤以 gprofng 实验时间为基准，并在每端留 0.2 秒对齐余量。

### Top 30 函数

| # | 函数 | 独占核秒 | 包含核秒 | 独占占比 | 函数归属 | 样本最密集行 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | sse340::score_responses / λ1.1.1 | 622.29 | 757.10 | 34.48% | opening_candidates.cpp | impact_query_v1.hpp:97、impact_query_v1.hpp:78 |
| 2 | &lt;static&gt;@0x98e81 (&lt;libm.so.6&gt;) | 162.77 | 162.77 | 9.02% | [libm.so.6] | — |
| 3 | sse340::BboReplacementWeights::prepare [clone .isra.0] | 104.73 | 110.49 | 5.80% | opening_candidates.cpp | opening_bbo.hpp:31、stl_algobase.h:263 |
| 4 | sse340::collect_bbo_replacement_shard [clone .isra.0] | 92.28 | 363.58 | 5.11% | opening_candidates.cpp | opening_candidates.cpp:915、span:302 |
| 5 | price_f40_assignment / λ1.1 | 83.29 | 83.65 | 4.61% | pair_engine.cpp | pair_engine.cpp:3029、pair_engine.cpp:3028 |
| 6 | sse340::score_opening_reposts / λ1 | 81.83 | 101.18 | 4.53% | opening_candidates.cpp | span:303、opening_candidates.cpp:268 |
| 7 | sse340::visit_candidate_window / λ1.1.1.1 [clone .constprop.0] | 76.52 | 899.37 | 4.24% | opening_candidates.cpp | opening_candidates.cpp:246、opening_candidates.cpp:255 |
| 8 | solve_sparse_assignment [clone .constprop.0] | 67.93 | 70.79 | 3.76% | pair_engine.cpp | stl_vector.h:1264、pair_engine.cpp:2384 |
| 9 | algobench::bbo_sweep::ReplacementWinnersV1::consume_avx512 [clone .isra.0] | 61.77 | 61.77 | 3.42% | bbo_replacement_outer_v1.hpp | bbo_replacement_outer_v1.hpp:125、predefined_ops.h:122 |
| 10 | sse340::score_responses | 57.08 | 820.66 | 3.16% | opening_candidates.cpp | opening_candidates.cpp:637、causal_window.hpp:18 |
| 11 | sse340::collect_bbo_replacement_shard / λ1 | 38.84 | 232.38 | 2.15% | opening_candidates.cpp | stl_vector.h:1280、stl_algobase.h:234 |
| 12 | __svml_exp8_ha | 26.29 | 26.31 | 1.46% | [libsse340_page_core.so] | — |
| 13 | sse340::collect_bbo_replacement_shard / λ1.1 [clone .isra.0] | 26.19 | 83.13 | 1.45% | opening_candidates.cpp | bbo_replacement_outer_v1.hpp:85、opening_candidates.cpp:1233 |
| 14 | scan_f40_vectors | 25.54 | 25.54 | 1.41% | pair_engine.cpp | avx512fintrin.h:13896、avx512fintrin.h:12994 |
| 15 | exp | 24.56 | 48.16 | 1.36% | [libm.so.6] | — |
| 16 | sse340::score_pair | 23.42 | 43.39 | 1.30% | opening_candidates.cpp | opening_candidates.cpp:126、opening_candidates.cpp:111 |
| 17 | match_side / F40ScoredTile 回调 | 23.35 | 23.35 | 1.29% | std_function.h | unique_ptr.h:192、opening_f40.hpp:36 |
| 18 | pow | 22.41 | 70.64 | 1.24% | [libm.so.6] | — |
| 19 | sse340::hybrid_decay | 18.04 | 60.07 | 1.00% | opening_candidates.cpp | opening_candidates.cpp:58、opening_candidates.cpp:56 |
| 20 | sse340::clip_bbo_window | 17.41 | 17.41 | 0.96% | opening_candidates.cpp | opening_candidates.cpp:928、stl_algo.h:1994 |
| 21 | __svml_log8_ha | 14.53 | 14.53 | 0.80% | [libsse340_page_core.so] | — |
| 22 | opening_cpp::opening_math::unary | 12.29 | 38.17 | 0.68% | opening_math.hpp | avx512fintrin.h:9342、opening_math.hpp:114 |
| 23 | &lt;static&gt;@0x197030 (&lt;libc.so.6&gt;) | 11.92 | 11.92 | 0.66% | [libc.so.6] | — |
| 24 | match_side / F40ScoredTile 回调 | 11.73 | 11.73 | 0.65% | std_function.h | span:300、opening_f40.hpp:34 |
| 25 | sse340::visit_f40_scored_tiles / λ1 | 9.05 | 54.24 | 0.50% | opening_f40.cpp | opening_f40_scan.hpp:25、opening_f40.cpp:175 |
| 26 | price_f40_assignment / λ1 | 8.78 | 94.24 | 0.49% | pair_engine.cpp | pair_engine.cpp:3045、predefined_ops.h:69 |
| 27 | std::__introsort_loop / λ1.1.1.1 | 6.95 | 6.95 | 0.39% | stl_algo.h | stl_algo.h:1838、stl_algo.h:1839 |
| 28 | std::__introsort_loop / λ1.1.1.2.1.1.1.2.1.1.1.1.2.1.1.1.2.1 [clone .isra.0] | 6.33 | 6.33 | 0.35% | stl_algo.h | stl_algo.h:1839、stl_algo.h:1838 |
| 29 | sse340::bbo_amplitudes | 5.41 | 14.56 | 0.30% | opening_candidates.cpp | opening_candidates.cpp:1073、opening_candidates.cpp:1054 |
| 30 | unique_f40_assignment [clone .isra.0] | 4.98 | 4.99 | 0.28% | pair_engine.cpp | pair_engine.cpp:2383、pair_engine.cpp:2384 |

## 格 2 · 2024-10-29 全市场 2,257 股

2,258 股输入用于建钟，其中 2,257 股完成评分。全市场 2,257 × 340 个值通过严格冻结签收，覆盖 709,838 个有限值和 57,542 个缺失位置。独立 S3 回读面板 SHA-256 为 883959b03846adcb6e52680555cc6e6e8debbb7fdc1b4d584e778d6a751d082c，与 Wave 3.5V 的 P75 面板一致。

当日采到 349.33 核秒，与前一轮沪市五日均值 343 核秒量级一致，约为深市历史日均 159 核秒的 2.20 倍。沪市 opening_candidates.cpp 占 178.05 核秒（50.97%），其中响应搜索递归回调占 93.25 核秒（26.69%）。高占比还来自 OpeningResponseIndex::exclusions 初始化、候选遍历、重报和 BBO。跨市场各函数差额需要深市同口径独占采样。

### Top 25 函数

| # | 函数 | 独占核秒 | 包含核秒 | 独占占比 | 函数归属 | 样本最密集行 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | sse340::score_responses / λ1.1.1 | 93.25 | 114.69 | 26.69% | opening_candidates.cpp | impact_query_v1.hpp:97、impact_query_v1.hpp:78 |
| 2 | &lt;static&gt;@0x98e81 (&lt;libm.so.6&gt;) | 24.94 | 24.94 | 7.14% | [libm.so.6] | — |
| 3 | sse340::collect_bbo_replacement_shard [clone .isra.0] | 19.48 | 34.82 | 5.58% | opening_candidates.cpp | span:302、opening_candidates.cpp:915 |
| 4 | sse340::visit_candidate_window / λ1.1.1.1 [clone .constprop.0] | 16.48 | 137.53 | 4.72% | opening_candidates.cpp | opening_candidates.cpp:246、sse_opening_replay.hpp:35 |
| 5 | OpeningResponseIndex::exclusions / call_once | 12.41 | 12.43 | 3.55% | mutex | impact_query_v1.hpp:97、impact_query_v1.hpp:95 |
| 6 | sse340::score_opening_reposts / λ1 | 12.37 | 17.77 | 3.54% | opening_candidates.cpp | opening_candidates.cpp:61、opening_candidates.cpp:256 |
| 7 | scan_f40_vectors | 9.84 | 9.84 | 2.82% | pair_engine.cpp | avx512fintrin.h:13896、avx512fintrin.h:12994 |
| 8 | sse340::score_responses | 8.31 | 135.18 | 2.38% | opening_candidates.cpp | opening_candidates.cpp:637、causal_window.hpp:18 |
| 9 | price_f40_assignment / λ1.1 | 7.17 | 7.39 | 2.05% | pair_engine.cpp | pair_engine.cpp:3029、pair_engine.cpp:3026 |
| 10 | sse340::clip_bbo_window | 5.63 | 5.63 | 1.61% | opening_candidates.cpp | stl_algo.h:1994、stl_iterator.h:1340 |
| 11 | sse340::driver::slice_clock | 4.77 | 4.95 | 1.37% | driver_clock.cpp | stl_algobase.h:1509、stl_iterator.h:1340 |
| 12 | __svml_exp8_ha | 4.76 | 4.76 | 1.36% | [libsse340_page_core.so] | — |
| 13 | solve_sparse_assignment [clone .constprop.0] | 4.75 | 4.93 | 1.36% | pair_engine.cpp | stl_vector.h:1264、pair_engine.cpp:2384 |
| 14 | sse340::replay_opening | 4.43 | 13.22 | 1.27% | sse_opening_replay.cpp | stl_construct.h:110、stl_tree.h:1425 |
| 15 | &lt;static&gt;@0xb1b9b (&lt;libc.so.6&gt;) | 4.28 | 6.05 | 1.23% | [libc.so.6] | — |
| 16 | sse340::score_pair | 4.22 | 7.95 | 1.21% | opening_candidates.cpp | opening_candidates.cpp:126、opening_candidates.cpp:111 |
| 17 | sse340::collect_bbo_shard | 3.97 | 5.28 | 1.14% | opening_candidates.cpp | opening_candidates.cpp:61、span:303 |
| 18 | match_side / F40ScoredTile 回调 | 3.92 | 3.92 | 1.12% | std_function.h | unique_ptr.h:192、opening_f40.hpp:36 |
| 19 | sse340::score_response_templates | 3.87 | 11.57 | 1.11% | opening_response_templates.cpp | opening_response_templates.cpp:179、opening_response_templates.cpp:201 |
| 20 | &lt;static&gt;@0x197030 (&lt;libc.so.6&gt;) | 3.84 | 3.84 | 1.10% | [libc.so.6] | — |
| 21 | exp | 3.60 | 7.70 | 1.03% | [libm.so.6] | — |
| 22 | match_side / F40ScoredTile 回调 | 3.41 | 3.41 | 0.98% | std_function.h | span:300、opening_f40.hpp:34 |
| 23 | std::vector [clone .isra.0] | 3.37 | 4.20 | 0.96% | opening_impacts.hpp | opening_impacts.cpp:374、opening_impacts.hpp:301 |
| 24 | __svml_log8_ha | 3.30 | 3.30 | 0.94% | [libsse340_page_core.so] | — |
| 25 | sse340::hybrid_decay | 3.12 | 13.73 | 0.89% | opening_candidates.cpp | opening_candidates.cpp:58、opening_candidates.cpp:56 |

### 各 C++ 源文件占全市场采样核秒

| 源文件 | 独占核秒 | 占比 |
| --- | --- | --- |
| opening_candidates.cpp | 178.05 | 50.9690% |
| pair_engine.cpp | 29.44 | 8.4276% |
| sse_opening_replay.cpp | 7.76 | 2.2214% |
| opening_impacts.cpp | 6.29 | 1.8006% |
| opening_scored_orders.cpp | 5.97 | 1.7090% |
| driver_clock.cpp | 4.87 | 1.3941% |
| opening_response_templates.cpp | 4.10 | 1.1737% |
| opening_f40.cpp | 3.43 | 0.9819% |
| sse_order_ledger.cpp | 1.18 | 0.3378% |
| text_page.cpp | 1.07 | 0.3063% |
| opening_chains.cpp | 0.96 | 0.2748% |
| sse_public_levels.cpp | 0.91 | 0.2605% |
| identity.cpp | 0.81 | 0.2319% |
| opening_aggressive.cpp | 0.73 | 0.2090% |
| opening_cancel_lifecycle.cpp | 0.61 | 0.1746% |
| opening_f40_matching.cpp | 0.59 | 0.1689% |
| stage4a_clock.cpp | 0.42 | 0.1202% |
| sse_page_envelope.cpp | 0.40 | 0.1145% |
| rectangular_lsap.cpp | 0.35 | 0.1002% |
| opening_window_states.cpp | 0.28 | 0.0802% |
| sse_clock_map.cpp | 0.26 | 0.0744% |
| sse_clock_support.cpp | 0.21 | 0.0601% |
| opening_cancel_phase.cpp | 0.18 | 0.0515% |
| opening_cancel_phase.cpp | 0.16 | 0.0458% |
| sse_opening_depth.cpp | 0.12 | 0.0344% |
| active_revision_ring.cpp | 0.07 | 0.0200% |
| driver.cpp | 0.06 | 0.0172% |
| sse_priority_pool.cpp | 0.06 | 0.0172% |
| stock.cpp | 0.02 | 0.0057% |
| plan.cpp | 0.02 | 0.0057% |
| stream.cpp | 0.01 | 0.0029% |
| driver_packet.cpp | 0.01 | 0.0029% |
| 头文件、动态库和未归属源码 | 99.93 | 28.6062% |

### 建钟与发布时序

驱动时间戳显示建钟与评分区间相交 682.599 毫秒。clock_score_overlap_ms = 0 对应的是频道钟编码与发布验签，两项都在评分后启动。

| 阶段 | 开始（北京时间） | 结束（北京时间） | 并集耗时 ms |
| --- | --- | --- | --- |
| A1 取数，含回调建钟 | 08:17:56.385 | 08:17:59.562 | 3,177.205 |
| 内存建钟 | 08:17:56.583 | 08:17:59.548 | 2,124.324 |
| 评分 | 08:17:58.814 | 08:18:29.578 | 30,764.421 |
| 六个频道钟编码 | 08:18:29.581 | 08:18:30.618 | 171.577 |
| 六个频道钟上传及验签 | 08:18:29.650 | 08:18:30.781 | 1,019.750 |
| 完整发布阶段 | 08:18:29.581 | 08:18:31.022 | 1,440.354 |
| Parquet 编码 | 08:18:30.784 | 08:18:30.820 | 36.167 |
| 面板上传及独立校验 | 08:18:30.820 | 08:18:30.991 | 171.190 |
| COMMIT 写入及独立校验 | 08:18:30.993 | 08:18:31.022 | 28.794 |

评分结束至发布开始相隔 2.830 毫秒。driver.cpp:1247–1276 在快路径中创建同步 ClockPublication，依次提交六个频道并读回校验，再编码面板，分别写入并独立读回面板与 COMMIT。整段发布 1,440.354 毫秒，其中频道钟发布验签 1,019.750 毫秒，面板上传及回读 171.190 毫秒，COMMIT 28.794 毫秒。历史的频道钟验签 2–5 秒和整段发布 2.5–7.2 秒来自多日在途负载。

| 频道 | 上传验签开始 | 上传验签结束 | 墙钟 ms |
| --- | --- | --- | --- |
| 1 | 08:18:29.650 | 08:18:29.802 | 152.042 |
| 2 | 08:18:29.825 | 08:18:30.016 | 190.790 |
| 3 | 08:18:30.041 | 08:18:30.236 | 195.454 |
| 4 | 08:18:30.252 | 08:18:30.392 | 139.272 |
| 5 | 08:18:30.415 | 08:18:30.594 | 179.773 |
| 6 | 08:18:30.618 | 08:18:30.781 | 162.420 |

### 格 2 全市场最慢 10 股

| 股票 | 原始行数 | 评分 ms | F40 匹配 ms | F42 匹配 ms |
| --- | --- | --- | --- | --- |
| 600839 | 576,444 | 30,675.843 | 3,968.029 | 2,594.820 |
| 601162 | 269,581 | 19,174.782 | 1,827.795 | 3,245.706 |
| 600171 | 186,778 | 16,586.673 | 800.412 | 634.549 |
| 601012 | 172,967 | 14,393.269 | 845.177 | 2,319.923 |
| 601727 | 277,621 | 11,478.747 | 4,796.475 | 1,172.411 |
| 600198 | 142,068 | 7,675.817 | 699.278 | 1,490.395 |
| 600611 | 145,840 | 6,134.320 | 802.128 | 971.877 |
| 603887 | 96,495 | 5,344.089 | 372.345 | 988.282 |
| 600520 | 74,490 | 4,783.661 | 222.285 | 723.573 |
| 601127 | 57,865 | 3,948.940 | 167.248 | 542.314 |

## 格 4 · 定参并发与图池

P75 固定上游对账通过，159/159 数值叶逐位一致。极端日单日固定上游覆盖 2,282 个输入股票和 2,275 个有证据股票，并通过原生出包验签。历史 Wave 3.5V 七月参考参数合并了三个交易日。本轮极端日的科学检查覆盖单日原生验签与回读。两天支持溢写均为 0。

- **P75** 最后一只其他股票在 08:19:07.118 完成后，600839 又跑了 11,471.468 毫秒，平均 3.775 核。随后日级支持归并耗时 1,606.573 毫秒，约 1 核。
- **极端日** 最后一只其他股票在 08:19:31.394 完成后，600930 又跑了 241,141.725 毫秒，平均 5.053 核。进入结构 BBO 前的 94,186.025 毫秒中，93 个完整 1 秒区间均只有 1 个活跃线程，峰值 1.002 核。按时间过滤的样本显示，visit_opening_candidates 独占 64.15 核秒，score_pair 独占 9.67 核秒，对应 observations.cpp:418/432 的两次配对及路径准备。
- **后续阶段** 结构 BBO 实际借到 16 个含调用者的工位，50,585.443 毫秒内平均用 15.568 核。600930 随后的 F40 预留 63.75 GiB，准入约 0.001 毫秒。fused cost+match_1 整段 88,561.416 毫秒，平均用 2.853 核，定价与精确求解是热点。
- **图池** 计时包含进入同步锁、配额等待和等待后重新取得工位。2,257 股和 2,275 股的最长准入分别为 0.003830 和 0.001070 毫秒，均无超过 1 毫秒的股票。按全 scope 平均，P75 闲置 9.59 核，极端日闲置 10.87 核，集中在长尾的串行候选、F40 低并行度阶段和单日归并。

| 阶段 | 开始（北京时间） | 结束（北京时间） | 墙钟 ms | 区间有效核 |
| --- | --- | --- | --- | --- |
| 六核观测 | 08:19:31.877 | 08:19:38.160 | 6,282.792 | 11.718 |
| 结构 BBO 前 | 08:19:38.160 | 08:21:12.346 | 94,186.025 | 1.029 |
| 结构 BBO | 08:21:12.346 | 08:22:02.931 | 50,585.443 | 15.568 |
| F40 episode 和 anchor | 08:22:03.430 | 08:22:03.960 | 530.470 | 5.385 |
| F40 cost+match_1 | 08:22:03.960 | 08:23:32.522 | 88,561.416 | 2.853 |
| 其中图池准入 | 08:22:04.107 | 08:22:04.107 | 0.001 | 9.850 |
| 日级支持归并 | 08:23:32.627 | 08:23:33.933 | 1,306.508 | 0.996 |

### 调用树归因

每个样本只分配给一个可识别阶段，BBO 包含归属该阶段的内联与异步工作。

| 阶段 | P75 核秒（占比） | 极端日核秒（占比） |
| --- | --- | --- |
| 结构 BBO 准备和扫描 | 31.45（19.74%） | 772.16（60.93%） |
| F40 精确指派求解 | 12.88（8.08%） | 145.28（11.46%） |
| F40 构图和候选扫描 | 28.14（17.66%） | 89.09（7.03%） |
| 其余 F40，包括 episode 边界 | 6.79（4.26%） | 5.69（0.45%） |
| 其余结构参数 | 22.20（13.93%） | 87.91（6.94%） |
| 六核观测 | 20.20（12.68%） | 74.61（5.89%） |
| 支持归约 | 2.73（1.71%） | 2.37（0.19%） |
| 未分类采样 | 34.95（21.93%） | 90.28（7.12%） |

### P75 2024-10-29 最慢 10 股

| 股票 | 逐股合计 ms | 六核 ms | 结构 BBO ms | BBO 工位含调用者 | F40 cost+match_1 ms | 图池准入 ms |
| --- | --- | --- | --- | --- | --- | --- |
| 600839 | 18,793.053 | 3,936.965 | 1,181.061 | 16 | 4,156.551 | 0.001 |
| 600171 | 7,766.087 | 1,044.190 | 2,975.695 | 1 | 1,403.908 | 0.001 |
| 601162 | 6,525.364 | 1,132.286 | 945.443 | 1 | 2,014.410 | 0.001 |
| 601727 | 6,060.153 | 572.070 | 447.476 | 1 | 3,594.658 | 0.000 |
| 601012 | 4,272.884 | 593.412 | 904.205 | 1 | 1,040.042 | 0.000 |
| 600198 | 2,857.569 | 264.240 | 730.037 | 1 | 822.485 | 0.001 |
| 600611 | 2,386.831 | 340.911 | 445.078 | 1 | 910.033 | 0.000 |
| 600811 | 2,125.839 | 147.784 | 312.293 | 1 | 958.974 | 0.000 |
| 603887 | 1,931.968 | 287.731 | 598.107 | 1 | 421.490 | 0.000 |
| 600520 | 1,564.055 | 346.389 | 519.648 | 1 | 258.955 | 0.001 |

### P75 2024-10-29 Top 25 函数

| # | 函数 | 独占核秒 | 包含核秒 | 独占占比 | 函数归属 | 样本最密集行 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | sse340::visit_candidate_window / λ1.1.1.1 | 17.96 | 29.21 | 11.27% | opening_candidates.cpp | opening_candidates.cpp:61、opening_candidates.cpp:246 |
| 2 | sse340::visit_opening_candidates | 15.00 | 18.68 | 9.41% | opening_candidates.cpp | opening_candidates.cpp:61、span:303 |
| 3 | sse_calibration::kernel_observations[abi:cxx11] / λ1 | 11.13 | 17.36 | 6.99% | observations.cpp | opening_candidates.cpp:256、span:303 |
| 4 | sse340::OpeningBboWindow::prepare | 8.14 | 8.70 | 5.11% | opening_candidates.cpp | opening_bbo.hpp:31、vector.tcc:114 |
| 5 | scan_f40_vectors | 8.00 | 8.00 | 5.02% | pair_engine.cpp | avx512fintrin.h:13896、avx512fintrin.h:12994 |
| 6 | price_f40_assignment / λ1.1 | 6.77 | 6.94 | 4.25% | pair_engine.cpp | pair_engine.cpp:3029、pair_engine.cpp:3026 |
| 7 | sse340::replay_opening | 5.20 | 14.52 | 3.26% | sse_opening_replay.cpp | stl_construct.h:110、sse_opening_replay.cpp:108 |
| 8 | match_side / F40ScoredTile 回调 | 4.91 | 4.91 | 3.08% | std_function.h | opening_f40_matching.cpp:123、opening_f40_matching.cpp:113 |
| 9 | sse340::candidate_range | 4.59 | 4.59 | 2.88% | opening_candidates.cpp | std_thread.h:224、stl_algo.h:1994 |
| 10 | std::__introsort_loop [clone .isra.0] | 4.51 | 4.51 | 2.83% | stl_algo.h | compare:1241、compare:1232 |
| 11 | solve_sparse_assignment [clone .constprop.0] | 4.45 | 4.57 | 2.79% | pair_engine.cpp | stl_vector.h:1264、pair_engine.cpp:2384 |
| 12 | sse340::visit_f40_scored_tiles / λ1 | 4.05 | 17.36 | 2.54% | opening_f40.cpp | opening_f40_scan.hpp:25、opening_f40.cpp:175 |
| 13 | sse_calibration::normalize | 3.92 | 20.26 | 2.46% | inputs.cpp | stl_algobase.h:1509、stl_algo.h:1994 |
| 14 | __svml_log8_ha | 3.90 | 3.90 | 2.45% | [libsse340_page_core.so] | — |
| 15 | match_side / F40ScoredTile 回调 | 3.80 | 3.80 | 2.38% | std_function.h | span:302、opening_f40.hpp:34 |
| 16 | __svml_exp8_ha | 3.77 | 3.77 | 2.37% | [libsse340_page_core.so] | — |
| 17 | &lt;static&gt;@0xb1b9b (&lt;libc.so.6&gt;) | 3.19 | 4.24 | 2.00% | [libc.so.6] | — |
| 18 | borrowed_weight_assignment / λ1 | 3.13 | 10.36 | 1.96% | pair_engine.cpp | pair_engine.cpp:2383、stl_vector.h:1264 |
| 19 | sse340::score_pair | 2.42 | 4.63 | 1.52% | opening_candidates.cpp | opening_candidates.cpp:126、opening_candidates.cpp:122 |
| 20 | sse340::opening_f40_episodes | 1.92 | 4.13 | 1.20% | opening_f40.cpp | opening_f40.cpp:28、hashtable.h:2209 |
| 21 | &lt;static&gt;@0x197030 (&lt;libc.so.6&gt;) | 1.36 | 1.36 | 0.85% | [libc.so.6] | — |
| 22 | calibration_merge_support_v1 | 1.34 | 1.48 | 0.84% | calibration_merge_support.cpp | calibration_merge_support.cpp:63、stl_heap.h:235 |
| 23 | opening_cpp::opening_math::unary | 1.32 | 5.04 | 0.83% | opening_math.hpp | avx512fintrin.h:9342、opening_math.hpp:117 |
| 24 | solve_sparse_assignment [clone .constprop.0] | 1.30 | 1.40 | 0.82% | pair_engine.cpp | pair_engine.cpp:2385、pair_engine.cpp:2383 |
| 25 | sse_calibration::Distance::flush | 1.25 | 5.80 | 0.78% | observations.cpp | compare:1241、stl_algo.h:1798 |

### 极端日 2025-07-16 最慢 10 股

| 股票 | 逐股合计 ms | 六核 ms | 结构 BBO ms | BBO 工位含调用者 | F40 cost+match_1 ms | 图池准入 ms |
| --- | --- | --- | --- | --- | --- | --- |
| 600930 | 243,874.110 | 6,282.792 | 50,585.443 | 16 | 88,561.416 | 0.001 |
| 600111 | 2,171.462 | 314.758 | 373.726 | 1 | 806.913 | 0.000 |
| 600744 | 1,432.595 | 98.894 | 251.074 | 1 | 471.923 | 0.000 |
| 603300 | 1,387.926 | 140.974 | 165.509 | 1 | 644.972 | 0.000 |
| 600392 | 1,086.618 | 187.796 | 245.030 | 1 | 228.102 | 0.000 |
| 601908 | 752.378 | 78.171 | 78.985 | 1 | 299.699 | 0.000 |
| 600589 | 674.909 | 90.127 | 65.002 | 1 | 279.238 | 0.000 |
| 600822 | 582.568 | 46.856 | 165.580 | 1 | 146.712 | 0.000 |
| 600588 | 552.568 | 52.351 | 67.133 | 1 | 244.759 | 0.000 |
| 601138 | 503.433 | 65.360 | 94.106 | 1 | 172.242 | 0.001 |

### 极端日 2025-07-16 Top 25 函数

| # | 函数 | 独占核秒 | 包含核秒 | 独占占比 | 函数归属 | 样本最密集行 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | sse340::OpeningBboWindow::prepare | 442.49 | 474.25 | 34.91% | opening_candidates.cpp | opening_bbo.hpp:31、vector.tcc:114 |
| 2 | sse340::visit_candidate_window / λ1.1.1.1 | 267.77 | 769.38 | 21.13% | opening_candidates.cpp | stl_algobase.h:239、observations.cpp:108 |
| 3 | price_f40_assignment / λ1.1 | 78.03 | 78.48 | 6.16% | pair_engine.cpp | pair_engine.cpp:3029、pair_engine.cpp:3026 |
| 4 | solve_sparse_assignment [clone .constprop.0] | 68.12 | 70.92 | 5.37% | pair_engine.cpp | stl_vector.h:1264、pair_engine.cpp:2384 |
| 5 | sse340::visit_opening_candidates | 66.99 | 85.25 | 5.29% | opening_candidates.cpp | span:303、opening_candidates.cpp:255 |
| 6 | __svml_exp8_ha | 49.84 | 49.85 | 3.93% | [libsse340_page_core.so] | — |
| 7 | sse_calibration::kernel_observations[abi:cxx11] / λ1 | 44.48 | 71.70 | 3.51% | observations.cpp | span:303、opening_candidates.cpp:255 |
| 8 | scan_f40_vectors | 23.35 | 23.35 | 1.84% | pair_engine.cpp | avx512fintrin.h:13896、avx512fintrin.h:12994 |
| 9 | match_side / F40ScoredTile 回调 | 19.83 | 19.83 | 1.56% | std_function.h | opening_f40_matching.cpp:113、opening_f40_matching.cpp:123 |
| 10 | match_side / F40ScoredTile 回调 | 17.69 | 17.69 | 1.40% | std_function.h | opening_f40_matching.cpp:283、opening_f40_matching.cpp:286 |
| 11 | __svml_log8_ha | 17.04 | 17.04 | 1.34% | [libsse340_page_core.so] | — |
| 12 | opening_cpp::opening_math::unary | 16.55 | 65.11 | 1.31% | opening_math.hpp | avx512fintrin.h:9342、opening_math.hpp:117 |
| 13 | sse340::score_pair | 15.73 | 30.02 | 1.24% | opening_candidates.cpp | opening_candidates.cpp:126、opening_candidates.cpp:128 |
| 14 | std::__introsort_loop [clone .isra.0] | 15.44 | 15.44 | 1.22% | stl_algo.h | compare:1241、compare:1232 |
| 15 | sse340::bbo_amplitudes | 13.81 | 21.22 | 1.09% | opening_candidates.cpp | opening_candidates.cpp:1066、opening_candidates.cpp:1073 |
| 16 | sse340::visit_f40_scored_tiles / λ1 | 12.89 | 63.58 | 1.02% | opening_f40.cpp | opening_f40_scan.hpp:25、opening_f40.cpp:175 |
| 17 | price_f40_assignment / λ1 | 7.35 | 87.70 | 0.58% | pair_engine.cpp | pair_engine.cpp:3045、predefined_ops.h:69 |
| 18 | opening_cpp::opening_math::unary [clone .constprop.0] | 5.71 | 17.76 | 0.45% | opening_math.hpp | avx512fintrin.h:9342、opening_math.hpp:113 |
| 19 | sse340::candidate_range | 5.60 | 5.60 | 0.44% | opening_candidates.cpp | std_thread.h:224、stl_algo.h:1994 |
| 20 | sse_calibration::Distance::add [clone .constprop.0] | 5.35 | 5.36 | 0.42% | observations.cpp | stl_iterator.h:1059、observations.cpp:191 |
| 21 | sse340::replay_opening | 4.48 | 12.25 | 0.35% | sse_opening_replay.cpp | stl_construct.h:110、stl_vector.h:1263 |
| 22 | sse_calibration::Distance::flush | 4.05 | 19.77 | 0.32% | observations.cpp | compare:1241、stl_algo.h:1798 |
| 23 | sse340::clip_bbo_window | 3.80 | 3.80 | 0.30% | opening_candidates.cpp | stl_iterator.h:1141、stl_iterator.h:1340 |
| 24 | borrowed_weight_assignment / λ1 | 3.59 | 73.44 | 0.28% | pair_engine.cpp | pair_engine.cpp:2383、pair_engine.cpp:3115 |
| 25 | sse_calibration::Distance::combine | 3.55 | 3.75 | 0.28% | observations.cpp | stl_iterator.h:1111、observations.cpp:237 |

## Wave 4 交接

| 路线 | 实测改动入口 | 复验重点 |
| --- | --- | --- |
| W4-A | 因子 opening_candidates.cpp:1080–1113 的窗口准备、bbo_replacement_outer_v1.hpp:125 的赢家归约和 opening_candidates.cpp:915 的覆盖判定。定参 OpeningBboWindow::prepare 及 observations.cpp:108 的候选扫描。 | 核对因果顺序、舍入及分块的赢家一致性。记录 F42 自侧卖尾部和定参结构 BBO 的核秒。 |
| W4-B | opening_candidates.cpp:678/706/797 和 impact_query_v1.hpp:78/97 的递归查询。pair_engine.cpp:2384/3029 的精确指派。定参 observations.cpp:418/432 的串行候选。 | 单独测重股临界路径与 P75 CPU，核对 F40 证书和位型，检验跨日派发能否覆盖单股尾部。 |
| W4-C | driver.cpp:1205–1226 已按频道建成即下发评分。driver.cpp:1247–1276 可把频道钟发布前移，与逐股评分共用资源账本。stage4a_pipeline.cpp:157 有异步入口。 | 同时核对评分重叠、频道钟验签、面板读回和 COMMIT 顺序，按发布时段的并集计算关键路径。 |

## 清理与核验

- 五次业务采样于北京时间 08:23:34 结束，早于 08:40。测试 S3 删除 18 个对象、11,464,814 字节和 18 个版本。08:27:16 回读对象、字节、版本、未完成分段上传均为 0。
- 08:27:45 确认专属 tmpfs 已删除，移除 552 个常规文件、1,943,154,080 逻辑字节，原分配 1,881,456,640 字节。任务进程、scope、timer 均为 0。quota -w 退出 0，系统盘使用 8,942,200 / 10,000,000 KiB，保留预检时已有的 tmpfs 设备提示。Doris 配额文件和 API 均为 2。
- 08:28:23.1230657 释放 wenjie_compute_guard，持有人与取得时间均回读为 null，其余租约字节一致。wenjie 正式仓洁净，HEAD 和 origin/main 都在 44eb98d08。正式 S3 写入、原始 L2 落盘、全历史正式启动均为 0。
- 本地保留本报告和机读证据。原始剖面、临时构建和测试产物随专属目录释放。两份报告提交到本地 t3/w4-1-wenjie-xray 分支。

[机器证据](2026-11-26-wave4-1-wenjie-sse-xray-profile-evidence.json) · [Wave 3.5V 对照](2026-11-26-wave35-wenjie-sse-verify.md)
