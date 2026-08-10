# Open3m 全部新委托分母口径研究报告

## 核心结论

1. `_c_all = activity_count / window_total_count` 已完整派生，并保留了 `_c_cond` 和 `coverage_count`。`_c_all` 只表示“全部有效去重新委托中的可观察算法痕迹代理/下界”，不是真实算法订单占比。
2. 换分母不能解释 2026Q2 异常。Q2 相对其余 304 日的中位 Rank_IC premium 约为 5.8%–6.5%；换分母对这个 premium 的中位贡献只有 -0.05%至 -0.01% 左右。
3. Q2 异常是普遍的横截面符号翻转，不是单一隔日 target 的定义问题：54 个因子中，D2 open 有 41 个“Q2 为正、长期为负”，D2 open3m VWAP 有 38 个，D1 09:44–09:45 VWAP 有 45 个。
4. coverage 在 Q2 确实较高，但“coverage 上升幅度”与“换分母后 Q2 Rank_IC premium 变化”的横截面关联很弱。按订单数加权的 Pearson 相关仅为 D2 open 0.189、D2 open3m 0.130、D1 09:44–09:45 -0.020；Spearman 分别仅为 0.054、0.034、0.112。
5. 对个别低 coverage 因子，换分母仍是重大改口径。例如 Q2 D2-open Rank_IC：`f17_split_c` 从 -0.0029 变为 0.0250，`f18_merge_c` 从 0.0096 变为 0.0334，`f21_repburst_c` 从 -0.0003 变为 0.0175。因此 `_c_all` 必须作为主口径，但它不是 Q2 整体异常的根因。

## 口径与验收

- 时间窗口：`[09:30,09:33)`。
- `window_total_count`：窗口内所有有效、去重后的新委托数；成交、撤单和同一订单的生命周期消息不重复计数。
- 原始 L2 读取、订单生命周期重建、scorer 重算：均为 0。
- 产出：364 日、1,046,287 个 stock-day、55 个派生因子，其中正式 IC 表按预注册排除 `c04_oneshot_c`，保留 54 个。
- 全部 364 日中，55 个因子的 `window_total_count` 逐行完全一致。
- 最大恒等式误差：原因子对诊断 `share_count` 为 0，`activity/determinable` 为 0，`determinable/window` 为 0，`c_cond×coverage=c_all` 为 `1.11e-16`。
- 正式运行用时 159.58 秒，派生/IC 阶段使用 16 进程。

## 三个 target 的 54 因子中位数

下表每个数字是 54 个因子的横向中位数，不是综合因子的 IC。逐因子正式表中 `IC / Rank_IC / ICIR` 已相邻放置。

| target | period | IC cond → all | Rank_IC cond → all | ICIR cond → all | 中位 ΔRank |
|---|---|---:|---:|---:|---:|
| D2 open | 2026Q2 | 0.04561 → 0.05265 | 0.02186 → 0.03008 | 0.13781 → 0.20797 | +0.00326 |
| D2 open | 2026 YTD | 0.00002 → 0.00555 | -0.02507 → -0.01822 | -0.18537 → -0.11353 | +0.00063 |
| D2 open | 2025–2026-07-31 | -0.00846 → 0.00038 | -0.03303 → -0.02617 | -0.25002 → -0.19118 | +0.00098 |
| D2 09:30–09:33 VWAP | 2026Q2 | 0.04912 → 0.05294 | 0.02637 → 0.03264 | 0.17727 → 0.24392 | +0.00309 |
| D2 09:30–09:33 VWAP | 2026 YTD | 0.00145 → 0.00586 | -0.02298 → -0.01768 | -0.15920 → -0.11591 | +0.00062 |
| D2 09:30–09:33 VWAP | 2025–2026-07-31 | -0.00380 → 0.00371 | -0.02802 → -0.02111 | -0.21836 → -0.15821 | +0.00097 |
| D1 09:44–09:45 VWAP | 2026Q2 | 0.04759 → 0.04604 | 0.03751 → 0.03302 | 0.30108 → 0.27790 | -0.00099 |
| D1 09:44–09:45 VWAP | 2026 YTD | 0.01437 → 0.01349 | -0.00177 → -0.00299 | -0.00994 → -0.01696 | -0.00084 |
| D1 09:44–09:45 VWAP | 2025–2026-07-31 | 0.00706 → 0.00701 | -0.01472 → -0.01495 | -0.11563 → -0.12058 | +0.00004 |

## Q2 异常的直接 non-Q2 对照

为避免“Q2 与包含 Q2 的长期期间”相比产生循环稀释，另外从日度 IC 表中直接定义 304 个 full-nonQ2 交易日，并计算 `Q2 mean Rank_IC - nonQ2 mean Rank_IC`。

| target | premium under `_c_cond` | premium under `_c_all` | 换分母对 premium 的贡献 |
|---|---:|---:|---:|
| D2 open | +0.06365 | +0.06260 | -0.00014 |
| D2 09:30–09:33 VWAP | +0.06094 | +0.05842 | -0.00014 |
| D1 09:44–09:45 VWAP | +0.06458 | +0.05822 | -0.00051 |

换成 2026 年内 non-Q2 的 71 日作对照时，D2 open 的中位分母贡献仅 +0.00003，D2 open3m 仅 +0.00001，D1 09:44–09:45 为 -0.00042，结论不变。

## Coverage 的两种汇总权重

- `coverage_mean_stockday_equal`：先对每个 stock-day 计算 `determinable/window`，再对 stock-day 等权平均。这一口径更接近日度横截面 IC 的样本权重。
- `coverage_mean_order_weighted`：`sum(determinable_total_count) / sum(window_total_count)`，高订单数 stock-day 获得更大权重。用户先前给出的 coverage 数字是这一口径。

| factor | 长期 order-weighted | Q2 order-weighted | 长期 stock-day equal | Q2 stock-day equal |
|---|---:|---:|---:|---:|
| f18 | 42.9710% | 49.6093% | 31.3526% | 36.4122% |
| f20 | 17.6801% | 19.7840% | 19.4735% | 21.9367% |
| f52 | 14.7162% | 17.0980% | 12.4301% | 14.6519% |

54 个因子的 Q2-minus-full coverage gap 平均值：stock-day 等权 +2.08 个百分点，订单数加权 +1.81 个百分点。因此“Q2 coverage 更高”是真实事实，但它并未制造出 6% 左右的 Q2 Rank_IC premium。

## 经济含义

长期 `_c_all` 的中位 Rank_IC 在三个 target 上均为负（D2 open -0.0262、D2 open3m -0.0211、D1 09:44–09:45 -0.0150）。如果因子值越高表示可观察算法痕迹越多，这个长期符号与“低算法关注标的获得流动性折价/风险补偿”方向一致。

但 Q2 三个 target 的中位 Rank_IC 全部翻为正。因此不能把现有原始 IC 直接解释为稳定的流动性折价；它仍可能更多表示高价、高流动性、机构/算法参与型标的的共同风格暴露。换分母后 Q2 异常仍然存在，说明后续根因诊断应聚焦市场横截面风格/流动性状态，而不是继续调整 coverage 分母。

coverage 本身也不是纯技术噪声：它的中位 Rank_IC 在 Q2 对 D2 open 为 +0.0280、对 D2 open3m 为 +0.0286，长期却只有 +0.0062/+0.0075。这说明“哪些订单能被该 scorer 判断”在 Q2 也带有市场状态信息。研究中应同时保留 `_c_cond` 和 coverage，但主因子使用 `_c_all`。

## 综合“算法关注度”的后续口径

54 个 `_c_all` 不能直接相加，因为同一订单可同时命中重挂、拆单、队列和连续运行痕迹。建议把最终指标分两层：

1. 底层准确去重：在订单级保存 54 个痕迹的 bitmask 或分数向量，用 `any(trace)` 统计去重后的可识别痕迹订单数；若为连续分数，可用逐订单 `max(score_k)` 或经校准的 `1-∏(1-p_k)`，再除以 `window_total_count`。
2. 如果暂时只有面板级因子：先按经济行为族分组（重挂/拆单/连续运行/队列/成本与冰山/反应性），族内用 rank-PCA 或带正则的单调 latent score 降维，族间再合成。这只是“关注强度潜变量”，不能冒充去重后订单占比。

针对“低关注流动性折价”假设，不应只看线性 IC。应对 `_c_all` 的底部 5%/10%/20% 单独做非线性分组，并先对市值、价格、换手、成交额、买卖价差、波动率、停牌/涨跌停和开盘 gap 做中性化。否则“算法关注”会与普通流动性/大盘风格混在一起。

## 主要产出

- `results/comparison_by_denominator_valid_54_with_coverage_weights.csv`：主对照表，每行同时包含 cond/all 的 IC、Rank_IC、ICIR 与两种 coverage 权重。
- `results/comparison_table_long_valid_54.csv`：54 因子 × 3 target × 3 period × 2 分母口径的长表。
- `results/q2_vs_nonq2_denominator_attribution_valid_54.csv`：不包含 Q2 的直接对照与分母归因。
- `coverage/coverage_summary_both_weightings.csv`：stock-day 等权和订单数加权 coverage。
- `coverage/coverage_ic_summary.csv`：coverage 本身对三个 target 的 IC。
- `derived_panel/month=YYYY-MM.parquet`：服务器上的 19 个月度派生面板，没有覆盖原面板。
