# Open5m Nine-Parameter Real-Data Calibration and 60-Second Gate Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 实现旧因子剩余九组结构参数的真实数据定标管线，把一个完整代表日、全市场、正式同构业务命令的端到端耗时优化到不超过 60.000 秒；第一次达标后立即停止，等待人工审核，不启动 2024-01-02 至 2026-06-30 的全时段计算。

**Architecture:** 定标管线直接从规范化 Open5m 真实数据构造九组参数所需的最小充分统计量；每个股票日只做一次因果回放，并在工作进程内完成事件级、订单级、episode 级归约。单日结果以可校验的有序加权支持集和覆盖率统计写入日分片；全时段获批后，再对日分片做严格的等事件/订单、等股票日、等日期三层加权和右连续精确分位数合并。L2 总分使用既定 raw nested max，本管线不构造 scorer CDF、依赖分组或 noisy-OR 参数。

**Tech Stack:** Python 3.11、NumPy、PyArrow/Parquet、现有 algobench Open5m 读取与因果回放组件、pytest、`scripts/run_guarded.py`、Bash、PowerShell、SSH、Git。

---

## 1. 执行结论和授权边界

本计划分为两个阶段：

1. **本次获准执行的阶段：** 写代码、测试、提交、推送、部署精确 revision，选择并冻结一个代表交易日，反复执行完整单日全市场任务并优化，直到端到端 wall time `<= 60.000s`。
2. **尚未获准执行的阶段：** 2024-01-02 至 2026-06-30 全交易日、全市场正式定标。

以下规则是硬闸门：

- 单日任务必须正常退出并通过全部正确性检查，才有资格判断耗时。
- `wall_seconds <= 60.000` 才算达标，恰好 60.000 秒算达标。
- 第一次出现合格的完整单日运行后，立即停止实施任务并提交人工审核材料。
- 停止时不得创建或启动全时段 launcher，不得在 `formal-results` 建立正式结果链接。
- 只有收到新的、明确的人工批准后，才执行本计划第 13 节的全时段步骤。
- 最终 ETA 的安全系数固定为 `1.0`，不得乘 `1.5` 或其他隐含系数。
- 未完成、被中止、OOM、watchdog 失败、非零退出、缺失股票或只完成较轻股票的运行，均不得用于 60 秒判定或全时段外推。

实施时使用 `@Code` 组织代码修改和验证；遇到性能不达标时使用 `@diagnosing-bugs` 做基于 profile 的逐轮定位。不要通过减少市场范围、缩短 09:30-09:35 窗口、近似分位数、跳过参数组或把预计算移出计时边界来“达标”。

## 2. 最终定标合同

权威需求来源：

- `reports/2026-08/2026-08-28-旧因子修改idea.md`，尤其是第 20.8 节及相应因子定义。

真实数据范围：

- 日期：`2024-01-02` 至 `2026-06-30`，两端包含。
- 日内窗口：`09:30:00` 至 `09:35:00`，沿用项目既有端点合同。
- 股票范围：每个交易日正式全市场 universe；不得用抽样股票代替。
- 数据类型：真实 L2 行情、逐笔委托/成交及合同要求的真实元数据。
- 禁止：placebo、合成样本、随机伪数据、收益标签、未来信息。

九组参数如下。实现前先把每组的观测单位、过滤条件、方向、样本计数和回退层级固化为代码常量和测试。

| ID | 参数/产物 | 观测单位和算法合同 | 定标输出 |
|---|---|---|---|
| `f16_priority_scales` | `c_queue`、`c_priceprio`，且 `q0=0` | 按文档的优先级损失原始量分别收集；先在股票日内对合格订单等权，再对有样本股票日等权、日期等权 | 两个尺度及覆盖率；`q0` 作为固定常量记录，不估计 |
| `f31_bottleneck_threshold` | `tau_hc` | 只收集 f31 瓶颈原始量，不得用最终 f31 分数替代 | 全期右连续 `P75` |
| `f40_matching_gates` | f40 门限和 `theta40_L` | 严格构造 f40 episode、可行边及全局匹配；按定义执行两轮门限估计 | 每个门限、轮次诊断、覆盖率 |
| `lambda40` | episode 尺度 | 每个合格 episode 只保留该 episode 的最佳原始 `W`，不能收集最终 f40 分数 | 全期右连续 `P05` |
| `lambda42` | BBO 事件尺度 | 每个合格 BBO 事件只保留定义内最佳原始 `R`，不能收集最终 f42 分数 | 全期右连续 `P05` |
| `f85_depth_scale` | 最优档双边总深度尺度 | 每个观测用 `D_i = Q_same_best + Q_opp_best`；按股票/分组回退合同聚合 | 合同指定统计量、分组表、覆盖率和回退路径 |
| `lambda_RV` | 每个有效 1 秒区间的 RV 尺度 | 在固定 1 秒网格上计算有效区间量；`z03` 使用 `n_RV * lambda_RV`，`z09` 使用 `lambda_RV`，不得除以 32 | 全期右连续 `P10`、有效区间覆盖率 |
| `z12_depth_scales` | bid/ask Top5 深度尺度 | bid、ask 独立估计；股票至少 20 个合格股票日，否则按回退层级处理 | 双边股票表、分组表、回退路径和覆盖率 |
| `p03_depletion_scale` | `theta_D_p03` | 只收集 p03 定义的触发到动作关系中的真实耗竭量，不能用任意相邻事件深度下降代替 | 合同指定统计量及覆盖率 |

精确加权合同：

1. 股票日内部：该参数定义中的事件或订单等权；如果参数先要求“每 episode/BBO 事件取最佳值”，先完成该归约，再把归约后的观测等权。
2. 日期内部：有至少一个合格观测的股票日等权。没有该参数合格观测的股票日不进入该参数的分母，但必须进入缺失与覆盖率计数。
3. 全时段：有至少一个合格股票日的日期等权。没有该参数合格股票日的日期不进入该参数的分母，但必须显式记录。
4. 分位数：右连续广义逆，返回第一个满足累计权重 `>= p * total_weight` 的真实观测值。
5. ties：按数值升序稳定合并；相同值先合并权重后越过阈值，输出不依赖进程完成顺序或文件顺序。
6. 空样本：不得臆造默认数值；该参数组 fail closed，结果 JSON 记录原因、缺失层级和计数。
7. 最小样本：f85 分组至少 50 个合格股票日；z12 股票自身至少 20 个合格股票日，分组至少 50 个合格股票日。
8. f85 回退：`exchange × board × liquidity` → `exchange × board` → `exchange` → `global`。
9. z12 回退：`stock` → `exchange × board × liquidity` → `exchange × board` → `exchange` → `global`，bid/ask 独立判断。

L2 合成合同：最终 63 个成员的 L2 总分按 L5、P14、C15、R29 的 raw nested max 合成；同时命中的成员全部保留，不做依赖分组、去重或互斥分配。这一合同不需要定标结果，故本计划只验证定标代码没有构造或消费下列产物：

- scorer 经验 CDF；
- family/cross-family dependence；
- `alpha`、`beta`、`tau` noisy-OR 参数；
- 63 列 scorer score matrix；
- `capture_order_scores=True` 的全因子执行路径。

## 3. 单日 60 秒性能合同

### 3.1 计时边界

主判定时间为业务命令自身用单调时钟记录的：

```text
Python 进程进入正式入口
  → 配置和输入清单校验
  → 真实数据读取/解码
  → 全市场规范化与一次因果回放
  → 九组最小充分统计量计算
  → 单日有序支持集、覆盖率、结果 JSON 原子落盘
  → 重新读取并校验输出
  → 正常退出
```

下列时间不计入业务 wall time，但必须另行报告：Git 部署、等待 `heavy_task` 锁、人工审核等待。

下列工作不得移出业务计时边界：解释器启动、模块导入、首次 JIT、配置解析、源数据读取、当日缓存校验、输出写入及业务正确性校验。全时段正式任务将复用的、按 revision 和输入收据寻址的通用原始日包可以使用，但不得预先缓存代表日的定标结果或九组充分统计量。

`run_summary.json` 中的单调时钟 wall time 是闸门权威值；guard 的开始/结束时间用于交叉核对。两者差异超过 2 秒时必须解释，不能直接判定通过。

### 3.2 完整性条件

单日通过必须同时满足：

- 日期等于冻结的代表日；
- universe 与正式全市场清单哈希一致；
- 输入收据、源文件/查询范围和列投影完整；
- 计划要求的九组采集器全部执行，状态不允许 `skipped`；
- 当日实际有样本的参数组均写出有序支持集、权重和覆盖率；无样本组按合同 fail closed；
- 处理股票数、输入行数和各事件类型计数与独立清单核对一致；
- 没有重复股票日、未归属事件、时间穿越或未来数据读取；
- output 原子发布完成，临时目录没有被误当成完成结果；
- guard 正常退出、无 OOM、无 watchdog 失败、业务退出码为 0；
- `wall_seconds <= 60.000`。

### 3.3 代表日冻结

沿用仓库的代表日选择器：对正式日期范围内每个交易日的 `stock_count`、L1/L2 事件、订单、成交和原始字节数计算秩，选择综合负载最接近 `P75` 的有效交易日。先校验既有 `benchmark_day_selection.json` 的算法版本、输入清单和哈希；校验通过则复用已选的 `2026-04-22`，否则用同一合同重新生成并冻结新的选择文件。

从第一次可比运行开始，所有优化轮次必须使用相同日期、相同 universe、相同 09:30-09:35 窗口、相同输入收据和相同最终资源配置。专门做资源参数搜索的运行应标记为 configuration trial，不能表述为因果 A/B。

## 4. 数据流和性能结构

```text
真实数据列投影 / 已验证的通用原始日包
                  │
                  ▼
       单股票日规范化 + 一次因果回放
                  │
       ┌──────────┼──────────┐
       ▼          ▼          ▼
  pair/chain   BBO/grid   depth/priority
  episode      intervals  observations
       └──────────┼──────────┘
                  ▼
       工作进程内按合同归约并排序/RLE
                  │
                  ▼
       父进程完成即合并，写单个日 pack
                  │
                  ▼
        覆盖率 + 正确性 + benchmark result

获批后：多个真实日 pack ──精确 k-way merge──九组正式参数 bundle
```

性能设计遵循以下已经在公司任务中验证过的经验：

| 参考文件 | 本计划采用的做法 |
|---|---|
| `D:/MG/！Internship/BUILD/汇报/content/daily/2026-07-22.md` | 时间戳整数化、预索引、数组化热循环；同一股票日共享一次回放；不物化全候选边；工作完成即归约；日 pack 代替大量小文件；查询端列投影和时间下推；长期工作进程、有限队列 |
| `D:/MG/！Internship/BUILD/汇报/content/daily/2026-07-29.md` | 先做廉价 eligibility gate；精确分位数使用本地有序 run/k-way merge，不用 Pandas 全量物化和直方图近似；热文件放本机 `/tmp`；runtime cache 与 revision 绑定；按完整端到端任务 profile，不用局部函数测速替代 |
| `D:/MG/！Internship/BUILD/汇报/content/daily/2026-08-06.md` | 固定真实性能合同；只做一次 replay；仅构造所需列；先过滤再生成宽记录；避免远端文件锁；正确性要求完整交易日，不能用先完成的轻股票；失败的优化实验不进入最终实现 |

初始实现原则：

- 新建专用九参数采集路径，不再调用完整 63 scorer engine。
- 对同一股票日只规范化、排序和因果回放一次。
- 在工作进程内完成 episode/BBO/订单级最佳值归约，只向父进程返回紧凑的排序后 RLE 支持集和计数。
- 大数组按有界批次处理；不得把全市场候选 pair 或全量 Pandas DataFrame 常驻内存。
- 查询只读九组合同所需列，并把日期、时间窗、市场过滤下推至数据源。
- 共享原始输入，不共享依赖时间窗或代码 revision 的派生定标结果。
- worker 临时 run 放在 `/tmp/sirui-open5m-structural-calibration/<RUN_ID>`；持久 scratch、结果和清单仍写入用户指定根目录。
- 本地热进度每个股票更新，持久 `progress.json` 至少每 30 秒原子刷新一次，以便 watchdog 观察真实进度。
- 并发、BLAS/Arrow 线程、解析线程和进程池必须统一预算，禁止隐式过量订阅。

## 5. 目标文件

实施者应先用 `rg` 确认符号和现有调用点，再按实际仓库结构做最小改动。预期文件如下：

**新增：**

- `因子/algobench/src/algobench/formal_structural_calibration.py`：九组原始观测、股票日归约、日 pack schema。
- `因子/algobench/src/algobench/formal_calibration_quantiles.py`：右连续精确加权分位数、有序 run 和 k-way merge。
- `因子/algobench/configs/formal_real_data_calibration_open5m_2024_2026q2_v2.yaml`：最终九组管线配置。
- `因子/algobench/tests/test_formal_structural_calibration.py`：九组公式和边界测试。
- `因子/algobench/tests/test_formal_calibration_quantiles.py`：三层加权与精确分位数测试。

**修改：**

- `因子/algobench/src/algobench/formal_real_data_calibration.py`
- `因子/algobench/src/algobench/formal_calibration_statistics.py`
- `因子/algobench/src/algobench/formal_engine.py`
- `因子/algobench/src/algobench/formal_scorers.py`
- `因子/algobench/src/algobench/formal_pairing.py`
- `因子/algobench/src/algobench/formal_chains.py`
- `因子/algobench/src/algobench/formal_event_replay.py`
- `scripts/run_open5m_real_data_calibration.py`
- `scripts/build_open5m_real_data_calibration_result.py`
- `scripts/estimate_open5m_real_data_calibration_eta.py`
- `因子/algobench/tests/test_formal_real_data_calibration.py`
- `因子/algobench/tests/test_formal_calibration_statistics.py`
- `因子/algobench/tests/test_run_open5m_real_data_calibration.py`
- `因子/algobench/tests/test_build_open5m_real_data_calibration_result.py`
- `因子/algobench/tests/test_estimate_open5m_real_data_calibration_eta.py`

**保留为历史复现、但从 v2 正式路径移除依赖：**

- `因子/algobench/src/algobench/formal_calibration_scratch.py`
- `因子/algobench/configs/formal_real_data_calibration_open5m_2024_2026q2_v1.yaml`

不要直接修改历史归档 `/home/wenjie/src/sirui-quant-research-archive-open3m-derived-20260806`，也不要在那里运行任务。

## 6. 分步实施

### Task 1：保护工作区并冻结合同

**Files:**

- Read: `reports/2026-08/2026-08-28-旧因子修改idea.md`
- Read: 本计划列出的现有源码、配置和测试
- Create: 当次实施日志中的 workspace baseline 记录

**Step 1：记录本地状态**

在本地原仓库执行：

```powershell
Set-Location 'D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research'
git rev-parse HEAD
git branch --show-current
git status --short
git remote -v
```

保存初始 HEAD、branch、`status --short`。现有无关修改属于用户：不得自动 reset、clean、stash、删除或覆盖。

**Step 2：建立合同清单**

用 `rg` 找出旧 14 组 schema、scorer codebook、Stage B、`capture_order_scores`、noisy-OR bundle、`histogram_bins` 的全部调用点，形成仅供实施检查的清单。不得把旧产物继续接入 v2。

**Step 3：确认工作方式**

默认直接在本地 `main` 做小步修改。只有冲突风险实际出现时才创建额外 worktree；如创建，任务结束前必须合并回 `main` 并移除 worktree。

### Task 2：先写九组 schema 和禁止旧依赖的失败测试

**Files:**

- Modify: `因子/algobench/tests/test_formal_calibration_statistics.py`
- Modify: `因子/algobench/tests/test_run_open5m_real_data_calibration.py`
- Modify: `因子/algobench/tests/test_build_open5m_real_data_calibration_result.py`

**Step 1：写失败测试**

至少覆盖：

```python
def test_v2_schema_contains_exactly_nine_parameter_groups(): ...
def test_v2_runner_does_not_require_scorer_codebook_or_consensus_bundle(): ...
def test_v2_result_rejects_scorer_cdf_dependence_and_noisy_or_fields(): ...
def test_benchmark_result_is_not_a_formal_calibration_bundle(): ...
def test_empty_required_group_fails_closed_with_coverage(): ...
```

断言顺序固定、ID 与第 2 节一致、参数组恰好为 9。

**Step 2：运行测试，确认因旧实现失败**

```powershell
python -m pytest -q `
  '因子/algobench/tests/test_formal_calibration_statistics.py' `
  '因子/algobench/tests/test_run_open5m_real_data_calibration.py' `
  '因子/algobench/tests/test_build_open5m_real_data_calibration_result.py'
```

预期：新增 v2 测试失败，失败原因明确指向 14 组 schema 或旧 Stage A/B 依赖，不允许导入错误、fixture 缺失等无关失败。

**Step 3：实现 v2 schema**

- 将活动 schema 升为明确的 v2 名称。
- 为 benchmark result 和正式 full-period bundle 定义不同 schema。
- benchmark result 只能声明 `calibration_status: benchmark_candidate`。
- 正式 bundle 只有全时段且获批后才可声明 `calibration_status: complete`。
- 旧 v1 只保留显式历史读取入口，不得成为默认路径。

**Step 4：测试通过并提交**

```powershell
python -m pytest -q `
  '因子/algobench/tests/test_formal_calibration_statistics.py' `
  '因子/algobench/tests/test_run_open5m_real_data_calibration.py' `
  '因子/algobench/tests/test_build_open5m_real_data_calibration_result.py'
git add -- '因子/algobench/src/algobench/formal_calibration_statistics.py' '因子/algobench/tests/test_formal_calibration_statistics.py' '因子/algobench/tests/test_run_open5m_real_data_calibration.py' '因子/algobench/tests/test_build_open5m_real_data_calibration_result.py'
git commit -m "Define nine-group structural calibration schema"
```

只暂存本任务文件；提交前再次检查 `git diff --cached --check` 和 `git status --short`。

### Task 3：实现精确三层加权和有序 run

**Files:**

- Create: `因子/algobench/src/algobench/formal_calibration_quantiles.py`
- Create: `因子/algobench/tests/test_formal_calibration_quantiles.py`

**Step 1：用朴素参考实现写失败测试**

覆盖：

- 单股票日事件等权；
- 股票日样本数不同但股票日权重相等；
- 日期内股票数不同但日期权重相等；
- ties、零值、负值、极端浮点值；
- `P01/P05/P10/P50/P75/P90/P99/P99.9`；
- 恰好越过、恰好等于累计权重阈值；
- 输入和进程完成顺序变化时输出字节一致；
- 无正样本/无合格样本 fail closed；
- 分组键和 bid/ask 独立支持集。

**Step 2：实现最小 API**

目标接口：

```python
@dataclass(frozen=True)
class WeightedSupportRun:
    values: np.ndarray
    weights: np.ndarray
    eligible_observations: int

def reduce_stock_day(values: np.ndarray) -> WeightedSupportRun: ...
def merge_equal_stock_days(runs: Sequence[WeightedSupportRun]) -> WeightedSupportRun: ...
def merge_equal_dates(runs: Sequence[WeightedSupportRun]) -> WeightedSupportRun: ...
def right_continuous_quantiles(
    runs: Sequence[WeightedSupportRun], probabilities: Sequence[float]
) -> dict[float, float]: ...
```

实现要求：

- 每个 run 先排序并对相同值做 RLE；
- 合并使用 k-way merge，不拼接为全量 Pandas 表；
- 使用明确、稳定的浮点累加策略；
- support 文件包含 schema version、dtype、排序方向、权重层级和内容哈希；
- 不保留 `histogram_bins` 或任何近似模式。

**Step 3：运行测试和小规模 profile**

```powershell
python -m pytest -q '因子/algobench/tests/test_formal_calibration_quantiles.py'
```

随机数据只能用于单元测试中的算法等价性，不得用于定标、单日 gate 或 ETA。

**Step 4：提交**

```powershell
git add -- '因子/algobench/src/algobench/formal_calibration_quantiles.py' '因子/algobench/tests/test_formal_calibration_quantiles.py'
git commit -m "Add exact hierarchical calibration quantiles"
```

### Task 4：实现九组共享原始观测构造器

**Files:**

- Create: `因子/algobench/src/algobench/formal_structural_calibration.py`
- Create: `因子/algobench/tests/test_formal_structural_calibration.py`
- Modify as needed: `formal_scorers.py`、`formal_pairing.py`、`formal_chains.py`、`formal_event_replay.py`

**Step 1：为每一组写直接公式 oracle**

测试内用小型、人工可核对的确定性真实结构 fixture 写朴素实现；fixture 只验证代码，不进入定标输出。必须覆盖：

- f16 queue 与 price-priority 两路样本不混合，`q0` 固定为 0；
- f31 使用瓶颈原始量，不使用最终 score；
- f40 严格 episode 边、可行门限、全局匹配和两轮流程；
- `lambda40` 每 episode 只留最佳 `W`；
- `lambda42` 每 BBO 事件只留最佳 `R`；
- f85 是同侧最优档加对侧最优档；
- RV 严格固定 1 秒网格和有效区间规则；
- z12 Top5 bid/ask 独立；
- p03 只认合同内触发到动作关系；
- 同时命中的观测都保留；
- 所有时间关系保持因果，边界时间戳按主文档合同处理。

**Step 2：抽取共享 primitive，而不是复制另一份业务公式**

最终 scorer 和定标采集器必须调用相同的非归一化 primitive 构造器。定标只截取参数估计需要的原始量，不运行最终评分、历史 baseline 或 L2 合成。

建议接口：

```python
@dataclass(frozen=True)
class StockDayCalibrationObservations:
    supports: Mapping[str, np.ndarray]
    grouped_supports: Mapping[str, Mapping[GroupKey, np.ndarray]]
    coverage: Mapping[str, CoverageCounts]
    telemetry: StockDayTelemetry

def collect_structural_calibration_observations(
    normalized_events: NormalizedStockDay,
    replay: CausalReplay,
    metadata: StockMetadata,
) -> StockDayCalibrationObservations: ...
```

**Step 3：用数组化实现替换逐行热循环**

- 时间戳预先转换为整数；
- BBO、side、price level、order id 建立紧凑索引；
- eligibility mask 先算，随后才创建 pair/episode 记录；
- 需要全局匹配的 f40 只保留求解所需字段；
- 不生成完整候选边文件；
- 每组观测生成后立即归约为排序/RLE 支持。

**Step 4：运行测试**

```powershell
python -m pytest -q `
  '因子/algobench/tests/test_formal_structural_calibration.py' `
  '因子/algobench/tests/test_formal_scorers.py' `
  '因子/algobench/tests/test_formal_pairing.py' `
  '因子/algobench/tests/test_formal_chains.py'
```

若某文件不存在，用 `rg --files` 找对应既有测试；不要因为路径不同跳过相关回归。

**Step 5：提交**

```powershell
git add -- <本任务实际修改的源码和测试文件>
git commit -m "Build shared structural calibration observations"
```

### Task 5：改造单日专用管线，移除全 scorer 路径

**Files:**

- Modify: `因子/algobench/src/algobench/formal_real_data_calibration.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `scripts/run_open5m_real_data_calibration.py`
- Create: `因子/algobench/configs/formal_real_data_calibration_open5m_2024_2026q2_v2.yaml`
- Modify: 对应测试

**Step 1：写失败测试**

至少断言：

```python
def test_v2_calibration_never_calls_full_scorer_engine(): ...
def test_v2_calibration_never_enables_capture_order_scores(): ...
def test_one_stock_day_is_replayed_exactly_once(): ...
def test_worker_returns_compact_runs_not_raw_candidate_rows(): ...
def test_day_pack_publish_is_atomic_and_resumable(): ...
def test_resume_rejects_revision_or_input_receipt_mismatch(): ...
```

**Step 2：实现专用 consumer**

- worker 收到一个股票日的最小列数据；
- 完成一次规范化和因果回放；
- 调用 Task 4 的九组观测构造器；
- 在 worker 内按股票日归约；
- 父进程按完成顺序立即吸收 compact run，不能等待全部 future 后一次性拼接；
- 每个日期只写一个或少量 bucketed pack，不为每只股票写大量小文件；
- pack 先写临时路径，校验后 `os.replace` 原子发布；
- revision、配置哈希、输入收据不一致时拒绝 resume。

**Step 3：定义 v2 配置**

配置至少固定：

```yaml
schema_version: open5m-structural-calibration-run-v2
date_start: '2024-01-02'
date_end: '2026-06-30'
window_start: '09:30:00'
window_end: '09:35:00'
parameter_group_count: 9
quantile_mode: exact_sorted_runs
memory_max: 100G
progress_checkpoint_seconds: 30
```

配置引用正式 universe、交易日历、真实数据源和 kernel bundle 的路径/哈希。不得包含 scorer codebook、63 scorer 数、family order、tail threshold、`alpha/beta/tau` 或直方图 bins。

初始并发只是待实测设置，不是硬编码真理。先检查服务器 `nproc`、NUMA、BLAS/Arrow 线程环境和数据源限制，推荐从“少量读取进程 + 不超过物理核数的计算进程 + 有界队列 + 单解析线程”开始；每次资源变化都写入结果 JSON。最终通过运行所用资源配置必须冻结，并用于后续正式全时段任务。

**Step 4：为每阶段加单调计时和计数**

`run_summary.json` 至少包含：

- `business_revision`、config/input/universe/calendar hashes；
- `date`、window、股票数及各类输入行数；
- `source_read_seconds`、`normalize_replay_seconds`、各采集器秒数、`reduce_seconds`、`write_verify_seconds`、`wall_seconds`；
- worker/线程/队列/批次和峰值内存；
- 每组 eligible/filtered/missing/fallback 数；
- output/scratch/hot path；
- 完整性、正确性和 `under_60s` 三类状态。

阶段计时不能因并发相加后冒充 wall time；wall time 必须由入口和正常退出之间的单调时钟直接测得。

**Step 5：运行本地测试并提交**

```powershell
python -m pytest -q `
  '因子/algobench/tests/test_formal_real_data_calibration.py' `
  '因子/algobench/tests/test_run_open5m_real_data_calibration.py'
git add -- <本任务实际修改文件>
git commit -m "Run nine-parameter calibration in one replay"
```

### Task 6：实现 benchmark result、闸门和 ETA

**Files:**

- Modify: `scripts/build_open5m_real_data_calibration_result.py`
- Modify: `scripts/estimate_open5m_real_data_calibration_eta.py`
- Modify: 对应测试

**Step 1：写失败测试**

覆盖：

- `59.999` 和 `60.000` 通过，`60.001` 不通过；
- 非零退出、OOM、watchdog、缺文件、股票不全、hash 不符，即使小于 60 秒也失败；
- 单日结果绝不标记为正式参数 bundle；
- ETA multiplier 恰好是 `1.0`；
- ETA 使用正式交易日历计算的实际日期数，不静默硬编码；
- guard manifest 若是指针，能解析并校验真实 guard report；
- scratch orphan 被列出；
- 观察性 comparison 不标成因果 A/B。

**Step 2：实现结果构建**

单日成功后生成：

- `<RUN_ROOT>/result.json`
- `<RUN_ROOT>/run_summary.json`
- `<RUN_ROOT>/daily_supports/manifest.json`
- `<RUN_ROOT>/business_correctness.json`
- `<RUN_ROOT>/scratch_inventory.json`

`result.json` 明确区分：`complete_business_run`、`correctness_passed`、`under_60s`、`human_review_required`。只有前三项为 true 时，`human_review_required` 才为 true；这表示必须停下来，不表示获准全跑。

**Step 3：实现机械外推**

先从正式交易日历生成 `[2024-01-02, 2026-06-30]` 的有效日期列表并保存哈希。机械 ETA：

```text
per_day_projection_seconds = passing_single_day_wall_seconds * trading_day_count
final_merge_projection_seconds = 单日真实 pack 合并的实测时间，按实际日 pack 字节数作线性机械外推
projected_total_seconds = per_day_projection_seconds + final_merge_projection_seconds
safety_multiplier = 1.0
```

同时逐项报告输入读取、回放、采集、归约、写入的单日实测时间；明确说明这只是机械外推，不是工期承诺。不得加入 1.5 倍安全系数。

**Step 4：测试并提交**

```powershell
python -m pytest -q `
  '因子/algobench/tests/test_build_open5m_real_data_calibration_result.py' `
  '因子/algobench/tests/test_estimate_open5m_real_data_calibration_eta.py'
git add -- <本任务实际修改文件>
git commit -m "Enforce the calibration benchmark review gate"
```

### Task 7：本地全量回归和静态审计

**Step 1：运行目标测试**

```powershell
python -m pytest -q `
  '因子/algobench/tests/test_formal_calibration_quantiles.py' `
  '因子/algobench/tests/test_formal_structural_calibration.py' `
  '因子/algobench/tests/test_formal_real_data_calibration.py' `
  '因子/algobench/tests/test_formal_calibration_statistics.py' `
  '因子/algobench/tests/test_run_open5m_real_data_calibration.py' `
  '因子/algobench/tests/test_build_open5m_real_data_calibration_result.py' `
  '因子/algobench/tests/test_estimate_open5m_real_data_calibration_eta.py'
```

随后运行 algobench 正式 scorer、pairing、chains、event replay 的相关回归测试和仓库已有 lint/type check 命令。

**Step 2：静态禁止项审计**

在 v2 runner 的传递依赖和配置里确认不存在：

```powershell
rg -n "scorer_codebook|capture_order_scores|family_dependence|cross_family|noisy.?or|alpha|beta|tau|histogram_bins" `
  'scripts/run_open5m_real_data_calibration.py' `
  '因子/algobench/configs/formal_real_data_calibration_open5m_2024_2026q2_v2.yaml' `
  '因子/algobench/src/algobench/formal_structural_calibration.py'
```

预期：没有活动配置/执行依赖；若命中只允许是明确拒绝旧字段的校验或测试。

**Step 3：检查 diff**

```powershell
git diff --check
git status --short
git diff --stat
```

确认无关修改仍保持原样，本任务没有把它们纳入提交。

### Task 8：本地提交、推送和服务器精确部署

**Step 1：完成本任务最终提交**

```powershell
git add -- <仅本任务文件>
git diff --cached --check
git commit -m "Prepare real-data calibration benchmark"
git push origin main
$expectedRevision = git rev-parse HEAD
$expectedRevision
```

如果并发任务已推动远端 main，先停止并检查差异；不得自动 rebase、reset 或覆盖用户工作。解决后记录唯一 `EXPECTED_REVISION`。

**Step 2：服务器部署前检查**

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
git ls-remote --exit-code origin refs/heads/main
git status --short
'@
$remoteScript | ssh sirui-server bash -s
```

GitHub 认证失败或服务器 checkout 不 clean 时立即停止；不要用 scp、bundle、reset、clean、stash 或手工复制绕过。

**Step 3：部署精确 revision**

将下方占位符替换为本地记录的精确 SHA：

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
git fetch --prune origin
git switch main
git pull --ff-only origin main
test "$(git rev-parse HEAD)" = "<EXPECTED_REVISION>"
test -z "$(git status --porcelain=v1)"
'@
$remoteScript | ssh sirui-server bash -s
```

**Step 4：检查重任务和服务器能力**

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
source scripts/server-env.sh
pgrep -af 'run_guarded.py|run_open5m_real_data_calibration|structural-calibration' || true
nproc
free -h
df -h /home/wenjie/hdd-store /tmp
'@
$remoteScript | ssh sirui-server bash -s
```

如已有重任务，占用同一 `heavy_task` 或资源冲突，停止启动并报告；不要绕过锁。

### Task 9：校验并冻结代表日

**Step 1：审计可复用证据**

可审计此前运行根目录：

```text
/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/cal-day-20260422-a772c94-a1-0703
```

只复用与最终九组算法无关且哈希可验证的内容，例如代表日选择清单、原始输入收据和资源遥测。该目录没有完整成功的单日结果，因此不得复用其中的 scorer/Stage A 业务产物，也不得把其耗时当作新管线基线。

**Step 2：冻结 selection artifact**

校验或重新生成：

```text
<BENCHMARK_ROOT>/benchmark_day_selection.json
```

文件至少包含选择器版本、候选日期范围、每个负载字段、秩合成方法、正式日历哈希、输入元数据哈希、选中日期和生成 revision。预期优先复用 `2026-04-22`；若校验不通过，新的日期必须由算法决定，不能手选较轻日期。

### Task 10：启动第一次完整单日真实数据运行

推荐路径约定：

```text
RUN_ID=calibration-nine-<YYYYMMDD>-<SHORT_REV>-r01
RUN_ROOT=/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/<RUN_ID>
SCRATCH_ROOT=/home/wenjie/hdd-store/scratch/sirui/calibration-benchmarks/<RUN_ID>
OUTPUT=<RUN_ROOT>/daily_supports
PROGRESS_PATH=<RUN_ROOT>/progress.json
RESULT_JSON=<RUN_ROOT>/result.json
```

**Step 1：在服务器创建 launcher**

用单引号 PowerShell here-string 发送脚本，确保 Bash `$变量`、`$!`、`$(...)` 不被 PowerShell 展开。launcher 必须保存在 `<RUN_ROOT>/launcher.sh`，其内容采用：

```bash
#!/usr/bin/env bash
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
source scripts/server-env.sh

RUN_ID='<RUN_ID>'
RUN_ROOT='/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/<RUN_ID>'
SCRATCH_ROOT='/home/wenjie/hdd-store/scratch/sirui/calibration-benchmarks/<RUN_ID>'
PROGRESS_PATH="$RUN_ROOT/progress.json"
EXPECTED_REVISION='<EXPECTED_REVISION>'

test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain=v1)"
mkdir -p "$RUN_ROOT" "$SCRATCH_ROOT"

python scripts/run_guarded.py \
  --name "$RUN_ID" \
  --memory-max 100G \
  --manifest-out "$RUN_ROOT/guard_manifest.json" \
  --log "$RUN_ROOT/formal.log" \
  --lock-name heavy_task \
  --watchdog-timeout 600 \
  --watchdog-check-interval 30 \
  --watchdog-path "$PROGRESS_PATH" \
  --watchdog-cpu-progress \
  -- python scripts/run_open5m_real_data_calibration.py \
       --config 因子/algobench/configs/formal_real_data_calibration_open5m_2024_2026q2_v2.yaml \
       --date '<BENCHMARK_DATE>' \
       --output-root "$RUN_ROOT" \
       --scratch-root "$SCRATCH_ROOT" \
       --expected-revision "$EXPECTED_REVISION" \
       --mode single-day-benchmark
```

`watchdog-timeout=600` 表示 600 秒无路径或 CPU 进展才超时，不是把业务 wall time 放宽到 600 秒；60 秒仍由 result gate 判断。这个值属于未经人工单独批准的运行默认值，最终汇报必须列出。

**Step 2：nohup 启动**

```bash
nohup bash "$RUN_ROOT/launcher.sh" \
  > "$RUN_ROOT/launcher.log" 2>&1 < /dev/null &
printf '%s\n' "$!" > "$RUN_ROOT/launcher.pid"
```

**Step 3：立即回报**

启动后立即返回：PID、RUN_ROOT、output、scratch、launcher log、formal log、guard manifest、result JSON 和运行 revision。不要等完成才第一次汇报。

**Step 4：每 30–50 秒短检查**

每次检查：launcher PID、guard/业务子进程、CPU/RSS、`formal.log` 尾部、guard 状态、`progress.json` 的真实计数、output/scratch 最新文件。日志短暂无新增不等于失败；只有 watchdog、OOM、非零退出或长期完全无进展才判失败。

### Task 11：不达标时按 profile 循环优化

如果完整运行 `>60.000s`，不得请求全时段批准，也不要只调大并发碰运气。按每轮证据选择最大瓶颈：

1. **输入读取占主导：** 检查时间/市场过滤是否下推、列投影是否最小、独立表是否有限并行读取、是否发生重复下载/解码；验证通用原始日包的收据缓存。分别报告 cold-source 和正式输入策略下的 steady-state，gate 使用后续全时段也能一致获得的输入策略。
2. **规范化/回放占主导：** 消除 Python 行循环、字符串/时间重复转换、重复排序和每参数重复 replay；使用连续 NumPy/Arrow buffer 和紧凑索引。
3. **pair/episode 占主导：** eligibility 前置、在线 reducer、滑动窗口/双指针、只保留必要最佳候选；不得物化全候选边。
4. **进程通信占主导：** worker 内排序/RLE，父进程只接收 compact run；控制 batch 和 queue，避免 pickling 大对象。
5. **写入/锁占主导：** 热文件写本机 `/tmp`，持久层使用单日 pack 和原子替换；避免远端细粒度锁和大量小文件。
6. **调度/过量订阅占主导：** 统一 NumPy/BLAS/Arrow/process 线程预算，基于服务器物理核做有限 configuration trials；最终冻结最优资源配置。
7. **首次导入/JIT占主导：** 使用与 revision、Python ABI、CPU 特征和源码哈希绑定的通用 runtime cache；业务命令仍负责校验并把实际首次成本计入 wall time，不做代表日专用预热。

每一轮都必须：

- 本地修改和测试；
- 只提交本轮最终保留的优化，删除失败实验残留；
- push `main` 并记录新 `EXPECTED_REVISION`；
- 服务器 clean-check、ff-only pull、精确 SHA 校验；
- 使用同一日期、universe、窗口和输入收据，在新的 RUN_ROOT/SCRATCH_ROOT 运行；
- 保存 `comparison.json`，列出 revision、资源、输入哈希、正确性、阶段时间、wall、峰值内存；
- 将比较称为观察性性能比较，不写成因果 A/B；
- 继续循环，直到首个完整正确运行 `<=60.000s`。

如果任何一轮失败，但早先有合同兼容且哈希可验证的原始日包或中间输入收据，优先复用；不得复用与变更代码相关的派生九组支持集。

### Task 12：首个达标运行的证据封存与强制停止

**Step 1：业务正确性检查**

逐项验证：

- result JSON schema、九组执行状态和覆盖率；
- guard 最终 exit code、OOM、watchdog、资源峰值；
- universe/日期/窗口/input/config/revision hashes；
- 日 pack manifest、文件数、行数、排序/RLE 约束和内容哈希；
- scalar oracle 与生产向量化路径在真实小切片上的逐值等价；
- scratch orphan 清单；
- launcher、guard、业务进程全部退出；
- 服务器 checkout clean，HEAD 仍等于业务 revision。

**Step 2：生成 review package 和机械 ETA**

生成 `<RUN_ROOT>/single_day_review_package.json` 和人可读摘要，明确写：

```json
{
  "single_day_gate_passed": true,
  "human_review_required": true,
  "full_period_authorized": false,
  "eta_safety_multiplier": 1.0
}
```

**Step 3：生成证据哈希**

按实际存在的文件构造列表，不无条件写死 evidence tar 名称：

```bash
EVIDENCE_FILES=(
  "$RUN_ROOT/launcher.sh"
  "$RUN_ROOT/guard_manifest.json"
  "$RUN_ROOT/result.json"
  "$RUN_ROOT/run_summary.json"
  "$RUN_ROOT/business_correctness.json"
  "$RUN_ROOT/scratch_inventory.json"
  "$RUN_ROOT/single_day_review_package.json"
  "$RUN_ROOT/daily_supports/manifest.json"
)

test -f "$RUN_ROOT/comparison.json" && EVIDENCE_FILES+=("$RUN_ROOT/comparison.json")
test -f "$RUN_ROOT/evidence.tar.gz" && EVIDENCE_FILES+=("$RUN_ROOT/evidence.tar.gz")

mkdir -p "$RUN_ROOT/evidence"
for f in "${EVIDENCE_FILES[@]}"; do test -f "$f"; done
sha256sum "${EVIDENCE_FILES[@]}" > "$RUN_ROOT/evidence/SHA256SUMS"
sha256sum --check "$RUN_ROOT/evidence/SHA256SUMS"
```

如果 `guard_manifest.json` 指向另一份真实 guard report，还要解析、检查其存在性和内容，并把真实 report 加入数组。SHA-256 只证明文件未改动，不能替代业务正确性验证。

**Step 4：最终状态检查**

- launcher 和重任务均已退出；
- 服务器 checkout clean 且仍为业务 revision；
- 本地任务修改均已 commit/push；
- 当前本地 HEAD、服务器 HEAD、业务 revision 分别记录；
- 本地原有无关修改保持不变；
- 不删除 output、scratch 比较结果、launcher、guard、result JSON、comparison JSON 或 `SHA256SUMS`；
- 不创建 `formal-results` 链接。

**Step 5：立即停止**

一旦 `single_day_gate_passed=true`，本轮实施到此结束。不得继续执行 Task 13，不得后台排队全时段任务。向用户提交人工审核报告，等待新的明确授权。

最终汇报必须分开列出：

1. 业务运行 revision；
2. 当前服务器 HEAD；
3. 当前本地 HEAD；
4. 正确性证据；
5. 实测性能；
6. 未执行或证据不足项；
7. 机械外推；
8. 未经人工批准的默认值；
9. 所有结果和证据路径。

### Task 13：仅在人工审核后明确批准时执行全时段定标

本任务当前不得执行本节。本节保留的是获批后的既定动作，不构成授权。

获批后必须使用通过单日 gate 的业务 revision、代码路径、输入策略和冻结资源配置，日期范围设为 `2024-01-02..2026-06-30`。正式任务仍使用 `run_guarded.py`、100G memory-max、`heavy_task` 锁、真实进度路径、RUN_ROOT 内 launcher 和 nohup；每日支持集允许按哈希安全 resume。

全时段完成后：

- 合并全部真实日 pack，按第 2 节合同计算九组正式参数；
- 检查有效交易日清单、全部日分片、缺失与回退、精确分位数和 bundle schema；
- 正式结果仍写在唯一 RUN_ROOT 中；
- `formal-results` 只建立易读符号链接，不直接写计算结果；
- 保存 launcher、guard、result、正式 bundle、comparison（如有）、business correctness 和 SHA256SUMS；
- 重新完成第 12 节的进程、checkout、revision、OOM、orphan 和证据检查。

## 7. 验收清单

### 代码和统计合同

- [ ] v2 只有九组参数，ID 和顺序固定。
- [ ] L2 raw nested max 不进入定标计算。
- [ ] 不计算 scorer CDF、依赖矩阵、`alpha/beta/tau` 或 63 scorer matrix。
- [ ] 九组 primitive 与主文档定义一致，并有朴素 oracle 测试。
- [ ] f85 使用双边最优档总深度。
- [ ] z12 bid/ask 独立且回退层级、20/50 股票日门限正确。
- [ ] RV 是每有效 1 秒区间尺度，z03/z09 消费方式有回归测试。
- [ ] p03 只使用定义内触发—动作关系。
- [ ] 三层等权和右连续精确分位数稳定、可复现。
- [ ] 空样本 fail closed，不写臆造默认值。

### 性能和运行合同

- [ ] 代表日由固定 P75 选择器产生并带哈希。
- [ ] 单日使用正式全市场、完整五分钟和真实数据。
- [ ] 单日业务命令与未来全时段管线同构。
- [ ] wall time 覆盖读取、回放、计算、写入和校验。
- [ ] 完整正确运行 `<=60.000s`。
- [ ] 每次不达标都基于阶段 profile 优化并重新提交/推送/部署。
- [ ] 通过轮次资源配置已冻结。
- [ ] ETA multiplier 为 `1.0`。

### Git、服务器和证据

- [ ] 本地初始 HEAD/branch/status 已保存，无关修改未受影响。
- [ ] 所有代码修改只在本地原仓库完成并 commit/push。
- [ ] 服务器只做 clean-check、pull 和运行。
- [ ] 业务 revision、服务器 HEAD、本地 HEAD 分别记录。
- [ ] 重任务使用 100G guard、`heavy_task` 锁、watchdog 和 RUN_ROOT launcher。
- [ ] 运行中每 30–50 秒检查真实进度和资源。
- [ ] result、guard、OOM、峰值、输出、orphan、正确性均已检查。
- [ ] 实际证据文件已写 SHA256SUMS 并回验。
- [ ] output、scratch 和证据未删除。
- [ ] 首个达标运行后已经停止，未启动全时段，未写 `formal-results`。

## 8. 实施完成时应交付的人工审核摘要模板

```text
单日闸门：PASS / FAIL
代表日：<DATE>
完整市场股票数：<COUNT>（universe hash: <HASH>）
业务 wall time：<SECONDS>s（阈值 60.000s）
业务运行 revision：<SHA>
当前服务器 HEAD：<SHA>
当前本地 HEAD：<SHA>

阶段实测：
- 输入读取：<SECONDS>s
- 规范化与一次回放：<SECONDS>s
- 九组观测与股票日归约：<SECONDS>s
- 日级合并：<SECONDS>s
- 写入与回验：<SECONDS>s
- 峰值 RSS：<VALUE>

正确性：<逐项结果和证据路径>
失败/证据不足：<无则写无>
机械外推：<交易日数 × 单日 wall + merge，multiplier=1.0>
未经人工批准的默认值：watchdog idle timeout 600s；<其余实际默认值>

RUN_ROOT：<PATH>
output：<PATH>
scratch：<PATH>
launcher/formal log：<PATHS>
guard manifest/report：<PATHS>
result JSON：<PATH>
comparison JSON：<PATH 或无>
SHA256SUMS：<PATH>

状态：已停止；全时段任务未创建、未启动，等待人工审核和新的明确批准。
```
