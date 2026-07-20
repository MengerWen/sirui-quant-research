# 候选边 NumPy/Arrow 分块重构 Implementation Plan

> **For Codex:** REQUIRED SKILL: Use `executing-plans` to implement this plan task-by-task in a dedicated worktree. Do not start the 728-day formal run while implementing this plan.

**Goal:** 在不改变候选边集合、评分/匹配/因子结果或正式任务范围的前提下，把旧 `pair_candidates_v1` 的 33 个逐边字段重构为 `pair_candidates_v2` 的 15 个持久化基础字段、6 个按批次派生字段和 3 个文件级元数据，并把撤单—替换订单候选构造、评分和写出改造成 NumPy/Arrow 分块流水线，使固定单日 `2020-01-02` 能在 100 GiB cgroup 限额内完整跑完，得到可信的完整单日耗时、峰值内存和产物大小。

**Architecture:** 订单、撤单和子事件先转为列式 NumPy 数组；用 `searchsorted` 建立时间窗和事件窗的候选索引；按撤单批次生成有界的候选对数组，只持久化经使用审计确认的 15 个逐边基础字段，并写成 Arrow RecordBatch/`pair_candidates_v2` Parquet。6 个评分所需派生量按批次计算，`schema_version`、`date`、`code` 和审计计数写入文件元数据/manifest。生产评分器逐批读取、小型 DataFrame 兼容现有评分逻辑，并即时完成 `local_best` 归并或专用聚合；旧 v1 文件保持可读，只有测试和显式旧接口允许物化完整旧式 DataFrame。

**Tech Stack:** Python 3.14（服务器当前环境）、NumPy、PyArrow/Parquet、Pandas（仅兼容边界）、pytest、现有 systemd/cgroup guard 与单日 benchmark 工具。

---

## 0. 执行摘要

这不是一次“把 Pandas 换成 NumPy”的机械重写，而是对候选边数据生命周期的重构：

```text
L2 单股票日事件
  → 生命周期列式化
  → 撤单锚点列式化
  → searchsorted 构造有界候选索引
  → NumPy 批量合法性过滤与 15 个基础列生成
  → pair_candidates_v2 Arrow RecordBatch / 临时 Parquet
  → 按批次生成 6 个评分派生列
  → 分块评分、local_best 或专用聚合
  → 原有因子结果与精简后的 pair_candidates_v2 Parquet
```

本计划必须同时满足以下四件事：

1. **内存问题得到真实修复。** 不再为每条候选边创建 Python dict，也不让完整候选 dict 列表和完整 DataFrame 同时驻留。
2. **研究语义不变。** 候选边合法性、顺序、分数、匹配和因子结果必须与 revision `bbb91259eed08256d01ee4574fd161869f61fcfe` 一致；schema 变化通过显式 v2 和兼容读取管理，不能冒充 v1。
3. **列生命周期得到审计。** 不把“旧 schema 中存在”误当成“必须逐边持久化”；无生产消费者的字段删除，文件级字段移出行，确定性派生字段按批次计算。
4. **不误判全量任务已经可跑。** 即使内存修复成功，当前证据仍投影出约 12.4 TiB 的 728 日旧候选边产物；新 v2 的完整单日大小和全量存储投影尚未实测前，不得启动正式全量任务。

mentor 已确认的技术方向是本计划的强制约束：

```text
NumPy/Arrow 负责大规模候选构造
→ 分块过滤和计算
→ 必要时构造有界大小的 DataFrame
→ 交给现有评分、校验或 Parquet 接口
```

具体必须做到：

1. 订单时间、序号、价格和数量预先转换成 NumPy 数组。
2. 用 `searchsorted` 定位合法时间窗和事件窗，禁止每个撤单扫描全部订单。
3. 按撤单批次向量化筛选。
4. 每列单独生成数组，禁止逐候选边创建 dict。
5. 每个分块及时评分、聚合或写出。
6. 仅在兼容现有接口时临时创建有界 DataFrame。
7. 完整候选表和 Python dict 列表不得同时驻留。

---

## 1. 项目、自本地到服务器的关系

### 1.1 本地代码位置

用户看到并交给 Codex 操作的路径是：

```text
D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research
```

该路径链接到本机实际 Git 工作目录：

```text
D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\sirui-quant-research
```

两者是同一份本地工作树的两个入口，不是两份需要相互复制的代码。Codex 只能修改本地工作树，不能直接连接公司服务器。

### 1.2 服务器代码与产物位置

服务器有一份独立 checkout：

```text
/home/wenjie/hdd-store/sirui-quant-research
```

服务器 Python：

```text
/home/wenjie/hdd-store/.venvs/sirui/bin/python
```

服务器输出与 scratch：

```text
/home/wenjie/hdd-store/outputs/sirui
/home/wenjie/hdd-store/scratch/sirui
```

本地代码和服务器代码之间不存在实时文件系统共享。正确同步关系是：

```text
本地 Codex 修改
→ 本地测试
→ Git commit
→ 用户将同一 revision 同步到服务器
→ 服务器 git rev-parse HEAD 核对 revision
→ 服务器运行
→ 用户把日志/JSON/摘要复制回对话分析
```

不论实际使用 `git pull`、压缩包还是其他文件同步方式，**Git commit SHA 是唯一一致性凭据**。服务器产物不提交到 Git，也不会自动回到本地。

### 1.3 当前基准 revision

本计划编写时，本地工作树为：

```text
revision=bbb91259eed08256d01ee4574fd161869f61fcfe
branch=main
status=clean
```

实现必须在专用 worktree/branch 中进行，不直接在 `main` 上边写边试。

---

## 2. 正式任务目标和当前进度

### 2.1 最终任务

最终任务是生成正式因子 panel 及其下游所需产物。原计划训练区间约有 728 个交易日，后续还包括 Stage 2、校准或其他消费步骤。

### 2.2 已完成

- 本地项目已迁移到服务器可执行环境。
- L2/L1 数据库环境变量和服务器 Python 已验证。
- 服务器 guard、watchdog、scheduler telemetry 和单日 benchmark 工具已经建立。
- scheduler 已固定 `materialized_day_limit=1`，避免多个完整交易日同时物化。
- 已用固定日期、固定并发、固定 100 GiB 内存上限做过一次真实性能测量。

### 2.3 尚未完成

- 完整单日 benchmark 尚未成功。
- 正式 728 日任务尚未开始。
- Stage 2 等后续正式任务尚未开始。
- 全量候选边存储策略尚未决定。

当前阶段是：

```text
迁移和运行保护已完成
→ 单日真实性能测量失败并定位到候选边内存路径
→ 现在执行本计划的算法/数据结构重构
→ 重跑完整单日
→ 再决定正式任务范围和存储方案
```

---

## 3. 当前事故证据

固定 benchmark：

```text
date=2020-01-02
revision=bbb91259eed08256d01ee4574fd161869f61fcfe
extract_workers=4
compute_workers=8
parser_threads=8
MemoryMax=100G
resume=false
```

结果：

| 指标 | 实测 |
|---|---:|
| 状态 | FAIL |
| 已完成股票日 | 1713 / 2182 |
| 完成率 | 78.506% |
| 墙钟时间 | 1h 45m 02.2s |
| cgroup 峰值内存 | 100.00 GiB |
| CPU 消耗 | 12.98 core-hours |
| 平均 CPU 核数 | 7.41 |
| 进程峰值 | 144 |
| 部分产物 | 13.701 GiB / 6,854 files |
| `pair_candidates` | 13.080 GiB / 1,714 files |
| `placebo_sufficient` | 0.620 GiB / 5,139 files |
| guard 退出码 | 137 |
| 终止原因 | `memory_max_guard_cleanup` |
| `memory.events.max` 增量 | 326 |
| kernel/cgroup OOM kill | 0 |

这不是 watchdog 卡死，也不是 Linux 内核 OOM。作业持续有进度，但反复触碰 100 GiB cgroup 上限，最后由项目 guard 清理。

内存曲线同时表现出常驻基线抬升和大幅瞬时复制：

```text
39.94 min: current 70.09 GiB, historical peak 93.69 GiB
99.99 min: current 80.97 GiB
105.01 min: current 94.59 GiB
最大 5 秒上升: +13.91 GiB
最大 5 秒下降: -22.70 GiB
最终精确 cgroup peak: 100.00 GiB
```

部分产物按完成比例线性投影：

```text
完整单日候选及其他产物 ≈ 17.45 GiB
完整单日 CPU ≈ 16.53 core-hours
728 个相近日 ≈ 12.4 TiB、12,034 core-hours
```

这些投影不是预测，但足以说明：

- **直接重跑全量是不允许的。**
- **单纯把 8 个 compute worker 降到 4 个可能降低同时峰值，但不能消除单股票候选构造的 Python 对象放大和进程内残留。**
- **NumPy/Arrow 与 33 列审计不会减少候选边行数；v2 会减少行宽，但能否把旧 12.4 TiB 投影降到可接受范围必须由完整单日实测决定。**

---

## 4. 已定位的代码问题

### 4.1 候选构造是三层 Python 对象循环

文件：

```text
因子/algobench/src/algobench/formal_pairing.py
```

当前 `build_pair_candidates()`（基准 revision 的约第 92–269 行）执行：

```python
orders = list(work.itertuples(index=False))
rows: list[dict[str, object]] = []

for old in orders:
    for cancel in old.cancel_events:
        for replacement in orders:
            # Python 标量合法性判断
            rows.append({...33 列...})

result = pd.DataFrame(rows, columns=PAIR_CANDIDATE_COLUMNS)
return _normalise_pair_candidates(result)
```

主要问题：

- 每个撤单遍历全部订单，复杂度近似 `O(撤单数 × 订单数)`。
- 每条候选边是一个 33 列 Python dict，键、标量和对象引用开销远大于原始数值。
- `pd.DataFrame(rows)` 创建新列存储时，dict 列表仍然存活。
- `_normalise_pair_candidates()` 再执行一次全表选择、copy 和逐列转换。
- 8 个计算进程并发时，多个股票的瞬时放大叠加。

### 4.2 评分再次复制并逐行执行 Python

同文件 `score_candidate_components()`（约第 287–370 行）：

- 先 `candidates.copy()`。
- 多个 Pandas `.map(lambda ...)`。
- 最终用 `[edge_score(row) for row in result.itertuples()]` 逐行评分。

同一股票的候选表会被多个 scorer 以不同参数反复筛选、copy 和评分。

### 4.3 候选表既是运行时输入，也是持久化契约

以下代码依赖 `pair_candidates_v1`：

- `因子/algobench/src/algobench/formal_engine.py`
- `因子/algobench/src/algobench/formal_scorers.py`
- `因子/algobench/src/algobench/formal_panel.py`
- `因子/algobench/src/algobench/formal_placebo.py`
- `因子/algobench/src/algobench/formal_stage2.py`
- `因子/algobench/src/algobench/idio_decomposition.py`
- `scripts/calibrate_kernel_scales.py`

因此不能在不审计消费者、不升级 schema 和不迁移 fingerprint 的情况下直接删列，更不能删除候选边行、只保存 matched edges 或改变 crop window。本计划已经完成 33 列使用审计，并把列级裁剪纳入 `pair_candidates_v2`：保留旧 v1 读取兼容，迁移校准/Stage 2/idio 的读取和 fingerprint；候选边集合本身不裁剪。

### 4.4 `global1to1` 是独立潜在风险，但不属于当前主因

`_global_one_to_one()` 会创建：

```python
weights = np.zeros(
    (len(left_nodes), len(right_nodes) + len(left_nodes)),
    dtype="float64",
)
```

这是稠密矩阵，未来使用大图时可能造成独立内存问题。但是当前 `PLAN/factor_preregister.yaml` 的已登记生产配置只出现：

```text
match_local_best
match_na
```

本计划保留 DataFrame 兼容接口中的 `mutual_best`/`global1to1` 语义，不在没有证据时顺便重写匹配算法。生产分块路径只接受已登记的 `match_local_best` 或 `match_na`，其他模式必须显式报错或走受监控的兼容路径，绝不能静默近似。

---

## 5. 33 列使用审计与列裁剪决定

### 5.1 审计范围和判定方法

本审计不是按字段名称猜测用途，而是从构造端向所有已知生产消费者追踪每一列：

- schema 与构造：`因子/algobench/src/algobench/formal_pairing.py` 的 `PAIR_CANDIDATE_COLUMNS`（基准 revision 约第 26 行）和 `build_pair_candidates()`（约第 92–269 行）。
- 评分与匹配：同文件 `score_candidate_components()`（约第 287 行）和 matching（约第 373 行）。
- 正式 scorer 与专用聚合：`因子/algobench/src/algobench/formal_scorers.py`，包括通用评分（约第 2001 行）、same-level/价格方向逻辑（约第 398、407、421 行）和专用聚合（约第 2459 行起）。
- 链构造：`因子/algobench/src/algobench/formal_chains.py`（约第 166 行）。
- 校准：`scripts/calibrate_kernel_scales.py` 的 `REQUIRED_COLUMNS`（约第 52 行）。
- placebo：`因子/algobench/src/algobench/formal_placebo.py`（约第 251 行）。
- Stage 2：`因子/algobench/src/algobench/formal_stage2.py`（候选读取约第 213 行，fingerprint 约第 799 行）。
- idio decomposition：`因子/algobench/src/algobench/idio_decomposition.py`（候选读取约第 240 行，fingerprint 约第 644 行）。
- 仓库内测试、计划和登记文件，用来区分“真实生产消费者”与“仅因旧 schema 存在而断言该列”的引用。

判定规则：

1. **逐边基础事实**：下游直接使用，且不能由其他保留字段无损恢复，必须持久化。
2. **确定性派生字段**：下游使用，但能从基础事实逐批、无损、确定性计算；不必持久化。
3. **文件级元数据**：对同一 `date/code` 文件的每一行都相同；移到 Parquet metadata、分区路径或 manifest。
4. **无生产消费者字段**：构造后没有评分、校准、Stage 2、idio 或正式产物消费者；从逐边 schema 删除。若其有诊断价值，改成文件级计数。

### 5.2 审计结论：15 + 6 + 3 + 9 = 33

#### A. 保留的 15 个逐边基础事实

| 字段 | 保留原因 |
|---|---|
| `channel_no` | Stage 2/placebo 键的一部分。 |
| `cancel_order_id` | 候选主键、匹配和链逻辑使用。 |
| `cancel_seq` | 候选主键、事件距离和顺序使用。 |
| `cancel_ts` | 时间距离、响应和校准使用。 |
| `replacement_order_id` | 候选主键、匹配、placebo 和下游连接使用。 |
| `replacement_submit_seq` | 事件距离、稳定排序和 tie-break 使用。 |
| `replacement_submit_ts` | 时间距离、响应、证据和校准使用。 |
| `side` | 双边逻辑、链和校准使用。 |
| `sequence_mode` | `cancel_first`/`replace_first` 筛选使用。 |
| `cancel_event_qty` | 数量比例、split/merge/burst/响应和校准使用。 |
| `cancel_remaining_before` | residual 数量比例和下游数量语义使用。 |
| `replacement_submit_qty` | 数量比例、split/merge/burst/响应和校准使用。 |
| `old_price_tick` | 因果价格成本和价格关系使用。 |
| `directed_price_change_ticks` | scorer、价格方向和链逻辑使用。 |
| `cancel_spread_ticks_pre` | spread 校准和 spread-unit 派生量使用。 |

这 15 列构成 `pair_candidates_v2` 的唯一逐边持久化基础 schema。列顺序和 dtype 必须由显式 Arrow schema 固定，不能依赖 Pandas 推断。

#### B. 不持久化、按 NumPy batch 生成的 6 个派生字段

| 字段 | v2 中的精确定义 |
|---|---|
| `abs_delta_t_seconds` | `abs(replacement_submit_ts - cancel_ts)`，沿用旧实现的时间单位、精度和 NaN 语义。 |
| `abs_delta_event_count` | `maximum(abs(replacement_submit_seq - cancel_seq) - 1, 0)`。 |
| `abs_log_qty_ratio_cancelled` | `abs(log((replacement_submit_qty + eps) / (cancel_event_qty + eps)))`，`eps` 必须复用旧常量。 |
| `abs_log_qty_ratio_residual` | `abs(log((replacement_submit_qty + eps) / (cancel_remaining_before + eps)))`，`eps` 必须复用旧常量。 |
| `abs_price_diff_ticks` | `abs(directed_price_change_ticks)`。 |
| `price_distance_spread_units` | `abs(directed_price_change_ticks) / max(1, cancel_spread_ticks_pre)`，并精确保留旧实现对非有限值/缺失 spread 的处理。 |

这些列仍是评分语义的一部分，但不是存储事实。每个候选 batch 只生成一次，供该 batch 的 scorer/校准/专用聚合消费，batch 释放时一起释放。禁止为了兼容而在完整单股票日范围内永久 materialize 这 6 列。

#### C. 从逐边行移到文件级的 3 个元数据

| 字段 | v2 存放位置 |
|---|---|
| `schema_version` | Parquet key-value metadata 和 manifest，固定为 `pair_candidates_v2`。 |
| `date` | `date=YYYY-MM-DD` 分区路径、Parquet metadata 和 manifest；读取时按需重新附加。 |
| `code` | `code=XXXXXX` 分区路径、Parquet metadata 和 manifest；读取时按需重新附加。 |

v2 reader 必须验证路径、metadata 和 manifest 一致后才允许读取。旧接口确实需要 DataFrame 列时，可以在**有界 batch** 上附加 `date`/`code`/`schema_version` 常量列；不得在 Parquet 行数据中重复存储。

#### D. 从逐边产物删除的 9 个字段

| 字段 | 删除理由/替代 |
|---|---|
| `cancel_segment_id` | 下游无生产消费者；segment 只参与候选合法性过滤。以 `segment_rejected_count`、`missing_segment_rejected_count` 记录审计。 |
| `replacement_segment_id` | 同上。 |
| `delta_t_seconds` | 有符号差可由两个保留时间戳恢复；生产使用的是绝对距离或原时间戳。 |
| `delta_event_count` | 有符号差可由两个保留序号恢复；生产使用的是绝对事件距离。 |
| `cancel_remaining_after` | 可由 `cancel_remaining_before - cancel_event_qty` 恢复；无下游直接消费者。 |
| `new_price_tick` | 可按旧 side-aware 价格公式由 `old_price_tick`、`directed_price_change_ticks` 和 `side` 恢复；无下游直接消费者。 |
| `price_change_ticks` | 可按旧 side-aware 公式由 `directed_price_change_ticks` 和 `side` 恢复；无下游直接消费者。 |
| `replace_live_at_cancel` | 只用于 `replace_first` 合法性判定；合法边中逐行保存没有新增信息。改记 `replace_first_live_count`。 |
| `replace_traded_before_cancel` | 同上；改记 `replace_first_traded_count`。 |

“无生产消费者”不等于删除相关校验。segment、live、traded 判定仍必须在候选过滤中逐批执行，只是不再把判定输入/结果复制到每一条已通过的候选边。v2 的文件/股票日统计至少增加：

```text
replace_first_live_count
replace_first_traded_count
segment_rejected_count
missing_segment_rejected_count
```

### 5.3 内存意义

33 个旧逻辑行字段变为 15 个持久化逐边字段，字段数减少 54.5%；另有 6 个派生字段只在有界 batch 中短暂存在，3 个常量字段每文件只存一次。实际字节降幅取决于 dtype、Arrow 编码、Parquet 压缩和数据分布，不能把 54.5% 当成文件大小承诺。

仅删 9 列但继续使用 Python dict 不足以修复问题：本地 CPython 3.12 的指示性测量中，33 项和 24 项 dict 都可能占 832 B 的同一容量档位，21 项才降到 464 B；服务器 Python 3.14 的具体值还可能不同。因此以下动作不可拆开：

1. 删除 9 个无生产用途的逐边字段。
2. 把 3 个常量字段移到文件级。
3. 把 6 个字段改成 NumPy batch 派生。
4. 完全消除逐候选 `dict` 和 `rows.append()`。
5. 用显式 Arrow schema 分批写出，及时释放 batch。

### 5.4 schema 与兼容性决定

这次裁剪会改变持久化列和 fingerprint，不能继续声称 schema 是 v1。强制采用：

```text
旧文件：pair_candidates_v1，只读兼容，不原地覆盖
新文件：pair_candidates_v2，15 个逐边基础列 + 文件 metadata
运行时：v2 基础列 + 按需生成的 6 个派生列
```

迁移要求：

- v1 reader 保留，能把旧 33 列文件投影为 canonical base/derived view。
- v2 reader 能按需返回基础列、派生列和附加的文件级常量列。
- 新生产 writer 只写 v2；禁止把 15 列文件标成 `pair_candidates_v1`。
- Stage 2 和 idio 当前对整个 DataFrame 做 fingerprint，因此必须引入显式版本化的 canonical-v2 fingerprint；不能比较 v1 全表 hash 与 v2 hash。
- 校准脚本的 candidate hash/`REQUIRED_COLUMNS` 必须改为 canonical base + derived 视图并显式版本化。
- `PLAN/factor_preregister.yaml` 只有在代码、reader、fingerprint 和回归测试全部迁移后才把新产物登记为 v2。
- 已有 v1 manifest/文件不删除；legacy resume 只能走 v1 reader/version 分支，新鲜 benchmark 必须写 v2。

迁移的等价性边界是：候选主键与行序相同、15 个基础值相同、6 个派生值相同、评分/匹配/因子结果相同。旧 v1 的 9 个冗余/审计列和 3 个逐行常量列不要求在 v2 Parquet 行 schema 中存在。

---

## 6. 不可破坏的语义契约

所有改造必须保持：

1. 旧 `PAIR_CANDIDATE_SCHEMA_VERSION_V1 == "pair_candidates_v1"` 可读；新 writer 必须使用 `PAIR_CANDIDATE_SCHEMA_VERSION == "pair_candidates_v2"`。
2. v2 的 15 个基础列名称、顺序和 dtype 由 `PAIR_CANDIDATE_BASE_COLUMNS` 与显式 Arrow schema 固定。
3. 6 个派生列的数值、时间精度、`eps`、非有限值和 NaN 传播必须与 v1 对应列逐值一致。
4. `schema_version`、`date`、`code` 从文件 metadata/分区路径读取，旧接口按需附加时值必须与 v1 一致。
5. 候选边主键仍为：

   ```text
   (cancel_order_id, cancel_seq, replacement_order_id)
   ```

6. 输出顺序必须与旧实现一致：

   ```text
   old order 按 submit_seq 稳定排序
   → 同一 old order 的 cancel_events 原顺序
   → replacement 按 submit_seq 稳定排序
   ```

7. `cancel_first` 与 `replace_first` 的边界条件不变。
8. `replace_first` 的 live-at-cancel 与 traded-before-cancel 判定不变，只把结果从逐边列改成过滤逻辑与文件级计数。
9. wall crop 使用 `abs(delta_seconds) <= max_wall_seconds`。
10. event crop 使用：

    ```python
    event_distance = max(abs(replacement_seq - cancel_seq) - 1, 0)
    event_distance <= max_event_count
    ```

11. 显式 segment 必须完全相同；缺失 segment 仍然拒绝；任何 suspension 仍然使该股票日候选为空。
12. 价格、数量 log ratio、spread 单位和 NaN 传播不变。
13. `local_best` 的稳定排序和 tie-break 不变。
14. 固定输入的候选主键/行序、评分、matching、formal panel、telemetry、placebo sufficient 和下游数值结果必须与 v1 oracle 一致。
15. Parquet 文件字节级 hash 和旧 v1 全表 fingerprint **不要求**一致；v2 必须使用版本化 canonical fingerprint，同一 v2 内容的 fingerprint 必须确定。

以下修改明确不在本计划内：

- 改变 300 秒/100,000 event 的 crop 定义。
- 删除或抽样股票、日期或候选边行。
- 把完整候选边替换成 matched edges。
- 改变因子参数、评分公式或 matching 模式。
- 原地覆盖或删除已有 `pair_candidates_v1` 产物。
- 为通过 benchmark 而提高 100 GiB guard。
- 在未完成新单日验收前启动四日或 728 日任务。

---

## 7. 目标设计

### 7.1 新的生产数据表面

在 `formal_pairing.py` 中先把旧、新 schema 分开命名：

```python
PAIR_CANDIDATE_SCHEMA_VERSION_V1 = "pair_candidates_v1"
PAIR_CANDIDATE_SCHEMA_VERSION = "pair_candidates_v2"

PAIR_CANDIDATE_BASE_COLUMNS = (
    "channel_no",
    "cancel_order_id",
    "cancel_seq",
    "cancel_ts",
    "replacement_order_id",
    "replacement_submit_seq",
    "replacement_submit_ts",
    "side",
    "sequence_mode",
    "cancel_event_qty",
    "cancel_remaining_before",
    "replacement_submit_qty",
    "old_price_tick",
    "directed_price_change_ticks",
    "cancel_spread_ticks_pre",
)

PAIR_CANDIDATE_DERIVED_COLUMNS = (
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "abs_log_qty_ratio_cancelled",
    "abs_log_qty_ratio_residual",
    "abs_price_diff_ticks",
    "price_distance_spread_units",
)

PAIR_CANDIDATE_FILE_METADATA_KEYS = (
    "schema_version",
    "date",
    "code",
)
```

旧 `PAIR_CANDIDATE_COLUMNS` 要保留为 v1 兼容常量并改名/别名为 `PAIR_CANDIDATE_COLUMNS_V1`；不得让新 writer 误用它。在此基础上增加：

```python
@dataclass(frozen=True)
class PairCandidateBatchConfig:
    cancel_batch_size: int = 128
    max_pairs_per_batch: int = 250_000
    parquet_row_group_rows: int = 250_000


@dataclass(frozen=True)
class PairCandidateBuildStats:
    order_count: int
    valid_cancel_count: int
    candidate_row_count: int
    batch_count: int
    max_raw_pair_count: int
    max_output_batch_rows: int
    arrow_bytes: int
    build_seconds: float
    replace_first_live_count: int
    replace_first_traded_count: int
    segment_rejected_count: int
    missing_segment_rejected_count: int


@dataclass
class PairCandidateStore:
    path: Path
    stats: PairCandidateBuildStats
    schema_version: str = PAIR_CANDIDATE_SCHEMA_VERSION

    def iter_record_batches(
        self,
        *,
        columns: Sequence[str] | None = None,
        batch_size: int | None = None,
    ) -> Iterator[pa.RecordBatch]: ...

    def iter_frames(
        self,
        *,
        columns: Sequence[str] | None = None,
        sequence: str = "both",
        include_derived: bool = False,
        include_file_metadata: bool = False,
    ) -> Iterator[pd.DataFrame]: ...

    def replacement_order_ids(self) -> np.ndarray: ...

    def to_frame(
        self,
        *,
        include_derived: bool = False,
        include_file_metadata: bool = False,
    ) -> pd.DataFrame:
        """Testing only; never call from the formal production path."""

    def close(self, *, remove_owned_staging: bool = True) -> None: ...
```

还要增加两个构造入口：

```python
def build_pair_candidate_store(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    staging_path: Path,
    source_events: pd.DataFrame | None = None,
    max_wall_seconds: float = 300.0,
    max_event_count: int = 100_000,
    batch_config: PairCandidateBatchConfig = PairCandidateBatchConfig(),
) -> PairCandidateStore:
    ...


def build_pair_candidates(...) -> pd.DataFrame:
    """测试/小输入兼容 API：返回 canonical v2 view；生产 formal path 禁止调用。"""


def read_pair_candidate_store(path: Path) -> PairCandidateStore:
    """读取 v1 或 v2，并暴露统一的 canonical base/derived batch 视图。"""
```

`build_pair_candidate_store()` 是唯一生产构造入口并只写 v2。`build_pair_candidates()` 只为测试和明确的小输入兼容调用物化 canonical v2 view，不再冒充 33 列 v1 builder，且不得被 formal production path 调用。冻结的旧 33 列 builder 只存在于测试 oracle。v1 reader 应按 batch 投影 canonical view，不能先完整加载 33 列再转换。

不要为每个候选边创建一个 Python 对象。允许的 Python 容器仅限：

- 每列一个短列表，用于展平“撤单事件”这一级输入，随后立刻 `np.asarray`。
- batch 元数据。
- 聚合后的有限状态，例如每个 cancel 的最佳边、每个 replacement 的 top-k。

禁止：

```python
rows: list[dict[str, object]]
rows.append({33 columns...})
list(full_candidate_frame.itertuples(...))
```

### 7.2 订单列式化

对按 `submit_seq` 稳定排序的 lifecycle，一次性构造：

```text
order_id                  int64
submit_seq                int64
submit_ts_ns              int64
side_code                 int8      # B=1, S=-1, invalid=0
submit_price_tick         float64
submit_qty                float64
channel_no                int64
canonical_position        int64
```

`date` 和 `code` 不进入逐订单或逐候选数组，只作为本股票日构造上下文和最终 Parquet metadata/分区键保存。

同时建立两个稳定索引：

```text
seq_sorted_positions
time_sorted_positions
```

不能假设 `submit_ts` 一定随 `submit_seq` 单调。旧实现只按 seq 排序、再逐边检查时间；新实现必须在非单调时间测试中保持相同结果。

### 7.3 撤单锚点列式化

只遍历一次 lifecycle 的 `cancel_events`，每列单独收集：

```text
cancel_old_position
cancel_original_ordinal
cancel_seq
cancel_ts_ns
remaining_before
cancel_event_qty
cancel_segment_code
cancel_spread_ticks_pre
```

如合法性校验需要 `remaining_after`，在当前撤单 batch 内用 `remaining_before - cancel_event_qty` 计算，不把它存入锚点长期状态或输出 schema。无效撤单必须按旧实现的规则在这一步剔除。spread 用 `(cancel_seq, cancel_order_id)` 结构化 NumPy key 排序和 `searchsorted` 对齐，并检查重复；不要为每条候选边查 Python dict。

### 7.4 子事件 CSR/offset 结构

旧 `_replacement_overlap_state()` 会为每一条候选边重扫 replacement 的 trades/cancels。新实现要把每个订单的有效子事件预处理为 ragged/CSR 数组：

```text
child_offsets             int64, length n_orders + 1
child_seq                 int64
child_consumed_qty        float64
child_positive_trade      bool
child_cum_consumed        float64
child_cum_trade_count     int64
```

对于一个候选 batch：

1. 按 `replacement_position` 分组。
2. 在相应 child seq slice 上用 `np.searchsorted(..., side="right")` 找到 `<= cancel_seq` 的事件。
3. gather 累计消耗量和累计成交计数。
4. 得到：

   ```python
   replace_live_at_cancel = submit_qty - consumed_qty > 0
   replace_traded_before_cancel = positive_trade_count > 0
   ```

这必须与旧 `sorted(children)` 的结果一致。

### 7.5 双窗口 searchsorted

对每个撤单 batch：

1. event 合法范围由以下闭区间得到：

   ```text
   cancel_seq - (max_event_count + 1)
   cancel_seq + (max_event_count + 1)
   ```

2. wall 合法范围由以下闭区间得到：

   ```text
   cancel_ts_ns - max_wall_ns
   cancel_ts_ns + max_wall_ns
   ```

3. 分别对 seq-sorted 和 time-sorted 数组使用 `np.searchsorted`。
4. 对两个候选 position 集合求交。
5. 按 canonical `submit_seq` 稳定顺序恢复 replacement 顺序。
6. 生成 ragged 的：

   ```text
   cancel_position_per_pair
   replacement_position_per_pair
   ```

7. 当原始 pair 数将超过 `max_pairs_per_batch` 时立即 flush；单个超大撤单也必须切片，不能突破上限。

`searchsorted` 只负责缩小搜索范围；最终仍需对 batch pair arrays 一次性执行所有旧合法性 mask，不能因为窗口索引而省略边界验证。

### 7.6 批量合法性 mask 和分量数组

对每个 pair batch，用 NumPy 数组一次性计算：

```text
different_order
same_side
replacement_seq > old_submit_seq
replacement_ts >= old_submit_ts
wall/event crop
same segment
cancel_first / replace_first
positive replacement qty
overlap state
price fields
quantity log-ratio fields
```

合法性阶段可以生成 segment/overlap/有符号差等临时数组，但输出只 gather `PAIR_CANDIDATE_BASE_COLUMNS` 的 15 列。6 个 `PAIR_CANDIDATE_DERIVED_COLUMNS` 由单独的纯 NumPy batch 函数计算，供 scorer 或 v1 oracle 对照使用；`schema_version`、`date`、`code` 和四个审计计数写入 Parquet metadata/manifest。禁止为了方便把 9 个已删除字段、6 个派生字段或 3 个文件常量重新写回 v2 行数据。

每个 batch 立即：

```text
15 个 NumPy base columns
→ 显式 pair_candidates_v2 pa.RecordBatch
→ ParquetWriter.write_batch/write_table
→ 释放 pair indices、mask 和临时计算列
```

临时文件必须创建在最终文件同一目录，使用唯一后缀，并在成功时原子替换；异常时清理本次 staging 文件，不删除既有正式产物。

### 7.7 分块评分

`score_candidate_components()` 的兼容 DataFrame API 保留，但内部必须改成 NumPy：

```python
wall_similarity = np.exp(-np.power(wall / theta_wall, p))
event_similarity = np.exp(-np.power(event / theta_events, p))
time_similarity = np.sqrt(wall_similarity * event_similarity)
quantity_similarity = np.exp(-quantity_distance / theta_qty)
price_similarity = np.exp(-price_distance / theta_price)
edge_score = (
    np.power(time_similarity, w_t)
    * np.power(quantity_similarity, w_q)
    * np.power(price_similarity, w_p)
)
```

`include_price=False` 时不得读取/要求有限 price similarity。NaN、`0**0`、非负权重和 `[0,1]` 范围必须与旧 scalar primitives 一致。

评分入口从每个 base batch 一次性生成所需的 6 个派生数组；不同 scorer 共享同一 batch 的派生结果，不能各自重复 materialize。只请求基础键或 `replacement_order_id` 的消费者不得触发派生计算。

生产新增：

```python
def iter_scored_pair_frames(
    store: PairCandidateStore,
    *,
    sequence: str,
    score_parameters: ...,
    columns: Sequence[str] | None = None,
) -> Iterator[pd.DataFrame]:
    ...
```

每个 yielded DataFrame 的行数不得超过 `max_pairs_per_batch`。调用者用完即释放。

### 7.8 跨分块 `local_best`

当前生产登记只使用 `match_local_best` 或 `match_na`。实现一个精确、可组合 reducer：

```python
def reduce_local_best(
    current_best: pd.DataFrame | None,
    scored_batch: pd.DataFrame,
    *,
    score_column: str = "edge_score",
) -> pd.DataFrame:
    ...
```

比较顺序必须与 `_ordered_edges()` 完全一致：

```text
edge_score                  descending
abs_delta_t_seconds         ascending
replacement_submit_seq      ascending
replacement_order_id        ascending
cancel_order_id             ascending
cancel_seq                  ascending
```

每批先按 `(cancel_order_id, cancel_seq)` 留 best，再与累计 best 合并并重复相同归并，因此累计大小最多约等于有效撤单数，不随候选边总数增长。

对会在基础 `edge_score` 上再做 queue/response/direction 等变换的 scorer，必须先在小 batch 中完成变换，再交给 reducer；不能先按基础分数选边。

### 7.9 特殊聚合

不能简单套 `local_best` 的路径使用专用有限状态：

- **split reallocation：** batch 必须保持 cancel group 边界；每个 cancel 只保留按旧排序所需的 `group_max_orders`。
- **merge reallocation：** 跨 batch 为每个 replacement 保留旧排序下的 top `group_max_orders`。
- **chain：** 先流式得到精确 local-best 边；再把至多“有效撤单数”规模的小表交给现有 chain builder。
- **response/queue 类 scorer：** 每批完成二次评分，再 local-best。
- **burst：** 对 Parquet 做两遍扫描。第一遍对 close edges 做 union-find；第二遍按最终 component 聚合数量、时间、log-kernel 等充分统计量，不保存完整 close-edge DataFrame。

每条特殊路径都必须有“旧完整 DataFrame 实现 vs 新分块实现”的固定输入等价测试。

---

## 8. 文件修改清单

主要文件：

```text
因子/algobench/src/algobench/formal_pairing.py
因子/algobench/src/algobench/formal_engine.py
因子/algobench/src/algobench/formal_scorers.py
因子/algobench/src/algobench/formal_placebo.py
因子/algobench/src/algobench/formal_panel.py
scripts/single_day_benchmark.py
```

后续读取端：

```text
scripts/calibrate_kernel_scales.py
因子/algobench/src/algobench/formal_stage2.py
因子/algobench/src/algobench/idio_decomposition.py
PLAN/factor_preregister.yaml
```

主要测试：

```text
因子/algobench/tests/test_formal_pairing.py
因子/algobench/tests/test_formal_pairing_columnar.py              # 新建
因子/algobench/tests/_formal_pairing_reference.py                 # 新建，仅测试 oracle
因子/algobench/tests/test_pair_candidate_schema_migration.py      # 新建
因子/algobench/tests/test_formal_engine.py
因子/algobench/tests/test_formal_e2e_2x2.py
因子/algobench/tests/test_formal_layer2_scorers.py
因子/algobench/tests/test_formal_chain_scorers.py
因子/algobench/tests/test_formal_response_scorers.py
因子/algobench/tests/test_formal_placebo.py
因子/algobench/tests/test_formal_panel_runner.py
因子/algobench/tests/test_calibrate_kernel_scales.py
因子/algobench/tests/test_formal_stage2.py
因子/algobench/tests/test_idio_decomposition.py
因子/algobench/tests/test_single_day_benchmark.py
```

除非单日复测仍显示“候选路径已稳定、但 worker 常驻内存持续上涨”，第一轮不要修改：

```text
lv2_snapshot_workspace/src/snapshot/scheduler.py
```

进程回收是复测失败后的独立防御措施，不应混淆算法修复效果。

---

## 9. 实施任务

### Task 1：创建隔离 worktree 并冻结基准

**Files:** 无代码修改。

**Step 1：确认主工作树干净**

在 PowerShell：

```powershell
Set-Location -LiteralPath 'D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research'
git rev-parse HEAD
git -c core.quotepath=false status --short --branch
```

Expected：

```text
bbb91259eed08256d01ee4574fd161869f61fcfe
## main...origin/main
```

如不干净，停止并让用户确认现有修改归属；禁止 reset/checkout 掉用户修改。

**Step 2：创建专用 worktree**

```powershell
git worktree add `
  '..\sirui-quant-research-pair-columnar' `
  -b 'codex/pair-candidates-columnar' `
  'bbb91259eed08256d01ee4574fd161869f61fcfe'
```

后续全部修改在新 worktree 中进行。

**Step 3：设置本地测试 PYTHONPATH**

```powershell
Set-Location -LiteralPath '..\sirui-quant-research-pair-columnar'
$env:PYTHONPATH = @(
  (Resolve-Path '因子\algobench\src').Path,
  (Resolve-Path '因子\clusterlob\src').Path,
  (Resolve-Path '因子\factor_lab\src').Path,
  (Resolve-Path '因子\lowlat\src').Path,
  (Resolve-Path 'lv2_snapshot_workspace\src').Path
) -join [IO.Path]::PathSeparator
```

**Step 4：运行改造前基线测试**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_pairing.py' `
  '因子/algobench/tests/test_formal_engine.py' `
  '因子/algobench/tests/test_formal_e2e_2x2.py' `
  -q
```

Expected：全部 PASS。若基准 revision 自身失败，先记录失败并停止；不能把已有失败归因于本次改造。

---

### Task 2：建立独立旧实现 oracle 和边界测试

**Files:**

- Create: `因子/algobench/tests/_formal_pairing_reference.py`
- Create: `因子/algobench/tests/test_formal_pairing_columnar.py`
- Create: `因子/algobench/tests/test_pair_candidate_schema_migration.py`
- Modify: `因子/algobench/tests/test_formal_pairing.py`

**Step 1：冻结旧 scalar oracle**

将 revision `bbb9125` 中 `build_pair_candidates()` 的候选构造逻辑复制到测试专用：

```python
def reference_build_pair_candidates(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    source_events: pd.DataFrame | None = None,
    max_wall_seconds: float = 300.0,
    max_event_count: int = 100_000,
) -> pd.DataFrame:
    """Frozen bbb9125 scalar implementation; never import in production."""
```

oracle 可复用 production 的 schema 常量，但合法性循环、分量公式和顺序必须冻结；后续生产改造不能同时修改 oracle。

**Step 2：增加参数化边界用例**

至少覆盖：

- 空 lifecycle。
- 非法/重复 order identity。
- B/S/非法 side。
- cancel qty 为 0、负值、after > before。
- replacement qty 为 0/NaN。
- cancel_first。
- replace_first live。
- replace_first 已成交但不 live。
- replace_first 已死亡且无成交。
- 精确 wall 边界内/外 1 ns。
- 精确 event 边界内/外 1 seq。
- replacement submit 时间不随 submit seq 单调。
- 相同 submit seq 的稳定顺序。
- 显式 segment 相同、不同、缺失、冲突。
- suspension。
- spread 缺失和 spread=0。
- 价格缺失。
- 一个 cancel 产生 0、1 和跨多个 batch 的候选。

**Step 3：增加固定 seed 随机等价测试**

用 `np.random.default_rng(20260720)` 生成小型生命周期；不要使用 Hypothesis 新依赖。对至少 50 个小样本建立两层 oracle：

```python
expected_v1 = reference_build_pair_candidates(...)
actual_v2 = build_pair_candidates(...)

# 15 个基础事实和候选行序精确相同
assert_frame_equal(
    actual_v2[list(PAIR_CANDIDATE_BASE_COLUMNS)],
    expected_v1[list(PAIR_CANDIDATE_BASE_COLUMNS)],
    check_like=False,
    check_dtype=True,
    check_exact=True,
)

# 6 个派生量精确相同
assert_frame_equal(
    actual_v2[list(PAIR_CANDIDATE_DERIVED_COLUMNS)],
    expected_v1[list(PAIR_CANDIDATE_DERIVED_COLUMNS)],
    check_like=False,
    check_dtype=True,
    check_exact=True,
)

# 3 个文件级常量按需附加后与 v1 一致
assert_frame_equal(
    actual_v2[list(PAIR_CANDIDATE_FILE_METADATA_KEYS)],
    expected_v1[list(PAIR_CANDIDATE_FILE_METADATA_KEYS)],
    check_like=False,
    check_dtype=True,
    check_exact=True,
)
```

若仅时间/浮点底层表示导致合理的 ULP 差异，先定位具体列和原因；不得一开始就把所有比较放宽。允许放宽的列必须逐列列出，使用 `rtol <= 1e-14, atol <= 1e-14`。

9 个删除字段不再作为 v2 schema 等价目标，但必须逐项证明：

- `delta_*`、remaining、price 字段能按旧公式由保留字段重建且与 v1 相同。
- segment/live/traded 的过滤结果使候选主键集合与 v1 完全相同。
- 四个文件级审计计数在手工构造 fixture 上正确。
- v2 行 schema 中确实不存在这 9 列。

**Step 4：先写未来 API 的失败测试**

测试导入：

```python
from algobench.formal_pairing import (
    PairCandidateBatchConfig,
    PairCandidateStore,
    build_pair_candidate_store,
)
```

Expected：在实现前因符号不存在而 FAIL。

**Step 5：运行**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  '因子/algobench/tests/test_pair_candidate_schema_migration.py' `
  -q
```

Expected：旧测试 PASS，新 API 测试按预期 FAIL。

**Step 6：提交**

```powershell
git add `
  '因子/algobench/tests/_formal_pairing_reference.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  '因子/algobench/tests/test_pair_candidate_schema_migration.py' `
  '因子/algobench/tests/test_formal_pairing.py'
git commit -m 'test: freeze pair candidate semantics and column audit'
```

---

### Task 3：实现 Arrow schema、batch config 和 store

**Files:**

- Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Test: `因子/algobench/tests/test_formal_pairing_columnar.py`
- Test: `因子/algobench/tests/test_pair_candidate_schema_migration.py`

**Step 1：写 store round-trip 失败测试**

测试：

- 0 行、1 行和多 RecordBatch。
- projected columns。
- sequence filter。
- `replacement_order_ids()` 唯一且有序。
- staging → final 原子持久化。
- 异常不覆盖已有 final。
- v2 `to_frame()` 默认只有 15 个基础列，顺序和 dtype 固定。
- `include_derived=True` 只附加 6 个派生列。
- `include_file_metadata=True` 只在读取 batch/DataFrame 时附加 3 个常量列。
- v2 Parquet 行 schema 不含 9 个删除字段、6 个派生字段和 3 个文件级常量。
- v1 fixture 仍可读取，并能按 batch 投影出同一 canonical base/derived view。

**Step 2：定义显式 Arrow schema**

禁止从首批数据推断 schema。定义：

```python
PAIR_CANDIDATE_ARROW_SCHEMA_V1 = pa.schema([...])
PAIR_CANDIDATE_ARROW_SCHEMA_V2 = pa.schema([...15 base columns...])
```

类型对应：

```text
integer columns              pa.int64()
float columns                pa.float64()
cancel/replacement timestamps pa.timestamp("ns")
side/sequence_mode           pa.string() 或明确 dictionary type
```

所有新 batch 共用 v2 schema，空文件也必须可被 v2 reader 读取。v1 schema 只用于识别/读取旧文件和测试，不得用于新生产 writer。

**Step 3：实现 config/stats/store**

配置必须验证为正整数；store 构造时验证：

- 路径存在。
- Parquet schema 与逻辑 schema 相容。
- schema version 唯一且为 `pair_candidates_v2`。
- metadata 中 `date`、`code` 与分区路径/manifest 一致。
- stats 行数与 Parquet metadata 行数相同。

`to_frame()` docstring 明确标注 compatibility/testing only。

Store 必须明确拥有 staging 文件的生命周期：尚未 finalize 的 owned staging 在 `close()` 或异常清理时删除；已经原子移动到 final artifact 的文件不得再由 store 删除。不要依赖 Python 进程退出时的隐式临时文件清理。

**Step 4：实现 `write_pair_candidates()` overload**

接受：

```python
pd.DataFrame | PairCandidateStore
```

- DataFrame 继续走原兼容路径。
- Store 若 staging 和 final 在同一文件系统，验证后 `replace`。
- 不允许重复物化 store 为完整 DataFrame 再写。

`read_pair_candidates()` 增加显式 `view="canonical"`/`include_derived`/`include_file_metadata` 参数；读取 v1 或 v2 都通过同一 canonical 投影视图。若确有遗留代码需要旧 v1 原始列，只允许对 v1 文件显式使用 `view="legacy_v1"`，对 v2 请求该视图应报错，因为 segment 等已删除事实不能从 v2 无损重建。另增加：

```python
def iter_pair_candidate_batches(
    path: str | Path,
    *,
    columns: Sequence[str] | None = None,
    batch_size: int = 250_000,
) -> Iterator[pa.RecordBatch]:
    ...
```

**Step 5：运行**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  '因子/algobench/tests/test_pair_candidate_schema_migration.py' `
  -q
```

Expected：新增 store 测试 PASS，builder API 测试仍可 FAIL。

**Step 6：提交**

```powershell
git add `
  '因子/algobench/src/algobench/formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  '因子/algobench/tests/test_pair_candidate_schema_migration.py'
git commit -m 'feat: add versioned bounded pair candidate store'
```

---

### Task 4：实现订单、撤单、segment、spread 和子事件列式化

**Files:**

- Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Test: `因子/algobench/tests/test_formal_pairing_columnar.py`

**Step 1：为每个预处理 helper 写失败测试**

私有 helper 建议：

```python
_prepare_order_columns(...)
_flatten_cancel_columns(...)
_build_child_event_csr(...)
_lookup_structured_keys(...)
_encode_segments(...)
```

测试每个数组的 dtype、shape、stable order 和 invalid handling。

**Step 2：实现订单数组**

只允许一次 lifecycle normalization/copy。随后所有候选计算读取 NumPy arrays，不再用 `itertuples()` 遍历 replacement。

**Step 3：实现撤单列数组**

可用“每列一个 Python list”展平 cancel events；转成 NumPy 后立即删除 lists。禁止创建 cancel dict 的新副本。

**Step 4：实现 structured-key lookup**

spread 和显式 segment 使用排序 NumPy structured keys + `searchsorted`；保留旧 duplicate/conflict 报错。

**Step 5：实现 child CSR**

对相同 seq 的 child 事件保持旧 `sorted(children)` 等价顺序。累计 qty 和 positive trade count 使用 NumPy。

**Step 6：运行预处理测试**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  -k 'orders or cancels or child or segment or spread' `
  -q
```

Expected：PASS。

**Step 7：提交**

```powershell
git add `
  '因子/algobench/src/algobench/formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py'
git commit -m 'feat: columnarize pair candidate inputs'
```

---

### Task 5：实现 searchsorted ragged 候选窗口

**Files:**

- Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Test: `因子/algobench/tests/test_formal_pairing_columnar.py`

**Step 1：写窗口边界失败测试**

直接测试输出的 `(cancel_position, replacement_position)`，覆盖：

- event `max_event_count + 1` 的 `abs(raw_seq_delta)` 边界。
- wall 闭区间。
- seq/time 非单调。
- 双窗口交集。
- batch flush。
- 单个 cancel 大于 `max_pairs_per_batch`。

每个 batch 断言：

```python
len(cancel_positions) <= config.max_pairs_per_batch
len(replacement_positions) <= config.max_pairs_per_batch
```

**Step 2：实现双 sorted index**

使用稳定排序：

```python
np.argsort(values, kind="stable")
```

不要用默认 quicksort。

**Step 3：实现 ragged pair generation**

Python 循环最多用于组装每个 cancel 的短索引 span；所有 pair 合法性判断在拼接后的数组上向量化。禁止在循环内创建候选行 dict。

**Step 4：运行**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  -k 'searchsorted or window or batch' `
  -q
```

Expected：PASS。

**Step 5：提交**

```powershell
git add `
  '因子/algobench/src/algobench/formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py'
git commit -m 'feat: bound pair windows with searchsorted'
```

---

### Task 6：实现向量化合法性、15 列 v2 输出和 Parquet streaming

**Files:**

- Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Test: `因子/algobench/tests/test_formal_pairing_columnar.py`
- Test: `因子/algobench/tests/test_pair_candidate_schema_migration.py`
- Test: `因子/algobench/tests/test_formal_pairing.py`

**Step 1：让 oracle 等价测试调用新 builder**

对每个 fixture：

```python
store = build_pair_candidate_store(..., staging_path=tmp_path / "pairs.tmp.parquet")
actual = store.to_frame(
    include_derived=True,
    include_file_metadata=True,
)
expected_v1 = reference_build_pair_candidates(...)
assert_frame_equal(
    actual[BASE_PLUS_DERIVED_PLUS_METADATA],
    expected_v1[BASE_PLUS_DERIVED_PLUS_METADATA],
    ...,
)
assert candidate_keys(actual) == candidate_keys(expected_v1)
```

先运行并确认 FAIL。

**Step 2：按列计算合法性和 15 个基础字段**

实现所有旧合法 mask，但只 gather 15 个 v2 基础列。注意：

- `delta_t_seconds`/event delta 只作为临时合法性或派生输入，不写出。
- log ratio 派生保留 `epsilon=1e-12`。
- spread 非有限时，派生的 `price_distance_spread_units=NaN`。
- segment 只编码用于 mask 和拒绝计数，不写回候选行。
- live/traded overlap 只用于 mask 和计数，不写回候选行。
- batch 内输出顺序与 oracle 一致。

单独实现纯函数：

```python
derive_pair_candidate_columns(
    base_batch: pa.RecordBatch | Mapping[str, np.ndarray],
    *,
    columns: Sequence[str] = PAIR_CANDIDATE_DERIVED_COLUMNS,
) -> Mapping[str, np.ndarray]
```

逐列对照 v1 oracle，且只计算调用者请求的派生列。

**Step 3：即时写 v2 Arrow/Parquet**

每次只保留：

```text
当前输入 arrays
+ 当前 pair index arrays
+ 当前 15 列输出 RecordBatch
```

写完 batch 后释放 pair-level 临时数组。禁止在函数尾部 `pd.concat(all_batches)`。

**Step 4：实现兼容 `build_pair_candidates()`**

兼容函数用临时 store 构造后返回 canonical v2 DataFrame（15 base + 6 derived + 3 metadata）；formal production path 后续必须切换到 `build_pair_candidate_store()`。不得把 v2 重新扩成无法无损恢复的旧 33 列。

**Step 5：静态检查候选 dict 路径已消失**

```powershell
rg -n `
  'rows\s*:\s*list\[dict|rows\.append\(\s*\{' `
  '因子/algobench/src/algobench/formal_pairing.py'
```

Expected：候选 builder 范围内无匹配。文件其他非候选小型 helper 若仍使用 dict，必须人工确认不按候选边规模增长。

**Step 6：运行等价测试**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  '因子/algobench/tests/test_pair_candidate_schema_migration.py' `
  -q
```

Expected：全部 PASS。

**Step 7：提交**

```powershell
git add `
  '因子/algobench/src/algobench/formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  '因子/algobench/tests/test_pair_candidate_schema_migration.py'
git commit -m 'feat: stream pair candidates with compact v2 schema'
```

---

### Task 7：向量化基础评分

**Files:**

- Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Modify: `因子/algobench/tests/test_formal_pairing.py`
- Modify: `因子/algobench/tests/test_formal_pairing_columnar.py`

**Step 1：写 scalar-vs-vector 失败测试**

随机生成包含 0、有限数、NaN 的合法 component arrays；参数覆盖：

```text
p = 0.5, 1.0, 2.0
w_t/w_q/w_p = 0.0, 0.5, 1.0, 2.0
include_price = True/False
quantity_component = cancelled/residual
```

逐行调用旧 primitives 作为 oracle。

**Step 2：用 NumPy 实现派生列和评分**

先从 15 个 base arrays 生成当前 scorer 需要的 derived arrays，再评分。使用 `np.errstate` 只抑制已预期的浮点 warning；对负距离等非法输入仍按旧接口报错。不得用 `.map(lambda)` 或 `itertuples()` 计算派生量或基础 edge score。

**Step 3：实现 `iter_scored_pair_frames()`**

只读取 scorer 需要的列；输出小 DataFrame，行数受 batch config 限制。

**Step 4：运行**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  -k 'score or component or parquet' `
  -q
```

Expected：PASS。

**Step 5：提交**

```powershell
git add `
  '因子/algobench/src/algobench/formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py'
git commit -m 'perf: vectorize pair component scoring'
```

---

### Task 8：接入 formal engine、placebo 和原子持久化

**Files:**

- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_placebo.py`
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Modify: `因子/algobench/tests/test_formal_engine.py`
- Modify: `因子/algobench/tests/test_formal_placebo.py`
- Modify: `因子/algobench/tests/test_formal_panel_runner.py`
- Modify: `因子/algobench/tests/test_formal_e2e_2x2.py`

**Step 1：先修改类型契约测试**

目标：

```python
SharedArtifacts.pair_candidates: PairCandidateStore
FormalStockDayResult.pair_candidates: PairCandidateStore
```

测试不再直接读取 `.attrs`，而是：

```python
assert result.pair_candidates.schema_version == "pair_candidates_v2"
```

需要比较完整逻辑表时显式：

```python
frame = result.pair_candidates.to_frame(
    include_derived=True,
    include_file_metadata=True,
)
```

**Step 2：让 panel consumer 先计算最终路径**

在 `FormalPanelConsumer.__call__()` 中，运行 engine 前确定 `pair_path` 和同目录唯一 staging path，把 staging path 传给 `run_stock_day()`。

为兼容其他调用者，给 `run_stock_day()` 增加：

```python
pair_candidate_staging_path: str | Path | None = None
```

未传路径时，在 `EngineConfig.output_root` 下创建本次调用独占的 staging 文件，并把清理所有权交给返回的 store；禁止退回内存中的完整 RecordBatch 列表。

**Step 3：生产路径调用 store builder**

`build_shared_artifacts()` 改用 `build_pair_candidate_store()`，禁止调用兼容 `build_pair_candidates()`。

**Step 4：placebo 只接收 observed replacement ids**

扩展：

```python
build_placebo_sufficient(
    lifecycle,
    event_prestate,
    pair_candidates: pd.DataFrame | None = None,
    *,
    observed_replacement_ids: Collection[int] | np.ndarray | None = None,
)
```

两种输入互斥。生产传：

```python
store.replacement_order_ids()
```

保留 DataFrame 参数供旧测试/调用者兼容。placebo fingerprint 必须不变。

**Step 5：写出时直接 finalize store**

formal panel 不得把 store 物化成完整 DataFrame。写出成功后，artifact path 结构和 telemetry 语义保留；候选 artifact schema/fingerprint 必须显式升级为 v2，不能复用 v1 标识。placebo sufficient fingerprint 在 observed replacement ids 相同的前提下必须保持不变。

同时覆盖 `FormalFactorEngine.run_day()` 的直接调用路径：它也必须为每个股票日使用唯一 staging、调用 store 版 `write_pair_candidates()` 并在成功或异常时正确关闭 store。空结果路径使用相同 Arrow schema，不能调用旧 dict/DataFrame builder。

**Step 6：运行**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_engine.py' `
  '因子/algobench/tests/test_formal_placebo.py' `
  '因子/algobench/tests/test_formal_panel_runner.py' `
  '因子/algobench/tests/test_formal_e2e_2x2.py' `
  -q
```

Expected：PASS。

**Step 7：提交**

```powershell
git add `
  '因子/algobench/src/algobench/formal_engine.py' `
  '因子/algobench/src/algobench/formal_placebo.py' `
  '因子/algobench/src/algobench/formal_panel.py' `
  '因子/algobench/tests/test_formal_engine.py' `
  '因子/algobench/tests/test_formal_placebo.py' `
  '因子/algobench/tests/test_formal_panel_runner.py' `
  '因子/algobench/tests/test_formal_e2e_2x2.py'
git commit -m 'refactor: use pair candidate stores in formal engine'
```

此提交可以暂时通过兼容物化让 scorer 工作，但在 Task 9–10 完成前不得做服务器 benchmark。

---

### Task 9：实现精确的分块 local-best 和普通 scorer 迁移

**Files:**

- Modify: `因子/algobench/src/algobench/formal_pairing.py`
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/tests/test_formal_pairing_columnar.py`
- Modify: `因子/algobench/tests/test_formal_layer2_scorers.py`
- Modify: `因子/algobench/tests/test_formal_chain_scorers.py`
- Modify: `因子/algobench/tests/test_formal_response_scorers.py`

**Step 1：写跨 batch tie-break 测试**

故意把同一 cancel 的候选拆到两个 batch；分别制造：

- 相同 edge score、不同 wall distance。
- 再相同、不同 replacement seq。
- 再相同、不同 replacement id。

新 reducer 结果必须与对完整 DataFrame 调用 `match_candidate_edges(..., local_best)` 完全相同。

**Step 2：实现 reducer**

累计表只保存每个 cancel 当前 best。输入 batch 用完立即释放。

**Step 3：增加 batch transform API**

建议：

```python
def iter_transformed_pair_frames(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    include_price: bool,
    quantity_component: str,
    transform: Callable[[pd.DataFrame], pd.DataFrame] | None = None,
) -> Iterator[pd.DataFrame]:
    ...
```

transform 只能处理当前 batch，不能闭包累积完整候选行。

**Step 4：迁移普通 local-best scorer**

逐个迁移并测试：

- `soft_repost`
- `urgent_repost`
- `residual_size_repost`
- `same_level_refresh`
- `price_saving_repost`
- `aggressive_repost`
- `queue_improving_repost`
- `ctrl_random_cancel` 的 pairing 版本
- `_best_pair_score_by_order`
- chain 路径
- two-sided/active-revision 等“基础评分后 local-best”的路径

每迁移一个 scorer：

1. 写旧完整表与新分块结果等价测试。
2. 运行该测试确认失败。
3. 实现最小迁移。
4. 运行确认 PASS。
5. 再迁移下一个。

**Step 5：登记表保护**

增加测试解析 `PLAN/factor_preregister.yaml`，断言当前生产 pair scorer matching 只属于：

```python
{"match_na", "match_local_best"}
```

未来若登记 `match_mutual_best`/`match_global1to1`，测试必须失败并要求另行实现全局分块算法，而不是静默使用 local best。

**Step 6：运行 scorer tests**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  '因子/algobench/tests/test_formal_layer2_scorers.py' `
  '因子/algobench/tests/test_formal_chain_scorers.py' `
  '因子/algobench/tests/test_formal_response_scorers.py' `
  -q
```

Expected：PASS。

**Step 7：提交**

```powershell
git add `
  '因子/algobench/src/algobench/formal_pairing.py' `
  '因子/algobench/src/algobench/formal_scorers.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  '因子/algobench/tests/test_formal_layer2_scorers.py' `
  '因子/algobench/tests/test_formal_chain_scorers.py' `
  '因子/algobench/tests/test_formal_response_scorers.py'
git commit -m 'perf: stream local-best pair scorers'
```

---

### Task 10：迁移 split、merge、burst 和 response 特殊聚合

**Files:**

- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/tests/test_formal_layer2_scorers.py`
- Modify: `因子/algobench/tests/test_formal_chain_scorers.py`
- Modify: `因子/algobench/tests/test_formal_response_scorers.py`

**Step 1：为 split 写跨 batch 等价测试**

比较旧 `_best_split_groups` 与新流式实现的 evidence ids、score、anchor、source。

**Step 2：实现每 cancel top-k reducer**

只保留旧排序需要的 `group_max_orders`，保留 stable tie-break。

**Step 3：为 merge 写跨 batch 等价测试**

同一 replacement 的 cancel candidates 分布在多个 batch。

**Step 4：实现每 replacement top-k reducer**

累计状态大小上限约为：

```text
unique replacement count × group_max_orders
```

不得累计完整候选 DataFrame。

**Step 5：为 burst 写两遍扫描等价测试**

构造 component 跨 3 个 batch 的图，比较旧实现全部 evidence。

**Step 6：实现两遍扫描**

第一遍只维护 union-find；第二遍只维护 component 充分统计量和唯一节点集合。若某个统计量无法从有限状态精确恢复，停止并记录，不得用近似值替代。

**Step 7：迁移 response scorer**

对 `_score_response_pairs`、unexpected response、queue dilution 等：

```text
读一个 batch
→ 基础 score
→ response/queue 二次 score
→ 当前 batch local best
→ 合并到全局 local best
```

**Step 8：确认生产 scorer 不再完整物化**

```powershell
rg -n `
  'pair_candidates\.to_frame|read_pair_candidates\(' `
  '因子/algobench/src/algobench/formal_engine.py' `
  '因子/algobench/src/algobench/formal_scorers.py' `
  '因子/algobench/src/algobench/formal_panel.py'
```

Expected：正式 stock-day 路径无完整物化。兼容测试 helper 不在这些文件中。

**Step 9：运行**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_layer2_scorers.py' `
  '因子/algobench/tests/test_formal_chain_scorers.py' `
  '因子/algobench/tests/test_formal_response_scorers.py' `
  '因子/algobench/tests/test_formal_e2e_2x2.py' `
  -q
```

Expected：PASS。

**Step 10：提交**

```powershell
git add `
  '因子/algobench/src/algobench/formal_scorers.py' `
  '因子/algobench/tests/test_formal_layer2_scorers.py' `
  '因子/algobench/tests/test_formal_chain_scorers.py' `
  '因子/algobench/tests/test_formal_response_scorers.py'
git commit -m 'perf: bound grouped pair scorer state'
```

---

### Task 11：为生产路径增加候选批次 telemetry

**Files:**

- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Modify: `scripts/single_day_benchmark.py`
- Modify: `因子/algobench/tests/test_formal_panel_runner.py`
- Modify: `因子/algobench/tests/test_single_day_benchmark.py`

**Step 1：写 telemetry 失败测试**

每个 stock-day payload 至少记录：

```text
pair_candidate_rows
pair_candidate_batches
pair_candidate_arrow_bytes
pair_candidate_max_raw_pairs
pair_candidate_max_output_batch_rows
pair_candidate_build_seconds
pair_candidate_store_mode=parquet
pair_candidate_schema_version=pair_candidates_v2
pair_candidate_persisted_column_count=15
pair_candidate_derived_column_count=6
pair_candidate_segment_rejected_count
pair_candidate_missing_segment_rejected_count
pair_candidate_replace_first_live_count
pair_candidate_replace_first_traded_count
```

每日 telemetry 汇总：

```text
sum rows/bytes
max per-stock rows/bytes
max batch rows
top 20 candidate-heavy stocks
```

**Step 2：接入 build stats**

不得为统计再次扫描完整 DataFrame。行数/bytes 从 Arrow/Parquet metadata 和 builder counters 取得。

**Step 3：扩展单日 summary**

`SUMMARY.md` 和 result JSON 增加：

```text
Pair candidate rows
Pair candidate schema/base/derived columns
Largest stock candidate rows/bytes
Max batch rows
Batch bound respected
Column-audit rejection counters
```

`batch bound respected` 为 FAIL 时，整个 benchmark 必须 FAIL。

**Step 4：运行**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_panel_runner.py' `
  '因子/algobench/tests/test_single_day_benchmark.py' `
  -q
```

Expected：PASS。

**Step 5：提交**

```powershell
git add `
  '因子/algobench/src/algobench/formal_engine.py' `
  '因子/algobench/src/algobench/formal_panel.py' `
  'scripts/single_day_benchmark.py' `
  '因子/algobench/tests/test_formal_panel_runner.py' `
  '因子/algobench/tests/test_single_day_benchmark.py'
git commit -m 'feat: report pair candidate batch telemetry'
```

---

### Task 12：改造下游 reader，避免以后重新完整加载

**Files:**

- Modify: `scripts/calibrate_kernel_scales.py`
- Modify: `因子/algobench/src/algobench/formal_stage2.py`
- Modify: `因子/algobench/src/algobench/idio_decomposition.py`
- Modify: `PLAN/factor_preregister.yaml`
- Modify: `因子/algobench/tests/test_calibrate_kernel_scales.py`
- Modify: `因子/algobench/tests/test_formal_stage2.py`
- Modify: `因子/algobench/tests/test_idio_decomposition.py`
- Modify: `因子/algobench/tests/test_pair_candidate_schema_migration.py`

**Step 1：为每个 reader 写多 batch 等价测试**

同一逻辑候选数据分别写为：

- 冻结的 `pair_candidates_v1` fixture。
- 由相同输入生成的 `pair_candidates_v2` fixture。
- v2 用 `iter_pair_candidate_batches()` 每批 2–3 行读取。

比较候选键、6 个派生量、最终校准、Stage 2 和 idio 输出，而不只比较中间 batch。还要断言：

- v1 reader 仍能识别旧 schema 和旧 fingerprint/manifest。
- v2 reader 使用新 schema 和新 fingerprint。
- 同一 v2 内容在不同 batch size/row group 下得到相同 canonical fingerprint。
- v1 全表 hash 与 v2 canonical hash 不要求相等，也不得相互误判为同一版本。

**Step 2：改造 calibration**

禁止：

```python
pd.concat([read_pair_candidates(path) for path in paths])
```

改为逐文件、逐 batch 更新所需样本/统计。如果算法确实要求全局排序或分位数，先确认是否已有严格有界采样/统计结构；没有则新增明确的外存排序或有界 reservoir，并用测试证明语义。不得无说明地把 exact quantile 改成 approximate。

把现有 `REQUIRED_COLUMNS` 拆成：

```python
CALIBRATION_BASE_COLUMNS = (...)
CALIBRATION_DERIVED_COLUMNS = (...)
```

base 直接投影，derived 在当前 NumPy batch 中生成。candidate hash 加入明确的 `pair_candidate_fingerprint_v2` 前缀和固定列顺序，不能再对任意 DataFrame 的全部现有列做隐式 hash。

**Step 3：改造 Stage 2**

把 `_iter_nonrandom_inputs()` 改成传递 batch iterator/store，而不是每股票完整 DataFrame。逐个 processor 改造并保持 `l2_replay_count=0` 等现有契约。

Stage 2 的旧 v1 manifest 继续用 legacy fingerprint 分支；新 v2 manifest 只 hash 明确版本化、固定顺序的 canonical 输入列。禁止继续 hash “DataFrame 当前恰好存在的全部列”，因为这会让无消费者的诊断列影响 resume/复现判断。

**Step 4：改造 idio decomposition**

同样逐 batch 消费；任何需要跨 batch 的 groupby 使用有限 top-k/aggregation state 或外存中间表。idio 的 v1/v2 fingerprint 分支与 Stage 2 遵循同一版本原则。

**Step 5：迁移登记文件**

只有在 reader、fingerprint 和 v1/v2 回归全部通过后，才把 `PLAN/factor_preregister.yaml` 中正式候选 artifact 输入登记为 `pair_candidates_v2`。同时增加测试，确保：

- 新鲜 formal run 只产生/登记 v2。
- 已有 v1 fixture 仍可被 legacy reader 复现。
- 登记文件不会把 v2 当作 v1，也不会允许 schema version 缺失。

**Step 6：运行**

```powershell
python -m pytest `
  '因子/algobench/tests/test_pair_candidate_schema_migration.py' `
  '因子/algobench/tests/test_calibrate_kernel_scales.py' `
  '因子/algobench/tests/test_formal_stage2.py' `
  '因子/algobench/tests/test_idio_decomposition.py' `
  -q
```

Expected：PASS。

**Step 7：提交**

```powershell
git add `
  'scripts/calibrate_kernel_scales.py' `
  '因子/algobench/src/algobench/formal_stage2.py' `
  '因子/algobench/src/algobench/idio_decomposition.py' `
  'PLAN/factor_preregister.yaml' `
  '因子/algobench/tests/test_pair_candidate_schema_migration.py' `
  '因子/algobench/tests/test_calibrate_kernel_scales.py' `
  '因子/algobench/tests/test_formal_stage2.py' `
  '因子/algobench/tests/test_idio_decomposition.py'
git commit -m 'feat: migrate pair candidate consumers to v2'
```

如果 calibration 的 exact 全局统计无法在本任务内安全外存化，把该 reader 保留兼容实现并在最终报告中明确标记“下游仍阻塞”；不得为了让测试通过而改成未经批准的近似算法。

---

### Task 13：完整本地回归和内存结构审计

**Files:** 只修复测试暴露的问题，不顺便重构无关代码。

**Step 1：运行 algobench 全套测试**

```powershell
python -m pytest '因子/algobench/tests' -q
```

Expected：全部 PASS。

**Step 2：运行 scheduler 测试，证明调度契约未受影响**

```powershell
python -m pytest 'lv2_snapshot_workspace/tests/test_scheduler.py' -q
```

Expected：PASS。

**Step 3：运行重点测试第二遍**

```powershell
python -m pytest `
  '因子/algobench/tests/test_formal_pairing.py' `
  '因子/algobench/tests/test_formal_pairing_columnar.py' `
  '因子/algobench/tests/test_pair_candidate_schema_migration.py' `
  '因子/algobench/tests/test_formal_e2e_2x2.py' `
  '因子/algobench/tests/test_single_day_benchmark.py' `
  -q
```

Expected：PASS。

**Step 4：静态审计**

```powershell
rg -n `
  'rows\s*:\s*list\[dict|rows\.append\(\s*\{' `
  '因子/algobench/src/algobench/formal_pairing.py'

rg -n `
  'pair_candidates\.to_frame|pd\.concat\(.*pair|read_pair_candidates\(' `
  '因子/algobench/src' `
  'scripts'

git diff --check 'bbb91259eed08256d01ee4574fd161869f61fcfe' HEAD
git -c core.quotepath=false status --short
```

人工逐项解释所有匹配；生产正式路径不得完整物化候选。

**Step 5：检查 commits**

```powershell
git log --oneline `
  'bbb91259eed08256d01ee4574fd161869f61fcfe..HEAD'
```

Expected：每个任务是独立、可审查、可回滚的 commit。

**Step 6：记录本地验证**

把命令、Python/NumPy/Pandas/PyArrow 版本和测试结果写入 commit/PR 描述，不把大日志提交进仓库。

---

### Task 14：同步服务器并做相同条件的完整单日复测

本任务由用户在服务器执行；Codex 负责提前提供准确命令和根据输出分析。不要让 Codex 声称自己已经连接服务器。

**Step 1：用户同步新 commit 后核对**

```bash
cd /home/wenjie/hdd-store/sirui-quant-research

pwd
git rev-parse HEAD
git -c core.quotepath=false status --short --branch

test -s scripts/run_single_day_benchmark.sh && echo RUNNER_OK
test -s scripts/single_day_benchmark.py && echo MEASURER_OK
bash -n scripts/run_single_day_benchmark.sh && echo BASH_SYNTAX_OK
python scripts/single_day_benchmark.py --help >/dev/null && echo PYTHON_SCRIPT_OK
```

Expected：

- HEAD 等于 Codex 最终 commit。
- 工作树干净。
- 四个 `*_OK` 全部出现。

**Step 2：确认没有旧正式/benchmark 进程**

```bash
pgrep -af 'run_formal_panel|run_guarded|single_day_benchmark' || true
```

Expected：没有相关活动进程。若有，先分析归属，不盲目 kill。

**Step 3：加载环境**

```bash
export SIRUI_REPO_ROOT="$PWD"
source scripts/server-env.sh

export EXPECTED_REVISION="$(git rev-parse HEAD)"
export BENCHMARK_DATE="2020-01-02"
export BENCHMARK_ALLOW_DIRTY=0
export BENCHMARK_MEMORY_MAX="100G"
```

**Step 4：创建全新输出目录**

```bash
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DATE_TOKEN="${BENCHMARK_DATE//-/}"
export BENCHMARK_BASE="$SIRUI_OUTPUT_ROOT/algobench-benchmark/single-day"
export BENCHMARK_BASE="$BENCHMARK_BASE/$STAMP-$(git rev-parse --short HEAD)-$DATE_TOKEN"

mkdir -p "$(dirname "$BENCHMARK_BASE")"

LAUNCHER_LOG="${BENCHMARK_BASE}.launcher.log"
LAUNCHER_PID="${BENCHMARK_BASE}.launcher.pid"
```

禁止使用旧失败目录，禁止 `--resume`。旧失败产物保留作证据，待新结果验收后再由用户决定是否删除。

**Step 5：以完全相同并发启动**

```bash
nohup bash scripts/run_single_day_benchmark.sh \
  > "$LAUNCHER_LOG" 2>&1 < /dev/null &

BENCHMARK_PID="$!"
printf '%s\n' "$BENCHMARK_PID" | tee "$LAUNCHER_PID"

printf 'BENCHMARK_BASE=%s\n' "$BENCHMARK_BASE"
printf 'LAUNCHER_LOG=%s\n' "$LAUNCHER_LOG"
printf 'BENCHMARK_PID=%s\n' "$BENCHMARK_PID"
```

`scripts/run_single_day_benchmark.sh` 继续使用：

```text
workers=4
compute_workers=8
parser_threads=8
MemoryMax=100G
```

第一次复测不得先降并发，否则无法判断算法重构是否真正消除了原峰值。

**Step 6：仅用既有监控观察**

不需要向 IT 查询服务器剩余资源。本次只测这个 cgroup 的：

- wall time。
- `memory.current` / `memory.peak`。
- CPU usage / average cores。
- `memory.events`。
- pids。
- 候选 batch telemetry。
- 产物行数、文件数和 bytes。

**Step 7：等待自然结束并读取**

```bash
RUN_DIR="$BENCHMARK_BASE/run"

cat "$RUN_DIR/SUMMARY.md"

python - "$RUN_DIR/single_day_benchmark_result.json" <<'PY'
import json
import sys
from pathlib import Path

x = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
gib = 1024**3
usage = x.get("resource_usage", {})
outputs = x.get("outputs", {}).get("total", {})
guard = x.get("guard") or {}
pairing = x.get("pair_candidates", {})

print(f"status={x.get('status')}")
print(f"wall_hours={(x.get('wall_seconds') or 0)/3600:.3f}")
print(f"validations={x.get('validations')}")
print(f"memory_peak_GiB={(usage.get('memory_peak_bytes') or 0)/gib:.2f}")
print(f"average_cpu_cores={usage.get('average_cpu_cores')}")
print(f"output_GiB={(outputs.get('bytes') or 0)/gib:.3f}")
print(f"guard_exit_code={guard.get('exit_code')}")
print(f"termination_reason={guard.get('termination_reason')}")
print(f"scope_events_delta={(guard.get('scope') or {}).get('events_delta')}")
print(f"pair_candidates={pairing}")
PY
```

**Step 8：把结果写成独立证据文档**

Create：

```text
PLAN/候选边NumPy_Arrow服务器复测结果_YYYY-MM-DD.md
```

必须记录：

- revision。
- 固定配置。
- PASS/FAIL。
- 完成股票数。
- wall/CPU/memory。
- batch bound。
- 候选行数和产物大小。
- 与旧 `bbb9125` 的差异。
- 下一步决策。

此结果文档单独 commit。

---

## 10. 单日验收门槛

### 10.1 正确性硬门槛

全部满足才算成功：

- `status=PASS`。
- 2182 个预期股票日全部完成。
- `day_artifacts/formal_summary/guard/monitor/scheduler` 全部 PASS。
- 无 duplicate/missing pair keys。
- 无 resume。
- 新产物明确标记为 `pair_candidates_v2`，逐边 Parquet schema 恰为 15 个基础列。
- v2 行 schema 不含 9 个删除字段、6 个派生字段和 `schema_version/date/code` 三个逐行常量。
- v2 metadata/manifest 包含并一致验证 `schema_version/date/code` 和四个审计计数。
- `pair_candidates_v1` legacy reader、v1/v2 schema migration、Stage 2 fixture 和 idio fixture 回归通过。
- v1/v2 的候选主键/行序、15 个基础值、6 个派生值、评分、matching 和最终因子结果与 oracle 一致。
- calibration/Stage 2/idio 使用版本化 canonical-v2 fingerprint，不再 hash 任意全表列集合。
- 固定 2×2 e2e panel、telemetry、placebo fingerprint 与 oracle 一致。
- 无未解释的 warning/error；Python semaphore cleanup warning需要单独记录，但不是候选语义证据。

### 10.2 内存硬门槛

目标：

```text
cgroup memory peak <= 80 GiB
memory.events.max delta = 0
oom/oom_kill = 0
max_output_batch_rows <= 250,000
```

决策区间：

| 新单日峰值 | 结论 |
|---|---|
| `<= 80 GiB` 且 PASS | 内存 P0 通过，保留至少 20 GiB guard headroom |
| `80–90 GiB` 且 PASS | 有改善但余量不足，不启动全量；先分析 top stock/batch |
| `> 90 GiB` 或 `memory.events.max > 0` | 内存验收失败 |
| 再次 100 GiB/exit 137 | 算法或进程常驻问题仍未解决 |

80 GiB 是相对于本作业 100 GiB guard 的工程余量，不代表服务器空闲内存。

### 10.3 时间门槛

旧运行没有完成整日，所以不能把 1h45m 直接当作完整日基准。至少要求：

- 新运行完整结束。
- 吞吐不低于旧部分运行 `1713 / 1.751 ≈ 978 stock-days/hour` 的 80%，即不低于约 782 stock-days/hour。
- 按 2182 股票计算，完整日 wall time 目标不超过约 2h48m。

若内存显著下降但 wall time 超过此门槛，先分析 Parquet 重复扫描和 batch size；不要用增加并发掩盖 I/O/算法退化。

### 10.4 产物门槛

本计划不改变候选行数，但把旧 33 个逐边字段裁剪为 15 个持久化字段，因此文件应显著小于旧格式。旧运行只提供上界参考：

```text
旧 v1 风格完整单日投影 ≈ 17.45 GiB
旧 v1 风格 728 日投影 ≈ 12.4 TiB
```

验收必须报告 v2 的实际单日 bytes、每候选行 bytes 和据此计算的 728 日朴素投影。不能用“15/33”直接线性估算，因为 Parquet 压缩和列类型不同。如果 v2 产物没有显著变小，必须检查是否误写了派生/删除/常量列或是否大小来自其他 artifact；不能直接宣称列审计已生效。

---

## 11. 复测后的决策树

### 情况 A：单日 PASS、峰值 ≤80 GiB，且拿到 v2 实际产物大小

结论：

- NumPy/Arrow 内存改造成功。
- 用 v2 实测 bytes 做新的 728 日朴素投影；在确认存储、wall time 和后续 reader 前仍然**不得直接跑 728 日**。
- 下一步需要 mentor/用户在以下方案中明确选择，并另写计划：

  1. 保留完整 v2 候选边集合和 15 个基础事实，公司确认可接受新的实测投影。
  2. 进一步只持久化可重建的充分统计/生命周期，Stage 2 按需重建候选；这会再次改变 artifact contract，需要新 schema、性能测量和复现测试。
  3. 只保留 matched/top-k edges；这是候选行裁剪，必须重新确认因子、校准和 Stage 2 语义。
  4. 调整日期、股票、因子或阶段范围。

在选择前，最多可以做另一个代表性日期的单日测量；不能用四日或 728 日试跑代替存储决策。

### 情况 B：单日 PASS，但峰值 80–90 GiB

按 telemetry 找：

- candidate rows/bytes 最大的股票。
- 最大 raw pair batch。
- 是否某个特殊 scorer 仍物化完整表。
- worker 是否完成股票后 RSS 不回落。

先用同一日期、同一 revision 做一个**单变量实验**：

- 只改 batch size，或
- 只启用 worker recycling，或
- 只降低 compute worker。

每次只改一项并记录，避免无法归因。

### 情况 C：单日再次碰 100 GiB

不得重试全日。先检查：

1. 正式路径是否还调用 `PairCandidateStore.to_frame()`。
2. top stock 是否单批超过 bound。
3. Arrow/Parquet writer 是否缓存过多 row groups。
4. 特殊 scorer 是否累计完整 edge list/DataFrame。
5. 进程 RSS 是否跨股票持续上涨。
6. 是否意外启用了 `global1to1` 稠密矩阵。

只有在证据显示“每股票内存已受控、上涨来自长期 worker allocator/RSS 不归还”时，才单独修改 scheduler，引入可配置 `max_tasks_per_child` 并补 `lv2_snapshot_workspace/tests/test_scheduler.py`。不要先靠 worker recycling 遮住仍存在的全表对象路径。

### 情况 D：内存 PASS，但结果与旧 oracle 不一致

视为正确性失败。不要接受“NumPy 浮点差一点”作为笼统理由。逐列定位：

- 行集合/顺序。
- wall/event 边界。
- segment。
- overlap state。
- NaN。
- float ULP。
- tie-break。

修复后重新跑全套测试和单日 benchmark。

---

## 12. Definition of Done

代码层：

- [ ] production 候选构造不再创建逐候选边 dict。
- [ ] 每个撤单不再扫描全部 orders。
- [ ] 时间和事件窗口都由 `searchsorted` 缩小。
- [ ] pair-level mask 和 component 计算为 NumPy 向量化。
- [ ] v2 每条候选只持久化审计确认的 15 个基础字段。
- [ ] 6 个派生字段只在有界 batch 中生成，3 个常量字段只存文件级。
- [ ] 9 个删除字段不出现在 v2 行 schema；segment/overlap 等诊断由文件级计数保留。
- [ ] Arrow batch 有明确 row bound。
- [ ] production formal engine/scorer 不完整物化候选表。
- [ ] 普通和特殊 scorer 都有旧/新等价测试。
- [ ] `pair_candidates_v2` schema、metadata 和 canonical fingerprint 明确版本化。
- [ ] 已有 `pair_candidates_v1` 保持可读且不被覆盖；v1/v2 数值结果等价。
- [ ] calibration、Stage 2、idio 和登记文件均已迁移到 v2。
- [ ] 全部相关 pytest 通过。
- [ ] 代码按任务拆分 commit。

服务器层：

- [ ] 用户已同步并核对准确 revision。
- [ ] `2020-01-02`、4/8/8、100G、无 resume 的新鲜 benchmark 完整 PASS。
- [ ] 2182/2182 股票日完成。
- [ ] cgroup peak 达到验收门槛且 `memory.events.max=0`。
- [ ] 得到完整单日 wall、CPU、peak memory、candidate rows、batch stats、output bytes。
- [ ] 结果写入独立证据文档。

决策层：

- [ ] 明确区分“内存修复是否成功”和“728 日存储是否可接受”。
- [ ] 在存储/任务范围决策前没有启动正式全量任务。
- [ ] 下一阶段有用户/mentor 明确授权，而不是由 Codex擅自改变研究范围。

---

## 13. 给执行 Codex 的最后约束

1. 先测试后实现；每个任务单独 commit。
2. 不修改用户无关文件，不清理旧服务器证据。
3. 不用降低并发、提高内存上限或缩小数据范围来伪造第一次验收成功。
4. 不把 exact 算法静默改成 approximate。
5. 不删除或原地覆盖既有 `pair_candidates_v1`；新产物必须使用 `pair_candidates_v2`，不得把裁剪后的文件伪装成 v1。
6. 遇到无法流式精确计算的 scorer，停止该子任务，输出具体输入依赖和阻塞点；不要自行改变因子定义。
7. 本地完成的结论只限代码和测试；服务器性能结论必须等用户实际运行返回证据。
