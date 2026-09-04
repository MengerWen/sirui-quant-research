# 开盘五分钟订单股数分布预检 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 统计深市普通 A 股在 2024-01-01 至 2026-06-30 每个交易日 `[09:30:00,09:35:00)` 内全部有效新委托的原始股数分布，生成可审计的数据表和统计图表。

**Architecture:** 每个交易日先从既有 point-in-time 深市普通 A 股股票池取代码，再由 Doris 执行只读 `GROUP BY qty` 聚合；原始逐笔订单不离开数据库、不写磁盘。日级稀疏计数原子保存，完成 601 日后合并为全样本、分时期和必要分层的精确分布，最后生成 HTML、PNG、结果 JSON、运行清单和证据哈希。

**Tech Stack:** Python 3.14.4、Apache Doris/MySQL CLI、NumPy、pandas、PyArrow/Parquet、Matplotlib、pytest、Bash、`scripts/run_guarded.py`。

---

## 1. 冻结业务口径

本任务是描述性预检，不计算算法单分数、null、收益、IC、Rank IC 或分组收益。

| 项目 | 固定值 |
| --- | --- |
| 市场 | `mkt_szse` |
| 股票池 | accepted L1 point-in-time `XSHE` ordinary A shares，代码前缀 `0/3` |
| 日期 | `2024-01-01` 至 `2026-06-30`，预期 601 个交易日 |
| 分时期 | 2024：242 日；2025：243 日；2026H1：116 日 |
| 时间窗口 | `[09:30:00,09:35:00)`，按 Doris `data_time` |
| 观察单位 | `order` 表中的新委托记录 |
| 订单身份 | `(date, code, channel_no, order_id)` |
| 有效股数 | `qty` 为正整数 |
| 主权重 | pooled order count；每张有效订单等权 |
| 分布对象 | 提交时原始 `qty`，不使用成交量、撤单量或剩余量 |
| 分析模式 | `actual_only`、`descriptive_only` |

“所有订单”在本任务中指股票池与时间窗口内的全部有效新委托。若同一订单身份出现多行，不静默去重；日级质量门报告重复 key 和多余行，并使该日失败。`qty<=0` 或非整数的记录只进入质量表；有效 `qty` 的未知方向和未知订单类型映射为 `UNKNOWN`，仍保留在主 `all` 分布中。

这组口径与现有 Open5m C1 预检一致，保证新增分布图能直接解释既有 200/500/1000 股整除率。

## 2. 先选计算路径

### 方案 A：Doris 日级精确聚合，采用

每个交易日在 Doris 端按 `qty`、`side`、`ord_type` 和板块做精确计数。跨进程只传输聚合行，最终结果可以逐项追溯到日级计数。

优点：

- 不传输数十亿条原始订单；
- 原始 L2 行不写磁盘，满足 `docs/storage-boundary.md`；
- 计算量主要留在数据库，Python 内存只保存稀疏计数；
- 可以按日原子发布并安全 resume。

风险：Doris SQL 必须经过合成结果、只读词法检查和小股票真实 raw oracle 三重验证。

### 方案 B：复用现有 P0 Python 流式读取，不采用

它与现有 C1.3 的订单筛选最接近，但会把完整 order 流从 Doris 拉到 Python。这个任务只需要数量计数，传输原始行没有必要，也会重复运行 C3/C7 所需的重逻辑。

### 方案 C：从旧 C1.3 结果反推，不采用

现有结果只保存各除数命中数，不能还原精确 `qty` 分布。任何从 200/500/1000 命中率反推完整数量分布的做法都会丢信息。

## 3. 产物合同

最终 `RUN_ROOT` 必须位于：

```text
/home/wangly/hdd-store/outputs/sirui/published/open5m-order-qty-distribution/<RUN_ID>
```

正式结果入口只创建易读符号链接：

```text
/home/wangly/hdd-store/outputs/sirui/formal-results/open5m-order-qty-distribution-2024-2026q2
  -> <RUN_ROOT>
```

`RUN_ROOT` 至少包含：

```text
launcher.sh
launcher.log
launcher.pid
formal.log
guard_manifest.json
run_manifest.json
progress.json
RESULT.json
quality/daily_quality.parquet
daily/date=YYYY-MM-DD/qty_counts.parquet
tables/qty_distribution_exact.parquet
tables/qty_distribution_log_bins.parquet
tables/qty_distribution_remainder100.parquet
tables/qty_summary.parquet
plots/01_top100_exact_qty.png
plots/02_exact_rank_frequency.png
plots/03_log_binned_pmf_ccdf.png
plots/04_period_comparison.png
plots/05_monthly_top_qty_heatmap.png
plots/06_remainder100_by_side.png
order_qty_distribution.html
performance/stage_metrics.parquet
performance/run_summary.json
evidence/SHA256SUMS
SEALED.json
```

### 3.1 精确数量表

`qty_distribution_exact.parquet` 固定字段：

```text
scope_type       # all / period / side / board / ord_type
scope_value      # all / 2024 / 2025 / 2026H1 / B / S / ...
qty              # int64, > 0
order_count      # int64
order_mass       # order_count / scope 内有效订单数
cumulative_mass  # 按 order_count 降序的累计质量
qty_rank         # 频数降序；qty 较小者打破并列
```

不同分层分别聚合，不生成 `period × side × board × ord_type` 的全交叉表，避免把一个小预检扩成宽泛的数据立方体。

### 3.2 固定对数分箱

配置固定：

```yaml
log10_bin_width: 0.05
min_supported_qty: 1
max_supported_qty: 1000000000
```

边界由 `10 ** arange(0, 9 + 0.05, 0.05)` 生成、取整后去重。超出支持范围直接失败，不截尾。`qty_distribution_log_bins.parquet` 保存左右边界、订单数、PMF 和按股数从小到大计算的 CCDF。

### 3.3 摘要统计

`qty_summary.parquet` 对 `all/period/side` 输出：

- 有效订单数、无效订单数、不同 `qty` 数量；
- 最小值、最大值；
- 订单加权的 P50、P75、P90、P95、P99、P99.9；
- `qty % 100 == 0`、`qty % 200 == 0`、`qty % 500 == 0`、`qty % 1000 == 0` 的占比；
- `qty==100/200/500/1000` 的精确占比；
- top 10、top 50、top 100 精确数量覆盖的累计占比。

整除占比只用于核对旧 C1.3，不解释为算法交易。

## 4. 图表合同

所有图同时标注样本范围、窗口、有效订单总数、权重方式和业务 revision。

1. `01_top100_exact_qty.png`：全样本频数最高的 100 个精确数量；横轴按频数排序，图中同时显示订单占比，突出 100/200/500/1000，但不按这些数值筛选样本。
2. `02_exact_rank_frequency.png`：所有精确 `qty` 的 rank-frequency，双对数坐标；保留完整尾部，不用 KDE。
3. `03_log_binned_pmf_ccdf.png`：上图为固定 log-bin PMF，下图为 CCDF；横纵轴均使用适合长尾的对数尺度。
4. `04_period_comparison.png`：2024、2025、2026H1 使用相同 log bins 和相同坐标轴叠加，另附 top 30 精确数量的分时期占比表。
5. `05_monthly_top_qty_heatmap.png`：行是月份，列是由全样本冻结的 top 30 `qty`；每行除以当月有效订单数，检查 2026H1 变化是否来自少数常见数量。
6. `06_remainder100_by_side.png`：`qty % 100` 的 0—99 分布，买卖方向分面；该图用于区分整手制度与卖出零股，不用于算法识别。

HTML 嵌入这些 PNG，并附可排序的 top 100 表、质量门、方法和解释边界。HTML 只读取最终派生表，不重新查询 Doris。

## 5. Task 1：冻结配置和纯函数合同

**Files:**

- Create: `因子/algobench/configs/open5m_order_qty_distribution_szse_2024_2026q2_v1.yaml`
- Create: `因子/algobench/src/algobench/order_qty_distribution.py`
- Create: `因子/algobench/tests/test_order_qty_distribution.py`

**Step 1: 写失败测试**

覆盖以下行为：

```python
def test_exact_distribution_conserves_counts_and_uses_deterministic_ties(): ...
def test_weighted_quantiles_use_order_counts_not_unique_qty_rows(): ...
def test_log_bins_conserve_every_valid_order(): ...
def test_remainder100_splits_buy_and_sell_without_dropping_zero(): ...
def test_invalid_or_out_of_range_qty_fails_closed(): ...
def test_period_boundaries_are_2024_2025_2026h1(): ...
```

**Step 2: 确认测试失败**

```powershell
python -m pytest 因子/algobench/tests/test_order_qty_distribution.py -q
```

Expected: FAIL，因为模块尚不存在。

**Step 3: 写最小实现**

模块只负责：配置校验、稀疏计数归并、加权分位数、对数分箱、余数分布、摘要表和计数守恒。模块不得连接 Doris、读取收益或绘图。

核心接口固定为：

```python
def reduce_exact_counts(daily: pd.DataFrame) -> pd.DataFrame: ...
def weighted_qty_quantiles(counts: pd.DataFrame, probabilities: Sequence[float]) -> dict[str, int]: ...
def build_log_binned_distribution(counts: pd.DataFrame, edges: np.ndarray) -> pd.DataFrame: ...
def build_remainder100_distribution(counts: pd.DataFrame) -> pd.DataFrame: ...
def build_qty_summary(counts: pd.DataFrame) -> pd.DataFrame: ...
def validate_distribution_bundle(bundle: Mapping[str, pd.DataFrame]) -> None: ...
```

所有计数使用 `int64`；除数为零、NaN、负数、溢出、质量不守恒均失败。

**Step 4: 确认测试通过**

```powershell
python -m pytest 因子/algobench/tests/test_order_qty_distribution.py -q
```

Expected: PASS。

**Step 5: 提交**

```bash
git add 因子/algobench/configs/open5m_order_qty_distribution_szse_2024_2026q2_v1.yaml \
  因子/algobench/src/algobench/order_qty_distribution.py \
  因子/algobench/tests/test_order_qty_distribution.py
git commit -m "feat: add order quantity distribution core"
```

## 6. Task 2：实现 Doris 端精确聚合

**Files:**

- Modify: `因子/algobench/src/algobench/order_qty_distribution.py`
- Modify: `因子/algobench/tests/test_order_qty_distribution.py`

**Step 1: 写失败测试**

```python
def test_generated_sql_is_read_only_and_has_exact_open5m_bounds(): ...
def test_generated_sql_restricts_to_explicit_point_in_time_codes(): ...
def test_parser_restores_sparse_counts_and_quality_rows(): ...
def test_duplicate_order_identity_fails_quality_gate(): ...
def test_sql_and_python_oracle_match_on_synthetic_rows(): ...
```

只读 SQL 测试必须确认没有 `INSERT/UPDATE/DELETE/CREATE/DROP/ALTER`，并逐字包含：

```sql
date = '<DAY>'
data_time >= '<DAY> 09:30:00'
data_time <  '<DAY> 09:35:00'
code IN (<EXPLICIT_CODES>)
```

主聚合按以下字段输出：

```sql
SELECT qty,
       UPPER(side),
       UPPER(ord_type),
       CASE WHEN LEFT(code, 1) = '3' THEN 'chi_next' ELSE 'main' END,
       COUNT(*)
FROM `order`
...
GROUP BY qty, UPPER(side), UPPER(ord_type),
         CASE WHEN LEFT(code, 1) = '3' THEN 'chi_next' ELSE 'main' END
```

同一 SQL bundle 另算总行数、有效/无效 `qty` 数、股票数、方向/订单类型未知数，以及订单身份重复 key 和多余行数。

**Step 2: 确认测试失败**

```powershell
python -m pytest 因子/algobench/tests/test_order_qty_distribution.py -q
```

Expected: FAIL，缺少 SQL builder/parser。

**Step 3: 写最小实现**

新增：

```python
def build_order_qty_distribution_sql(day: str, codes: Sequence[str]) -> str: ...
def reduce_order_qty_day_in_doris(day: str, codes: Sequence[str], *, runner=None) -> OrderQtyDay: ...
```

MySQL CLI 固定使用 `SIRUI_DB_LOGIN_PATH` 和 `SIRUI_DB_NAME`，不可写死密码。参数只能来自经过正则校验的日期和六位代码，不能接受任意 SQL 片段。

**Step 4: 确认测试通过**

```powershell
python -m pytest 因子/algobench/tests/test_order_qty_distribution.py -q
```

Expected: PASS。

**Step 5: 提交**

```bash
git add 因子/algobench/src/algobench/order_qty_distribution.py \
  因子/algobench/tests/test_order_qty_distribution.py
git commit -m "feat: aggregate order quantity counts in Doris"
```

## 7. Task 3：实现可恢复的 601 日 runner

**Files:**

- Create: `scripts/run_open5m_order_qty_distribution.py`
- Create: `因子/algobench/tests/test_run_open5m_order_qty_distribution.py`

**Step 1: 写失败测试**

测试固定日期、股票池、resume 身份和原子发布：

```python
def test_runner_requires_exact_601_date_calendar(): ...
def test_runner_loads_point_in_time_szse_ordinary_a_share_universe(): ...
def test_completed_daily_shard_is_reused_only_when_identity_matches(): ...
def test_mismatched_revision_or_config_hash_refuses_resume(): ...
def test_progress_is_updated_after_every_committed_day(): ...
def test_final_reduce_reconciles_daily_period_and_overall_counts(): ...
def test_runner_never_writes_raw_order_rows(): ...
```

**Step 2: 确认测试失败**

```powershell
python -m pytest 因子/algobench/tests/test_run_open5m_order_qty_distribution.py -q
```

Expected: FAIL，因为 runner 尚不存在。

**Step 3: 写最小实现**

runner 执行顺序固定：

1. 校验 `EXPECTED_REVISION`、配置 hash、输出/临时目录和 `actual_only`；
2. 使用 `open5m_count_proxy_factor_matrix_v2.yaml` 的 accepted L1 cache 加载 601 日和逐日 point-in-time 股票池；
3. 每日执行 Doris 聚合；
4. 先在 scratch 写日级 Parquet、质量 JSON 和哈希，再原子移动到 `RUN_ROOT/daily/date=<DAY>`；
5. 每提交一天更新 `progress.json`，记录当前日期、完成数、失败数、累计订单数、累计 SQL 秒数；
6. 全部日期完成后归并最终表、生成摘要并调用 renderer；
7. 写 `RESULT.json` 和性能表；
8. 校验所有业务不变量后才标记 `status=complete`。

命令行：

```text
python scripts/run_open5m_order_qty_distribution.py \
  --config 因子/algobench/configs/open5m_order_qty_distribution_szse_2024_2026q2_v1.yaml \
  --output-root <RUN_ROOT> \
  --scratch-root <SCRATCH_ROOT> \
  --expected-revision <EXPECTED_REVISION> \
  --progress-path <RUN_ROOT>/progress.json
```

**Step 4: 确认测试通过**

```powershell
python -m pytest 因子/algobench/tests/test_run_open5m_order_qty_distribution.py -q
```

Expected: PASS。

**Step 5: 提交**

```bash
git add scripts/run_open5m_order_qty_distribution.py \
  因子/algobench/tests/test_run_open5m_order_qty_distribution.py
git commit -m "feat: add resumable order quantity distribution runner"
```

## 8. Task 4：生成固定图表和 HTML

**Files:**

- Create: `scripts/render_open5m_order_qty_distribution_report.py`
- Create: `因子/algobench/tests/test_render_open5m_order_qty_distribution_report.py`

**Step 1: 写失败测试**

构造一个包含 100/200/500/1000、非整手买卖单和三个时期的静态 fixture，验证：

```python
def test_renderer_creates_all_six_pngs_and_html(): ...
def test_report_numbers_equal_source_tables(): ...
def test_period_chart_uses_common_bins_and_axes(): ...
def test_remainder_chart_keeps_buy_and_sell_separate(): ...
def test_report_contains_no_algorithm_identity_or_return_claim(): ...
```

**Step 2: 确认测试失败**

```powershell
python -m pytest 因子/algobench/tests/test_render_open5m_order_qty_distribution_report.py -q
```

Expected: FAIL，因为 renderer 尚不存在。

**Step 3: 写最小实现**

renderer 只读最终派生表。Matplotlib 固定 `Agg` backend、字体 fallback、图尺寸、DPI、颜色和坐标范围；HTML 展示数据来源文件及 SHA-256，不复制大表到内联 JavaScript。

**Step 4: 确认测试通过**

```powershell
python -m pytest 因子/algobench/tests/test_render_open5m_order_qty_distribution_report.py -q
```

Expected: PASS，六张 PNG 均可由 Pillow 打开，HTML 中的样本总数与 fixture 一致。

**Step 5: 提交**

```bash
git add scripts/render_open5m_order_qty_distribution_report.py \
  因子/algobench/tests/test_render_open5m_order_qty_distribution_report.py
git commit -m "feat: render order quantity distribution report"
```

## 9. Task 5：实现 wangly 服务器入口

**Files:**

- Create: `scripts/run_open5m_order_qty_distribution_server_task.sh`
- Create: `因子/algobench/tests/test_open5m_order_qty_distribution_server_task.py`

**Step 1: 写失败测试**

```python
def test_server_task_requires_exact_revision_and_clean_checkout(): ...
def test_server_task_accepts_only_wangly_output_and_scratch_roots(): ...
def test_server_task_rejects_resume_identity_mismatch(): ...
def test_server_task_does_not_install_dependencies_or_write_credentials(): ...
def test_server_task_has_no_wenjie_path(): ...
```

**Step 2: 确认测试失败**

```powershell
python -m pytest 因子/algobench/tests/test_open5m_order_qty_distribution_server_task.py -q
```

Expected: FAIL，因为入口尚不存在。

**Step 3: 写最小实现**

入口只负责参数和路径校验，然后调用 Python runner。它不得 `git pull`、`pip install`、创建凭据或引用 `/home/wenjie`。

```text
scripts/run_open5m_order_qty_distribution_server_task.sh \
  --expected-revision <EXPECTED_REVISION> \
  --output-root <RUN_ROOT> \
  --scratch-root <SCRATCH_ROOT>
```

**Step 4: 确认测试通过并做 shell 语法检查**

```powershell
python -m pytest 因子/algobench/tests/test_open5m_order_qty_distribution_server_task.py -q
bash -n scripts/run_open5m_order_qty_distribution_server_task.sh
```

Expected: pytest PASS；`bash -n` exit 0。

**Step 5: 提交**

```bash
git add scripts/run_open5m_order_qty_distribution_server_task.sh \
  因子/algobench/tests/test_open5m_order_qty_distribution_server_task.py
git commit -m "feat: add wangly order quantity server task"
```

## 10. Task 6：本地全量验证、commit 和 push

**Files:** 本任务新增和修改的全部文件。

**Step 1: 记录本地状态**

```powershell
git rev-parse HEAD
git branch --show-current
git status --short
```

保留所有既有无关修改。禁止自动 stash、reset、clean 或删除文件。

**Step 2: 运行定向测试**

```powershell
python -m pytest `
  因子/algobench/tests/test_order_qty_distribution.py `
  因子/algobench/tests/test_run_open5m_order_qty_distribution.py `
  因子/algobench/tests/test_render_open5m_order_qty_distribution_report.py `
  因子/algobench/tests/test_open5m_order_qty_distribution_server_task.py -q
```

Expected: 全部 PASS。

**Step 3: 运行相关回归**

```powershell
python -m pytest `
  因子/algobench/tests/test_new_factor_prescreen.py `
  因子/algobench/tests/test_open5m_new_factor_prescreen_server_task.py `
  因子/algobench/tests/test_run_guarded.py -q
```

Expected: 全部 PASS。

**Step 4: 做差异检查**

```powershell
git diff --check
git status --short
```

确认只暂存本任务文件，不把用户原有修改加入提交。

**Step 5: 提交遗漏改动并 push**

```powershell
git add <ONLY_TASK_FILES>
git commit -m "feat: add open5m order quantity distribution prescreen"
git push origin main
$expectedRevision = git rev-parse HEAD
git ls-remote origin refs/heads/main
```

Expected: `refs/heads/main` 指向 `$expectedRevision`。这个 40 位 revision 是唯一的 `EXPECTED_REVISION`。

## 11. Task 7：服务器部署前检查

**Files:** 不修改服务器文件。

**Step 1: 检查认证和 checkout**

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
git ls-remote --exit-code origin refs/heads/main
git status --short
'@
$remoteScript | ssh sirui-server-wangly bash -s
```

GitHub 认证失败或 `git status --short` 非空时立即停止。不得用 scp、bundle、reset、clean 或手工复制绕过。

**Step 2: 部署精确 revision**

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
git fetch --prune origin
git switch main
git pull --ff-only origin main
test "$(git rev-parse HEAD)" = "<EXPECTED_REVISION>"
test -z "$(git status --porcelain=v1)"
'@
$remoteScript | ssh sirui-server-wangly bash -s
```

**Step 3: 核对环境和数据库**

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
test "$SIRUI_VENV" = "/home/wangly/hdd-store/.venvs/sirui"
test "$SIRUI_OUTPUT_ROOT" = "/home/wangly/hdd-store/outputs/sirui"
test "$SIRUI_SCRATCH_ROOT" = "/home/wangly/hdd-store/scratch/sirui"
test "$(python -c 'import platform; print(platform.python_version())')" = "3.14.4"
python -m pip check
timeout 15s mysql --login-path="$SIRUI_DB_LOGIN_PATH" \
  --batch --skip-column-names -e 'SELECT 1'
'@
$remoteScript | ssh sirui-server-wangly bash -s
```

若 Python 审计或依赖失败，只能在 clean、exact-revision checkout 上执行：

```bash
bash scripts/install-server-environment.sh
```

安装器必须继续只使用 `https://pypi.tuna.tsinghua.edu.cn/simple`。数据库探针失败则停止，不复制 `.mylogin.cnf`，不猜密码。

**Step 4: 检查重任务和 guard 合同**

```powershell
$remoteScript = @'
set -euo pipefail
pgrep -af 'run_guarded.py|run_open5m_order_qty_distribution.py' || true
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
python scripts/run_guarded.py --help >/dev/null
'@
$remoteScript | ssh sirui-server-wangly bash -s
```

已有重任务时不抢占，停止并报告。guard 的 cgroup 预检若不能保证 `memory.high=120 GiB` 基线和 `--memory-max 100G` 的 20 GiB 预留，也立即停止。

## 12. Task 8：真实单日 oracle canary

**Files:** 结果写入独立 canary root，不写服务器仓库。

**Step 1: 冻结 canary**

日期固定为 `2026-04-01`。股票固定取当日 formal universe 按代码排序后的前 20 只；选择发生在读取订单前，不能按结果或运行速度挑股票。

同一 revision 下分别计算：

- Doris `GROUP BY` 聚合；
- 现有只读流式 gateway 返回的 raw order 行，在内存中按同一合同聚合。

raw 行不得写磁盘。两种结果必须逐格完全一致，质量计数也必须一致。这是正确性 oracle，不是观察性 A/B 性能比较。

**Step 2: 用 guard 运行 canary**

canary 也使用 `--memory-max 100G`，输出独立 `guard_manifest.json` 和 `RESULT.json`。不通过时停止全历史任务。

**Step 3: 验收 canary**

```text
exact_count_frame_equal = true
total_count_equal = true
quality_equal = true
guard_exit_code = 0
oom_kill_delta = 0
```

不为 canary 预设运行速度门；记录实测时间、RSS 和数据库返回字节数。

## 13. Task 9：启动全历史真实任务

**Files:** 在 `RUN_ROOT` 创建 launcher 和运行产物。

**Step 1: 定义路径**

```bash
PROJECT=open5m-order-qty-distribution
RUN_ID=open5m-order-qty-distribution-szse-2024-2026q2-<YYYYMMDD>-<REV12>
RUN_ROOT=/home/wangly/hdd-store/outputs/sirui/published/$PROJECT/$RUN_ID
TASK_SCRATCH=/home/wangly/hdd-store/scratch/sirui/$PROJECT/$RUN_ID
PROGRESS_PATH=$RUN_ROOT/progress.json
```

`RUN_ID` 一旦写入 `run_manifest.json` 不再更改。若同名 root 已有不匹配的 revision/config，停止；不覆盖、不删除。

**Step 2: 写持久 launcher**

`<RUN_ROOT>/launcher.sh` 使用：

```bash
#!/usr/bin/env bash
set -Eeuo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh

python scripts/run_guarded.py \
  --name "<RUN_ID>" \
  --memory-max 100G \
  --manifest-out "<RUN_ROOT>/guard_manifest.json" \
  --log "<RUN_ROOT>/formal.log" \
  --lock-name heavy_task \
  --watchdog-timeout 7200 \
  --watchdog-check-interval 30 \
  --watchdog-path "<RUN_ROOT>/progress.json" \
  --watchdog-cpu-progress \
  -- bash scripts/run_open5m_order_qty_distribution_server_task.sh \
    --expected-revision "<EXPECTED_REVISION>" \
    --output-root "<RUN_ROOT>" \
    --scratch-root "<TASK_SCRATCH>"
```

`7200` 秒是未经人工单独批准的运行保护默认值，必须写入 manifest；它表示连续两小时无文件或 CPU 进展才触发 watchdog，不是总运行时限。

**Step 3: nohup 启动并立即回报**

```bash
nohup bash "<RUN_ROOT>/launcher.sh" \
  > "<RUN_ROOT>/launcher.log" 2>&1 < /dev/null &
printf '%s\n' "$!" > "<RUN_ROOT>/launcher.pid"
```

立即回报 PID、`RUN_ROOT`、scratch、launcher/formal log、guard manifest、`RESULT.json`、`progress.json` 和运行 revision。

## 14. Task 10：监控与失败处理

每 30—50 秒使用一次短 SSH 检查：

- launcher PID 和 `run_guarded.py`/业务子进程；
- CPU、RSS、elapsed；
- `formal.log` 最后 30—50 行；
- guard 状态；
- `progress.json` 的当前日期、完成日数和累计订单数。

日志短暂无新增不等于失败。只有 watchdog、OOM、非零退出、数据库错误，或进度路径长期没有变化且 CPU 也无进展才判失败。

已有同一 revision、配置 hash、日期和股票池合同生成的完整日级 shard 可以复用；身份不一致或质量门未完成的 shard 不得复用。部分结果只能报告为部分完成，不能写 `status=complete`。

## 15. Task 11：业务验收、证据和封存

**Step 1: 检查业务不变量**

必须全部成立：

```text
RESULT.status == complete
completed_date_count == 601
period_date_counts == {2024: 242, 2025: 243, 2026H1: 116}
failed_date_count == 0
sum(daily valid order counts) == overall exact distribution count
sum(period counts) == overall count
sum(side counts) == overall count
sum(board counts) == overall count
sum(ord_type counts) == overall count
sum(log-bin counts) == overall count
sum(remainder100 counts) == overall count
each scope order_mass sums to 1 within numeric tolerance
CCDF is monotone non-increasing and ends at the smallest positive mass
duplicate order key count == 0
all six PNG files open successfully
HTML summary values equal the source tables
```

若真实数据存在未知方向或订单类型，主 `all` 分布仍必须守恒；对应分层不允许宣称覆盖全部订单，`quality` 必须精确报告差额。是否把这种情况判为失败由冻结配置决定，不能运行后改口径。

**Step 2: 检查 guard 和资源**

确认：

- guard exit code 为 0；
- scope 与 parent OOM delta 为 0；
- 没有 watchdog termination；
- 记录 `memory.peak`、CPU seconds、I/O bytes、wall time；
- launcher 和业务子进程已经退出；
- scratch 不存在未登记的 orphan。

**Step 3: 生成证据哈希**

```bash
EVIDENCE_FILES=(
  "<RUN_ROOT>/launcher.sh"
  "<RUN_ROOT>/guard_manifest.json"
  "<RUN_ROOT>/RESULT.json"
  "<RUN_ROOT>/run_manifest.json"
  "<RUN_ROOT>/quality/daily_quality.parquet"
  "<RUN_ROOT>/tables/qty_distribution_exact.parquet"
  "<RUN_ROOT>/tables/qty_distribution_log_bins.parquet"
  "<RUN_ROOT>/tables/qty_distribution_remainder100.parquet"
  "<RUN_ROOT>/tables/qty_summary.parquet"
  "<RUN_ROOT>/order_qty_distribution.html"
)

mkdir -p "<RUN_ROOT>/evidence"
for f in "${EVIDENCE_FILES[@]}"; do test -f "$f"; done
sha256sum "${EVIDENCE_FILES[@]}" > "<RUN_ROOT>/evidence/SHA256SUMS"
sha256sum --check "<RUN_ROOT>/evidence/SHA256SUMS"
```

**Step 4: 创建正式入口并封存**

验收通过后创建 `formal-results/open5m-order-qty-distribution-2024-2026q2` 符号链接；若同名入口已指向其他目录，立即停止，不覆盖。`SEALED.json` 写入 revision、配置 hash、结果 hash、封存时间和 `awaiting_wenjie_sync=true`。写入 `SEALED.json` 后不再修改 `RUN_ROOT`。

本任务不自动向 `wenjie` 同步，也不引用 `/home/wenjie/...`。跨账户同步等待明确指令。

**Step 5: 最后核对 checkout**

```bash
cd /home/wangly/src/sirui-quant-research
test "$(git rev-parse HEAD)" = "<EXPECTED_REVISION>"
test -z "$(git status --porcelain=v1)"
```

本地再次检查 `git status --short`，确认任务提交已 push，原有无关修改仍在且内容未变。

## 16. 最终汇报格式

最终汇报必须逐项列出：

1. 业务运行 revision；
2. 当前 `wangly` 服务器 HEAD；
3. 当前本地 HEAD；
4. 正确性证据，包括 canary raw oracle、601 日计数守恒和图表追溯；
5. 实测性能，包括 wall time、CPU seconds、memory peak、I/O 和 Doris 输出字节数；
6. 未执行或证据不足项；
7. 机械外推，若没有则明确写“无”；
8. 未经人工批准的默认值：top 100、top 30、`log10_bin_width=0.05`、canary 日及股票选择、`watchdog-timeout=7200`；
9. 所有结果、日志、manifest、图表和证据路径；
10. `RUN_ROOT` 是否已封存，以及是否仍待同步到 `wenjie`。

解释边界单独写明：该任务只描述订单股数分布。即使某些整数数量出现尖峰，也不能据此识别算法交易、机构身份或未来收益。
