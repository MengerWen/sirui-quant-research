# Phase 2 Layer 1 研究评估与台账

从仓库根目录运行 Python（服务器先 `source scripts/server-env.sh`）。仅依赖 NumPy、pandas、SciPy 与标准库；不导入旧 09:35 流水线。输入是上游已做 PIT 对齐的面板，不负责取数、训练、订单撮合、组合复利回测或批次多重检验。

```python
from research.eval_os.causality import verify_generator_causality
from research.eval_os.evaluate import evaluate_cross_section, evaluate_time_series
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
              daily_returns=result["daily"]["top"])
```

## 统计及数据契约

- `date` 是有序决策观测（跨日通常为交易日；日内可传决策时间戳）。调用方须在 I/O 处截断 Dev 数据、标签成熟日和行业快照；评价器不读取外部数据、不能证明数据源的可用时间。截断测试要求 `generator_fn(frame)` 返回输入索引对齐的 Series/DataFrame。每个 cutoff 必须真实截掉未来行；已预生成的未来标签需要声明并逐列投毒验证，默认识别 `forward_return`。对生成器未声明的外部数据、隐藏共享状态与 PIT 来源仍需上游审计。
- 横截面缩尾 Pearson 在当日 `signal`/`forward_return` 各自按分位数缩尾后计算，Spearman 用原始有效配对的平均秩。FWL 使用同日行业哑变量（或截距）和风格投影，删去该行缺失暴露，残差本身不再缩尾，HAC 直接对残差 IC 序列计算。所有缺失的 IC 日期保留在 `daily`，不压缩 HAC 日距。
- Top/Bottom 排序只依赖事前信号与可交易性，以证券键稳定打破同分，K/q 两尾不重叠；标签无效不补选。`top`、`bottom` 等是各腿已知收益等权均值，`bottom` 是尾部原始收益，`spread=top-bottom`，`top_excess=top-market`。每日同时报告 eligible/priced 各计数，不能将缺失价格当零或把条件均值称为实际可执行收益。分位组按同日信号平均秩而非全期标签。集中度采用冻结长腿权重的已知逐股正累计贡献，`effective_holdings` 为等权长腿的 (1/\sum w_i^2)。
- 可选 mask 列：`halted`、`st`、`listing_days`、`limit_up`、`limit_down`；若有 `price_return`，还须有精确 `limit_pct` 或 `board`（`main`/`chinext`/`star`/`bse`）。板块阈值为近似双侧保守筛选（主板 ST 5%、主板 10%、创业/科创 20%、北交 30%），实际涨跌停须优先提供事前交易状态；无 tick/L2 不声称撮合成功。提供的 nullable 状态未知时 fail-closed（`st` 在含 ST 对照中不筛）；未提供列则不应用该项。`min_listing_days=60` 可调。
- `horizon` 是持有长度（决策观测单位），`periods_per_year` 必须与观测频率匹配。Newey-West Bartlett lag 至少取 `horizon-1`/显式更高 lag，以数据最长可用 lag 为上限；`hac_lag_requested` 与实际 lag 分列。年化风险使用 `max(h × 单期方差, HAC 长期方差)`，年化均值使用 `periods_per_year/h`，避免重叠标签直接乘 `sqrt(252)`。对于日内/日频混合衰减，只有给出 `decay_horizons` 的曲线才报告 HAC/年化值，不猜测标签单位。
- `turnover` 为长腿权重绝对变化之和（单次全换仓为 2，即买与卖各 1）；首次及无有效篮子的相邻日无估值。时序为仓位绝对变化。盈亏平衡成本按单向交易名义金额 bps，分母与分子同有效日期，重叠收益按 `horizon` 平摊；不是实际成本模型。信号自相关为相邻决策日共同股票 Pearson 的均值，正且小于 1 时按 AR(1) 估算半衰期（同决策单位）。
- `all_including_st` 与 `ex_st` 为两套事前筛选，`central` 为同日剔除极端收益后**固定原持仓**的事后条件均值，`central_days` 为剔除极端市场收益日的诊断；不能把它们当可交易风控。隔夜、日内列须由调用者按同一未来窗提供，分别用冻结持仓得到归因；组件复利交互不强行分摊。未提供两列则 `overnight_split="not_provided"`。时序模式有资产基准及相对收益、基于标的尾部的常规日对照，ST 分解不适用。
- 时序总收益/最大回撤基于已知收益；缺价断段，未声称连续真实净值，`horizon>1` 使用 `log1p(r)/h` 日等价代理，不是重叠真实组合。`summary` 的不可估计值为 JSON `null`，每日表保留 NaN。不得用该 Layer 1 代替 Layer 2 逐日持仓及成交回放。

## 台账协议

存储根使用本地 NTFS/ext4（不在 S3FS/FUSE 等非原子锁文件系统直接写）。`baseline.json` 固化 1385；`cards/{card_id}.json` 不可变，跨进程锁覆盖状态检查和发布，完整临时文件通过无覆盖硬链接原子提交。可选 `returns/{card_id}.npy` 先提交并在卡内带相对路径、长度、SHA-256；回读使用 `read_returns` 验真。日历身份由调用方随卡片记录（顺序与 `daily` 一致）。卡片前进程异常只可能留下未签收返回文件或隐藏 pending 文件；同 id 同内容的返回文件可重试，不允许修改已发布卡片。不要人工删除锁文件、覆盖卡片或返回文件。

所有卡要求 `card_id`、`hypothesis_id`、`stage`、`dev_cutoff`、`diagnostic_only`、`trial_count`。`dev_cutoff<=2025-09-30`；若提供 `date`/`max_date`（研究观测日、非创建日），也不得超过卡的截止日。Stage 0/1 要求正式状态 `candidate/active/promoted/eliminated`、`metrics`、正试验次数；`diagnostic` 要求 `diagnostic_only=true`、次数 0、`note`（只读笔记可省略 `status`）。`ci_failed` 要求 `failed/eliminated` 与五种 `death_cause` 枚举之一。仅非诊断新试验计入 `Ledger.totals()`，不可复活正式淘汰的假说。

## 函数级复用评核

唯一候选 `因子/algobench/src/algobench/ml/szse344_comparison_metrics.py` 顶层依赖旧执行通道，故不从运行模块 import：

- `paired_hac`：复用其有限配对、缺失日零中心残差与 Bartlett 权重公式，改为单序列对零；单测对原函数逐数值匹配 SE/t。
- `rank_quality`：沿用日内平均秩分组公式，扩展可配置 K 分位和信号独立的选股边界；洁净同分输入与原函数比较。
- `path_risk`：沿用缺价断段概念，时序回撤对原函数核验；`longest_run` 为原函数测试辅助，不引入运行代码。
- `return_profile` 依赖旧 `metrics(accumulator(...))` 且含固定 252 频率，不能原封复用；本模块按独立 horizon/频率合约计算。
- `holm` 属批次检验，后置；`factor_lab/evaluate.py` 与 `intraday_n04_ledger.py` 明确不复用。

资源：单进程按日分组、日内数组/线性代数向量化；不需要 Doris、服务器计算、线程池或全样本模型。Windows 隔离入口限制 BLAS 原生线程为 1。真实尺度仅用合成面板，不计科研试错次数。
