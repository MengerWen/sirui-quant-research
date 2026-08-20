# 历史条件基准与因子 8/9 设计

本批将历史校准与当日评分分开。`scripts/build_hist_baselines.py` 只读已标准化的日级观察 parquet，不访问 Doris、RQData、收益标签或 IC。它对每个目标日 `d` 只纳入固定训练期内且满足 `d' < d` 的观察，并在 `hist_baselines/hist_baseline_v1/date=.../` 下分别写出活动率、条件撤单强度和条件寿命分布。每行同时保存 `effective_date`、严格小于它的 `version_date`、条件键、历史样本数与 `calibration`。

活动率以同股票×距 09:30 的固定日内桶估计历史中位数。条件撤单基准保存历史局部强度的均值和标准差；条件寿命基准保存精确中位数与固定寿命直方图，供 scorer 还原短尾 CDF。条件键由流动性组、日内桶、方向、价差桶、相对大小桶与 BBO 距离桶组成。当 stock 条件历史达不到运行参数指定的最小样本数时，使用同流动性组×同条件历史，并显式写为 `calib_histmed_liqfallback`。不将 fallback 数值写入 `calib_histmed_stock` 列。

`formal_primitives` 将支持标量历史活动率或日内分段活动率，计算 `Delta tau = integral lambda du` 及其 stretched-exponential kernel。新值只登记为 `clock_activity`，既有 YAML 列名保持不变。

`formal_engine` 为 scorer 携带当日基准 bundle。缺少所需基准时，因子 8/9 当日动态记为 `blocked` 并保持 NaN；一旦传入任何 `version_date >= current_date` 的基准，引擎直接拒绝，不允许降级继续。因子 8 对正向标准化超额做 `sat`；因子 9 先以条件中位数做硬门，只对更短寿命计算 `-Phi^-1(F)` 并乘撤单比例。

离线验证覆盖：已知中位数、当日极端值不能改变当日基准、fallback 校准标记、基准版本日强校验、以及因子 9 的“越短越高、中位数及以上为 0”形状。
