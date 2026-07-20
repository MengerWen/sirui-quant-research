# Formal Shared-Artifact 端到端提速 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在不改变正式因子语义、因果窗口、输出 schema、候选对集合和存储边界的前提下，将全深市单日 `phase=train` 的墙钟时间由 43m08s 降至不高于 20 分钟，目标不高于 12 分钟，并为参数冻结后的真实 scorer 路径建立独立性能基线。

**Architecture:** 保留现有“整日抽取、股票日并行”的生产架构和 16 个进程调度器，将优化集中在占计算时间 91.3% 的 shared-artifact 链。先用细粒度 telemetry 和参考实现冻结语义，再依次消除 candidate overlap 的超线性扫描、候选窗口的无效组合、订单簿全量排序、Parquet 回读、重复事件标准化/回放和无条件 artifact 构建；只有在这些结构性优化后仍未达标时，才把已列式化的热点内核交给 Numba/Cython/Rust。

**Tech Stack:** Python 3.11、NumPy、pandas、PyArrow/Parquet、pytest；Polars 和 Numba 仅作为通过独立基准门槛后才可引入的可选依赖。

---

## 0. 文档状态、适用范围与基线

### 0.1 状态

- 本文是新的、自包含实施计划；计划完成不代表任何优化已实施。
- 代码基线为仓库提交 `0f96bd7`（`计算提速 26.7.20 21:36`）。
- 本文不覆盖 `PLAN/factor_preregister.yaml`、冻结参数、因子命名和研究口径。
- 本文取代
  `PLAN/2026-07-20-formal-computation-efficiency-optimization.md`
  中“不得修改 shared-artifact、prestate、lifecycle、impact、placebo”的性能隔离边界。
- 取代的仅是“不得优化实现”这一限制；正确性、因果性、审计和存储边界继续有效。

### 0.2 当前实测基线

单日、全深市、16 个 compute worker、`phase=train`：

| 指标 | 基线 |
| --- | ---: |
| 总墙钟 | 43m08s |
| 抽取 | 5m47s |
| 计算 | 36m46s |
| worker 时间总和 | 35,216.8s |
| worker 并行利用率 | 约 99.8% |
| 平均 CPU | 11.98 / 16 核 |
| 峰值内存 | 20.30 GiB / 100 GiB |
| shared-artifact worker 时间 | 32,142.9s |
| shared 占 factor worker 时间 | 约 91.3% |
| scorer computed / skipped | 0 / 140,544 |
| swap / OOM / throttle | 0 / 0 / 0 |

该基线说明：

1. 调度器没有明显饥饿，继续优化 LPT 或队列深度不是主线；
2. 当前绝对瓶颈是 shared-artifact 链；
3. 本次没有执行 scorer，因此不能把 43m08s 当作正式生产上界；
4. 当前 telemetry 只知道整个 shared 黑盒耗时，尚不知道内部归因；
5. `000725`、`300059`、`000955` 等重股票必须进入性能样本集。

### 0.3 当前 shared-artifact 数据流

```text
order/trade/cancel DataFrame
  -> events_from_tables()
  -> split_event_windows()
  -> build_event_prestate()
  -> build_formal_lifecycle()
  -> build_pair_candidate_store()
  -> PairCandidateStore.replacement_order_ids()  # 回读刚写完的 Parquet
  -> build_market_impacts()
  -> build_placebo_sufficient()
  -> specification skip 判断
  -> scorer（本次全部未进入）
```

### 0.4 本计划不处理的事项

- 不改变 09:30–10:30 evidence window；
- 不缩短 300 秒或 100,000 event candidate window；
- 不通过减少股票、减少日期或删 specification 冒充提速；
- 不把 Doris 原始 `order`、`trade`、`cancel` 行写入磁盘缓存；
- 不增加第二次 L2 查询；
- 不把 float 精度、null、排序、tie-break 或 fingerprint 改变称作等价；
- 不在没有真实 profiler 证据前全仓迁移至 Polars；
- 不优先引入 Ray、Dask、GPU 或更多 compute worker；
- 不在本计划中决定“仅用样本校准”或“只保存 top-k pairs”这类会改变研究/审计契约的方案。

---

## 1. 正确性和存储红线

### 1.1 必须逐项保持的语义

优化前后必须保持：

- `event_prestate` 行集合、行顺序、列、dtype、null 和 attrs；
- lifecycle 行集合、child event 顺序、terminal 语义、异常标志和 attrs；
- pair candidate 的 edge key、canonical order、sequence mode、dtype、null；
- pair candidate v2 base columns、派生列重建结果和 fingerprint；
- replace-first live/traded、segment rejection 等审计计数；
- placebo anchors/orders 的行、排序、state key 和 fingerprint；
- market impacts 的 shock identity、response side 和数值；
- 64 个正式列的名字、顺序、skip reason 和 telemetry；
- 相同输入、相同参数下的可重复输出。

### 1.2 Doris 与磁盘边界

继续执行 `docs/storage-boundary.md`：

- 每日每表只允许一条精确日期 SQL；
- 正式全市场任务不按股票拆数据库查询；
- 原始三表只驻留内存；
- `l2_replay_count` 仍为 0；
- 可落盘的仍只有现有派生 artifact；
- 不新增可逆的逐事件缓存；
- 性能 profiling 不得绕过 gateway。

### 1.3 并行边界

- 生产资源仍固定为 16 个 compute worker；
- worker 内部线程默认保持 1；
- 若引入 Polars、Numba parallel、BLAS 或 Arrow 内部线程，必须显式限制线程数；
- 不允许出现 `16 processes × N threads` 的隐式超额并行；
- Linux 下若引入已启动线程池的库，不得继续依赖不安全的 `fork` 状态。

---

## 2. 三种路线比较

### 路线 A：全量 pandas → Polars

优点：

- group-by、join、filter、列计算可能明显加速；
- Arrow 内存格式和 lazy optimizer 有利于列式转换。

缺点：

- 无法自动优化 OrderBook/lifecycle 的因果状态机；
- 无法消除 candidate 组合规模和 `_overlap_from_csr()` 的超线性扫描；
- 迁移面大，dtype、null、排序和 tie-break 风险高；
- Polars 自身多线程，可能与 16 进程架构冲突。

结论：不作为主路线，只允许对经 profiler 证明的关系型热点做隔离试验。

### 路线 B：增加 worker、日期并行或分布式框架

优点：

- 代码改动看似较少；
- 如果仍有大量闲置 CPU，可能提高吞吐。

缺点：

- 当前 16 worker 利用率已经约 99.8%；
- CPU quota 固定为 16，增加进程不能减少 worker-seconds；
- 会加重 Parquet 并发写和内存/文件系统竞争；
- 不能改善 42.6 倍的重股票计算复杂度。

结论：不作为主路线；只有确认大量 I/O wait 后，才允许小范围测试 20/24 worker 用于隐藏等待。

### 路线 C：算法复杂度优先 + 列式边界 + 条件编译化

内容：

1. 冻结参考输出并拆分 shared 内部计时；
2. 修复 candidate overlap 的重复全批扫描；
3. 在窗口索引阶段提前应用 side/segment/因果边界；
4. 订单簿改用增量 depth index；
5. 消除 Parquet 回读和重复标准化/回放；
6. artifact 按 phase/specification 依赖延迟构建；
7. impacts/placebo 等关系型计算做 NumPy/Polars 列式化；
8. 仍未达标的 typed-array 内核才交给 Numba/Cython/Rust。

结论：这是本计划采用的路线。它直接针对 worker-seconds，而不是只调整调度表面。

---

## 3. 目标架构

```text
Doris 三表日级流
  -> Arrow parser
  -> 股票日 canonical event block（一次类型转换、一次稳定排序）
  -> 单次/共享 replay state
       -> incremental depth / FIFO
       -> prestate columns
       -> lifecycle typed columns
       -> child-event CSR
  -> phase-aware artifact graph
       train: pair store + placebo sufficient
       score: active specifications 所需 artifact 的并集
  -> side/segment-aware candidate index
  -> bounded RecordBatch
  -> vectorized composite-key overlap lookup
  -> scorer / reducer / Parquet sink
```

关键原则：

- pandas/Polars 只负责表级边界和关系型变换；
- 状态机和 ragged lookup 使用固定 dtype 数组；
- artifact 对外接口保持兼容，内部表示允许改变；
- 每个股票日只做一次必要工作；
- 不生成必然会被拒绝的数据；
- 不写完再读回本进程刚刚已经知道的信息。

---

## 4. 性能验收门槛

### 4.1 分层目标

| 层级 | 必须达到 |
| --- | --- |
| 单元/随机参考 | 输出完全等价，所有测试通过 |
| candidate overlap microbenchmark | 重复 mask 子内核至少 10×，完整 overlap 至少 5× |
| 三只重股票 canary | shared 总耗时至少下降 50%，每只输出等价 |
| 单日最低发布门槛 | 总墙钟 ≤20 分钟，shared worker-seconds ≤14,000s |
| 单日目标 | 总墙钟 ≤12 分钟，shared worker-seconds ≤7,000s |
| 单日 stretch | 总墙钟 ≤8 分钟 |
| 资源 | 0 OOM、0 swap、0 throttle、峰值内存 <80 GiB |

若只达到最低发布门槛，可合并结构性优化，但不得宣称完成全量提速目标。

### 4.2 不能用来证明成功的指标

- 只报告 CPU 利用率上升；
- 只报告 microbenchmark；
- 只报告小股票；
- 只报告压缩后的文件更小；
- 只报告单个 scorer；
- 只报告缓存命中但没有真实 scorer；
- 使用不同日期或不同 universe 与基线比较。

### 4.3 scorer 的独立门槛

参数冻结后必须建立第二条基线：

- computed specification 数量必须非零；
- 记录 scorer 各阶段和 cache hit/miss；
- 正式 scorer 优化不得用 `phase=train` 的 43m08s 作分母；
- scorer 优化前后分别做一次同输入、无 resume、独立 output root 的比较。

---

## 5. 实施任务

### Task 0：冻结基线、参考输出和性能样本

**Files:**

- Modify: `PLAN/单日真实性能测量_服务器执行说明.md`
- Modify: `scripts/single_day_benchmark.py`
- Test: `因子/algobench/tests/test_single_day_benchmark.py`
- Use: `因子/algobench/tests/_formal_pairing_reference.py`

**Step 1: 记录不可变基线身份**

在 benchmark result 中新增：

```python
{
    "baseline_revision": "...",
    "benchmark_date": "...",
    "phase": "train",
    "universe_hash": "...",
    "config_hash": "...",
    "registry_hash": "...",
    "scorer_registry_hash": "...",
}
```

**Step 2: 固定三类样本**

- 全市场单日：与 43m08s 同一日期；
- 重股票：至少 `000725`、`300059`、`000955`；
- 随机参考：现有 frozen reference 的多组小型生命周期。

真实重股票只通过正式 gateway 查询并驻留内存，不提交原始数据。

**Step 3: 保存允许落盘的比较摘要**

保存：

- artifact schema；
- 行数、dtype、null 计数；
- stable hash/fingerprint；
- phase timing；
- pair rejection funnel；
- cgroup CPU/memory/I/O。

不保存原始 L2 行。

**Step 4: 运行基线测试**

Run:

```bash
python -m pytest \
  lv2_snapshot_workspace/tests \
  因子/algobench/tests \
  -m "not slow" -q
```

Expected: 全部 PASS。

**Step 5: 提交**

```bash
git add PLAN/单日真实性能测量_服务器执行说明.md \
  scripts/single_day_benchmark.py \
  因子/algobench/tests/test_single_day_benchmark.py
git commit -m "test: freeze formal performance baseline"
```

---

### Task 1：把 shared 黑盒拆成可归因阶段

**Files:**

- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Modify: `scripts/single_day_benchmark.py`
- Test: `因子/algobench/tests/test_formal_engine.py`
- Test: `因子/algobench/tests/test_formal_panel_runner.py`
- Test: `因子/algobench/tests/test_single_day_benchmark.py`

**Step 1: 写 telemetry schema 测试**

要求每个股票日包含：

```text
event_window_prepare
event_prestate_build
lifecycle_build
pair_prepare
pair_window_enumeration
pair_overlap_lookup
pair_arrow_encode
pair_parquet_write
pair_replacement_id_collect
market_impacts_build
placebo_build
shared_artifact_build_total
```

并断言：

```python
sum(subphases) <= shared_artifact_build_total + timing_tolerance
```

**Step 2: 扩展 PairCandidateBuildStats**

新增至少：

```python
raw_pair_count: int
basic_rejected_count: int
segment_rejected_count: int
missing_segment_rejected_count: int
overlap_checked_count: int
accepted_pair_count: int
window_enumeration_seconds: float
overlap_lookup_seconds: float
arrow_encode_seconds: float
parquet_write_seconds: float
```

现有 `max_raw_pair_count` 受 250,000 batch bound 限制，不能代替总 raw pair 数。

**Step 3: 只加外层计时，不改变业务表达式**

所有计时使用 `time.perf_counter()`；计时器不得触发 DataFrame copy、遍历或额外 Parquet read。

**Step 4: 汇总到日级报告**

报告必须显示：

- 每阶段 sum/mean/p50/p95/max；
- top-20 慢股票；
- heavy stock 的输入 event/order/cancel/raw pair/accepted pair；
- raw-to-accepted ratio；
- I/O bytes 和 pressure。

**Step 5: 验证 telemetry 开销**

同一合成输入运行开/关 telemetry：

```text
开销 <= 2%
```

**Step 6: 提交**

```bash
git add 因子/algobench/src/algobench/formal_engine.py \
  因子/algobench/src/algobench/formal_pairing.py \
  因子/algobench/src/algobench/formal_panel.py \
  scripts/single_day_benchmark.py \
  因子/algobench/tests/test_formal_engine.py \
  因子/algobench/tests/test_formal_panel_runner.py \
  因子/algobench/tests/test_single_day_benchmark.py
git commit -m "perf: attribute shared artifact phases"
```

**Gate 1:**

必须先用真实单日确认最大阶段，再继续优化；若 pair build 不是最大阶段，仍可完成 Task 2 的确定性复杂度修复，但 Task 3 与 Task 4 的优先级应下调。

---

### Task 2：消除 `_overlap_from_csr()` 的重复全批扫描

**Files:**

- Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Test: `因子/algobench/tests/test_formal_pairing_columnar.py`
- Test: `因子/algobench/tests/test_formal_pairing.py`
- Reference: `因子/algobench/tests/_formal_pairing_reference.py`

**Step 1: 写失败的复杂分布测试**

覆盖：

- 一个 replacement 对应多个 cancel seq；
- 大量唯一 replacement；
- 没有 child event；
- cancel 恰好等于 child seq；
- trade/cancel 同序边界；
- 非单调输入经过 builder 后仍保持 canonical order。

预期结果继续与 `_formal_pairing_reference.py` 完全一致。

**Step 2: 建立复合 child-event lookup**

目标接口：

```python
@dataclass(frozen=True)
class _ChildEventLookup:
    keys: np.ndarray
    cumulative_consumed: np.ndarray
    cumulative_trade_count: np.ndarray

    def predecessor(
        self,
        replacement_positions: np.ndarray,
        cancel_seq: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray]:
        raise NotImplementedError
```

`keys` 使用固定 dtype：

```python
np.dtype([
    ("replacement_position", "<i8"),
    ("child_seq", "<i8"),
])
```

对整个 batch 构造 query key，执行一次 vectorized `searchsorted(..., side="right") - 1`，并检查返回 key 的 replacement position 与 query 相同。

**Step 3: 删除以下模式**

```python
for replacement in np.unique(positions):
    mask_positions = np.flatnonzero(positions == replacement)
```

新代码不得对每个唯一 replacement 重新扫描完整 `positions`。

**Step 4: 添加 microbenchmark**

测试规模至少：

```text
250,000 pairs
5,000 unique replacements
20,000 unique replacements
```

性能测试不进入普通单元测试默认路径，但脚本必须固定 seed 并输出 JSON。

**Step 5: 运行参考等价测试**

Run:

```bash
python -m pytest \
  因子/algobench/tests/test_formal_pairing.py \
  因子/algobench/tests/test_formal_pairing_columnar.py \
  因子/algobench/tests/test_pair_candidate_schema_migration.py -q
```

Expected: 全部 PASS，fingerprint 和 canonical rows 不变。

**Step 6: 提交**

```bash
git add 因子/algobench/src/algobench/formal_pairing.py \
  因子/algobench/tests/test_formal_pairing.py \
  因子/algobench/tests/test_formal_pairing_columnar.py
git commit -m "perf: vectorize child event overlap lookup"
```

---

### Task 3：在候选索引阶段提前应用合法性边界

**Files:**

- Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Test: `因子/algobench/tests/test_formal_pairing_columnar.py`
- Test: `因子/algobench/tests/test_formal_pairing.py`
- Reference: `因子/algobench/tests/_formal_pairing_reference.py`

**Step 1: 写 reference differential tests**

随机生成：

- B/S 双侧订单；
- 多 segment；
- 时间和 seq 非同步；
- cancel-first 与 replace-first；
- 窗口闭边界；
- missing segment；
- 同时命中 wall/event 两个边界。

逐 seed 比较新 builder 与 frozen reference 的完整 canonical frame。

**Step 2: 建立分组索引**

按以下 key 分组：

```text
side_code × segment_code
```

每组维护：

- 按 submit_seq 排序的位置；
- 按 submit_ts 排序的位置；
- canonical position。

**Step 3: 把必然条件移入窗口查询**

在产生 pair index 之前应用：

- replacement side == old side；
- replacement segment == cancel segment；
- replacement order != old order；
- replacement submit_seq > old submit_seq；
- replacement submit_ts >= old submit_ts；
- wall/event window 闭边界。

cancel-first/replace-first 中依赖 child event live/traded 的部分仍在 overlap 后判断。

**Step 4: 保持 canonical order**

任何新索引最终都必须恢复与 reference 一致的候选顺序；不得因为分组或排序改变 tie-break。

**Step 5: 验证 rejection funnel**

断言：

```text
raw_pair_count
  = early_rejected
  + overlap_checked_count

overlap_checked_count
  = overlap_rejected
  + accepted_pair_count
```

**Step 6: 重股票 gate**

三只重股票必须满足：

- accepted candidate rows 完全相同；
- raw pair count 显著下降，或 enumeration/overlap 时间至少下降 40%；
- 不增加 peak RSS 超过 20%。

**Step 7: 提交**

```bash
git add 因子/algobench/src/algobench/formal_pairing.py \
  因子/algobench/tests/test_formal_pairing.py \
  因子/algobench/tests/test_formal_pairing_columnar.py
git commit -m "perf: prune pair candidates before materialization"
```

---

### Task 4：删除候选文件的即时 Parquet 回读

**Files:**

- Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Test: `因子/algobench/tests/test_formal_pairing_columnar.py`
- Test: `因子/algobench/tests/test_formal_engine.py`

**Step 1: 写失败测试**

构建 PairCandidateStore 后 monkeypatch `ParquetFile.iter_batches` 为抛错，调用供 placebo 使用的 replacement ID 接口仍应成功。

**Step 2: builder 内维护 replacement bitmap**

以 lifecycle canonical position 为坐标：

```python
observed_replacement = np.zeros(order_count, dtype=np.bool_)
```

每个 accepted batch：

```python
observed_replacement[accepted_replacement_positions] = True
```

构建结束后转换为唯一 order IDs。

**Step 3: 将 build-time IDs 交给 placebo**

PairCandidateStore 可增加仅内存字段，或 builder 返回：

```python
PairCandidateBuildResult(
    store=store,
    replacement_order_ids=...,
)
```

不得为了兼容把 IDs 再写入每行 Parquet。

**Step 4: 保持 read-back store 兼容**

从磁盘读出的旧 PairCandidateStore 若外部确实调用
`replacement_order_ids()`，可以保留慢速 fallback；正式 build path 不得走 fallback。

**Step 5: 运行测试**

Run:

```bash
python -m pytest \
  因子/algobench/tests/test_formal_pairing_columnar.py \
  因子/algobench/tests/test_formal_engine.py \
  因子/algobench/tests/test_formal_placebo.py -q
```

Expected: 全部 PASS；正式 build path 的 `pair_replacement_id_collect` 不包含 Parquet read。

**Step 6: 提交**

```bash
git add 因子/algobench/src/algobench/formal_pairing.py \
  因子/algobench/src/algobench/formal_engine.py \
  因子/algobench/tests/test_formal_pairing_columnar.py \
  因子/algobench/tests/test_formal_engine.py
git commit -m "perf: retain replacement ids during pair build"
```

---

### Task 5：把 prestate 订单簿查询改成增量 depth index

**Files:**

- Modify: `因子/algobench/src/algobench/event_prestate.py`
- Optional Modify: `lv2_snapshot_workspace/src/snapshot/orderbook.py`
- Test: `因子/algobench/tests/test_event_prestate.py`
- Test: `lv2_snapshot_workspace/tests/test_orderbook.py`

**Step 1: 写订单簿 differential tests**

用随机 order/trade/cancel 流逐事件比较旧实现与新实现：

- best bid/ask；
- best bid/ask qty；
- top-5 price/qty；
- top-5 depth；
- total bid/ask depth；
- 空簿、清档、重复 partial reduction；
- M/U/L 类型。

**Step 2: 新增 `_DepthIndex`**

建议接口：

```python
class _DepthIndex:
    def add(self, side: int, price_position: int, delta: int) -> None:
        raise NotImplementedError

    def total(self, side: int) -> int:
        raise NotImplementedError

    def best(self, side: int) -> tuple[int | None, int]:
        raise NotImplementedError

    def top_n(self, side: int, n: int) -> tuple[np.ndarray, np.ndarray]:
        raise NotImplementedError
```

使用预扫描得到的 price coordinate：

- Fenwick tree 维护数量前缀和；
- active-level tree/bitset 维护下一个非零档；
- update 为 `O(log P)`；
- total 为 `O(1)`；
- best/top-N 为 `O(N log P)` 或更好。

**Step 3: 删除 evidence-event 级全量工作**

正式 prestate path 不得再执行：

```python
sorted(book.keys())
sum(book.values())
```

**Step 4: recent trade 改为增量计数**

deque 弹出旧 trade 时同步维护：

```python
recent_trade_count
recent_trade_qty
```

不得每个事件重新创建 `active_recent` list 并求和。

**Step 5: 保持输出 schema**

即使下游当前不消费 top-N list，第一轮仍生成完全相同的列和值；删除未消费列只能作为单独 schema 版本提案，不混入本任务。

**Step 6: 运行测试**

Run:

```bash
python -m pytest \
  因子/algobench/tests/test_event_prestate.py \
  lv2_snapshot_workspace/tests/test_orderbook.py -q
```

Expected: 全部 PASS，随机 differential test 逐事件一致。

**Step 7: 重股票 gate**

`event_prestate_build` 在三只重股票上至少下降 50%；若未达到，不继续修改公共 OrderBook，先用 profiler 查剩余成本。

**Step 8: 提交**

```bash
git add 因子/algobench/src/algobench/event_prestate.py \
  lv2_snapshot_workspace/src/snapshot/orderbook.py \
  因子/algobench/tests/test_event_prestate.py \
  lv2_snapshot_workspace/tests/test_orderbook.py
git commit -m "perf: maintain formal depth state incrementally"
```

---

### Task 6：一次标准化并共享 canonical event block

**Files:**

- Modify: `因子/lowlat/src/lowlat/events.py`
- Modify: `因子/algobench/src/algobench/event_windows.py`
- Modify: `因子/algobench/src/algobench/event_prestate.py`
- Modify: `因子/algobench/src/algobench/formal_lifecycle.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Test: `因子/algobench/tests/test_event_windows.py`
- Test: `因子/algobench/tests/test_event_prestate.py`
- Test: `因子/algobench/tests/test_formal_lifecycle.py`
- Test: `因子/algobench/tests/test_formal_engine.py`

**Step 1: 写调用次数测试**

对一个股票日运行 `build_shared_artifacts()`，断言：

```text
standardize_events == 1 次
稳定排序 == 1 次
```

**Step 2: 定义只读 canonical block**

```python
@dataclass(frozen=True)
class CanonicalEventBlock:
    frame: pd.DataFrame
    context_positions: np.ndarray
    evidence_positions: np.ndarray
    future_positions: np.ndarray
```

第一阶段允许继续以 DataFrame 为外部容器，但所有 dtype 转换、code normalization、时间解析和 stable sort 只发生一次。

**Step 3: windows 使用 view/index**

`split_event_windows()` 返回位置或只读视图；禁止为了给 prestate/lifecycle 各自使用而重复全表 copy+concat。

**Step 4: prestate/lifecycle 接受 canonical block**

保留旧 DataFrame API 作为测试/兼容入口，但 formal engine 生产路径只传 canonical block。

**Step 5: 不立即融合两个 replay**

先消除重复标准化和复制。只有 Task 1 显示 lifecycle 第二次 replay 仍占 shared 超过 10%，才实施单循环同时更新 prestate 和 ledger 的融合 replay。

**Step 6: 如触发融合 replay，使用双实现校验**

在至少一个版本周期内保留 reference replay，仅用于测试：

```python
old_prestate, old_lifecycle
new_prestate, new_lifecycle
```

逐列比较通过后才删除生产旧路径。

**Step 7: 运行测试**

Run:

```bash
python -m pytest \
  因子/algobench/tests/test_event_windows.py \
  因子/algobench/tests/test_event_prestate.py \
  因子/algobench/tests/test_formal_lifecycle.py \
  因子/algobench/tests/test_formal_engine.py -q
```

Expected: 全部 PASS。

**Step 8: 提交**

```bash
git add 因子/lowlat/src/lowlat/events.py \
  因子/algobench/src/algobench/event_windows.py \
  因子/algobench/src/algobench/event_prestate.py \
  因子/algobench/src/algobench/formal_lifecycle.py \
  因子/algobench/src/algobench/formal_engine.py \
  因子/algobench/tests/test_event_windows.py \
  因子/algobench/tests/test_event_prestate.py \
  因子/algobench/tests/test_formal_lifecycle.py \
  因子/algobench/tests/test_formal_engine.py
git commit -m "perf: share canonical events across formal replay"
```

---

### Task 7：将 impacts 和 placebo 的逐行 pandas 操作列式化

**Files:**

- Modify: `因子/algobench/src/algobench/formal_impacts.py`
- Modify: `因子/algobench/src/algobench/formal_placebo.py`
- Test: `因子/algobench/tests/test_formal_impacts.py`
- Test: `因子/algobench/tests/test_formal_placebo.py`

**Step 1: 写完整 frame equality tests**

比较：

- 行顺序；
- dtype/null；
- 所有数值列；
- attrs；
- placebo fingerprint。

**Step 2: vectorize market impacts**

用列数组替代循环内的 `unique.iloc[position]`：

- before/after 使用切片；
- delta、scaled strength、imbalance flip 使用 NumPy；
- rolling RMS 使用平方和的 rolling/prefix-sum；
- common-state validation 使用 vectorized group cardinality；
- 最后一次性组装 B/S 两侧输出。

正式 path 不得按事件创建 pandas Series。

**Step 3: vectorize placebo build**

- `order_state` 与 lifecycle 通过 order_id join/reindex；
- cancel-event sufficient values 从 child CSR/扁平表取得；
- state bucket 使用数组表达式；
- 一次性构建 columns，不逐订单 append dict。

**Step 4: Polars 仅做隔离 spike**

若 NumPy/pandas 列式版本仍不达标，可以在同一 frozen fixture 上实现 Polars 试验。只有同时满足以下条件才加入正式依赖：

```text
该阶段 wall time 至少下降 1.5×
完整输出完全等价
16 worker 下没有线程超额
总任务 wall time 至少下降 5%
```

**Step 5: 运行测试**

Run:

```bash
python -m pytest \
  因子/algobench/tests/test_formal_impacts.py \
  因子/algobench/tests/test_formal_placebo.py \
  因子/algobench/tests/test_formal_engine.py -q
```

Expected: 全部 PASS。

**Step 6: 提交**

```bash
git add 因子/algobench/src/algobench/formal_impacts.py \
  因子/algobench/src/algobench/formal_placebo.py \
  因子/algobench/tests/test_formal_impacts.py \
  因子/algobench/tests/test_formal_placebo.py
git commit -m "perf: columnarize formal impacts and placebo"
```

---

### Task 8：按 phase 和 active specification 延迟构建 artifact

**Files:**

- Create: `因子/algobench/src/algobench/formal_artifact_graph.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Modify: `scripts/run_formal_panel.py`
- Test: `因子/algobench/tests/test_formal_engine.py`
- Test: `因子/algobench/tests/test_formal_panel_runner.py`
- Test: `因子/algobench/tests/test_run_formal_panel.py`

**Step 1: 写依赖选择测试**

至少覆盖：

```text
train + 全部 pending:
  构建 prestate/lifecycle/pairs/placebo
  不构建 market_impacts
  不创建 AggregationContext

score + active impact scorer:
  构建 prestate/lifecycle/market_impacts

score + active pair scorer:
  构建 prestate/lifecycle/pairs

全部 static skip:
  只构建 phase 明确要求落盘的 artifact
```

**Step 2: 定义 artifact dependency graph**

示例：

```python
class Artifact(str, Enum):
    PRESTATE = "prestate"
    LIFECYCLE = "lifecycle"
    ORDER_PRESTATE = "order_prestate"
    PAIRS = "pairs"
    IMPACTS = "impacts"
    PLACEBO = "placebo"

DEPENDENCIES = {
    Artifact.LIFECYCLE: {Artifact.PRESTATE},
    Artifact.ORDER_PRESTATE: {Artifact.PRESTATE},
    Artifact.PAIRS: {Artifact.PRESTATE, Artifact.LIFECYCLE},
    Artifact.IMPACTS: {Artifact.PRESTATE},
    Artifact.PLACEBO: {Artifact.PRESTATE, Artifact.LIFECYCLE, Artifact.PAIRS},
}
```

**Step 3: specification 注册所需 artifact**

每个 scorer registration 显式声明 artifact requirements；禁止通过运行时捕获 `AttributeError` 猜依赖。

**Step 4: static skip 前移**

`pending_calibration`、未注册 scorer、已知 baseline blocked 等无需 events 的 skip reason 在构建 artifact 之前解析。

**Step 5: phase 明确声明落盘产物**

`train` 当前仍需 pair/placebo 用于后续校准，因此不能因为 scorer skipped 而跳过它们；但 market impacts、AggregationContext 等未消费对象必须跳过。

**Step 6: 暴露精确股票 canary CLI**

在 `scripts/run_formal_panel.py` 增加：

```text
--codes 000725,300059,000955
```

解析为去重、补足六位、仅含深市代码的 tuple，并传给现有
`run_formal_panel(..., codes=codes)` API。它只用于经过审计的 canary；
全市场正式任务仍省略该参数。

**Step 7: lazy memoization**

每个 artifact 每股票日最多构建一次；依赖图不可跨股票日缓存原始或可逆事件状态。

**Step 8: 验证**

Run:

```bash
python -m pytest \
  因子/algobench/tests/test_formal_engine.py \
  因子/algobench/tests/test_formal_panel_runner.py \
  因子/algobench/tests/test_run_formal_panel.py \
  因子/algobench/tests/test_formal_e2e_2x2.py -q
```

Expected: 全部 PASS；pending train fixture 中 `build_market_impacts` 调用次数为 0。

**Step 9: 提交**

```bash
git add 因子/algobench/src/algobench/formal_artifact_graph.py \
  因子/algobench/src/algobench/formal_engine.py \
  因子/algobench/src/algobench/formal_panel.py \
  scripts/run_formal_panel.py \
  因子/algobench/tests/test_formal_engine.py \
  因子/algobench/tests/test_formal_panel_runner.py \
  因子/algobench/tests/test_run_formal_panel.py
git commit -m "perf: build formal artifacts from explicit dependencies"
```

---

### Task 9：只在 I/O 证据成立时调整 Parquet 写入

**Files:**

- Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Modify: `scripts/single_day_benchmark.py`
- Test: `因子/algobench/tests/test_formal_pairing_columnar.py`
- Test: `因子/algobench/tests/test_single_day_benchmark.py`

**Entry condition:**

满足任意一项才执行：

- `pair_parquet_write` 占 shared 超过 15%；
- cgroup `io.pressure` 显著；
- 同目录 rename/footer validation 多次超过 2 秒；
- CPU 明显空闲且写盘阶段 worker 阻塞。

**Step 1: 分离 encode/compress/write/rename/footer 计时**

不得把所有写入成本继续合并为一个字段。

**Step 2: 在同一 derived artifact 上比较**

候选：

```text
zstd 当前配置
snappy
lz4
zstd 不同 level
```

必须比较：

- write wall；
- read wall；
- bytes；
- CPU；
- end-to-end 单日；
- row/fingerprint。

**Step 3: codec 选择门槛**

只有满足：

```text
单日 wall 至少下降 5%
或 pair write wall 至少下降 20%
输出体积不超过基线 1.5×
```

才改变默认 codec。

**Step 4: 检查并发写竞争**

比较 16 个 worker 直接写与受限写入并发。若限制写并发降低总墙钟才保留；禁止只因为单文件写得更快而牺牲整体吞吐。

**Step 5: 保持原子性**

staging 与 final 必须同文件系统；不得把跨文件系统 copy 冒充原子 rename。

**Step 6: 提交**

```bash
git add 因子/algobench/src/algobench/formal_pairing.py \
  因子/algobench/src/algobench/formal_panel.py \
  scripts/single_day_benchmark.py \
  因子/algobench/tests/test_formal_pairing_columnar.py \
  因子/algobench/tests/test_single_day_benchmark.py
git commit -m "perf: tune pair parquet writes from measured io"
```

---

### Task 10：达标前的条件编译化

**Files:**

- Conditional Modify: `因子/algobench/pyproject.toml`
- Conditional Create: `因子/algobench/src/algobench/_formal_kernels.py`
- Conditional Modify: `因子/algobench/src/algobench/event_prestate.py`
- Conditional Modify: `因子/algobench/src/algobench/formal_lifecycle.py`
- Conditional Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Test: `因子/algobench/tests/test_event_prestate.py`
- Test: `因子/algobench/tests/test_formal_lifecycle.py`
- Test: `因子/algobench/tests/test_formal_pairing_columnar.py`

**Entry condition:**

完成 Task 2–9 后，单日仍高于 20 分钟，并且 profiler 显示某个固定 dtype Python 循环占 shared 超过 15%。

**Step 1: 先转换为纯数组接口**

禁止把 pandas DataFrame、Series、Python dict 或 object array 直接传给 JIT 内核。

接口示例：

```python
def replay_kernel(
    etype: np.ndarray,
    seq: np.ndarray,
    ts_ns: np.ndarray,
    order_id: np.ndarray,
    bid_id: np.ndarray,
    ask_id: np.ndarray,
    side_code: np.ndarray,
    price_tick: np.ndarray,
    qty: np.ndarray,
) -> tuple[np.ndarray, ...]:
    raise NotImplementedError
```

**Step 2: 比较三种实现**

按成本从低到高：

1. NumPy/Numba `njit(cache=True, nogil=True)`；
2. Cython；
3. Rust/PyO3。

不同时引入多个生产实现。

**Step 3: 编译化门槛**

仅当：

```text
目标 kernel 至少 2×
单日总墙钟至少下降 10%
首次编译不进入正式每股票日路径
输出逐项等价
```

才保留新依赖。

**Step 4: 不默认启用 nested parallel**

外层已有 16 个进程，内核默认单线程；只有替换外层并行模型的独立实验才能使用 `parallel=True`。

**Step 5: 提交**

```bash
git add 因子/algobench/pyproject.toml \
  因子/algobench/src/algobench/_formal_kernels.py \
  因子/algobench/src/algobench/event_prestate.py \
  因子/algobench/src/algobench/formal_lifecycle.py \
  因子/algobench/src/algobench/formal_pairing.py \
  因子/algobench/tests/test_event_prestate.py \
  因子/algobench/tests/test_formal_lifecycle.py \
  因子/algobench/tests/test_formal_pairing_columnar.py
git commit -m "perf: compile measured formal kernel"
```

---

### Task 11：参数冻结后单独审计 scorer

**Files:**

- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/src/algobench/formal_scoring_workspace.py`
- Modify: `因子/algobench/src/algobench/formal_aggregation.py`
- Modify: `scripts/single_day_benchmark.py`
- Test: scorer、workspace、aggregation 对应测试

**Entry condition:**

frozen parameters 已就绪，单日 computed specification 数量非零。

**Step 1: 建立 scorer 基线**

记录：

```text
pair_batch_read
pair_column_derive
pair_component_score
matching
chain
cluster
response
aggregation
各 cache hit/miss
```

**Step 2: 只处理 top profiler hotspots**

重点检查：

- batch 内 `itertuples()`；
- `iterrows()`；
- `lifecycle.copy(deep=True)`；
- buy×sell 嵌套循环；
- 每 specification 重复构造 dict/set/index；
- cache value 的防御性深拷贝。

**Step 3: 保持 scorer 输出**

每个 specification 比较：

- order-level score；
- horizon anchor；
- aggregation count/qty/amount；
- diagnostic columns；
- skip/block reason。

**Step 4: 提交**

每个独立 scorer family 单独 commit，不做一个覆盖 64 个 specification 的巨型重写。

---

### Task 12：全链路 canary、发布与回滚

**Files:**

- Modify: `PLAN/单日真实性能测量_服务器执行说明.md`
- Modify: `scripts/run_single_day_benchmark.sh`
- Modify: `scripts/single_day_benchmark.py`
- Test: `因子/algobench/tests/test_single_day_benchmark.py`
- Test: `因子/algobench/tests/test_slow_real_pipeline.py`

**Step 1: 全测试**

Run:

```bash
python -m pytest \
  lv2_snapshot_workspace/tests \
  因子/lowlat/tests \
  因子/algobench/tests \
  -m "not slow" -q
```

Expected: 全部 PASS。

**Step 2: 三只重股票 canary**

Run:

```bash
python scripts/run_formal_panel.py \
  --start "<与基线相同的交易日>" \
  --end "<与基线相同的交易日>" \
  --phase train \
  --codes 000725,300059,000955 \
  --workers 4 \
  --compute-workers 16 \
  --compute-queue-depth 32 \
  --parser-threads 4 \
  --materialized-day-limit 2 \
  --worker-internal-threads 1 \
  --output-root "<新的独立重股票 canary 目录>"
```

使用 fresh output root、无 resume，并与基线 derived artifact 比较。

**Step 3: 单日全市场 canary**

Run:

```bash
export EXPECTED_REVISION="$(git rev-parse HEAD)"
export BENCHMARK_DATE="<与基线相同的交易日>"
export BENCHMARK_BASE="<新的绝对 benchmark 目录>"
bash scripts/run_single_day_benchmark.sh
```

Expected:

- result status success；
- universe/config/registry hash 与基线相同；
- schema/row/fingerprint equality 全部 PASS；
- 总墙钟不高于 20 分钟；
- peak memory <80 GiB；
- swap/OOM/throttle 为 0。

**Step 4: 双日 canary**

验证：

- 双日预取仍工作；
- 抽取可与计算重叠；
- 日期间无 artifact/cache 污染；
- 每日输出独立、完整。

**Step 5: 五日 canary**

选取包含：

- 普通日；
- 高成交日；
- universe 变化日；
- 至少一个重股票极端日。

验证 p95 和长尾，而不只看均值。

**Step 6: scorer canary**

冻结参数后另建 output root，要求 computed > 0；不得复用 train-only 性能结论。

**Step 7: 回滚条件**

满足任意一项立即回滚对应 task：

- 任意 edge/order/fingerprint 差异；
- 任意因果窗口差异；
- 增加 L2 查询；
- 新增原始事件落盘；
- 峰值内存 ≥80 GiB；
- 出现 swap/OOM/throttle；
- 单日 wall 回退超过 5%；
- 重股票改善但全市场总体变慢；
- 需要关闭校验才能达到性能数字。

**Step 8: 最终提交**

```bash
git add PLAN/单日真实性能测量_服务器执行说明.md \
  scripts/run_single_day_benchmark.sh \
  scripts/single_day_benchmark.py \
  因子/algobench/tests/test_single_day_benchmark.py \
  因子/algobench/tests/test_slow_real_pipeline.py
git commit -m "docs: publish formal acceleration evidence"
```

---

## 6. 决策门

### Gate A：Task 1 后的真实归因

| 结果 | 决策 |
| --- | --- |
| pair build > shared 50% | 优先 Task 2–4 |
| prestate > shared 30% | 优先 Task 5–6 |
| impacts/placebo > shared 20% | 优先 Task 7–8 |
| Parquet write/I/O wait > shared 15% | 进入 Task 9 |
| Python typed loop 在结构优化后仍 >15% | 进入 Task 10 |

### Gate B：Task 2–8 后的端到端结果

| 单日结果 | 决策 |
| --- | --- |
| ≤12 分钟 | 不引入 Numba/Polars，进入 scorer 基线 |
| 12–20 分钟 | 根据 profiler 决定 Task 9 或 10 |
| >20 分钟 | 不扩 worker；重新检查算法复杂度和未拆分热点 |

### Gate C：研究语义变更

以下提案不属于本实施计划，必须由 mentor 单独批准：

- 只用分层样本做 calibration；
- 正式生产不落完整 pair candidates；
- 只保留 top-k/local-best edges；
- 缩短 candidate window；
- 改变 placebo state bucket；
- 删除现有 artifact 列；
- 改变压缩之外的 Parquet 物理 schema 版本。

---

## 7. 预期收益模型

以当前数据粗略估算：

```text
总墙钟              43.13 分钟
抽取                 5.78 分钟
计算                36.77 分钟
shared 约            33.57 分钟
其他计算/收尾约       3.78 分钟
```

若 shared：

| shared 提速 | 粗略单日墙钟 |
| ---: | ---: |
| 2× | 约 26 分钟 |
| 5× | 约 16 分钟 |
| 10× | 约 13 分钟 |

因此：

- 单独替换 pandas group-by 不足以达到目标；
- Task 2、3、5 是数量级收益的主要候选；
- Task 4、6、8 用于消除确定性重复工作；
- Task 7、9 是次级但可能重要的常数项；
- Task 10 只负责结构优化后的最后热点。

多日生产中抽取可以与计算重叠，所以吞吐可能优于单日算术；但参数冻结后的 scorer 会增加此前未测量的工作，不能用本表替代正式预测。

---

## 8. 完成定义

本计划只有在以下条件全部满足时才算完成：

1. shared 内部耗时有稳定、低开销、可归因 telemetry；
2. candidate overlap 不再按唯一 replacement 重复扫描整批；
3. candidate window 在物化前应用 side/segment/因果边界；
4. 正式 build path 不再回读刚写完的 replacement ID 列；
5. prestate 不再逐事件全量排序价格档和求和全部深度；
6. canonical events 不再被重复标准化和稳定排序；
7. train phase 不再构建未消费的 market impacts；
8. 所有 reference、schema、fingerprint、因果和存储测试通过；
9. 同日期全市场单日墙钟 ≤20 分钟，目标 ≤12 分钟；
10. 参数冻结后完成独立 scorer benchmark；
11. 双日和五日 canary 无资源、正确性或长尾回退；
12. 性能证据可由 fresh output root、无 resume 命令复现。

未满足第 8 项时，无论性能提高多少都不得合并；未满足第 9 项时，只能称为阶段性优化，不能称为全市场全日期可扩展问题已解决。
