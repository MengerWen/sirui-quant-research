# 任意多峰圆周相位撤单因子实施计划审查

## 审查结论

本报告审查的对象是[《任意多峰圆周相位方法研究与实施建议》](../2026-08/2026-08-26-arbitrary-multimodal-circular-phase-methods.md)，并结合项目的[订单年龄—撤单因子方法研究](../2026-08/2026-08-24-cancel-lag-factor-methodology-research.md)、[2026H1 开盘五分钟撤单年龄分布](../2026-08/open5m_cancel_lag_2026h1.md)和[源数据语义说明](../../lv2_snapshot_workspace/DATA_SUMMARY_for_smartmoney.md)复核。

结论分两层：

1. **测量层的 idea 值得继续。** 固定周期下的圆周核能量、跨周期相干度和交叉拟合总偏离质量，可以把“撤单年龄分布是否存在稳定的离散/周期结构”压缩成股票日特征。它们适合作为 `periodic_cancel_structure` 一类行为指纹。
2. **当前经济标签和实施合同不能直接通过。** 在没有风险集/删失修正、自动撤单隔离、墙钟周期对照和账户/算法标签验证的情况下，`CKE/CCC/CFTV` 不能解释为“算法单占比”“机构关注度”或“机构注意力”；无方向的算法行为强度也没有推出未来 9—10 分钟正收益的理论或一手经验证据。

因此建议：**有条件批准测量 canary，暂不批准以“算法行为软占比/机构关注度因子”的名称进入正式收益筛选。** 先完成本文列出的 P0 测量识别门槛，再进行冻结参数、严格样本外的预测检验。

最关键的红线是：待审计划承认风险集点过程是统计定义最完整的路线，却因“改变当前契约”而把它推迟；这与 2026-08-24 方法研究中“分母必须是相应订单年龄仍可撤单的风险集”的结论冲突。对当前 `[09:30,09:35)` 观察窗，这不是可选精修，而是相位均匀零假设是否成立的前提。

实施决策可压缩为下表：

| 优先级 | 隐患 | 决策 |
|---|---|---|
| P0 | 均匀相位 null 忽略年龄 hazard、风险集、右删失和竞争成交 | 未修正前不得把正值解释为周期定时器证据 |
| P0 | `CKE/CCC/CKA` 是股票日二阶结构量，不是订单级 `[0,1]` 贡献 | 不得接入现有“订单软占比”主注册表 |
| P0 | 离线实现按 `data_time<09:35` 取数，但没有证明这些消息在 09:35 已收到 | 未做 decision-time receipt-visible set 审计前只能称 event-time 研究 |
| P0 | 发现图已覆盖 2024—2026H1，`T`、带宽和峰位受全样本启发 | 该区间只能作探索/定标；确认性结论需要新时间段 |
| P1 | 墙钟相位、订单年龄相位、自动撤单和上游 10ms 量化尚未分离 | 必须先通过机制特异性 placebo |
| P1 | 09:35 锚点可能陈旧，且无方向强度没有收益符号 | 必须加 anchor-age、可执行价格、方向和活动/流动性控制 |

## 1. 事实、解释与当前不可识别项

以下明确区分一手资料中的事实、文献作者的解释和本项目尚待验证的推断。

| 命题 | 证据等级 | 审查判断 |
|---|---|---|
| 高频/算法交易常伴随大量报撤单 | **监管文件事实** | SEC 将“提交大量并很快撤销的订单”列为 HFT 常见特征之一，但同一文件同时说明 HFT 尚无清晰统一定义；“常见特征”不是充分识别条件。[SEC 2010 Concept Release](https://www.sec.gov/rules/concept/2010/34-61358.pdf) |
| 算法交易可以由公开逐笔撤单直接认定 | **不支持** | MiFID II 的正式定义依据算法是否自动决定订单参数；RTS 24 要求交易场所保留投资决策/执行算法标识和订单事件记录。权威识别依赖标签与记录，不是单个时间模式。[ESMA Article 4(39)](https://www.esma.europa.eu/publications-and-data/interactive-single-rulebook/mifid-ii/article-4-definitions)、[EU 2017/580](https://eur-lex.europa.eu/eli/reg_del/2017/580/oj/eng) |
| 中国市场的程序化交易可由高撤单率直接认定 | **不支持** | 证监会定义是计算机程序自动生成或下达交易指令，并采用“先报告、后交易”；深交所高频标准按**单账户**每秒/每日申报撤单笔数判定。公开 L2 没有账户字段，无法复刻监管识别。[证监会《管理规定》](https://www.csrc.gov.cn/csrc/c100028/c7480577/content.shtml)、[深交所实施细则](https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020250403603802169453.pdf) |
| 每秒边界附近的消息周期性可来自机构执行算法 | **论文中的解释，非身份真值** | Hasbrouck–Saar 观察的是**消息到达墙钟时间** `timestamp mod 1000ms`，并认为 10–30ms、约 150ms 等峰可能来自每秒/每分钟检查状态的 agency algorithms；作者同时列出传输时间和技术聚类等可能来源。[Hasbrouck & Saar 2013](https://pages.stern.nyu.edu/~jhasbrou/Research/lowLatencyTrading/lowLatencyTradingHasbrouckSaarJFM.pdf) |
| 订单寿命 `cancel_time-submit_time mod T` 的峰已被上述论文验证 | **不支持** | 该论文研究墙钟相位，不是订单年龄相位。两者对应不同生成机制，不能互相替代。
| 撤单消息本身能唯一指向交易者主动决策 | **不支持** | 深交所 STEP 行情的 `ExecType=4` 同时表示主动或自动撤单；沪深交易规则也存在市价单未成交部分自动撤销。当前项目数据中深市 `M/U` 与限价单语义不同。[深交所 STEP 行情规范](https://investor.szse.cn/marketServices/technicalservice/interface/P020240531618144293021.pdf)、[上交所交易规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml) |
| 高 order-to-trade/cancel ratio 等于更强机构方向性关注 | **不支持** | 高 OTTR 可由做市、跨场所碎片化、低监控成本、波动、价位/最小变动单位和低成交量驱动；不同 HFT 策略的 OTR 也明显不同。[Khomyn & Putniņš 2021](https://www.pure.ed.ac.uk/ws/portalfiles/portal/222121684/KhomynPutninsJBF2021AlgosGoneWild.pdf)、[Hagströmer & Nordén 2013](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2153272) |
| 算法交易越多，短周期未来收益越高 | **不支持** | 直接标签研究发现的是 HFT **买卖方向**对秒级价格变化有预测力；无方向活动量没有确定价格符号。[Brogaard, Hendershott & Riordan 2014（2013 working-paper version）](https://www.ecb.europa.eu/pub/pdf/scpwps/ecbwp1602.pdf) |
| 撤单与短期价格发现无关 | **不支持** | 撤单会进入有方向的订单流不平衡；同一短区间内的价格变化与 signed OFI 及盘口深度有关。这是同期冲击/解释关系，不是未来收益预测证据，但仍说明丢弃买卖方向和盘口位置会丢掉定价机制。[Cont, Kukanov & Stoikov](https://arxiv.org/abs/1011.6402) |

深交所实施细则还有一个有助于划清概念的细节：达到高频标准的投资者原则上要额外报告系统信息，但以降低大额订单市场冲击、保障组合公平为目的的机构拆单算法可免于该**额外报告段落**。这不表示其不是程序化交易，也不表示所有高频行为都是机构拆单；它恰好说明“程序化”“高频”“机构执行”“做市/自营”是不同维度。

### 1.1 动机 HTML 实际证明了什么

`D:\MG\！Internship\BUILD\汇报\content\daily\2026-08-24.show.html` 展示的是 `cancel_time-submit_time`，不是“绝对钟表的某一秒”。其内嵌结果覆盖深市 2024-01-02—2026-06-30、601 个交易日、1,719,612 个股票日和 1,042,257,420 条已匹配撤单消息；所有时差都落在表观 10ms 网格。这足以说明**市场聚合的已完成撤单样本存在稳定、栅格对齐的窄峰**，但 10ms 完美对齐本身也要求优先排查行情产品、供应商或入库时间戳离散化。

该展示还有三项不能跳过的聚合敏感性：

- 2026H1 期间聚合的 0—10s 单个 10ms 最高点是 3000ms；但 116 个交易日按完整接受时延范围计算的日内 10ms mode 中，1020ms 有 34 日、1500ms 有 23 日、3000ms 只有 19 日，另有 1 日 mode 为 12000ms。两者支持范围并不完全相同；即便如此也足以说明期间 mode 不是“多数交易日 mode”，严格比较还应补一条交易日等权、共同 0—10s 支持的原生 10ms 曲线。
- 合并成 50ms 频带后，无论交易日等权还是消息加权，前三名都是约 1000ms、6000ms、3000ms；1000—1040ms 频带吸收了 1010/1020ms 宽峰。这里的 50ms bin 是从 0 起始的 `[1000,1050)`，不是以 1000ms 为中心的对称窗，6s 附近质量也被 `[5950,6000)` 与 `[6000,6050)` 分开；bin origin 本身必须平移检验。这个排名变化主要是“单点高度”和“频带概率质量”两个 functional 的差异，不能简单归因于日权重或 Simpson 悖论。
- HTML 只有市场期间/日期聚合，没有股票日得分分布、股票等权曲线、top-K 贡献率、HHI、leave-top-K-out 或去除 `channel×date` 公因子后的横截面方差。因此它尚未证明该现象具有可用于选股的稳定横截面差异。

换言之，动机图支持“值得研究”，不支持“已经识别了股票级算法关注度”。正式实现前应先产出股票日贡献审计，再决定是否值得全历史重扫。

## 2. 核心因果链逐段审查

用户提出的故事可写成：

```text
特定时刻附近规律性撤单
  → 算法/机械行为证据
  → 算法行为人的标的关注度
  → 流动性溢价或更高未来收益
```

每一条箭头的可识别程度不同。

### 2.1 规律性撤单 → 机械行为证据：有条件成立

亚秒级或整数秒格点上的稳定重复，确实比无结构撤单更符合定时器、轮询或系统化执行。但至少还有以下可观测上等价的来源：

- 交易所或行情商时间戳量化、批处理、网关刷新；
- 市价/IOC 剩余量自动撤销；
- 开盘状态切换、价格保护和风控定时器；
- 同一订单被拆为多条撤单消息；
- 平滑的订单年龄 hazard 和观察窗风险集下降，被模 `T` 折叠后形成重复斜坡；
- 算法对公共盘口事件作同步反应，而不是预设寿命定时器。

因此，经严格反事实排除后可以称“机械/系统化行为证据”，但不能直接称“算法订单标签”。

### 2.2 机械行为证据 → 算法行为人的标的关注度：当前不可识别

当前 L2 没有账户、席位、会员或算法 ID；`channel_no` 是分发行情通道，不是交易者。于是无法知道：

- 大量消息来自一个算法、一笔母单，还是许多独立参与者；
- 是公募/资管的 agency execution、做市、自营套利，还是个人使用的程序；
- 高频更新是“更看好”，还是为了降低被挑单风险、退出流动性或控制库存；
- 消息多是更高关注，还是同样意图由不同软件产生了更多子单。

“算法行为证据强度”可暂作候选代理，但仍须通过背景基线、负控和标签验证；“行为人关注度”只能是待验证的经济解释，不能作为字段真值。

### 2.3 无方向关注度 → 未来正收益：没有已建立的符号

已有一手研究显示算法交易既供给也消耗流动性。Hendershott–Riordan 的直接标识数据中，算法交易者在价差窄时更可能吃单、价差宽时更可能供给流动性，并随市场状态调整撤单。[Hendershott & Riordan 2013](https://faculty.haas.berkeley.edu/hender/ATMonitor.pdf) Hasbrouck–Saar 也明确指出，撤单增加可能降低深度，但快速撤单能力又可能鼓励做市者提供更多限价流动性，均衡符号无法事先确定。

价格方向尤其需要 signed 信息。买侧撤单与卖侧撤单对供需的含义相反；机构买入母单与卖出母单也相反。把两侧和所有策略合并，最多得到“活动/监控强度”，不能从逻辑上推出正收益。

若样本外出现正 IC，它仍可能来自开盘动量/反转、波动、成交活跃度、价差、深度、订单数、原始撤单率、价格/最小变动单位、规模或行业新闻。它首先是预测关系，不是“机构关注导致上涨”的因果证据。

“流动性折价”也不能直接给出这里的 10 分钟符号。跨期流动性补偿理论不能直接推出开盘后 09:35—09:45 的条件 raw return；该区间同时受开盘价格发现、库存、价差反弹和订单流支配。更贴合无方向注意力假说的首要结果变量应是未来成交量、价差、深度、波动或绝对收益；有符号收益应由 `attention × signed OFI/开盘方向` 或买卖差分提供方向。

## 3. P0 隐患：相位均匀零假设缺少风险集

### 3.1 为什么这是定义问题，而不是标准误问题

对订单年龄格 `t`，撤单事件的期望近似为

\[
E[dN^C(t)] = Y(t)\lambda_C(t)\Delta,
\]

其中 `Y(t)` 是年龄 `t` 仍有剩余量、尚未完全成交且仍可观察的订单风险集，`λ_C(t)` 是撤单 cause-specific hazard。即使真实 hazard 没有任何周期成分，若 `Y(t)λ_C(t)` 随年龄平滑变化，已观察撤单的 `t mod T` 也一般不均匀。

当前窗口尤其严重：

- 09:34:50 提交的订单到截点最多暴露 10 秒，09:30 提交的订单可暴露近 300 秒；
- 09:35 仍存续的订单是右删失，不是撤单概率为零；
- 完全成交会使订单退出“仍可能撤单”的风险集，是竞争终止事件；
- 部分成交和部分撤单持续改变剩余数量 exposure。

一个最简单的反例是：订单均匀提交、撤单 hazard 恒定、没有任何定时器。由于 09:35 截点，`Y(t)` 随年龄下降；在每个 1 秒年龄周期内，后半秒的暴露略低于前半秒。这个平滑下降会在多个周期重复，因而不仅能推高 `CKE`，还可能让只比较不同年龄周期的 `CCC` 和奇偶周期交叉拟合的 `CFTV` 同时为正。

甚至先忽略 09:35 的额外截断，恒定首次撤单 hazard 也已经给出指数寿命密度 `f(t)=λe^{-λt}`。折叠到周期 `T` 后，

\[
p(\phi)\propto\sum_{c\ge0}e^{-\lambda(cT+\phi)}
\propto e^{-\lambda\phi},\qquad 0\le\phi<T,
\]

而不是均匀分布。下表用 `T=1s`、100 个相位格举例；“同格碰撞超额”是 `Σ_b p_b²-1/B`，只是一个透明的非均匀度 canary，并非待审计划某个特定核的数值：

| 指数寿命中位数 | 周期首/末相位密度比 | 同格碰撞超额 |
|---:|---:|---:|
| 1s | 2.000 | `3.97e-4` |
| 3s | 1.260 | `4.44e-5` |
| 8.8s | 1.082 | `5.17e-6` |
| 30s | 1.023 | `4.45e-7` |

当前市场级样本超过十亿条消息；若错误地把事件近似独立，极小的基线偏离也会显得高度显著。真实有效样本量受订单、股票、channel 和日期簇内依赖限制，必须按簇实测；无论显著与否，首要问题仍是检出的究竟是普通寿命轮廓，还是额外周期结构。

所以待审计划中的两个表述不能成立：

1. “完整年龄周期时 `q_cb=1/B`”只描述时间格数量，不描述订单风险集 exposure；正确的几何/机会权重至少应包含 `Y_cb`。
2. `CCC` “抗年龄包络”只在每个周期内背景近似常数、且暴露均匀时成立。它能消除周期总量差异，不能消除周期内平滑斜率；同样的年龄斜率本身就是跨周期共享模板。

更直接地，若第 `c` 个周期只有总量 `W_c` 不同、但都共享同一个非周期性相位轮廓 `μ_h`，则 Fourier 系数为 `Z_{c,h}=W_cμ_h`。CCC 的跨周期分子包含

\[
\sum_{c\ne d}Z_{c,h}\overline{Z_{d,h}}
=\left(W^2-\sum_cW_c^2\right)|\mu_h|^2\ge0.
\]

当至少两个周期有正权重且 `μ_h≠0` 时严格为正。因此按周期交叉并没有消掉轮廓，只是删掉同周期自配对；指数寿命的周期内斜坡、时间戳格点和公共批处理都能成为“跨周期相干”。奇偶周期 CFTV 若共享同一背景也会复现同样问题。

`CKE/CCC` 在“给定权重、相位 iid uniform”下严格零均值的数学结论没有问题；问题是订单寿命数据没有理由满足这个零假设。逐事件置换或均匀相位模拟会制造一个过于容易拒绝的 null。

若把观测分布写成 `P=(1-π)Q+πG`，其中 `Q` 是正确背景、`G` 是结构模板，则核均值差异满足 `MMD²(P,Q)=π²MMD²(G,Q)`。所以即便 `Q` 正确，二阶核能量仍随未知模板形状和 `π²` 变化，不等于 `π`；不同峰数、带宽和集中度相同的真实“结构化比例”也会给出不同能量。这是量纲错配，不是再除一次订单总数就能修复的问题。

### 3.2 必须改成的实施合同

正式实现前至少应构造：

```text
Y^N_cb  = 周期 c、相位格 b 开始时仍可首次撤单的订单数
Y^Q_cb  = 同一格开始时的可撤剩余数量
dN^F_cb = 首次撤单订单数
dN^M_cb = 撤单消息数
dQ^C_cb = 撤销数量
```

并将三种研究对象分开：首次撤单 hazard、撤单消息 intensity、剩余数量撤销率。完全成交按竞争风险处理，09:35 存续订单右删失。

可接受的主检验有两种：

1. **暴露修正点过程/离散 hazard。** 以 `log(Y_cb)` 或相应订单时间作为 offset，预先规定平滑年龄基线 `b(t)`，再检验共享周期轮廓 `g(t mod T)`；基线平滑度必须在收益数据之外冻结。
2. **保留生命周期的条件随机化。** 模拟/重排时保留每笔订单的提交时刻、可观察截止、成交退出、权重和低频年龄 hazard，只破坏额外的周期相位同步；随机化单位至少是订单或更粗簇，而不是单条消息。

若当前工程范围拒绝风险集构造，则圆周量只能作为描述性 canary，不能以零均值“超额机械证据”或算法软占比进入正式注册。

## 4. P0 隐患：墙钟相位与订单年龄相位被混淆

Hasbrouck–Saar 的图 1 定义是：

\[
\text{wall-clock phase}=\text{event timestamp}\bmod 1000\text{ms},
\]

而本项目定义是：

\[
\text{lifetime phase}=(\text{cancel timestamp}-\text{submit timestamp})\bmod T.
\]

前者检测“系统在每个自然秒何时发消息”，后者检测“订单活到什么年龄被撤”。墙钟轮询、撮合批次或行情发布时间可以使前者有峰，却不要求订单寿命有峰；固定寿命定时器可以使后者有峰，却不要求撤单落在固定墙钟相位。文献中的 agency-algorithm 解释不能直接为订单年龄因子背书。

必须并行生成以下诊断，而不是只算 lifetime phase：

| 事件 | 墙钟相位 | 订单年龄相位 |
|---|---|---|
| 新委托 | `submit_time mod T` | 不适用 |
| 撤单 | `cancel_time mod T` | `(cancel_time-submit_time) mod T` |
| 成交 | `trade_time mod T` | 可按相关订单年龄作诊断 |

判别规则应事前登记：

- 若委托、成交、撤单在同一墙钟相位共同尖峰，而风险集修正后的订单年龄信号弱，优先解释为基础设施/公共时钟；
- 若撤单年龄相位在控制提交墙钟相位后仍稳定，而其他事件没有同样墙钟峰，才更符合订单生命周期定时器；
- 若多个股票在同一 `channel_no × wall-clock phase` 同步，优先排查行情通道/网关；`channel_no` 只能用于这种工程诊断，不能当主体 ID。

事件排序必须用 `(channel_no, seq)`，时间戳只用于时间差和相位。深交所 Binary 规范给出毫秒级 `LocalTimeStamp`，[上交所当前 Binary 规范](https://www.sse.com.cn/services/tradingtech/data/c/10821676/files/9d586a8c375746c6aa2ba7a63c45912d.pdf)也以 `HHMMSSsss` 给出 `TransactTime`；项目观测到的 10ms 格应追溯到具体历史行情产品、供应商变换和 Doris 入库链路，不能把“10ms”未经审计地当作撮合引擎原生精度。

## 5. 事件语义、依赖和周期选择隐患

### 5.1 主动撤单与自动撤单无法由 `cancel` 表天然区分

深交所 STEP 官方规范明确把主动和自动撤单放在同一 `ExecType=4` 行情语义中；交易规则还规定部分市价/IOC 类型的未成交量自动撤销。因此应：

1. 本版先限定深市；`formal_panel.py:1565-1573,2021-2038,2379` 的当前正式管线会拒绝非 SZSE，源数据说明也指出沪市主动单可观测性和成交引用语义不同。沪市只能在另行登记 lifecycle/universe/coverage 合同后作为未来独立诊断，不能与深市池化；
2. 主结果优先使用可明确追踪的限价单 `L`，将 `M/U`、IOC/市价残量另列；
3. 对开盘状态切换、无对手方导致的自动撤单、日内阶段性自动失效建立规则型排除/标记；
4. 明确承认公开行情可能仍不能完美区分主动与自动，输出 `auto_cancel_unresolved` 覆盖率；
5. 首次撤单、全部撤单消息、撤销数量三套口径不可先混成一个分数。

### 5.2 `cross_cycle` 不等于独立证据

`CCC` 删除同年龄周期事件对，但仍可能保留：

- 同一订单跨多个周期产生的多条撤单；
- 同一母单/策略对多个子单的同步管理；
- 同一 channel 或公共行情事件导致的同步反应；
- 同一平滑年龄 hazard 在各周期内的共同斜率。

正式鲁棒性版本必须包含 **同时跨订单且跨周期** 的 pair：只保留 `o_e≠o_f AND c_e≠c_f`，即删除“同订单 OR 同周期”的 pair，不能只并列 raw、cross-order、cross-cycle 三列。Fourier 快速式应冻结为 `|Z|²-Σ_o|Z_o|²-Σ_c|Z_c|²+Σ_{o,c}|Z_{o,c}|²`，分母使用同样的 inclusion–exclusion。对消息口径，还应按 `order_id` 或更粗的 `channel × submit-time block` 整簇旋转/重采样。股票日内的事件不是 iid，显著性不能用逐事件 bootstrap。

还要注意，cross-order 只删除同订单事件对，并不会让各订单等权：拥有 `m_o` 条撤单消息的订单仍会与其他订单形成约 `m_o m_{o'}` 个 pair。若目标是“订单占比”，主口径应优先每订单首次撤单或每订单封顶分数；全部消息和数量权重只能作为不同 estimand 的附加轴。

### 5.3 `T=500ms` 与 `T=1000ms` 是嵌套口径

整数秒、3 秒或 6 秒尖峰折叠到 1000ms 和 500ms 都可能落在零相位。于是：

- 两个 `T` 不是独立机制证据，并且往往相关；实际相关程度必须在股票日面板中测量；
- 对 1000ms 折叠为正，只能说明与该格点兼容，不能识别基本周期就是 1 秒；
- 若 `T`、带宽、年龄段、权重、事件定义或方向是在同一批收益标签上选择，会产生 look-elsewhere bias。

应在独立探索期冻结 `T`，并加入非嵌套/非整秒 placebo（例如按预先登记的 700、900、1100ms 集合）以及原始年龄轴的谱/自相关诊断。20ms 核在 10ms 表观格上仅跨少数格点，必须对 submit/cancel 两端分别做量化区间内 jitter、替代 rounding/coarsening 规则和数据版本敏感性测试。把所有相位整体平移一格对圆周旋转不变量应当不改变结果，只能作为 invariance oracle，不能用作破坏信号的 placebo。

根据现有动机 HTML、待审计划及项目后续报告，至少存在 `T`、带宽或候选定义受 2024—2026H1 全样本查看影响的风险，且 2026Q2 的相关因子表现已被反复分析。这个区间不能再包装成“完全未见的确认集”。可以在其中做按时间嵌套的探索性稳定性估计，但最终确认要么等待新日期，要么预先承认结论仅为探索性；不能通过换一套同区间切分恢复已经失去的盲性。

相位折叠还会丢失绝对 TTL 信息：一次性的 3s、6s timeout 都会在 `T=1s` 的零相位叠加，看起来像“每秒重复”。因此原始年龄轴上的窄峰、平滑基线残差、谱和峰间距必须保留为主诊断；圆周折叠只作为压缩后的兼容性证据，不能独自识别基本周期或“反复轮询”。

## 6. “软占比”分母与统计量量纲不匹配

`CKE` 和 `CCC` 是二阶事件对结构量；`CKA` 以 `D²` 归一化后仍是二阶、可为负的零均值有符号结构量。它们不满足通常“占比”的三个性质：

- 不保证位于 `[0,1]`；
- 一笔订单多条消息会形成平方级事件对贡献；
- 相同结构化质量分散到多个峰时，平方能量会改变。

因此 `CKA` 可以叫“订单归一化的有符号周期结构量”，不能叫“算法单软占比”“概率”或通常意义的非负“能量”。监管 OTR 也不是这里的分母：EU RTS 9 按会员/参与者、证券、交易时段计算报单消息与成交之比，并排除法规列举的特定交易场所生成撤单；它是一项市场秩序控制指标，不是算法概率。[EU 2017/566](https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX%3A32017R0566)

若业务确实需要“一阶平均证据”，建议单独构造交叉拟合的订单级分数：

\[
A^{soft}_{i,d}=\frac{1}{N^{eligible}_{i,d}}
\sum_{o\in eligible(i,d)}s_o,
\qquad 0\le s_o\le1.
\]

其中：

- `eligible` 是有足够且可比观察机会的唯一原始订单，晚提交且未获得目标年龄暴露的订单是删失/不适用，不是零证据；
- `s_o` 由其他周期/日期上冻结的、风险集修正后的相位轮廓评分，同一订单最多贡献一次；
- 训练轮廓与兑现分数必须交叉拟合，避免在同一数据上选峰再计分；
- 输出 `N_eligible`、风险集暴露、撤单覆盖率、无法区分自动撤单的比例。

这里必须显式选择估计对象，不能把两种分母混写：

1. 若坚持“除以开盘五分钟全部有效新单数”，应由风险集模型为每一张基础订单产生有限、可比的 `s_o∈[0,1]`，并把 coverage 另列；不得把未获得目标年龄观察机会的订单静默记为反例。
2. 若采用固定完整观察 cohort，例如只纳入截止前至少 `H` 秒提交的订单，则分母应是该 cohort 的全部唯一订单，并把它命名为 cohort 内平均证据；它不再等于原定义的全窗口软占比。
3. 若直接以事件 exposure、核能量或 hazard 残差作分母，则应命名为强度/结构统计量，不称占比。

满足明确 eligible 分母、每订单至多一次且 `s_o∈[0,1]` 的冻结定义后，可以沿用项目词汇称“周期行为**代理软占比**”或“平均代理证据”；仍不得称“真实算法概率/真实算法单占比”。后两种真值语义只有在获得账户/算法标签并完成严格样本外校准后才可讨论。

## 7. 现有工程合同与计划之间的断裂

### 7.1 不能把股票日二阶量直接塞进订单软占比流水线

现有 `formal_aggregation.py:465-534` 的 count/all-orders reducer 有明确契约：输入矩阵必须“一张生命周期订单一行”，每个贡献有限、处于调用方声明的范围，再统一除以 `context.window_count`；默认范围是 `[0,1]`，但 `formal_proxy_bank.py:448-453` 的现有生产调用也可明确传入 `[-1,1]`。硬断裂不是负值本身，而是 `CKE/CCC/CKA` 属于股票日事件对统计量，无法唯一回填到订单。低支持定义还须分开：`CKE` 在 pair 分母为零时未定义，`CCC` 在跨周期 pair 分母为零时未定义；若 `D>0`，`CKA` 的空 pair 和在 0/1 个撤单事件时数值为 0，应另报 `pair_support=false`，不能把它误写成 NaN 或选择性删除。

直接接入会出现两个错误之一：

- 为迎合接口而任意把组统计量复制/分摊到订单，改变数学对象；
- 把低支持的 `CKE/CCC` 股票日记为 NaN 后直接从 IC 样本删除，恰好选择性删除“低关注、低流动性”尾部；对有全订单分母但无 pair 的 `CKA=0`，若不带 support flag 又会把“不可判定”误读为“确定无结构”。

现有 `PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml:3-14,169-177` 还冻结了全订单分母、五种方向投影和 `490+5=495` 列输出。圆周方法必须另建版本化 registry：结构诊断列与订单级软证据列分开，不能在旧注册表上隐式加列。项目 2026-08-31 的构思稿也已经把 `CKE/CCC` 定位为诊断轴，这一后续边界应覆盖待审计划中较早的“主因子”表述。

### 7.2 当前历史直方图不能复用成股票日因子

`cancel_lag_distribution.py` 及现有历史报告只保留市场×日期的 dense histogram；股票日、唯一订单、方向、cycle×phase、order×phase、权重和风险集充分统计已经丢失，无法从聚合结果反推。因此真实因子需要重新扫描 L2，而 HTML 的历史运行耗时不能当作新实现的性能估计。

正式开发前应先冻结一份机器可读合同，至少包括：

- `T`、年龄支持、10ms 格、离散核向量 `K[b]`、带宽映射、Nyquist/alias 处理，并断言 `Σ_bK[b]=0`；
- 首次撤单/每条消息/撤销数量，数量或金额字段、订单方向继承、完整订单键、L/M/U 处理；
- `CKA` 的 `D`、最小 `n_eff`、最小订单簇/非空周期、NaN/coverage 规则；
- cross-fit 的 hash 键、算法、seed、簇单位、置换次数、float64 累积顺序及 FFT/direct oracle 容差；
- 完整候选 inventory、唯一列名、预期列数、发现/定标/验证日期边界。

实现应在一次股票日扫描中用 bincount/FFT 累积充分统计，禁止正式任务枚举 `O(n²)` 事件对；但在性能优化前，必须先用小样本 direct oracle 校验 raw、cross-order、cross-cycle 以及“`o_e≠o_f AND c_e≠c_f`”四种定义和相应 inclusion–exclusion 分母。

### 7.3 09:35 的实时可得性尚未成立

源数据语义说明显示：`data_time` 是交易所事件墙钟，`received_time` 是本地接收时刻。文档引用的旧 2024 本地样本曾出现约 90ms 中位延迟和约 214s p99；它不能外推为 2026 生产延迟分布，但足以说明必须用任务期数据重新审计可得性。正式调用链 `formal_panel.py:1588-1596 → algobench/data.py:70-95 → lowlat/events.py:145-170 → lv2_snapshot_workspace/src/snapshot/events.py:6-31,87-95` 最终将 `data_time` 映射为事件 `ts`，没有把 `received_time` 带入标准事件流。因此离线代码可以在事后看到“交易所时间早于 09:35、但本地在 09:35 后才收到”的消息。

若用途是 09:35 可交易信号，应先用统一时区后的 `received_time<=decision_time` 定义当时可见消息，再按 `(channel_no,seq)` 重放，并把缺失父订单、不完整生命周期、迟到率和信号完成时间计入 coverage；不能把 `received_time` 当事件相位或排序键。当前生产查询是单日单股，而同一 channel 含许多股票，所以单股切片中的原始 `seq` 天然不连续，不能声称得到“最大连续 channel seq”。只有另有获批的全通道 arrival log 时才可构造 channel-global contiguous watermark。若现有归档无法重建 decision-time 可见集，就应明确标记为 **event-time predictive study**，不声称可实时执行。

### 7.4 当前收益标签没有直接时间重叠，但有新鲜度选择偏差

当前配置的 evidence 是 `[09:30,09:35)`，锚点是严格早于 09:35 的最后一笔有效成交，目标是 `[09:44,09:45)` VWAP，边界本身没有直接泄漏。但 `intraday_labels.py:53-80,172-182` 没有保存所选锚点的时间戳/age，也没有最大陈旧阈值；目标只需极少有效成交即可形成 VWAP。高活动股票更可能有接近 09:35 的锚点，低活动股票更可能使用较早成交或缺标签，因而周期强度可通过“价格新鲜度/入样概率”机械关联收益。

在不静默改变当前正式标签的前提下，必须并列输出 anchor timestamp/age、目标成交笔数/数量、标签入样率，并做共同样本和 anchor-age 分层。任何 09:35 后短窗 VWAP 或可执行 bid/ask 加成本口径都必须建立平行的新 `label_family_id/evaluation_id/return_column`，与原 last-trade 标签做共同样本比较，不能在原 ID 下替换。

### 7.5 尚无真实运行性能或正确性证据

本次审查没有修改因子代码、重扫 L2 或运行服务器。计划中的 FFT 复杂度、日吞吐和全历史工期目前都只是机械预期，不是实测。用户已经固定 pushed 精确 revision、clean server checkout、output/scratch/formal-results、证据哈希流程以及 `run_guarded --memory-max 100G`；这些不是 benchmark 可调整项。完成事件资格三路等价测试、合成 null、单股票日 direct oracle 和单日真实 benchmark 后，只能据实冻结 worker 数、分片、watchdog timeout 与进度路径。

## 8. 预测设计与因果边界

### 8.1 收益标签必须可得且可执行

因子只允许使用 decision-time 可见且交易所事件时间严格早于 `09:35:00` 的事件。当前冻结标签可以保留用于与既有研究比较，但若 09:35 才完成计算，不能把 09:35 前最后一笔价格解释为可成交 entry。可另建平行标签版本，例如：

\[
r_{i,d}=\log\frac{VWAP_{i,d}[09{:}44,09{:}45)}
{VWAP_{i,d}[09{:}35,09{:}36)},
\]

该版本必须使用新的 `label_family_id/evaluation_id/return_column`，不能覆盖现有 last-trade 标签；也可另行登记明确标注为不可执行的 mid-price 预测研究。无成交、涨跌停、停牌、开盘异常和 VWAP 量不足规则必须在看 IC 前固定。

### 8.2 必须证明相对基础活动量有增量

最低控制/匹配集合应包含：

- 09:30—09:35 收益、市场和行业收益；
- 新单数、唯一订单数、成交数、原始撤单消息率、首次撤单率；
- 成交额、换手、订单金额和股票规模；
- 已实现波动、价差、盘口深度、价格/最小变动单位；
- signed OFI、买卖侧撤单不平衡；
- 交易所、板块、涨跌停距离和开盘状态。

至少报告 raw 因子、对上述变量横截面残差化后的因子，以及在活动量/波动/流动性匹配组内的增量 Rank IC。若周期量在控制原始撤单率和订单数后消失，正确结论是“捕获活动量”，不是“机构关注机制成立”。

### 8.3 无方向假说必须和方向性替代同时检验

预先登记三组而不是事后择优：

1. 无方向总强度；
2. 买侧、卖侧分别的周期强度；
3. 买卖差/由盘口方向定义的 signed periodic cancellation pressure。

若只有有方向版本预测收益，而总强度没有增量，则支持订单流/流动性压力机制，不支持“只要算法关注，不论买卖都上涨”。若总强度在买卖方向对称时仍有正收益，才是原始注意力故事的必要但非充分证据。

### 8.4 只能声称预测，不能声称因果

没有账户随机分配、监管标签、外生系统变更或可信工具变量时，算法活动与价格/流动性是同时决定的。Hendershott–Jones–Menkveld 使用 NYSE Autoquote 分阶段上线作为工具变量，才把消息流代理与流动性因果问题向前推进；其结论是大股票的价差、逆向选择和报价信息性改善，不是未来收益为正。[Hendershott, Jones & Menkveld 2011](https://faculty.haas.berkeley.edu/hender/Algo.pdf)

本项目最多报告：

> 风险集修正后的周期性撤单结构与随后短周期收益在样本外存在/不存在增量预测关系。

不应报告：

> 机构算法关注导致股票随后上涨。

## 9. 必做可证伪测试矩阵

| 测试 | 保持什么 | 破坏/比较什么 | 若失败说明什么 |
|---|---|---|---|
| 风险集条件 null | 提交时刻、成交退出、右删失、年龄基线、权重 | 仅破坏额外相位同步 | `CKE/CCC/CFTV` 若在无周期 hazard 模拟中仍偏正，统计定义未校准 |
| 平滑寿命反例 | 指数/Weibull hazard、真实提交分布和观察窗 | 不加入任何 timer | 只要仍报“周期证据”，均匀 phase null 就不能使用 |
| 墙钟—寿命 2×2 | 同一事件样本 | 委托/撤单墙钟相位 vs 撤单年龄相位 | 所有事件同相位更像基础设施时钟 |
| 自动撤单隔离 | 股票日和时间窗 | `L` vs `M/U/IOC`、可疑自动撤单 | 信号若只在自动撤单类型存在，不能解释为主动关注 |
| 首次/全部/数量 | 同一订单生命周期 | 首次撤单、消息数、撤销量 | 仅消息口径有效更像拆包/数据编码 |
| 同时跨订单且跨周期 | 周期定义和权重 | 仅保留 `o_e≠o_f AND c_e≠c_f`，删除同订单 OR 同周期 pair | 信号消失说明少量订单、多消息或周期内自配对主导 |
| channel 同步 | 日期、墙钟格 | 同 channel 跨股票 vs 异 channel | 同 channel 共峰指向分发/网关候选 |
| 交易所可移植性（未来） | 各自独立 lifecycle/universe 合同 | 深市 vs 独立沪市研究 | 沪市不能用深市重建逻辑直接池化；断裂先排查可观测性和语义 |
| 数据版本稳定 | 同定义 | 年/月、接口/供应商版本 | 峰位随版本跳变提示时间戳管线 |
| 非嵌套周期 placebo | 相同带宽规则 | 500/1000ms vs 预登记非整秒 `T` | 广泛 `T` 都显著说明平滑背景/量化而非特定定时器 |
| 去量化/网格敏感性 | 相同原始记录 | submit/cancel 分别 jitter、替代 rounding/coarsening、20/50ms、数据版本 | 结果对未观测的格内位置或入库版本极敏感，提示量化伪影；整体相位旋转应不变 |
| 活动量匹配 | 订单数、成交额、波动、价差、深度、撤单率 | 周期结构高低 | 增量消失说明不是独立结构轴 |
| 横截面贡献 | 日期与口径 | 股票等权、消息权、leave-top-K、去市场/行业/channel 公因子 | 仅市场聚合或头部股票有效，不能构成选股因子 |
| decision-time 可得性 | exchange event 与 receipt-visible set | `data_time` 口径 vs `received_time` cutoff 后按 seq 重放 | 仅事后 event-time 有效，不能声称 09:35 可交易 |
| 低支持/共同样本 | 股票日全集与标签全集 | NaN、0、coverage 分层和固定共同样本 | IC 对缺失处理敏感说明存在选择偏差 |
| 方向检验 | 总支持量 | 买、卖、差、无方向 | 仅 signed 版本有效不支持无方向注意力故事 |
| 时间伪标签 | 因子和横截面 | 预测前一窗口/不可被因子影响的标签 | 能“预测过去”提示时间错位或共同日内季节性 |
| 严格样本外 | 冻结事件定义、`T`、带宽、年龄段、阈值 | 后续月份/年份 | 只在探索期有效说明选择偏差 |

随机化和置信区间的基本单位应至少是交易日或股票日簇；不能把几千万条消息当作独立样本来获得虚假的极小 p-value。

## 10. 建议的分阶段 go/no-go 门槛

### Gate A：数据和统计测量

必须全部满足：

- 用 `seq` 重建当前深市可重建订单的生命周期，并对可观测侧通过条件数量守恒；
- 产出风险集、右删失和竞争成交 exposure；
- 定义 09:35 decision-time 的 receipt-visible set、缺失父订单和不完整生命周期 coverage；若做不到则明确限定为 event-time 研究；
- 分开首次撤单、消息和数量口径；
- 在深市内分层限价/市价和可识别/不可识别自动撤单；沪市留待独立合同；
- 合成无周期 hazard 下各主统计量均值接近预期 null；
- 报告支持量、有效订单数和缺失；`CKA` 可保留数学上的 0，但必须同时标记 `pair_support=false`，不得把它解释为“有充分机会且无结构”。

任一不满足：停止经济解释，只保留数据诊断。

### Gate B：机制特异性

至少满足：

- 风险集修正后 lifetime phase 仍稳定；
- 不由共同 wall-clock/channel 相位解释；
- 仅保留 `o_e≠o_f AND c_e≠c_f` 后仍有实质效应；
- 不只存在于自动撤单或单一订单类型；
- 股票日有充分横截面离散度，且不由少数头部股票或市场日公因子主导；
- 在深市板块、订单类型、月份/年份上能解释差异或稳定复现；
- 对非嵌套 `T`、去量化/rounding、带宽和数据版本扰动有符合机制的响应，并通过整体旋转不变性 oracle。

通过后名称仍建议为“周期性撤单结构/机械行为证据”，不升格为机构身份。

### Gate C：预测增量

必须在参数完全冻结后满足：

- 相对订单活动量、撤单率、流动性、波动和 signed OFI 有样本外增量；
- 收益定义可得、无时间重叠和可解释的交易延迟；
- IC、分组收益、覆盖率、换手和成本同时报告；
- 多个模式/参数的比较使用同一 revision、日期、universe 和资源合同；
- 结论表述为观察性预测，不写成因果 A/B。

满足订单级、有限 `[0,1]` 分数和明确分母时可以讨论“代理软占比/平均代理证据”；只有未来获得账户/算法真值并完成 out-of-sample calibration，才可以讨论“真实算法概率/真实算法单占比”，只有获得参与者类型真值才可以进一步讨论“机构关注”。

## 11. 对待审计划的最小修改清单

1. 把 `CKE/CCC/CKA` 及未校准分数的 `algorithm_share`、`institution_attention` 语义改为 `periodic_cancel_structure` 或 `mechanical_behavior_evidence`；合规订单级分数可保留“代理软占比”。
2. 将风险集/背景强度从“未来升级”提升为 P0 主路径；删除“完整周期即 `q=1/B`”和未加条件的“CCC 抗年龄包络”。
3. 主面板加入 `Y^N/Y^Q/dN^F/dN^M/dQ^C` 与删失、竞争风险字段。
4. 增加 `wall_clock_phase` 与 `lifetime_phase` 双分支及 channel 同步诊断。
5. 本版限定 SZSE，主结果优先 `L` 限价单，并显式隔离 `M/U/IOC` 与无法解析的自动撤单；SSE 另建合同。
6. 增加仅保留 `o_e≠o_f AND c_e≠c_f` 的统计量，并用 inclusion–exclusion 校验；随机化按订单/时间块整簇进行。
7. 将 `CKE/CCC/CKA` 保留为二阶结构量；另做唯一订单、交叉拟合的一阶平均代理证据/代理软占比。
8. 将 `T=500/1000ms` 标为嵌套格点兼容性，不解释为已识别的基本周期；参数只在收益外训练集冻结。
9. 收益检验加入方向版本、基础活动/流动性控制、严格可执行 entry 和 purged walk-forward。
10. 把“算法关注越高，未来收益越高”降级为可证伪的备择假说，不作为默认符号。
11. 新建版本化结构诊断/订单软证据 registry，冻结字段级事件资格、核向量、支持门槛、hash/seed 和完整列数。
12. 增加 `received_time` cutoff 后按 seq 重放、缺失父订单和不完整生命周期审计；除非另有全通道 arrival log，不声称 channel-global 连续 watermark。
13. 标签产物增加 anchor timestamp/age、目标成交支持和共同样本诊断；任何新 entry 使用新的 label/evaluation ID。
14. 保持既定 `100G` guard、精确 revision、clean checkout、output/scratch/formal-results 和证据哈希合同；benchmark 只决定 worker、分片和 watchdog 参数。

## 12. 一手来源与其在本审查中的用途

### 监管与交易所文件

- U.S. SEC (2010), [Concept Release on Equity Market Structure](https://www.sec.gov/rules/concept/2010/34-61358.pdf)：HFT 定义边界及“快速大量撤单”只是常见特征之一。
- ESMA, [MiFID II Article 4 definitions](https://www.esma.europa.eu/publications-and-data/interactive-single-rulebook/mifid-ii/article-4-definitions)：算法交易与高频算法技术的正式定义。
- European Commission, [Delegated Regulation (EU) 2017/580, RTS 24](https://eur-lex.europa.eu/eli/reg_del/2017/580/oj/eng)：订单/算法标识、事件时间戳与序号的监管记录要求。
- European Commission, [Delegated Regulation (EU) 2017/566, RTS 9](https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX%3A32017R0566)：OTR 的参与者级计算、消息定义和特定场所生成撤单排除。
- 中国证监会 (2024), [《证券市场程序化交易管理规定（试行）》发布页](https://www.csrc.gov.cn/csrc/c100028/c7480577/content.shtml)：程序化交易定义与报告识别框架。
- 深圳证券交易所 (2025), [《程序化交易管理实施细则》](https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020250403603802169453.pdf)：单账户高频阈值、额外报告及机构拆单算法条款。
- 深圳证券交易所, [STEP 行情数据接口规范](https://investor.szse.cn/marketServices/technicalservice/interface/P020240531618144293021.pdf)：撤单行情同时覆盖主动/自动撤单。
- 深圳证券交易所, [Binary 行情数据接口规范](https://www.szse.cn/marketServices/technicalservice/interface/P020230904554302750296.pdf)：毫秒级 `LocalTimeStamp` 定义。
- 上海证券交易所 (2026), [交易规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)：撤单时段与自动撤销订单类型。
- 上海证券交易所, [Binary 行情数据接口规范](https://www.sse.com.cn/services/tradingtech/data/c/10821676/files/9d586a8c375746c6aa2ba7a63c45912d.pdf)：逐笔消息序号、毫秒时间戳和删除委托语义。

### 原始论文/作者方法说明

- Hasbrouck, J. & Saar, G. (2013), [Low-Latency Trading](https://pages.stern.nyu.edu/~jhasbrou/Research/lowLatencyTrading/lowLatencyTradingHasbrouckSaarJFM.pdf)；作者 [Strategic Runs FAQ](https://pages.stern.nyu.edu/~jhasbrou/Research/lowLatencyTrading/lowLatencyTradingFAQ.html)：墙钟周期性、strategic runs 构造、代理而非直接观察、市场质量内生性。
- Hendershott, T., Jones, C. & Menkveld, A. (2011), [Does Algorithmic Trading Improve Liquidity?](https://faculty.haas.berkeley.edu/hender/Algo.pdf)：消息流代理及 Autoquote 工具变量；结果是流动性/价格发现，不是未来正收益。
- Hendershott, T. & Riordan, R. (2013), [Algorithmic Trading and the Market for Liquidity](https://faculty.haas.berkeley.edu/hender/ATMonitor.pdf)：直接标识 AT 的流动性供需和市场状态反应。
- Hagströmer, B. & Nordén, L. (2013), [The Diversity of High-Frequency Traders](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2153272)：做市与机会型 HFT 的异质性及 OTR 差异。
- Khomyn, M. & Putniņš, T. (2021), [Algos Gone Wild](https://www.pure.ed.ac.uk/ws/portalfiles/portal/222121684/KhomynPutninsJBF2021AlgosGoneWild.pdf)：高撤单/OTTR 的合法做市与市场状态驱动因素。
- Brogaard, J., Hendershott, T. & Riordan, R. (2014；链接为 2013 working-paper version), [High-Frequency Trading and Price Discovery](https://www.ecb.europa.eu/pub/pdf/scpwps/ecbwp1602.pdf)：带 HFT 标签数据中，买卖方向而非无符号活动量预测秒级价格变化。
- Cont, R., Kukanov, A. & Stoikov, S. (2014), [The Price Impact of Order Book Events](https://arxiv.org/abs/1011.6402)：包含限价单、成交和撤单的 signed OFI 与同一短区间价格变化、深度的关系；不作为未来收益预测证据。
- Lo, A., MacKinlay, A. & Zhang, J. (2002), [Econometric Models of Limit-Order Executions](https://web.mit.edu/Alo/www/Papers/JFE2002_Pub.pdf)：订单寿命和删失的生存分析基础。
- Chakrabarty, B., Han, Z., Tyurin, K. & Zheng, X. (2006), [A Competing Risk Analysis of Executions and Cancellations](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=934785)：成交与撤单的竞争风险处理。

## 13. 本报告范围

本报告只完成计划审查、数据语义核对和一手资料研究；没有修改因子代码、运行真实数据、计算 IC、提交 Git 或部署服务器。任何关于当前因子有效性、性能和未来收益的判断均需后续实证，不能从本报告机械外推。
