# 深市老因子六核分组定标 v1 计算 Implementation Plan

**Goal：** 按 [六核分组定标规格 v1](../reports/2026-10/2026-10-09-grouped-kernel-calibration-spec.md) 和配置 [`grouped_kernel_calibration_szse_v1.yaml`](../因子/algobench/configs/grouped_kernel_calibration_szse_v1.yaml)，在 wangly 上用已封存的 601 日预检面板计算参数包 `grouped_kernel_scales_szse_v1`，完成验收并封存。

**Architecture：** 新模块读取配置和面板：全样本拟合三个预测模型 → 计算股票层和市场层边界 → 逐日归档到单元 → 用分层中位数估计单元中心与三级回退中心 → 解析每个股票日实际使用的参数 → 输出参数包、验收表和报告。边界、归档和分层中位数复用预检模块中已测试的函数。整个任务只读面板和预检结果表，不访问 L2、Doris 或米筐。

**Tech Stack：** Python 3.14.4、pandas、NumPy、PyArrow、scikit-learn（`QuantileRegressor`，`highs-ipm`）、PyYAML、pytest、`scripts/run_guarded.py`。

---

## 1. 依据与范围

- 所有科学设定以配置文件为准，规格文档解释其含义。本任务不修改规格和配置。实现中发现规格无法执行或存在歧义时，停下来说明，等研究者决定。
- 本任务只计算六个核尺度的参数包。不计算因子，不改 `formal_engine`，不处理结构参数，不评价核权重变化。
- 结果不用于重新选择档数。验收不通过时报告原因，不调整设定后重算。

## 2. 输入与运行环境

| 项目 | 规定 |
|---|---|
| 面板 | `<PRECHECK_RUN_ROOT>/panel/precheck_panel.parquet`，使用前核对 SHA-256 `1c1700c3…9ee9e` 和行数 1,719,612 |
| 预检结果表 | `<PRECHECK_RUN_ROOT>/tables/group_support.parquet`、`daily_centers.parquet`、`predictions.parquet`，只用于验收对照 |
| 预检运行目录 | `/home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z`，已封存，只读，不写入任何文件 |
| 新运行目录 | `RUN_ROOT=/home/wangly/hdd-store/outputs/sirui/published/grouped-kernel-calibration/<RUN_ID>`；`RUN_ID` 建议为 `szse-v1-<短 revision>-<UTC 时间戳>` |
| scratch | `$SIRUI_SCRATCH_ROOT/grouped-kernel-calibration/<RUN_ID>`，在 `run_manifest.json` 记录用途和保留条件 |
| 正式结果入口 | `formal-results/grouped-kernel-scales-szse-v1 -> RUN_ROOT`，只放符号链接 |

服务器操作按仓库根目录 [`AGENT.md`](../AGENT.md) 执行，包括交易日 08:50–09:35 不启动计算、guard 使用 100G 内存上限、`heavy_task` 锁和 watchdog、检出更新用 `git fetch` 加 `git merge --ff-only <目标SHA>`。launcher、监控、证据哈希和汇报格式按 [`docs/prompts/wangly-compute-task.md`](../docs/prompts/wangly-compute-task.md)。本任务不查询 Doris。每个阶段启动前估算结束时间，可能跨入交易时段时，等 09:35 以后再启动。

仓库里有其他任务的未提交修改；只暂存本任务的文件，用 `git commit -- <paths>` 提交，推送前核对 `HEAD..origin/main`。

## 3. 产物合同

`RUN_ROOT` 至少包含：

```text
launcher.sh  launcher.log  launcher.pid  formal.log  guard_manifest.json
run_manifest.json            # 配置哈希、面板哈希、科学版本、执行版本、阶段命令与耗时
progress.json
pack/grouped_kernel_scales_szse_v1.json      # 参数包清单：哈希、版本、特征定义、模型系数、全部边界、回退规则
pack/cells.parquet  pack/cells.csv           # 单元参数表与三级回退中心
pack/fallback_usage.csv                      # 每核每级回退的股票日数与原因
models/coefficients.csv                      # 全样本原始尺度系数、标准化参数、拟合耗时
models/coefficients_vs_precheck.csv          # 与预检 5 折系数均值的差异
acceptance/shared_centers.csv
acceptance/stock_only_vs_precheck.csv
acceptance/assignment_change_vs_precheck.csv # 有模型方案的档位变化占比
acceptance/conservation.json
acceptance/support.csv
acceptance/tracking_error.csv
acceptance/annual_centers.csv
RESULT.json
evidence/SHA256SUMS
SEALED.json
```

`cells` 每行字段：`kernel, level, stock_bucket, market_bucket, m, theta, days, stock_days, stocks_per_day_median, stocks_per_day_min, positive_pairs, center_2024, center_2025, center_2026h1`。`level` 取 `cell`、`stock_only`、`market_only`、`shared`。不含市场层的核，`cell` 与 `stock_only` 相同，`market_only` 与 `shared` 相同，仍各写一行。

## 4. 实施任务

### Task 1：计算模块与测试（本地）

**Files：**

- Create：`因子/algobench/src/algobench/grouped_kernel_calibration.py`
- Create：`因子/algobench/tests/test_grouped_kernel_calibration.py`

模块至少包括：

1. `load_config`：读取配置并校验结构；日期文件和预检配置的哈希必须与配置一致。
2. `fit_full_model`：按配置 `models.fit` 全样本拟合，返回原始尺度系数和标准化参数；`predict` 用原始尺度系数计算预测值。
3. `stock_layer_values`：按核返回股票层特征，可能是面板列，也可能是模型预测值。
4. 边界与归档：直接调用 `algobench.grouped_calibration_precheck` 的 `BucketBoundaryCache`（或 `bucket_boundaries`）和 `assign_buckets`。股票层边界在该特征有限的全部股票日上计算，不论该核的中位数是否缺失；模型方案用全部特征齐全股票日的预测值。这与预检的做法相同，A3 的逐值相等依赖这一点。市场层在每日一个值的序列上计算，权重按交易日均等。
5. `level_centers`：用预检的 `hierarchical_centers(..., leave_one=False)` 估计四级中心，并统计支持量和分年中心。
6. `resolve_parameters`：为每个股票日确定实际使用的级别和 θ，规则见配置 `fallback`。
7. `tracking_error`：对正值股票日计算 |log 所用中心 − log 当日中位数|，先按股票取均值，再按股票等权汇总。

测试至少覆盖：

- 原始尺度系数的预测值与“标准化后拟合再预测”的结果在 1e-9 内一致；
- 边界与归档在相同输入上与预检函数逐值相同，包括等于边界归低档和重复边界合并；
- 市场层 2 档边界等于 4 档的中间边界；
- 四级回退：特征缺失、市场变量缺失、整段无样本的单元，各自落到配置规定的级别；
- 计数守恒：每个股票日恰好使用一个级别；
- 分层中位数在偶数样本和半整数中心上与手算一致；
- 配置哈希不符时报错。

本地用 `python scripts/run_windows_pytest.py --log <唯一日志路径> --timeout 300 -- 因子/algobench/tests/test_grouped_kernel_calibration.py -v --tb=short` 运行，通过后提交、推送。

### Task 2：运行脚本与端到端测试（本地）

**Files：**

- Create：`scripts/run_grouped_kernel_calibration.py`
- Modify：`因子/algobench/tests/test_grouped_kernel_calibration.py`（加入合成面板和合成预检表的端到端测试）

脚本参数：`--config`、`--precheck-run-root`、`--output-root`、`--expected-revision`、`--progress-path`，以及只用于金丝雀的 `--dates`（限定日期子集）。执行顺序：

1. 校验执行版本、配置哈希、面板哈希和行数；`--dates` 存在时只取这些日期，并在 `RESULT.json` 标记 `canary=true`；
2. 拟合三个模型，可以并行，每个模型单独记录耗时和内存；
3. 计算边界与归档、四级中心、参数解析；
4. 生成第 3 节的全部文件；
5. 执行第 5 节验收；只有关键项全部通过，`RESULT.json` 才写 `status=complete`。

端到端测试检查所有输出文件和字段存在，验收逻辑能识别人为制造的不一致（例如修改一个预检中心后，第 2 项验收必须失败）。通过后提交、推送，记录 `EXPECTED_REVISION`。

### Task 3：服务器准备与金丝雀

1. 按 `AGENT.md` 把 wangly 检出快进到 `EXPECTED_REVISION`，核对工作区干净、没有进程依赖该检出、没有其他重任务。
2. 核对面板哈希与行数，核对预检运行目录存在且 `SEALED.json` 完整。
3. **金丝雀：** 用 `--dates 2024-12-30 2025-04-02` 在 guard 下跑通全流程，检查所有输出文件生成、计数守恒成立、验收逻辑执行完毕。两天样本的数值不作科学解读，金丝雀输出放在 `RUN_ROOT/canary/`。
4. **计时：** 在 guard 下单独对全部 601 日拟合一次 `activity_slim`，记录墙钟和峰值内存。单个模型超过 60 分钟时停下来报告，不得改为抽样、不得换求解器、不得改变特征。

### Task 4：全量计算

1. 计时通过后，用同一 revision 在 guard 下运行全量（不带 `--dates`）。guard 参数：`--memory-max 100G`、`--lock-name heavy_task`、`--watchdog-timeout 7200`、`--watchdog-check-interval 30`、`--watchdog-cpu-progress`，watchdog 路径指向 `progress.json`。
2. 运行中每 30–50 秒用短 SSH 检查 PID、CPU/RSS、日志、guard 和 `progress.json`。OOM、watchdog 触发或非零退出时停止并报告，不自动重试，不提高资源值。
3. 完成后核对 `RESULT.json`、guard 退出码、OOM 事件和资源峰值；生成 `evidence/SHA256SUMS`（至少包括 launcher、guard manifest、`RESULT.json`、`run_manifest.json`、`pack/` 全部文件、`acceptance/` 全部文件），执行 `sha256sum --check`，写 `SEALED.json`，之后不再修改 `RUN_ROOT`。

### Task 5：回传与报告

1. 把 `pack/`、`models/`、`acceptance/`、`RESULT.json`、`run_manifest.json` 和 `evidence/SHA256SUMS` 复制到本地 `reports/2026-10/<日期>-grouped-kernel-calibration-v1-evidence/`，核对哈希。这些是汇总后的参数和统计，不包括面板或逐股票日数据；面板只记录服务器路径和哈希。
2. 写 `reports/2026-10/<日期>-grouped-kernel-calibration-v1.md`：开头写明参数包位置、版本和验收结论；随后按第 5 节逐项列出结果，并附六个核的单元 θ 表。报告只陈述结果，不改规格，不提出新的档数。
3. 证据与报告作为一个 commit 提交、推送。

## 5. 验收

| 编号 | 检查 | 要求 | 不满足时 |
|---|---|---|---|
| A1 | 输入身份 | 配置、日期文件、预检配置、面板哈希与行数全部一致 | 停止 |
| A2 | 深市共用中心 | 等于配置 `acceptance.shared_centers`：1.34、17180.0、0.07410797215372183、4.0、3.0、2.0 | 停止并报告，说明可能有代码或输入漂移 |
| A3 | 无模型方案 | 序号、数量、marketability 的只分股票层中心与预检 `group_support` 中对应方案逐值相等 | 停止并报告 |
| A4 | 计数守恒 | 每个股票日恰好使用一个级别；各级股票日数之和等于面板行数 | 停止 |
| A5 | 市场边界嵌套 | 2 档边界等于 4 档的中间边界 | 停止 |
| A6 | 有模型方案对照 | 报告档位变化占比、只分股票层中心与预检的差异、系数与 5 折均值的差异 | 只报告，不作为失败条件 |
| A7 | 支持量 | 列出全部单元，标出每天股票数最小值低于 5 的单元 | 只报告，不剔除 |
| A8 | 逐日跟踪误差 | 六核各报告共用、只分股票层、只分市场层、完整方案四种情况 | 只报告 |
| A9 | 运行 | guard 退出码 0，无 OOM、无 watchdog 终止；launcher 与子进程均已退出 | 按失败处理 |

A1–A5 和 A9 全部通过，`RESULT.json` 才能写 `status=complete`。

## 6. 汇报要求

按 `docs/prompts/wangly-compute-task.md` 的十项汇报，并分别写明本地提交、GitHub 推送、服务器同步、业务运行四项状态。另外单列：

- A2、A3 的逐项对照结果；
- 三个模型的全样本系数、拟合耗时，以及与预检 5 折均值的差异；
- 有模型方案的档位变化占比；
- 低支持单元清单；
- 四种情况的逐日跟踪误差；
- 计划没有写明、由执行者选定的全部默认值。

结果不同步到 wenjie，不执行跨账户同步。
