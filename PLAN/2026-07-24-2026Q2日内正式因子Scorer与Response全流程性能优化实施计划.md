# 2026Q2 日内正式因子 Scorer 与 Response 全流程性能优化 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.
>
> **给实施 Codex：** 必须在独立 worktree 中使用 `executing-plans` 技能逐任务实施。每个任务必须先完成相应的结构/回归检查、确认失败原因、完成最小实现、运行指定测试并独立提交。任何真实样本 exactness、schema、inventory、calibration handoff、错误持久化或资源检查失败时必须暂停。不得在完整单日中跳过重股票，不得通过缩小正式研究范围、改变数学定义或关闭正式因子换取速度。完成少量真实小/中股票旧新算法比较，以及新算法完整 2026-04-01 单日验收后，必须等待用户明确批准，才能启动 2026Q2 三个月正式运行。

**Goal:** 在不改变 2026Q2 日内正式研究的因子数学定义、冻结参数、候选边语义、study exclusions、输出 schema 和校准 handoff 的前提下，消除 response/scorer 的重复 Python 扫描与隐藏错误；用少量真实小股票和中等股票证明旧新算法结果一致，再只用新算法跑完整 2026-04-01，取得真实完成时间、CPU、内存和阶段占用证据。

**Architecture:** 保留现有 bounded extraction、fused replay、stream pair generation、零全量 pair 落盘、在线 reducer、按日原子提交和 calibration handoff。新增每股票只构造一次的列式 `ResponseStockContext`，按真正影响 response 结果的参数和规则生成 `ResponseReductionPlan`，让 f42–f47 及下游统一 response 消费者共享同一批 edge/action/impact primitives；先提供精确 fused-scan 实现，再利用正式参数固定 `p=1` 的可分离 kernel 增加带排除回退的 exact range-max fast path。scheduler 必须即时持久化 factor failure 和 worker progress，不再把异常隐藏到整日收尾。

**Tech Stack:** Python 3.14（服务器）/本地项目 Python、NumPy、Pandas、PyArrow/Parquet、`concurrent.futures`、pytest、Doris/MySQL 只读查询、Linux cgroup/systemd scope、现有 guard/benchmark/evidence 工具；本计划默认不引入 GPU、Numba、Cython、Rust 或新的运行时依赖。

---

## 0. 文档状态、实施起点和结论

### 0.1 计划性质

本文件是自包含的实施 PLAN，汇总以下材料：

- `scorer提速prompt.md` 中的正式任务、冻结契约和历史记录；
- revision `a4f9d35eb14992301d4a4f2c6c8926586742d4db` 的相关代码；
- 此前 candidate/stream/fused/extraction/scoring workspace 优化的 Git 历史；
- `PLAN/候选边NumPy_Arrow分块重构实施计划_2026-07-20.md`；
- `PLAN/2026-07-20-formal-computation-efficiency-optimization.md`；
- `PLAN/2026-07-20-formal-shared-artifact-end-to-end-acceleration.md`；
- `PLAN/2026-07-21-formal-pipeline-io-and-streaming-reduction.md`；
- `PLAN/2026-07-21-候选边零全量落盘与多日流水线根因修复实施计划.md`；
- `PLAN/formal-streaming-rollout-checklist.md`；
- 本地 `benchmark-evidence`；
- 服务器停止运行、002528、001257 和 calibration telemetry 原始记录。

本计划不授权：

- 立即修改代码；
- 立即运行服务器 canary；
- 立即恢复停止的 panel；
- 立即启动 2026Q2 全期。

实施者必须从本文件的 Task 0 开始。

### 0.2 当前代码和研究身份

静态审查基线：

```text
revision=a4f9d35eb14992301d4a4f2c6c8926586742d4db
branch=codex/candidate-zero-full-persist
evaluation_id=intraday_open3m_vwap0944_0945_v1
factor_window_id=open3m_v1
window_id=win_0930_0933
phase=evaluation
evaluation_start=2026-04-01
evaluation_end=2026-06-30
compute_workers=16
compute_queue_depth=32
worker_internal_threads=1
memory_max=100G
```

正式 study exclusions 必须继续动态应用：

```text
[f08, f09, f48, f49, f50, f53]
```

当前纯日内 active inventory 的已知期望值是：

```text
201 base records
- 27 excluded records
= 174 active records
= 58 specifications × 3 aggregations
```

`174` 和 `58` 只能作为验收预期，不能硬编码到生产逻辑。

实施前必须执行：

```powershell
git rev-parse HEAD
git status --short
git log -8 --oneline
```

预期：

- HEAD 等于 `a4f9d35...`，或实施者已逐项审查之后的差异；
- 已知 `.pytest_tmp*` 目录属于既有未跟踪测试残留，不得删除、覆盖或提交；
- 从新的独立 worktree 和 `codex/formal-response-performance` 分支开始；
- 不得在服务器 checkout 中 commit。

### 0.3 已冻结的真实性能证据

#### 停止的正式运行

```text
run_id=formal_2026q2_intraday_20260723T194346Z_a4f9d35e
date_in_progress=2026-04-01
elapsed_observation≈5小时38分
compute_workers=16
worker CPU≈98.6%
factor completion lines=0
label progress lines=1
completed factor stock-day shards=0
completed daily factor shards=0
formal_result_eligible=false
```

停止审计记录：

```text
cpu_usage_usec=331699268942
memory_current_bytes=44302086144
memory_peak_bytes=44324732928
memory_max_bytes=107374182400
pids_current=62
```

结论：

- 约 15–16 个 CPU 核长期工作；
- 内存约 44.3 GB，未触发 100 GiB 上限；
- 当前首先是 CPU/算法问题，不是 OOM；
- “超过 5 小时 38 分”是右删失观测，不是完整旧日级 wall time。

#### 2026-04-01 原始数据读取

| 表 | 行数 | 抽取时间 |
| --- | ---: | ---: |
| order | 28,246,543 | 182.846 秒 |
| trade | 16,620,706 | 129.666 秒 |
| cancel | 5,690,590 | 46.089 秒 |
| 合计 | 50,557,839 | 约 358.6 秒 |

同时，double-buffer 已继续抽取 2026-04-02：

```text
order=24,857,997
trade=14,323,386
cancel=4,926,303
```

结论：

- extraction 约 6 分钟，不能解释随后数小时零 factor completion；
- 2026-04-02 的提前抽取说明 stalled compute 下仍会占用第二日内存和 I/O；
- materialization 调整只能节省资源，不能替代 response 根因优化。

#### 旧“约 14 分钟”benchmark

```text
revision≈0c3ca6e
date=2020-01-02
stocks=2196
wall≈13分49.8秒
computed specifications=0
scorer_total=0
aggregation_total=0
```

该 benchmark 只证明 upstream extraction/replay/shared/pairs/stream/fused 路径有效，不能被解释为完整正式 scorer panel 的耗时。

#### 002528 完整 scorer

```text
order rows=1,926
trade rows=215
cancel rows=591
event rows=2,732
raw pairs=511
accepted pairs=323

worker_total=9.356219秒
shared_artifact_build_total=7.660578秒
pair_score_reduce=7.286301秒
response transforms=7.075791秒
scorer_total=0.613009秒
aggregation_total=0.158283秒

computed specifications=57
skipped specifications=1
```

response transforms 占：

```text
worker_total≈75.6%
shared≈92.4%
pair_score_reduce≈97.1%
```

`ctrl03` 在隔离诊断中因 activity baseline 未加载而跳过；正式研究中必须 active。

#### 002811 历史 active-scorer 审计

```text
computed=57
skipped=7
pair score consume=52.950秒
response transform=52.033秒
Arrow→Pandas telemetry=0
peak RSS=452,399,104 B
```

response 占 pair-score consume 约 98.3%。这说明 response 热点并非 002528 的偶然现象。

#### 001257 重股票诊断

```text
order rows=148,270
trade rows=78,784
cancel rows=53,106
event rows=280,160
```

其事件数约为 002528 的 103 倍。服务器 `_v5` 诊断的 query telemetry 写于：

```text
2026-07-24 01:29:53 +08:00
```

停止后的 resource-tracker warning 写于：

```text
2026-07-24 05:30:40 +08:00
```

约 4 小时仍无 factor completion、无可信 stage breakdown，随后人工停止。

该记录只用于说明旧实现存在严重长尾和隐藏错误风险。本计划不再安排 001257 的独立 canary，也不对 001257 单独做旧算法/新算法比较。001257 只会作为完整 2026-04-01 权威股票集合中的普通成员，被新算法自然处理，不能在完整单日中跳过。

#### 无正式 scorer 的 pair 对照

2026-03-25 calibration telemetry：

```text
computed specifications=0
accepted pairs=626,695,006
batches=14,867
daily compute=2,715.274秒≈45.3分钟
```

其中 002309：

```text
event rows=680,687
accepted pairs=52,463,906
batches=253
worker total=105.872秒
shared=99.418秒
pair dispatch=65.726秒
scorer=0
```

结论：candidate/pair pipeline 在没有正式 scorer 时能够处理极大量 pairs。当前数小时长尾不能只用 pair 数量解释。

### 0.4 新发现：`errors=0` 不是“没有 factor 异常”

停止运行的服务器原始 panel log 只有四行：

```text
Running as unit: guard-...
[formal][stock-day-intraday-label] date=2026-04-01 code=001257 status=complete
resource_tracker leaked semaphore warning
warnings.warn(...)
```

代码事实：

1. `formal_panel.py` 先注册 factor consumer；
2. 随后注册 label consumer；
3. factor consumer 只有成功结束时才打印 `stock-day-factor status=complete`；
4. scheduler `_run_code_consumers()` 捕获单 consumer 异常，构造内存中的 failed `TaskRecord`；
5. scheduler 不立即打印或持久化该异常，而是继续执行后续 label consumer；
6. 整日未完成时，failed `TaskRecord` 不会进入最终日级 manifest；
7. 进程停止后，原始 exception 不再可恢复。

因此：

```text
001257 label complete
+ factor registered before label
+ no factor complete
+ no factor shard
≈ factor consumer 高置信已失败，但异常被隐藏
```

本计划必须同时处理：

- response 性能长尾；
- factor failure 即时可见性；
- failure record 的原子持久化。

只解决性能、不解决错误隐藏，不得启动完整单日验收。

### 0.5 当前根因结论

主要根因：

```text
response variants
× pair edges
× 每条 edge 的 impact 区间长度
× Python row/object/rule 操作
```

次要根因：

- 每 transform 重建 lifecycle/cancel-prestate map；
- 每 signature/transform 创建和复制 Pandas DataFrame；
- `MarketImpactIndex.between()` 每查询执行索引、排序和 `DataFrame.iloc`；
- 每 impact 重建 trigger-id set 和 Timestamp；
- 每 candidate 创建 Python dict，再构造 list 后 `max()`；
- f38、f41、f51 等下游 scorer 再次消费 unified response；
- aggregation 对齐、observability 和 full-vector hash 在重股票上重复执行；
- scorer-output cache 在 002528 为 `0 hit / 57 miss`，仍克隆并保留输出。

不是主要根因：

- Doris extraction；
- candidate enumeration；
- ordered result collection；
- OOM；
- worker 数量不足。

### 0.6 用户指定的测试范围

本计划的验收口径固定如下，后续任务不得自行扩大：

1. **正确性比较只使用少量真实股票。**
   - 小股票组共抽 3 只，必须包含 `002528`，另 2 只从同日规模相近的小股票中选择；
   - 中等股票组共抽 3 只，必须包含 `002811`，另 2 只从同日规模相近的中等股票中选择；
   - “规模”以 2026-04-01 权威输入清单中的 `order + trade + cancel` 事件行数为主，不凭主观印象判断；
   - 候选清单和选择规则必须在运行结果出来前写入 evidence manifest 并冻结，禁止看完结果后换股票。
2. **每只入选股票只比较两条完整路径：旧算法 `legacy` 与最终新算法 `optimized`。**
   - 两边都运行完整 active factor/scorer 路径；
   - 比较全部动态 active specs/records、response source/anchor、NaN mask、local-best identity、aggregation 和最终 schema；
   - 不要求把所有小股票、中等股票或全市场逐只跑一遍旧算法。
3. **不新增“人工构造的小测试”作为数学正确性证据。**
   - 不新增 synthetic/adversarial/random property scorer fixture；
   - 不用人工拼出的 edge、shock、tie、exclusion case 证明新旧算法一致；
   - 项目原有 pytest 可以继续用于接口、调度、错误持久化和一般软件回归，但它们不替代真实股票旧新比较，也不新增 response 数学样例。
4. **不安排 001257 或其他重股票的独立验收。**
   - 不跑 001257 legacy；
   - 不跑 001257 shadow；
   - 不设“重股票 canary”Gate。
5. **完整 2026-04-01 只跑最终新算法。**
   - 不跑完整旧算法；
   - 不在完整单日启用 legacy shadow；
   - 目标是测量真实 wall time、CPU、峰值 RSS、I/O、各阶段耗时和 stock-tail，并检查权威股票集合、输出 schema、active inventory、失败数和原子完成状态；
   - 正确性证据来自前面的少量真实小/中股票旧新比较，完整单日不再重复付出旧算法成本。

---

## 1. 不可变契约

### 1.1 研究语义不得改变

以下内容必须与 `a4f9d35e` 完全一致：

- evidence window `09:30:00 <= ts < 09:33:00`；
- L2 query upper bound `09:45:00`；
- evaluation label `vwap0944_0945`；
- order/trade/cancel 标准化；
- event replay 与 hard-boundary 语义；
- event prestate；
- lifecycle；
- market impact strength 定义；
- pair candidate window；
- pair sequence/matching/quantity/price 语义；
- f42–f47 response rules；
- f38、f41、f51 下游 response 语义；
- response candidate exclusion；
- score clipping；
- tie-breaking：

```text
(score, shock_seq, response_kind)
```

- count/qty/amount aggregation；
- right-censoring与 coverage；
- NaN/blocked/fail-closed 语义；
- output column names、order、dtype 和 schema hash。

### 1.2 参数和校准不得改变

不得：

- 修改 `params_frozen.yaml`；
- 修改 `PARAMETER_MANIFEST.json`；
- 修改 activity baseline；
- 修改 response/calibration fallback；
- 重新运行 calibration；
- 用新输出覆盖已完成 calibration artifacts。

只有在实现确实改变参数契约、registry 或数学定义时，才必须停止并报告。不得自行重跑 calibration。

正式参数语义已经冻结：

```text
p=1.0
calibrator=fixed_one
window_scope=shared_structural_default
```

range-max 设计只能利用这一冻结事实，不能反向修改参数以适应算法。

### 1.3 study scope 不得改变

必须保留：

- exclusions 恰为 `[f08,f09,f48,f49,f50,f53]`；
- f03；
- f10；
- f42–f47；
- ctrl03；
- market impacts；
- lifecycle/prestate/pairs；
- 174 active records 的动态 derivation；
- 58 specifications 的动态 derivation。

不得：

- 在完整 2026-04-01 新算法运行中跳过 001257 或其他 expected code；
- 降低股票 universe；
- 将重股票标成 no-evidence；
- 只运行部分 response variants 后发布正式结果；
- 用 `computed specifications=0` 代替正式验收。

本计划不安排 001257 独立 canary；这不等于允许完整单日跳过它。

### 1.4 正式工件边界

停止运行：

```text
formal_2026q2_intraday_20260723T194346Z_a4f9d35e
```

不得 resume、merge 或转正。

允许只读复用：

- `CALIBRATION_HANDOFF.json`；
- 完整 calibration buckets/sufficient；
- activity observations；
- frozen parameters；
- activity baseline；
- L1 turnover/liquidity reference；
- 对应 manifest 和 hash。

未来实现必须使用：

- 新 Git revision；
- 新 run id；
- 新 output root；
- 新 canary/正式 panel；
- 启动前重新验证 handoff/hash。

### 1.5 明确不做

本计划不包括：

- GPU 移植；
- 盲目增加 compute workers；
- 重新设计因子；
- 修改 pair window；
- 近似 response；
- 随机抽样 impacts；
- 固定 top-K 且无精确 fallback；
- 新建与正式 pipeline 分离的 benchmark-only scorer；
- 将 Pandas 微优化包装成根因解决；
- 启动三个月正式运行。

---

## 2. 当前调用链和复杂度

### 2.1 当前数据流

```text
L2 order/trade/cancel
→ event conversion
→ fused replay
→ event prestate
→ lifecycle
→ market impacts
→ candidate pair stream
→ PairCandidateBatchView
→ PairReducerSink
   → 6 score signatures
   → 1 group reducer
   → 1 burst reducer
   → 15 transform reducers
      → 约 9 个 response transforms
→ formal scorer specifications
   → f38/f41/f51 等再次消费 response
→ aggregation
→ stock TaskRecord
→ day finalizer
→ atomic daily shard/manifest
```

response transform 实际在 `build_shared_artifacts()` 的 pair sink consume 阶段执行，因此时间主要记入：

```text
shared_artifact_build_total
pair_dispatch_total
pair_score_reduce
response_seconds
```

而不是 `scorer_total`。

只观察 `scorer_total` 会系统性漏掉主要成本。

### 2.2 当前 response 热路径

`formal_scorers.py`：

```text
MarketImpactIndex
MarketImpactIndex.between
_lifecycle_by_order
_cancel_prestate_map
_build_response_pair_transform
_response_candidates_for_edge
_best_unified_response_candidate
_chain_state_response
_hybrid_kernel
```

每个 response transform：

1. 调用 `_lifecycle_by_order()`；
2. 调用 `_cancel_prestate_map()`；
3. 对 batch 执行 `itertuples()`；
4. 每条 edge 查询 old/replacement/action/profile；
5. 对 `(old_submit_seq, action_seq)` 查询 market impacts；
6. `MarketImpactIndex.between()` 返回 Pandas slice；
7. 对 selected impacts 再次 `itertuples()`；
8. 每行规范化 trigger IDs；
9. 计算 hybrid kernel；
10. 循环 rules；
11. 创建 candidate dict；
12. 将所有 candidates 加入 list；
13. 使用 `(score, shock_seq, response_kind)` 取 max。

复杂度不是简单的 `O(events)` 或 `O(pairs)`，而近似：

```text
O(
  Σ transform
  Σ edge
  [log impacts + selected_impact_count × rule_count]
)
```

在高活跃股票中，selected impact interval 可能很长，并且多个 variants、多个 chain/active-revision scorer 消费高度重合的输入。

### 2.3 当前 DataFrame telemetry 具有误导性

`PairReducerSink`：

- `_arrow_to_pandas_count` 初始化为 0；
- 当前代码未发现递增路径；
- `consume_view()` 仍创建 `pd.DataFrame`；
- 每个 signature 执行 `base_frame.copy()`；
- 每个 transform 执行 `scored_frame.copy()`；
- scorer/filter 内部仍可能继续 copy。

因此：

```text
arrow_to_pandas_count=0
```

只表示没有显式 Arrow `.to_pandas()`，不表示没有 Pandas materialization/copy。

### 2.4 当前 profiler 没有覆盖 compute worker

服务器：

```text
profile_002528_20260401_9b8fb221/profile.pstats
```

显示约 55.6M calls、38.5 秒，但 response 函数只有 module import，主要累计时间在：

- parent universe loading；
- executor join/shutdown；
- parent scheduler wait。

结论：现有 `cProfile` 包裹的是 panel parent，不是执行正式 scorer 的 child worker。任何后续 profiler 必须在 compute worker 内启用，并且只允许用于明确 code/date 的 canary。

### 2.5 scheduler 已确认的事实

已经使用：

```python
as_completed(tuple(pending))
```

所以不存在 ordered result collection 阻塞。

但 scheduler 会：

```python
prepared.sort(key=lambda value: (-value.item.input_rows, value.item.code))
```

即 heavy-first/LPT。其优点是通常有利于最终 makespan，缺点是首批 16 个 worker 可能全部处理重股票，长期没有轻股票 completion。

本计划不取消生产 LPT；可观测性通过：

- 独立 sentinel canary；
- worker start/progress；
- 即时 error persistence；

解决，而不是牺牲正式 makespan。

---

## 3. 路线比较和架构决定

### 路线 A：仅优化 Pandas copy/增加 batch size

优点：

- 修改小；
- exactness 风险较低。

缺点：

- 不消除多 variants 对相同 edge/impact 区间的重复扫描；
- 不改变 `Σ selected impacts` 的核心复杂度；
- 很难解释 001257 四小时长尾。

结论：只能作为配套优化，不能作为主路线。

### 路线 B：共享列式上下文 + fused exact scan

优点：

- 先消除重复 map、Series、Timestamp、set、dict 和 DataFrame；
- 多 response variants 可在一次 edge/impact traversal 中同时计算；
- 易于在冻结的真实小/中股票上与 legacy 做 exact 比较；
- 可作为任何后续 fast path 的正确性 reference。

缺点：

- 如果 impact interval 本身极长，仍然需要线性扫描区间。

结论：推荐作为必须完成的基础架构。

### 路线 C：直接实现 `p=1` exact range-max

优点：

- 有机会把每条 edge 的 impact 区间扫描降为 O(1)/O(log N)；
- 最可能消除重股票非线性长尾。

缺点：

- trigger exclusions、timestamp/sequence、score clip 和 tie-breaking 容易产生细微偏差；
- 如果没有 fused-scan reference，定位错误困难。

结论：不能直接替换 legacy。必须建立在路线 B 上，以：

```text
legacy
→ fused_scan
→ optimized（range index + exact fallback）
```

这是实现内部的逐级推进，不代表服务器要为每只股票运行三份完整任务；服务器验收只比较 legacy 与最终 optimized。

### 最终决定

采用：

```text
路线 B 为必需基础
+ 路线 C 为高收益 exact fast path
+ 路线 A 中的低风险 copy/aggregation 清理
```

任何 range-index exactness 失败时：

- 自动 fail-closed；
- 保留 fused-scan；
- 不回退到 legacy 多 variant 路径发布正式结果；
- 报告失败 case，等待修正。

---

## 4. 目标架构

### 4.1 `ResponseStockContext`

新增文件：

```text
因子/algobench/src/algobench/formal_response_engine.py
```

建议核心类型：

```python
@dataclass(frozen=True)
class ResponseStockContext:
    order_ids: np.ndarray
    lifecycle_by_order: Mapping[int, int]
    submit_seq: np.ndarray
    submit_ts_ns: np.ndarray
    side: np.ndarray

    cancel_keys: Mapping[tuple[int, int], int]
    cancel_prestate_arrays: Mapping[str, np.ndarray]

    impact_by_side: Mapping[str, "ResponseImpactSideView"]
    retained_bytes: int


@dataclass(frozen=True)
class ResponseImpactSideView:
    positions: np.ndarray
    shock_seq: np.ndarray
    shock_ts_ns: np.ndarray
    trigger_order_ids: tuple[tuple[int, ...], ...]
    strengths: Mapping[str, np.ndarray]
```

要求：

- 每股票只构造一次；
- 数组 dtype 固定；
- 数组只读；
- `shock_seq` 严格递增；
- source-order/tie 语义可恢复；
- retained bytes 可审计；
- 不存 Pandas Series；
- 不在 edge loop 中调用 `pd.Timestamp()`；
- 不在 edge loop 中反复规范化 trigger IDs。

`SharedArtifacts` 可增加：

```python
response_context: ResponseStockContext | None
```

但不得把 context 写入正式持久化 schema。

### 4.2 `ResponseReductionPlan`

当前 `pair_transform_identity()` 使用完整 `ScoreParameters` dataclass fields，容易把与 response 无关的参数也纳入 transform identity。

新增：

```python
@dataclass(frozen=True, order=True)
class ResponseKernelSignature:
    theta_wall_seconds: float
    theta_events: float
    p: float


@dataclass(frozen=True, order=True)
class ResponseRuleSpec:
    strength_column: str
    action_mode: str
    response_kind: str


@dataclass(frozen=True)
class ResponseReductionPlan:
    kernel_signatures: tuple[ResponseKernelSignature, ...]
    rule_specs: tuple[ResponseRuleSpec, ...]
    outputs: tuple["ResponseOutputSpec", ...]
```

plan 必须只按真正影响结果的维度去重：

- pair score signature；
- response kernel signature；
- action-profile semantics；
- response rule set；
- base logic/输出身份。

不得因为去重而合并语义不同的：

- own/opposite BBO；
- aggressive/retreat；
- narrowing/widening；
- queue；
- trade pressure；
- imbalance flip；
- volatility jump。

### 4.3 fused exact-scan engine

接口建议：

```python
class ResponseBatchEvaluator:
    def evaluate(
        self,
        view: PairCandidateBatchView,
        scored_by_signature: Mapping[PairScoreSignature, "ScoredPairArrays"],
    ) -> Mapping[tuple[object, ...], "ResponseScoreBatch"]:
        ...
```

`ResponseScoreBatch` 至少包含：

```python
@dataclass(frozen=True)
class ResponseScoreBatch:
    cancel_order_id: np.ndarray
    replacement_order_id: np.ndarray
    edge_score: np.ndarray
    response_action_ts_ns: np.ndarray
    response_source_code: np.ndarray
```

fused scan 必须：

1. 每个 edge 解析一次 old/replacement/action anchor；
2. 每个 action mode 计算一次 action profile；
3. 每个 kernel signature 计算一次 time component；
4. 每个 impact row 一次加载全部所需 strength columns；
5. 在标量/数组状态中维护各 output 的 best candidate；
6. 不创建 candidate dict/list；
7. 使用与 legacy 完全一致的 clip 与 tie；
8. 输出直接交给 bounded local-best reducer；
9. 支持在冻结真实股票上导出与 legacy 可逐项比较的中间结果。

### 4.4 `p=1` exact range-max

正式参数：

```text
p=1
```

当前 hybrid kernel：

```text
wall = exp(-(Δwall / theta_wall))
event = exp(-(Δevent / theta_events))
hybrid = sqrt(wall × event)
```

即：

```text
hybrid =
exp(
  -0.5 × Δwall / theta_wall
  -0.5 × Δevent / theta_events
)
```

对固定 action 且 shock 在 action 之前：

```text
hybrid(shock, action)
= action_constant(action)
× shock_weight(shock)
```

同时：

```text
consistency = clip(link_score × action_profile, 0, 1)
```

对固定 edge/rule 不随 shock 改变。

因此每个：

```text
side
× kernel signature
× strength column
```

可以预计算：

```text
impact_value = strength × shock_weight
```

并建立 range-max index。

建议接口：

```python
class ExactResponseRangeIndex:
    def query(
        self,
        *,
        side: str,
        lower_exclusive: int,
        upper_exclusive: int,
        kernel: ResponseKernelSignature,
        strength_column: str,
        excluded_order_ids: tuple[int, int],
        action_ts_ns: int,
        response_kind: str,
    ) -> ResponseCandidate | None:
        ...
```

### 4.5 exclusion、timestamp 和 tie 的精确处理

不得使用“只取 top-1，冲突就当无结果”。

允许的 exact 设计：

```text
range index 返回按当前 score/tie 顺序排序的 top-K
→ 逐个检查 trigger-order exclusion
→ 找到第一个 eligible 即为 exact winner
→ 如果 top-K 全部冲突，则 fallback 到 fused exact scan
```

理由：

- 如果 top-K 中存在 eligible candidate，它前面的 candidates 都更优但被排除，因此该 eligible candidate 是精确 winner；
- 如果 top-K 全部冲突，不能假定第 K+1 不存在，必须 exact fallback；
- K 只影响 fast-path 命中率，不影响数学结果。

还必须覆盖：

- 相同 score 的多个 shock；
- clip 到 1 后的 tie；
- 相同 shock 的多个 response kind；
- trigger IDs 含多个 order；
- 空 trigger IDs；
- timestamp 非单调异常；
- `shock_ts > action_ts`；
- hard boundary；
- `Δevent=0`；
- NaN/invalid action profile。

如果 timestamp 与 seq 的单调性未被当前 artifact contract 保证，则：

- 在 context build 时验证；
- 可证明单调时使用一维 range index；
- 不可证明时按 monotonic segment 建 index，或 exact fallback；
- 不得静默假设。

### 4.6 下游 response 复用

以下路径不得再次构建 lifecycle/cancel map 或重新扫描相同 impacts：

```text
f38 state_adaptive_run
f41 reactive_nonperiodic_run
f51 active_revision_cycle
```

推荐复用层级：

```text
ResponseStockContext
→ edge/action profile primitives
→ exact best-candidate query
```

不得在语义不同的 factor 间直接复用最终 score。

chain scorer 可以复用每条 chain edge 的 best unified response candidate，再执行其自己的：

- chain grouping；
- mean/q20；
- nonperiodicity；
- cycle ring；

逻辑。

### 4.7 telemetry 目标

每股票必须至少记录：

```text
response_context_build_seconds
response_context_retained_bytes
response_plan_kernel_signature_count
response_plan_rule_count
response_output_count

response_edges_seen
response_edges_unavailable
response_query_count
response_selected_impact_rows
response_selected_impact_rows_max
response_selected_impact_rows_p50
response_selected_impact_rows_p95
response_selected_impact_rows_p99

response_fused_scan_seconds
response_range_query_seconds
response_range_fast_path_hits
response_range_fallbacks
response_range_exclusion_rejects
response_real_sample_mismatches

response_dataframe_build_count
response_dataframe_copy_count
response_dataframe_copy_bytes

response_variant_seconds
response_variant_edges
response_variant_candidates
```

`response_variant_seconds` 必须按稳定的 output identity 输出，不能只聚合到 pair signature。

`arrow_to_pandas_count`：

- 要么改名为真实语义；
- 要么补齐所有 conversion/materialization 计数；
- 不得继续用固定 0 表示“零 Pandas”。

### 4.8 failure 和 progress 目标

每个 compute worker 必须输出结构化事件：

```text
stock_task_start
consumer_start
response_progress
consumer_complete
consumer_failed
stock_task_complete
```

字段至少包括：

```text
timestamp
pid
date
code
consumer
input_rows
event_rows
accepted_pairs
batch_index
batch_count_if_known
transform/output identity
elapsed_seconds
exception_type
exception_message
traceback
```

failure 要求：

- consumer exception 立即写 stderr；
- 立即写 append-only failure JSONL；
- 使用一条完整 JSON line；
- 不等待 day finalizer；
- factor 失败后默认不继续执行同 stock 的 label；
- day 最终必须 fail-closed；
- 不发布部分正式 factor shard；
- guard 停止后 failure evidence 仍存在。

### 4.9 aggregation/cache 次级优化

response 稳定后才允许：

- 在 `AggregationContext` 构造时冻结 `order_id → position`；
- scorer score vector 只对齐一次；
- telemetry 重用 aligned vector；
- observability 按唯一 `(anchor identity, horizon)` 缓存；
- scorer-output cache 根据预先统计的 duplicate keys 决定是否启用；
- `0-hit` key 不克隆、不保留；
- aggregation cache 用语义/对象身份 key 代替每次全向量 SHA256，前提是 exact reuse contract 明确。

不得为了 cache 命中而错误合并不同 scorer/anchor/horizon。

---

## 5. 实施和验收 Gates

### Gate 0：身份和 handoff

必须证明：

- local source revision；
- server deployed revision；
- branch/worktree clean；
- study config hash；
- registry hash；
- scorer registry hash；
- active inventory 动态等于 174 records/58 specs；
- exclusions 正确；
- calibration handoff/hash 全部匹配；
- 没有重新运行 calibration；
- 使用新 output root。

### Gate A：冻结少量真实小/中股票样本

在任何旧新比较开始前，先从 2026-04-01 权威输入清单读取每只股票的：

```text
order rows
trade rows
cancel rows
event rows
```

然后冻结：

- 小股票 3 只：`002528` + 2 只事件行数规模相近的真实小股票；
- 中等股票 3 只：`002811` + 2 只事件行数接近当日股票规模中位区间的真实中等股票。

选择规则、候选排序、最终代码和输入行数必须先写入 evidence manifest，之后才能运行算法。不得根据耗时、是否报错或比较结果临时换样本。

### Gate B：少量真实股票 legacy 与 optimized exactness

只对 Gate A 冻结的 6 只真实股票分别运行：

```text
legacy
optimized
```

每条路径都必须运行完整 active factor/scorer，覆盖：

- 所有动态 active specs/records；
- f42–f47；
- f38、f41、f51；
- score；
- response source；
- response anchor；
- NaN mask；
- local-best identity；
- aggregation；
- 最终 schema/hash。

要求逐只 exact；不得只比较最终日级三列而忽略中间 winner identity，也不得用 tolerance-based approximate equality 掩盖 tie/NaN 差异。任何 mismatch 都必须 fail-closed。

本 Gate 明确不包含：

- 人工构造的 scorer/response 数学测试；
- synthetic/adversarial/random property fixtures；
- 001257 或其他重股票的独立 legacy/shadow 比较；
- 全 2026-04-01 的旧算法或 shadow 运行。

### Gate C：可观测性和失败持久化

通过项目现有 scheduler/failure regression suite 验证：

- 立即出现 `consumer_failed`；
- traceback 完整；
- failure JSONL 存在；
- label consumer 未执行；
- 无 factor-complete；
- 无 label-complete；
- 无正式 shard；
- day 状态 failed；
- 进程被终止后 failure 文件仍可读。

通过选中真实股票的生产日志验证：

- start/progress heartbeat 可见；
- worker PID/code/current phase 可见；
- watchdog 可区分“CPU 有进展”和“业务阶段无完成”。

不得为了本 Gate 新增人工 response/scorer 数学样例；这里验证的是调度、日志和失败持久化机制。

### Gate D：服务器真实样本比较顺序

顺序固定：

```text
冻结 3 只小股票（含 002528）
→ 逐只运行 legacy 与 optimized 并比较
→ 冻结 3 只中等股票（含 002811）
→ 逐只运行 legacy 与 optimized 并比较
→ 2026-04-01 完整单日只运行 optimized
```

每个入选真实股票：

- 只运行 factors；
- 不 build labels；
- 新 output root；
- 新 guard；
- 记录完整 resource samples；
- 只保留一次完整 legacy 和一次完整 optimized 结果用于比较；
- 不写入正式 Q2 output root。

### Gate E：完整单日

2026-04-01 必须：

- 只启用最终 `optimized` 路径，不运行 legacy、shadow 或三模式重复计算；
- 自然完成，不能人工拼接；
- 2,881 expected universe 或当前动态权威值完整；
- 58 specs/174 records 动态正确；
- factor failures=0；
- hidden failures=0；
- pending=0；
- ctrl03 active；
- f42–f47 active；
- exclusions 正确；
- daily factor shard 和 manifest 原子完成；
- 无 partial label artifact；
- schema/coverage/hash 验证通过；
- wall/CPU/RSS/stage/stock-tail 指标完整。

完整单日不承担旧新数值比较：数学正确性沿用 Gate B 的少量真实小/中股票 exactness 证据；Gate E 验证的是新算法在全量真实数据上的可完成性、输出完整性和资源表现。

本计划不预设“合格 wall time”。由用户查看真实结果后决定是否启动 2026Q2。

---

## 6. 逐任务实施步骤

### Task 0：冻结新分支、证据和动态 inventory

**Files:**

- Create: `PLAN/evidence/formal_response_performance_baseline_v1.json`
- Modify: none
- Test: `因子/algobench/tests/test_intraday_continuation_contract.py`

**Step 1: 创建独立 worktree**

从 `a4f9d35...` 创建：

```text
branch=codex/formal-response-performance
```

**Step 2: 记录身份**

记录：

- local SHA；
- server stopped-run SHA；
- config/registry/scorer hashes；
- stop audit hashes；
- 002528 telemetry hash；
- calibration telemetry hash；
- handoff manifest hashes。

**Step 3: 动态加载 inventory**

使用正式 loader 计算：

```text
base records
excluded records
active records
active specs
active response specs
active response transform specs
```

不得在脚本中写死 174 或 58。

**Step 4: 运行 contract 测试**

```powershell
python -m pytest 因子/algobench/tests/test_intraday_continuation_contract.py -q
```

预期：PASS。

**Step 5: Commit**

```bash
git add PLAN/evidence/formal_response_performance_baseline_v1.json
git commit -m "docs: freeze formal response performance baseline"
```

### Task 1：先修复隐藏 factor failure

**Files:**

- Modify: `lv2_snapshot_workspace/src/snapshot/scheduler.py`
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Modify: `因子/algobench/src/algobench/intraday_label_pipeline.py`
- Test: `lv2_snapshot_workspace/tests/test_scheduler.py`
- Test: `因子/algobench/tests/test_formal_panel_runner.py`

**Step 1: 核对现有失败处理回归覆盖**

先运行并阅读现有 scheduler/panel failure tests，确认它们覆盖 consumer failure、同股票后续 consumer、failure JSONL 和 day atomicity。若现有覆盖不足，本任务先通过代码审查和现有真实失败记录约束实现，不新增人工 factor/scorer 失败小样例；上线后的真实样本运行必须验证日志、failure JSONL 和 shard/manifest 状态。

**Step 2: 定义 failure event**

新增稳定 schema，例如：

```python
@dataclass(frozen=True)
class ConsumerFailureEvent:
    schema_version: str
    timestamp: str
    date: str
    code: str
    consumer: str
    pid: int
    exception_type: str
    exception_message: str
    traceback: str
```

**Step 3: 即时输出**

在 worker 捕获异常处：

- stderr 打印单行概要；
- append failure JSONL；
- 返回 failed TaskRecord；
- 标记后续 dependent consumers 不执行。

dependency 不能通过字符串猜测。正式 runner 注册时明确声明：

```text
label depends_on_factor_success=true
```

或将 factor/label 分为不同 task graph。

**Step 4: 保持 fail-closed**

- 不发布 factor shard；
- 不发布 label shard；
- day finalizer 看到任一 factor failure 必须失败；
- 已完成此前日期仍保持原子可见。

**Step 5: 运行测试**

```powershell
python -m pytest lv2_snapshot_workspace/tests/test_scheduler.py -q
python -m pytest 因子/algobench/tests/test_formal_panel_runner.py -q
```

预期：PASS。

**Step 6: Commit**

```bash
git add lv2_snapshot_workspace/src/snapshot/scheduler.py \
        lv2_snapshot_workspace/tests/test_scheduler.py \
        因子/algobench/src/algobench/formal_panel.py \
        因子/algobench/src/algobench/intraday_label_pipeline.py \
        因子/algobench/tests/test_formal_panel_runner.py
git commit -m "fix: persist stock factor failures immediately"
```

### Task 2：补齐 worker-native progress、response telemetry 和 profiler

**Files:**

- Modify: `lv2_snapshot_workspace/src/snapshot/scheduler.py`
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Modify: `因子/algobench/src/algobench/formal_pair_reducers.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `scripts/run_formal_panel.py`
- Test: `lv2_snapshot_workspace/tests/test_scheduler.py`
- Test: `因子/algobench/tests/test_formal_pair_reducers.py`
- Test: `因子/algobench/tests/test_formal_engine.py`

**Step 1: 冻结 telemetry schema**

从现有 002528/002811 真实运行字段和 scheduler 事件中定义需要补齐的 schema：

```text
worker pid/code/consumer/elapsed
per-transform response timing
DataFrame materialization/copy count
profile target code/date
```

不为这些字段新造人工 scorer 输入；Task 12–13 用真实股票检查字段是否完整、值是否自洽。

**Step 2: 增加 progress sink**

使用 append-only JSONL，不通过父进程等待返回后再写。

写入频率必须有界：

- stock/consumer start/end 总是写；
- response 每 N batches 或每 30–50 秒写；
- 不逐 edge 写。

**Step 3: 修正 Pandas 计数**

替换或扩展：

```text
arrow_to_pandas_count
```

为：

```text
arrow_to_pandas_count
pandas_dataframe_build_count
pandas_dataframe_copy_count
pandas_dataframe_copy_estimated_bytes
```

**Step 4: worker profiler**

只允许显式参数：

```text
--profile-code 002528
--profile-date 2026-04-01
--profile-output <new scratch path>
```

profile 必须在 `_run_code_consumers()` child process 内包裹 factor consumer，默认关闭。

**Step 5: 运行测试**

```powershell
python -m pytest \
  lv2_snapshot_workspace/tests/test_scheduler.py \
  因子/algobench/tests/test_formal_pair_reducers.py \
  因子/algobench/tests/test_formal_engine.py -q
```

**Step 6: Commit**

```bash
git commit -am "perf: expose worker and response progress telemetry"
```

### Task 3：建立 `ResponseStockContext`

**Files:**

- Create: `因子/algobench/src/algobench/formal_response_engine.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_pair_reducers.py`
- Test: `因子/algobench/tests/test_formal_response_engine.py`
- Test: `因子/algobench/tests/test_formal_scorers.py`

**Step 1: 写 context 结构和接口回归检查**

只检查软件结构，不把人工数据当数学正确性证据：

- 每只股票只构建一次 context；
- 数组为 read-only；
- retained bytes 可统计；
- timestamp 使用现有 ns dtype；
- lifecycle/cancel/trigger 字段和现有生产接口一致；
- scorer/reducer 共享同一个 context identity；
- context 不被落盘到正式输出。

不得为这一步新增人工 edge、shock、tie 或 exclusion scorer 样例。新旧数学结果是否一致，统一在 Task 12–13 的真实股票比较中证明。

**Step 2: 实现 context builder**

接口：

```python
def build_response_stock_context(
    artifacts: SharedArtifacts,
) -> ResponseStockContext | None:
    ...
```

只构建一次，并由 `SharedArtifacts`/`PairReducerSink.bind_context()` 共享。

**Step 3: Legacy adapter**

提供只用于 Task 12–13 真实股票旧新比较的 adapter，使 legacy scorer 可从 context 重建等价 view。不得在正式 fast path 中重新创建完整 DataFrame。

**Step 4: 证明 source order**

当前 market impacts 以：

```text
B, S, B, S, ...
```

交错生成。通过生产数据 invariant/运行期断言证明每 side positions 已有序后，才允许移除每查询 `np.sort()`；否则保留排序或改用稳定 positions。

**Step 5: 运行测试**

```powershell
python -m pytest \
  因子/algobench/tests/test_formal_response_engine.py \
  因子/algobench/tests/test_formal_scorers.py -q
```

**Step 6: Commit**

```bash
git add 因子/algobench/src/algobench/formal_response_engine.py \
        因子/algobench/src/algobench/formal_engine.py \
        因子/algobench/src/algobench/formal_pair_reducers.py \
        因子/algobench/tests/test_formal_response_engine.py \
        因子/algobench/tests/test_formal_scorers.py
git commit -m "perf: build one columnar response context per stock"
```

### Task 4：生成语义最小化的 `ResponseReductionPlan`

**Files:**

- Modify: `因子/algobench/src/algobench/formal_response_engine.py`
- Modify: `因子/algobench/src/algobench/formal_pair_reducers.py`
- Test: `因子/algobench/tests/test_formal_pair_reducers.py`
- Test: `因子/algobench/tests/test_intraday_continuation_contract.py`

**Step 1: 从当前正式 registry 验证 plan 输入**

直接读取当前正式 active inventory，验证：

- 6 pair signatures；
- 15 transforms；
- response transforms 的动态列表；
- 相同 response kernel/rules 去重；
- 不相关参数变化不创建重复 response traversal；
- 相关参数变化必须创建独立 signature。

**Step 2: 实现 plan**

禁止用完整 dataclass fields 直接作为 response compute identity。保留完整 output identity，但把 compute identity 限制为真正消费者。

**Step 3: 输出 manifest**

记录：

```text
response_output_count
response_kernel_signature_count
response_rule_count
response_compute_group_count
output_to_compute_group mapping
```

**Step 4: 运行测试**

```powershell
python -m pytest \
  因子/algobench/tests/test_formal_pair_reducers.py \
  因子/algobench/tests/test_intraday_continuation_contract.py -q
```

**Step 5: Commit**

```bash
git commit -am "perf: plan response transforms by semantic dependencies"
```

### Task 5：实现 fused exact-scan reference

**Files:**

- Modify: `因子/algobench/src/algobench/formal_response_engine.py`
- Modify: `因子/algobench/src/algobench/formal_pair_reducers.py`
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Test: `因子/algobench/tests/test_formal_response_engine.py`
- Test: `因子/algobench/tests/test_formal_response_scorers.py`
- Test: `因子/algobench/tests/test_formal_layer2_scorers.py`

**Step 1: 写模式和状态结构回归检查**

只检查：

- mode 配置能在 `legacy` 与 `optimized` 间明确切换；
- best-state 使用有界预分配数组，不创建无界 candidate list；
- mismatch 比较器遇到差异时 fail-closed；
- telemetry 能记录当前 code/date/output/edge 和执行模式。

不得新增 adversarial/known-answer response 数学样例；数值 exactness 由 Task 12–13 的真实股票旧新完整运行承担。

**Step 2: 实现 fused scan**

使用预分配 best-state arrays，不创建 candidate list。

best update 必须集中在单函数：

```python
def update_best_response(
    current: ResponseCandidateState,
    *,
    score: float,
    shock_seq: int,
    response_kind_code: int,
    ...
) -> None:
    ...
```

该函数必须与 legacy key 完全一致。

**Step 3: 增加实现模式**

```text
response_execution_mode=legacy
response_execution_mode=fused_scan
response_execution_mode=optimized
```

默认仍为 legacy，直到 Gate B 的真实小/中股票 exactness 完成。

**Step 4: 真实股票比较器 fail-closed**

比较：

- edge identities；
- scores；
- anchors；
- sources；
- NaN masks；
- local-best outputs。

任何 mismatch 抛出带 code/date/output/edge 的异常。比较器只在 Task 12–13 的入选真实股票上运行；完整 2026-04-01 不启用 shadow。

**Step 5: 运行测试**

```powershell
python -m pytest \
  因子/algobench/tests/test_formal_response_engine.py \
  因子/algobench/tests/test_formal_response_scorers.py \
  因子/algobench/tests/test_formal_layer2_scorers.py -q
```

**Step 6: Commit**

```bash
git commit -am "perf: fuse exact response scans across formal variants"
```

### Task 6：让下游 f38/f41/f51 复用 response query

**Files:**

- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/src/algobench/formal_response_engine.py`
- Test: `因子/algobench/tests/test_formal_response_scorers.py`
- Test: `因子/algobench/tests/test_formal_chain_scorers.py`

**Step 1: 定义真实运行中的调用次数断言**

Task 12–13 的真实股票 telemetry 必须验证：

- `_lifecycle_by_order()` 不再为每个 downstream scorer 重建；
- `_cancel_prestate_map()` 不再重复；
- 相同 edge/kernel/rules 的 best-candidate query 可复用；
- 不同 factor 最终 score 仍独立。

**Step 2: 接入 context/query**

替换：

```text
_chain_state_response
_best_unified_response_candidate
_best_unified_response_for_edge
```

内部的重复 context build/impact scan。

**Step 3: 保持 scorer cache contract**

不得把 response primitive cache 与 scorer-output cache 混为同一 namespace。

**Step 4: 运行测试**

```powershell
python -m pytest \
  因子/algobench/tests/test_formal_response_scorers.py \
  因子/algobench/tests/test_formal_chain_scorers.py -q
```

**Step 5: Commit**

```bash
git commit -am "perf: reuse exact response queries in downstream scorers"
```

### Task 7：实现 `p=1` exact range index

**Files:**

- Modify: `因子/algobench/src/algobench/formal_response_engine.py`
- Test: `因子/algobench/tests/test_formal_response_engine.py`

**Step 1: 实现正式 `p=1` 分离公式和运行期保护**

在现有生产实现上按冻结的 `p=1` 语义实现分离公式，并保留以下运行期保护：

- 参数不是 `p=1` 时拒绝启用 range fast path；
- timestamp/segment 不满足单调性时进入 exact fallback；
- fallback 原因和次数必须写入 telemetry；
- 新路径不得修改现有 winner key、clip、exclusion 或 NaN 语义。

若直接重排浮点运算导致 bitwise 差异，range index 必须：

- 使用能恢复当前计算顺序的表示；
- 或把 Gate 定义为当前项目批准的严格数值等价；
- 未经用户批准不得放宽。

**Step 2: 实现 top-K range tree/sparse table**

每节点保留按正式 winner key 排序的 K 个 candidate references。

K：

- 是性能参数；
- 写入 config/manifest；
- 不影响结果；
- 全部冲突时 exact fallback。

**Step 3: 接入运行期 fallback 与 telemetry**

实际生产股票运行时必须记录：

- range fast hits；
- exclusion fallback；
- non-monotonic fallback；
- top-K exhausted fallback；
- fallback 后的 fused exact scan 时间。

这些结构和控制流可由现有接口回归测试检查；不得新增随机 property、人工非单调 timestamp 或人工 exclusion 数学样例。最终结果 exactness 由 Task 12–13 的真实股票 legacy/optimized 比较确认。

**Step 4: 模式**

```text
response_execution_mode=optimized
```

active 模式也必须保留 fallback。

**Step 5: 运行结构回归测试**

```powershell
python -m pytest 因子/algobench/tests/test_formal_response_engine.py -q
```

本测试只证明接口、模式和 fallback 控制流没有软件回归，不宣称证明 response 数学正确。

**Step 6: Commit**

```bash
git commit -am "perf: add exact p1 range index for response shocks"
```

### Task 8：移除 response 正式热路径的 DataFrame/candidate objects

**Files:**

- Modify: `因子/algobench/src/algobench/formal_pair_reducers.py`
- Modify: `因子/algobench/src/algobench/formal_response_engine.py`
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Test: `因子/algobench/tests/test_formal_pair_reducers.py`
- Test: `因子/algobench/tests/test_formal_response_engine.py`

**Step 1: 定义真实运行 materialization budget**

Task 12–13 的真实股票运行中要求：

```text
pandas_dataframe_build_count=0
pandas_dataframe_copy_count=0
candidate_dict_count=0
candidate_list_count=0
```

非 response legacy reducers 可暂时保留其 Pandas 路径。

**Step 2: 直接消费 arrays**

让 transform reducer 接受：

```python
ResponseScoreBatch
```

或统一的 scored-array protocol。

**Step 3: bounded local-best**

直接按 cancel anchor/order identity 在线更新，不为完整 batch 创建 transformed DataFrame。

**Step 4: 运行测试**

```powershell
python -m pytest \
  因子/algobench/tests/test_formal_pair_reducers.py \
  因子/algobench/tests/test_formal_response_engine.py -q
```

**Step 5: Commit**

```bash
git commit -am "perf: remove pandas objects from response reduction"
```

### Task 9：优化 aggregation 和零命中 scorer cache

**Files:**

- Modify: `因子/algobench/src/algobench/formal_aggregation.py`
- Modify: `因子/algobench/src/algobench/formal_scoring_workspace.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Test: `因子/algobench/tests/test_formal_aggregation.py`
- Test: `因子/algobench/tests/test_formal_scoring_workspace.py`
- Test: `因子/algobench/tests/test_formal_engine.py`

**Step 1: 定义真实运行中的 cache/aggregation 断言**

Task 12–13 的真实股票 telemetry 和输出比较必须验证：

- position map 只构建一次；
- scores 只对齐一次；
- telemetry 重用 aligned vector；
- unique horizon mask 只构建一次；
- scorer output key 无重复时不 clone/store；
- 有重复时仍命中且结果不共享可变对象。

**Step 2: 冻结 position map**

在 `AggregationContext.from_lifecycle()` 构造：

```text
order_id
order_position
```

的不可变索引。

**Step 3: vectorize observability**

使用 datetime64/int64 数组计算 evidence end 和 horizon，不逐 timestamp Python closure。

**Step 4: 预规划 cache**

engine 启动 scorer loop 前统计 scorer keys：

- count=1：直接 compute，不 clone/store；
- count>1：使用 cache；
- telemetry 记录 eligible/reused。

**Step 5: 运行测试**

```powershell
python -m pytest \
  因子/algobench/tests/test_formal_aggregation.py \
  因子/algobench/tests/test_formal_scoring_workspace.py \
  因子/algobench/tests/test_formal_engine.py -q
```

**Step 6: Commit**

```bash
git commit -am "perf: reuse aggregation alignment and scorer outputs"
```

### Task 10：增加 label-free 正式 canary 和可控 materialization

**Files:**

- Modify: `scripts/run_formal_panel.py`
- Modify: `scripts/run_2026q2_intraday_continuation.sh`
- Create: `scripts/run_formal_response_canary.sh`
- Modify: `lv2_snapshot_workspace/src/snapshot/scheduler.py`
- Test: `因子/algobench/tests/test_run_formal_panel.py`
- Test: `因子/algobench/tests/test_intraday_continuation_contract.py`
- Test: `lv2_snapshot_workspace/tests/test_scheduler.py`

**Step 1: 冻结 canary contract**

canary 必须要求：

```text
one explicit date
one or more explicit codes
build_labels=false
new output root
new run id
phase=evaluation
frozen handoff
all active specs
```

禁止：

```text
computed specs=0
partial factor list
reuse stopped output
```

只运行项目现有的 runner/scheduler 回归测试确认参数解析和 day atomicity，不新增人工 response/scorer 输入。

**Step 2: 独立 canary launcher**

launcher 只是正式 runner 的参数化入口，不复制 engine/scorer 逻辑。

**Step 3: materialization**

将当前固定 2 改成明确模式：

```text
production_default=2
single_day_canary=1
```

或在 compute 长时间无 day completion 时不继续预取更远日期。

不得破坏：

- extraction/compute overlap 的生产能力；
- permit release；
- day atomicity。

**Step 4: 运行测试**

```powershell
python -m pytest \
  因子/algobench/tests/test_run_formal_panel.py \
  因子/algobench/tests/test_intraday_continuation_contract.py \
  lv2_snapshot_workspace/tests/test_scheduler.py -q
```

**Step 5: Commit**

```bash
git add scripts/run_formal_response_canary.sh
git commit -am "feat: add audited label-free formal scorer canary"
```

### Task 11：完成全量本地测试和静态禁区检查

**Files:**

- Modify: tests only if failures expose真实 contract 缺口

**Step 1: focused tests**

```powershell
python -m pytest `
  因子/algobench/tests/test_formal_response_engine.py `
  因子/algobench/tests/test_formal_response_scorers.py `
  因子/algobench/tests/test_formal_layer2_scorers.py `
  因子/algobench/tests/test_formal_chain_scorers.py `
  因子/algobench/tests/test_formal_pair_reducers.py `
  因子/algobench/tests/test_formal_aggregation.py `
  因子/algobench/tests/test_formal_scoring_workspace.py `
  因子/algobench/tests/test_formal_engine.py `
  因子/algobench/tests/test_formal_panel_runner.py `
  lv2_snapshot_workspace/tests/test_scheduler.py -q
```

**Step 2: full algobench suite**

```powershell
python -m pytest 因子/algobench/tests -q
```

**Step 3: snapshot scheduler suite**

```powershell
python -m pytest lv2_snapshot_workspace/tests -q
```

上述本地 pytest 只承担接口、调度、错误持久化和软件回归检查，不作为新旧算法数学正确性证据。不得为本计划新增人工构造的 response/scorer 计算样例。

**Step 4: static checks**

确认：

- exclusions 未改变；
- frozen params 未改变；
- registry 未改变；
- no new label/return read；
- no raw L2 persistence；
- no hard-coded 174/58；
- no new benchmark-only scorer；
- no GPU/native dependency；
- no stopped-run resume path。

**Step 5: Commit**

如无修改，不创建空 commit。如修复测试：

```bash
git commit -am "test: close formal response integration regressions"
```

### Task 12：服务器部署并比较少量真实小股票

**Files:**

- Create: `PLAN/evidence/<small-stock-comparison-summary>.json`
- Create: server evidence only，legacy 与 optimized 分别写入新的 comparison output root
- Modify: none on server checkout

**Step 1: 本地提交完成并完成服务器只读预检**

记录：

```text
candidate SHA
git status
test summary
hostname/date
server current SHA/dirty status
heavy processes
memory/disk
calibration hashes
```

若 server checkout 不 clean，停止并报告。服务器只允许 fetch 并 checkout detached exact SHA 或受控 branch，不得 commit。

**Step 2: 先冻结 3 只真实小股票**

从 2026-04-01 权威输入 inventory 读取各股票 `order/trade/cancel/event rows`，固定：

- `002528`；
- 与 `002528` 事件行数规模相近的 2 只股票。

先把选择规则、候选排序、最终代码、输入行数和输入 hash 写入 evidence manifest，再运行算法。不得看完耗时或结果后换股票。

**Step 3: 每只股票只运行 legacy 与 optimized**

两条路径都：

- 使用同一份只读输入及相同参数/handoff；
- `build_labels=false`；
- 运行完整 active factor/scorer；
- 使用独立 output root 和 guard；
- 不运行额外 fused/range/shadow 第三份完整计算。

**Step 4: 逐只验收**

比较：

- 动态 active specs/records；
- f42–f47 和 f38/f41/f51；
- scores/NaN masks；
- local-best candidate identities；
- response source/anchor；
- daily aggregations；
- schema/hash；
- error/progress log。

同时记录 legacy 与 optimized 的 wall/CPU/RSS，但性能数值只作样本参考。任何结果 mismatch 都必须停止，不得进入 Task 13。

**Step 5: Commit evidence summary**

只在本地提交证据摘要，不提交服务器大工件：

```bash
git add PLAN/evidence/<small-stock-comparison-summary>.json
git commit -m "docs: record real small-stock legacy optimized comparison"
```

### Task 13：服务器比较少量真实中等股票

**Files:**

- Create: `PLAN/evidence/<medium-stock-comparison-summary>.json`

**Step 1: Task 12 全部 exact 后冻结 3 只中等股票**

从同一份 2026-04-01 权威输入 inventory 固定：

- `002811`；
- 与 `002811` 规模相近、且位于当日事件行数中位区间的 2 只股票。

同样先写选择规则、候选排序、最终代码、输入行数和输入 hash，后运行，禁止结果导向换样本。

**Step 2: 每只股票只运行 legacy 与 optimized**

要求与 Task 12 相同：

- 相同输入、参数和 handoff；
- `build_labels=false`；
- 完整 active factor/scorer；
- 两条独立 output roots/guards；
- 不运行第三条完整 shadow 路径。

**Step 3: 逐只验收和记录**

必须 exact 比较 Task 12 列出的全部输出及中间 winner identity，并记录：

- worker start/complete/failure；
- events/pairs/batches；
- response 与各阶段耗时；
- range fast/fallback；
- wall/CPU/RSS/I/O；
- failure JSONL；
- guard status。

本 Task 不运行 001257，也不另选其他重股票做 canary。任何 mismatch 或隐藏错误都必须停止，不得进入完整单日。

**Step 4: Commit**

```bash
git add PLAN/evidence/<medium-stock-comparison-summary>.json
git commit -m "docs: record real medium-stock legacy optimized comparison"
```

### Task 14：完整 2026-04-01 单日真实验收

**Files:**

- Create: `PLAN/evidence/<20260401-full-summary>.json`
- Modify: `PLAN/formal-streaming-rollout-checklist.md`
- Modify: `PLAN/RUNBOOK_服务器执行顺序.md`
- Modify: `PLAN/单日真实性能测量_服务器执行说明.md`

**Step 1: 启动边界**

只有 Task 12–13 冻结的 6 只真实小/中股票都：

- exact；
- 无 hidden failure；
- telemetry 完整；
- guard 正常；

才启动完整单日。

**Step 2: 只跑最终新算法的 factors**

单日性能验收先：

```text
build_labels=false
response_execution_mode=optimized
legacy=false
shadow=false
```

避免 label progress 混淆 factor completion，也避免为了“验证正确性”再次支付完整旧算法成本。完整单日不得运行 legacy、fused shadow 或 range shadow。

**Step 3: 新正式 canary root**

不得：

- resume stopped process；
- merge stopped outputs；
- 覆盖 calibration；
- 使用旧 panel shard；
- 为避开慢股票而改变 expected universe。

完整单日必须按权威 universe 自然处理所有 expected codes；因此其中会自然包含 001257，但不为它另起独立测试，也不允许跳过它。

**Step 4: 监控**

每 30–50 秒短 SSH 检查：

- process tree；
- cgroup CPU/RSS；
- progress JSONL；
- failure JSONL；
- factor completion；
- slowest active stocks；
- output file growth。

不得单次 SSH sleep 超过 60 秒。

**Step 5: 完成后验证**

必须运行：

- expected codes；
- schema；
- 174 records；
- 58 specs；
- exclusions；
- ctrl03；
- f42–f47；
- coverage；
- NaN/blocked；
- hash；
- no partial files；
- manifest natural completion；
- guard exit 0。

本步骤不做逐股票 legacy/optimized 数值比较。旧新算法正确性由 Task 12–13 的真实样本 exactness 证明；这里检查的是全市场新算法输出完整性、失败状态和资源表现。

**Step 6: 性能与资源报告**

至少报告：

- 完整 wall time；
- CPU seconds 和 average effective cores；
- peak/current RSS 和 memory max；
- I/O bytes；
- extraction、replay、prestate/lifecycle/impacts、pair、response、scorer、aggregation、commit 各阶段耗时；
- 每股票耗时分布和最慢股票列表；
- range hit/fallback 分布；
- worker utilization、failure/hidden failure/pending 数。

**Step 7: 比较表述**

允许：

```text
old run >5h38m and incomplete
new run actual completed wall
selected real small stocks legacy/optimized
selected real medium stocks legacy/optimized
stage/resource distributions
```

禁止：

- 把旧 5h38m 当完整 wall；
- 把机械线性外推当实测；
- 声称固定倍数加速而无完成基线；
- 声称完整单日做过 legacy/new 比较；
- 只凭小股票宣布解决。

**Step 8: Commit**

```bash
git add PLAN/evidence/<20260401-full-summary>.json \
        PLAN/formal-streaming-rollout-checklist.md \
        PLAN/RUNBOOK_服务器执行顺序.md \
        PLAN/单日真实性能测量_服务器执行说明.md
git commit -m "docs: record full 20260401 scorer acceptance"
```

### Task 15：用户 Gate 和 Q2 启动准备

**Files:**

- Modify: `PLAN/2026-07-22-2026Q2隔日与日内因子正式计算全流程PLAN.md`
- Modify: `scripts/run_2026q2_intraday_continuation.sh`

**Step 1: 汇总决策包**

必须包含：

- 6 只冻结真实小/中股票的 legacy/optimized exactness；
- 小股票组（含 002528）；
- 中等股票组（含 002811）；
- 2026-04-01；
- CPU/RSS；
- per-response variant；
- range hit/fallback；
- failure audit；
- remaining risks；
- estimated Q2 resource projection，明确标为 projection。

**Step 2: 等待用户批准**

未经用户明确批准：

- 不运行 labels；
- 不启动 Q2；
- 不归档停止 run；
- 不删除 canary artifacts。

**Step 3: 只有批准后更新 launcher**

launcher 绑定：

- approved SHA；
- approved config；
- approved handoff；
- new Q2 run id；
- new output root；
- exact manifest hashes。

**Step 4: Commit**

```bash
git commit -am "docs: prepare approved q2 intraday scorer rollout"
```

---

## 7. Evidence-triggered 后续优化

以下不在默认实施路径中。只有 Task 14 证明仍有瓶颈时才允许进入。

### 7.1 原生编译 response kernel

触发条件：

- fused/range 已启用；
- 完整 2026-04-01 仍由 fallback linear scan 主导；
- telemetry 证明 Python loop 是主要剩余时间；
- range fallback 原因主要是 exclusions/非单调，而不是逻辑错误。

候选：

- Numba；
- Cython；
- Rust extension。

选择前必须比较：

- Python 3.14 支持；
- build/deploy 复杂度；
- deterministic float；
- pickling/process pool；
- server environment；
- exactness。

不得仅因为“CPU 满”就引入 native dependency。

### 7.2 exclusion-aware 高级 range structure

触发条件：

- top-K fallback 比例高；
- fallback 主要由 trigger exclusions 引起；
- exact scan 仍占显著 wall。

候选：

- 节点存储更多 ordered candidates；
- 按 trigger-order 倒排；
- exclusion-aware segment tree；
- query-time merge。

必须继续保留 fused exact fallback，并在冻结真实小/中股票上与 legacy 比较；不新增人工 brute-force fixture。

### 7.3 非 response transforms 的列式化

触发条件：

- response 已不再主导；
- telemetry 指向其他 transform copy/row loops。

不得在 response 解决前扩大范围。

### 7.4 GPU

默认不触发。只有数据已经形成：

- 大型连续稠密数组；
- 极低 fallback；
- 可批量统一 kernel；
- 传输成本可忽略；

并且 CPU native 仍不满足实际需求时，才重新评估。

---

## 8. 服务器运行规范

### 8.1 连接和路径

```text
SSH alias=sirui-server
repo=/home/wenjie/hdd-store/sirui-quant-research
output root=/home/wenjie/hdd-store/outputs/sirui
environment=scripts/server-env.sh
```

所有命令从本地 PowerShell 发起。

### 8.2 禁止操作

服务器不得：

- commit；
- 修改 SSH config；
- 覆盖 dirty checkout；
- 删除旧停止证据；
- resume 旧 panel；
- 在前台长期阻塞 SSH；
- 不经 guard 启动 heavy task；
- 使用相同 output root 重跑；
- 自行扩大日期范围。

### 8.3 guard

每个 canary 必须：

- 独立 scope；
- memory max；
- timeout；
- CPU progress；
- log/progress/failure watched paths；
- exit manifest；
- resource samples；
- launcher command archive。

watchdog 不能把“cgroup CPU 增长”当作业务成功；它只证明进程有 CPU 活动。

### 8.4 终止

用户要求停止时：

1. 只读抓取 process/resource/log/progress/failure；
2. SIGSTOP outer launcher；
3. 通过 guard/scope SIGTERM；
4. 必要时 SIGCONT 使 pending SIGTERM 生效；
5. 验证 worker/forkserver/scope 全部退出；
6. 验证 hashes 稳定；
7. 不删除、不移动 artifacts；
8. 写 stop manifest；
9. 标记 incomplete/non-formal。

---

## 9. 每次 canary/单日必须报告的字段

### 9.1 身份

```text
local SHA
server SHA
branch
dirty status
run id
output root
config hash
registry hash
scorer registry hash
handoff hash
parameter hash
active inventory
exclusions
```

### 9.2 输入

```text
date
code count
order/trade/cancel rows
event rows
lifecycle rows
market impact rows
raw pairs
accepted pairs
batches
```

### 9.3 正确性

```text
computed/skipped/pending
174 active records
58 active specs
ctrl03
f42-f47
f38/f41/f51
NaN masks
response source
response anchor
local-best identities
aggregation
coverage
schema/hash
selected-stock legacy/optimized mismatch count
```

### 9.4 response

```text
context build seconds/bytes
compute groups
edges
queries
selected impacts sum/p50/p95/p99/max
fused scan seconds
range seconds
fast hits
fallbacks
exclusion rejects
per-output seconds
Pandas builds/copies/bytes
```

### 9.5 scheduler/error

```text
worker starts/completes/failures
current codes
consumer failures
failure JSONL path/hash
label-after-factor-failure count
max in-flight
max busy workers
materialized days
```

### 9.6 资源和阶段

```text
wall
CPU seconds
average effective cores
peak RSS
memory current/peak/max
I/O bytes
extraction
event conversion/replay
prestate/lifecycle/impacts
pair enumeration/dispatch/reduce
response
scorer
aggregation
day callback/commit
```

---

## 10. No-go 条件

出现任一项必须停止：

- active inventory 不等于动态期望；
- exclusions 漂移；
- calibration/parameter/handoff hash 不匹配；
- 任一冻结真实小/中股票 legacy/optimized mismatch；
- trigger exclusion 近似处理；
- NaN mask 漂移；
- tie winner 漂移；
- response anchor/source 漂移；
- factor failure 未即时持久化；
- factor failure 后 label 仍打印 complete；
- hidden failure count 非零；
- 正式 shard 在失败后可见；
- server checkout dirty；
- output root 已存在且身份不同；
- 发生 OOM；
- guard/watchdog 证据不完整；
- 完整 2026-04-01 中 001257 或其他 expected code 被跳过；
- 完整单日使用 `computed specifications=0`；
- 实现引入未批准的数学/参数/schema 变化。

---

## 11. 预期收益边界

可以合理预期：

- 一次构建 response context 消除重复 map/Series/set/Timestamp；
- fused variants 大幅减少相同 edge/impact 的重复扫描；
- range index 在 fast-path 命中时把长 impact interval 扫描变为 O(1)/O(log N)；
- 完整单日中的重股票长尾有机会显著下降；
- 即使仍慢，也能明确知道当前 stock/transform/impact interval；
- factor failure 不再被误报为“CPU-bound 且 errors=0”；
- aggregation/cache 次级成本下降；
- stalled day 不再无条件持有无用的第二日数据。

不能预先承诺：

- 固定倍数加速；
- 任一股票的具体完成时间；
- 2026-04-01 的具体 wall；
- Q2 总时长；
- range fast-path 命中率；
- GPU 级收益。

所有数字必须来自新的完成运行。

---

## 12. 最终实施顺序摘要

```text
Task 0  冻结身份、证据和动态 inventory
Task 1  即时持久化 factor failure，禁止失败后 label complete
Task 2  worker-native progress/telemetry/profiler
Task 3  每股票一个列式 ResponseStockContext
Task 4  按真实语义生成 ResponseReductionPlan
Task 5  fused exact-scan reference + 真实样本比较器
Task 6  f38/f41/f51 复用 response query
Task 7  p=1 exact range index + top-K/fallback
Task 8  移除 response 热路径 Pandas/candidate objects
Task 9  aggregation/cache 次级优化
Task 10 label-free canary + 可控 materialization
Task 11 全量本地测试和禁区检查
Task 12 少量真实小股票（含 002528）legacy/optimized 比较
Task 13 少量真实中等股票（含 002811）legacy/optimized 比较
Task 14 完整 2026-04-01 只跑 optimized，测时间和资源
Task 15 用户 Gate 后才准备 Q2 正式启动
```

最终完成定义：

```text
不是“测试通过”
不是“002528 变快”
不是“CPU 仍然很高”
不是“computed specifications=0 的单日完成”

而是：
统一正式生产路径
+ 冻结的少量真实小/中股票 legacy/optimized 数学和 schema exact
+ factor failure 即时可见
+ 不新增人工 scorer 正确性样例、不做 001257 独立测试
+ 2026-04-01 仅用 optimized 跑完全部 expected codes 和 active inventory
+ 完整单日 wall/CPU/RSS/I/O/stage/stock-tail 证据齐全
+ 完整证据可审计
+ 用户批准是否启动 Q2
```
