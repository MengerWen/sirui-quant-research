# 深市老因子分组定标：定档预检 Implementation Plan

**Goal：** 在正式重跑全期定标之前，用 61 个抽样交易日的股票日中心，回答“各参数族的股票层和市场层分几档、边界怎样放”所需的数据事实。预检只输出曲线、支持量和机制检查，不选定最终档数，不修改设计文档。

**Architecture：** 现有 `run_open5m_kernel_calibration_szse_history.py` 按冻结配置逐日生成六个核的股票日中位数与计数；另取各抽样日前一交易日的米筐 v2trd 暴露、公司日线和 L1 证券信息，拼成股票日面板；离线分析脚本在面板上计算分档误差曲线、方差分解、预测中心拟合、市场层曲线和单元支持。L2 计算在 `wangly` 上用 guard 运行，分析结果和小型证据复制回本地仓库。

**Tech Stack：** Python 3.14.4、pandas、NumPy、PyArrow、SciPy、scikit-learn、Matplotlib、rqdatac 3.5.3.1、Doris/MySQL CLI、pytest、`scripts/run_guarded.py`。

---

## 1. 背景与已定事项

本预检服务于[分组定标设计](../reports/2026-09/2026-09-29-grouped-calibration-classification-design.md)的下一版。下列事项已经由研究者确定，本任务按此执行，不重新讨论：

| 事项 | 已定内容 |
|---|---|
| 范围 | 深市普通 A 股，六个核尺度：`theta_wall_seconds`、`theta_events`、`theta_qty`、`theta_price_ticks`、`theta_bbo_ticks`、`theta_marketability_ticks` |
| 归档方式 | 只做逐日归档；所有分组变量取第 t 日开盘前已知的值（米筐和日线取 t−1，前收盘价取第 t 日 `prev_close`） |
| 分类结构 | 各参数族各自分类；股票层 × 市场层；六个参数族都加市场层 |
| 米筐用法 | 以 v2trd 字段（加前收盘价）做中位数回归得到“预测中心”，再按预测中心分档；单变量分档和板块、行业作对照 |
| 估计器 | 正距离股票日中位数 → 同组当天中位数 → 全期中位数，`theta = m / ln 2` |
| 评价 | 不出排名、综合分或自动选择；全部候选结果交给研究者判断 |

时间核和序号核的市场层已经用 601 天日级中心做过预检，本任务不重复，只做交叉核对。证据在 [2026-10-08-market-layer-precheck-evidence](../reports/2026-10/2026-10-08-market-layer-precheck-evidence/)，主要结果（季度留一的平均 |log 误差|）：

| t−1 深市总成交笔数分档 K_m | 1 | 2 | 3 | 4 | 5 | 6 | 8 | 10 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 时间核 | 0.0545 | 0.0341 | 0.0328 | 0.0315 | 0.0309 | 0.0324 | 0.0310 | 0.0299 |
| 序号核 | 0.252 | 0.185 | 0.146 | 0.125 | 0.133 | 0.130 | 0.119 | 0.114 |

t−1 总成交笔数与日级 log 中心的相关系数：时间核 0.81，序号核 0.90；振幅、跳空中位数与两者基本无关。

## 2. 预检要回答的问题

1. **数据事实：** 各核股票日中心的分布、正值支持量；整数核实际能取到几个不同的组中心。
2. **机制方向：** 时间中心是否随活跃度上升；数量中心和零值比例是否随股价上升；价格、BBO 中心对股价的 log-log 斜率，以及 5 元两侧是否不同。
3. **方差分解：** log 股票日中心的变化中，股票间、日期间、残差各占多少。
4. **股票层档数曲线：** 各候选方案在 K = 1、2、3、4、5、6、8、10、12 时的留一误差，以及两个参照行。
5. **预测中心：** 米筐精简版、完整版和日线版的系数、折间稳定性、样本外拟合度。
6. **其余四个参数族的市场层：** 61 个日级中心对 t−1 市场变量的相关和 K_m 曲线。
7. **单元支持：** 股票层 × 市场层交叉后，每个单元每天的正值股票数和正值配对数。

本任务不做：101 分位点或直方图采集、L2 开盘活动量统计、核权重变化指标（需要配对分布）、结构参数、因子计算、收益或 IC。不选定最终档数，不修改设计文档。

## 3. 冻结口径

| 项目 | 固定值 |
|---|---|
| L2 配置 | `因子/algobench/configs/formal_kernel_calibration_open5m_2024_2026q2_v1.yaml`，不改任何科学参数 |
| 候选保留 | `--candidate-retention none` |
| 抽样日 | 冻结 601 日日历中第 0、10、…、600 个位置，共 61 天（见下表） |
| t−1 | accepted L1 `trading_calendar` 中的前一交易日；2024-01-02 对应 2023-12-29 |
| 股票池 | runner 输出的股票日（当天 L2 覆盖的深市普通 A 股），不按 `status` 筛选 |
| 米筐 | `model='v2trd'`、`industry_mapping='sws_2021'`、`market='cn'`；日期为 t−1 |
| 日线 | Doris `l1.daily_bar`，字段 `date, code, prev_close, open, high, low, close, volume, total_turnover, num_trades`，日期 2023-11-01 至 2026-06-30 |
| 板块 | accepted L1 `instruments.board_type` |
| 随机种子 | `20261008` |

抽样日及其 t−1（共 61 行；2024-12-30 是上次定标的极端日，2025-04-02 是普通日基准）：

```text
2024-01-02/2023-12-29  2024-01-16/2024-01-15  2024-01-30/2024-01-29  2024-02-21/2024-02-20
2024-03-06/2024-03-05  2024-03-20/2024-03-19  2024-04-03/2024-04-02  2024-04-19/2024-04-18
2024-05-08/2024-05-07  2024-05-22/2024-05-21  2024-06-05/2024-06-04  2024-06-20/2024-06-19
2024-07-04/2024-07-03  2024-07-18/2024-07-17  2024-08-01/2024-07-31  2024-08-15/2024-08-14
2024-08-29/2024-08-28  2024-09-12/2024-09-11  2024-09-30/2024-09-27  2024-10-21/2024-10-18
2024-11-04/2024-11-01  2024-11-18/2024-11-15  2024-12-02/2024-11-29  2024-12-16/2024-12-13
2024-12-30/2024-12-27  2025-01-14/2025-01-13  2025-02-05/2025-01-27  2025-02-19/2025-02-18
2025-03-05/2025-03-04  2025-03-19/2025-03-18  2025-04-02/2025-04-01  2025-04-17/2025-04-16
2025-05-06/2025-04-30  2025-05-20/2025-05-19  2025-06-04/2025-06-03  2025-06-18/2025-06-17
2025-07-02/2025-07-01  2025-07-16/2025-07-15  2025-07-30/2025-07-29  2025-08-13/2025-08-12
2025-08-27/2025-08-26  2025-09-10/2025-09-09  2025-09-24/2025-09-23  2025-10-16/2025-10-15
2025-10-30/2025-10-29  2025-11-13/2025-11-12  2025-11-27/2025-11-26  2025-12-11/2025-12-10
2025-12-25/2025-12-24  2026-01-12/2026-01-09  2026-01-26/2026-01-23  2026-02-09/2026-02-06
2026-03-03/2026-03-02  2026-03-17/2026-03-16  2026-03-31/2026-03-30  2026-04-15/2026-04-14
2026-04-29/2026-04-28  2026-05-18/2026-05-15  2026-06-01/2026-05-29  2026-06-15/2026-06-12
2026-06-30/2026-06-29
```

配置里由代码按规则生成这张表，再与上表逐行核对；不一致时停止。

## 4. 面板字段定义

面板每行是一个股票日 `(date, code)`，`date` 是抽样日 t。

**L2 中心（runner 输出）：** 每个核 `k` 的 `<k>__median`、`<k>__positive_count`、`<k>__zero_count`、`<k>__missing_count`，以及 `candidate_edge_count`。`y_k = log(<k>__median)`，只在中位数为有限正值时定义。

**股票层特征：**

| 字段 | 定义 |
|---|---|
| `log_prev_close` | log(第 t 日 `daily_bar.prev_close`) |
| `log_trades_20d` | t−1 往前 20 个交易日 log(`num_trades`) 的均值，至少 10 个有效日，否则缺失 |
| `log_amount_20d` | 同上，用 log(`total_turnover`) |
| `range_20d` | 同一窗口内 `(high−low)/prev_close` 的中位数 |
| `log_lots_per_trade_20d` | 同一窗口内 log(`volume/num_trades/100`) 的均值 |
| `rq_<style>` | t−1 的 20 个 v2trd 风格暴露 |
| `rq_<descriptor>` | t−1 的 v2trd 描述子，至少包括 `one_month_share_turnover`、`three_months_share_turnover`、`annualized_trade_value_ratio`、`daily_standard_deviation`、`cumulative_range`、`historical_sigma` |
| `rq_industry` | t−1 申万 2021 一级行业标签，由行业哑变量中唯一为 1 的列得到 |
| `log_specific_risk` | log(t−1 `get_specific_risk(horizon='daily')`)；单位未经确认，只用于相对比较 |
| `raw_beta` | t−1 `get_stock_beta(benchmark='000300.XSHG')` |
| `log_tick_move` | log(特异风险 × 第 t 日 `prev_close` / 0.01) |
| `board` | `MainBoard` 或 `GEM` |

**市场层特征（每个 t 一个值，全部取 t−1，口径同 601 天证据）：** 深市普通 A 股的 log 总成交笔数、log 总成交额、log 振幅中位数、log |开盘跳空| 中位数、log(总成交量 / 总成交笔数)；另算各自的前 5 日均值。

任何特征缺失都不填补；该股票日在用到该特征的方案中记为回退到深市共用中心，并记录原因。

## 5. 分析规格

### 5.1 组中心和留一

股票日按方案在第 t 日的特征值归档。组中心：

```text
m_g = median_t [ median_{i: g(i,t)=g} med_{i,t} ]
```

只用正值股票日；外层对“该组当天至少有一只正值股票”的抽样日取中位数。评价股票 i 时，组中心按留一计算：从每一天的组内样本中去掉股票 i 后重算。中位数沿用精确样本中位数（偶数取中间两项平均），整数核的组中心可以是半整数。

### 5.2 档位边界

- **等频：** 在全部抽样股票日上计算加权分位点，每只股票总权重为 1（每个股票日权重 1/n_i）。加权分位点取累计权重首次 ≥ p 的取值；等于边界归低档；重复边界合并，记录实际档数。
- **预测中心等距：** 只用于预测中心方案。在预测值的 1% 与 99% 加权分位点之间等宽切分，两端开口。
- **价格固定边界：** 前收盘价 5、10、20、40 元。

### 5.3 指标

对每个方案、每个 K：

- `e_i = median_t [ log m*_{g(i,t),−i} − log med_{i,t} ]`，报告跨股票的 |e_i| 中位数、均值、P90。
- `r_{i,t} = med_{i,t} / m*_{g(i,t),−i}`；`G< = 该股 r<1 的日数占比`，`G≤ = r≤1 的日数占比`；`v_i = max(G<−0.5,0) − max(0.5−G≤,0)`。报告 |v_i| 中位数和 `v_i=0` 的股票占比。
- 主结果股票等权；另附按股票有效日数加权的结果。
- 每个组的股票数、有效股票日数、正值配对数；回退股票日占比及原因。
- 整数核另报告不同组中心的个数，以及组中心为半整数的组数。
- 组中心按 2024、2025、2026H1 分年计算一次，列出各组的中心与支持量。

两个参照行使用同样的指标：

- **深市共用**：K=1，留一。
- **单股参照**：按抽样日序号奇偶分两半，一半估股票自身中心，另一半评价，再交换。价格、BBO、数量另做“股票 × 固定价格档（5/10/20/40 元）”版本。

### 5.4 股票层候选方案

| 参数族 | 方案 |
|---|---|
| 时间、序号 | 板块；申万行业；米筐 `size` 中位数 × `liquidity` 三分位（逐日）；`rq_one_month_share_turnover`；`log_amount_20d`；`log_trades_20d`；精简预测中心；完整预测中心；日线预测中心 |
| 数量 | 板块；`log_prev_close`；`log_lots_per_trade_20d`；精简预测中心 |
| 价格、BBO | 板块；`rq_size`；`log_prev_close` 等频；前收盘价 5/10/20/40 元；`log_tick_move`；精简预测中心；完整预测中心 |
| marketability | 板块；`log_prev_close` |

单变量方案和预测中心方案都按 K = 1、2、3、4、5、6、8、10、12 计算；板块、行业、2×3 网格和固定价格边界只算各自的一种分法。2×3 网格的 `size` 中位数和 `liquidity` 三分位点按 5.2 的加权规则在全部抽样股票日上计算，再逐日归档。

### 5.5 预测中心拟合

- 目标：各参数族的 `y_k`。时间核、序号核各另做一版，在精简特征上加 t−1 log 总成交笔数；按机制，序号核这一项的系数应接近 1。
- 精简特征：

| 参数族 | 特征 |
|---|---|
| 时间、序号 | `rq_size`、`rq_one_month_share_turnover`、`rq_daily_standard_deviation`、`log_prev_close` |
| 价格、BBO | `log_prev_close`、`max(log_prev_close − log 5, 0)`、`log_specific_risk`、`rq_daily_standard_deviation`、`rq_one_month_share_turnover` |
| 数量 | `log_prev_close`、`rq_size`、`rq_one_month_share_turnover` |

- 日线版（时间、序号）：`log_trades_20d`、`log_amount_20d`、`log_prev_close`、`range_20d`。
- 完整版（时间、序号、价格、BBO）：20 个 v2trd 风格加申万行业哑变量，L1 惩罚。惩罚强度在 `{0, 1e-4, 1e-3, 1e-2}` 中按外层 5 折的样本外拟合度选择，四个取值的结果都保存。
- 拟合：`sklearn.linear_model.QuantileRegressor(quantile=0.5, solver='highs')`；样本权重使每只股票总权重相同；特征用训练折的均值和标准差标准化。
- 交叉拟合：股票分 5 折（种子固定），每个股票日的预测值来自不含该股票的模型。每折训练样本超过 60,000 个股票日时，按样本权重无放回抽 60,000 个，记录抽样。
- 输出：各折系数、折间系数的最小值和最大值、样本外拟合度 `1 − Σw|y−ŷ| / Σw|y−median_w(y)|`、每个股票日的预测值。

### 5.6 机制检查

对下列组合画 20 个等频箱的箱内中位数图，并给出 Spearman 相关系数：

- 时间、序号的 `y` 对 `log_trades_20d`、`log_amount_20d`、`rq_one_month_share_turnover`、`rq_size`；
- 数量的 `y` 和零值比例对 `log_prev_close`、`log_lots_per_trade_20d`；
- 价格、BBO 的 `y` 对 `log_prev_close`，并分别在前收盘价低于 5 元和不低于 5 元的样本上做中位数回归，报告斜率；
- marketability 的 `y` 对 `log_prev_close`。

数量核另报告股票日中位数中最常见的 20 个取值，并标出与 `ln((k+1)/k)` 相等的项（容差 1e-12）。

### 5.7 方差分解

对每个核的 `y_{i,t}`：日期效应 `d_t` = 当天跨股票中位数；股票效应 `a_i` = 该股 `y_{i,t} − d_t` 的均值；残差为剩余部分。按股票等权报告三部分的方差占比，另附股票日等权版本。价格、BBO、数量另在“股票 × 固定价格档”条件下重复一次。

### 5.8 市场层（61 个日级中心）

- 日级中心 `c_t` = 当天跨股票的股票日中位数的中位数，六个核都算。
- 时间、序号的 `c_t` 与 2026-08-31 归档的 `daily_values` 逐日对比（见第 7 节验收）。
- 计算 `log c_t` 与各个 t−1 市场特征的相关系数；对每个特征按 K_m = 1、2、3、4、5、6 做季度留一的分档误差，方法与 `reports/2026-10/2026-10-08-market-layer-precheck-evidence/analyze_market_layer.py` 相同。
- 61 天只能给出粗略曲线；时间、序号仍以 601 天证据为准。

### 5.9 交叉单元支持

对每个参数族的预测中心方案和主要单变量方案，取 K ∈ {2, 3, 4, 6, 8} × K_m ∈ {1, 2, 3, 4}。市场变量：时间、序号用 t−1 log 总成交笔数；其余参数族对 5.8 中的每个市场特征都算一遍。每个单元报告：出现的抽样日数、每天正值股票数的中位数和最小值、每天正值配对数的中位数和最小值、无支持而需回退的单元日数，以及 5.3 中的 `e_i` 汇总。

## 6. 产物合同

```text
RUN_ROOT=/home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/<RUN_ID>
formal-results/grouped-calibration-precheck-szse-61d -> RUN_ROOT   # 只放符号链接
```

`RUN_ID` 建议为 `szse-61d-<短 revision>-<UTC 时间戳>`。`RUN_ROOT` 至少包含：

```text
launcher.sh  launcher.log  launcher.pid  formal.log  guard_manifest.json
run_manifest.json          # revision、配置哈希、抽样日及哈希、各阶段命令与时间
progress.json
l2/                        # runner 输出：stock_day_medians/、date_medians/、回执
inputs/rq/                 # 米筐原始返回（parquet）与 rq_fetch_manifest.json
inputs/daily_bar/          # 日线查询结果与 SQL 文本
inputs/instruments/        # 所用 L1 instruments 快照及其 manifest 哈希
panel/precheck_panel.parquet
tables/                    # 第 5 节各表，parquet 与 csv 各一份
plots/                     # 机制图、档数曲线、市场层散点
performance/l2_stage.json  # 每日墙钟、峰值内存、股票日数、候选边数
RESULT.json
evidence/SHA256SUMS
SEALED.json
```

`RESULT.json` 至少写明：`status`、业务 revision、61 个日期的完成情况、第 7 节每项检查的结果、`baseline_consistency`（与归档的一致性及差异明细）、各输入覆盖率、全部默认值清单。

## 7. 验收

| 检查 | 要求 | 不满足时 |
|---|---|---|
| L2 完成 | 61 个日期都有 `status=complete` 回执；配置哈希等于冻结配置 | 不得进入分析 |
| 计数守恒 | `all_accepted` 三个核（时间、序号、数量）：每个股票日 正值+零值+缺失 = `candidate_edge_count`；分支核三项之和不超过 `candidate_edge_count` | 不得进入分析 |
| 与归档一致 | 每个抽样日的股票日数等于 2026-08-31 归档的 `stock_day_count`；时间、序号的日级中心等于归档 `daily_values` | 记入 `baseline_consistency`，继续分析，报告开头列出差异 |
| 米筐 | 返回日期等于请求的 t−1；记录每个日期的覆盖率和缺失代码；不填补 | 覆盖率异常时报告，不补数 |
| 日线 | 第 t 日 `prev_close>0`；20 日窗口有效日数满足定义 | 记缺失原因 |
| 面板 | `(date, code)` 唯一；不含 return、label、target、future、IC 类字段 | 不得进入分析 |
| 运行 | guard 退出码 0，无 OOM；launcher 与子进程均已退出 | 按失败处理 |

只有前两项、米筐日期、面板两项全部通过，`RESULT.json` 才能写 `status=complete`。

## 8. 实施任务

全部服务器操作按 [`docs/prompts/wangly-compute-task.md`](../docs/prompts/wangly-compute-task.md) 执行：本地修改、测试、commit、push；服务器只 fetch/pull 精确 revision 后运行；不 reset、clean、stash；不使用 `/home/wenjie/...` 路径。仓库里有大量与本任务无关的未提交修改，只暂存本任务的文件。

### Task 1：配置和纯函数

**Files：**

- Create：`因子/algobench/configs/grouped_calibration_precheck_szse_v1.yaml`（抽样规则、日期表哈希、K 网格、方案登记、特征集、种子）
- Create：`因子/algobench/src/algobench/grouped_calibration_precheck.py`
- Create：`因子/algobench/tests/test_grouped_calibration_precheck.py`

纯函数至少包括：抽样日与 t−1 生成；加权分位边界与归档；带留一的分层中位数；`e_i`、`v_i`；方差分解；季度留一的市场分档误差；预测中心交叉拟合封装。

测试必须覆盖：

- 抽样日生成结果与第 3 节表格一致；
- 留一分层中位数与逐个删除后重算的暴力结果一致（含偶数样本、半整数中心、某天组内只剩被删股票的情形）；
- `v_i` 在半整数中心和 `r=1` 恰好相等时的取值；
- 重复分位边界合并、等于边界归低档；
- 市场分档误差在本仓库 601 天证据上的输出与 `market_layer_precheck.json` 一致；
- 面板禁止字段检查会拒绝 `ret_*`、`label` 等列。

本地用 `python scripts/run_windows_pytest.py --log <唯一日志路径> --timeout 300 -- 因子/algobench/tests/test_grouped_calibration_precheck.py -v --tb=short` 运行。通过后 commit、push。

### Task 2：取数与面板脚本

**Files：**

- Create：`scripts/fetch_grouped_calibration_precheck_rqdata.py`
- Create：`scripts/build_grouped_calibration_precheck_panel.py`
- Modify：`因子/algobench/tests/test_grouped_calibration_precheck.py`（面板拼接、t−1 映射、20 日窗口的合成数据测试）

米筐授权只能这样传递：本机环境变量 `RQDATAC_CONF` 经 SSH 标准输入传给远端 Python 进程，进程在内存中设置环境变量后用 `runpy` 运行服务器 checkout 中的取数脚本。授权不得写入服务器文件、launcher、日志或 manifest，也不放进 nohup 后台任务。取数作为前台短任务单独执行，结果写入 `RUN_ROOT/inputs/rq/`。参考已有的 `reports/2026-09/2026-09-24-barra-calibration-evidence/run_rq_probe.py`。

日线和 instruments 只读：日线用 `mysql --login-path="$SIRUI_DB_LOGIN_PATH"` 执行 SELECT，保存 SQL 文本和结果哈希；instruments 读 accepted L1 缓存 `$SIRUI_OUTPUT_ROOT/algobench/anchors/raw/reference/instruments`，并核对其 manifest 哈希。

测试通过后 commit、push。

### Task 3：分析脚本

**Files：**

- Create：`scripts/run_grouped_calibration_precheck_analysis.py`
- Modify：测试文件（在小型合成面板上端到端跑一遍，检查所有表和 `RESULT.json` 字段）

脚本只读面板和配置，生成第 5 节全部表、图和 `RESULT.json`。结果按 `scheme_id` 和登记顺序排列，不按表现排序，不输出“最优”标记或综合分。测试通过后 commit、push，记录 `EXPECTED_REVISION`。

### Task 4：服务器预检与 L2 金丝雀

1. 按通用流程完成服务器检查、部署、环境核对和重任务检查。
2. 确认 accepted L1 缓存存在：`$SIRUI_OUTPUT_ROOT/algobench/anchors/raw/reference/trading_calendar`，并覆盖 2023-11-01 至 2026-06-30。
3. 金丝雀只跑 2025-04-02 和 2024-12-30 两天，在 guard 下逐日调用：

```bash
python scripts/run_open5m_kernel_calibration_szse_history.py \
  --config 因子/algobench/configs/formal_kernel_calibration_open5m_2024_2026q2_v1.yaml \
  --start-date "$DAY" --end-date "$DAY" \
  --output-root "$RUN_ROOT/l2" \
  --scratch-root "$SCRATCH_ROOT/l2" \
  --reference-root "$SIRUI_OUTPUT_ROOT/algobench" \
  --revision "$EXPECTED_REVISION" \
  --candidate-retention none
```

guard 参数按通用流程：`--memory-max 100G`、`--lock-name heavy_task`、`--watchdog-timeout 7200`、`--watchdog-check-interval 30`、`--watchdog-cpu-progress`，watchdog 路径指向 `progress.json`。launcher 读取日期列表文件，每完成一天更新 `progress.json`。

4. 金丝雀验收：两天的回执完整；计数守恒；与归档的股票日数、日级中心对比结果已记录；连续两次单日调用写入同一个 `l2/` 没有覆盖或破坏前一天的回执。若 runner 不支持同一输出根下的连续单日调用，改为每天一个子目录 `l2/date=<DAY>/`，并在 `run_manifest.json` 记录。
5. 记录两天的墙钟时间和峰值内存。上次定标中，2025-04-02 业务耗时 25.5 秒，2024-12-30 为 55.9 秒，只作参考。

### Task 5：其余 59 天

用同一 revision、同一配置和同一 guard 参数跑剩余 59 天（金丝雀两天的回执复用，不重算）。运行中每 30–50 秒用短 SSH 检查 PID、CPU/RSS、日志、guard 和 `progress.json`。OOM 或 watchdog 触发时停止并报告，不提高资源值、不改 worker 数。

### Task 6：取数、面板与分析

1. 前台执行米筐取数（61 个 t−1 日期，每个日期取 `get_factor_exposure`、`get_descriptor_exposure`、`get_specific_risk`、`get_stock_beta`）。
2. 执行日线和 instruments 只读查询。
3. 生成面板，执行第 7 节的面板检查。
4. 运行分析脚本，可以在 guard 下运行。
5. 生成 `evidence/SHA256SUMS`（至少包括 launcher、guard manifest、`RESULT.json`、`run_manifest.json`、`rq_fetch_manifest.json`、面板文件），执行 `sha256sum --check`，写 `SEALED.json` 后不再修改 `RUN_ROOT`。

### Task 7：回传与报告

1. 把 `RESULT.json`、`tables/`、`plots/`、`performance/`、`run_manifest.json`、`SHA256SUMS` 复制到本地 `reports/2026-10/<日期>-grouped-calibration-bucket-precheck-evidence/`。面板文件不超过 20 MB 时一并复制，否则只记录服务器路径和哈希。
2. 写 `reports/2026-10/<日期>-grouped-calibration-bucket-precheck.md`：按第 2 节七个问题依次列出结果表和图，开头写明与归档的一致性。报告只陈述数据结果，不推荐最终档数，不改设计文档。
3. 证据与报告作为一个 commit 提交、push。

## 9. 汇报要求

按 `docs/prompts/wangly-compute-task.md` 的十项分别汇报，另外单列：

- 61 天中与归档不一致的日期及差异；
- 米筐覆盖率和缺失原因；
- 预测中心拟合中实际使用的惩罚强度和训练抽样；
- 本计划没有写明、由执行者选定的全部默认值。

结果不需要同步到 `wenjie`，不执行跨账户同步。
