# 24 个撤单相位因子的单日性能门禁与 2026H1 评价实施计划

## 1. 目标

本任务只计算已经登记的 24 个 `cph` 因子列，不计算旧的 `f` 因子，也不要求复用旧因子完整计算链。新链路只要同时满足以下两点即可：

1. 因子值严格等同于当前 `cancel_phase_factors.py` 的正式定义；
2. 最终评价文件与旧因子评价的字段、统计口径和缺失值规则兼容，之后能够和全部因子的评价结果直接纵向合并。

任务分成两个物理上独立的阶段：

- 阶段 A：在公司服务器上计算固定单日、全深市股票的 24 个 `cph` 因子，验证业务正确性并测量端到端因子计算耗时。只有耗时不超过 60 秒才通过性能门禁。
- 阶段 B：阶段 A 通过后仍然停止。只有收到人工明确批准，才在同一套合同下计算完整 2026H1 并生成因子评价结果。

禁止把两个阶段写进同一个 launcher，也禁止阶段 A 成功后自动启动阶段 B。

## 2. 已冻结范围

### 2.1 因子范围

- 只输出 `cancel_phase_registry.py` 展开的 24 个正式列。
- 因子族固定为 `cph01`—`cph07`，列名和展开顺序沿用现有 registry。
- 不输出 515 个旧正式因子、5 个旧诊断列或任何 `f...` 列。
- 支持统计单独写入 diagnostics/coverage 文件，不得混入 24 列正式因子矩阵。
- 不在本任务里调参、改周期、改带宽、改年龄带、改方向定义或增加新因子。

### 2.2 数据与标签范围

- 因子输入窗口固定为深市逐笔数据 `[09:30:00, 09:35:00)`。
- 单日门禁日期固定为 `2026-06-30`，股票范围为当天完整、合资格的深市股票集合，不得抽样。
- 完整评价区间固定为 `2026-01-05` 至 `2026-06-30`。
- 2026H1 的交易日清单必须来自已接受的 L1 交易日合同；预期为 116 日。运行前必须把日期清单和哈希写入 manifest，并断言首日、末日和日数。
- `2026-03-23` 至 `2026-03-27` 正常纳入，不做排除、降权或特殊处理。
- 标签继续使用旧因子评价采用的 `ret_intraday_vwap_0944_0945_from_d1_0935_last`，并沿用其可用性、对齐和缺失值规则。
- 因子计算不能读取标签或 09:35 之后的信息。标签只在因子面板完成后参与评价。

### 2.3 研究解释边界

这次 2026H1 评价属于小规模有效性筛查，不应表述为盲样本或最终样本外确认。相位周期、核带宽和方法设计曾参考截至 2026H1 的材料，因此结果只能说明这些冻结定义在该区间内的表现，不能单独证明可交易性或未来收益。

## 3. 成功标准

### 3.1 单日业务正确性

单日任务必须同时满足：

- 输出恰好包含 `date`、`code` 和 24 个 registry 列，且无额外旧因子列；
- `(date, code)` 唯一，股票集合与当日合资格 universe 一致；
- 列顺序、registry 哈希、代码 revision、日期、输入身份和配置哈希均写入 manifest；
- 因子核心调用仍是 `build_cancel_phase_event_table` 与 `compute_cancel_phase_bank`，不得另写一套近似公式；
- 用固定合成订单流对照 phase-only 入口与 `compute_cancel_phase_bank` 核心函数；有限值必须在约定浮点容差内一致，`NaN` 位置必须完全一致。真实数据门禁不为此额外计算旧因子；
- diagnostics 能解释缺失值，包括撤单事件数、合资格订单数、有效配对权重、有效样本量、非空相位格和非空周期数；
- result JSON、guard exit code、OOM 状态、输出清单和 scratch 完整性全部通过。

### 3.2 单日性能门禁

门禁测量范围固定为：读取单日真实 L2 输入、标准化、构建最小必要订单生命周期、提取撤单相位事件、计算 24 列、原子写出因子块和运行 telemetry。部署、环境准备、标签构建、IC 评价、notebook 和报告生成不计入 60 秒。

正式判定使用 `run_guarded.py` 记录的被守护业务命令 wall time：

- `wall_seconds <= 60.000`：性能通过；完成正确性验收后停止，等待人工批准。
- `wall_seconds > 60.000`：性能不通过；保留本次全部输出与证据，进入优化循环。
- watchdog、OOM、非零退出、输出不完整或合同不一致：本次失败，不得以局部阶段计时宣称通过。

watchdog timeout 应明显高于 60 秒，例如 15 分钟。其作用是识别卡死，不是在第 60 秒杀掉任务；慢任务需要完整结束，才能得到可诊断的分阶段耗时。

每次正式尝试必须使用新的空白 `RUN_ROOT` 和 `SCRATCH_ROOT`，关闭 resume 和结果缓存。可以复用只读源数据及其正常系统缓存，但不得把前次生成的因子块当成本次计算结果。连续尝试必须使用同一日期、同一 universe 合同、同一资源配置和同一 measurement boundary。

### 3.3 2026H1 评价兼容性

主评价结果沿用旧因子口径：

- 每日横截面 Pearson IC；
- 每日横截面 Spearman Rank IC；
- `IC`：期间每日 Pearson IC 的算术平均；
- `Rank_IC`：期间每日 Rank IC 的算术平均；
- `ICIR`：每日 Rank IC 均值除以其样本标准差，不年化；
- 每日有效股票数少于 30 时，该日该因子不进入有效统计；
- 相关计算按成对非缺失样本处理，不用 0 填充因子或标签；
- 主输出至少提供 `2026H1`，并额外提供 `2026Q1`、`2026Q2` 和逐月稳定性切片；
- 不根据本次结果自动保留、删除、改名或改公式。因子去留由人工决定。

`daily_ic.parquet/csv` 和 `period_summary.parquet/csv` 的列名、含义、排序和数据类型必须与旧评价脚本兼容。允许新增 coverage、相关性和稳定性文件，但不得改变这两个主文件的合同。

`daily_ic` 精确保留以下字段：

```text
date, label, record_id, short_alias, formal_column, aggregation,
factor_count, n, pearson_ic, rank_ic
```

`period_summary` 精确保留以下字段：

```text
period, period_start, period_end, label, record_id, short_alias,
formal_column, aggregation, IC, Rank_IC, ICIR, mean_pearson,
mean_rank_ic, icir_raw, std_rank_ic, n_days, pearson_n_days,
sample_count, factor_observations, coverage, pos_share, t_naive,
t_nw_lag1
```

## 4. 实现设计

### 4.1 独立的 phase-only 计算入口

新增一个轻量入口，只装载 24 个 `cph` 定义和它们的最小依赖，不经过旧因子的候选对、响应 scorer 或 520 列完整 bank。

计算路径为：

```text
单日深市 L2
  -> 09:30—09:35 标准化事件
  -> 最小订单生命周期状态
  -> 一次撤单相位事件表
  -> 共享充分统计/FFT
  -> 24 个 cph 列
  -> 单日原子提交
```

实现必须保留以下性能不变量：

- 每个股票日只构建一次撤单相位事件表；
- 同一周期和核参数共享排序、分桶、Fourier 变换和充分统计；
- 不构造永久性的“订单数 × 相位格数”稠密张量；
- 不出现撤单事件两两枚举的 `O(n²)` 路径；
- 不使用 pandas 逐行循环；
- 外层已并行处理股票时，内部不得再启动嵌套进程池；
- 24 列必须来自同一次 `compute_cancel_phase_bank` 调用。

如果 `formal_engine.py` 中存在 phase 所需而旧因子不需要的公共生命周期逻辑，应提取为小型共享函数；不要复制一份生命周期语义。旧完整 bank 继续调用同一函数，保证将来全因子合并时值定义一致。

### 4.2 独立的 24 列 registry 合同

新增 phase-only 运行合同，但不复制因子数学定义。合同从 `cancel_phase_registry.py` 取得正式列清单，并冻结：

- 24 个列名和顺序；
- family/period/kernel/denominator 参数；
- 因子窗口与年龄带；
- registry 内容哈希；
- 核实现版本。

现有 520 列 overlay 保持可用，phase-only 合同与它对 24 个 `cph` 列的展开必须逐列相等。这样本次结果可单独计算，将来又可无歧义并入完整 bank。

### 4.3 单日分片和可恢复性

每个交易日写一个不可变日分片。写入过程使用临时文件加原子 rename；只有数据文件、manifest、diagnostics 和完成标记全部成功后，日期才算完成。

日分片 manifest 至少包含：

- business revision；
- registry 和配置哈希；
- 日期及 universe 哈希；
- 输入文件身份、大小和可用的内容/元数据哈希；
- 24 列清单；
- 股票数、行数、缺失率；
- 开始/结束时间和各阶段耗时；
- 输出文件大小与 SHA-256；
- 完成状态。

2026H1 失败恢复时，只可复用 revision、registry、配置、输入和 universe 指纹全部一致、且完成标记有效的日分片。正在写、缺文件或指纹不一致的分片不得复用。复用情况必须列入 result JSON，不能把复用日的耗时算作新计算耗时。

### 4.4 分阶段计时

业务程序使用单调时钟记录并输出以下阶段：

1. source discovery/read；
2. event canonicalization/window filter；
3. lifecycle construction；
4. phase event-table extraction；
5. 24-factor shared computation；
6. serialization/atomic commit；
7. total business wall time。

阶段计时用于定位瓶颈，60 秒门禁仍只看 guard 所包围的完整业务命令 wall time。result builder 应同时记录 guard wall time和程序内部 total，检查二者量级一致，并明确任何包装开销。

### 4.5 评价与补充诊断

评价逻辑直接复用 `algobench.interday_count_comparison` 中现有的 `daily_cross_sectional_ics` 和 `summarise_daily_ics`。旧评价脚本已经调用这两个共享函数，新入口也调用同一实现，避免出现“名字相同、算法不同”的两套评价。

除兼容主结果外，生成以下独立文件帮助人工判断：

- 每日/每因子覆盖率、有限值比例和横截面标准差；
- 每日撤单事件、合资格订单、有效配对、`n_eff`、非空 phase bins/cycles；
- 24 因子的相关矩阵、特征值和有效秩；
- Q1、Q2 和逐月的方向一致性；
- 等权分组的 top-minus-bottom 毛收益及朴素 t 值，清楚标注未计交易成本；
- constant、全空、近乎全空、重复列和数值异常清单。

这些都是观察性评价，不能写成因果 A/B，也不自动给出“上线”结论。

## 5. 具体实施任务

### Task 1：记录本地基线，建立 phase-only 运行合同

**文件**

- Create: `PLAN/factor_preregister_intraday_open5m_cancel_phase_only_v1.yaml`
- Modify: `因子/algobench/src/algobench/cancel_phase_registry.py`
- Modify: `因子/algobench/src/algobench/formal_preregister_loader.py`
- Modify: `因子/algobench/tests/test_open5m_proxy_registry.py`

**步骤**

1. 在任何修改前记录本地原仓库的 HEAD、branch 和 `git status --short`。
2. 保存基线状态到任务笔记或提交说明素材中，明确哪些修改与本任务无关。
3. 新增只含 24 个 `cph` 的运行合同；数学定义仍从 `cancel_phase_registry.py` 生成。
4. 增加合同校验：24 列唯一、顺序固定、全部以 `cph` 开头、与现有 overlay 中的 24 列完全一致。
5. 不修改、不暂存、不覆盖本地已有的无关文件。

**测试**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_open5m_proxy_registry.py' -q
```

### Task 2：实现 phase-only 股票日计算 API

**文件**

- Create: `因子/algobench/src/algobench/cancel_phase_panel.py`
- Modify: `因子/algobench/src/algobench/cancel_phase_factors.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Create: `因子/algobench/tests/test_cancel_phase_panel.py`
- Modify: `因子/algobench/tests/test_cancel_phase_factors.py`
- Modify: `因子/algobench/tests/test_formal_engine.py`

**步骤**

1. 提取 phase 与完整 bank 共用的最小生命周期/事件表构建函数。
2. 新入口只计算 registry 指定的 24 列，并同时返回结构化 diagnostics。
3. 在合成订单流上覆盖：无撤单、单撤单、跨周期复现、同订单拆包、跨订单、边界时刻和 off-grid 事件。
4. 对照完整 bank 的 phase 列，验证有限值、`NaN` 和列顺序完全一致。
5. 增加结构性性能测试，阻止重复事件表构建、逐事件二重循环和旧 scorer 依赖回流。

**测试**

```powershell
& 'D:\miniconda\python.exe' -m pytest `
  '因子/algobench/tests/test_cancel_phase_factors.py' `
  '因子/algobench/tests/test_cancel_phase_panel.py' `
  '因子/algobench/tests/test_formal_engine.py' -q
```

### Task 3：实现单日/区间生产器和原子分片

**文件**

- Create: `scripts/run_open5m_cancel_phase_panel.py`
- Create: `因子/algobench/tests/test_run_open5m_cancel_phase_panel.py`
- Create: `因子/algobench/configs/open5m_cancel_phase_2026h1_v1.yaml`

**步骤**

1. CLI 接受显式日期范围、output、scratch、registry、revision 和 worker 数。
2. 增加 `--benchmark-single-day` 模式：只允许精确一天、关闭 resume、拒绝已存在的非空目标目录。
3. 增加 `--resume-compatible-days` 模式：只供人工批准后的 H1 阶段使用。
4. 输出日分片、manifest、diagnostics、进度文件和机器可读 telemetry。
5. 每完成一只股票更新轻量进度计数；避免为了 watchdog 频繁重写大文件。
6. 配置中明确写入 24 列、`2026-06-30`、H1 日期边界、包含所有 116 日、标签合同和 60 秒门槛。

**测试**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_run_open5m_cancel_phase_panel.py' -q
```

测试只使用合成小数据，不在本地运行真实全市场数据。

### Task 4：实现兼容评价器

**文件**

- Create: `scripts/evaluate_open5m_cancel_phase_2026h1.py`
- Create: `因子/algobench/tests/test_evaluate_open5m_cancel_phase_2026h1.py`

**步骤**

1. 新评价器直接调用现有共享 IC 函数，不复制统计公式。
2. 新评价器只接受 phase-only 合同的 24 列，拒绝列缺失、额外正式列和顺序漂移。
3. 生成兼容的 `daily_ic`、`period_summary` 以及独立 coverage/stability/redundancy 文件。
4. 测试同一小面板经共享函数和新入口得到逐值相同、字段相同、顺序相同的主结果。
5. 明确最小横截面样本数、样本标准差 `ddof`、常数列、成对缺失和排序并列的处理。

**测试**

```powershell
& 'D:\miniconda\python.exe' -m pytest `
  '因子/algobench/tests/test_evaluate_open5m_count_proxy_bank.py' `
  '因子/algobench/tests/test_evaluate_open5m_cancel_phase_2026h1.py' -q
```

### Task 5：实现结果合同、notebook 和人工报告

**文件**

- Create: `scripts/build_open5m_cancel_phase_result.py`
- Modify: `scripts/build_open5m_count_proxy_notebooks.py`
- Create: `scripts/build_open5m_cancel_phase_report.py`
- Create: `因子/algobench/tests/test_build_open5m_cancel_phase_result.py`
- Modify: `因子/algobench/tests/test_build_open5m_count_proxy_notebooks.py`

**步骤**

1. result builder 校验 revision、guard、OOM、日期覆盖、universe、24 列、输出哈希和 scratch orphan。
2. notebook builder 增加显式 factor-kind/registry 过滤，生成 24 份 `cph` notebook，不为旧因子生成 notebook。
3. 报告同时展示总体、Q1/Q2、逐月、覆盖率、分组收益和因子冗余。
4. 单日结果 JSON 与 H1 结果 JSON 使用不同 schema/name，防止把性能门禁误当成 H1 评价完成。
5. 报告必须标明研究期边界，不能把机械相关写成因果结论。

### Task 6：实现服务器 launcher，硬隔离两个阶段

**文件**

- Create: `scripts/render_open5m_cancel_phase_launcher.py`
- Create: `scripts/run_open5m_cancel_phase_server_task.sh`
- Create: `因子/algobench/tests/test_open5m_cancel_phase_server_task.py`
- Test: `因子/algobench/tests/test_server_environment_contract.py`

**步骤**

1. launcher renderer 只接受 `single_day_benchmark` 或 `h1_evaluation`，两种模式生成不同脚本。
2. `single_day_benchmark` 固定日期 `2026-06-30`，强制 fresh roots、禁用 resume，并只生成因子和门禁 result。
3. `h1_evaluation` 固定完整 116 日，启动前要求一个单独的人工批准 token/file；该 token 不能由单日脚本自动创建。
4. 两种模式都调用 `scripts/run_guarded.py`，`--memory-max 100G` 保持不变。
5. launcher 永久保存在各自 `RUN_ROOT/launcher.sh`，使用 nohup 启动并写 PID。
6. 在测试中解析 launcher，断言 H1 命令绝不出现在单日 launcher 中。
7. launcher 必须使用 `scripts/server-env.sh` 已激活的 Python，不得调用系统 Python，也不得在任务启动时运行 `pip install`。
8. 环境安装脚本的测试必须断言唯一允许的包索引为 `https://pypi.tuna.tsinghua.edu.cn/simple`，并拒绝额外 index、PyPI 官方源和 PyTorch 官方下载源。

**重任务模板**

```bash
python scripts/run_guarded.py \
  --name "<RUN_ID>" \
  --memory-max 100G \
  --manifest-out "<RUN_ROOT>/guard_manifest.json" \
  --log "<RUN_ROOT>/formal.log" \
  --lock-name heavy_task \
  --watchdog-timeout "<TIMEOUT>" \
  --watchdog-check-interval 30 \
  --watchdog-path "<PROGRESS_PATH>" \
  --watchdog-cpu-progress \
  -- <BUSINESS_COMMAND>
```

```bash
nohup bash "<RUN_ROOT>/launcher.sh" \
  > "<RUN_ROOT>/launcher.log" 2>&1 < /dev/null &
printf '%s\n' "$!" > "<RUN_ROOT>/launcher.pid"
```

### Task 7：完成本地验证、提交和推送

**步骤**

1. 运行本任务相关测试及受影响的旧评价/正式引擎回归测试。
2. 运行静态合同检查，确认 phase-only 路径没有装载旧因子 bank。
3. 查看 `git diff --check` 和精确 diff，只暂存本任务文件。
4. 在本地 `main` 提交并 push；不在服务器提交或修改代码。
5. 记录 push 后的完整 40 位 `EXPECTED_REVISION`。
6. 再次记录本地 HEAD、branch、`git status --short`，确认原有无关修改未变化。
7. 如使用额外本地 worktree，先把任务提交合并进本地 `main` 并推送，再移除该 worktree；最终不得留下临时 worktree 或仅存在于临时分支的任务提交。

不得自动 `reset`、`clean`、`stash` 或删除已有修改。若本任务文件与已有未提交修改重叠，停止并报告冲突，不覆盖用户工作。

### Task 8：服务器部署精确 revision

固定位置：

- 本地仓库：`D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research`
- SSH：`sirui-server-wangly`
- 服务器 checkout：`/home/wangly/src/sirui-quant-research`
- Python 环境：`/home/wangly/hdd-store/.venvs/sirui`
- output root：`/home/wangly/hdd-store/outputs/sirui`
- scratch root：`/home/wangly/hdd-store/scratch/sirui`
- 正式结果入口：`/home/wangly/hdd-store/outputs/sirui/formal-results`
- 可同步结果根目录：`/home/wangly/hdd-store/outputs/sirui/published`

`wangly` 没有 `wenjie` 的历史源码归档。本任务不得假设、复制或使用任何 `/home/wenjie/...` 路径。

`wangly` 的 GitHub deploy key 只保留读取权限。不得改成可写，也不得把堡垒机密钥、密码、`.mylogin.cnf` 或其他账户凭据复制到服务器。

**服务器预检**

```bash
cd /home/wangly/src/sirui-quant-research
git ls-remote --exit-code origin refs/heads/main
git status --short
```

GitHub 认证失败或服务器 checkout 不 clean 时立即停止；不得用 scp、bundle、reset、stash、clean 或手工复制绕过。

**部署**

```bash
git fetch --prune origin
git switch main
git pull --ff-only origin main
test "$(git rev-parse HEAD)" = "<EXPECTED_REVISION>"
test -z "$(git status --porcelain=v1)"
```

**环境和只读数据库预检**

```bash
source scripts/server-env.sh
test "$SIRUI_VENV" = "/home/wangly/hdd-store/.venvs/sirui"
test "$SIRUI_OUTPUT_ROOT" = "/home/wangly/hdd-store/outputs/sirui"
test "$SIRUI_SCRATCH_ROOT" = "/home/wangly/hdd-store/scratch/sirui"
test "$(python -c 'import platform; print(platform.python_version())')" = "3.14.4"
python -m pip check
timeout 15s mysql --login-path="$SIRUI_DB_LOGIN_PATH" \
  --batch --skip-column-names -e 'SELECT 1'
```

如果 Python 版本、虚拟环境或依赖审计失败，先确认服务器 checkout clean 且仍为 `EXPECTED_REVISION`，然后运行：

```bash
bash scripts/install-server-environment.sh
```

安装脚本必须只使用 `https://pypi.tuna.tsinghua.edu.cn/simple`。安装完成后重新运行全部环境和数据库预检；任务脚本不得临时安装依赖。

数据库探针失败时停止真实数据任务，并报告 `SIRUI_DB_LOGIN_PATH`/login-path 错误。不得猜测密码，也不得复制其他服务器的 `.mylogin.cnf`。

guard 启动前还要核对实际 cgroup 预检满足 `memory.high=120 GiB` 的运行合同。`--memory-max 100G` 至少预留 20 GiB；若实际合同不满足，立即停止，不自行提高资源值。

**并发重任务检查**

```bash
pgrep -af 'run_guarded.py|run_formal_panel|open5m_cancel_phase' || true
```

包含 Bash `$变量`、`$!` 或 `$(...)` 的远程多行命令必须通过 PowerShell 单引号 here-string 发送：

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
<COMMAND>
'@
$remoteScript | ssh sirui-server-wangly bash -s
```

### Task 9：执行固定单日全市场性能门禁

推荐命名：

```text
RUN_ID=open5m-cancel-phase-benchmark-20260630-<REV12>-<UTC>
RUN_ROOT=/home/wangly/hdd-store/outputs/sirui/<RUN_ID>
SCRATCH_ROOT=/home/wangly/hdd-store/scratch/sirui/<RUN_ID>
RESULT_JSON=<RUN_ROOT>/CANCEL_PHASE_BENCHMARK_RESULT.json
PROGRESS_PATH=<RUN_ROOT>/progress.json
```

启动后立即汇报 PID、RUN_ROOT、output、scratch、launcher log、formal log、guard manifest、result JSON 和运行 revision。

运行中每 30—50 秒使用短 SSH 检查：

- launcher PID 与业务子进程；
- CPU、RSS 和 elapsed time；
- `formal.log` 尾部；
- guard 状态；
- 真实 `progress.json` 和已完成股票数。

日志短时间没有新行不等于失败。只有 watchdog、OOM、非零退出或长期无 CPU/文件/进度变化才判定失败。

完成后校验业务正确性，并从 guard manifest 读取 wall time。不要使用 shell 外层人工计时、内部某一个快阶段或平均每股票时间替代正式门禁。

### Task 10：未达标时进行可审计的优化循环

若单日 wall time 超过 60 秒或业务验收失败：

1. 保留该次 `RUN_ROOT`、`SCRATCH_ROOT`、日志、result 和证据，不删除失败现场。
2. 根据分阶段 telemetry、CPU/RSS 和 profile 定位主要瓶颈。
3. 只在本地原仓库修改、测试、commit、push。
4. 得到新的精确 revision 后，按 Task 8 重新部署。
5. 使用新的 run ID 和全新 output/scratch，在同一日期、universe 和资源配置上重跑。
6. 把每次 revision、运行参数、wall time、峰值资源、正确性状态和主要阶段耗时写入 `benchmark_comparison.json`。
7. 比较只能描述观察到的差异，不宣称为严格因果 A/B。

#### 10.1 本地参考资料

性能不达标时，先阅读以下四份本地日报。它们只提供诊断思路和已经验证过的工程模式，不提供本任务的性能结论：

- `D:\MG\！Internship\BUILD\汇报\content\daily\2026-07-22.md`
- `D:\MG\！Internship\BUILD\汇报\content\daily\2026-07-29.md`
- `D:\MG\！Internship\BUILD\汇报\content\daily\2026-08-06.md`
- `D:\MG\！Internship\BUILD\汇报\content\daily\2026-09-02.md`

这些日报中的历史耗时、倍数和服务器路径不能直接外推到 24 个 `cph`。每个优化仍需在 `wangly`、本任务固定日期、完整 universe、固定资源和全新 run root 上重新测量。

#### 10.2 先按阶段计时确定瓶颈

先读取 Task 4.4 定义的 telemetry，并把 guard wall time 拆成以下几类：

1. 数据库查询与传输；
2. 解析和数值规范化；
3. 股票分组、事件排序和生命周期；
4. 撤单相位事件表；
5. 分桶、共享统计、FFT 和 24 列生成；
6. 进程调度、序列化、进度写入和结果提交。

任何优化都要对应一个可证伪假设。例如，若数据库阶段占主要时间，则减少 Python 公式耗时不会使完整任务进入 60 秒；若 CPU 利用率低且 worker 大量等待进度锁，则继续增加数值内核复杂度也解决不了问题。一次只改一类原因，并保存修改前后的阶段证据。

#### 10.3 按本任务适用性排序的优化手段

**第一组：减少数据库和解析成本**

- 把股票范围、`09:35:00` 结束边界和确实安全的过滤条件下推到数据库；订单生命周期若需要 09:30 前上下文，必须保留该上下文，不能为了速度从 09:30 硬截断。
- SQL 只读取 phase 计算、生命周期和业务校验实际使用的列。
- 根据真实数据分布把互不重叠的股票集合分片；order、trade、cancel 中确实需要的表可以并发读取，但分片并集必须恰好覆盖 universe，不能重复或漏股票。
- 查询并行数、parser 线程和 compute worker 共同服从固定 CPU 配额；禁止每条流和每个 worker 各自扩线程造成超额订阅。
- 每只股票数据准备完成后即可进入股票级计算，使数据库读取、解析和计算适度重叠，不必等全日三表全部物化。

**第二组：缩小 DataFrame 和进程通信**

- pandas 只负责边界读取、schema 检查和小结果组装；数百万行热计算使用连续的 NumPy/Numba 数值数组。
- 时间戳、方向、订单类型、通道号和订单号只转换一次；不得在 7 个 family 或 24 个列中重复 `astype`、字符串映射、排序和分组。
- 只保留实际使用的字段和紧凑整数类型，避免把宽 DataFrame 或 Python 对象反复传给 worker。
- worker 传递股票索引、数组视图或有界数值块；不得在父子进程之间反复 pickle 整张事件表。

**第三组：共享 `cph` 的公共计算**

- 强制 phase-only/evaluation 运行阶段，禁止继承通用 CLI 的训练或 `all` 默认值，避免生成旧因子、校准、placebo、候选明细或无消费者工件。
- 每个股票日只完成一次稳定事件排序、一次生命周期回放和一次 `build_cancel_phase_event_table`。
- `500ms`、`1000ms` 周期以及 heat/sharp kernel 共享可复用的相位索引、排序、分桶、Fourier 系数和充分统计。
- 24 列由一次 `compute_cancel_phase_bank` 生成；同一个 denominator、pair weight、cross-cycle 或 cross-order 中间量只计算一次。
- 先执行数学上严格等价、且已经属于冻结定义的事件资格判断，再进入昂贵分桶或 FFT；不得新增会改变候选集合的经验剪枝。
- 若某个股票日状态较大，使用有界批次和在线归约；批次大小需实测，不能把“越小越省内存”误当成“越小越快”。

**第四组：调度、热文件和写盘**

- 使用固定数量的长期股票级 worker、固定有界队列和 `worker_internal_threads=1`；优先提交重股票，减少全日尾部只剩少数重票的长尾。
- 高频 progress、锁文件和 Numba cache 使用 run 独占的本地临时目录；启动时检查其不位于 FUSE/S3FS。持久化 RUN_ROOT 只接收低频原子 checkpoint、正式结果和证据。
- 本地 hot root 用 `mktemp -d` 创建，记录在 launcher/result 中；成功和失败都按合同清理。清理前先把最终阶段计数和错误证据写入 RUN_ROOT。
- 不保存逐事件或逐配对巨型中间明细。只写 24 列股票日结果、必要 diagnostics、manifest、telemetry 和验收证据。
- 若计算确实需要磁盘中间状态，采用有界、顺序访问的本地 spool；不得在持久化网络文件系统上高频交替追加。
- 只有在 profile 证明 JIT 冷启动是显著瓶颈时才预热 Numba；预热是否计入 60 秒必须保持同一合同并在报告中说明，不能在某轮偷偷移出计时边界。

#### 10.4 不直接照搬的历史做法

- `cph` 不使用旧 Pair/Response scorer。Response tree、local-best reducer、Pair Gate、chain scorer 等优化只有在新入口意外依赖这些路径时才说明架构串线，应先移除依赖，而不是继续优化旧链。
- 不因历史日报中 GPU、CUDA 或 runtime cache 曾经有效就默认启用。只有 profile 指向相应瓶颈、当前服务器具备稳定环境、逐值等价和完整单日净收益同时通过时才能保留。
- 不通过取消本任务要求的统计、减少 24 列、减少股票或改变事件定义来获得速度。历史任务中因研究范围调整得到的降时不能记作本任务的代码优化。
- 不根据单函数 microbenchmark、前 120 秒完成股票数、轻票平均值或内部 worker-s 宣称达标。正式门禁只接受完整全市场业务命令成功退出后的 guard wall time。
- 不保留只在合成数据或单只重票上变快、却让完整日变慢的复杂索引、剪枝或微内核。

优先优化顺序为：数据库读取与解析、生命周期和事件表重复工作、相位分桶/FFT/充分统计共享、跨进程序列化、进度热文件与写盘、股票调度长尾。不能为了过 60 秒门禁而更改 24 个因子的数学定义、减少股票、跳过异常股票、复用前次因子结果或缩短输入窗口。

如果同一 revision 内增加多种实现模式用于观察性比较，各模式必须使用相同 revision、日期、universe 和资源配置，分别保存结果并生成 comparison JSON。跨 revision 的优化尝试也可放入同一比较表，但必须明确它不是受控因果 A/B。

每个候选 revision 都必须重新通过逐值等价测试。只有“正确性通过且正式 wall time ≤60 秒”的同一次运行可以成为 accepted benchmark。

如果失败前已经生成了按同一业务合同计算、且 manifest、revision、registry、输入和 universe 指纹均可验证的完整日分片，H1 阶段可以按 Task 3 的兼容性规则复用。未完成分片、缺少证据的分片和 benchmark 缓存不得冒充成功结果。

### Task 11：单日通过后的强制人工停点

accepted benchmark 完成后：

1. 确认 launcher 和重任务均已退出；
2. 生成并校验 evidence hashes；
3. 确认服务器 checkout clean 且仍在 accepted business revision；
4. 汇报单日正确性、实测性能、所有默认值与证据路径；
5. 明确写出“2026H1 尚未执行”；
6. 停止，不创建 H1 launcher，不启动 H1 命令。

人工批准必须是后续明确指令。单日 `<=60s`、用户查看报告或计划本身均不等同于批准。

### Task 12：经批准后运行完整 2026H1

收到明确批准后，先确认：

- 服务器仍是 accepted business revision 且 clean；
- 若本地/远端 HEAD 已变化，重新决定并记录用于 H1 的精确 revision；
- 116 日日期合同未变化且包含 `2026-03-23` 至 `2026-03-27`；
- 没有其他 heavy task；
- H1 output/scratch 是独立路径；
- 任何复用分片均通过兼容性指纹校验。

推荐命名：

```text
PROJECT=open5m-cancel-phase-2026h1
RUN_ID=open5m-cancel-phase-2026h1-<REV12>-<UTC>
RUN_ROOT=/home/wangly/hdd-store/outputs/sirui/published/<PROJECT>/<RUN_ID>
SCRATCH_ROOT=/home/wangly/hdd-store/scratch/sirui/<RUN_ID>
RESULT_JSON=<RUN_ROOT>/CANCEL_PHASE_2026H1_RESULT.json
```

H1 因子计算仍通过 guard/nohup 启动并按 30—50 秒节奏监控。计算完成后再运行标签对齐、评价、notebook、报告和 result builder。只有最终合同全部通过后，才在 `formal-results` 下创建指向该 published RUN_ROOT 的易读符号链接；真实计算结果不得直接写入 `formal-results`。

H1 的最终 RUN_ROOT 从一开始就位于 `published/<PROJECT>/<RUN_ID>`。运行完成、业务验收和证据哈希全部通过后写入 `RUN_SEAL.json`；完成最终 SHA-256 校验后，该 RUN_ROOT 不再修改。本任务不自动把结果同步到 `wenjie`，除非收到明确指令。

### Task 13：证据固化与最终验收

证据数组只列实际存在且属于该阶段的文件：

```bash
EVIDENCE_FILES=(
  "<RUN_ROOT>/launcher.sh"
  "<RUN_ROOT>/guard_manifest.json"
  "<RESULT_JSON>"
  # H1 成功封存时加入 <RUN_ROOT>/RUN_SEAL.json
  # 存在多次 benchmark 时加入 <BENCHMARK_COMPARISON_JSON>
  # 确实创建了 evidence.tar.gz 时再加入，不能写死文件名
)

mkdir -p "<RUN_ROOT>/evidence"
for f in "${EVIDENCE_FILES[@]}"; do test -f "$f"; done
sha256sum "${EVIDENCE_FILES[@]}" > "<RUN_ROOT>/evidence/SHA256SUMS"
sha256sum --check "<RUN_ROOT>/evidence/SHA256SUMS"
```

SHA-256 只证明文件此后未变化，不代替因子值、样本、日期、评价口径和性能门禁的业务验证。

最终检查：

- launcher 和所有重任务已退出；
- guard exit code 为 0，没有 OOM/watchdog 失败；
- 输出文件数量、行数、日期、24 列和哈希符合合同；
- scratch 不存在未登记 orphan；保留所有有效结果与失败比较现场；
- 服务器 checkout clean 且仍为本次业务 revision；
- 本地任务修改已 commit/push；
- 本地原有无关修改保持不变；
- output、scratch、launcher、guard、result JSON、comparison JSON 和 SHA256SUMS 均未删除。
- H1 成功 RUN_ROOT 位于 `published/<PROJECT>/<RUN_ID>`，已写 `RUN_SEAL.json`，最终哈希校验后没有继续修改；
- 不执行跨账户同步，只记录结果是否仍待同步到 `wenjie`。

## 6. 必须生成的结果文件

### 6.1 单日阶段

- 24 列单日因子分片；
- phase diagnostics/coverage；
- day manifest 与 telemetry；
- `CANCEL_PHASE_BENCHMARK_RESULT.json`；
- `guard_manifest.json`；
- `launcher.sh`、`launcher.log`、`formal.log`、`launcher.pid`；
- 有多次尝试时的 `benchmark_comparison.json`；
- `evidence/SHA256SUMS`。

### 6.2 2026H1 阶段

- 116 个兼容日分片及总 manifest；
- `daily_ic.parquet` 与 `daily_ic.csv`；
- `period_summary.parquet` 与 `period_summary.csv`；
- coverage、stability、redundancy、decile spread 等补充文件；
- 24 个因子 notebook；
- 人工可读评价报告；
- `CANCEL_PHASE_2026H1_RESULT.json`；
- launcher、guard、日志、证据哈希；
- `RUN_SEAL.json`；
- `formal-results` 下指向成功 RUN_ROOT 的易读符号链接。

## 7. 汇报格式

每个阶段的汇报必须分开写清：

1. **业务运行 revision**：真正生成结果的 40 位 commit；
2. **当前 `wangly` 服务器 HEAD**：汇报时服务器 checkout 的 revision 与 clean 状态；
3. **当前本地 HEAD**：汇报时本地 revision、branch 与原有无关修改状态；
4. **正确性证据**：24 列合同、逐值对照、日期/universe、标签对齐、guard/OOM、文件完整性；
5. **实测性能**：正式 wall time、各阶段耗时、CPU/RSS 峰值和门禁结论；
6. **未执行或证据不足项**：尤其在单日阶段明确 H1 未执行；
7. **机械外推**：如展示 `单日耗时 × 116`，必须单列并注明它不是 H1 预计完成时间，也不是通过条件；
8. **未经人工批准的默认值**：worker 数、并行策略、watchdog timeout、分片大小等逐项列出；
9. **所有结果和证据路径**：output、scratch、published RUN_ROOT、formal-results symlink、launcher/formal log、guard、result、comparison 和 SHA256SUMS；
10. **封存与同步状态**：`RUN_SEAL.json` 是否已生成、published RUN_ROOT 是否已停止修改、是否仍待同步到 `wenjie`。

单日门禁通过只证明固定环境下该日全市场的计算速度达标。它不证明 116 日总耗时一定是单日耗时的线性倍数；H1 的 I/O、数据量差异、恢复开销和资源竞争必须以真实运行证据为准。

## 8. 计划验收边界

本计划的实施完成分两次验收：

- 第一次验收止于 accepted single-day benchmark 和人工停点；此时不得声称 2026H1 已开始或已完成。
- 第二次验收只在人工明确批准、完整 H1 计算和评价全部成功后进行。

任何一次失败都不得通过删除证据、换较小 universe、排除日期、缩短窗口、复用 benchmark 因子结果或放宽 60 秒阈值来规避。
