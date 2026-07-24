# 2026Q2 日内正式因子 Scorer 与 Response 全流程性能优化 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.
>
> **给实施 Codex：** 必须在独立 worktree 中使用 `executing-plans` 技能逐任务实施。每个任务必须先完成相应的结构/回归检查、确认失败原因、完成最小实现、运行指定测试并独立提交。任何真实样本 exactness、schema、inventory、calibration handoff、错误持久化或资源检查失败时必须暂停。不得在完整单日中跳过重股票，不得通过缩小正式研究范围、改变数学定义或关闭正式因子换取速度。完成少量真实小/中股票旧新算法比较，以及新算法完整 2026-04-01 单日验收后，必须等待用户明确批准，才能启动 2026Q2 三个月正式运行。

**Goal:** 在不改变 2026Q2 日内正式研究的因子数学定义、冻结参数、候选边语义、study exclusions、输出 schema 和校准 handoff 的前提下，消除无消费者的 L2 行保留、response/scorer 的重复 Python 扫描、过大的索引结构和隐藏错误；用少量真实小股票和中等股票证明旧新算法结果一致，再只用新算法跑完整 2026-04-01，取得真实完成时间、CPU、内存和阶段占用证据。

**Architecture:** 保留现有单日单表一次只读查询、bounded extraction、fused replay、stream pair generation、零全量 pair 落盘、在线 reducer、按日原子提交和 calibration handoff；把统一的 `09:45` 物化范围改为由 active consumer 推导的精确时间区间，使 factor-only 只保留 `<09:33`，未来带标签生产只额外保留 trade 的 `[09:44,09:45)`。新增每股票只构造一次的紧凑列式 `PairStockContext/ResponseStockContext`，按真正影响 response 结果的参数和规则生成 `ResponseReductionPlan`，让 f42–f47 及下游消费者共享 edge/action/impact primitives；先提供保持 legacy 运算顺序的 fused-scan reference，再以严格 local-best 上界剪枝和低内存分块安全上界树跳过不可能获胜的 edge/impact block。scheduler 必须即时持久化 factor failure/progress、按所有权释放已完成股票的原始 frame，并避免无收益的过深 compute queue。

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

- `build_labels=false` 时仍按 label target 把三张 L2 表统一读取、转换并复制到 `09:45`；
- `events_from_tables()` 在窗口切分前转换所有 future rows，`future_forbidden` 又复制 `09:33` 之后的行；
- 每 transform 重建 lifecycle/cancel-prestate map；
- 每 signature/transform 创建和复制 Pandas DataFrame；
- `MarketImpactIndex.between()` 每查询执行索引、排序和 `DataFrame.iloc`；
- 每 impact 重建 trigger-id set 和 Timestamp；
- 每 candidate 创建 Python dict，再构造 list 后 `max()`；
- f38、f41、f51 等下游 scorer 再次消费 unified response；
- aggregation 对齐、observability 和 full-vector hash 在重股票上重复执行；
- scorer-output cache 在 002528 为 `0 hit / 57 miss`，仍克隆并保留输出。

原方案复审后发现的新增风险：

- 每个 range-tree 节点保存固定 top-K candidate references，会产生 `O(impact_count × rule_count × K)` 的额外内存；
- 以 001257 的约 28 万 event 量级作压力估算，K=8 的完整双侧 12-rule segment tree 仅 int32 references 即可能约 768 MiB/股票，int64 约 1.5 GiB/股票；
- 16 个 worker 同时处理重股票时，仅该索引就可能增加约 12–24 GiB，不能作为默认正式结构；
- `p=1` 数学分离若改变浮点运算结合顺序，真实样本未出现 mismatch 仍不足以证明 bitwise exact；
- scheduler 预先为所有股票建立 `_PreparedCodeDay` 并持续保留 DataFrame 引用，`compute_queue_depth=32` 还会让额外 pending payload 长时间存活。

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
   - `build_labels=false`，输入契约为完整权威股票集合、每表每天一次查询、保留全部 `<09:33` 的 factor/context 行，不读取或保留只服务 label target 的 `09:33–09:45` 行；
   - 目标是测量真实 wall time、CPU、峰值 RSS、I/O、各阶段耗时和 stock-tail，并检查权威股票集合、输出 schema、active inventory、失败数和原子完成状态；
   - 正确性证据来自前面的少量真实小/中股票旧新比较，完整单日不再重复付出旧算法成本。

---

## 1. 不可变契约

### 1.1 研究语义不得改变

以下内容必须与 `a4f9d35e` 完全一致：

- evidence window `09:30:00 <= ts < 09:33:00`；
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

原实现的“所有表统一 `data_time < 09:45`”是数据访问实现，不是因子数学定义。本计划将其替换为以下不可变的 consumer-required interval contract：

```text
factor/context（无论是否 build labels）：
  order  : data_time < 09:33
  trade  : data_time < 09:33
  cancel : data_time < 09:33

intraday label（仅 build_labels=true）：
  anchor trades : data_time < 09:33
  target trades : 09:44 <= data_time < 09:45
```

因此：

- `build_labels=false` 的小/中股票比较和完整 2026-04-01 验收，三表均只查询/保留 `<09:33`；
- 未来 `build_labels=true` 的正式生产，order/cancel 只查询/保留 `<09:33`，trade 在同一个单日 SELECT 中查询/保留 `<09:33 OR [09:44,09:45)`；
- 每张表每天仍只能有一个成功 SELECT，不增加 L2 replay；
- `<09:30` 的 preopen/context 行属于 `<09:33`，必须继续保留；
- 不允许把 label target minute 提供给 factor consumer，也不允许把 `09:33–09:44` 无消费者 trade 或 `09:33–09:45` 无消费者 order/cancel 留到 event conversion；
- manifest 必须记录每表规范化 interval 列表、SQL/query fingerprint、读取/保留/丢弃行数，不能再只记录一个模糊的统一 upper bound。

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

任何 fast path 可以利用这一冻结事实，但不得反向修改参数以适应算法。本计划默认的分块安全上界树不依赖重新结合 `p=1` 浮点公式；只有 evidence 表明仍需进一步加速，且具备安全浮点误差界和 exact fallback 时，才允许启用可分离 `p=1` 高级索引。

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
- 在每个完整 range-tree 节点保存固定 top-K candidates；
- 仅凭 tolerance 或少量样本把浮点重排称为 exact；
- 将 float64 strength/score 降为 float32；
- 将 Doris 原始 order/trade/cancel 行写入磁盘缓存；
- 新建与正式 pipeline 分离的 benchmark-only scorer；
- 将 Pandas 微优化包装成根因解决；
- 启动三个月正式运行。

---

## 2. 当前调用链和复杂度

### 2.1 当前数据流

```text
L2 order/trade/cancel（当前三表统一 data_time < 09:45）
→ event conversion
→ window split（复制 context/evidence/future_forbidden）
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

当前 `formal_panel.py` 即使在：

```text
build_labels=false
```

时，也先把 `active_label_specs` 置空，再无条件调用包含 label target 的 `query_data_time_upper_bound()`，得到 `09:45`。随后 `FormalPanelConsumer` 对完整三表调用 `events_from_tables()`，`event_windows` 才把 `>=09:33` 行标成并复制为 `future_forbidden`。

因此现有完整单日的 50,557,839 行不仅包含正式因子需要的输入，还包含大量：

```text
09:33–09:45 order/cancel
09:33–09:44 trade
```

这些行既不参与 factor，也不参与当前 label-free 验收。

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
prepared.append(_PreparedCodeDay(item=_code_day_input(raw, code), ...))
prepared.sort(key=lambda value: (-value.item.input_rows, value.item.code))
```

这不仅是 heavy-first/LPT；`prepared` 为所有股票持有 `CodeDayInput`，`RawDaySlice.table_frames` 也继续持有相同 DataFrame。即使某股票已完成，其父进程引用仍可能直到整日结束才释放。`compute_queue_depth=32` 还使 16 个运行中任务之外的 pending payload 和序列化状态长时间存活。

LPT 的优点是通常有利于最终 makespan，缺点是首批 16 个 worker 可能全部处理重股票，长期没有轻股票 completion。

本计划不取消生产 LPT；可观测性通过：

- 独立 sentinel canary；
- worker start/progress；
- 即时 error persistence；

解决，而不是牺牲正式 makespan。

但本计划必须把调度列表改为只保存轻量：

```text
(code, input_rows)
```

在 submit 时才取得该股票 frame 的所有权，并在任务完成/失败后从父进程容器移除引用。默认 queue depth 调整为 `compute_workers` 或 `compute_workers + 2`，除非真实 telemetry 证明更深 queue 能提高吞吐。

---

## 3. 路线比较和架构决定

### 路线 0：先移除无消费者的 L2 行

优点：

- 从源头减少输入行数、父进程常驻内存、进程间 payload、event conversion 和 future-frame copy；
- 不改变 factor evidence、preopen context 或 label target；
- 未来带标签生产仍保持每表每天一个 SELECT。

缺点：

- 需要把 `DorisQuerySpec/QueryPlan` 从统一 upper bound 扩展为 allow-listed per-table intervals；
- query audit、manifest 和恢复兼容性需要同步升级；
- 必须在真实小/中股票上比较裁剪前后的完整 factor/label primitive，不能凭时间名称推断。

结论：这是本计划的 required input optimization，不是可选微调。若服务器 Doris 不接受 trade 的结构化 OR predicate，允许保持单 SELECT 到 `09:45`，但 parser 必须在物化前只保留 consumer-required intervals；不得回退为把无消费者行送入 worker。

### 路线 A：仅优化 Pandas copy/增加 batch size

优点：

- 修改小；
- exactness 风险较低。

缺点：

- 不消除多 variants 对相同 edge/impact 区间的重复扫描；
- 不改变 `Σ selected impacts` 的核心复杂度；
- 很难解释 001257 四小时长尾。

结论：只能作为配套优化，不能作为主路线。

### 路线 B：共享紧凑列式上下文 + fused exact scan

优点：

- 先消除重复 map、Series、Timestamp、set、dict 和 DataFrame；
- 多 response variants 可在一次 edge/impact traversal 中同时计算；
- 易于在冻结的真实小/中股票上与 legacy 做 exact 比较；
- 可作为任何后续 fast path 的正确性 reference。

缺点：

- 如果 impact interval 本身极长，仍然需要线性扫描区间。

结论：推荐作为必须完成的基础架构。

### 路线 C：严格 local-best 上界剪枝 + 分块安全上界树

优点：

- 在查询 impact 前即可跳过数学上不可能击败当前 local-best 的 edge/rule；
- 对剩余查询按 block 的安全理论上界整块剪枝，只有可能获胜的 block 才按 legacy 运算顺序精算；
- exclusion 直接在叶 block 检查，不需要每节点保存 K 个候选；
- 索引内存为 `O(block_count × rule_count)`，不再是 `O(impact_count × rule_count × K)`；
- 不依赖改变 `p=1` 浮点结合顺序；
- 最可能消除重股票非线性长尾。

缺点：

- 安全上界必须向上包住浮点误差；低估上界会导致错误剪枝；
- bound 与 current best 相等时仍需下降检查 tie；
- 当 current best 很低、strength 很稠密或时间衰减弱时，可能退化为扫描很多 block；
- 仍必须以 fused-scan 作为 exact fallback/reference。

结论：推荐作为默认正式 fast path，但不能直接替换 legacy。必须建立在路线 B 上，以：

```text
legacy
→ fused_scan
→ optimized（edge upper-bound pruning + block bound tree + fused exact fallback）
```

这是实现内部的逐级推进，不代表服务器要为每只股票运行三份完整任务；服务器验收只比较 legacy 与最终 optimized。

### 最终决定

采用：

```text
路线 0 先删除无消费者输入
路线 B 为必需基础
+ 路线 C 为默认低内存 exact fast path
+ 路线 A 中的低风险 copy/aggregation 清理
```

禁止把旧的“每节点 top-K range tree”作为默认实现。以 001257 量级作压力估算：

```text
N≈280,160 impacts/side
12 rules
2 sides
K=8
full binary tree

int32 candidate references ≈768 MiB/stock
int64 candidate references ≈1.5 GiB/stock
```

而 block size=128 时，约 2,189 blocks/side；保存 12-rule 的 node max/argmax 和少量边界元数据，索引应为 MiB 级。实现前必须以公式和实际 dtype 输出 `projected_index_bytes`，超过配置的 per-stock index budget 时 fail-closed 或只使用 fused scan。

任何 optimized exactness 失败时：

- 自动 fail-closed；
- 保留 fused-scan；
- 不回退到 legacy 多 variant 路径发布正式结果；
- 报告失败 case，等待修正。

---

## 4. 目标架构

### 4.1 `PairStockContext` 与 `ResponseStockContext`

新增文件：

```text
因子/algobench/src/algobench/formal_response_engine.py
```

建议核心类型：

```python
@dataclass(frozen=True)
class PairStockContext:
    order_ids: np.ndarray
    order_row_positions: np.ndarray
    submit_seq: np.ndarray
    submit_ts_ns: np.ndarray
    order_side_codes: np.ndarray

    cancel_order_ids: np.ndarray
    cancel_seq: np.ndarray
    cancel_row_positions: np.ndarray
    cancel_prestate_arrays: Mapping[str, np.ndarray]

    response: "ResponseStockContext | None"
    retained_bytes: int


@dataclass(frozen=True)
class ResponseStockContext:
    impact_by_side: tuple["ResponseImpactSideView", "ResponseImpactSideView"]
    rule_names: tuple[str, ...]
    retained_bytes: int


@dataclass(frozen=True)
class ResponseImpactSideView:
    source_positions: np.ndarray
    shock_seq: np.ndarray
    shock_ts_ns: np.ndarray
    trigger_offsets: np.ndarray
    trigger_order_ids: np.ndarray
    strengths: tuple["DenseOrSparseStrengthView", ...]
```

要求：

- 每股票只构造一次；
- 所有 15 个 pair transforms 共享 `PairStockContext` 中的 lifecycle/cancel/order lookup；
- 数组 dtype 固定；
- 数组只读；
- order lookup 使用排序 int64 arrays + 批量 `searchsorted`，或经 retained-bytes 证明更小的紧凑开放寻址表；不得默认创建 boxed-int Python dict；
- cancel identity 使用排序双列/结构化数组或经边界证明可逆的 packed key；不得默认使用 `dict[tuple[int,int], ...]`；
- trigger IDs 使用 CSR：连续 int64 `trigger_order_ids` + int32/int64 offsets；不得保留 `tuple[tuple[int,...], ...]`；
- `shock_seq` 严格递增；
- source-order/tie 语义可恢复；
- retained bytes 可审计；
- 不存 Pandas Series；
- 不在 edge loop 中调用 `pd.Timestamp()`；
- 不在 edge loop 中反复规范化 trigger IDs。

每个 strength column 必须根据真实 density 选择最省 retained bytes 的 exact 表示：

```text
dense:  float64 values[N]
sparse: int32/int64 source_positions[M] + float64 positive_values[M]
```

当前 legacy 明确跳过 `strength <= 0`，因此 sparse 只省略严格等于 0 的项，不得省略正数、做阈值截断或降为 float32。builder 必须记录每列 nonzero count/density 和 dense/sparse 两种估算字节，按较小者选择。

`SharedArtifacts` 可增加：

```python
pair_context: PairStockContext | None
```

但不得把 context 写入正式持久化 schema。

optimized 模式不得长期同时持有：

```text
完整 market_impacts Pandas DataFrame
+ 完整列式 ResponseStockContext
+ block index
```

推荐直接从 event-prestate/impact primitives 构造最终列式 context：event metadata 每个 shock 只存一次，B/S 作为 strength 的二维维度，不重复 date/code/schema/trigger object columns。若实现阶段必须先创建 DataFrame，则 context 构建完成、必要 invariant/hash 验证完成后必须释放 optimized 不再消费的 DataFrame；只有少量真实股票 legacy/optimized 比较可以保留 legacy adapter，且 retained bytes 必须单独记账。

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
3. 在任何 impact query 前计算 action-mode/output 的严格 upper bound；
4. 每个 kernel signature 计算一次 time component；
5. 每个 impact row 一次加载全部所需 strength columns；
6. 在标量/数组状态中维护各 output 的 best candidate；
7. 不创建 candidate dict/list；
8. 使用与 legacy 完全一致的 clip、浮点运算顺序和 tie；
9. 输出直接交给 bounded local-best reducer；
10. 支持在冻结真实股票上导出与 legacy 可逐项比较的中间结果。

#### 4.3.1 edge/action 严格上界剪枝

当前正式 response：

```text
score = strength × time_score × consistency
strength ∈ [0,1]
time_score ∈ [0,1]
consistency = clip(link_score × action_profile, 0, 1)
```

因此每个 edge/rule 有：

```text
score <= consistency
```

每个 output 的 cheap upper bound 是它实际 rules 对应 consistency 的最大值。只有：

```text
current_local_best_score > edge_output_upper_bound
```

时才允许剪掉该 edge/output；相等时仍可能由 `abs_delta_t_seconds`、replacement seq/order 等 local-best tie key 获胜，必须继续查询。

还必须：

- action profile 严格等于 0 时跳过该 action mode 的 rules；
- NaN/invalid action 不得被错误当成 0；
- 当前 local-best state 跨 batches 持续存在，不能每 batch 重置后再声称完成剪枝；
- 允许按 upper bound 从高到低处理同一 cancel anchor 的 edges，但在线 best update 必须使用完整 legacy local-best key，不能依赖处理顺序；
- 只有当所有 outputs/rules 均被剪掉时，才整条 edge 不执行 impact query。

### 4.4 低内存分块安全上界树

默认 optimized index 不保存每节点 top-K，也不预先持有完整：

```text
strength × shock_weight
```

数组。建议结构：

```python
@dataclass(frozen=True)
class ResponseImpactBlockIndex:
    block_size: int
    block_offsets: np.ndarray
    node_left_block: np.ndarray
    node_right_block: np.ndarray
    node_max_strength: np.ndarray
    node_argmax_source_position: np.ndarray
    retained_bytes: int
```

其中：

- `block_size` 初始候选为 128，只是性能参数，不影响结果；
- tree 建在 blocks 上，不建在每个 impact leaf 上；
- `node_max_strength` 维度为 `side × rule × node`，使用 float64；
- `node_argmax_source_position` 仅在能减少查询重算时保留，优先 int32，超界才用 int64；
- shock seq/ts 单调时，node 的最新 causal shock 可由 block/node 右边界取得，不重复存一份时间数组；
- partial boundary blocks 始终 exact scan；
- full blocks 通过树节点的安全 upper bound best-first 展开。

对给定 edge/rule/node：

```text
consistency_upper = clip(link_score × action_profile, 0, 1)
time_upper = legacy_hybrid_kernel(
    node_latest_causal_shock,
    action,
)
node_score_upper = upward_bound(
    node_max_strength × time_upper × consistency_upper
)
```

`max_strength` 和 `latest shock` 可以来自不同 impact，这只会让 bound 偏松，不会低估。trigger exclusions 在 bound 阶段忽略，同样只会偏松。

查询顺序：

```text
1. exact scan 两端 partial blocks，建立 current best
2. 将完整覆盖区间分解为 O(log block_count) 个 tree nodes
3. 按 node_score_upper 从高到低弹出
4. upper < current best：停止该 node/剩余更低 nodes
5. upper == current best：继续，保留 tie 获胜可能
6. internal node：展开 children
7. leaf block：按 legacy 运算顺序、exclusion 和完整 winner key exact scan
8. 无法证明安全 bound/单调性时：fallback 到 fused exact scan
```

该结构不依赖 `p=1` 分离，正式 `p=1` 仍保持不变；未来参数不是 p=1 时也不能因此静默改变结果。

context build 时必须计算：

```text
projected_topk_tree_bytes_int32
projected_topk_tree_bytes_int64
projected_block_tree_bytes
actual_block_tree_bytes
block_size
block_count
```

并设置显式 per-stock index budget。超过 budget 时不得 OOM 或偷偷缩小 K；直接只用 fused scan 并记录 `index_budget_fallback`。

### 4.5 exclusion、timestamp、浮点上界和 tie 的精确处理

不得使用“只取 top-1，冲突就当无结果”，也不得用有限 top-K exhausted 后假定没有候选。block leaf 必须检查该 block 内全部可能候选；node upper bound 无法排除时必须继续下降或 fused exact fallback。

安全上界必须用向 `+∞` 扩张的浮点运算实现，例如集中封装：

```python
def upward_product_bound(*values: float) -> float:
    ...
```

每次乘法后使用经代码审查证明足够的 `math.nextafter(value, math.inf)`/等价界，或使用更保守但已证明不会低估的 bound。若不能证明 bound 覆盖 legacy float64 结果，禁止剪枝并进入 fused scan。不得用经验 epsilon 直接减去或比较。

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
- 可证明单调时使用 block tree；
- 不可证明时按 monotonic segment 建 block tree，或 exact fallback；
- 不得静默假设。

optimized winner 的最终 score 必须对入选 candidate 重新使用 legacy 的：

```text
wall exp
event exp
sqrt(wall × event)
strength × time_score × consistency
clip
```

运算顺序。不得因为数学上 `p=1` 可分离而把重结合后的浮点值直接作为最终发布 score。

### 4.6 下游 response 复用

以下路径不得再次构建 lifecycle/cancel map 或重新扫描相同 impacts：

```text
f38 state_adaptive_run
f41 reactive_nonperiodic_run
f51 active_revision_cycle
```

推荐复用层级：

```text
PairStockContext
→ ResponseStockContext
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
pair_context_build_seconds
pair_context_retained_bytes
response_context_build_seconds
response_context_retained_bytes
response_plan_kernel_signature_count
response_plan_rule_count
response_output_count

response_edges_seen
response_edges_unavailable
response_edges_zero_action_skipped
response_edge_output_upper_bound_pruned
response_queries_avoided
response_query_count
response_selected_impact_rows
response_selected_impact_rows_max
response_selected_impact_rows_p50
response_selected_impact_rows_p95
response_selected_impact_rows_p99

response_fused_scan_seconds
response_block_query_seconds
response_block_nodes_pushed
response_block_nodes_pruned
response_block_leaf_scans
response_block_impacts_scanned
response_block_fused_fallbacks
response_block_fallback_reasons
response_exclusion_rejects
response_real_sample_mismatches

response_strength_nonzero_count_by_rule
response_strength_density_by_rule
response_strength_representation_by_rule
response_trigger_csr_bytes
response_dense_strength_bytes
response_sparse_strength_bytes
response_block_index_projected_bytes
response_block_index_actual_bytes
response_topk_tree_projected_bytes_int32
response_topk_tree_projected_bytes_int64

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

每个日期还必须记录输入和父进程所有权：

```text
query_intervals_by_table
query_rows_by_table
retained_rows_by_table
discarded_unconsumed_rows_by_table
factor_rows_by_table
label_rows_by_table
raw_day_parent_retained_bytes_current
raw_day_parent_retained_bytes_peak
compute_queue_depth
compute_payloads_in_flight
completed_stock_frames_released
```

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
- query interval contract 与 `build_labels` 一致；
- 每表每天仍为一次成功 SELECT；
- factor-only 为三表 `<09:33`，不再由 inactive label target 把 cutoff 抬到 `09:45`；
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

选股规模以 consumer-required factor interval 中实际保留的 `<09:33` order/trade/cancel/event rows 为准；同时在 manifest 记录旧统一 `09:45` query rows，便于量化输入裁剪收益，但不得再用无消费者 future rows 决定股票规模。

选择规则、候选排序、最终代码、读取行数、保留行数、丢弃行数和 input hash 必须先写入 evidence manifest，之后才能运行算法。不得根据耗时、是否报错或比较结果临时换样本。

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

legacy 与 optimized 必须接收完全相同的 `<09:33` factor input arrays/hash；不得让 legacy 读取 `09:45`、optimized 读取 `09:33` 后直接比较 wall time或输出。

要求逐只 exact；不得只比较最终日级三列而忽略中间 winner identity，也不得用 tolerance-based approximate equality 掩盖 tie/NaN 差异。任何 mismatch 都必须 fail-closed。

optimized 还必须证明：

- block upper-bound 剪枝只使用严格 `< current best` 的安全条件；
- final winner 使用 legacy 运算顺序重算；
- zero-action、edge upper-bound、node upper-bound、exclusion 和 fused fallback 计数自洽；
- 实际 block index bytes 未超过预算；
- optimized 模式未同时长期持有完整 impact DataFrame、context 和第二份 weighted-impact arrays。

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
- 完成/失败股票的父进程 frames 被释放；
- peak in-flight 不超过配置 queue depth；
- queue depth 接近 compute workers，且没有由 parent submit starvation 造成的空闲核。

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
- 三表查询/保留范围均为 `<09:33`；
- 新 output root；
- 新 guard；
- 记录完整 resource samples；
- 只保留一次完整 legacy 和一次完整 optimized 结果用于比较；
- 不写入正式 Q2 output root。

### Gate E：完整单日

2026-04-01 必须：

- 只启用最终 `optimized` 路径，不运行 legacy、shadow 或三模式重复计算；
- `build_labels=false`，三表使用 factor-only `<09:33` interval contract；
- 每表每天仅一次成功 SELECT，query/retained/discarded rows 和 interval fingerprint 完整；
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
- top-K full range tree 未构建；
- block index 总 bytes、context bytes、parent raw retained bytes 和释放计数完整；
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

**Step 4: 冻结输入区间和索引内存压力基线**

在 evidence 中记录：

```text
build_labels=false:
  order/trade/cancel = (-∞, 09:33)

build_labels=true:
  order/cancel = (-∞, 09:33)
  trade = (-∞, 09:33) ∪ [09:44, 09:45)
```

从当前 2026-04-01 telemetry 记录旧统一 `09:45` 三表行数；服务器首次新 canary 再补实际 query/retained/discarded counts。不得为了补 count 额外读取一次 L2。

同时用 001257 的 280,160 event 量级和实际 dtype 计算、写入：

```text
projected_topk_tree_bytes(K=8,int32/int64)
projected_block_tree_bytes(block_size=64/128/256)
proposed_per_stock_index_budget
```

该计算只用于容量设计，不运行 001257 legacy/optimized。

**Step 5: 运行 contract 测试**

```powershell
python -m pytest 因子/algobench/tests/test_intraday_continuation_contract.py -q
```

预期：PASS。

**Step 6: Commit**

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
query/read/retained/discarded rows by table
parent raw retained current/peak bytes
zero-action/edge-upper/block-upper/fallback counts
context/index projected and actual bytes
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

### Task 3：收紧 consumer-required L2 intervals、释放父进程 frames，并增加 label-free canary

**Files:**

- Modify: `lv2_snapshot_workspace/src/snapshot/io.py`
- Modify: `lv2_snapshot_workspace/src/snapshot/query_plan.py`
- Modify: `lv2_snapshot_workspace/src/snapshot/scheduler.py`
- Modify: `因子/algobench/src/algobench/formal_evaluation_specs.py`
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Modify: `因子/algobench/src/algobench/intraday_label_pipeline.py`
- Modify: `scripts/run_formal_panel.py`
- Modify: `scripts/run_2026q2_intraday_continuation.sh`
- Create: `scripts/run_formal_response_canary.sh`
- Test: `lv2_snapshot_workspace/tests/test_io.py`
- Test: `lv2_snapshot_workspace/tests/test_query_plan.py`
- Test: `lv2_snapshot_workspace/tests/test_scheduler.py`
- Test: `因子/algobench/tests/test_run_formal_panel.py`
- Test: `因子/algobench/tests/test_formal_panel_runner.py`
- Test: `因子/algobench/tests/test_intraday_label_pipeline.py`
- Test: `因子/algobench/tests/test_intraday_continuation_contract.py`

**Step 1: 定义结构化、allow-listed 时间区间**

扩展 query spec，不接受调用方传任意 SQL：

```python
@dataclass(frozen=True, order=True)
class DataTimeInterval:
    start_inclusive: str | None
    end_exclusive: str
```

要求：

- interval 与 query date 相同、精确到秒；
- 按时间排序、互不重叠；
- factor-only 每表恰为一个 `(-∞,09:33)` interval；
- build-labels 的 trade 恰为 `(-∞,09:33)` 与 `[09:44,09:45)`；
- order/cancel 不允许出现 label target interval；
- 每表仍生成一个 SELECT；
- SQL 只能由结构化 interval 生成括号内的 allow-listed `<`/`>= AND <` predicate；
- 继续禁止 SELECT *、JOIN、UNION、多日期和任意 SQL；
- query telemetry/manifest 记录规范化 intervals 和 fingerprint。

旧 `data_time_upper_bound` 只允许作为单个 `(-∞,upper)` interval 的兼容读取/manifest 解释；新正式 runner 不再用它表达多 consumer 输入。

**Step 2: 让 query contract 真正依赖 `build_labels`**

当前代码在 `active_label_specs=()` 后仍调用包含 label target 的统一 cutoff。改为：

```text
build_labels=false:
  all L2 tables -> (-∞,09:33)

build_labels=true:
  order/cancel -> (-∞,09:33)
  trade -> (-∞,09:33) ∪ [09:44,09:45)
```

若服务器 Doris 对结构化 trade OR predicate 的真实 canary 失败，允许在同一个 SELECT 中读取 `<09:45`，但 parser 必须在按 code 物化前丢弃 `09:33–09:44`；该 fallback 必须显式记录 `query_pushdown_fallback=true`、read/retained/discarded rows，不能把多余行送入 factor worker。

**Step 3: 冻结 canary contract**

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
query_intervals:
  order/trade/cancel=(-∞,09:33)
```

禁止：

```text
computed specs=0
partial factor list
reuse stopped output
```

只运行项目现有的 runner/scheduler 回归测试确认参数解析和 day atomicity，不新增人工 response/scorer 输入。

**Step 4: 独立 canary launcher**

launcher 只是正式 runner 的参数化入口，不复制 engine/scorer 逻辑。

**Step 5: 将 scheduler schedule 改为轻量所有权转移**

禁止在排序阶段为所有 code 创建长期存活的 `CodeDayInput`。改为：

```text
prepared = [(code, input_rows), ...]
sort by (-input_rows, code)
submit 时 RawDaySlice.take_code(code)
future 完成/失败后释放该 item/frame references
```

`take_code()` 必须：

- 每个 code 最多成功一次；
- 从三张 `table_frames` mapping 移除父容器强引用；
- 保留 query/row telemetry，不保留 raw-row 副本；
- 异常时不重新查询 L2；
- 不影响 day fail-closed/atomicity。

telemetry 记录：

```text
raw_day_parent_retained_bytes_current/peak
submitted_stock_frames
completed_stock_frames_released
compute_payloads_in_flight
```

默认：

```text
compute_queue_depth = compute_workers 或 compute_workers + 2
```

不得继续无证据固定为 32。若真实运行显示 parent submit 导致 worker 空闲，才允许逐级增加，并记录 throughput/RSS 对照。

**Step 6: materialization**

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

**Step 7: 运行测试**

```powershell
python -m pytest \
  lv2_snapshot_workspace/tests/test_io.py \
  lv2_snapshot_workspace/tests/test_query_plan.py \
  lv2_snapshot_workspace/tests/test_scheduler.py \
  因子/algobench/tests/test_run_formal_panel.py \
  因子/algobench/tests/test_formal_panel_runner.py \
  因子/algobench/tests/test_intraday_label_pipeline.py \
  因子/algobench/tests/test_intraday_continuation_contract.py \
  -q
```

这些测试验证 interval SQL 生成、单表单 SELECT、consumer projection、所有权释放、参数和原子性；不得新造 response/scorer 数学样例。interval 对最终因子结果的 exactness 仍由 Task 12–13 同一真实股票的旧统一读取投影与新 interval 输入 hash/输出比较证明。

**Step 8: Commit**

```bash
git add scripts/run_formal_response_canary.sh
git commit -am "perf: prune unused l2 intervals and release stock frames"
```

### Task 4：建立紧凑共享 `PairStockContext/ResponseStockContext`

**Files:**

- Create: `因子/algobench/src/algobench/formal_response_engine.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_pair_reducers.py`
- Modify: `因子/algobench/src/algobench/formal_impacts.py`
- Test: `因子/algobench/tests/test_formal_response_engine.py`
- Test: `因子/algobench/tests/test_formal_scorers.py`
- Test: `因子/algobench/tests/test_formal_impacts.py`

**Step 1: 写 context 结构和接口回归检查**

只检查软件结构，不把人工数据当数学正确性证据：

- 每只股票只构建一次 context；
- 所有 active pair transforms 共享 order/lifecycle/cancel lookup；
- 数组为 read-only；
- retained bytes 可统计；
- timestamp 使用现有 ns dtype；
- lifecycle/cancel/trigger 字段和现有生产接口一致；
- 不存在 boxed-int lifecycle dict、tuple-key cancel dict 或 tuple-of-tuples trigger store；
- trigger CSR offsets 与 flattened IDs 完整覆盖 source impacts；
- 每个 strength column 的 dense/sparse 选择只依据严格零值 density 和 retained bytes；
- scorer/reducer 共享同一个 context identity；
- context 不被落盘到正式输出。

不得为这一步新增人工 edge、shock、tie 或 exclusion scorer 样例。新旧数学结果是否一致，统一在 Task 12–13 的真实股票比较中证明。

**Step 2: 实现 context builder**

接口：

```python
def build_pair_stock_context(
    artifacts: SharedArtifacts,
) -> PairStockContext:
    ...
```

只构建一次，并由 `SharedArtifacts`/`PairReducerSink.bind_context()` 共享。

**Step 3: 构建低对象 impact representation**

将 response 所需 impact metadata 存一次，B/S 进入 strength side dimension；trigger IDs 转 CSR；每列 strength 在 dense/sparse 表示间按实际 bytes 选择。禁止：

```text
float32 strength
positive-value thresholding
Python object trigger tuples
为每个 kernel 复制完整 weighted-impact arrays
```

optimized 模式完成 context/invariant 后必须释放完整 market-impact DataFrame，或证明仍有 active non-context consumer。实际同时驻留 bytes 写入 telemetry。

**Step 4: Legacy adapter**

提供只用于 Task 12–13 真实股票旧新比较的 adapter，使 legacy scorer 可从 context 重建等价 view。不得在正式 fast path 中重新创建完整 DataFrame。

**Step 5: 证明 source order**

当前 market impacts 以：

```text
B, S, B, S, ...
```

交错生成。通过生产数据 invariant/运行期断言证明每 side positions 已有序后，才允许移除每查询 `np.sort()`；否则保留排序或改用稳定 positions。

**Step 6: 运行测试**

```powershell
python -m pytest \
  因子/algobench/tests/test_formal_response_engine.py \
  因子/algobench/tests/test_formal_scorers.py \
  因子/algobench/tests/test_formal_impacts.py -q
```

**Step 7: Commit**

```bash
git add 因子/algobench/src/algobench/formal_response_engine.py \
        因子/algobench/src/algobench/formal_engine.py \
        因子/algobench/src/algobench/formal_pair_reducers.py \
        因子/algobench/src/algobench/formal_impacts.py \
        因子/algobench/tests/test_formal_response_engine.py \
        因子/algobench/tests/test_formal_scorers.py \
        因子/algobench/tests/test_formal_impacts.py
git commit -m "perf: build one compact pair response context per stock"
```

### Task 5：生成语义最小化的 `ResponseReductionPlan`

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
- f50 `unexpected_response` 因 study exclusion 不得进入当前 compute plan；
- historical response-latency baseline 不得因通用代码存在而加载；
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

### Task 6：实现 fused exact-scan reference 和严格 edge 上界剪枝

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
- current local-best 跨 batches 持续存在；
- zero-action 与 edge upper-bound 使用独立计数；
- 只有 `current_best > upper_bound` 才剪枝，相等不剪；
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

**Step 3: 实现 zero-action 和 edge/output upper-bound pruning**

为每个 edge 一次计算：

```text
aggressive consistency
retreat consistency
queue consistency
每个 output 的 max consistency upper bound
```

执行规则：

- action profile `==0` 时跳过对应 rules；
- action profile/edge score NaN 维持 legacy unavailable/NaN 语义；
- `current_local_best_score > output_upper_bound` 时跳过该 output；
- 相等时继续；
- 全部 outputs 被跳过才不查询 impacts；
- best-state update 仍使用 legacy 完整 local-best tie key。

Task 12–13 真实股票必须验证：

```text
edges_seen
zero_action_skipped
edge_output_upper_bound_pruned
impact_queries_avoided
```

计数闭合且 legacy/optimized winner exact。

**Step 4: 增加实现模式**

```text
response_execution_mode=legacy
response_execution_mode=fused_scan
response_execution_mode=optimized
```

默认仍为 legacy，直到 Gate B 的真实小/中股票 exactness 完成。

**Step 5: 真实股票比较器 fail-closed**

比较：

- edge identities；
- scores；
- anchors；
- sources；
- NaN masks；
- local-best outputs。

任何 mismatch 抛出带 code/date/output/edge 的异常。比较器只在 Task 12–13 的入选真实股票上运行；完整 2026-04-01 不启用 shadow。

**Step 6: 运行测试**

```powershell
python -m pytest \
  因子/algobench/tests/test_formal_response_engine.py \
  因子/algobench/tests/test_formal_response_scorers.py \
  因子/algobench/tests/test_formal_layer2_scorers.py -q
```

**Step 7: Commit**

```bash
git commit -am "perf: fuse response scans and prune impossible edges"
```

### Task 7：让下游 f38/f41/f51 复用 response query

**Files:**

- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/src/algobench/formal_response_engine.py`
- Test: `因子/algobench/tests/test_formal_response_scorers.py`
- Test: `因子/algobench/tests/test_formal_chain_scorers.py`

**Step 1: 定义真实运行中的调用次数断言**

Task 12–13 的真实股票 telemetry 必须验证：

- `_lifecycle_by_order()` 不再为每个 downstream scorer 重建；
- `_cancel_prestate_map()` 不再重复；
- 非 response pair transforms 也复用 `PairStockContext` 的基础 lookup；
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

### Task 8：实现低内存分块安全上界树

**Files:**

- Modify: `因子/algobench/src/algobench/formal_response_engine.py`
- Test: `因子/algobench/tests/test_formal_response_engine.py`

**Step 1: 实现 block layout 和内存预算**

实现 block size 可配置的 side/rule block tree，默认候选 128。构建前计算：

```text
top-K full-tree projected bytes（仅审计，不构建）
block-tree projected bytes
per-stock index budget
```

实际结构只保存 node max strength、可选 argmax source position 和必需边界；不保存每节点 top-K，不保存 per-kernel full weighted arrays。超过 budget 时记录 `index_budget_fallback` 并使用 fused scan。

**Step 2: 实现向上包住误差的 node bound**

集中实现 `upward_product_bound()`。node bound 使用：

```text
max_strength
latest causal shock 可达到的 legacy time kernel
edge/action consistency
```

并保证不会低估任何 node candidate。无法证明、NaN、timestamp 非单调或 segment invariant 失败时必须 fused fallback。

**Step 3: 实现 best-first query**

- 两端 partial blocks exact scan；
- full interval 分解为 tree nodes；
- upper 从高到低展开；
- `upper < current best` 才停止；
- `upper == current best` 继续；
- leaf block 内检查全部正 strength candidate、CSR trigger exclusion、hard boundary 和 legacy winner key；
- 最终 winner 用 legacy 浮点运算顺序重算。

**Step 4: 接入 fallback 与 telemetry**

实际生产股票必须记录：

- nodes pushed/pruned；
- leaf blocks/impacts scanned；
- zero-action/edge-upper avoided queries；
- exclusion rejects；
- non-monotonic、unsafe-bound、index-budget fallback；
- fallback fused exact scan 时间；
- projected/actual index bytes；
- strength density/representation。

这些结构和控制流可由现有接口回归测试检查；不得新增随机 property、人工非单调 timestamp 或人工 exclusion 数学样例。最终结果 exactness 由 Task 12–13 的真实股票 legacy/optimized 比较确认。

**Step 5: 模式**

```text
response_execution_mode=optimized
```

active 模式也必须保留 fallback。

**Step 6: 运行结构回归测试**

```powershell
python -m pytest 因子/algobench/tests/test_formal_response_engine.py -q
```

本测试只证明接口、模式和 fallback 控制流没有软件回归，不宣称证明 response 数学正确。

**Step 7: Commit**

```bash
git commit -am "perf: add low-memory exact response block index"
```

### Task 9：移除 response 正式热路径的 DataFrame/candidate objects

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

### Task 10：优化 aggregation 和零命中 scorer cache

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
  因子/algobench/tests/test_intraday_label_pipeline.py `
  lv2_snapshot_workspace/tests/test_io.py `
  lv2_snapshot_workspace/tests/test_query_plan.py `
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
- no arbitrary SQL/UNION/multi-date query；
- one SELECT per table/day preserved；
- build_labels=false 不再读取/保留 `09:33–09:45`；
- build_labels=true 只额外保留 label target trade minute；
- no full-node top-K range tree；
- no float32 strength/score；
- no Python tuple-of-tuples trigger store in optimized context；
- no simultaneous retained full impact DataFrame + context + weighted-impact duplicate；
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

从 2026-04-01 权威输入 inventory 读取各股票 `<09:33` 的 `order/trade/cancel/event rows`，同时记录旧统一 `<09:45` read rows 和新 interval retained/discarded rows，固定：

- `002528`；
- 与 `002528` 事件行数规模相近的 2 只股票。

先把选择规则、候选排序、最终代码、输入行数和输入 hash 写入 evidence manifest，再运行算法。不得看完耗时或结果后换股票。

**Step 3: 每只股票只运行 legacy 与 optimized**

两条路径都：

- 使用同一份 `<09:33` factor input arrays/hash 及相同参数/handoff；
- `build_labels=false`；
- 运行完整 active factor/scorer；
- 使用独立 output root 和 guard；
- 不运行额外 fused/block-index/shadow 第三份完整计算。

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

还必须比较 interval projection：

- 旧统一 `<09:45` 输入经 formal window 投影后的 factor/context identity；
- 新 `<09:33` query/retained 输入 identity；
- events/prestate/lifecycle/pair/impact/final outputs。

二者不 exact 时不得把差异归因于“只是 query 优化”。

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

同样先写选择规则、候选排序、最终代码、`<09:33` 输入行数、旧 read rows、新 retained/discarded rows和 input hash，后运行，禁止结果导向换样本。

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
- zero-action/edge-upper/block-node/leaf/fused fallback；
- strength density/representation；
- context/block-index projected/actual bytes；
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
query_intervals(order/trade/cancel)=(-∞,09:33)
```

避免 label progress 混淆 factor completion，也避免为了“验证正确性”再次支付完整旧算法成本。完整单日不得运行 legacy、fused shadow 或 block-index shadow。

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
- query intervals 和 per-table read/retained/discarded rows；
- parent raw retained current/peak bytes 和 released-stock count；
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
- zero-action/edge-upper/block-node/leaf/fused fallback 分布；
- strength density/dense-sparse 选择；
- context/block index projected/actual bytes；
- parent raw retained bytes、queue depth、in-flight/released frames；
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
- query/read/retained/discarded interval rows；
- zero-action/edge-upper/block-node/leaf/fused fallback；
- context/index/parent raw retained bytes；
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

- fused/block index 已启用；
- 完整 2026-04-01 仍由 fallback linear scan 主导；
- telemetry 证明 Python loop 是主要剩余时间；
- block fallback 原因主要是 exclusions/非单调/loose bounds，而不是逻辑错误。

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

### 7.2 经浮点误差证明的 `p=1` 高级索引

触发条件：

- 默认 block tree 的 leaf impacts scanned 仍占 response wall 的显著多数；
- edge upper-bound 已生效；
- block bounds 因过松而不能剪枝，不是实现错误；
- context/index memory 仍有明确余量。

候选：

- 利用 `p=1` 数学可分离性生成候选顺序；
- node 保存单 argmax、按冲突 winner 动态下降 children；
- 用经证明的向上/向下浮点区间判断 candidate identity 是否无歧义；
- 近 tie、浮点界重叠、exclusion 复杂时回到默认 block/fused exact path。

仍然禁止每个完整 node 保存固定 top-K。高级索引不得把重结合后的 score 直接发布；final candidate 必须用 legacy 运算顺序重算。必须继续保留 block/fused exact fallback，并在冻结真实小/中股票上与 legacy 比较；不新增人工 brute-force fixture。

### 7.3 `PairScorePlan` 与非 response reducers 列式化

触发条件：

- response 已不再主导；
- telemetry 指向 6 pair signatures 的重复 component/copy、group reducer 或 burst reducer。

候选：

- 按唯一 `(sequence, theta_wall, theta_events, p)` 计算 time component；
- 按唯一 `(quantity_component, theta_qty)` 计算 quantity component；
- 按唯一 `theta_price` 计算 price component；
- 六个 signatures 只组合已有只读 arrays，不各自 `base_frame.copy()`/`score_candidate_components(copy)`；
- `_BoundedGroupReducer` 用固定容量、有完整 deterministic key 的 heap/map，finish 时才创建 DataFrame；
- burst union-find 在真实 telemetry 证明显著时才改为 dense integer arrays。

不得在 response 解决前扩大范围。

### 7.4 worker 回收与 memory-aware LPT

触发条件：

- 完成股票的父进程 frames 已释放；
- queue depth 已接近 compute workers；
- block/context bytes 已受控；
- cgroup current RSS 仍随已完成重股票只升不降，或 heavy-first 同时峰值逼近 memory budget。

候选：

- `max_tasks_per_child` 在处理若干重股票后回收 worker；
- 只对超过输入/estimated-context threshold 的 heavy tasks 使用短寿命 worker；
- 在不降低 16 核 busy utilization 的前提下，对首批任务限制同时 active 的超重股票数；
- 用 `accepted_edges × estimated_block_queries`/真实历史 telemetry 改进 raw-row LPT weight。

不得仅为更早看到 completion 而降低总体并行度。任何 memory-aware 调度必须同时报告 makespan、busy cores 和 peak/current RSS。

### 7.5 GPU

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
query intervals by table
query/read/retained/discarded order/trade/cancel rows
factor rows by table
label rows by table
query interval fingerprint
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
pair/response context build seconds/bytes
compute groups
edges
zero-action skips
edge/output upper-bound prunes
queries avoided
queries
selected impacts sum/p50/p95/p99/max
fused scan seconds
block query seconds
block nodes pushed/pruned
leaf blocks/impacts scanned
fused fallback counts/reasons
exclusion rejects
strength nonzero density/representation
trigger CSR bytes
top-K projected bytes（审计值，不构建）
block index projected/actual bytes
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
compute queue depth
parent raw retained current/peak bytes
submitted/in-flight/released stock frames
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
- edge/node upper bound 可能低估 legacy score；
- `upper == current best` 时被错误剪枝；
- final optimized score 未按 legacy 浮点顺序重算；
- NaN mask 漂移；
- tie winner 漂移；
- response anchor/source 漂移；
- factor failure 未即时持久化；
- factor failure 后 label 仍打印 complete；
- hidden failure count 非零；
- 正式 shard 在失败后可见；
- server checkout dirty；
- output root 已存在且身份不同；
- `build_labels=false` 仍把 `09:33–09:45` 行送入 factor worker；
- build-labels query interval 与冻结 anchor/target 不一致；
- 每表每天出现多于一个 L2 SELECT；
- 原始 L2 行被写入磁盘缓存；
- optimized 构建完整节点 top-K range tree；
- strength/score 被降为 float32 或按正数阈值裁剪；
- context 使用 tuple-of-tuples trigger objects 或无预算 Python lookup 大表；
- optimized 长期同时保留完整 impact DataFrame、context 和 weighted-impact duplicate；
- block index actual bytes 超过 budget 且未 fused fallback；
- 发生 OOM；
- guard/watchdog 证据不完整；
- 完整 2026-04-01 中 001257 或其他 expected code 被跳过；
- 完整单日使用 `computed specifications=0`；
- 实现引入未批准的数学/参数/schema 变化。

---

## 11. 预期收益边界

可以合理预期：

- consumer-required intervals 减少无用 L2 行的物化、event conversion、future copy 和 worker payload；
- 一次构建紧凑 pair/response context 消除重复 map/Series/set/Timestamp，并降低 trigger/side/object 内存；
- fused variants 大幅减少相同 edge/impact 的重复扫描；
- strict local-best upper bound 在 impact query 前跳过不可能获胜的 edge/output；
- block upper-bound tree 在不构建大 top-K 索引的前提下整块跳过不可能获胜的 impacts；
- 完整单日中的重股票长尾有机会显著下降；
- 即使仍慢，也能明确知道当前 stock/transform/impact interval；
- factor failure 不再被误报为“CPU-bound 且 errors=0”；
- aggregation/cache 次级成本下降；
- 完成股票的父进程 raw frames 可逐步释放，queue 不再无证据保留 32 个 payload；
- stalled day 不再无条件持有无用的第二日数据。

不能预先承诺：

- 固定倍数加速；
- 任一股票的具体完成时间；
- 2026-04-01 的具体 wall；
- Q2 总时长；
- edge/block 剪枝命中率；
- 输入 interval 能减少的具体行数；
- GPU 级收益。

所有数字必须来自新的完成运行。

---

## 12. 最终实施顺序摘要

```text
Task 0  冻结身份、证据和动态 inventory
Task 1  即时持久化 factor failure，禁止失败后 label complete
Task 2  worker-native progress/telemetry/profiler
Task 3  consumer-required L2 intervals + 父进程 frame 释放 + label-free canary
Task 4  每股票一个紧凑 PairStockContext/ResponseStockContext
Task 5  按真实语义生成 ResponseReductionPlan
Task 6  fused exact-scan reference + 严格 edge upper-bound + 真实样本比较器
Task 7  f38/f41/f51 复用 response query
Task 8  低内存 block 安全上界树 + fused exact fallback
Task 9  移除 response 热路径 Pandas/candidate objects
Task 10 aggregation/cache 次级优化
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
+ factor-only/label 输入区间精确且每表每天一次查询
+ 无 full-node top-K 大索引、无 unsafe 浮点剪枝
+ 不新增人工 scorer 正确性样例、不做 001257 独立测试
+ 2026-04-01 仅用 optimized 跑完全部 expected codes 和 active inventory
+ 完整单日 wall/CPU/RSS/I/O/stage/stock-tail 证据齐全
+ 完整证据可审计
+ 用户批准是否启动 Q2
```
