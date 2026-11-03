# 候选因子单因子诊断（4a）：深市 Development 段

**目标：** 对已签收的 1a、1c 候选变体做单因子诊断，统计口径沿用 11-01 深市展示页，按因子角色分别诊断。结果只存档，写成独立报告，再把链接补进族文件的 `results` 字段。先做深市；沪市等沪市 683 日因子库交付、用户通知后再做（F 部分）。

**用户决定（2026-11-02 提出，2026-11-03 在总控会话同意）：**
1. 诊断结果只存档，不作入库或入模门槛；`research/factor-candidates/README.md` 不改（入库看逻辑，不看 IC）。
2. 只算 Development 段 2024-01-02 至 2025-09-30；test 段（2025-10 起）等模型测完、用户通知后再补，避免提前看 test。
3. 按因子角色分别诊断，见第 3 节。
4. 先做深市；沪市等沪市因子库 683 日完成后再补。

**依据：**
- 11-01 展示页口径：[深市 683 日评价 PLAN](2026-11-02-szse683-factor-atlas.md) 及其证据目录 `reports/2026-11/2026-11-02-szse683-factor-atlas-evidence/`；
- [因子候选表 README](../research/factor-candidates/README.md) 第 4 节（`role`、`scope`、`direction`、`results`）；
- 预注册：[`factor_preregister_candidates_batch1_v1.yaml`](factor_preregister_candidates_batch1_v1.yaml)、[`factor_preregister_candidates_batch1c_v1.yaml`](factor_preregister_candidates_batch1c_v1.yaml)、[`factor_preregister_candidates_batch1c_round10_v1.yaml`](factor_preregister_candidates_batch1c_round10_v1.yaml)（REOPEN 以它为准）；
- 签收记录：`research/factor-candidates/reviews/` 下 `2026-11-02-batch1a-acceptance.md`、`2026-11-02-batch1a-gap-acceptance.md`、`2026-11-02-batch1c-acceptance.md`、`2026-11-02-batch1c-ruleset06-acceptance.md`、`2026-11-03-batch1c-reopen-w120-acceptance.md`、`2026-11-03-batch1c-2-acceptance.md`；
- 根目录 `AGENT.md`；[代码复用与计算效率规约](../docs/agents/compute-efficiency.md)；[服务器写入与产物生命周期准则](../docs/agents/storage-lifecycle.md)；[本地产物生命周期规约](../docs/agents/local-artifacts.md)。

**不在范围内：**
- test 段（2025-10-01 及以后）的任何统计，包括只算不看；
- 沪市（F 部分等用户通知）；
- 改 README 规则、族的 `logic`/`direction`/`status`、预注册文件和已签收输出；
- 以诊断结果建议入库、删列、改方向或调参数。报告只陈述数字；
- 新的 Doris 查询、米筐下载、因子重算、模型运行；
- 4b（沪市 340 列评价）的文件：`scripts/evaluate_szse683_atlas.py`、`scripts/szse683_atlas_prices.py`、`scripts/prepare_szse683_atlas_prices.py` 及汇报仓库。4a 只读这些文件，不修改；
- 其他会话的任务（沪市生产与续算、模型测速、存储清理、因子候选第 11 轮等），包括它们的检出、输出、队列和未提交文件。

## 1. 范围

| 批次 | 变体 | 列数 | 说明 |
|---|---|---:|---|
| 1a | 8 族全部已签收变体 | 33 | 含 `VAR-ACTIVITY-GRAIN-001-06`（已签收、不入模，照算并标注） |
| 1c-1 | FLOAT-SUPPLY 01/04/08；TICK-DISCRETENESS 01/03；REGIME-RULESET 02/03/06；REGIME-LISTINGAGE 01/02/04；REGIME-REOPEN 01–04 | 15 | RULESET-06 取 `ruleset06-r02`，REOPEN 取 `reopen-w120-r02`；LISTINGAGE-02 已签收、不入模，照算并标注；RULESET-04、FLOAT-06/07 未计算，不在范围 |
| 1c-2 | FUT-EXPIRYCLOCK 01；FUT-OIMIGRATION 09/10/11/13/14/15；FUT-CURVESTATE 07–12 | 13 | 两市共用的 market 表 |
| 合计 | | 61 | 股票层 45 列，market 层 16 列（1a 的 MARKET-GAP 01/02/04 加 1c-2 的 13 列） |

规则：签收且当前族状态为 `computed` 的列全部纳入；不入模的列照算，报告里标"不入模"。执行时以族文件和预注册为准核对这张表；对不上的停下列出，不自己增减。

**输入位置（wangly，只读）：**
- 1a：`/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r01`（28 列），`.../fc-batch1a-20261102-r02`（GAP-STATE-01/02/03、MARKET-GAP-01/02 五列，以 r02 为准）；
- 1c：`/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch1c/` 下 `fc-batch1c-20261102-r01`、`fc-batch1c-ruleset06-20261102-r02`、`fc-batch1c-reopen-w120-20261103-r02`、`fc-batch1c-2-20261103-r01`；
- 每个根按其 manifest 核对载荷 SHA 和签收状态；用签收时的读取入口，不按文件名猜。

## 2. 共同口径

- **日期：** 深市 683 日结果集合里落在 2024-01-02 至 2025-09-30 的交易日（预计约 425 日，以集合日历为准）。
- **股票池：** 深市 683 日结果集合的逐日股票键（集合 SHA `3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6`）。候选值按 (date, code) 左连接；1a 签收记录写明深市 683 日逐日名单 SHA 与因子库一致，所以应一一对应。出现键对不上的，停下列出。
- **收益标签：** 11-01 合同 `szse683-observational-returns-v1`：09:36 分钟 VWAP 入场，09:46 VWAP、11:30 VWAP、15:00 收盘出场，分钟按结束时间标记，不复权，缺成交不回退。来源是已签收的 683 日标签（`labels.json` SHA `36b6c082cc96eb2e8d45b4d516ba8d08e4fde5173d5805775f8445f5b282ec31`）。先查 wangly `/tmp/wangly-szse683-atlas-prices`：还在且 SHA 一致就直接读；已清理的，从 wenjie 持久源取 Development 段约 425 日的标签，经本机中转（盘中按 5 Mbit/s 上限，用 `scp -l 4882`），到达后逐文件核对 SHA。
- **算法单信号：** 从深市结果集合读 4 列：f54 买侧、f54 卖侧、f133 买侧、f133 卖侧（`f54_algo_union_strength__side_{buy,sell}__den_all_orders__win_0930_0935`、`f133_directional_taker_net__side_{buy,sell}__den_all_orders__win_0930_0935`，以集合实际列名为准）；另加两个净值：f54 买减卖、f133 买减卖（同一分母，直接相减）。共 6 条，下文记作"信号"。
- **信号强度的符号：** 每条信号、每个周期，取它在 Development 全段的日均 Rank IC 的符号 s。"强度"= 当日 Rank IC × s。这样不管信号本身是正相关还是负相关，强度越大都表示信号越有效，可以和族的 `direction` 对照。
- **每日 IC：** 成对有效股票不少于 30 只，否则当日记缺失；常数截面记缺失。沿用 `daily_cross_sectional_ics`。
- **跨日统计：** 有效日等权；沿用 `evaluate_szse_model328_factors.statistics`：均值、普通标准误、Newey–West 标准误（Bartlett lag 1）、NW t、有效日数、ICIR（不年化）、正值占比。
- **分期：** Development 全段、2024 年、2025 年（1–9 月）、各季度、各月，沿用 `evaluate_szse683_atlas.period_list`。
- **方向对照：** 每个变体报告观测方向和族 `direction` 是否一致（第 3 节逐类写明怎么比）。只作记录，不作结论。

## 3. 按角色诊断

角色和层级从族文件的 `role`、`scope` 读，不在代码里写死，后续批次直接沿用。

### 3.1 预测收益（`role: predictor`，`scope: stock`）

1a 中为 ACTIVITY-ATTENTION 01–04、PREV-LIMIT 01/02，共 6 列。

- 11-01 那套原样做：Pearson IC、Rank IC，10 组和 40 组平均秩分组（并列值同组，空组不填零），G10−G1、G40−G1、前 20% 减后 20%，分组超额，以及分期表现。直接复用 `daily_arrays`、`factor_worker` 和 `statistics`。
- `daily_arrays` 附带的原值分箱需要定义域：取该列 Development 段原值的 0.5% 和 99.5% 分位，只用因子值、在读标签之前定好。分箱、散点和 OLS 可以留在证据里，报告正文不用。
- 离散取值的列（如 PREV-LIMIT）报告唯一值个数和各组实际股票数。
- 方向对照：Rank IC 均值的符号对 `direction.sign`。

### 3.2 调节算法单信号（`role: conditioner`，`scope: stock`）

1a 中为 ACTIVITY-CAPACITY 01/02/03/04/07、VOL-STATE 01/02/03/05，共 9 列。

- 每天按该变体把有值的股票分成 5 组（平均秩分组，`quantile_groups`），每组内算每条信号、每个周期的 Rank IC。
- 报告每组的强度均值及统计量；第 5 组减第 1 组的逐日差值（同日配对）及其 NW t。
- 方向对照：`direction.target` 为 `algo_signal_strength` 的，`sign: negative` 表示取值越高信号越弱，预期"第 5 组减第 1 组"为负；`unknown`、`nonmonotonic` 只报告形状。
- 附表：该变体自身对收益的 Pearson IC、Rank IC 均值和 NW t。注明它不是这类因子的检验对象，接近 0 不说明它没用。

### 3.3 控制暴露（`role: control`，`scope: stock`）

1a 中为 ACTIVITY-GRAIN 01–06、GAP-STATE 01–03、PREV-PATH 01–06；1c-1 全部 15 列。共 30 列，其中类别变量 6 列（RULESET 02/03/06、LISTINGAGE-04、REOPEN 03/04）。

- **截面相关：** 每天算该变体和每条信号的 Spearman 相关，报告均值及统计量。类别变量改报各类别的信号均值（按日平均）。
- **控制后还剩多少 IC：** 每天，在信号和标签都有效的股票上：
  - 连续变量按当日取值分 10 组（平均秩分组），缺失单独一组；类别变量按类别分组，"缺失""未知"各自成组；
  - 信号在组内减去组均值，得到残差（等价于对分组哑变量做回归）；
  - 在同一批股票上算原信号的 Rank IC 和残差的 Rank IC。
  报告两者的均值、统计量、逐日差值的 NW t，以及"残差 IC 均值 ÷ 原 IC 均值"。每天各组的股票数分布写进证据。
- 方向对照：`direction.target` 为 `none`，不对照。
- 附表同 3.2。

### 3.4 全市场同值（`scope: market`）

1a 的 MARKET-GAP 01/02/04（`control`），1c-2 的 13 列（`conditioner`），共 16 列。同一天所有股票取值相同，截面 IC 算不出来。

- 深市用深市列（MARKET-GAP 的 `__mkt_szse` 列）；1c-2 用两市共用列。
- 先按 3.1 的规则算每条信号在全截面上的逐日强度序列。
- 按该变量的取值把 Development 段的交易日分成三等份（变量缺失的日子单列计数，不参与分组），报告每份的强度均值、标准误和日数，第三份减第一份的差值及 Welch t；再报告全部日子里变量和逐日强度的 Spearman 相关及日数。
- 方向对照：`conditioner` 中 `sign: negative` 的预期第三份减第一份为负；`control` 不对照。
- 附表：变量和当日全部股票等权平均收益（三个周期）的时序 Spearman 相关。
- 报告每列的唯一值个数；取值长时间不变的列注明。

## 4. 产出

- **报告** `reports/2026-11/<执行日期>-candidate-diagnostics-szse-dev.md`：口径、覆盖、四类结果表、方向对照汇总、附表、运行与资源、检查的缩减说明。开头写明三点：只用 Development 段；结果只存档，不作入库或入模依据；61 列 × 6 条信号 × 3 个周期是大量比较，单个 t 值不能单独解读。
- **证据** `reports/2026-11/<执行日期>-candidate-diagnostics-szse-dev-evidence/`：
  - `summary.json.gz`：全部统计量和逐日序列（以后补 test 段、做图都从这里读），
  - `variants.csv`：每个变体 × 信号 × 周期一行的主要数字，
  - `run.json`：输入身份（各根 manifest SHA、集合 SHA、标签 SHA）、代码 SHA、参数、日期、计时和资源。
  合计不超过 30 MB；超出时先删重复内容，再报告。
- **族文件 `results`：** 在第 1 节涉及的 16 个族文件的 `results` 列表里加一条报告链接。改之前核对这些文件在工作区没有其他会话未提交的改动；有的话跳过那个文件，在报告里列出待补链接。改完跑 `scripts/validate_factor_candidates.py`；`OVERVIEW.md` 如果因此变化，一并重新生成；它有其他会话未提交改动的，也跳过并列出。
- **不做展示页。** 摘要格式与 11-01 逐因子载荷保持一致，以后要做页面可以直接用。

## 5. 代码与复用

新写一个通用入口（如 `scripts/evaluate_candidate_diagnostics.py`）和对应测试，参数包括市场、日期范围、族或变体筛选，后续批次（1b、第 2–3 批）和 test 段只改参数。

| 已有入口 | 用途 | 决定 |
|---|---|---|
| `evaluate_szse_model328_factors.daily_arrays`、`statistics`、`factor_worker` | 11-01 的逐日 IC、分组、诊断和跨日统计 | 3.1 直接复用；其余三类复用 `statistics` |
| `evaluate_szse683_atlas.period_list` | 年、季、月分期 | 直接复用 |
| `algobench.interday_count_comparison.daily_cross_sectional_ics` | 逐日 Pearson/Rank IC，至少 30 只 | 分组 IC、残差 IC 复用 |
| `algobench.formal_raw_bank_evaluation.quantile_groups` | 平均秩分组，并列同组 | 3.2、3.3 的分组复用 |
| `build_factor_result_collection.load_collection`、`FactorCollection.read_day` | 签收的深市面板读取和身份核对 | 读 4 列信号；按日读取，不复制整表 |
| `szse683_atlas_prices.accepted_day` 及 `labels.json` | 标签内容 SHA 和合同核对 | 只读复用，不改 |
| 1a/1c 各根的读取与 manifest 核验入口 | 候选值读取 | 用签收时的入口；执行前在报告里记函数级复用清单 |
| `run_guarded.py`、`scripts/server-env.sh` | guard、交易时段冻结、默认环境 | 直接复用 |

新增的只有 3.2–3.4 的分组 IC、组内去均值残差和按日分组，计算都很轻。

## 6. 运行

**账户与时间：** wangly。模型线会在 wangly 安排独占 16 核的测量窗口，本任务排在窗口之外：开始前核对 wangly 上正在运行的任务和模型线公布的窗口，窗口内不启动，等它结束；存储清理等其他任务的占用按账户合计核对，放不下就排队。交易日 08:50–09:35 不计算（guard 默认冻结）。

**检出：** wangly 的 `main` 可能被其他任务引用，用 `/tmp/wangly-fcdiag-<标识>` 临时 detached 检出，版本为已推送的目标 SHA；结束后按 worktree 规约删除。

**资源：** 最多 16 个单线程进程（Arrow/BLAS 1 线程），guard 上限 100 GiB、swap 0。预计内存峰值 8 GiB 以内、计算 30 分钟以内（未实测），按计算效率规约"剩余正式计算 30 分钟以内"条款直接计算并记录墙钟、CPU 秒、平均有效核和内存峰值，不设速度门，不做 4/8/16 进程对照。超过 1 小时仍未完成的，停下报告原因。

**检查（按比例原则，合计不超过 15 分钟）：**
1. 静态：日期数、列清单、各输入 SHA、逐日键一一对应。
2. 独立复算：每类角色取 1 天、2 个变体、1 条信号、1 个周期，用 numpy/scipy 逐股票直接算（分组 Rank IC、哑变量 `lstsq` 残差、按日分组均值），和正式输出比，容差 1e-10。3.1 沿用 `daily_arrays` 内置的独立核对。
3. 计数守恒：每天各组股票数之和等于有效股票数。
不做进程数一致性、恢复场景和速度测试：计算短，失败了从头重跑的成本低于这些检查。

## 7. 存储

| 位置 | 内容 | 上限 | 用途与到期 |
|---|---|---:|---|
| wangly S3 `outputs/sirui/factor-candidates/diagnostics/fcdiag-szse-dev-<日期>-r01/` | `run.json`、`summary.json.gz`、guard 记录 | 100 MiB | 运行期间的持久副本；报告推送并核对远端后，删除 `summary.json.gz`（仓库证据为唯一保留源），只留 `run.json` 和 guard 记录作审计 |
| wangly `/tmp/wangly-fcdiag-<标识>`（tmpfs，计入内存） | 临时检出、逐日中间数组 | 4 GiB | 报告推送、证据回读后删除 |
| wangly 个人系统盘 | 控制和日志 | 50 MiB | 同上 |
| 本机 `.local/runs/fcdiag-szse-dev-<日期>/` | 下载的结果、测试载荷 | 200 MiB | 报告推送后按本地产物规约释放 |
| 仓库 | 报告和证据 | 30 MB | 长期保留 |

- wangly S3 按保守口径约 489/500 GB。写入前按存储规约公式核对：当前账户摘要、原固定基数、其他任务待写量（向存储清理线和模型线确认）、本任务 100 MiB 和故障余量。**不通过就不写 S3**：结果只放 `/tmp`，取回本机写进仓库后删除，在报告里说明。
- 不保存逐股票日中间结果；要补 test 段时从签收输入重算（预计 30 分钟以内）。

## 8. 正式运行前验收

| 检查项 | 当前状态 | 运行前要做的 |
|---|---|---|
| 科学正确性 | 候选值、标签、深市集合均已签收；3.2–3.4 的新归约未验证 | 第 6 节检查 1–3 |
| 执行身份 | 未验证 | 记录检出 SHA、解释器、依赖、argv、进程和线程数 |
| 全期规模 | 约 425 日 × 约 2,870 只 × 61 列 × 6 条信号 × 3 个周期，单日数据为 MB 级 | 用静态核对的实际日期数和行数更新 |
| 连续稳定性 | 不适用：一次短计算，无跨日调度和长时间驻留 | 记录内存峰值 |
| 恢复与容量 | 恢复不适用：失败后整体重跑；容量按第 7 节核对 | 容量公式各项写进 `run.json` |
| 工期 | 预计 30 分钟以内，未实测 | 记录实际值；超过 1 小时停下 |

## 9. 步骤

- **A：** 提交并推送本 PLAN（单独一个 commit，只含本文件）。
- **B：** 写入口和测试，本机用 `scripts/run_windows_pytest.py` 跑新测试，提交推送。
- **C：** wangly 运行：核对窗口和资源 → 第 6 节检查 → 正式计算 → 回读输出。
- **D：** 写报告和证据，提交推送；再单独提交族文件 `results` 链接（及 `OVERVIEW.md`），推送并核对远端。
- **E：** 收尾：删除临时检出和 `/tmp` 中间数据，按第 7 节处理 S3 和本机材料，报告实际保留量。完成后停下汇报。
- **F（等用户通知）：** 沪市 683 日因子库交付后做沪市 Development 段。沪市信号在 wenjie 的沪市结果集合里，沪市标签由 4b 在 wenjie 准备（合同同口径）。建议在 wenjie 运行，把 1a/1c 的沪市列经本机传过去（只传沪市列，按实际体积记录）；同样的检查和存储规则。具体安排在用户通知时按当时状态确定。
- **以后：** test 段等模型测完、用户通知后再跑，入口只改日期参数。

提交只暂存本任务的文件（`git commit -- <路径>`），推送前核对待推送的全部 commit。

## 10. 停止条件

- 第 1 节变体表和族文件、预注册、签收记录对不上：停下列出，不自己增减。
- 任一输入 SHA、签收状态或逐日键对不上：停在该输入，写明原因。
- 第 6 节独立复算不一致：停下，不出报告。
- 标签来源已清理且 wenjie 持久源也读不到：停下报告。
- 模型线独占窗口进行中、或 wangly 资源放不下：等待，不挤占。
- 运行超过 1 小时、内存超过 32 GiB 或出现非预期报错：停在当前阶段，保留已有输出，写明原因；不扩大范围重试。
- 报告里不写入库、删列或改方向的建议；有人要求这类结论时，交用户决定。
