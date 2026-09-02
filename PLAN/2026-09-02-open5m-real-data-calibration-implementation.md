# Open5m Real-data Calibration Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 实现并冻结旧因子修订所需的真实数据定标管线；先把一个真实交易日的端到端计算时间优化到不超过 60.0 秒，提交单日证据和机械 ETA 后停止，等人工审核批准再运行 2024-01-02 至 2026-06-30 全时期。

**Architecture:** 采用“逐日一次原始提取与 replay、可恢复 scorer-code 中间层、集中联合统计、冻结参数”的四段式架构。第一阶段只读取真实订单和真实行情，一次性计算最终 63 个 scorer、可观察性和 14 组参数所需原语，并把量化分值写入 manifest 约束的 scratch 中间层；不复制原始订单、成交或盘口表。第二阶段先合并边际分布，再扫描 scorer-code 中间层，在全时期 CDF 下计算同一订单上的结构组尾部共现、族分数和跨族联合矩，最后发布可合并日级统计。第三阶段集中估计参数，第四阶段生成不可变 calibration bundle。单日基准必须在同一业务命令内完成这四段中与单日有关的全部工作；计时从真实数据读取开始，到完整日级统计校验并原子发布为止。单日基准与全时期任务使用同一业务命令、资源上限和精确 Git revision；两者之间设置强制人工审核点，单日达标不会自动进入全时期。

**Tech Stack:** Python 3、NumPy、pandas/Arrow/Parquet、pytest、现有 `algobench` 正式面板基础设施、`scripts/run_guarded.py`、Bash、PowerShell、SSH、Git。

---

## 0. 范围与唯一主规格

这份计划只处理“如何实现定标、如何实测性能、如何在服务器跑真实数据并留下完整证据”。写计划时不启动服务器任务。

正式 L2 只有一个版本：真实数据定标后的依赖修正 noisy-OR。不得让旧的 `identity_v1`、`family_power` 或人工常数成为正式 fallback。

定标只使用：

- 2024-01-02 至 2026-06-30 的正式 universe、真实订单、真实成交和真实盘口；
- 由同一 revision 确定性计算的最终 scorer、coverage、候选图、分布、相关和资源 telemetry。

定标不使用时间平移、身份置换、重采样、伪事件、合成样本、forward return、IC、分组收益或模型表现，也不从历史源码归档运行新任务。

## 1. 已闭合合同与待生成数值

### 1.1 不等待定标结果的算法合同

以下内容现在即可实现：

1. 日期—股票日—订单三级等权；
2. `h_j(0)=0`，正值使用加权条件正值经验 CDF；
3. `q_k(0)=0`，正值使用包含真实零质量的加权全分布经验 CDF；
4. 右连续、同值同秩、缺正值 fail closed 的 CDF 合同；
5. L/P/C/R 的结构依赖组和组内最大代表；
6. 尾部相关矩阵、有效维数、`beta/alpha` 的估计式；
7. 族内和跨族依赖修正 noisy-OR；
8. `tau_k` 的真实激活率分位数算法、同值不随机拆分、零证据不命中；
9. f16 四分量可同时命中；
10. f40/f42 的候选全集、全局一对一匹配、未匹配和 tie-break；
11. 微价格、z09、p03、p34/p35 的完整函数与可观察性；
12. artifact schema、身份哈希、resume 和正确性验收。

结论：**没有算法合同必须等定标数值出来以后再定义。** 等真实数据的是参数值和经验分布表，不是函数语义。

### 1.1.1 两阶段联合统计合同

边际分布不能唯一确定同一订单上的联合尾部共现。`h_j` 又必须先由全时期边际分布冻结，才能判断结构组代表是否达到 80% 尾部。因此日级任务不得在未知全时期 CDF 时预先写入最终 `beta/alpha` 尾部矩，也不得用日内 CDF、identity 映射或边际独立假设代替。

执行合同固定为：

1. **Stage A / replay**：逐股票日读取一次真实数据并计算最终 63 个 scorer。每个订单只保存 canonical order identity、63 列非负 scorer 的量化 bin code、逐成员可观察性，以及 f16/f31/f40/f42/f85/z09/z12/p03 所需的最小统计原语。量化边界、空值编码、列顺序和误差门进入 calculation contract hash。
2. **Stage B / joint reduction**：先合并 Stage A 的边际 histogram，构建全请求范围的 `h_j`；再按日期、股票日顺序扫描 scorer-code 中间层，恢复结构组最大值并累计族内尾部矩，同时写入只含结构组代表的窄 scratch。由族内尾部矩冻结 `beta_k` 后，扫描 group-code 计算族分数及全请求范围族分布；构建 `q_k` 后，再扫描只含四族分数的 family-code scratch 计算跨族尾部矩。Stage B 不重读 Doris，也不重跑 event replay 或 scorer；scorer-code 只扫描一遍，后续只扫描更窄的派生 code。
3. **Scratch 约束**：中间层只允许位于独立 scratch root，按股票日原子写入并由 manifest 登记；不得包含原始订单/成交/盘口整表、收益标签或合成数据。文件 schema、logical hash、physical SHA-256、行数、压缩前后字节数和来源 revision 均写入 manifest。
4. **全时期顺序**：先完成全部日期 Stage A，再构建全时期边际 CDF，随后执行全部日期 Stage B。单日基准使用同一命令和同一顺序，只是请求范围只有代表日。
5. **Resume**：Stage A fragment 与 Stage B statistics 分开判定复用。Stage B 除原有身份外必须绑定完整 Stage A manifest hash 和全请求范围 marginal-CDF hash；任一变化都重算 Stage B。

该中间层属于可删除的计算 scratch，不进入 calibration bundle。最终 CDF artifact 和日级统计仍不得保存全订单。

### 1.2 需要真实数据产出的 14 组结果

| # | 参数族 | 结果 | 消费方 |
|---|---|---|---|
| 1 | f16 priority scales | `c_queue`、`c_priceprio`；`q0=0` 为结构常量 | f16 |
| 2 | f31 bottleneck | `tau_hc` | f31 |
| 3 | f40 gates | episode/search 墙钟与事件门、价格上限、`theta40_L` | f40 |
| 4 | f40 penalty | `lambda40` | f40 |
| 5 | f42 penalty | `lambda42` | f42 own/opp |
| 6 | scorer maps | 最终 L2 scorer 的 `h_j` 表 | L2 |
| 7 | within-family dependence | L/P/C/R 的 `m_eff`、`beta_k` | L2 |
| 8 | family maps | L/P/C/R 的 `q_k` 表 | L2 |
| 9 | cross-family dependence | `m_eff_cross`、`alpha` | L2 |
| 10 | active-family thresholds | 四个 `tau_k` 和实际激活率 | f55/f134 |
| 11 | best-depth scale | `theta_D_f85` | f85 |
| 12 | variance noise | `lambda_RV` | z09 |
| 13 | thin-depth scales | z12 的 bid/ask scale 与 fallback | z12 |
| 14 | depletion scale | `theta_D_p03` | p03 |

已冻结六个通用核不重复估计；bundle 必须引用其 hash。

### 1.3 真实数据估计法

- f16：正队列改善比例、正改价 tick 分别取三级等权加权中位数，`c=median/ln(2)`；无正样本 fail closed。
- f31：真实简单路径正 bottleneck quality 的加权 P75；P50/P90 只作 telemetry。
- f40 episode gap：同订单同价格相邻真实被动成交正 gap 的加权 P99；搜索窗和价格上限取“第一张合法真实后继候选”对应 gap/distance 的 P99.9，整数门向上取整。
- `theta40_L`：真实匹配路径转移次数正值的加权中位数。首轮允许用 `1/ln(2)` 生成 provisional 路径，随后只再合并一次，两轮均留证。
- `lambda40`：每个有候选 episode 的最佳 `W_ej` 分布加权 P05；P01/P10 只作 telemetry。
- `lambda42`：每个有候选真实 BBO 事件的最佳 `R_ea` 分布加权 P05；own/opp 合并并共用一个值。
- `h_j/q_k/beta/alpha`：严格按主报告第 20 节。
- `tau_k`：`q_k(G_k)` 加权 P80，命中为 `value>0 and value>=tau`；P70/P90 只作 telemetry。
- f85：正对手最优档深度的加权中位数，按交易所/板块/流动性 fallback。
- `lambda_RV`：完整 32 秒基准窗正 `V32` 的加权 P10。
- z12：有效盘口 bid/ask Top-5 正深度的加权中位数，按预注册层级 fallback。
- p03：正真实耗尽量的加权中位数。

所有分位数用同一右连续加权 generalized inverse，并列不随机拆分。

### 1.4 未经人工批准的默认值

实现可配置、但 full-run 前必须逐项人工确认：

- 依赖尾部 80%、正式族激活目标 20%；
- histogram 候选 4096/16384/65536 bins；
- CDF 最大绝对映射误差和目标分位数绝对误差均不超过 `1e-4`；
- 单日代表日按输入工作量 P75；
- z12 fallback 最小样本数；
- full-run 最大墙钟、output、scratch 预算；
- watchdog timeout。

单日端到端时限不是待定项，固定为 **60.0 秒**。

最终汇报必须把仍未批准的值单独列出，不能称为用户决定。

## 2. 目标文件

新增：

- `因子/algobench/src/algobench/formal_real_data_calibration.py`
- `因子/algobench/src/algobench/formal_calibration_statistics.py`
- `scripts/run_open5m_real_data_calibration.py`
- `scripts/build_open5m_real_data_calibration_result.py`
- `scripts/select_open5m_calibration_benchmark_day.py`
- `scripts/estimate_open5m_calibration_eta.py`
- `因子/algobench/configs/formal_real_data_calibration_open5m_2024_2026q2_v1.yaml`
- `PLAN/factor_preregister_intraday_open5m_count_proxy_v4.yaml`

修改：

- `因子/algobench/src/algobench/formal_consensus.py`
- `因子/algobench/src/algobench/formal_preregister_loader.py`
- `因子/algobench/src/algobench/formal_proxy_bank.py`
- `scripts/run_formal_panel.py`
- 与 14 组参数直接相关的 scorer/context/registry。

新增或修改测试：

- `test_formal_real_data_calibration.py`
- `test_formal_calibration_statistics.py`
- `test_run_open5m_real_data_calibration.py`
- `test_build_open5m_real_data_calibration_result.py`
- `test_select_open5m_calibration_benchmark_day.py`
- `test_estimate_open5m_calibration_eta.py`
- `test_formal_consensus_scheme_b.py`

## 3. Task 0：保护工作区

记录本地 HEAD、branch、`git status --short` 和目标文件 diff。不得 reset、clean、stash 或删除已有修改；只显式 add 本任务文件。

```powershell
$repo = 'D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research'
Set-Location -LiteralPath $repo
git rev-parse HEAD
git branch --show-current
git status --short
```

Expected: 保存 `LOCAL_BASE_REVISION` 和完整 dirty 列表。

## 4. Task 1：TDD 实现权重、CDF 和分位数

**Files:** 创建 `formal_real_data_calibration.py` 与对应测试。

先写失败测试：

- 两日期总权重相同；
- 同日各股票日总权重相同；
- 同股票日订单等权；
- `h(0)=0`、正值只在正样本中排序；
- `q(0)=0`、正值包含真实零质量；
- 并列值同秩且右连续；
- 无正样本、非有限权重、权重和为 0 时 fail closed；
- 配置出现 `placebo/permutation/time_shift/resample` 键即拒绝。

```powershell
python -m pytest 因子/algobench/tests/test_formal_real_data_calibration.py -q
```

实现不可变类型 `WeightedCalibrationMeasure`、`WeightedEmpiricalCdf`、`WeightedQuantile`、`CalibrationCoverage`。CDF artifact 保存 support、累计权重、零/正质量、coverage 和输入身份，不保存全订单。

测试通过后显式 add、commit：

```powershell
git add -- 因子/algobench/src/algobench/formal_real_data_calibration.py 因子/algobench/tests/test_formal_real_data_calibration.py
git commit -m "feat: add real-data calibration primitives"
```

## 5. Task 2：TDD 实现可合并日级统计与 estimator

**Files:** 创建 `formal_calibration_statistics.py` 与测试。

测试 `merge(A,B)` 在 exact 模式等于一次性计算，histogram 模式满足误差门。覆盖 scorer support、真实零质量、依赖组尾部联合矩、四族尾部矩、14 组参数、coverage、右删失和 fallback 计数。

每个 shard 至少绑定：

```text
schema_version
business_revision
calculation_contract_hash
config_hash
date
universe_hash
input_fingerprints
scorer_member_set_hash
kernel_bundle_hash
statistics
coverage
stage_telemetry
```

日期重复、receipt 缺失、schema/contract hash 不同均拒绝合并。Estimator 只消费统计，不重读订单；每个参数同时输出方法 ID、样本质量、日期/股票日 coverage 和 fallback。

运行测试并提交 `feat: add mergeable calibration statistics`。

## 6. Task 3：正式 consensus 只消费冻结 noisy-OR bundle

**Files:** 修改 `formal_consensus.py`、loader、proxy bank、现有 consensus 测试；创建 v4 预注册。

先写失败测试：

- `identity_v1` 或 `unapproved_default=true` 不得运行正式面板；
- 缺任一最终成员、`h/q/beta/alpha/tau` 时 fail closed；
- R 族精确 29 个成员；
- f16 四列保留，但同属 `priority_components`；
- 同组复制 scorer 不改变结果；
- 单组/单族证据时 union 等于该证据；
- 增加正次强证据不降低结果；
- `tau=0` 时零证据仍不 active。

实现 schema `open5m-real-data-consensus-calibration-v2`，绑定完整 CDF、结构组、成员顺序、参数、日期、权重、输入 hash 和 estimator ID。v4 预注册只引用 approved bundle path/hash；bundle 不存在时正式运行 fail closed。

运行：

```powershell
python -m pytest 因子/algobench/tests/test_formal_consensus_scheme_b.py -q
python scripts/validate_preregister.py PLAN/factor_preregister_intraday_open5m_count_proxy_v4.yaml
```

提交 `feat: require frozen noisy-or calibration`。

## 7. Task 4：逐日运行器、resume 和 result builder

在接入运行器前，先实现并登记最终 scorer inventory：

- P 族将旧 `f16_queueimp_c` 替换为 `f16_queueimp_same_c`、`f16_priceprio_c`、`f16_frontkeep_c`、`f16_priorityworse_c` 四列；四列允许同时命中，并共同属于 `priority_components`。
- R 族实现第 27 节 `response_r_family_members_v1` 的 21 个 `score_v1` eventmatch/targetrepair 模板；旧 8 个 R 成员全部保留，canonical 顺序固定为旧 8 个在前、21 个新成员在后。
- 采用声明式 `ResponseTemplateSpec`、统一事件/动作 schema、统一 join/reducer；不得写 21 份互相漂移的条件树。
- scalar、columnar、stream 三条路径逐值一致；成员缺失、自然语言 predicate、错误动作归属或非 29 元 R 集合均 fail closed。

运行器必须接收 `--config --start-date --end-date --output-root --scratch-root --revision --resume --histogram-bins --progress-path`。日期越界、revision 不同、output/scratch 相同、formal-results 被当作 output、合成数据模式均 fail closed。

日级任务先写 scratch 临时 shard，完成 schema/hash/coverage 验证后原子移动到 output，再写 receipt。receipt 先于完整 shard或 hash 不一致时不得标完成。

运行器按 Stage A、marginal merge、Stage B、daily publish 顺序执行：

- Stage A fragment 使用 Parquet/Zstd 或等价的列式压缩，scorer code 优先使用满足精度门的最小无符号整数宽度；不可观察性与真实零值必须使用不同编码。
- Stage A 同时写可直接合并的边际 histogram，避免 Stage B 为构建 `h_j` 扫描两次 scorer-code。
- Stage B 对 Stage A scorer-code 只扫描一遍，随后只扫描 manifest 登记的 group-code/family-code 派生 scratch，并输出最终 `DailyCalibrationStatistics`；尾部矩必须由全请求范围 `h_j/q_k` 计算，不能由 Stage A 猜测。
- 单日业务命令退出前必须完成 Stage B、日级 shard、receipt、result、coverage、hash 和 orphan 检查。

只在以下字段全部相同才复用失败前结果：

```text
date
universe_hash
input_fingerprints
calculation_contract_hash
config_hash
kernel_bundle_hash
scorer_member_set_hash
statistics_schema_version
stage_a_schema_version
stage_a_manifest_hash
marginal_cdf_hash
```

revision 可不同，但必须由相同 `calculation_contract_hash` 证明业务计算不变；复用 manifest 逐日记录来源 revision。任一身份不同即重算，不手工复制绕过。

Builder 要求日期完整、无重复、receipt/hash 可重算、14 组结果齐全、无非有限数，并生成 `calibration_bundle.json` 与 `result.json`；此时不创建 formal-results 链接。

完成测试后提交 `feat: add resumable real-data calibration runner`。

## 8. Task 5：代表日、stage telemetry 和机械 ETA

代表日只读轻量 metadata。指标至少含股票数、L1 事件数、订单数、成交数、原始字节数；各指标转真实 rank 后取平均，选最接近 P75 且数据完整的日期，同分取更早日。证据写 `benchmark_day_selection.json`，不得手选快日。

逐日 telemetry 至少记录：

```text
metadata_load_seconds source_read_seconds event_replay_seconds
scorer_seconds statistics_seconds serialize_seconds
peak_rss_bytes read_bytes scratch_peak_bytes output_bytes
events orders stock_days candidate_edges_f40 candidate_edges_f42
```

机械 ETA：

```text
final_eta_seconds = sum(predicted_daily_stage_seconds) + measured_merge_seconds
eta_multiplier = 1.0
```

不乘 1.5 或其他隐含安全系数。只有一个代表日时，证据等级标为 `single_day_mechanical_extrapolation`；保守情景单列，不能改写主 ETA。

单日时限字段固定为 `single_day_wall_limit_seconds: 60.0`。测试必须覆盖：`60.000s` 通过、任何大于 `60.000s` 的结果不通过、未完整退出或缺少 result/guard 的运行即使耗时较短也不通过。

完成测试后提交 `feat: add calibration benchmark and eta model`。

## 9. Task 6：本地验证、commit、push

运行定向与回归测试：

```powershell
python -m pytest 因子/algobench/tests/test_formal_real_data_calibration.py 因子/algobench/tests/test_formal_calibration_statistics.py 因子/algobench/tests/test_formal_consensus_scheme_b.py 因子/algobench/tests/test_run_open5m_real_data_calibration.py 因子/algobench/tests/test_build_open5m_real_data_calibration_result.py 因子/algobench/tests/test_select_open5m_calibration_benchmark_day.py 因子/algobench/tests/test_estimate_open5m_calibration_eta.py -q
python -m pytest 因子/algobench/tests/test_formal_panel_runner.py 因子/algobench/tests/test_run_formal_panel.py 因子/algobench/tests/test_validate_preregister.py 因子/algobench/tests/test_run_guarded.py -q
```

只显式 add 本任务文件，commit、push `main`，记录 `EXPECTED_REVISION=$(git rev-parse HEAD)`。不得夹带无关 dirty 文件。

## 10. Task 7：服务器部署精确 revision

服务器 checkout 只 pull 和运行；历史归档只审计，禁止修改或运行新任务。

预检：

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
git ls-remote --exit-code origin refs/heads/main
git status --short
'@
$remoteScript | ssh sirui-server bash -s
```

认证失败或 checkout 非 clean 立即停止；不得用 scp、bundle、reset 或手工复制绕过。

部署：

```bash
git fetch --prune origin
git switch main
git pull --ff-only origin main
test "$(git rev-parse HEAD)" = "<EXPECTED_REVISION>"
test -z "$(git status --porcelain=v1)"
```

PowerShell 远程脚本必须用单引号 here-string，避免本地展开 Bash `$变量`、`$!`、`$(...)`。

检查重任务：

```bash
pgrep -af 'run_guarded.py|run_open5m_real_data_calibration|open5m-realdata-calibration' || true
```

有重任务就停止启动并报告，不抢锁、不终止对方。

## 11. Task 8：真实单日基准

服务器布局：

```text
output:  /home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/<RUN_ID>
scratch: /home/wenjie/hdd-store/scratch/sirui/calibration-benchmarks/<RUN_ID>
```

launcher 保存到 `<RUN_ROOT>/launcher.sh`：

```bash
#!/usr/bin/env bash
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
source scripts/server-env.sh

python scripts/run_guarded.py \
  --name "<RUN_ID>" \
  --memory-max 100G \
  --manifest-out "<RUN_ROOT>/guard_manifest.json" \
  --log "<RUN_ROOT>/formal.log" \
  --lock-name heavy_task \
  --watchdog-timeout "<TIMEOUT>" \
  --watchdog-check-interval 30 \
  --watchdog-path "<RUN_ROOT>/progress.json" \
  --watchdog-cpu-progress \
  -- python scripts/run_open5m_real_data_calibration.py \
       --config 因子/algobench/configs/formal_real_data_calibration_open5m_2024_2026q2_v1.yaml \
       --start-date "<BENCHMARK_DATE>" \
       --end-date "<BENCHMARK_DATE>" \
       --output-root "<RUN_ROOT>" \
       --scratch-root "<SCRATCH_ROOT>" \
       --revision "<EXPECTED_REVISION>" \
       --histogram-bins 16384 \
       --progress-path "<RUN_ROOT>/progress.json"
```

`100G` 固定；服务器 `memory.high=120 GiB`，至少预留 20 GiB。

启动：

```bash
nohup bash "<RUN_ROOT>/launcher.sh" \
  > "<RUN_ROOT>/launcher.log" 2>&1 < /dev/null &
printf '%s\n' "$!" > "<RUN_ROOT>/launcher.pid"
```

立即返回 PID、RUN_ROOT、output、scratch、launcher/formal log、guard manifest、result JSON、progress 和运行 revision。

运行中每 30—50 秒短 SSH 检查 PID、子进程、CPU/RSS、formal log、guard、`progress.json`、output/scratch。日志短暂无新增不等于失败；只有 watchdog、OOM、非零退出或长期所有真实进度都不变才判失败。第一次单日基准应跑完，不能只因“看起来慢”提前终止。60.0 秒是完成后的性能验收线，不是 watchdog timeout；超过 60.0 秒后仍让该次单日任务正常结束，以取得完整 stage telemetry。

单日结束检查 result 身份、guard exit 0、无 OOM、资源峰值、14 类日级统计、receipt/hash、coverage、无收益标签、无合成数据、无未登记 scratch orphan，并确认 launcher/业务任务退出。

单日端到端时间使用 guard 记录的业务子进程 wall time：从业务命令启动到正常退出，包含 Python 启动、配置和身份校验、真实数据读取、replay、63 个 scorer、Stage A 中间层写入与校验、边际 CDF、Stage B 联合统计、日级 shard/receipt/result 序列化和原子发布。它不包含 Git 部署、等待 `heavy_task` 锁、全时期跨日合并和人工检查时间。验收必须使用完整代表日、完整正式 universe、新 RUN_ROOT、新 scratch，禁用日级结果复用；不得清服务器页缓存，实际缓存状态如实记录。

## 12. Task 9：精度比较、优化与最终 60 秒验收

在代表日建立 exact weighted-sort 参考；若全日 exact 超预算，用确定性低/中/高活动度股票子集并写明范围。

用相同 revision、日期、universe、资源和输入分别运行 4096/16384/65536 bins，保存 comparison JSON。多模式比较是观察性比较，不写成因果 A/B。

选择满足以下条件的最小 bins：

- CDF 最大绝对映射误差不超过 `1e-4`；
- 目标分位数绝对误差不超过 `1e-4`；
- 14 组参数的离散选择/fallback 不变；
- RSS、output、scratch 可接受。

优化优先级：专用查询只投影正式 scorer 必需列并收紧到冻结证据窗口；一次 replay 生成全部 Stage A 原语；跳过股票日正式因子聚合、purpose bank 和本次定标不消费的 scorer；候选图按股票/方向释放；scorer code 使用零值友好的列式压缩；Stage B 对宽 scorer-code 单次顺序扫描，后续联合量只读窄 group/family code；Arrow/NumPy/Numba 批处理；原子发布后只清理由 manifest 登记且不再被 resume 需要的临时分片。

不得把 Stage A 与 Stage B 拆成两次 guard 计时，不得预生成或复用代表日 scorer-code。每次正式单日验收都必须使用新 output、新 scratch，从真实数据读取开始完整运行两个阶段。

每次优化都在本地修改、测试、commit、push，再部署精确 revision。优化后必须用最终 revision 重跑同一代表日；旧 revision 性能不得外推新代码。

只有在 histogram 模式、正确性合同和最终 revision 全部固定后，才执行“最终单日验收运行”。验收同时要求：

1. guard exit code 为 0，业务进程和 launcher 已退出；
2. `business_command_wall_seconds <= 60.000`；
3. result、receipt、日级统计、coverage 和证据 hash 全部通过；
4. 使用完整代表日和正式 universe，没有 resume、复用或股票子集；
5. 单日结果足以生成机械 ETA，且 `eta_multiplier=1.0`。

若耗时大于 60.000 秒，记录该 revision 的完整结果，继续本地优化、测试、commit、push、部署和同日重跑，不进入全时期。

若单日通过 60.0 秒验收，生成 `single_day_review_package.json`，至少写入业务 revision、日期、universe hash、wall time、各 stage 时间、CPU/RSS、I/O、output/scratch、正确性检查、机械 ETA、未批准默认值和全部证据路径。随后执行以下强制动作：

1. 确认 launcher 和业务任务均已退出；
2. 不创建全时期 RUN_ROOT、launcher 或后台进程；
3. 不启动任何 2024-01-02 至 2026-06-30 全时期计算；
4. 向用户提交单日证据和机械 ETA；
5. **停止执行，等待用户人工审核。**

“单日已达标”不代表用户已经批准全时期。沉默、未反对、此前对方法的认可或计划中的下一任务，都不能替代新的明确批准。

## 13. Task 10：full-run 人工闸门

本任务只能在用户看过 `single_day_review_package.json` 后，通过新的明确指令批准继续时开始。收到批准前，不生成或启动全时期 launcher。

全时期运行前必须同时满足：

1. 代表日选择证据完整；
2. 最终 revision 单日基准成功；
3. 单日端到端业务 wall time 不超过 60.0 秒；
4. 用户已经人工审核单日证据和机械 ETA，并明确批准继续；
5. histogram 精度门通过；
6. 正确性与回归测试通过；
7. 主 ETA 的 `eta_multiplier=1.0`；
8. 人工批准最大墙钟、内存、output、scratch 预算；
9. 机械外推在批准预算内；
10. 服务器无重任务、checkout clean 且为 EXPECTED_REVISION；
11. 14 组 estimator 和所有未批准默认值已列明；
12. full-run launcher、watchdog、resume、证据路径已核对。

任一项不满足就停在 full-run 前。人工批准必须是单日达标报告之后的新指令，不得从更早的授权推断。full-run 一旦获批启动，不因后来 ETA 更新或短期日志停顿自动终止，只按 guard、OOM、非零退出或长期无真实进度判失败。

## 14. Task 11：全时期运行与恢复

范围固定 2024-01-02 至 2026-06-30，业务命令与单日相同，只改日期并启用 `--resume`。仍使用 `run_guarded.py`、`100G`、`heavy_task` 锁和真实 progress path。

失败后保留原 output/scratch/log/guard/result；本地修复、测试、commit、push，部署新 revision，再由 receipt identity 自动决定复用/重算日期。生成 reuse manifest，不删除旧证据。

全时期路径：

```text
output:  /home/wenjie/hdd-store/outputs/sirui/calibration/<RUN_ID>
scratch: /home/wenjie/hdd-store/scratch/sirui/calibration/<RUN_ID>
```

`formal-results` 只在全部验收通过后创建易读符号链接，不直接写结果；已有同名且目标不同则停止，不覆盖。

## 15. Task 12：业务正确性、bundle 和证据

完整性：

- 日期/交易日历/universe 完整；
- receipt 唯一、hash 可重算；
- 14 组参数齐全、无非有限数；
- CDF 单调、端点、零值、同值同秩正确；
- `beta/alpha/tau` 在 `[0,1]`，零证据不 active；
- bundle canonical hash 可重算。

业务性质：

- f16 同时命中保留全部输出；
- f40/f42 一对一、未匹配、tie-break 与参考求解一致；
- 同组复制 scorer 不改变 L2；
- noisy-OR 单调，单族证据时 union 等于该族；
- R 族完整 29 成员；
- p34/p35 联合掩码不产生缺失侧假极值；
- 2024、2025、2026H1 分段 coverage、分布和成员支配均报告。

证据哈希：

```bash
EVIDENCE_FILES=(
  "<RUN_ROOT>/launcher.sh"
  "<RUN_ROOT>/guard_manifest.json"
  "<RESULT_JSON>"
  "<RUN_ROOT>/calibration_bundle.json"
  "<RUN_ROOT>/correctness-report.json"
)

# comparison JSON 或 evidence.tar.gz 确实存在时才加入。
mkdir -p "<RUN_ROOT>/evidence"
for f in "${EVIDENCE_FILES[@]}"; do test -f "$f"; done
sha256sum "${EVIDENCE_FILES[@]}" > "<RUN_ROOT>/evidence/SHA256SUMS"
sha256sum --check "<RUN_ROOT>/evidence/SHA256SUMS"
```

SHA-256 只证明文件未改动，不代替业务正确性。

最后确认 launcher/任务退出；服务器 clean 且仍为业务 revision；本地任务改动已 commit/push；原有无关修改保持；output、scratch、comparison、launcher、guard、result、bundle、SHA256SUMS 均保留。

## 16. 最终汇报九部分

1. 业务运行 revision；
2. 当前服务器 HEAD 和 clean 证据；
3. 当前本地 HEAD、push 状态、原有无关修改；
4. 正确性证据；
5. 实测性能；
6. 未执行或证据不足项；
7. 机械外推、公式、metadata、`eta_multiplier=1.0`；
8. 未经人工批准的默认值；
9. 所有 output/scratch/log/guard/result/bundle/comparison/formal-results/SHA256SUMS 路径。

## 17. 完成定义

执行过程必须先完成一个独立里程碑：最终单日端到端业务 wall time 不超过 60.0 秒、证据包和机械 ETA 已提交，并已停止等待人工审核。只有用户在该里程碑之后明确批准，才继续全时期。最终完成仍要求 14 组参数全部来自正式真实范围、没有合成数据或收益标签、L2 bundle 为完整 29 元 R 族的依赖修正 noisy-OR、full-run 成功且 guard 无 OOM/非零退出、所有 hash 可重算，并按九部分汇报。
