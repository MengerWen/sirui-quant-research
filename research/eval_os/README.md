# Phase 2 Layer 1 研究评估与台账

从仓库根目录运行 Python（服务器先 `source scripts/server-env.sh`）。仅依赖 NumPy、pandas、SciPy 与标准库；不导入旧 09:35 流水线。输入是上游已做 PIT 对齐的面板，不负责取数、训练、订单撮合、组合复利回测或批次多重检验。

```python
from research.eval_os.causality import verify_generator_causality
from research.eval_os.evaluate import evaluate_cross_section, evaluate_time_series, evaluate_events
from research.eval_os.telemetry import data_funnel_report, evaluate_execution_diagnostics
from research.eval_os.ledger import Ledger

# panel: 每个决策日、证券唯一一行；forward_return 是从决策点起的未来收益标签。
verify_generator_causality(signal_generator, generator_inputs, cutoff_dates,
                           label_columns=["forward_return", "return_5d"])
result = evaluate_cross_section(panel, top_k=100, industry="industry", styles=["size", "beta"],
                                decay={"5d": "return_5d"}, decay_horizons={"5d": 5},
                                overnight="overnight_return", intraday="intraday_return")
# 单标的：signal 是决策时刻仓位，+-1 是方向，0 为空仓；收益按已对齐的未来窗。
timing = evaluate_time_series(index_panel, horizon=1)

ledger = Ledger(local_ledger_root)
ledger.append(dict(card_id="first-probe", hypothesis_id="h1", stage="stage0_probe",
                   dev_cutoff="2025-09-30", max_date="2025-09-29", status="candidate",
                   diagnostic_only=False, trial_count=1, metrics=result["summary"]),
              daily_returns=result["daily"]["top"], dates=result["daily"].index)
```

## 统计及数据契约

- `date` 是有序决策观测（跨日通常为交易日；日内可传决策时间戳）。调用方须在 I/O 处截断 Dev 数据、标签成熟日和行业快照；评价器不读取外部数据、不能证明数据源的可用时间。截断测试要求 `generator_fn(frame)` 返回输入索引对齐的 Series/DataFrame。每个 cutoff 必须真实截掉未来行；已预生成的未来标签需要声明并逐列投毒验证，默认识别 `forward_return`。对生成器未声明的外部数据、隐藏共享状态与 PIT 来源仍需上游审计。
- 横截面缩尾 Pearson 在当日 `signal`/指定目标列各自按分位数缩尾后计算，Spearman 用原始有效配对的平均秩。FWL 使用同日行业哑变量（或截距）和风格投影，删去该行缺失暴露，先对 x 按 `fwl_winsor`（默认 1%/99%，取内侧实际分位点；None 关闭）缩尾，残差本身不再缩尾，HAC 直接对残差 IC 序列计算。所有缺失的 IC 日期保留在 `daily`，不压缩 HAC 日距。
- Top/Bottom 排序只依赖事前信号与可交易性，以证券键稳定打破同分，K/q 两尾不重叠；标签无效不补选。`top`、`bottom` 是各腿已知收益等权均值，`bottom` 是尾部标的收益，`spread=top-bottom`，`top_excess=top-market`。市场基准 `market` 按全部当日可交易股票的已知目标均值计算，与信号是否有效无关；`eligible_n` 仍为信号有效的可交易数，`market_eligible_n` 是不依赖信号的可交易数。每日同时报告 eligible/priced 各计数，不能将缺失价格当零或把条件均值称为实际可执行收益。分位组按同日信号平均秩而非全期标签。集中度采用冻结长腿权重的已知逐股正累计贡献，`effective_holdings` 为等权长腿的 (1/\sum w_i^2)。
- 可选 mask 列：`halted`、`st`/`is_st`、`listing_days`、`limit_up`、`limit_down`、`open_limit_up`、`buy_blocked`。ST 两别名同时存在时，已知状态冲突直接报错；仅一侧已知时用已知值。显式 `exclude_st=True` 必须提供其中之一；缺字段直接报错。若有 `price_return`，还须有精确 `limit_pct` 或 `board`（`main`/`chinext`/`star`/`bse`）。板块阈值为近似双侧保守筛选（主板 ST 5%、主板 10%、创业板 2020-08-24 起 20%、此前 10%，科创 20%、北交 30%），实际涨跌停须优先提供 PIT limit_pct 与事前交易状态；无 tick/L2 不声称撮合成功。提供的 nullable 状态未知时 fail-closed（`st` 在含 ST 对照中不筛）；其他未提供列则不应用该项。`min_listing_days=60` 可调。
- `horizon` 是持有长度（决策观测单位），`periods_per_year` 必须与观测频率匹配。`statistics` 默认以持有长度为重叠长度，Newey-West Bartlett lag 至少取重叠长度减一/显式更高 lag，以数据最长可用 lag 为上限；`hac_lag_requested` 与实际 lag 分列。重叠长度大于 1 时，标准误、HAC t、年化风险一致使用 `max(重叠长度 × 单期方差, HAC 长期方差)`；这是针对白噪声增量的保守重叠校正，并非任意依赖结构的理论上界。非重叠（含稀疏不重叠窗口）使用 `overlap_horizon=1`，保留 Bartlett SE，年化风险仍不低于单期方差对应风险；强正自相关的 HAC 长方差可能超过下界。恒定样本方差为 0，t/IR 不可定义。年化均值使用 `periods_per_year/horizon`。成本序列按每个观测期计贡献；窗口记账用同时活动窗口数作为重叠长度，逐期标记用 1。对于日内/日频混合衰减，只有给出 `decay_horizons` 的曲线才报告 HAC/年化值，不猜测标签单位。
- **换手与成本**：`two_way_turnover=sum(abs(Δw))`（全额换仓 2），`one_way_turnover=0.5*two_way_turnover`（全额换仓 1）。旧 `turnover` 为双边别名；与旧版本不同，首次入场及空仓进出计入。不计现金为交易额。一侧费率 1bp 对买或卖的成交名义额各收 0.0001，成本 = 双边换手 × bps × 1e-4。默认 `cost_bps=(0,5,10,20)`，可自由指定；每日 `cost.<rate>.cost/net_gross/net_excess` 与 summary 的 `cost_ladder` 对应。`excess_break_even_bps` 按超额、`gross_break_even_bps` 含市场或标的收益，旧 `break_even_bps` 为 gross 别名；在有效配对日用总收益除以总成交额计算。`total_two_way_turnover`、`priced_day_two_way_turnover`（超额在当前情景中可估计的日）、`unpriced_day_turnover_share` 单列；`full_turnover_conservative_break_even_bps` 和 `full_turnover_gross_break_even_bps` 以全部交易额为分母、仅已知收益为分子，表示未知收益零记账情景而非最坏损失下界。
- **持有期**：在完整观测日历上，每 `rebalance_every` 日发起一份、持有 `horizon` 日；每份名义资金为 1/ceil(horizon/rebalance_every)，同时到期与新进持仓按标的净额成交，其他分仓不换。日历须包含所有实际决策观测（无信号可用 NaN，只是不新建仓）。若提供同执行区间逐期标的收益 `daily_target`，对所有存量持仓按固定名义权重计当期收益，不能因今日信号缺失而抹去损益；仅有前向标签时只能将资本加权的窗口收益记于入场日（不是实际逐日净值），成本仍按分仓换手扣减；两种口径由 `return_basis` 明示。横截面逐期基准按可交易池乘实际资金利用率，单标的每个有效调仓决定（含零仓位）加入一份满仓基准，按相同分仓资金与到期日核算；`benchmark_capital_utilization` 明示基准利用率，未知信号不开新基准分仓。未强制期末平仓、未复算市值漂移或锁死日的实际退出；`ending_gross_weight` 和每档假设平仓成本单列。单标的诊断 `return_` 仍按原始窗口，成本阶梯按上述组合口径。
- **缺失与稀疏事件**：每日/汇总报告 `top_missing_exit_n/rate`、底部缺失退出及 `top_tied_or_zero_share`。选股条件均值保留供对照，成本序列遇持仓缺失收益默认 NaN，不补选、不假装零回报；可指定负值 `missing_exit_penalty` 做保守情景，前向窗或逐期标记收益缺失均按绝对持仓权重计损；空头腿的标的收益用反号惩罚，原始缺失计数不变。`evaluate_events` 默认只交易正且有限信号，也支持负/非零信号（仍为多头事件）或显式布尔触发列 `event`。仅在触发且合格时等权分配当日分仓，空窗持现金，报告触发数、并发、窗口超额命中率、资金利用率及成本阶梯。每日与汇总的 `event_raw_priced_n`（旧 `event_priced_n` 别名）、`event_penalty_substituted_n`、`event_scenario_priced_n`（包含有基准的情景超额）分别计数；单票集中度除次数占比外，提供累计入场资金占比及并发持仓峰值单票绝对权重。
- **漏斗与执行体检**：横截面及事件结果自动附 `data_funnel`，记录逐级及单项剔除、留存、未知状态、交易所×年份日均有效股和布尔阳性率；后验目标缺失只计覆盖、不决定入场。逐步、累计、交易所×年份局部剔除超过留存量时分别告警，不连坐整删。显式交易所简称标准化；空值按代码推断。`evaluate_execution_diagnostics` 汇总已知触及/成交、未知占比、覆盖及已成交与未成交的签名收益差，不推断未提供的成交。信号自相关为相邻决策日共同股票 Pearson 的均值，正且小于 1 时按 AR(1) 估算半衰期（同决策单位）。
- `all_including_st` 与 `ex_st` 为两套事前筛选，`central` 为同日剔除极端收益后**固定原持仓**的事后条件均值，`central_days` 为剔除极端市场收益日的诊断；不能把它们当可交易风控。隔夜、日内列须由调用者按指定目标的同一未来窗提供，分别用冻结持仓及目标/两组件同时有值的行得到归因；`attribution_target` 与 `attribution_residual` 报告配对目标与目标减两组件的差（包括可能的复利交互或窗口错配），不强行分摊。未提供两列则 `overnight_split="not_provided"`。时序模式有资产基准及相对收益、基于标的尾部的常规日对照，ST 分解不适用。
- 时序总收益/最大回撤基于已知收益；缺价断段，未声称连续真实净值，`horizon>1` 使用 `log1p(r)/h` 日等价代理，不是重叠真实组合。`summary` 的不可估计值为 JSON `null`，每日表保留 NaN。不得用该 Layer 1 代替 Layer 2 逐日持仓及成交回放。

## 台账协议

存储根使用本地 NTFS/ext4（不在 S3FS/FUSE 等非原子锁文件系统直接写）。`baseline.json` 固化 1385；`cards/{card_id}.json` 不可变，跨进程锁覆盖状态检查和发布，完整临时文件通过无覆盖硬链接原子提交。可选 `returns/{card_id}.npy`（无日期）或 `returns/{card_id}.npz`（收益与日期同包）；带日期须长度一致、严格递增、无 NaT、符合 Dev 截止，日期型 Series 索引自动绑定/核对。卡内存相对路径、长度、SHA-256、日期边界；`read_returns(id, with_dates=True)` 返回 `(values, dates)`，兼容旧 npy 及旧卡内的 decision_dates/dates。先提交收益、语义摘要 `index/{card_id}.json`，最后提交卡（签收标记）；只读方忽略无卡孤儿索引，同 id 同内容可重试，不允许修改已发布内容。索引保留聚合指标、机制、样本、健康、成本、归因、结论、SHA 和路径，按字段语义剥离逐日明细而非按字节截断。历史已验证资产用 `Ledger.register_asset({"asset_id": ..., ...})` 写入独立 `assets/`，不计新试错。不要人工删除锁文件或覆盖已发布文件。

只读扫描（支持多个根目录和 `--mechanism/--status/--source/--keyword/--anomaly` 过滤，`--format json` 输出机读格式），旧卡即时投影、不落盘回填：

```powershell
python -B scripts/research_view.py <ledger_dir> --format markdown
```

`-B` 避免首次运行生成 Python 字节码缓存。读取索引时核对权威卡字节 SHA-256 与关键身份/试验次数字段；不匹配直接报错，不以错误索引补写原卡。

所有卡要求 `card_id`、`hypothesis_id`、`stage`、`dev_cutoff`、`diagnostic_only`、`trial_count`。`dev_cutoff<=2025-09-30`；若提供 `date`/`max_date`（研究观测日、非创建日），也不得超过卡的截止日。不论是否附收益，`decision_dates`/`dates` 都须是无歧义的日或更细精度、严格递增且不越界的日期序列，两者同时提供须一致；月、年、周精度均拒绝。Stage 0/1 要求正式状态 `candidate/active/promoted/eliminated`、`metrics`、正试验次数；`diagnostic` 要求 `diagnostic_only=true`、次数 0、`note`（只读笔记可省略 `status`）。`ci_failed` 要求 `failed/eliminated` 与五种 `death_cause` 枚举之一。仅非诊断新试验计入 `Ledger.totals()`，不可复活正式淘汰的假说。

## 函数级复用评核

唯一候选 `因子/algobench/src/algobench/ml/szse344_comparison_metrics.py` 顶层依赖旧执行通道，故不从运行模块 import：

- `paired_hac`：复用其有限配对、缺失日零中心残差与 Bartlett 权重公式，改为单序列对零；单测对原函数逐数值匹配 SE/t。
- `rank_quality`：沿用日内平均秩分组公式，扩展可配置 K 分位和信号独立的选股边界；洁净同分输入与原函数比较。
- `path_risk`：沿用缺价断段概念，时序回撤对原函数核验；`longest_run` 为原函数测试辅助，不引入运行代码。
- `return_profile` 依赖旧 `metrics(accumulator(...))` 且含固定 252 频率，不能原封复用；本模块按独立 horizon/频率合约计算。
- `holm` 属批次检验，后置；`factor_lab/evaluate.py` 与 `intraday_n04_ledger.py` 明确不复用。

资源：单进程按日分组、日内数组/线性代数向量化；不需要 Doris、服务器计算、线程池或全样本模型。Windows 隔离入口限制 BLAS 原生线程为 1。真实尺度仅用合成面板，不计科研试错次数。
