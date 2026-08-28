# Open5m 撤单延时新因子方法研究

## 结论

不应把 `1s`、`1.5s`、`2s`、`3s` 或任何整数秒写成唯一的撤单标签。建议把每个股票日的“订单年龄—撤单行为”作为一条函数，用完整 `[0,300s)` 风险集修正曲线生成一个受控的多通道、多尺度因子库。实现上同时保留：

1. 不依赖已观察峰位的固定 spline / wavelet 字典；
2. 严格在每个训练窗口内学习的峰值核和 FPCA 投影；
3. 首次撤单、撤单数量与撤单消息三种不同含义的过程；
4. 买卖两侧原始值、总强度和方向差，而不是只保留一个合成分数。

这不是“硬性规定几个因子”。它是一个系统生成、完整登记候选规模、允许高相关性、但不允许用测试期挑选定义的因子库。

## 实证结果对设计的约束

输入证据为 `D:\MG\！Internship\BUILD\汇报\content\daily\2026-08-24.show.html`，其对 2024—2026Q2 深市 601 个交易日、10.42 亿条匹配撤单的归纳显示：

- 2024 的最高频格点为 `0ms`，且 `10ms`、`120ms` 也在前列；
- 2025 的最高频格点转为 `3000ms`，`1100ms`、`1010ms`、`2100ms` 等格点明显；
- 2026H1 中 `3000ms` 仍居首，`6000ms`、`1010ms`、`1500ms`、`4000ms`、`5000ms` 同时出现；
- 全样本只有 52.89% 的撤单延时不超过 10 秒，30/60/120 秒内分别为 77.06%/86.81%/94.19%。

因此，“整数秒”不能包含已观察到的非整数峰，固定几个秒数也不能适应峰位跨年迁移。只使用 10 秒以内则会丢掉近一半已匹配撤单。

这些是全样本探索性事实，可用于否定“只看整数秒”和“只看 10 秒”，不能直接用来冻结回填 2024—2025 的峰位、带宽或基底。

## 为什么不能直接用“已撤单直方图”做因子

当前直方图的研究对象是“提交与撤单都在 `[09:30,09:35)` 内完成的撤单消息”。这是有价值的描述性分布，但不是完整订单寿命分布：

- `09:34:50` 提交的订单最多只能观察 10 秒，`09:30:00` 提交的订单可观察近 300 秒；
- 未在 09:35 前撤单的订单是右删失，不是“没有生命”；
- 充分成交会使订单无法之后再撤单，成交与撤单是竞争终止过程；
- 一张订单可以多次部分撤单，“首次撤单概率”、“撤单消息频度”和“撤销数量速率”不是同一个统计对象。

Lo、MacKinlay 与 Zhang 明确使用生存分析处理订单时长与删失；Hasbrouck 与 Saar 在撤单研究中也用 survival function，把成交作为撤单的 censoring event。竞争风险研究进一步把成交和撤单建模为两个 cause-specific hazard。这些方法的共同要求是：分母必须是在该订单年龄仍然能发生撤单的风险集，不是全部已观察撤单数。

## 基础过程定义

对股票 `i`、日期 `d`、买卖侧 `s`、订单年龄 `t`，原生格宽 `Δ=10ms`，首先构造：

```text
Y^N_ids(t) = 在 t 前仍有剩余数量、且可被观察到 t 的订单数
Y^Q_ids(t) = 上述订单在 t 前的剩余委托量之和
dN^F_ids(t) = [t,t+Δ) 内发生首次撤单的订单数
dN^M_ids(t) = [t,t+Δ) 内的撤单消息数
dQ^C_ids(t) = [t,t+Δ) 内撤销的委托数量
```

对应的三个主过程为：

```text
h^F(t) = dN^F(t) / Y^N(t)                         # 首次撤单离散 hazard
r^Q(t) = dQ^C(t) / Y^Q(t)                         # 剩余数量撤销率
ι^M(t) = dN^M(t) / (Y^N(t) Δ)                    # 撤单消息 intensity
```

`h^F` 保持标准的首事件生存分析含义；`r^Q` 保留部分撤单的经济规模；`ι^M` 保留系统可能把一次决策拆成多条消息的工程痕迹。它们应并行登记，不应在数据层先合成一个分数。

完全成交作为撤单的竞争事件；09:35 尚存的订单作为右删失。部分成交或部分撤单后，`Y^Q` 按剩余量下降；一张订单发生首次撤单后不再进入 `h^F` 的风险集，但其后续撤单仍进入 `r^Q` 和 `ι^M`。

## 推荐因子库

### 1. 固定多尺度曲线字典

这是主因子库，不学习任何峰位，因此不会把 2026 年看到的 `3s/6s` 带回 2024 年。

对三条基础曲线分别做如下表示：

#### 1.1 全区间 P-spline 局部系数

在变换后的订单年龄坐标

```text
u(t) = log(1 + t / t0)
```

上放置等距 B-spline basis，计算每个基函数支撑区间内的暴露修正局部 hazard/intensity。`log1p` 坐标在零附近自然保留更高分辨率，同时覆盖 10—300 秒长尾。P-spline 允许设置较多 knots，再通过相邻系数差分惩罚控制粗糙度，无须人工指定峰在哪一秒。

不应只选一个平滑强度。应事前登记粗、中、细三组有效自由度，把所有局部系数交给下游模型。具体 knot 数、`t0` 和惩罚只能在训练窗口设定，并进行邻域扰动稳定性检查。

#### 1.2 线性时间坐标上的 wavelet 局部细节

精确定时撤单会在某个位置形成窄峰，这种信息容易被 spline 平滑掉。因此同时对方差稳定化后的 hazard 残差做多尺度 wavelet 投影，保留不同位置、不同宽度的有符号系数及各尺度局部能量。Mallat 的多分辨率理论说明 wavelet 细节是相邻分辨率信息的差；Mallat 与 Hwang 的跨尺度极大模路径可同时定位尖峰与宽峰。

尺度应由原生 10ms 分辨率开始按二倍机械扩展，而不是按“重要的秒数”设定。位置不限制为整数秒，也不将连续 wavelet 解释成超越 10ms 数据精度的新信息。

#### 1.3 机械多尺度积分对比

为了便于经济解释和单因子评价，还应输出按二进宽度系统生成的局部积分 hazard、相邻带差值和内外带对比。窗口位置由固定基网格完整铺开，不由收益、IC 或报告中的峰位决定。这一层会产生相关因子，但它的搜索空间是事前、可枚举和可审计的。

### 2. 方向、强度与集中度的系统展开

对每个基系数 `c_k` 保留：

```text
c_k^B                       # 买侧
c_k^S                       # 卖侧
c_k^T = c_k^B + c_k^S       # 总强度
c_k^D = c_k^B - c_k^S       # 方向差
c_k^I = (c_k^B-c_k^S) / (|c_k^B|+|c_k^S|+ε)  # 尺度化不平衡
```

对非负的局部 hazard 保留买、卖、总和比例；对可正可负的 wavelet 系数保留两侧原值、和与差，不对有符号系数生搬硬套“占比”。

此外并行输出三种相对口径：

- 同股票日对该曲线自身总暴露的尺度化，描述形状而非单纯消息量；
- 截面内对同日深市留一法基准曲线的偏离，分离全市共振尖峰与个股异常；
- 原始强度及暴露量本身，避免标准化后遗失活跃程度信息。

同日市场基准只能使用 09:35 前数据，并对本股做 leave-one-out；它是曲线尺度化口径，不是向模型加入外部市场状态因子。

### 3. 训练窗口自适应峰值核

固定字典不必判断“哪个峰是真的”。若需要更少、更尖锐的峰值因子，则在每个 outer training window 中独立运行：

1. 聚合该训练窗口的风险集和撤单过程；
2. 用 P-spline 得到平滑基线，在暴露修正残差上做 CWT；
3. 只对跨尺度延续的局部极大值生成候选，而不对 30,000 个格点逐一事后挑选；
4. 以交易日为重采样单位检验峰位、宽度和方向是否稳定，不对订单做 IID bootstrap；
5. 对候选位置与尺度的多重检验使用依赖感知的 FDR 约束；在不能证明 PRDS 时使用更保守的 BY 或直接要求时间子块复现；
6. 把每个保留峰写成一个有宽度的软核，输出核内超额 hazard、内外带对比、买卖侧差和峰位偏移；
7. 冻结峰中心、宽度、基线和阈值，再投影到对应 validation 或 test。

峰的“稳定性”和“因子值”应分开：稳定性是决定该软核能否进入当折因子注册表的训练期证据；因子值是某个股票日在冻结核上的投影。

### 4. 训练窗口 FPCA 分支

把每个股票日经暴露修正和方差稳定化的曲线视为 functional observation，在训练窗口估计 mean curve、平滑参数和 eigenfunctions，输出各股票日的 PC scores。不应只保留一两个主成分；可在训练期按较高解释方差阈值或数值秩决定保留数，并将所有保留 scores 交给模型。

FPCA 最大化的是曲线方差，不是未来收益预测力。因此它是固定字典的补充与诊断手段，不能代替 spline/wavelet 原始投影。

### 5. 撤单—重挂链分支

单个订单的寿命峰只能说明存在定时或系统化痕迹，不能单独识别算法交易。Hasbrouck 与 Saar 后续的 strategic runs 依据提交—撤单—再提交的方向、价格、数量和时间联系建立消息链；作者 FAQ 明确说明，第一步关联 submission–cancellation 时不对订单寿命施加速度过滤。

因此可建立同源但独立的链式因子库：

- 撤单后同侧、同价或邻价重挂的时间差多尺度投影；
- 链长、链内撤单数、数量保留率、价格追踪方向和买卖侧不平衡；
- 孤立定时撤单与可连成重挂链的定时撤单占比。

这一分支的机制解释更强，但需要先冻结跨订单关联规则，不应与基础延时曲线的第一版实现绑定。

## 分层与稀疏性处理

订单年龄与提交时刻、价格攻击性和剩余队列状态有关。为防止把“哪一分钟提交的订单更多”误当成寿命峰，基础曲线至少按买卖侧分层，并对提交时钟做固定分层或年龄×提交时刻 tensor basis。价格位置可按提交前 BBO 分为被动、贴近 BBO 与更积极三类；这是订单自身属性分层，不是加入外部市场状态因子。

个股在细尺度上会稀疏。每个局部系数必须伴随输出 exposure / effective sample size，低于事前门槛时记为缺失，而不是数值零。如使用伪计数或向市场曲线收缩，收缩强度必须仅用训练窗口定标，并同时保留未收缩的 exposure 诊断。

## 防泄漏和多重选择合同

以下对象一旦由数据估计，就是模型的 fitted state：

- 峰中心、峰宽、峰值显著性门槛与峰候选集；
- spline knot 密度、惩罚、伪计数与时间变换参数；
- wavelet family、保留尺度、局部系数筛选阈值；
- FPCA mean curve、covariance、smoothing 和 eigenfunctions；
- 市场历史基准曲线与稀疏收缩参数。

它们都必须在每个 expanding outer fold 的训练部分重新估计，然后冻结并应用到时间上更晚的 validation。最终 test 仅在全部 train/validation 决策冻结后使用一次。`2026-08-24.show.html` 使用了全区间，因此它只负责生成方法假设，不负责为 2024 日期提供已冻结峰位。

对固定字典中的所有因子，不必先依据当期显著性删除，这保留了预注册因子字典的完整信息。但候选数量、所有尺度和所有试验都必须登记。若通过 IC、收益或模型重要性在同一段数据上反复删选再报告最好结果，仍会产生 backtest overfitting。

## 验证与消融设计

第一版应使用同一个冻结的日期、股票池、目标和评价协议，比较以下因子组：

1. 仅原有因子；
2. 原有因子 + 固定 spline 字典；
3. 在 2 上增加 wavelet 细节；
4. 在 3 上增加 train-only 峰值核；
5. 在 3 上增加 train-only FPCA；
6. 在 3 上增加撤单—重挂链，该分支完成后再单独评价。

报告至少包含：

- 每个局部系数的 exposure 覆盖、缺失率和日内守恒；
- 因子相关矩阵、有效秩、跨月/年符号与尺度稳定性；
- 单因子 IC / Rank IC 及其时间序列；
- 在同一简单模型中的样本外增量表现，包括纯多、纯空和多空；
- 固定字典、自适应峰值和 FPCA 的分层重要性与 SHAP 稳定性；
- 峰位小幅平移、尺度相邻扰动、删除零延时格点、只用首次撤单等敏感性检查。

相关性高本身不构成删除理由；它是需要报告的数值稳定性与实际候选维度问题。测试集表现不能反过来修改因子字典。

## 建议的实施顺序

1. 先扩展生命周期归约，保留每个股票日的 `Y^N/Y^Q/dN^F/dN^M/dQ^C`，而不只保留已撤单直方图。
2. 实现全 `[0,300s)` 的固定 spline + wavelet + 机械多尺度积分因子库，同时输出 exposure。
3. 加入买卖侧、首次撤单/数量/消息强度以及必要的提交时钟分层。
4. 在时间切分合同冻结后，实现 fold-local 峰值核与 FPCA。
5. 独立实现撤单—重挂链分支，不影响基础曲线因子库的交付。
6. 最后才在冻结的 train/validation/test 协议下完整重算新旧因子并运行模型消融。

时间范围与定标、股票池、预测 target / 执行时点、模型选择仍是此因子方法的上游未决合同。实现可先建立纯特征计算组件，但正式全历史计算不应早于这些合同冻结。

## 原始方法来源

- Hasbrouck, J. & Saar, G. (2009), [Technology and Liquidity Provision: The Blurring of Traditional Definitions](https://pages.stern.nyu.edu/~jhasbrou/Research/Working%20Papers/HS6.pdf). 作者用 survival function 研究撤单，将 2 秒分界称为 “somewhat arbitrarily”，并警告依据事后结果分类可能导致 spurious inference。
- Hasbrouck, J. & Saar, G. (2013), [Low-Latency Trading](https://pages.stern.nyu.edu/~jh4/Research/lowLatencyTrading/lowLatencyTradingHasbrouckSaarJFM.pdf), 及作者 [Strategic Runs FAQ](https://pages.stern.nyu.edu/~jhasbrou/Research/lowLatencyTrading/lowLatencyTradingFAQ.html). FAQ 明确说明连接 submission–cancellation 时不施加寿命速度过滤。
- Lo, A. W., MacKinlay, A. C. & Zhang, J. (2002), [Econometric Models of Limit-Order Executions](https://web.mit.edu/Alo/www/Papers/JFE2002_Pub.pdf). 使用生存分析处理订单时长、偏态和删失。
- Chakrabarty, B., Moulton, P. C. & Shkilko, A. (2006), [A Competing Risk Analysis of Executions and Cancellations in a Limit Order Market](https://caepr.indiana.edu/RePEc/inu/caeprp/caepr2006-015.pdf). 将成交和撤单作为竞争风险分别估计。
- Hendershott, T., Jones, C. M. & Menkveld, A. J. (2011), [Does Algorithmic Trading Improve Liquidity?](https://onlinelibrary.wiley.com/doi/10.1111/j.1540-6261.2010.01624.x). 使用按成交量尺度化的电子消息流量作为算法交易强度代理，但不把代理量解释为可观察的参与者标签。
- Eilers, P. H. C. & Marx, B. D. (1996), [Flexible Smoothing with B-Splines and Penalties](https://doi.org/10.1214/ss/1038425655). 提出多 knots 配合差分惩罚的 P-spline 表示。
- Mallat, S. (1989), [A Theory for Multiresolution Signal Decomposition: The Wavelet Representation](https://www.di.ens.fr/~mallat/papiers/MallatTheory89.pdf). 建立 wavelet 多分辨率表示。
- Mallat, S. & Hwang, W. L. (1992), [Singularity Detection and Processing with Wavelets](https://www.di.ens.fr/~mallat/papiers/MallatSingDet92.pdf). 用跨尺度 wavelet modulus maxima 定位尖峰与不规则结构。
- Silverman, B. W. (1996), [Smoothed Functional Principal Components Analysis by Choice of Norm](https://statistics.stanford.edu/technical-reports/smoothed-functional-principal-components-analysis-choice-norm). 将粗糙度惩罚引入函数主成分。
- Huang, J. Z., Shen, H. & Buja, A. (2008), [Functional Principal Components Analysis via Penalized Rank One Approximation](https://oaktrust.library.tamu.edu/server/api/core/bitstreams/fb0871d9-5a3a-4308-85c8-be936f1d2eb8/content). 给出惩罚 FPCA 与平滑参数选择方法。
- Schwartzman, A., Gavrilov, Y. & Adler, R. J. (2011), [Multiple Testing of Local Maxima for Detection of Peaks in 1D](https://pmc.ncbi.nlm.nih.gov/articles/PMC3619449/). 先在局部极大值处建立候选，再做多重检验；其高斯噪声假设不能直接套用于撤单计数。
- Benjamini, Y. & Hochberg, Y. (1995), [Controlling the False Discovery Rate](https://rss.onlinelibrary.wiley.com/doi/pdf/10.1111/j.2517-6161.1995.tb02031.x), 及 Benjamini, Y. & Yekutieli, D. (2001), [FDR under dependency](https://projecteuclid.org/download/pdf_1/euclid.aos/1013699998). 前者的基本结果依赖独立性，后者处理特定正依赖与一般依赖下的保守修正。
- Politis, D. N. & Romano, J. P. (1994), [The Stationary Bootstrap](https://www.tandfonline.com/doi/abs/10.1080/01621459.1994.10476870). 通过连续时间区块重采样保留序列依赖；对本任务应把交易日而非单条订单作为最低重采样单位。
- scikit-learn, [`TimeSeriesSplit` 官方文档](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html). 时序评价中训练样本必须早于评价样本，expanding-window 不能允许未来数据进入特征转换状态。
- Bailey, D. H. et al. (2017), [The Probability of Backtest Overfitting](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf). 记录并约束候选搜索规模，避免只报告事后最优结果。
