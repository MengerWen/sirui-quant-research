# 2026Q2 因子构造逻辑一周定标与正式评价全自动 RUNBOOK

> 本文从 revision `3e93f45` 所在代码状态开始，取代旧 `PLAN/RUNBOOK_服务器执行顺序.md` 中第 7 节及其后的研究执行顺序。旧 RUNBOOK 只保留事故与历史审计价值，不再作为本轮入口。

**目标：**只用 2026 年 3 月最后一个完整交易周无标签定标 theta，随后连续生成并评价 2026 年 4—6 月全部正式因子；程序只计算和保存事实，不设置任何“逻辑检验通过/不通过”或“收益检验通过/不通过”的先验判据。

**唯一人工动作：**代码适配完成并部署到服务器后，启动一次总入口。启动后不设置 theta 审批、canary 审批、production approval 或人工续跑节点。命令失败、OOM、数据缺失、schema/hash 漂移等工程错误仍然 fail-fast；这类错误不是研究结论。

---

## 1. 本轮冻结范围

| 名称 | 固定值 | 说明 |
| --- | --- | --- |
| 市场 | 深交所全部 A 股，代码前缀 `0/3` | 不外推沪市 |
| 因子信息窗口 | D1 `[09:30, 10:30)` | 10:30 后事件禁止进入因子 |
| theta 定标期 | `2026-03-23`—`2026-03-27` | 2026 年 3 月最后一个完整周；以深交所交易日历实际存在的日期为准 |
| 正式评价期 | `2026-04-01`—`2026-06-30` | 4、5、6 月全部深市交易日 |
| 标签价格余量 | 至少到 `2026-07-10` | 覆盖 6 月末 D1 的 D2/D3/D4 |
| theta 数据边界 | 订单流结构、条件 placebo；`return_labels_read=false` | 禁止读取 return/label/target/future/IC |
| 正式评价标签 | formal9 | D2/D3/D4 × open/close/VWAP |

本文中的“定标”不是用收益训练模型。它只冻结时间、事件数、数量、价格和 BBO 等连续核尺度，以及正式因子所需的历史参照分布。

## 2. 不设置研究结论门槛

正式流程不得包含以下行为：

- 不根据真实 pair 是否强于 placebo 决定是否继续；
- 不根据 coverage、IC、t 值、单调性、月份一致性决定是否继续；
- 不筛除“表现差”的因子、聚合口径、月份或收益标签；
- 不根据 4—6 月结果重新挑 theta；
- 不把任何自动统计字段命名为 `passed`、`failed_logic`、`retained` 或 `rejected_by_result`；
- 不在定标结束、单月结束、stage-2 结束或报告生成前暂停等待人工批准。

流程可以且必须因以下工程完整性错误非零退出：

- Git revision、输入 fingerprint 或 schema 在同一 run 内变化；
- 定标输入出现收益/标签/未来信息列；
- 请求日期超出本节冻结范围；
- L2 查询不满足“一日三表、整日一次”、使用 10:30 后证据或出现非深市代码；
- 命令非零、OOM、watchdog、`ENOSPC`、产物写入不完整或 key 重复；
- panel、labels、stage-2 的日期/code 键无法对齐。

这些门只保护数据和执行完整性，不替用户判断因子逻辑或收益表现。

## 3. 当前 HEAD 与新范围不兼容的地方

不能直接复制旧 RUNBOOK 后只改日期。当前代码至少存在以下真实约束，必须先完成第 4 节适配：

| 位置 | 当前行为 | 本轮要求 |
| --- | --- | --- |
| `formal_calibration_sufficient.py:36-37` | 定标行硬筛 `2020-01-02`—`2022-12-31` | 从统一 study config 读取 `2026-03-23`—`2026-03-27` |
| `historical_baselines.py:20-23` | 训练/研究日期硬编码旧全期 | 定标观察只来自最后一周，目标日只覆盖 Q2 |
| `formal_engine.py:1897-1899` | frozen overlay 只接受旧三年日期 | 按本轮 config 验证一周定标元数据 |
| `formal_panel.py:102-107` | 日期 phase 为 all/train/validation/holdout | 改为 calibration/evaluation/all，且与 artifact phase 同名 |
| `formal_artifact_graph.py:47-55` | 产物 phase 为 train/score/all | 与 panel phase 统一，不再出现 validation/holdout 与 score 不可调用的错位 |
| `validate_preregister.py:40-42` | 所有记录强制旧 train/validation/holdout | 支持 calibration/evaluation 两段式 registry |
| `factor_preregister.yaml` | 213 条正式列仍记录旧三段日期 | 保留旧文件，生成本轮独立 registry，不覆盖历史版本 |
| `labels_d1_1030.yaml` | research window 和三段日期仍为旧范围 | 本轮独立 label config 只定义 Q2 D1 与 7 月价格余量 |
| `build_hist_baselines.py` | 只消费 observation parquet，仓库没有正式 observation 生产入口 | 增加由 calibration shared artifacts 生成四类 observation 的无标签入口 |
| `build_idio_decomposition.py` | 要求 strict-prior liquidity group parquet，仓库没有正式生产脚本 | 增加由定标周 L1 成交额/换手生成 Q2 分组的入口 |
| `build_formal_notebooks.py` / `factor_lab.py` | 默认读取根下全部日期；全 NaN 会使单 notebook 报错 | 强制 Q2 日期边界；全 NaN 作为可用性事实记录，不中断其他因子 |
| `build_nonrandom_placebo.py` | f48/f49 必须读取完整 pair candidate store | Q2 panel 使用 `full/store/fused`；不能把 calibration 的 zero-pair 模式误用于完整正式评价 |
| `step7a_*.sh` 和旧 RUNBOOK | 固定三年、4/8/8、人工审批链 | 本轮不调用 |

## 4. 服务器运行前的代码与配置适配计划

本节属于实现任务。完成后一次 commit & push；服务器只允许运行该精确 revision。不要在服务器上用 `sed` 临时改日期。

### 4.1 新增统一研究期配置

**新建：**`因子/algobench/configs/formal_logic_eval_2026q2.yaml`

```yaml
schema_version: formal_logic_study_v1
study_id: logic_eval_2026q2_calib_20260323_20260327
market: mkt_szse
window: win_0930_1030
calibration:
  start: "2026-03-23"
  end: "2026-03-27"
evaluation:
  start: "2026-04-01"
  end: "2026-06-30"
labels:
  price_margin_end: "2026-07-10"
  family: formal9
selection_policy:
  return_labels_read_during_calibration: false
  automatic_retain_reject: false
```

新增只读 loader（建议 `algobench/formal_study.py`），负责：

1. ISO 日期解析和 `calibration.end < evaluation.start`；
2. 计算稳定的 config hash；
3. 为 calibrator、panel、baseline、registry validator、labels 和 evaluation 提供同一个对象；
4. 拒绝命令行日期越过 config，而不是由每个脚本复制常量。

### 4.2 建立本轮独立 preregister

**新建：**`PLAN/factor_preregister_2026q2_logic.yaml`

以当前 `factor_preregister.yaml` 为逻辑来源，完整保留：

- 所有 factor/control 的公式、正式列名、三种 aggregation；
- blocked/rejected 的原始身份；
- sequence、matching、clock、scale、raw/idio 和 stage-2 映射；
- 参数集内不是日期字段的全部值。

仅将数据期元数据改为：

```yaml
periods:
  calibration: {start: "2026-03-23", end: "2026-03-27"}
  evaluation: {start: "2026-04-01", end: "2026-06-30"}
```

新 schema 使用 `calibration_period`、`evaluation_period`，不保留一个不会执行的 validation 字段。validator 和 notebook metadata 同步支持这两个字段。旧 registry 不修改，以便审计旧设计。

`run_formal_panel.py` 增加并透传：

```text
--registry PLAN/factor_preregister_2026q2_logic.yaml
--frozen-parameters 因子/algobench/configs/params_set01_2026q2_frozen.yaml
--study-config 因子/algobench/configs/formal_logic_eval_2026q2.yaml
```

stage-2、notebook 和 batch evaluation 使用相同三个路径；不得一部分使用旧 registry。

### 4.3 统一 phase 和日期来源

将 panel 和 artifact phase 统一为：

| phase | 日期 | 是否打分 | 是否持久化 pair/placebo |
| --- | --- | --- | --- |
| `calibration` | 2026-03-23—27 | pending theta 规格保持 NaN；只产定标所需结构 | 是，使用 compact sufficient |
| `evaluation` | 2026-04-01—06-30 | 使用 frozen theta 正式打分 | 是，因为 f48/f49 stage-2 需要完整 pair store |
| `all` | 仅用于测试 | 按日期自动路由 | 按对应子阶段 |

禁止保留 parser 能选择但 artifact graph 不认识的 phase。

### 4.4 生成历史 observation 与流动性组

**新增：**

- `scripts/build_hist_observations.py`
- `scripts/build_liquidity_groups.py`
- 对应源码模块和单元测试。

`build_hist_observations.py` 只读取 calibration run 已生成的 lifecycle/prestate/impact/pair 派生结构，输出：

```text
$ROOT/hist_observations/hist_observation_v1/date=YYYY-MM-DD/
  activity.parquet
  cancel_intensity.parquet
  lifetime.parquet
  response_latency.parquet
  manifest.json
```

每个 manifest 必须记录 calibration date、source hash、schema、row count 和 `return_labels_read=false`。任何 outcome 风险列立即非零退出。

`build_liquidity_groups.py` 只使用定标周严格历史的 L1 成交额/换手率中位数，在每个 Q2 日期输出 `date/code/liquidity_group`。输出路径固定为：

```text
$ROOT/anchors/liquidity_group_2026q2_calibweek_v1.parquet
```

一周不足以形成 stock-specific 历史条件时，沿用 registry 中已经定义的 liquidity-group fallback。不得因此更改 theta，也不得把缺失填成 0。

### 4.5 新增无筛选批量评价入口

**新增：**`scripts/evaluate_formal_factors.py`

入口遍历本轮 registry 的全部记录，并对 active、blocked、rejected 分别留档：

- active 且有值：计算并保存 `summary/daily/weekly/groups/bins/diagnostics/availability`；
- active 但全 NaN：记录 `availability_state=no_valid_values`，继续下一个因子；
- blocked/rejected：原样记录 registry 状态和原因，不计算、不改状态；
- 读取失败、schema/key 错误：工程错误，整条命令非零退出。

输出不得包含研究结论字段。建议目录：

```text
$ROOT/evaluation/formal_logic_eval_2026q2_v1/
  inventory.parquet
  manifest.json
  factor=<short_alias>/
    summary.parquet
    daily.parquet
    weekly.parquet
    groups.parquet
    bins.parquet
    diagnostics.parquet
    availability.parquet
    charts/*.png
```

所有表固定只使用 `2026-04-01`—`2026-06-30`。月度结果由 daily 表自然拆分，不产生自动判断。

### 4.6 新增唯一连续运行入口

**新增：**`scripts/run_2026q2_logic_study.sh`

脚本必须：

- `set -Eeuo pipefail`；
- 接受 `SIRUI_STUDY_OUTPUT_ROOT`，默认使用一个独立于旧三年 partial 的新根；
- 每个重任务使用 `scripts/run_guarded.py --memory-max 100G` 和 7200 秒无进展 watchdog；
- 支持完整日 `--resume`，不删除旧 partial；
- 自动串联第 6 节全部步骤；
- 只在所有步骤结束后写一个 `STUDY_COMPLETE.json`；
- 不调用 `step7a_preflight.sh`、`step7a_canary.sh`、`step7a_formal.sh`；
- 不读取、生成或等待 approval record；
- 不执行 git commit/push；运行产物通过 hash bundle 固定，代码 revision 由部署前 commit 固定。

## 5. 适配完成后的自动测试

实现必须新增覆盖以下行为的测试：

1. 定标 sink 只接受 2026-03-23—27，Q2 行不会进入 theta；
2. calibrator 明确拒绝 return/label/target/forward/future/IC；
3. frozen overlay 的日期、study config hash 和 registry hash 一致；
4. calibration/evaluation phase 在 panel 与 artifact graph 中完全一致；
5. historical baseline 的每个 `version_date < effective_date`；
6. observation 和 liquidity-group 生产器不访问 formal9；
7. batch evaluation 只读 Q2，全 NaN 不阻断其他因子；
8. 总入口脚本中不存在 approval/read/user-input/人工续跑节点；
9. Q2 evaluation 使用完整 pair store时，f48/f49 stage-2 能从当前 API 运行；
10. blocked/rejected 列不会被填值。

本地执行：

```bash
python -m pytest -q 因子/algobench/tests
python scripts/validate_preregister.py \
  --registry PLAN/factor_preregister_2026q2_logic.yaml \
  --study-config 因子/algobench/configs/formal_logic_eval_2026q2.yaml \
  --json
python -m compileall -q scripts 因子/algobench/src
git diff --check
```

预期：所有命令退出码为 0；validator 输出 inventory，不输出因子收益或逻辑的通过/失败结论。

完成实现后：

```bash
git add \
  PLAN/factor_preregister_2026q2_logic.yaml \
  因子/algobench/configs/formal_logic_eval_2026q2.yaml \
  因子/algobench/configs/labels_d1_1030_2026q2.yaml \
  scripts \
  因子/algobench/src \
  因子/algobench/tests
git commit -m "feat: add automated 2026Q2 factor logic study"
git push origin codex/candidate-zero-full-persist
```

## 6. 服务器唯一执行顺序

### 6.1 一次启动

```bash
cd /path/to/sirui-quant-research
git fetch origin
git switch codex/candidate-zero-full-persist
git pull --ff-only origin codex/candidate-zero-full-persist
test -z "$(git status --porcelain)"

export SIRUI_STUDY_OUTPUT_ROOT=/home/wenjie/hdd-store/outputs/sirui-logic-eval-2026q2
export SIRUI_STUDY_ID=logic_eval_2026q2_calib_20260323_20260327
bash scripts/run_2026q2_logic_study.sh
```

此后不得要求人工输入。脚本按 6.2—6.9 自动连续运行。

### 6.2 自动环境与输入预检

脚本自动完成：

- source `scripts/server-env.sh`；
- 锁定 HEAD、study config、registry、panel config、label config 的 sha256；
- 验证 L1 calendar/instruments/daily/adjusted/ST cache 与 VWAP audit；
- 验证 Doris L2 gateway 仍为 `lv2_snapshot_workspace/src/snapshot/io.py`；
- 创建新的 `$SIRUI_STUDY_OUTPUT_ROOT/algobench` 与 run evidence 目录；
- 将 accepted L1/reference cache 以只读链接或显式 source-root 接入新 study root；
- 不链接旧 panel、pair、placebo、stage-2、labels、theta 或 evaluation 产物。

### 6.3 自动运行一周定标数据

定标 panel 使用当前已完成单日等价验证的低落盘组合：

```bash
python -u scripts/run_formal_panel.py \
  --start 2026-03-23 --end 2026-03-27 \
  --phase calibration \
  --workers 2 --compute-workers 16 --compute-queue-depth 32 \
  --parser-threads 4 --materialized-day-limit 2 \
  --worker-internal-threads 1 \
  --train-artifact-mode sufficient \
  --pair-scoring-mode stream \
  --event-replay-mode fused \
  --study-config 因子/algobench/configs/formal_logic_eval_2026q2.yaml \
  --registry PLAN/factor_preregister_2026q2_logic.yaml \
  --output-root "$ROOT" \
  --derived-scratch-root "$SIRUI_DERIVED_SCRATCH_ROOT/$SIRUI_STUDY_ID/calibration" \
  --stock-day-progress --resume
```

该阶段不构造 formal9 labels。panel 中依赖 frozen theta 的规格允许保持 NaN；calibration sufficient、placebo sufficient 和 observation source 才是本步主体。

### 6.4 自动冻结 theta 与历史参照

依次自动运行：

```bash
python -u scripts/calibrate_kernel_scales.py \
  --candidate-root "$ROOT/calibration_pair_sufficient" \
  --study-config 因子/algobench/configs/formal_logic_eval_2026q2.yaml \
  --yaml-output 因子/algobench/configs/params_set01_2026q2_frozen.yaml \
  --report-output "$ROOT/calibration/PARAMS_SET01_2026Q2.md" \
  --plot-output "$ROOT/calibration/params_set01_2026q2.png"

python -u scripts/build_hist_observations.py \
  --start 2026-03-23 --end 2026-03-27 \
  --output-root "$ROOT" \
  --study-config 因子/algobench/configs/formal_logic_eval_2026q2.yaml

python -u scripts/build_hist_baselines.py \
  --observation-root "$ROOT/hist_observations/hist_observation_v1" \
  --output-root "$ROOT" \
  --study-config 因子/algobench/configs/formal_logic_eval_2026q2.yaml

python -u scripts/build_liquidity_groups.py \
  --calibration-start 2026-03-23 --calibration-end 2026-03-27 \
  --evaluation-start 2026-04-01 --evaluation-end 2026-06-30 \
  --output "$ROOT/anchors/liquidity_group_2026q2_calibweek_v1.parquet" \
  --study-config 因子/algobench/configs/formal_logic_eval_2026q2.yaml
```

theta 产物立即进入后续步骤，不设置人工审批。脚本只验证文件完整、日期/哈希吻合和 `return_labels_read=false`。

### 6.5 自动运行 Q2 正式 panel

Q2 不能直接沿用 `sufficient/stream/fused`：当前 `build_nonrandom_placebo.py` 明确读取每股日完整 pair candidate store。为了计算 f48/f49，本轮使用当前代码已经支持的：

```text
full / store / fused
```

这不是根据收益做的模式选择，而是现有 stage-2 输入契约决定的工程选择。若未来 stage-2 支持 compact sufficient，必须另开代码版本，不能在本轮中途切换。

脚本按 4、5、6 月三个可恢复块运行：

```bash
python -u scripts/run_formal_panel.py \
  --start "$MONTH_START" --end "$MONTH_END" \
  --phase evaluation \
  --workers 2 --compute-workers 16 --compute-queue-depth 32 \
  --parser-threads 4 --materialized-day-limit 2 \
  --worker-internal-threads 1 \
  --train-artifact-mode full \
  --pair-scoring-mode store \
  --event-replay-mode fused \
  --study-config 因子/algobench/configs/formal_logic_eval_2026q2.yaml \
  --registry PLAN/factor_preregister_2026q2_logic.yaml \
  --frozen-parameters 因子/algobench/configs/params_set01_2026q2_frozen.yaml \
  --output-root "$ROOT" \
  --derived-scratch-root "$SIRUI_DERIVED_SCRATCH_ROOT/$SIRUI_STUDY_ID/evaluation" \
  --stock-day-progress --resume
```

月份固定为：

```text
2026-04-01 2026-04-30
2026-05-01 2026-05-31
2026-06-01 2026-06-30
```

### 6.6 自动构造 Q2 formal9

labels 使用当前 label pipeline 的资源接口 `4/8/8`，日期只覆盖 Q2：

```bash
python -u scripts/build_labels_d1_1030.py \
  --start "$MONTH_START" --end "$MONTH_END" \
  --config 因子/algobench/configs/labels_d1_1030_2026q2.yaml \
  --extract-workers 4 --compute-workers 8 --parser-threads 8 \
  --stock-day-progress
```

每月完成后自动检查 `(date, code)` 唯一性和 panel→labels 左连接覆盖，但不对标签 NA 比例设置通过阈值。

### 6.7 自动运行逐日 stage-2

日期列表必须从已经完成的 Q2 panel telemetry 动态生成，不能手写交易日。每个日期依次运行：

```bash
python -u scripts/build_nonrandom_placebo.py \
  --date "$DAY" --output-root "$ROOT" \
  --registry PLAN/factor_preregister_2026q2_logic.yaml \
  --frozen-parameters 因子/algobench/configs/params_set01_2026q2_frozen.yaml \
  --resume

python -u scripts/build_idio_decomposition.py \
  --date "$DAY" \
  --liquidity-groups "$ROOT/anchors/liquidity_group_2026q2_calibweek_v1.parquet" \
  --output-root "$ROOT" \
  --registry PLAN/factor_preregister_2026q2_logic.yaml \
  --frozen-parameters 因子/algobench/configs/params_set01_2026q2_frozen.yaml \
  --resume
```

两个 stage-2 均保持逐日单进程。某因子没有有效值时保留 NaN；命令本身或 manifest 损坏才停止流水线。

### 6.8 自动计算全部评价结果

```bash
python -u scripts/evaluate_formal_factors.py \
  --start 2026-04-01 --end 2026-06-30 \
  --output-root "$ROOT" \
  --registry PLAN/factor_preregister_2026q2_logic.yaml \
  --study-config 因子/algobench/configs/formal_logic_eval_2026q2.yaml \
  --labels formal9 \
  --write-charts

python -u scripts/build_formal_notebooks.py \
  --registry PLAN/factor_preregister_2026q2_logic.yaml \
  --start 2026-04-01 --end 2026-06-30 \
  --output-root "$ROOT/notebooks"
```

notebook 在本轮作为浏览入口，不再承担唯一批量计算职责。评价表、图和所有月份结果完整保留，不产生自动保留/拒绝列表。

### 6.9 自动封存

最后自动生成：

```text
$ROOT/reports/study_runs/<RUN_ID>/
  revision.txt
  study_config.sha256
  input_inventory.sha256
  theta_inventory.sha256
  panel_inventory.sha256
  labels_inventory.sha256
  stage2_inventory.sha256
  evaluation_inventory.sha256
  guard_manifests.sha256
  resource_summary.json
  STUDY_COMPLETE.json
```

`STUDY_COMPLETE.json` 只能表达“命令和产物链已完整结束”，不得包含任何因子逻辑或收益的通过/失败判断。建议字段：

```json
{
  "schema_version": "formal_logic_study_completion_v1",
  "study_id": "logic_eval_2026q2_calib_20260323_20260327",
  "revision": "<git sha>",
  "calibration_period": ["2026-03-23", "2026-03-27"],
  "evaluation_period": ["2026-04-01", "2026-06-30"],
  "return_labels_read_during_calibration": false,
  "automatic_research_decisions": false,
  "artifact_bundle_sha256": "<sha256>"
}
```

## 7. Resume 与失败处理

- 总入口再次运行时，逐日 panel、labels、stage-2 按 fingerprint `--resume`；完整日跳过，不完整日重算。
- 不删除旧失败目录，不复用不同 revision/config hash 的产物。
- theta 已完整生成且输入 hash 相同时可以复用；任一输入 hash 改变则生成新 run，不覆盖旧 theta evidence。
- OOM、watchdog、网络、Doris、磁盘或 schema 错误由总入口非零退出；修复工程问题后重新执行同一个总入口即可继续。
- 不因为 IC、coverage、分组曲线、月份差异、placebo 数值或全 NaN 因子而停止。

## 8. 最终交付给人工判断的内容

流水线结束后只交付事实：

1. frozen theta YAML、定标分布图和无标签审计元数据；
2. Q2 每日全市场 panel、coverage/activity 和 telemetry；
3. formal9 每日标签及复权/缺失审计；
4. f48/f49 nonrandom 和 f53 raw/idio stage-2；
5. 每个正式列的 summary/daily/weekly/groups/bins/diagnostics/availability；
6. 4月、5月、6月和 Q2 合并结果；
7. 全部 blocked/rejected/no-valid-values 的原始状态清单；
8. 日志、资源、hash 和 completion bundle。

这些内容全部保留，不由程序替用户做“逻辑是否合理”“收益是否足够好”或“是否保留因子”的判断。
