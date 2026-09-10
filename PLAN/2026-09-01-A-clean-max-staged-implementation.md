# A_clean_max Staged Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 先修复高价值、边界明确的底层 scorer，冻结一个最小安全 `clean_core_v1` 成员集，并将 `A1_clean_raw_nested_max` 建成可审计、可批准的主规格；`f16/f30/f31/f40/f42` 的大修放入不阻塞 A1-core 的 full-member 阶段，`A2` 定标 max 与 `A3` 依赖修正 noisy-OR 只作为条件 challenger。

**Architecture:** 将工作拆成五层：scorer 正确性与结构参数、正式 primary registry、物理分离的 shadow suite、无收益行为审计与带收益比较、最终生产发布。A1/A2/A3 必须消费完全相同的 clean scorer revision、有序成员、可观察性和分母；研究 runner 在一次事件重放中并行产生启用的 clean variants。A0 只是单独的 legacy 桥接，不强求与 clean runner 同路由。正式 panel 只能消费唯一获批的 primary，shadow 配置与 hash 永远不能进入正式 registry、因子列或 L3/L4/L5 输入。

**Tech Stack:** Python 3.10+（公司服务器共享环境为 Python 3.14）、NumPy、pandas、PyArrow/Parquet、PyYAML、pytest、现有 AlgoBench formal replay/pairing/aggregation/panel 代码、Git worktree、受保护服务器运行器。

---

## 0. 先看懂这份计划的结论

### 0.1 当前真正要做的主线

按顺序只做下面六件事：

1. 验证并绑定已经冻结的六核与 3.11 秒响应门，不重复定标。
2. 先修复 `f03-f07` 与 `f10/f12`，形成最小安全 `clean_core_v1`。
3. 冻结 core 成员表，移出 `f02`、`ctrl`、`f17/f18/f20/f21/f52`、旧/未完成 scorer 和被禁止的冗余成员。
4. 实现三态可观察性、winner/runner-up 遥测和 `A1_clean_raw_nested_max`。
5. 先跑小样本和单日全市场 canary，不跑全历史、不碰正式下游。
6. 再决定是否先补齐 `f16/f30/f31/f40/f42` 形成 `clean_full_v2`；无论选择 core 还是 full，正式采用后都只做一次对应 revision 的全历史重放和全部下游重算。

### 0.2 四个 A 的固定身份

| ID | 定义 | 当前角色 | 能否进入正式因子与下游 |
|---|---|---|---|
| A0 | `published_legacy_panel_reference_v1` | 非受控历史桥接 | 否 |
| A1 | `clean_raw_nested_max_v1`，成员集身份另行入 hash | 拟定 primary | 只有通过 coverage 与人工批准门后可以 |
| A2 | `clean_calibrated_nested_max_v1` | 条件 challenger | 否；没有完整 `h/q` bundle 时必须显示 blocked |
| A3 | `calibrated_dependency_adjusted_noisy_or_v1` | 条件 challenger | 否；现有 v3 继续是未获批 research canary |

A0 默认就是已发布旧面板，只能作股票日历史参照，不能参加订单级 reducer 消融。若另行在当前 scorer revision 上套用 legacy 成员重算，必须命名为 `A0r_legacy_nested_max_on_current_scorer_revision_v1`；它也不等于历史旧 A，不能混称。

### 0.3 当前明确不做

- 不把 v3 的 identity、预算 1、统一阈值 0.5 当作最终定标。
- 不为了比较 challenger 先重算全部 L3/L4/L5。
- 不从现有股票日面板反推订单级 A；现有产物没有订单×scorer 矩阵，数学上无法重建。
- 不把已经反复查看过的 2026Q2 称为 untouched holdout。
- 不让新增 eventmatch/targetrepair scorer 阻塞 A1；它们先独立验收，本轮不进入 clean A。
- 不在同一批收益数据上尝试多组 `h/q/alpha/beta/tau` 后挑最好的一组。
- 不硬编码新的候选数、诊断数或总列数；全部由 active registry 推导。

## 1. 四类不可跳过的核验/批准点（D1 分 core/full 两段）

### Gate D0：同意构念与范围

批准以下口径后才能开始生产实现：

- A1 测量“冻结清洁 scorer 集合中的最强算法单行为代理证据”，不是算法订单概率。
- `f54` 的正式方向输出遵循目标文档第 1.6/20.7 节，只发布 buy/sell；这需要显式升级当前 total-only loader，total 只作审计遥测。若要让 total 也成为正式候选，必须在本门单独改决策。
- `f55-f57/f134` 暂为带版本身份的研究诊断，不进入正式候选。
- 新 eventmatch/targetrepair 暂不进入 A。
- core/Phase-F 纳入只依据构念、correctness 和参数完备性，不依据 IC、收益或模型表现；
- 任一 scorer 定义或 clean 成员变化都产生新 A 身份；正式采用后必须重算全部下游。

### Gate D1a：验证既有冻结参数绑定

现有六个核尺度与 3.11 秒响应门已经有冻结配置、脚本和验收证据。本任务只验证 bundle/hash、参数语义与边界，不能重新估计，也不能因为做 A1 而产生第二套尺度。

### Gate D1b：只为 full-member v2 冻结仍缺失的结构参数

至少冻结以下尚未完整实例化的值及其选择规则：

- `f16`：`q0`、`c_queue`、`c_priceprio`；
- `f31`：高置信边质量阈值 `tau_hc`；
- `f40`：episode gap、`H40`、`K40`、`lambda40`、`theta40L`；
- 六个已冻结核尺度在这些 scorer 中的引用身份。

这些值只能由无 forward-return 的行为定标或明确的单位语义决定。代码可以先支持显式参数，但 full-member 配置在参数缺失时必须 fail closed。四个 `f16` 是独立互斥输出；旧 purpose 若依赖 `f16_queueimp_c`，必须在依赖清理阶段明确删除或另立决策，不能凭空发明一个新的合成默认值。

### Gate D2：同意 A1 coverage 门

先用不读收益的全市场 canary 观测严格 coverage，再由人冻结：

- 最低共识可观察率；
- 允许的分层 coverage 差异；
- 超过门限时是停止发布还是产生新缺失模式 bundle。

不得现在编造一个百分比，也不得在正式运行时动态放宽。

### Gate D3：同意最终生产版本

比较完成后只允许三种结论：

1. A1 继续作为正式版本；
2. A2 通过预注册纯行为测量门；若升级理由还使用 IC/分组收益，则必须再通过真正未触碰 holdout；
3. A3 在真正未触碰 holdout 上也有增量，另立正式版本。

没有 untouched holdout 时，A2/A3 都不能依据预测表现替换 A1；A3 只能保持 challenger。若 A2 仅按事先冻结、完全不读收益的测量门被选中，报告必须明确该决定不声称预测增量，并另做后续预测验证。

## 2. Task 0：保护现有修改并建立隔离工作区

**目的：** 当前 main worktree 已有与本任务重叠的未提交修改，先防止覆盖用户工作。

**截至 2026-09-01 的相关状态：**

- 已修改：`CONTEXT.md`、`scripts/build_open5m_count_proxy_bank_result.py`、`scripts/evaluate_open5m_count_proxy_bank.py`、`formal_engine.py`、`formal_preregister_loader.py`、`formal_proxy_bank.py`、`formal_study.py`；
- 未跟踪：`formal_consensus.py`、Scheme-B 测试、dominance audit 及 `reports/2026-09/`。

**Step 1：只读盘点，不丢弃任何内容。**

在仓库根执行：

```powershell
git status --short
git diff --check
git diff --stat
git ls-files --others --exclude-standard
```

Expected：逐项确认哪些变化是要保留的 Scheme-B research canary，哪些是无关用户工作。不得使用 `git reset --hard`、`git checkout --` 或递归清理。

**Step 2：由所有者把需要保留的前置工作提交到一个可引用 revision。**

本计划不代替所有者决定当前 dirty diff 的归属。只有在权威本地仓库达到“所有相关变更均已提交、无意外未跟踪文件”的状态后，才能继续。

**Step 3：从获批 revision 建立独立 worktree。**

```powershell
git worktree add ..\sirui-quant-research-a-clean-max -b codex/a-clean-max-staged HEAD
```

Expected：新 worktree 位于仓库同级目录，分支为 `codex/a-clean-max-staged`；原工作区保持不变。

**Step 4：记录基线测试环境。**

本机可用解释器为 `D:\miniconda\python.exe`（Python 3.12.1、pytest 8.4.2）。从 `因子/algobench` 执行：

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_formal_consensus_scheme_b.py tests/test_formal_proxy_bank.py -q
```

已观察基线：`11 passed`。实现分支必须先复现该结果；这只是结构 canary/legacy reducer 的软件基线，不证明新 A 科学有效。

## 3. Task 1：记录 A1 主规格决策

**Files:**

- Create: `decisions/2026-09-01-a-clean-max-primary.md`
- Modify: `CONTEXT.md`
- Reference only: `reports/2026-09/2026-09-01-A-clean-max-methodology-review.md`
- Reference only: `decisions/2026-08-27-fast-cancel-scales.md`

**Step 1：写决策记录。**

决策文件至少冻结：

- A1 的构念、公式、方向和全订单分母；
- clean 成员纳入/禁入规则；
- strict complete observability；
- 三态合同：`applicable+observed`、`not_applicable=observed_zero`、`unobservable_or_censored=missing`，只有第三态令 $M_i=0$；
- 不可观察订单留在分母、分子贡献 0；
- canonical member order 作为 tie-break；
- 全零订单无 winner；
- A0/A0r/A2/A3 与 `f55-f57/f134` research-only；
- eventmatch/targetrepair 本轮不进入 A；
- coverage 门由无收益 canary 后人工冻结；
- A 一旦正式变化，完整重算 L2/L3/L4/L5。

核心公式写为：

$$
M_i=\prod_{j\in\mathcal K_{clean}}M_{ij},
\qquad
A^{A1}_i=M_i\max_{j\in\mathcal K_{clean}}s^{final}_{ij}.
$$

方向股票日输出为：

$$
F^{side}_{A1}
=\frac{1}{N_{all}}
\sum_{i:side_i=side}A^{A1}_i.
$$

**Step 2：在 `CONTEXT.md` 增加稳定术语。**

新增“最强清洁算法行为代理证据”，明确它是 clean scorer 最大值，不是算法身份概率或多机制共识概率。

**Step 3：检查与已有 ADR 的一致性。**

确认 `f04_fastcancel_3s_c` 作为独立候选保留，但不进入 A；A 只使用 `f04_fastcancel_1s_c:score_v2`。

**Step 4：提交。**

```powershell
git add decisions/2026-09-01-a-clean-max-primary.md CONTEXT.md
git commit -m "docs: freeze clean max consensus contract"
```

## 4. Task 2a（core 必做）：验证实际运行路径消费既有冻结尺度

**Files:**

- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_parameter_semantics.py`
- Modify: `因子/algobench/src/algobench/formal_candidate_gates.py`
- Create: `因子/algobench/configs/formal_parameter_semantics_intraday_open5m_clean_max_v1.yaml`
- Reference and verify: `因子/algobench/configs/formal_kernel_calibration_open5m_2024_2026q2_v1.yaml`
- Reference and verify: `scripts/calibrate_kernel_scales.py`
- Create: `因子/algobench/tests/test_clean_core_parameter_binding.py`
- Modify: `因子/algobench/tests/test_formal_parameter_semantics.py`
- Modify: `因子/algobench/tests/test_formal_engine.py`
- Modify: `因子/algobench/tests/test_formal_candidate_gates.py`

**Step 1：先锁定“不重估六核”的运行时回归测试。**

断言新 clean config 引用现有冻结 kernel bundle/hash；本任务不得调用 `calibrate_kernel_scales.py` 生成新尺度。测试不只看 YAML，要证明实际 scorer/pairing runtime 消费了绑定值：

```python
def test_clean_runtime_resolves_six_frozen_values_and_bundle_sha(): ...
def test_lifecycle_known_answer_changes_with_bound_theta(): ...
def test_pair_score_known_answer_changes_with_bound_theta(): ...
def test_actual_pairing_path_includes_3_11_seconds_and_excludes_larger_gap(): ...
def test_kernel_bundle_hash_enters_manifest_and_cache_identity(): ...
```

Run：

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_clean_core_parameter_binding.py tests/test_formal_candidate_gates.py tests/test_formal_parameter_semantics.py tests/test_formal_engine.py -q
```

Expected：新增测试先因 clean runtime 未完整绑定实际值/hash 或实际 pairing 仍使用旧边界而失败。

**Step 2：实现最小绑定。**

新 clean semantics config 只引用既有 bundle，不复制或重估数值。runtime 解析六个冻结值和 3.11 秒门，并把 bundle hash 写入 manifest/cache identity。旧研究配置保持原义。

**Step 3：回归并提交。**

```powershell
git add 因子/algobench/src/algobench/formal_engine.py 因子/algobench/src/algobench/formal_parameter_semantics.py 因子/algobench/src/algobench/formal_candidate_gates.py 因子/algobench/configs/formal_parameter_semantics_intraday_open5m_clean_max_v1.yaml 因子/algobench/tests/test_clean_core_parameter_binding.py 因子/algobench/tests/test_formal_parameter_semantics.py 因子/algobench/tests/test_formal_engine.py 因子/algobench/tests/test_formal_candidate_gates.py
git commit -m "fix: bind clean scorers to frozen kernel parameters"
```

## 5. Task 3：修复 `f03-f07` 的事件归因

**Files:**

- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/tests/test_formal_scorers.py`

**Step 1：新增事件级 golden fixtures。**

测试必须证明：

- 两次撤单分别使用各自的 `ts/seq/qty/remaining_before/remaining_after`；
- 移动第二次撤单只改变第二项贡献；
- `f05` 在第一次撤单后插入成交，不得回写第一次贡献；
- `f06` 对 marketable 旧单给 0，U 单使用有效价格，缺 prestate 标记不可观察；
- `f07` 忽略最后成交前的撤单，只累计最后成交后的撤单增量，并使用成交后即时余量作分母。

一个最小断言形态：

```python
expected = sum(event.delta_cancel * event.kernel * event.gate for event in eligible_events)
assert score_v2 == pytest.approx(expected / normalizer)
```

**Step 2：运行测试并确认先失败。**

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_formal_scorers.py -q
```

**Step 3：实现 `score_v2`，保留有研究意义的 `score_v1` 历史记录。**

不得覆盖旧 specification；active registry 后续显式选择 `score_v2`。

**Step 4：输出审计遥测。**

逐订单审计至少含 cancel event 的增量、kernel、gate、贡献、总分和不可观察原因。

**Step 5：提交。**

```powershell
git add 因子/algobench/src/algobench/formal_scorers.py 因子/algobench/tests/test_formal_scorers.py
git commit -m "fix: attribute lifecycle cancellation scores by event"
```

## 6. Task 4：拆开 `f10` 与 `f12` 的数量参照

**Files:**

- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/src/algobench/formal_pair_reducers.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/tests/test_formal_layer2_scorers.py`
- Modify: `因子/algobench/tests/test_formal_pair_reducers.py`
- Modify: `因子/algobench/tests/test_formal_engine.py`

**Step 1：把 logic→quantity component 做成唯一映射。**

- `f10_*:score_v2` 的评分数量参照为本次实际撤量 `cancelled`；
- `f12_residrep_c:score_v2` 的评分数量参照为撤前剩余任务量 `residual`；
- 10% candidate gate 继续使用既有 `best_of_cancelled_or_residual`，不能被 scorer 数量分量偷偷改写。

**Step 2：写反例测试。**

```python
assert f10_qtysim(cancel_qty, replacement_qty=cancel_qty) == 1.0
assert f12_qtysim(residual_qty, replacement_qty=cancel_qty) < 1.0
```

再写数量关系相反的 fixture，并断言 stream 与 dataframe 路径逐值一致。

**Step 3：运行、实现、回归。**

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_formal_layer2_scorers.py tests/test_formal_pair_reducers.py tests/test_formal_engine.py -q
```

Expected：candidate edge 不变，score component 按 factor 语义变化。

**Step 4：提交。**

```powershell
git add 因子/algobench/src/algobench/formal_scorers.py 因子/algobench/src/algobench/formal_pair_reducers.py 因子/algobench/src/algobench/formal_engine.py 因子/algobench/tests/test_formal_layer2_scorers.py 因子/algobench/tests/test_formal_pair_reducers.py 因子/algobench/tests/test_formal_engine.py
git commit -m "fix: separate repost quantity references"
```

## 7. Task 2b（Phase F）：冻结 full-member 专属结构参数

> **条件：** 只有 Task 12 明确选择 `clean_full_v2` 后才执行。core 路径直接跳过本任务。

**Files:**

- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_parameter_semantics.py`
- Create: `scripts/calibrate_open5m_pending_scorer_structure.py`
- Create: `因子/algobench/tests/test_clean_scorer_structural_parameters.py`

**Step 1：让参数校验按 active scorer 生效。**

`q0/c_queue/c_priceprio/tau_hc/f40` 参数只能在相应 Phase-F scorer 被 active registry 选择时成为必填；不得把它们加成所有旧路径和 core 路径的全局必填字段。

**Step 2：先写失败测试。**

```python
def test_core_registry_does_not_require_full_member_parameters(): ...
def test_full_registry_rejects_missing_structural_parameter(): ...
def test_unapproved_structural_bundle_cannot_enter_formal_run(): ...
def test_structural_parameter_change_changes_full_manifest_and_cache_identity(): ...
def test_calibration_input_schema_rejects_forward_returns(): ...
```

**Step 3：实现无收益定标脚本。**

脚本只接收事件/scorer 行为统计和数据完整性，不允许 label、未来价格、IC、分组收益或模型结果字段。输出参数单位、候选集合、预注册选择准则、日期、股票范围、coverage/stability、`return_labels_read:false` 和 bundle SHA-256。

**Step 4：完成 Gate D1b。**

没有人类批准的 bundle 时，Phase-F scorer 可以完成显式参数单元测试，但 `clean_full_v2` 必须保持 disabled。

**Step 5：测试并提交。**

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_clean_scorer_structural_parameters.py tests/test_formal_parameter_semantics.py tests/test_formal_engine.py -q
git add 因子/algobench/src/algobench/formal_engine.py 因子/algobench/src/algobench/formal_parameter_semantics.py scripts/calibrate_open5m_pending_scorer_structure.py 因子/algobench/tests/test_clean_scorer_structural_parameters.py 因子/algobench/tests/test_formal_parameter_semantics.py 因子/algobench/tests/test_formal_engine.py
git commit -m "feat: freeze full member structural parameters"
```

## 8. Task 5（Phase F，不阻塞 A1-core）：把 `f16` 拆成四个互斥优先级机制

> **默认路由：** 第一次执行本计划时，从 Task 4 直接跳到 Task 9。只有完成 Task 12 的 core canary、明确选择 `clean_full_v2` 后，才返回执行 Task 5-8；这四项不得阻塞 core A1。

**Files:**

- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/src/algobench/formal_pair_reducers.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/tests/test_formal_layer2_scorers.py`
- Modify: `因子/algobench/tests/test_formal_pair_reducers.py`
- Modify: `因子/algobench/tests/test_formal_scoring_workspace.py`

**Step 1：先定义唯一分类函数。**

array 与 dataframe 两条执行路径必须调用同一个分类逻辑，输出：

- `f16_queueimp_same_c`；
- `f16_priceprio_c`；
- `f16_frontkeep_c`；
- `f16_priorityworse_c`；
- neutral。

旧 `f16_queueimp_c` 不进入新 active registry。

**Step 2：写五状态互斥测试。**

覆盖同价 ahead 改善、价格优先级改善、old/new 都在队首、优先级恶化和 neutral。前四种各自且仅一个 scorer 阳性；neutral 全 0；缺 queue/price 必须不可观察。

**Step 3：测试 stream/frame parity。**

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_formal_layer2_scorers.py tests/test_formal_pair_reducers.py tests/test_formal_scoring_workspace.py -q
```

**Step 4：清除旧 purpose 对 `f16_queueimp_c` 的悬空依赖。**

不得把四项简单求和或重新取 max 当成隐含默认值。若 purpose 研究确实需要一个复合量，另写长期决策并单独验收，不属于本 scorer 拆分任务。

**Step 5：提交。**

```powershell
git add 因子/algobench/src/algobench/formal_scorers.py 因子/algobench/src/algobench/formal_pair_reducers.py 因子/algobench/src/algobench/formal_engine.py 因子/algobench/tests/test_formal_layer2_scorers.py 因子/algobench/tests/test_formal_pair_reducers.py 因子/algobench/tests/test_formal_scoring_workspace.py
git commit -m "feat: split order priority mechanisms"
```

## 9. Task 6（Phase F，不阻塞 A1-core）：修复 `f30/f31` 的简单有向路径合同

**Files:**

- Modify: `因子/algobench/src/algobench/formal_chains.py`
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/tests/test_formal_chains.py`
- Modify: `因子/algobench/tests/test_formal_chain_scorers.py`

**Step 1：为 f30/f31 增加局部 simple-directed-path validator。**

不要擅自改变所有 `chain_v1` 消费者。validator 至少拒绝 branch、merge、cycle、断链、时序倒置和仅一条边的对象，并输出拒绝原因。

**Step 2：写 closed-form 测试。**

- `f30`：边质量几何均值 × 路径长度饱和项；
- `f31`：最弱边门槛化质量 × 同一路径长度项；
- 输入行 shuffle 后结果不变。

`f31` 的阈值必须来自 Gate D1b bundle。

**Step 3：运行并实现。**

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_formal_chains.py tests/test_formal_chain_scorers.py -q
```

**Step 4：提交。**

```powershell
git add 因子/algobench/src/algobench/formal_chains.py 因子/algobench/src/algobench/formal_scorers.py 因子/algobench/tests/test_formal_chains.py 因子/algobench/tests/test_formal_chain_scorers.py
git commit -m "fix: score only valid directed order paths"
```

## 10. Task 7（Phase F，不阻塞 A1-core）：把 `f40` 作为独立工程里程碑

**Files:**

- Create: `因子/algobench/src/algobench/formal_replenishment.py`
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Create: `因子/algobench/tests/test_formal_replenishment.py`
- Modify: `因子/algobench/tests/test_formal_chain_scorers.py`

**Step 1：建立深模块。**

`formal_replenishment.py` 负责：

1. 成交消耗 episode 聚合；
2. 受限候选边生成；
3. 全局一对一分配；
4. 补量路径评分；
5. conflict/tie/unmatched 遥测。

`formal_scorers.py` 只负责路由和注册，避免继续扩大单文件复杂度。

**Step 2：先写会击败 greedy 的反例。**

测试至少证明：

- 插入无关同侧订单不破坏匹配；
- qty similarity 使用 episode consumed quantity，而不是旧 submit quantity；
- 两个 episode 争一个新单时只能匹配一次；
- 全局匹配在构造反例上优于 greedy；
- shuffle/batch invariant 与确定性 tie-break。

**Step 3：运行并实现。**

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_formal_replenishment.py tests/test_formal_chain_scorers.py -q
```

**Step 4：产出可审计中间表。**

保存 episode、candidate edge、chosen/unmatched 和 path golden；正式股票日 panel 不需要永久保存所有中间边，但 canary evidence 必须保存。

**Step 5：提交。**

```powershell
git add 因子/algobench/src/algobench/formal_replenishment.py 因子/algobench/src/algobench/formal_scorers.py 因子/algobench/src/algobench/formal_engine.py 因子/algobench/tests/test_formal_replenishment.py 因子/algobench/tests/test_formal_chain_scorers.py
git commit -m "feat: score globally matched replenishment episodes"
```

## 11. Task 8（Phase F，不阻塞 A1-core）：修复 `f42` 的存活被动订单响应

**Files:**

- Modify: `因子/algobench/src/algobench/formal_impacts.py`
- Modify: `因子/algobench/src/algobench/formal_response_engine.py`
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/src/algobench/formal_pair_reducers.py`
- Modify: `因子/algobench/tests/test_formal_impacts.py`
- Modify: `因子/algobench/tests/test_formal_response_scorers.py`
- Modify: `因子/algobench/tests/test_formal_response_engine.py`
- Modify: `因子/algobench/tests/test_formal_pair_reducers.py`

**Step 1：冻结 shock eligibility。**

只接收单边 BBO 变化；不能破坏 `f45` 的既有 spread response 合同。

**Step 2：冻结旧单资格与因果顺序。**

必须满足：旧单在 shock 时存活且被动，`submit < shock < action`，并在 3.11 秒门内完成可信全局一对一撤单—重挂匹配。

**Step 3：写失败测试。**

覆盖：shock 在 submit 前、terminal 后、旧单 marketable、own-only、opp-only、bid/ask 同时变化、两个旧单争一个 replacement、3.11 秒边界，以及 `f45` 回归不变。

**Step 4：运行并实现。**

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_formal_impacts.py tests/test_formal_response_scorers.py tests/test_formal_response_engine.py tests/test_formal_pair_reducers.py -q
```

**Step 5：提交。**

```powershell
git add 因子/algobench/src/algobench/formal_impacts.py 因子/algobench/src/algobench/formal_response_engine.py 因子/algobench/src/algobench/formal_scorers.py 因子/algobench/src/algobench/formal_pair_reducers.py 因子/algobench/tests/test_formal_impacts.py 因子/algobench/tests/test_formal_response_scorers.py 因子/algobench/tests/test_formal_response_engine.py 因子/algobench/tests/test_formal_pair_reducers.py
git commit -m "fix: match passive best quote responses globally"
```

## 12. Task 9：冻结 clean active registry，并清理依赖闭包

**Files:**

- Append records: `PLAN/factor_preregister.yaml`
- Create: `PLAN/factor_preregister_intraday_open5m_count_proxy_v4.yaml`
- Modify: `因子/algobench/src/algobench/formal_preregister_loader.py`
- Modify: `因子/algobench/src/algobench/formal_proxy_bank.py`
- Modify: `因子/algobench/src/algobench/algorithm_purpose_factors.py`
- Modify: `因子/algobench/src/algobench/ml/contracts.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/tests/test_open5m_proxy_registry.py`
- Modify: `因子/algobench/tests/test_algorithm_purpose_factors.py`
- Modify: `因子/algobench/tests/test_intraday_ml_contract.py`
- Modify: `因子/algobench/tests/test_validate_preregister.py`

**Step 1：保留历史，不覆写 v2/v3。**

`factor_preregister.yaml` 是 append-only 历史登记；先追加 core 所需 `score_v2` 记录，四个新 `f16` 等 Phase F 实际通过后再追加。v2/v3 保持原义和原 hash。新 active v4 选择明确版本的成员。

**Step 2：先冻结最小安全 `clean_core_v1`。**

core 只含无需等待 Phase F 大重构、且已经通过 correctness/参数身份验收的 scorer：

| 族 | `clean_core_v1` |
|---|---|
| L | `f03_curg_hybrid_c:score_v2`、`f04_fastcancel_1s_c:score_v2`、`f05_fleet_c:score_v2`、`f06_touchfleet_c:score_v2`、`f07_pfexit_c:score_v2` |
| P | `f10_repost_cf_c:score_v2`、`f10_repost_rf_c:score_v2`、`f10_repost_both_c:score_v2`、`f11_urgentrep_c`、`f12_residrep_c:score_v2`、`f13_refresh_c`、`f14_pricesave_c`、`f15_aggrep_c`、`f19_c2mkt_c`、`f51_revcycle_c` |
| C | `f26_aggburst_c`、`f27_childseq_c`、`f28_liqswitch_c`、`f29_softrun_c`、`f32_reprice_c`、`f33_bbofollow_c`、`f34_queueopt_c`、`f35_costsave_c`、`f36_escalate_c`、`f37_complete_c`、`f38_adaptive_c`、`f41_reactive_c` |
| R | `f43_qdformal_c`、`f44_deplete_c`、`f45_spread_nar_c`、`f45_spread_wid_c`、`f46_imbflip_c`、`f47_voljump_c` |

`clean_full_v2` 只有在 Phase F 全部通过后才允许在 core 上增加四个 `f16`、`f30/f31:score_v2`、`f40:score_v2` 和两个 `f42:score_v2`。core 与 full 是两个明确成员版本；即使继续复用 `f54` 逻辑号，也必须产生新 registry/spec/execution hash、独立 panel root 和完整重算，不能在旧产物上静默增长。

每个 active member 还必须在 registry 中声明 applicability/observability policy：什么情形是可观察但未触发的 0，什么情形是真正 right-censored/missing。没有该声明和对应 fixture 的 scorer 不得进入 core。

所有成员集都强制禁入：

- `f02`；
- 所有 `ctrl`；
- `f17/f18/f20/f21/f52`；
- `f04_fastcancel_3s_c`；
- `f43_qdilute`；
- 旧 `f16_queueimp_c`；
- 尚未独立验收的 eventmatch/targetrepair；
- 别名、复制输出和跨族重复成员。

同时生成 scorer→purpose/model/notebook 依赖报告。当前仍直接读取 `c03_volpart_c` 或旧 `f16_queueimp_c` 的 purpose 不能静默换输入：没有单独获批的新公式时，先从 v4 active purpose inventory 排除；Phase F 也不能把四个 f16 私自合成一个旧别名。

**Step 3：先冻结 v4 的精确正式 consensus schema。**

v4 的正式 consensus 只允许：

```yaml
consensus_primary:
  id: cons_clean_max
  factor_id: f54_algo_union_strength
  definition: clean_raw_nested_max_v1
  member_set_id: clean_core_v1
  projections: [buy, sell]
  approval: {status: research_candidate, unapproved_default: true}
```

正式 manifest 的 consensus 部分必须精确等于：

```text
f54_algo_union_strength__side_buy__den_all_orders__win_0930_0935
f54_algo_union_strength__side_sell__den_all_orders__win_0930_0935
```

`f54` total 以及 `f55/f56/f57/f134` 放在独立 research telemetry schema；它们不得出现在 `CountProxyRegistry.factor_ids`、`formal_factor_ids`、`diagnostic_factor_ids` 或正式 manifest。这样才真正落实“正式 buy/sell，total 只审计”。

**Step 4：让 inventory 从 active registry 推导。**

移除 loader/engine 中对 50、55、490、495 等旧数量的业务依赖。测试只断言：

- manifest 与 active registry 推导结果完全相等，且 consensus exact-manifest 测试通过；
- ID 不复用；
- 无 dangling purpose/model/notebook dependency；
- shadow 因子不进入正式 inventory。

**Step 5：写失败测试并运行。**

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_open5m_proxy_registry.py tests/test_formal_proxy_bank.py tests/test_algorithm_purpose_factors.py tests/test_intraday_ml_contract.py tests/test_validate_preregister.py tests/test_build_open5m_count_proxy_notebooks.py tests/test_build_formal_notebooks.py -q
```

**Step 6：验证 preregistration。**

先执行 `python scripts/validate_preregister.py -h` 核实 CLI，再运行其 JSON 验证模式。Expected：无重复 ID、无未知 scorer、无被禁成员、无硬编码数量漂移。

**Step 7：提交。**

```powershell
git add PLAN/factor_preregister.yaml PLAN/factor_preregister_intraday_open5m_count_proxy_v4.yaml 因子/algobench/src/algobench/formal_preregister_loader.py 因子/algobench/src/algobench/formal_proxy_bank.py 因子/algobench/src/algobench/algorithm_purpose_factors.py 因子/algobench/src/algobench/ml/contracts.py 因子/algobench/src/algobench/formal_engine.py 因子/algobench/tests/test_open5m_proxy_registry.py 因子/algobench/tests/test_formal_proxy_bank.py 因子/algobench/tests/test_algorithm_purpose_factors.py 因子/algobench/tests/test_intraday_ml_contract.py 因子/algobench/tests/test_validate_preregister.py 因子/algobench/tests/test_build_open5m_count_proxy_notebooks.py 因子/algobench/tests/test_build_formal_notebooks.py
git commit -m "feat: register the clean scorer inventory"
```

## 13. Task 10：实现 A1，并把 A2/A3 物理隔离为 shadow suite

**Files:**

- Modify: `PLAN/factor_preregister_intraday_open5m_count_proxy_v4.yaml`
- Create: `PLAN/open5m_consensus_shadow_suite_v1.yaml`
- Modify: `因子/algobench/src/algobench/formal_consensus.py`
- Modify: `因子/algobench/src/algobench/formal_preregister_loader.py`
- Modify: `因子/algobench/src/algobench/formal_proxy_bank.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Create: `因子/algobench/tests/test_formal_consensus_suite.py`
- Modify: `因子/algobench/tests/test_formal_consensus_scheme_b.py`
- Modify: `因子/algobench/tests/test_formal_proxy_bank.py`
- Modify: `因子/algobench/tests/test_formal_proxy_panel.py`

**Step 1：正式 primary 与 shadow 使用两个物理合同。**

`factor_preregister_intraday_open5m_count_proxy_v4.yaml` 只含正式 active inventory 和 A1 primary；`open5m_consensus_shadow_suite_v1.yaml` 才声明 challenger：

```yaml
shadow_consensus_suite:
  schema_version: open5m-consensus-suite-v1
  formal_primary_ref:
    registry: PLAN/factor_preregister_intraday_open5m_count_proxy_v4.yaml
    variant_id: A1
    member_set_id: clean_core_v1
    member_set_hash: ...
  variants:
    A0r:
      definition: legacy_nested_max_on_current_scorer_revision_v1
      role: shadow
      candidate_eligible: false
      member_set_id: legacy_v2
      enabled: false
      blocked_reason: legacy_research_extra_scorers_not_materialized
    A2:
      definition: clean_calibrated_nested_max_v1
      role: shadow
      member_set_id: clean_core_v1
      must_match_primary_member_set_hash: true
      enabled: false
      blocked_reason: missing_h_q_bundle
    A3:
      definition: calibrated_dependency_adjusted_noisy_or_v1
      role: shadow
      member_set_id: clean_core_v1
      must_match_primary_member_set_hash: true
      enabled: false
      blocked_reason: clean_dependency_groups_and_calibration_not_frozen
      calibration_status: research_canary
      unapproved_default: true
```

canary 后只有经 Gate D2/D3 人工批准，正式 v4 中的 A1 才能改为 `candidate_eligible: true` 和正式输出。代码或实现者不得自我批准。A0r 若没有独立 `research_extra_scorers` 通道就保持 blocked；v3 的旧成员身份继续留在历史 canary。A2/A3 必须与 A1 使用相同 scorer revision、member-set hash、三态可观察性和全订单分母，只允许 transform/reducer 不同，否则 comparator 必须拒绝比较。

**Step 2：实现三类对象。**

- `FrozenConsensusVariant`：定义、成员、coverage、批准状态、参数引用和 hash；
- `FrozenMonotoneTransform`：供未来 A2 使用，检查 knots 单调、端点和值域；
- `FrozenShadowConsensusSuite`：读取独立 shadow 文件，验证其 primary reference 和 clean-input identity。
- `ScorerObservationState`：`observed_positive`、`observed_zero`、`not_applicable`、`unobservable`，并为最后一类附带冻结 missing reason。

保留 `FrozenConsensusCalibration` 读取历史 v3。`load_count_proxy_registry()` 只读取正式 v4；新增 `load_shadow_consensus_suite()` 单独读取 shadow 文件。research mode 可以引用尚未获批的拟定 primary；formal publication mode 必须要求恰好一个已获批 primary，否则 fail closed。

**Step 3：实现 A1 strict coverage。**

- family 内取 max，跨 family 再取 max；数值等价于全 clean 成员 max；
- 任何 clean 成员不可观察时 `M_i=False`，A1 分子贡献 0，订单仍留在全订单分母；
- “完整观察但未触发”必须是 observed zero，不能误标为 missing；
- “机制对本订单不适用”同样是 not-applicable observed zero；只有真正缺数据、右删失或不可计算才是 missing；
- 分开记录 `observed_zero_count` 与 `unobservable_count`；
- 不可观察原因优先级固定为 invalid lifecycle → right-censored → nonfinite score → observed。

股票日正式列按全订单分母直接计算：

```python
buy = A1[base_mask & buy_mask].sum() / all_order_count
sell = A1[base_mask & sell_mask].sum() / all_order_count
total_for_telemetry = A1[base_mask].sum() / all_order_count
```

只把 buy/sell 写入 `factor_values`；total 只写 research telemetry，不生成 net/absnet consensus 列。

**Step 4：实现确定性的 winner/runner-up。**

- canonical YAML member order 处理 tie；
- 只在完整可观察且 top1>0 时登记 winner；
- top2>0 才登记 runner-up；
- 全零不虚构 winner；
- family runner-up 是第二强族，不是第二强 scorer 所在族。

**Step 5：隔离正式与 shadow。**

`ConsensusSuiteResult(primary, shadows)` 中只有 primary 的 order-level evidence 可以传给 context/state/purpose。A0r/A2/A3 只进独立 telemetry，不能出现在 `factor_values`、formal factor IDs、diagnostic IDs、manifest 或 ML contract。A1 的 total 也只写 telemetry；正式 `f54` 只写 buy/sell。

**Step 6：分层 hash。**

- `primary_consensus_hash`：只来自正式 v4 内的 A1 定义、有序成员、coverage、分母、方向、tie policy、决策文档 hash；
- `shadow_suite_hash`：A0r/A2/A3；
- `consensus_execution_hash`：primary hash + registry hash + scorer registry hash + window spec hash + denominator hash。

因为两个合同物理分离，只改 A3 参数时 primary/正式 registry hash 和正式 engine cache key 必须不变；改 A1 成员时 primary/registry/execution hash 必须全部变化。shadow research cache 另用 shadow hash。

**Step 7：写并运行关键测试。**

```python
def test_formal_mode_requires_one_uniquely_approved_primary(): ...
def test_shadow_variant_cannot_be_candidate_eligible(): ...
def test_a1_clean_max_excludes_f02_controls_and_fastcancel_3s(): ...
def test_a1_strict_coverage_keeps_order_in_denominator_with_zero_contribution(): ...
def test_not_applicable_is_observed_zero_but_right_censored_is_missing(): ...
def test_every_core_scorer_has_not_applicable_and_right_censored_fixtures(): ...
def test_all_zero_order_has_no_winner(): ...
def test_shadow_change_does_not_change_primary_or_registry_hash(): ...
def test_shadow_variants_never_enter_factor_values_or_formal_ids(): ...
def test_formal_consensus_manifest_has_exactly_buy_and_sell_f54(): ...
def test_context_state_and_purpose_use_a1_not_a3(): ...
```

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_formal_consensus_suite.py tests/test_formal_consensus_scheme_b.py tests/test_formal_proxy_bank.py tests/test_formal_proxy_panel.py tests/test_formal_engine.py tests/test_formal_study.py -q
```

**Step 8：提交。**

```powershell
git add PLAN/factor_preregister_intraday_open5m_count_proxy_v4.yaml PLAN/open5m_consensus_shadow_suite_v1.yaml 因子/algobench/src/algobench/formal_consensus.py 因子/algobench/src/algobench/formal_preregister_loader.py 因子/algobench/src/algobench/formal_proxy_bank.py 因子/algobench/src/algobench/formal_engine.py 因子/algobench/src/algobench/formal_panel.py 因子/algobench/tests/test_formal_consensus_suite.py 因子/algobench/tests/test_formal_consensus_scheme_b.py 因子/algobench/tests/test_formal_proxy_bank.py 因子/algobench/tests/test_formal_proxy_panel.py 因子/algobench/tests/test_formal_engine.py 因子/algobench/tests/test_formal_study.py
git commit -m "feat: add isolated clean max consensus suite"
```

## 14. Task 11：新增一次 replay 同算 clean A1-A3 的研究物化路径

**Files:**

- Create: `因子/algobench/configs/formal_logic_intraday_open5m_count_proxy_clean_max_v1.yaml`
- Create: `因子/algobench/configs/open5m_count_proxy_factor_matrix_clean_max_v1.yaml`
- Create: `scripts/render_open5m_a_variant_launcher.py`
- Create: `scripts/run_open5m_a_variant_server_task.sh`
- Create: `scripts/compare_open5m_a_variants.py`
- Create: `因子/algobench/tests/test_compare_open5m_a_variants.py`
- Modify: `scripts/audit_open5m_consensus_dominance.py`
- Modify: `因子/algobench/tests/test_audit_open5m_consensus_dominance.py`

**Step 1：不要直接调用现有 v2 launcher。**

现有 renderer、study、matrix、server wrapper 均硬绑定 v2。仅替换 `--registry` 会被 `run_formal_panel.py` 的 study/CLI registry 一致性检查拒绝。新版本必须成套创建。

**Step 2：定义研究物化 schema。**

一次 scorer/event replay 同时产生：

- order ID、side、stock、date；
- clean scorer 值、`observation_state` enum、`applicable_mask`、`observable_mask` 与 `missing_reason`（只在预注册 calibration/canary 日期落盘）；
- A1/A2/A3 订单值与可观察性；
- winner/runner-up scorer/family、top1/top2/top3、margin；
- 股票日 A1-A3 total/buy/sell 研究聚合；
- 活动度、订单数、撤单率、成交率、流动性控制变量；
- spec/registry/code/calibration/execution hashes。

schema 必须拒绝 forward-return 或 label 字段进入 scorer/calibration 物化。各状态计数必须闭合到订单总数；A1 只把 `unobservable` 视为缺失，`not_applicable` 必须保留为可观察 0。

A0 默认只使用既有 legacy 股票日面板作“非受控历史桥接”，不能参与订单级 reducer 消融。若确有必要重算当前 scorer revision 上的 A0r，另加 `research_extra_scorers` 通道：它可共享一次 event replay，却必须与 active formal scorer matrix、manifest 和下游路由分离；没有该通道时 A0r 保持 blocked。

**Step 3：不要把 disabled A2 填成 0。**

没有 `h/q` bundle 时记录 `status=blocked_pending_calibration` 和缺失原因；0 是一个有效分数，不能冒充“尚未计算”。

**Step 4：扩展 dominance audit，但不把它当升级门。**

现有 audit 只做描述性 dominance。扩展为读取四规格 telemetry；正式增量比较由新 comparator 完成。

**Step 5：新 comparator 输出固定文件。**

- `daily_variant_rank.parquet`；
- `tail_overlap.csv`；
- `rank_transition.csv`；
- `winner_dominance.csv`；
- `exposure_controlled_ic.csv`；
- `group_returns.csv`；
- `A_VARIANT_COMPARISON.json` 与 SHA-256。

复用 `algobench/ml/portfolio.py` 的 tie-safe 分组收益；不要直接调用硬编码 490 因子的 `rank_open5m_factor_contribution.py`。

**Step 6：测试。**

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_compare_open5m_a_variants.py tests/test_audit_open5m_consensus_dominance.py tests/test_open5m_count_proxy_server_task.py -q
```

**Step 7：提交。**

```powershell
git add 因子/algobench/configs/formal_logic_intraday_open5m_count_proxy_clean_max_v1.yaml 因子/algobench/configs/open5m_count_proxy_factor_matrix_clean_max_v1.yaml scripts/render_open5m_a_variant_launcher.py scripts/run_open5m_a_variant_server_task.sh scripts/compare_open5m_a_variants.py scripts/audit_open5m_consensus_dominance.py 因子/algobench/tests/test_compare_open5m_a_variants.py 因子/algobench/tests/test_audit_open5m_consensus_dominance.py 因子/algobench/tests/test_open5m_count_proxy_server_task.py
git commit -m "feat: materialize and compare consensus variants"
```

## 15. Task 12：先做 debug，再把 coverage discovery 与 confirmation 分开

**前置条件：** 本地代码已提交并推送；服务器运行检出 clean、能快进到精确业务 revision；不得在服务器直接改代码。

**Step 0：先密封 coverage confirmation 日期。**

在查看 2026-04-01 coverage 前，使用数据完整性和交易日历、不得使用收益或 coverage，分别从 2025H1、2025H2、2026-01-02 至 2026-03-20 三个区间按 `SHA256(primary_hash + eligible_date)` 排序选择一日。把实际三日、eligible set hash、选择算法和 primary hash 写入 `PLAN/open5m_clean_core_coverage_spec_v1.json` 并提交；此时不运行这些日期。

**Step 1：三股×一日 bounded debug。**

使用 2026-04-01，按冻结股票池排序取前三只，而不是人工挑表现好看的股票。新 runner 应支持 `--stock-limit 3` 和 `--no-build-labels`。

服务器解释器固定为：

```bash
/home/wenjie/hdd-store/.venvs/sirui/bin/python
```

运行必须经过 `run_guarded.py`，使用 100G memory ceiling、heavy-task lock、watchdog 和独立 output/scratch roots。

**Step 2：机械验收。**

全部满足才继续：

- guard exit 0、无 OOM、无 watchdog failure；
- 同一输入重复运行 hash 相同；
- A1 逐订单等于 clean 成员最大值；
- 改动 `f02/ctrl/f04_3s` 不影响 A1；
- strict coverage 与原因计数闭合；
- buy + sell = total 研究聚合；
- A2 blocked 不伪造 0；
- 若 A3 已有完整 clean bundle，则验证单族退化和复制组不重复加证据；否则必须显示 blocked；
- 未落 pair-candidate staging 残留；
- 产物不含 label 字段。

**Step 3：2026-04-01 全市场 coverage discovery。**

仍只跑研究物化和行为审计，不生成 forward labels，不重算 L3/L4/L5。一次 replay 同算所有启用 variant。

**Step 4：只用 discovery 冻结 Gate D2 数值。**

按全市场、板块、流动性层、side 和 scorer/family 报告 coverage。人类冻结最低 coverage 门和分层允许差异，并把数值、统计依据、discovery hash 与 coverage-spec hash 写回决策记录；此时仍不能批准正式发布。

**Step 5：开启三日 sealed coverage confirmation。**

用同一 primary hash 在三个预选日期跑全市场、无 label 的 coverage confirmation。全部总体/分层门同时通过才能继续。若失败，停止并修正构造；不得直接下调阈值让同一 confirmation 变成通过。任何修改都会产生新 primary hash，并要求重新预选未开启日期。

**Step 6：confirmation 后只批准 A1 的工程身份。**

批准表示 A1 定义完整、可复现、coverage 合格；不表示它已经有预测能力，也不批准 A2/A3。

**Step 7：在投入全历史前选择 core 或 full。**

推荐做法是：先把 `clean_core_v1` 保持为 canary primary；如果 Phase F 预计近期完成，就先不跑 core 全历史，等 `clean_full_v2` 一次到位后只跑一遍。如果当前研究必须立刻得到 core 正式面板，可以批准 core 并重算，但要明确接受未来加入 Phase F 成员时会产生新 A revision 和第二次下游重算成本。

## 16. Task 13（条件任务）：只在诊断需要时实现 A2

**默认：不阻塞 A1。** 只有 raw A1 出现明显的跨 scorer 尺度支配或族规模问题，才进入本任务。

**Files:**

- Create: `scripts/calibrate_open5m_consensus_max.py`
- Create: `因子/algobench/tests/test_calibrate_open5m_consensus_max.py`
- Modify: `因子/algobench/src/algobench/formal_consensus.py`
- Modify: `PLAN/factor_preregister_intraday_open5m_count_proxy_v4.yaml`

**Step 1：先冻结 A/B/C 行为日期规则。**

建议使用三个互不重叠历史块：

- A：2025-01-02 至 2025-06-30，用于 scorer null 与 `h_j`；
- B：2025-07-01 至 2025-12-31，用于 joint family null 与 `q_k`；
- C：2026-01-02 至 2026-03-20，用于无收益行为验收。

每块内用只依赖交易日历与数据完整性的确定性抽样规则选取有限日期，保存实际列表与 hash；不得按 IC/收益或观察到的 A 表现挑日期。

**Step 2：实现 A2。**

$$
z_{ij}=h_j(s_{ij}),\quad
G_{ik}=\max_{j\in\mathcal K_k}z_{ij},\quad
\widetilde G_{ik}=q_k(G_{ik}),\quad
A_i^{A2}=\max_k\widetilde G_{ik}.
$$

A2 不使用 `alpha/beta/tau`。`h/q` 是相对于预注册行为空模型的稀有度映射，不是算法身份概率。

A2 的 ordered member-set hash、scorer specification hash、三态 observability 和 denominator 必须与同期 A1 完全相同。成员从 core 升到 full 后，旧 A2 bundle 自动失效，必须重新定标。

四族空模型沿用已审方法合同：L 在条件层内交换后续生命轨迹，P 对合法撤单—重挂身份受限重指派，C 在合法有向时序图上做保度边重连，R 对市场事件流与动作流做截断且不循环回绕的安全错位。不得把简单循环时间平移作为四族统一空模型。

**Step 3：冻结完整 bundle。**

bundle 至少保存 dates、universe、null models、随机化复制数、随机种子、加一尾概率规则、最小可分辨尾率、knots、端点、并列/插值规则、coverage、代码 revision、输入 hashes、`return_labels_read=false` 和 SHA-256。

**Step 4：行为验收。**

检查单项/族级空尾率、日期/板块/流动性/side 稳定性、单调边界、复制 scorer 不变性、coverage 和无收益泄漏。

**Step 5：运行测试。**

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest tests/test_calibrate_open5m_consensus_max.py tests/test_formal_consensus_suite.py -q
```

若 A2 相对 A1 没有改善尺度支配、winner 集中或尾部稳定性，停止；不要进入 A3 正式定标。

## 17. Task 14（条件任务）：A3 只在 A2 后检验多机制增量

**默认：保持现有 v3 为 `research_canary`。**

进入条件：A2 已冻结并通过行为验收，而且第二/第三族在控制最强族和活动度暴露后显示稳定候选增量。

**Step 1：在 B 段联合空样本上冻结依赖。**

- dependency groups 只依据公式血缘、共享事件和确定性关系；
- `beta/alpha` 来自预注册联合空尾部增量规则；
- `q_k` 使用整族联合空分布；
- `tau_k` 只用于 `f55/f134` 诊断，不进入 A3 的 `f54` 公式。

A3 也必须引用与同期 A1/A2 完全相同的 ordered member-set/scorer/observability/denominator hashes；否则不允许进入同一比较表。

**Step 2：保持 shadow 隔离。**

A3 不进入 formal factor IDs，不喂 L3/L4/L5，不因改变参数而改变 primary hash。

**Step 3：在 C 段完成行为验收。**

重复 scorer 不变、单族退化、单调、coverage、族级空尾率和漂移全部通过后，才能进入带收益比较。

## 18. Task 15：预注册比较门，并诚实处理 holdout

**Files:**

- Create: `PLAN/open5m_a_variant_comparison_spec_v1.json`
- Modify: `scripts/compare_open5m_a_variants.py`
- Create: `因子/algobench/tests/test_open5m_a_variant_comparison_spec.py`

**Step 1：在读取比较收益前冻结 spec 与 hash。**

至少包含：

- A1-A3 精确定义和 bundle hashes，以及 A0 legacy bridge 的不可比边界；
- confirmation 日期；
- untouched holdout 日期；
- 日 Spearman/Kendall；
- top/bottom 5% 与 10% 重合；
- rank transition；
- 订单级/股票日差值和饱和率；
- winner/family concentration 与 margin；
- 订单数、撤单率、成交率、流动性等控制；
- tie-safe 分组收益、交易成本和换手；
- 跨年份、板块、流动性、side、市场状态的稳定性；
- 所有升级/停止规则。

同时保存不可删减的 attempt ledger：每个实际运行过的 A2/A3 bundle hash、参数身份和结果状态都必须登记，不能只保留赢家。

**Step 2：把 2026Q2 标为 observed confirmation，不能标为 OOS holdout。**

真正 holdout 必须是此前没有用于参数或架构选择、且在 spec hash 冻结后才开启的连续日期块。如果 2026-07-01 至 2026-08-31 已经被研究者查看，就继续后移；不能用文字把已看数据重新变成 holdout。

**Step 3：运行 confirmation，一次比较所有冻结 variant。**

challenger 阶段只比较 A 的股票日 buy/sell/total 研究列，不重算 L3/L4/L5。

**Step 4：最后一次性开启 untouched holdout。**

输出单独 `HOLDOUT_RESULT.json` 和 evidence hash。开启后不得回调参数；若回调，旧 holdout 自动降级为 confirmation，必须另找新 holdout。

**Step 5：使用组合升级门。**

`A1-A3` 日 Rank 相关长期高于 0.95 只能作为“不升级”的支持条件之一，还必须同时满足尾部重合高、控制后增量 IC/分组收益接近零、暴露结构未改善、跨状态无稳定差异。分组收益同时保留 10 组与 40 组、按日期等权汇总，并报告约 `±2` 标准误。

反过来，相关低于 0.95 也不自动支持升级。任何依据预测表现把 A1 换成 A2 或 A3 的决定都必须通过 untouched holdout；没有 holdout 时默认保留 A1。建议结论：

- A2 不改善 A1：保留 A1；
- A2 改善尺度稳定而 A3 无额外增量：选 A2；
- A3 在 confirmation 和 untouched holdout 都有同向、稳定、非活动度驱动的增量：才考虑 A3。

## 19. Task 16：批准唯一 primary，并建立生产发布门

**Files:**

- Modify: `decisions/2026-09-01-a-clean-max-primary.md`
- Modify: `PLAN/factor_preregister_intraday_open5m_count_proxy_v4.yaml`
- Modify: `因子/algobench/configs/formal_logic_intraday_open5m_count_proxy_clean_max_v1.yaml`
- Modify: `因子/algobench/configs/open5m_count_proxy_factor_matrix_clean_max_v1.yaml`
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Modify: `scripts/build_open5m_count_proxy_bank_result.py`
- Modify: `因子/algobench/tests/test_formal_proxy_panel.py`
- Modify: `因子/algobench/tests/test_formal_study.py`
- Create: `因子/algobench/tests/test_build_open5m_count_proxy_bank_result.py`

**Step 1：只批准一个 variant。**

默认批准 A1；只有 Gate D3 明确选择 A2/A3 时才改变。若选择 challenger，把其完全冻结的定义和 bundle reference 提升到正式 v4 primary 合同；正式 panel 仍不得读取 shadow 文件。批准 block 必须含 decision ref、approved status、approved time、coverage threshold、primary bundle hash 和 `unapproved_default=false`。

**Step 2：正式发布 fail closed。**

panel 必须拒绝：

- primary 未批准或不唯一；
- runtime hash 与 registry 不同；
- coverage 低于批准门；
- shadow ID 出现在 panel schema；
- 缺少 execution hash；
- label 字段进入 calibration；
- active registry 有未知、重复或禁入成员。

**Step 3：确认只有 primary 进入下游。**

构造 A1=0.8、A3>0.8 的 fixture，断言 L3、L4 与 purpose 全部使用 0.8。A0/A0r/A2/A3 只能出现在研究材料。

**Step 4：全套测试。**

```powershell
$env:PYTHONPATH='src'
& 'D:\miniconda\python.exe' -m pytest -q
```

Expected：全套通过；任何 skip 必须说明原因，不能用 skip 隐藏新合同失败。

**Step 5：提交。**

```powershell
git add decisions/2026-09-01-a-clean-max-primary.md PLAN/factor_preregister_intraday_open5m_count_proxy_v4.yaml 因子/algobench/configs/formal_logic_intraday_open5m_count_proxy_clean_max_v1.yaml 因子/algobench/configs/open5m_count_proxy_factor_matrix_clean_max_v1.yaml 因子/algobench/src/algobench/formal_panel.py scripts/build_open5m_count_proxy_bank_result.py 因子/algobench/tests/test_formal_proxy_panel.py 因子/algobench/tests/test_formal_study.py 因子/algobench/tests/test_build_open5m_count_proxy_bank_result.py
git commit -m "feat: approve the production consensus proxy"
```

## 20. Task 17：只做一次完整历史重算

**前置条件：** scorer、成员、primary、coverage、方向、hash、comparison decision 全部冻结；本地 revision 已推送；服务器运行检出 clean 且精确部署。

**Step 1：生成版本化受保护 launcher。**

不得复用硬绑定 v2 的旧 wrapper 冒充新结果。新 launcher 必须记录：

- business revision；
- scorer/registry/primary/execution hashes；
- frozen parameter bundle；
- interval contract；
- exact date range；
- output/scratch roots；
- guard/watchdog/resource contract。

启动重算前先盘点目标文档中已经获批但尚未回填的其他 L3/L4/L5 修改：能在同一 registry revision 合并的，应与本次一起计算；明确未获批的则继续隔离。这样既不把未决研究塞入生产，也避免刚完成 A 重算又因另一个已定修改重复跑全历史。

**Step 2：先再跑一次全市场 canary。**

验证正式列、manifest、coverage gate、方向恒等式、下游读取和 result builder。

**Step 3：运行全历史。**

当前冻结历史合同为 2025-01-02 至 2026-06-30，并排除 2026-03-23 至 2026-03-27 的既有 calibration 日期。若最终研究范围延伸，必须先生成新的 completeness 与 interval contract，不能临时改日期。

一次完整 replay 必须重算：

- 修正后的 L1/L2 scorer；
- 获批 primary `f54`；
- 所有使用订单级 A 的 L3 context 交互；
- 所有使用订单级 A 的 L4 state 交互；
- 所有直接或间接使用 A 的 L5 purpose；
- active registry 要求的 Notebook、manifest、ML contracts 和评价产物。

旧 panel 不能改列名后拼接，也不能只重算 `f54`。

**Step 4：业务正确性验收。**

- guard exit 0、无 OOM/watchdog failure；
- 所有预期 stock-date shards 完整；
- hash、revision、registry、parameter identities 一致；
- coverage 达标且缺失原因闭合；
- 无 pair candidate/staging 残留；
- factor block、panel、evaluation、result JSON 与 tar evidence 齐全；
- 正式结果入口只在全部通过后更新。

**Step 5：评价与报告。**

明确区分：构造正确性、行为审计、观察性预测结果和真正 holdout 结果。不得把文件 SHA 当作业务正确性证明。

## 21. Task 18：最终文档与迁移清理

**Files:**

- Modify: `CONTEXT.md`
- Create: `reports/2026-09/2026-09-01-A-clean-max-final-validation.md`
- Modify: relevant RUNBOOK/Notebook builders/ML contracts

**Step 1：写最终状态，不叙述失败尝试。**

报告只包含最终定义、理由、数据范围、参数与 hashes、测试、canary、coverage、比较门、正式运行结果和局限。

**Step 2：保留真正有审计价值的历史版本。**

保留 v2/v3 作为明确的历史定义；删除 active 路径里的 rejected/temporary aliases、硬编码数量、未使用 compatibility branches 和对 shadow 的正式依赖。

**Step 3：最终验证。**

```powershell
git diff --check
git status --short
```

Expected：只出现本分支计划内文件；无测试临时目录、无运行数据、无对用户其他工作的覆盖。

## 22. 最简执行清单

如果只想看操作顺序，就按下面勾选：

- [ ] 处理当前 dirty worktree，建立隔离分支。
- [ ] 完成 Gate D0：批准 A1 构念、方向和暂缓项。
- [ ] 完成 Gate D1a：验证并绑定既有六核和 3.11 秒门。
- [ ] TDD 修复 `f03-f07`。
- [ ] TDD 修复 `f10/f12`。
- [ ] 冻结 `clean_core_v1` active registry，清掉所有禁入依赖。
- [ ] 实现 A1 strict coverage、winner/runner-up、hash 和 shadow 隔离。
- [ ] 一次 replay 做三股 debug。
- [ ] 一次 replay 做 2026-04-01 全市场无收益 canary。
- [ ] 完成 Gate D2：冻结 coverage 门并批准 A1 工程身份。
- [ ] 决定是否进入 Phase F；若进入，完成 Gate D1b、拆分 `f16`、修复 `f30/f31`、独立完成 `f40/f42`，再冻结 `clean_full_v2`。
- [ ] 只有诊断需要时才做 A2；只有 A2 后仍有多族增量时才做 A3。
- [ ] 比较 spec 先 hash，再读收益；Q2 不冒充 holdout。
- [ ] 完成 Gate D3：只批准一个 primary。
- [ ] 最后只做一次完整历史重算和全部下游重算。
- [ ] 生成最终报告、manifest 和运行证据。

## 23. 完成定义

本计划只有在以下条件全部满足时才算完成：

1. 每个 active clean scorer 都有获批 final specification、显式参数和 golden tests；
2. A1 成员、coverage、分母、方向、tie、hash 和解释全部冻结；
3. A0/A0r/A2/A3 无法进入正式因子或下游；
4. canary 与完整历史运行都有业务正确性证据；
5. 所有读取 A 的 L2/L3/L4/L5 来自同一 registry revision；
6. 正式结果没有复用 legacy A 或 legacy 下游值；
7. A3 若未通过 untouched holdout，仍保持 research challenger；
8. 文档只声称“算法单行为代理证据”，不声称算法身份概率。
