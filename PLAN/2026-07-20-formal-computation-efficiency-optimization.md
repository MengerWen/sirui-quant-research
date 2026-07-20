# 基于原“单日计算测试”的正式因子计算提速实施计划

> 日期：2026-07-20  
> 代码基线：`079c3d9de073179f2d8b78c8ccb5104efed984be`  
> 基线提交：`perf: externalize exact pair calibration`  
> 性质：性能实施 PLAN

## 1. 当前单日计算实际在做什么

### 1.1 日级读取

`run_formal_panel()` 为一个交易日创建一个 `QueryPlan`。

`QueryPlan.specs()` 默认请求：

- `order`；
- `trade`；
- `cancel`。

`load_raw_day()` 对三张表分别执行整日查询，将结果按股票代码组织为
Pandas DataFrame。当前日志显示 2020-01-02 的三张表读取约为：

```text
order   36,170,240 rows    2.70 min
trade   23,694,346 rows    2.14 min
cancel   8,419,273 rows    0.59 min
```

整表读取合计约 5.4 分钟。

### 1.2 股票级调度

`DailyScheduler` 将日级内存数据按股票切成 `CodeDayInput`，
再提交给 `ProcessPoolExecutor`。

`079c3d9` 已经具备一个重要性质：

- 计算进程池在 `DailyScheduler.run()` 开头创建一次；
- 同一次 panel run 的所有日期共享这个进程池；
- 不是每天重新创建 worker。

当前的问题是：

- 单日脚本只配置了 8 个 compute workers；
- 同时在途任务上限也只有 8；
- 股票按代码顺序提交，重股票可能集中留到末尾；
- 父进程切片、序列化、提交任务时，worker 可能等不到下一份工作；
- 每只股票耗时差异很大，尾部容易只剩少数慢股票；
- 日志中的平均 CPU 只有约 4～6 核，远低于可用的 16 核。

### 1.3 每只股票的计算

`FormalPanelConsumer.__call__()` 当前顺序是：

1. 校验 order/trade/cancel 股票代码；
2. `events_from_tables()` 转换事件；
3. 加载该股票的历史 baseline；
4. 调用 `FormalFactorEngine.run_stock_day()`；
5. 原样执行 `build_shared_artifacts()`；
6. 对已冻结参数的规格运行 scorer；
7. 对 score 做 count/qty/amount aggregation；
8. 将 pair staging 文件原子移动到正式 pair 路径；
9. 写 placebo sufficient；
10. 将股票级结果返回父进程；
11. 父进程汇总并写单日 panel 和 telemetry。

当前 `factor_seconds` 把步骤 3～9 混在一起，不能说明慢在哪里。

### 1.4 pending calibration 对性能判断的影响

如果一个 specification 仍含 `pending_calibration`，
`FormalFactorEngine.run_stock_day()` 会跳过对应 scorer。

这意味着：

- 当前用于生成 calibration 输入的单日运行，主要耗时可能在
  现有 shared-artifact build 与 pair/placebo 输出；
- scorer cache、chain cache 和 aggregation cache 在参数冻结后才会
  展现主要收益；
- 如果新的分阶段计时显示绝大部分时间仍在冻结的
  `shared_artifact_build_total` 中，本计划不能假装已经解决该部分；
- 在用户禁止修改 lifecycle 相关代码的边界下，应如实报告剩余瓶颈，
  而不是偷偷恢复 lifecycle 落盘或重写 lifecycle。

## 2. lifecycle 隔离边界

### 2.1 禁止修改的文件

本计划实施时，不得修改：

```text
因子/algobench/src/algobench/event_prestate.py
因子/algobench/src/algobench/formal_lifecycle.py
因子/algobench/src/algobench/formal_impacts.py
因子/algobench/src/algobench/formal_placebo.py
因子/algobench/src/algobench/orderbook.py
```

如果实际文件名与上述列表略有差异，以负责以下行为的模块为准：

- event pre-state 构建；
- lifecycle 回放；
- FIFO/订单簿更新；
- market impact 构建；
- placebo sufficient 构建。

### 2.2 禁止改变的函数

下列函数的输入、输出和实现保持 `079c3d9` 原样：

```text
build_event_prestate()
build_formal_lifecycle()
build_market_impacts()
build_placebo_sufficient()
build_shared_artifacts()
```

尤其禁止：

- `CanonicalEventBatch`；
- pre-state 与 lifecycle 融合回放；
- 增量订单簿改造；
- lifecycle 查询缩减；
- lifecycle 跨任务缓存；
- lifecycle 文件持久化；
- lifecycle hash、manifest 或 bundle；
- 为了性能测试重建五年 lifecycle。

### 2.3 允许的观察边界

调用方可以计量一次完整 `build_shared_artifacts()` 的墙钟时间，
字段名固定为：

```text
shared_artifact_build_total
```

它只把现有函数视为黑盒，不拆出 `prestate_seconds`、
`lifecycle_seconds`、`impact_seconds` 或 `placebo_build_seconds`，
以免性能代码重新侵入 lifecycle 构建链。

之前 PLAN 中拟议的 lifecycle 内部分阶段计时也随本次边界调整删除。

## 3. 本轮真正实施的优化

### 3.1 固定资源配置，不做内存动态准入

服务器生产配置提前写死为：

```text
SIRUI_CPU_QUOTA=16
compute_workers=16
compute_queue_depth=32
extract_workers=2
parser_threads_per_stream=4
materialized_day_limit=2
worker_internal_threads=1
```

解释：

- 16 个 compute workers 对应 IT 分配的最多 16 核；
- 32 个在途任务为 16 个 worker 提供固定两层队列；
- 两个 extract workers 用于多日时最多预取两个日期；
- 每个 Doris Arrow parser 使用 4 个线程；
- 最多同时保留两个已物化交易日；
- worker 内 BLAS/OpenMP/NumExpr 线程固定为 1，避免 16 个进程各自再开线程；
- 所有值均在启动前确定；
- 不根据实时 RSS、股票大小或 CPU 使用率动态改变 worker 数；
- 不实现“按内存动态准入”。

对单日测试而言，`materialized_day_limit=2` 不会凭空产生第二个日期，
所以观察到的 resident day 仍为 1。它的作用是未来多日运行时允许固定
双缓冲，不是单日提速手段。

### 3.2 固定队列深度

当前 `_consume_day()` 将：

```python
max_pending = compute_workers
```

改为显式配置：

```python
max_pending = compute_queue_depth
```

队列深度固定为 32。

它解决的是父进程切片、pickle、提交和 worker 取任务之间没有缓冲的问题。
它不是内存动态调度器，不会根据运行状态改变。

### 3.3 重股票优先

一个交易日读入后，已经可以得到每只股票：

```text
order rows + trade rows + cancel rows
```

提交前按 `input_rows` 从大到小排序，代码作为稳定 tie-breaker：

```python
(-input_rows, code)
```

这样重股票尽早进入 16 个 worker，轻股票用于填充尾部，
减少最后只剩三五只慢股票导致大量 CPU 空闲的情况。

该排序只改变执行顺序，不改变：

- 每只股票的输入行；
- 事件排序；
- 输出股票顺序；
- panel 最终按 date/code 的稳定排序；
- 任意因子数值。

### 3.4 固定双日预取

当前 scheduler 只有在一个交易日完全消费结束后才提交下一个日期的读取。
即使把 `materialized_day_limit` 改成 2，也不会自动形成计算/读取重叠。

需要把 scheduler 改为固定双缓冲：

```text
Day D   compute
Day D+1 extract
```

规则：

- 最多两个 `_MaterializedDay`；
- 不允许第三个日期进入内存；
- 进程池仍然只创建一次；
- 日期 D 的结果仍按原顺序提交到最终 manifest；
- 单日运行逻辑不变；
- 不做动态 materialized-day 调整。

### 3.5 历史 baseline 建立股票索引

当前 `_load_hist_baseline_day()` 已通过 `lru_cache` 做到了：

```text
每个长生命周期 worker、每个 effective date、每种 baseline 文件只读一次
```

这个已有能力保留，不重复实现。

真正的浪费在 `load_hist_baseline_bundle()`：

```python
frame["code"].astype(str).str.zfill(6).eq(stock)
```

每只股票都会对同一份日级 baseline 全表扫描一次。

改为日文件读入时一次性建立：

```text
effective_date
  └── kind
      └── code -> row positions / stock DataFrame
```

之后股票查询为字典或索引定位。

索引只存在于 worker 内存中：

- 不落盘；
- 不新增 manifest；
- 不跨 effective date 复用；
- 不改变 baseline 的有效日期和防前视校验。

### 3.6 PairCandidateStore 的 Arrow 直接读取

当前 v2 `PairCandidateStore.iter_record_batches()` 即使只请求物理列，
也执行：

```text
Parquet RecordBatch
    → Pandas
    → 选择/派生列
    → Arrow RecordBatch
    → scorer 再转 Pandas/NumPy
```

改为两条明确路径：

```text
v2 物理列：
Parquet RecordBatch → Arrow column projection → scorer

确实需要派生列：
Parquet RecordBatch → NumPy/Arrow 派生 → scorer
```

v1 compatibility path 保持原实现。

fast path 只改 pair 文件的读取和列派生，不修改：

- `build_pair_candidate_store()`；
- candidate window；
- candidate 合法性；
- pair 文件 schema；
- pair 文件写入；
- lifecycle；
- pre-state；
- matching 语义。

### 3.7 股票日级 ScoringWorkspace

当前多个 scorer 会重复调用：

```text
_iter_scored_pair_edges()
_collect_local_best_pair_edges()
_chain_artifact()
_evidence_chain_artifact()
_aggressive_cluster_artifact()
```

参数冻结后，不同 specification 可能共享相同 pair component、
相同 matching、相同 chain 或相同 cluster。

为每个 stock-day 创建一个仅存在于本次
`FormalFactorEngine.run_stock_day()` 内的 `ScoringWorkspace`。

生命周期：

```text
进入该股票 scorer 循环时创建
        ↓
所有 specification 共享
        ↓
股票任务结束立即释放
```

它不跨股票、不跨日期、不落盘，也不缓存 lifecycle 构建结果。

#### Pair score cache key

key 必须包含实际影响 pair score 的全部字段：

```text
sequence
theta_wall_seconds
theta_events
theta_qty
theta_price
p
w_t
w_q
w_p
quantity_component
include_price
```

#### Matching cache key

```text
pair_score_key
matching
transform_identity
```

#### Chain cache key

```text
matching_key
chain_variant
chain_parameter_signature
```

`chain_variant` 至少区分：

```text
standard
evidence_window
```

#### Cluster cache key

包含 aggressive cluster 真正使用的：

```text
theta_wall_seconds
theta_events
theta_qty
p
c_group
c_depth
c_x
```

#### Scorer output cache key

同一 `base_logic + 完整 ScoreParameters + scorer variant`
只计算一次 raw score vector。

cache value 不得被 scorer 原地修改。需要变换时：

- 使用只读 NumPy array；或
- 明确 copy 调用方会修改的窄列；
- 不对整个 pair/lifecycle DataFrame 做防御性深拷贝。

### 3.8 AggregationContext

当前代码已经在一次 `aggregate_order_scores()` 调用中同时算出：

- count；
- qty；
- amount。

因此本计划不会再声称要把三种 aggregation “从三遍改成一遍”；
这件事在 `079c3d9` 已经完成。

当前仍可消除的是每个 specification 都会：

- `artifacts.lifecycle.copy()`；
- 重复转换 order_id；
- 重复构造 qty；
- 重复构造 price；
- 重复构造 count/qty/amount eligibility mask；
- 重复 map score；
- 重复计算固定 window denominator。

为每个 stock-day 建立一次 `AggregationContext`：

```text
order_id
submit_qty
amount_weight
count_base_mask
qty_base_mask
amount_base_mask
lifecycle_quality_mask
window_count
window_qty
window_amount
```

每个 scorer 只提供：

```text
score vector
horizon observable mask
```

随后一次向量化 reduce 同时返回 count/qty/amount 和 diagnostics。

如果两个 specification 的 raw score 和 horizon signature 完全相同，
可以直接复用同一 aggregation result。

此任务不修改 lifecycle DataFrame 的生成，也不把 lifecycle 保存下来。

### 3.9 Label 使用 trade-only QueryPlan

`FormalLabelPriceConsumer` 实际只读取：

```python
item.trade
```

它不使用：

```python
item.order
item.cancel
```

给 `QueryPlan` 增加显式 `tables` 投影：

```python
QueryPlan.create(
    date,
    codes,
    tables=("trade",),
)
```

默认值仍为：

```python
("order", "trade", "cancel")
```

所以：

- formal panel 的三表读取完全不变；
- 原单日因子流程完全不变；
- label 任务只请求 trade；
- 未请求的 order/cancel 在 `RawDaySlice` 中表现为空表；
- 查询 telemetry 明确记录 planned tables；
- 不存在 label 任务无意触发三表查询的可能。

这项优化与 lifecycle 无关。

## 4. 分阶段计时

### 4.1 原则

删除 `factor_seconds` 作为唯一性能解释字段。

为兼容旧 manifest，可以暂时保留：

```text
factor_seconds = 各阶段墙钟时间总和
```

但监控、报告和后续分析不得再把它当成单一“因子计算时间”。

本计划不设硬性耗时验收线。所有时间、CPU 和吞吐由用户肉眼观察。

### 4.2 股票级阶段

每个 stock-day 返回：

```text
input_validation
event_conversion
baseline_lookup
shared_artifact_build_total
baseline_validation
scorer_total
aggregation_total
pair_finalize_write
placebo_write
worker_total
```

其中：

- `shared_artifact_build_total` 是冻结黑盒；
- 不增加 lifecycle 内部计时；
- `pair_finalize_write` 当前通常是 staging 文件原子移动和校验；
- `placebo_write` 是已有 sufficient 文件写入；
- `worker_total` 包含少量 Python 调度开销。

### 4.3 调度级阶段

每个任务记录：

```text
parent_slice
submit_pickle
queue_wait
worker_execution
result_return
```

如果 `ProcessPoolExecutor` 无法可靠单独测量 pickle，
则使用不会误导的合并字段：

```text
parent_prepare_and_submit
queue_wait
worker_execution
parent_receive
```

不得用猜测值填充。

### 4.4 scorer 子阶段

stock-day 汇总：

```text
pair_batch_read
pair_column_derive
pair_score
local_best
chain
cluster
response
other_scorer
aggregation
```

这些计时只覆盖 scorer 消费已有内存/临时 pair store 的阶段，
不覆盖 pair candidate builder。

### 4.5 cache 计数

同时记录：

```text
pair_score_cache_hit
pair_score_cache_miss
matching_cache_hit
matching_cache_miss
chain_cache_hit
chain_cache_miss
cluster_cache_hit
cluster_cache_miss
scorer_output_cache_hit
scorer_output_cache_miss
aggregation_cache_hit
aggregation_cache_miss
```

计数的目的不是设阈值，而是让用户确认缓存是否真的被复用。

### 4.6 日级汇总

对每个阶段输出：

```text
sum
mean
p50
p90
p95
max
top_slow_stocks
```

并在单日 benchmark 进度页同时展示：

```text
compute worker 数
固定队列深度
当前在途任务数
当前忙 worker 数
CPU 最近 10 秒
股票吞吐
阶段累计
```

## 5. 实施任务

### Task 0：固定回退基线和禁改边界

**检查：**

```bash
git rev-parse HEAD
git status --short
git diff --stat 079c3d9de073179f2d8b78c8ccb5104efed984be --
```

开始实施前记录第 2.1 节禁改文件的 blob hash。

每个性能提交后再次检查这些 hash。

这只是正确性保护，不是性能验收。

### Task 1：先实现不误导的性能 telemetry

**修改：**

```text
因子/algobench/src/algobench/formal_panel.py
因子/algobench/src/algobench/formal_engine.py
lv2_snapshot_workspace/src/snapshot/scheduler.py
scripts/single_day_benchmark.py
```

**测试：**

```text
因子/algobench/tests/test_formal_panel_runner.py
因子/algobench/tests/test_formal_engine.py
lv2_snapshot_workspace/tests/test_scheduler.py
因子/algobench/tests/test_single_day_benchmark.py
```

步骤：

1. 定义 stock-day phase payload；
2. 在 consumer 外层记录 validation、event conversion、baseline、write；
3. 在 engine 中只包裹完整 `build_shared_artifacts()` 调用；
4. 在 scorer 循环外记录 scorer 和 aggregation；
5. scheduler 增加可验证的 queue/worker 时间；
6. benchmark 页面读取新字段；
7. 旧 `factor_seconds` 仅作兼容总和；
8. 不修改 `build_shared_artifacts()` 本身。

### Task 2：固定 16 核生产配置和 32 任务队列

**修改：**

```text
lv2_snapshot_workspace/src/snapshot/scheduler.py
scripts/run_formal_panel.py
scripts/run_single_day_benchmark.sh
scripts/server-env.sh
```

**测试：**

```text
lv2_snapshot_workspace/tests/test_scheduler.py
因子/algobench/tests/test_run_formal_panel.py
因子/algobench/tests/test_single_day_benchmark.py
因子/algobench/tests/test_runbook_execution_policy.py
```

步骤：

1. `SchedulerSettings` 增加 `compute_queue_depth`；
2. 固定生产 profile；
3. compute workers 改为 16；
4. queue depth 改为 32；
5. worker 内线程环境变量固定为 1；
6. CLI 和 telemetry 打印最终采用的固定值；
7. 拒绝 queue depth 小于 worker 数的配置错误；
8. 不增加动态资源算法。

### Task 3：重股票优先和固定双日预取

**修改：**

```text
lv2_snapshot_workspace/src/snapshot/scheduler.py
```

**测试：**

```text
lv2_snapshot_workspace/tests/test_scheduler.py
```

步骤：

1. stock-day input 按总行数降序；
2. 相同行数按 code 稳定排序；
3. 输出任务记录仍按 date/code/consumer 排序；
4. scheduler 固定最多预取两个日期；
5. 第二天读取可以与第一天计算重叠；
6. 确认同一次 run 仍只创建一个 compute pool；
7. 单日期时 materialized day 仍为 1；
8. 异常日期释放 permit，不泄漏已物化日。

### Task 4：baseline 股票索引

**修改：**

```text
因子/algobench/src/algobench/historical_baselines.py
```

**测试：**

```text
因子/algobench/tests/test_build_hist_baselines.py
因子/algobench/tests/test_formal_engine.py
```

步骤：

1. 保留 effective-date 文件级 LRU；
2. 文件读入后一次规范化 code；
3. 建立 kind/code 索引；
4. 股票查询不再执行日表布尔全扫；
5. 保留 `version_date < current_date`；
6. 缺失 baseline 仍按原逻辑 blocked，不填零；
7. 增加 baseline lookup 计时。

### Task 5：PairCandidateStore Arrow fast path

**修改：**

```text
因子/algobench/src/algobench/formal_pairing.py
```

**测试：**

```text
因子/algobench/tests/test_formal_pairing.py
因子/algobench/tests/test_formal_pairing_columnar.py
因子/algobench/tests/test_pair_candidate_schema_migration.py
```

步骤：

1. v2 物理列请求直接返回 Arrow batch；
2. metadata 常量用 Arrow scalar/array 补齐；
3. 派生列优先用 Arrow/NumPy；
4. 只有兼容 API 明确要求 DataFrame 时才转 Pandas；
5. v1 fallback 保持；
6. candidate 行顺序、dtype、null 和 fingerprint 不变；
7. builder、writer 和 schema 不变。

### Task 6：实现 stock-day ScoringWorkspace

**创建：**

```text
因子/algobench/src/algobench/formal_scoring_workspace.py
```

**修改：**

```text
因子/algobench/src/algobench/formal_engine.py
因子/algobench/src/algobench/formal_scorers.py
```

**测试：**

```text
因子/algobench/tests/test_formal_scorers.py
因子/algobench/tests/test_formal_chain_scorers.py
因子/algobench/tests/test_formal_layer2_scorers.py
因子/algobench/tests/test_formal_response_scorers.py
因子/algobench/tests/test_formal_engine.py
```

步骤：

1. 先写 cache key 单元测试；
2. 创建每股票一次的 workspace；
3. 接入 pair score cache；
4. 接入 local-best/matching cache；
5. 接入 standard/evidence chain cache；
6. 接入 aggressive cluster cache；
7. 接入 response/scorer output cache；
8. 增加 hit/miss 和各 scorer phase 计时；
9. stock-day 返回后清空引用；
10. 不将 workspace 写到磁盘。

### Task 7：实现 AggregationContext

**修改：**

```text
因子/algobench/src/algobench/formal_aggregation.py
因子/algobench/src/algobench/formal_engine.py
因子/algobench/src/algobench/formal_scoring_workspace.py
```

**测试：**

```text
因子/algobench/tests/test_formal_aggregation.py
因子/algobench/tests/test_formal_engine.py
因子/algobench/tests/test_formal_e2e_2x2.py
```

步骤：

1. 从现有 DataFrame API 冻结参考输出；
2. 建立只读 NumPy aggregation context；
3. 固定 masks、weights 和 window denominators 只算一次；
4. score/horizon 输入一次同时生成三种 aggregation；
5. 相同 score+horizon 复用 aggregation result；
6. 保留 coverage、right-censor 和 NaN 语义；
7. 旧 `aggregate_order_scores()` 保留为兼容入口。

### Task 8：label trade-only 查询

**修改：**

```text
lv2_snapshot_workspace/src/snapshot/query_plan.py
因子/algobench/src/algobench/formal_label_pipeline.py
```

`QueryPlan`、`RawDaySlice` 和 `load_raw_day` 当前位于同一模块，
不得为 trade-only 投影复制出第二套 QueryPlan。

**测试：**

```text
lv2_snapshot_workspace/tests/test_query_plan.py
lv2_snapshot_workspace/tests/test_scheduler.py
因子/algobench/tests/test_formal_label_pipeline.py
因子/algobench/tests/test_formal_panel_runner.py
```

步骤：

1. `QueryPlan` 增加 tables 字段；
2. 默认三表；
3. label 显式 trade-only；
4. `RawDaySlice.for_code()` 对未请求表返回 schema 正确的空表；
5. label query telemetry 只出现 trade；
6. formal panel query telemetry 仍出现三表；
7. 不修改 formal panel 的查询范围。

### Task 9：更新单日观察报告

**修改：**

```text
scripts/single_day_benchmark.py
scripts/run_single_day_benchmark.sh
PLAN/单日真实性能测量_服务器执行说明.md
```

报告增加：

- 固定资源配置；
- 队列深度和峰值在途数；
- 忙 worker 数；
- stock-day 各阶段分布；
- cache hit/miss；
- top 慢股票及其阶段；
- 日级 extraction/compute/write 时间；
- pending calibration specification 数；
- computed/skipped specification 数。

用户按报告肉眼判断效果。

不写：

- “必须小于多少分钟”；
- “CPU 必须高于多少”；
- “吞吐必须达到多少”；
- 自动判定 pass/fail 的性能阈值；
- 五年全量性能验收作业。

## 6. 正确性检查

这里的检查用于防止性能优化改坏数值，不是性能验收标准。

### 6.1 数值不变

对固定合成数据和已有小样本比较：

```text
formal columns
diagnostic columns
pair candidate rows/order/dtype/null
scorer score by order_id
count/qty/amount aggregation
coverage
right-censored count
factor status/reason
```

### 6.2 查询范围

检查：

```text
formal panel = order + trade + cancel
formal label = trade only
```

### 6.3 调度不改变结果

比较 code 顺序提交和 LPT 顺序提交的最终：

```text
panel 按 date/code 排序后一致
任务数一致
no-data 股票一致
错误传播一致
输出路径一致
```

### 6.4 lifecycle 文件未改变

比较 Task 0 记录的禁改文件 blob hash。

如果 hash 发生变化，停止该提交并检查，不以“只是性能重构”为理由接受。

## 7. 测试命令

先运行定向测试：

```bash
pytest -q \
  lv2_snapshot_workspace/tests/test_query_plan.py \
  lv2_snapshot_workspace/tests/test_scheduler.py \
  因子/algobench/tests/test_formal_pairing.py \
  因子/algobench/tests/test_formal_pairing_columnar.py \
  因子/algobench/tests/test_build_hist_baselines.py \
  因子/algobench/tests/test_formal_aggregation.py \
  因子/algobench/tests/test_formal_scorers.py \
  因子/algobench/tests/test_formal_engine.py \
  因子/algobench/tests/test_formal_label_pipeline.py \
  因子/algobench/tests/test_formal_panel_runner.py \
  因子/algobench/tests/test_single_day_benchmark.py
```

随后运行项目已有相关回归测试。

完成单元和回归测试后，只运行用户指定日期的单日真实测试，
不自动扩展到五年。

## 8. 单日测试的解释方式

新版报告出来后，按以下顺序看：

1. 先看三张表读取时间；
2. 再看 16 个 worker 是否持续有任务；
3. 看 queue wait 和 parent prepare/submit；
4. 看 `shared_artifact_build_total`；
5. 看 scorer 与 aggregation；
6. 看 pair/placebo write；
7. 看尾部是否被少数重股票拖住；
8. 看参数是否仍为 pending calibration。

可能出现三种结论：

### 情况 A：CPU 利用率明显改善，总时长下降

说明固定 16 workers、32 队列和 LPT 有效。

### 情况 B：参数冻结后 scorer 很慢

查看 pair/chain/cluster/scorer cache hit/miss，
继续修正 cache key 或重复扫描点。

### 情况 C：大部分时间落在 shared_artifact_build_total

这表示主要瓶颈位于本计划明确冻结的黑盒中。

此时实施者只能向用户报告：

- 哪些股票最慢；
- 黑盒总耗时占比；
- 调度是否已经吃满 16 核；
- scorer/write 是否已不是主要问题。

不得自行：

- 恢复 lifecycle 落盘；
- 恢复 bundle/manifest；
- 改 lifecycle；
- 改 pre-state；
- 改订单簿；
- 另跑五年 lifecycle。

是否另立 lifecycle 正确性修复或性能计划，必须由用户单独决定。
