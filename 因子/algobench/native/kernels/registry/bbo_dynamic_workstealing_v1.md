# 深市重股开盘 BBO 动态工作窃取、共享原子预算与 F40/重报动态调度 v1

冻结对照为 `9bbaf5f7a779a760baf0f4269c9a5c0d6ccaa9b6`。入口为
[`opening_scored_orders`](../../../experiments/szse344_cpp/opening_scored_orders.cpp)、
[`opening_bbo_matches`](../../../experiments/szse344_cpp/opening_candidates.cpp)、
[`opening_repost_factors`](../../../experiments/szse344_cpp/opening_candidates.cpp) 与
[`match_f40_opening`](../../../experiments/szse344_cpp/opening_f40_matching.cpp) /
[`visit_f40_positions_parallel`](../../../experiments/szse344_cpp/opening_f40.cpp)。

**状态为 `[TRACK_S_DONE S2c]`（纯离线 0-ULP 与压测验收全过，待真机集成验证）。**

## 根因定位与四项严格 0-ULP（Tier E）改造

| 改造项 | 修改文件 | 根因与机制 | 0-ULP 不变量 |
| --- | --- | --- | --- |
| 1. 消除 `early_bbo` 饿死卖侧 BBO | `opening_scored_orders.cpp` | `impact_fused == true` 时移除 `iceberg_job` 未完成前的 `try_start_bbo()`，等待 `f40_join` 与 `response_index.reset()` 释放全部 F40 工位及索引内存后再由主线程启动 `score_bbo`，让 BBO 吃满全部 16 核。 | 仅调整两项独立子阶段启动时机，不改变任何输入或写出顺序。 |
| 2. 统一买卖侧 BBO 动态替换块窃取 + 共享原子预算 + 零冗余撤单扫描 + 扩大动作缓存 + 4 路并行求解 | `opening_candidates.cpp` | 删除 `shard_budget = graph_budget / shard_count` 逐分片误杀逻辑，改用 `SharedByteBudget`（`std::atomic<std::int64_t>`）统一约束全活跃内存 `<= graph_budget`；单块完成后立即调用 `graph.finish()` 并释放 `prior`，实时返还 `direct_/directory_/bounds_/slots_/prior` 字节数。重股（`production_math && memory_limit > 2 GiB && idle_slots`）将买卖两侧替换轴切分为 `32–64` 个互不相交连续替换块（异常大块 `work > 2×avg` 优先、其余按重侧优先时间序保持动作缓存局部性），一次性预建每块严格升序相交撤单列表（零冗余撤单扫描），最多 16 线程统一抢块并跨块复用线程级 `OpeningBboWindow`（预算允许时动作缓存提升至 `4096`）与 `BboSaturationCache`；按确定性块序 `append_disjoint` 合并后按剩余工作区最多 4 路并行求解 `{Buy, Sell} × {Factor 0, Factor 1}`。异常经 `std::exception_ptr` 全员 `join` 后重抛并 100% 归还 `idle_slots`，真实超预算干净回退至按侧/按因子路径。 | 同一替换订单仅归属唯一块，块内相交撤单严格保持原升序，边插入、支配剪枝与平分键顺序逐位一致；合并与指派输出严格按 `Buy → Sell` 确定性序。 |
| 3. `score_cancel_shards` 动态撤单块窃取与中途弹性扩容 | `opening_candidates.cpp` | 将静态 `borrowed + 1` 切片改为最多 `min(cancels, max(worker_limit * 4, 32))` 个按窗口工作量均衡切分的撤单块；工作线程在每次拉取块间隙按非阻塞锁调用 `idle_slots->try_acquire()` 中途弹性拉起新工作线程直至 `desired <= worker_limit`，且 `opening_repost_factors` 按工作线程持有独立 `worker_orders` 严格守住内存预算，结束后按严格块序 `0..M-1` 归并 `retreats`/`links`/`impacts`/`counts` 并按全序 `(value, anchor)` 归并 `orders`。 | 每个撤单块独立写入 `parts[chunk]`，归并严格按块序 `0..M-1`；`orders` 归并满足交换结合全序，与单线程 0-ULP 一致。 |
| 4. 并行化 `visit_f40_positions` | `opening_f40.hpp`、`opening_f40.cpp`、`opening_f40_matching.cpp` | 保留原 `visit_f40_positions` 公开签名不变，新增带 `idle_slots` 重载与 `visit_f40_positions_parallel` 入口。当 `idle_slots != nullptr && total_pairs >= 4,000,000` 时，按整 episode 边界跨买卖两侧切分（最多 64 块，按工作量降序派发），最多借用 7 个工位（8 线程）并行执行 `pair_f40_finite_linear_features` + SVML `depth_log`/`phase_exp`，写入块本地 12B/边紧凑页与线程本地 DSU，并以原子边计数严格守住 `edge_limit`；完成后按规范块序逐页倒灌入 `CsrBuilderV1`（倒完即 `.reset()` 源页避免内存翻倍）并合并 DSU。 | 整 episode 切片保证同左点行完整且列严格递增；SVML 逐道独立运算，合并后 CSR 与连通分量及 F40 选中边与单线程 0-ULP 一致。 |

## 离线验收证据

测试环境：WSL2 `SiruiGuardA3Local`（Alpine Linux，GCC 14.2.0，Ryzen 9 7945HX，32 逻辑核）。
全部修改单元（`opening_candidates.cpp`、`opening_scored_orders.cpp`、`opening_f40.cpp`、`opening_f40_matching.cpp`）以
`-O3 -std=c++20 -fno-fast-math -ffp-contract=off -Wall -Wextra -Werror` 及全部四项正式宏
（`-DSZSE344_OPENING_CANDIDATES -DSZSE344_F40_MATCHING -DSZSE344_DEPTH_SVML -DSZSE344_OPENING_PHASE`）+
冻结 NumPy SVML / SciPy LSAP 编译通过，**零告警**。所有 `.so` 与可执行测试驱动经 `ldd` 与 `readelf -d` 确认仅依赖
`libstdc++.so.6`、`libgcc_s.so.1`、`libc.musl-x86_64.so.1`（**零 `libpython`**），全部运行在 `env -i PATH=/nonexistent` 下退出码为 0。

### 0-ULP 逐位一致性核对（对照 `9bbaf5f7a` 基线与单线程参考）

| 核对套件与场景 | 覆盖规模 | 逐位核对字段 | 其中浮点位型 | 结果与工位归还 |
| --- | --- | ---: | ---: | --- |
| `skewed_bbo`（>100M 卖侧窗口，2.05 GiB 紧预算，`1T_null / 1T / 4T / 8T / 16T`） | 100,646,368 BBO 评分候选，8,538,342 保留边 | 561,457 × 5 组 | 134,217 × 5 组 | **0-ULP PASS**，新版零重试，工位 100% 归还 |
| `heavy_f40`（`1T / 8T` vs 基线） | 16,896,000 候选对，16,896,000 正边，7,680 F40 入选边 | 537,616 × 2 组 | 128,644 × 2 组 | **0-ULP PASS**，工位 100% 归还 |
| `heavy_full`（完整 `opening_scored_orders`，含 `parallel_iceberg=true`、`early_bbo=true`、融合重报+冲击、并行 F40、统一 BBO，`1T / 16T` vs 基线） | 110,640 逐单 × 65 列，4,704,000 F40 候选，3,939,713 BBO 边，2,960 BBO 匹配，1,404,530 模板 | 14,755,480 × 2 组 | 7,237,448 × 2 组 | **0-ULP PASS**，工位 100% 归还 |
| `elastic_repost`（`score_cancel_shards` 初始 2 槽 + 半程释放 6 槽 vs `1T`） | 199,428 冲击赢家，33,238 链赢家，实测中途扩容 `peak_borrowed=8` | 4,767,456 | 498,622 | **0-ULP PASS**，8/8 工位 100% 归还 |
| `extreme_parallel_bbo_impact` 形状 0 / 1 / 2（`16` 槽 vs 基线） | 301,840 逐单 × 65 列，239,104,754 BBO 评分候选，18,176,205 BBO 边 | 59,502,730 | 22,117,064 | **0-ULP PASS**，工位 100% 归还 |

### 同进程微基准（`9bbaf5f7a` 基线 vs `S2c`，旧-新-新-旧交替均值）

| 基准项 | 基线 `9bbaf5f7a` 墙钟 | `S2c` 墙钟 | 加速比 / 降幅 | 基线 CPU（核秒） | `S2c` CPU（核秒） | 关键实测 Trace |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 重度倾斜 BBO（>100M 卖侧窗口，2.05 GiB 紧预算，16 线程） | 283.08 s | 21.35 s | **13.26x**（-92.5%） | 306.83 s | 188.85 s（-38.5%） | 基线触发 `RETRY_WORKERS` → `SERIAL` 退化单线程；`S2c` `UNIFIED_WORKERS 16 37` + `ASSIGN_WORKERS 4` **零重试** |
| 重度倾斜 BBO 扩展性（4 GiB，`1T → 16T`） | 158.18 s（1T） | 28.26 s（16T） | **5.60x** | 158.18 s | 255.58 s | `UNIFIED_WORKERS 16 37 2048` + `ASSIGN_WORKERS 4` |
| 重度 F40 候选扫描（16.9M 候选对，8 线程） | 0.5687 s（`cand`） | 0.2451 s（`cand`） | **2.32x**（-56.9%） | 2.66 s（含指派） | 3.23 s（含指派） | `F40_CANDIDATE_WORKERS 8 16896000 64` |
| 完整 `opening_scored_orders`（`heavy_full`，16 线程） | 15.65 s | 9.79 s | **1.60x**（-37.4%） | 74.98 s | 104.79 s | `F40_CANDIDATE_WORKERS 8`、`repost_workers 12`、`UNIFIED_WORKERS 16 33 4096`、`ASSIGN_WORKERS 4`、无 `bbo_before_f40` |
| `extreme` 形状 1（买侧偏重，16 线程 BBO） | 10.68 s | 9.05 s | **-15.3%** | 121.79 s | 108.94 s（-10.6%） | 墙钟与 CPU 双降 |
| `extreme` 形状 0（双侧均衡，16 线程 BBO） | 9.85 s | 9.35 s | **-5.0%** | 103.58 s | 115.95 s（+11.9%） | 墙钟略降，峰值 RSS 823 MiB |

## 本地产物留存说明

全部编译与测试产物仅位于本 worktree 未跟踪目录 `.local-build/` 内（含 `frozen-deps/`、`baseline/`、`strict/`、`s2c_old/`、`s2c_new/`、`*.so`、测试可执行文件及 `*-trace.log`），未污染工作区外部或 C 盘；正式提交仅包含白名单内的源码、测试与本核卡片。
