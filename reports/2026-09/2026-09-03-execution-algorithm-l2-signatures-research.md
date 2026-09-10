# 执行算法在 Level-2 数据中的可观测痕迹：一手资料研究

日期：2026-09-03

## 1. 结论

公开 Level-2 数据通常没有账户、母单或算法名称。美国 SEC 也明确指出，公开数据不显式标记算法交易或高频交易时，识别相关活动很困难。[SEC《算法交易报告》，第 69 页](https://www.sec.gov/files/Algo_Trading_Report_2020.pdf) 因此，本文研究的是“执行算法行为证据”，不是算法身份。

一手资料显示，现代执行算法主要留下四类结构：

1. **进度控制。** TWAP、VWAP、POV 会比较目标进度和实际成交，落后后追赶，领先后放慢。
2. **状态控制。** Arrival Price、IS、价格变体 POV 会根据价格、剩余时间和风险偏好改变子单量及主动性。
3. **隐藏与补量。** Iceberg、reserve、Dark Ice 会限制可见量，展示部分成交后继续补量。
4. **联合报价与反识别。** 被动算法会同时管理多个价位；供应商还会随机化下单时间和数量，并在盘口不稳定时改变暴露。

固定秒数、固定手数和撤单只是其中一小部分。下列八项用于把供应商机制翻译成可计算的 L2 数值构造：

- POV 跟踪误差纠正；
- TWAP/VWAP 进度欠账填补；
- 成交耗尽后的合成冰山补量；
- 多价位订单束的暴露守恒；
- 价格状态到下单动作的重复映射；
- 盘口不稳定时的报价退让；
- 全成全撤的深度阈值；
- 被动等待、主动追赶、再回到被动的状态切换。

后文把这八类机制全部写成可以直接由 `[09:30,09:35)` Level-2 数据计算的订单分数和股票日因子。

## 2. 一手资料给出的数据与机制边界

### 2.1 逐笔数据能观察什么

以深交所 Binary 行情规范为例，逐笔委托消息包含频道、消息序号、证券代码、价格、数量、方向和时间；逐笔成交消息包含买卖双方委托索引、成交价、成交量、成交或撤销类型和时间。这些字段足以重建可见订单生命周期、成交引用和下单前盘口。[深交所 Binary 行情数据接口规范 Ver1.16](https://www.szse.cn/marketServices/technicalservice/interface/P020240531617966177309.pdf)

数据里没有账户、券商、母单、算法名称和策略参数。`ChannelNo` 是行情频道，不是账户或算法 ID。深交所交易规则还允许最优五档即时成交剩余撤销、即时成交剩余撤销和全额成交或撤销等市价申报，因此逐笔数据中的“成交后快速撤余量”和“零成交后快速撤单”都是可以计算的订单结果。[深交所《交易规则（2026 年修订）》第 3.3.3—3.3.6 条](https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020260424690713155663.pdf)

规则和接口版本要与样本日期对应。上面的 2026 年修订规则用于说明当前制度；更早样本应换成当时有效版本。

### 2.2 供应商机制如何转成公开数据因子

FINRA 对算法程序的列举包括：把大单拆成子单、决定价格和数量及去向、选择展示或隐藏、根据成交量改变主动性、执行 VWAP/TWAP、处理证券篮子和向 ATS 发单。[FINRA Regulatory Notice 15-06](https://www.finra.org/rules-guidance/notices/15-06) Lillo、Mike 和 Farmer 的原始论文也说明，母单逐步拆分会在子单方向和执行率上留下持续性。[Lillo, Mike & Farmer, *A Theory for Long-memory in Supply and Demand*](https://oms-inet.files.svdcdn.com/production/files/TheoryForLongMemory.pdf?dm=1553075523) 这些行为通常跨越多条消息，所以本文仍以订单为最终计数对象，但会用相邻订单和盘口状态计算每条订单的证据分数。

第 3 节每一小节先写一手资料明确说明的产品机制，再写由该机制推导出的数值因子。后者是本文的构造，不代表来源文件声称该公式能够识别真实算法身份。

设 `[09:30,09:35)` 内全部有效新订单集合为 $O$，总数为 $N$；方向 $s=+1$ 表示买，$s=-1$ 表示卖。第 $k$ 类行为给订单 $i$ 一个 $[0,1]$ 分数 $\phi_{k,i}$：

$$
F_{k}^{s}=\frac{1}{N}\sum_{i\in O,\,s_i=s}\phi_{k,i}.
$$

所有因子分别输出 `buy` 和 `sell`，并使用同一个全部订单数 $N$ 作分母。项目要检验的无方向关注度为 $F_k^{buy}+F_k^{sell}$，但基础列仍保留两个方向。

如果一条订单同时属于多个局部序列，只取该因子下的最大分数，不重复累加。需要观察未来 $H$ 毫秒结果的订单，只使用 $t_i\leq09{:}35-H$ 的事件；09:35 之后的数据不参与计算。

## 3. 供应商怎样设计执行算法

### 3.1 TWAP 和 VWAP：沿目标轨迹执行，但允许战术偏离

Instinet 对 TWAP 的说明是：目标轨迹为起止时刻之间的直线，但执行会在 style 允许的范围内调整子单大小和时点；产品还提供按固定时间或固定股数追赶进度的设置。其 VWAP 轨迹来自 15、30、60 个交易日成交量剖面的组合，同时允许战术性调整和最大参与率限制。[Instinet《Electronic Trading & Training Pack》，第 37—47 页](https://www.instinet.com/sites/default/files/public/documents/2022/Electronic_Trading_and_Training_Pack_Dec_2021%28updated_-_18022022%29.pdf)

IBKR 的当前文档也显示，VWAP 可以限制最大 ADV 占比、尽量不吃流动性，并在限价导致成交不足时加速；TWAP 可以附加价格条件。[IBKR VWAP](https://ibkrcampus.com/docs/general/order-types/algorithmic-orders/ib-algorithms/vwap)；[IBKR TWAP](https://ibkrcampus.com/campus/trading-lessons/time-weighted-average-price-twap/)

可以直接推导出的 L2 数值是：每一笔主动子单使实际累计进度向直线时间轨迹或市场成交量轨迹靠近了多少。对应第 4.2 节的 `P2_twap_debt` 和 `P2_vwap_debt`。

### 3.2 POV/PVOL：目标参与率和误差纠正

SEC 将指定市场成交量占比的 PVOL/POV 与 VWAP、TWAP、最小实现缺口并列为券商常见核心算法。[SEC《算法交易报告》，第 35—36 页](https://www.sec.gov/files/Algo_Trading_Report_2020.pdf)

IBKR Percentage of Volume 允许用户设定目标参与率；价格变体会在买入价格较低、卖出价格较高时提高参与率，时间和剩余数量变体则会改变初始到终端参与率。[IBKR Percentage of Volume](https://ibkrcampus.com/campus/trading-lessons/percentage-of-volume/)；[价格变体](https://ibkrcampus.com/campus/trading-lessons/price-variant-percentage-of-volume/)；[时间变体](https://ibkrcampus.com/campus/trading-lessons/time-variant-percentage-of-volume/)；[剩余数量变体](https://ibkrcampus.com/campus/trading-lessons/size-variant-percentage-of-volume/)

Instinet PART 会用历史成交量剖面决定被动展示量，再根据实时市场成交量维持目标、最低和最高参与率。DynaPART 还会根据绝对收益或相对指数收益，把参与率设置成 Value 或 Momentum 响应。[Instinet 文档，第 58—64 页](https://www.instinet.com/sites/default/files/public/documents/2022/Electronic_Trading_and_Training_Pack_Dec_2021%28updated_-_18022022%29.pdf)

可以直接推导出的 L2 数值是：近期同侧主动子单对应的实际参与率中心，以及当前子单使累计参与率误差缩小的比例。对应第 4.1 节的 `P1_pov_feedback`。

### 3.3 Arrival Price / IS：风险、冲击、价格和期限共同决定主动性

Almgren 与 Chriss 的原始论文把最优执行写成波动风险与永久、临时冲击成本的权衡。[Almgren & Chriss, *Optimal Execution of Portfolio Transactions*](https://doi.org/10.21314/JOR.2001.041) Bertsimas 与 Lo 则在固定股数和有限期内，根据冲击函数及市场状态求最小期望执行成本的动态序列。[Bertsimas & Lo, *Optimal Control of Execution Costs*](https://web.mit.edu/Alo/www/Papers/bertlo98.html)

Instinet IS 以 arrival price 为基准，根据冲击成本、机会成本和风险偏好计算执行期限。更激进的 style 通常缩短期限；产品还提供 “I Would” 价格，达到有利价格后可以解除原来的轨迹和最大参与率限制。[Instinet 文档，第 51—53 页](https://www.instinet.com/sites/default/files/public/documents/2022/Electronic_Trading_and_Training_Pack_Dec_2021%28updated_-_18022022%29.pdf) IBKR Arrival Price 也把下单时的买卖价中点作为目标，风险厌恶度决定执行速度和潜在冲击。[IBKR Arrival Price](https://ibkrcampus.com/campus/trading-lessons/arrival-price/)

可以直接推导出的 L2 数值有两类：有利价格变化对后续订单主动性的可重复解释度，以及被动订单长时间未成交后出现主动追赶的强度。对应第 4.5 节和第 4.8 节。

### 3.4 Iceberg / reserve：展示部分耗尽后补量

Nasdaq reserve order 由展示部分和非展示部分组成，展示量耗尽后由系统补充。[Nasdaq Reserve Order 技术通知](https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2014-57) IBKR Dark Ice 允许展示量小于实际订单量，并把展示量在用户设置附近随机化约正负 50%。[IBKR Dark Ice](https://ibkrcampus.com/campus/trading-lessons/dark-ice/)

Zotikov 与 Antonov 针对 CME 完整深度数据的原始研究区分了两类消息痕迹：原生冰山单可由静态挂单量与实际成交量的差异、成交后的修改消息识别；参与者管理的合成冰山单表现为成交后很短时间内有新的同价限价单到达。[Zotikov & Antonov, *CME Iceberg Order Detection and Prediction*](https://arxiv.org/abs/1909.09495) Esser 与 Mönch 也把 iceberg 描述为只显示一个 peak，peak 完全成交后新的 peak 以新时间戳进入。[Esser & Mönch, *The Navigation of an Iceberg*](https://doi.org/10.1016/j.frl.2006.12.003)

公开 A 股逐笔数据没有 Nasdaq reserve 标签，因此本文只计算能够直接看到的“订单被成交完全耗尽—同侧同价快速补单”链。对应第 4.3 节。

### 3.5 被动 pegging、多价位管理与盘口状态

IEX D-Peg 是非展示订单，稳定状态下可以向中点提高价格；IEX 的报价信号认为价格即将恶化时，D-Peg、P-Peg 和 D-Limit 会降低主动性或重定价。[IEX D-Peg](https://www.iex.io/products/equities/order-types/d-peg)；[IEX Signal/Crumbling Quote](https://www.iex.io/technology)

Instinet MAKE 会使用历史、近期和实时数据，在多个价格层级和目的地上决定子单大小、分布和时点。更高 urgency 对应更大、更频繁的订单，较低 urgency 对 adverse-selection 信号更敏感。[Instinet 文档，第 20—22 页](https://www.instinet.com/sites/default/files/public/documents/2022/Electronic_Trading_and_Training_Pack_Dec_2021%28updated_-_18022022%29.pdf)

可以直接推导出的本地簿数值是：一组相邻价位订单在重配前后的总暴露和相对盘口几何有多稳定，以及单笔被动订单的报价退让是否随近期盘口不稳定度增加。对应第 4.4 节和第 4.6 节。

### 3.6 Liquidity seeking、FOK 和最小成交量

SEC 报告称，券商算法会在交易所、ATS、单一交易商平台和内部风险簿间寻找流动性，并可能同时提供或获取流动性。[SEC《算法交易报告》，第 35—36 页](https://www.sec.gov/files/Algo_Trading_Report_2020.pdf) Instinet Nighthawk 和 Virtu Covert 均提供暗池或条件场所聚合，并允许最小成交量等控制。[Instinet 文档，第 14—15 页](https://www.instinet.com/sites/default/files/public/documents/2022/Electronic_Trading_and_Training_Pack_Dec_2021%28updated_-_18022022%29.pdf)；[Virtu EU Algo Quick Guide](https://www.virtu.com/wp-content/themes/virtu-2019/microsite/documents/eu-algo-quick-guide.pdf)

IEX Router 会根据规模使用 IOC 或 FOK，以减少部分成交造成的信息泄露。[IEX Router](https://www.iex.io/products/equities/router) Nasdaq M-ELO 也支持 minimum quantity，但公开成交没有专门的 M-ELO 标识。[Nasdaq M-ELO FAQ](https://www.nasdaqtrader.com/Content/ProductsServices/TRADING/M-ELO-FAQs.pdf)

暗池轮询和跨场所路径不在单一 A 股公开簿中，本文不把它们做成因子。当前数据能直接计算的是：订单量与下单前可成交深度之间是否反复呈现“深度足够则全成、深度不足则全撤”的阈值结构。对应第 4.7 节。

### 3.7 Anti-gaming 和主动随机化

IBKR Accumulate/Distribute 把大订单分成小增量，可以在满足价格、持仓和市场条件时运行，也可以追赶落后进度；官方说明允许随机化数量和时间，以降低规律被市场识别的可能性。[IBKR Accumulate/Distribute](https://ibkrcampus.com/campus/trading-lessons/accumulate-distribute/) Dark Ice 也会随机化展示量。[IBKR Dark Ice](https://ibkrcampus.com/campus/trading-lessons/dark-ice/)

Instinet Cobra 明确说明会改变战术以避免可预测模式，Nighthawk 和 MAKE 则会根据短期波动、adverse-selection 信号、footprint 和 urgency 改变暴露及更新行为。[Instinet 文档，第 14—23 页](https://www.instinet.com/sites/default/files/public/documents/2022/Electronic_Trading_and_Training_Pack_Dec_2021%28updated_-_18022022%29.pdf) Nasdaq 的 Dynamic M-ELO 也会按股票和市场稳定状态动态改变等待期。[Nasdaq Dynamic M-ELO 技术通知](https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2024-6)

这意味着新因子不应要求数量完全相同或间隔严格固定。第 4 节的公式主要使用参与率误差、进度误差、成交后补量、联合暴露和状态—动作关系，对主动随机化更稳健。

## 4. 八组可直接计算的数值因子

### 4.0 公共变量

对每笔新订单 $i$，从逐笔委托、成交和下单前盘口直接得到：

- $t_i,p_i,q_i,s_i$：时间、价格、申报量和方向；
- $x_i^{imm}$：订单进入后的同一连续撮合链中，由成交引用归属于该订单的成交量；按消息序号向后扫描，遇到第一条不再引用该订单的非成交消息即结束该撮合链；
- $x_i^{tot}$：截至 09:35、由成交引用归属于该订单的累计成交量；
- $u_i=x_i^{imm}/q_i$：立即成交比例，范围为 $[0,1]$，作为主动性；
- $bid_i^-,ask_i^-$：订单进入前的最佳买价和最佳卖价；
- $m(t)=[bid(t)+ask(t)]/2$：时点 $t$ 的中间价；
- $M(t)$：窗口起点到 $t$ 的全市场累计成交量；
- $tick$：证券价格最小变动单位。

主动订单集合记为 $A^s=\{i:s_i=s,x_i^{imm}>0\}$。所有需要订单先后关系的计算都按交易所消息序号排序，时间戳只用于计算间隔。

公式中的 $[x]_+=\max(x,0)$，$\epsilon=10^{-12}$ 只用于避免除零。滚动稳健标准化统一使用

$$
\widetilde z_i=\frac{z_i-\operatorname{median}(z_{hist})}
{1.4826\operatorname{MAD}(z_{hist})+\epsilon}.
$$

### 4.1 P1：POV 跟踪误差纠正因子

对方向 $s$ 的主动订单按序排列。令 $h(i)$ 为上一笔同侧主动订单，$v_i=M(t_i^-)-M(t_{h(i)})$，即两笔同侧主动订单之间、且不含当前订单自身成交的市场成交量。定义单次参与率

$$
r_i=\frac{x_i^{imm}}{v_i+\epsilon}.
$$

使用此前五笔有效同侧主动订单估计当前参与率中心：

$$
\widehat\rho_i=\operatorname{median}(r_{i-5},\ldots,r_{i-1}).
$$

此前五段的累计误差和加入当前段后的误差为

$$
E_i^-=\widehat\rho_i\sum_{u=i-5}^{i}v_u-\sum_{u=i-5}^{i-1}x_u^{imm},
\qquad
E_i^+=E_i^- - x_i^{imm}.
$$

订单分数定义为

$$
\phi_{P1,i}=
\mathbf 1(i\in A^s)\cdot
\frac{[|E_i^-|-|E_i^+|]_+}{|E_i^-|+x_i^{imm}+\epsilon}
\cdot
\exp\!\left[-\left|\log\frac{x_i^{imm}+1}{\widehat\rho_i v_i+1}\right|\right].
$$

第一项衡量当前子单把累计参与误差缩小了多少，第二项衡量当前成交量与近期目标参与率是否一致。此前不足五个有效观测时分数为 0。固定输出 `K=5` 和 `K=10` 两个版本；两者都是正式数值列。

### 4.2 P2：TWAP/VWAP 进度欠账填补因子

设窗口为 $[T_0,T_1)$。方向 $s$ 在窗口内的主动成交总量为

$$
X_T^s=\sum_{i\in A^s}x_i^{imm}.
$$

订单 $i$ 之前和之后的实际累计进度为

$$
P_i^-=\frac{\sum_{h\in A^s,t_h<t_i}x_h^{imm}}{X_T^s+\epsilon},
\qquad
P_i^+=P_i^-+\frac{x_i^{imm}}{X_T^s+\epsilon}.
$$

两条目标轨迹分别为

$$
S_i^{TWAP}=\frac{t_i-T_0}{T_1-T_0},
\qquad
S_i^{VWAP}=\frac{M(t_i^-)}{M(T_1^-)+\epsilon}.
$$

对 $z\in\{TWAP,VWAP\}$，定义订单填补进度欠账的比例：

$$
\phi_{P2_z,i}=u_i\cdot
\frac{[(S_i^z-P_i^-)_+-(S_i^z-P_i^+)_+]_+}
{(S_i^z-P_i^-)_++\epsilon}.
$$

这直接形成四列：`P2_twap_debt__buy/sell` 和 `P2_vwap_debt__buy/sell`。它不要求下单间隔规则，只看一笔订单是否在当时填补了相对目标轨迹的落后进度。

### 4.3 P3：合成冰山补量因子

对新订单 $i$，寻找最近一个同侧同价订单 $j$。只有当 $j$ 的剩余可见量在 $t_e<t_i$ 被成交降为 0，且 $t_i-t_e\leq\tau$ 时，$i$ 才构成一次补量。令 $L_i$ 为截至订单 $i$、同侧同价连续“完全成交—补量”的链长，定义

$$
\phi_{P3,i}^{(\tau)}=
\mathbf 1(i\text{ 为同侧同价补量})
\cdot \exp\!\left(-\frac{t_i-t_e}{\tau}\right)
\cdot \min\left(1,\frac{L_i}{3}\right).
$$

固定输出 $\tau=50\text{ ms}$ 和 $200\text{ ms}$ 两组。数量不要求完全相同，因为供应商公开产品会随机化展示量。只有成交完全耗尽触发补量；撤单后重挂不进入这个因子。

如果某交易所数据不能用委托索引确认订单被完全成交，该交易所对应列记为不可用，不用聚合盘口下降替代订单级耗尽。

### 4.4 P4：多价位订单束暴露守恒因子

定义一个“重配事件”：同侧相邻价位上至少两笔存量订单在 50 ms 内因成交或撤销退出，随后 50 ms 内至少有两笔同侧被动新单进入两个或更多价位。退出订单集合为 $R$，新订单集合为 $A$。

对退出订单，令 $e_i$ 为该重配事件内因成交或撤销而从盘口减少的可见量；对新增订单，令 $e_i=q_i$。两组订单的总量、价格重心和价位数为

$$
Q_G=\sum_{i\in G}e_i,
\qquad
\bar p_G=\frac{\sum_{i\in G}e_ip_i}{Q_G},
\qquad
L_G=|\{p_i:i\in G\}|,
\quad G\in\{R,A\}.
$$

令 $\Delta BBO$ 为同侧最佳价在退出组和新增组之间的 tick 变化。定义重配事件分数

$$
w_{P4}(R,A)=
\left[1-\frac{|Q_A-Q_R|}{Q_A+Q_R+\epsilon}\right]
\cdot
\exp\!\left[-\left|\frac{\bar p_A-\bar p_R}{tick}-\Delta BBO\right|\right]
\cdot
\min\left(1,\frac{\min(L_A,L_R)}{2}\right).
$$

新增组中每笔订单取 $\phi_{P4,i}=w_{P4}(R,A)$；一笔订单落入多个事件时取最大值。这个因子同时要求总暴露接近、订单束随盘口整体移动、前后都覆盖多个价位，与单笔报价几何不同。

### 4.5 P5：价格状态—主动性重复映射因子

对订单 $i$，用进入前一秒的中间价变化定义方向有利程度：

$$
f_i=-s_i\,[\log m(t_i^-)-\log m(t_i-1\text{s})].
$$

在此前 20 笔同侧订单上，把 $f$ 和主动性 $u=x^{imm}/q$ 分别用滚动中位数和 MAD 标准化，得到 $\widetilde f_h,\widetilde u_h$，再估计一元回归

$$
\widetilde u_h=\alpha_i+\beta_i\widetilde f_h+\varepsilon_h.
$$

当前订单的预测值和滚动残差尺度为 $\widehat u_i=\alpha_i+\beta_i\widetilde f_i$、$\widehat\sigma_i=\operatorname{MAD}(\varepsilon_h)$。订单分数为

$$
\phi_{P5,i}=\min(1,|\beta_i|)
\cdot
\frac{|\beta_i\widetilde f_i|}{|\alpha_i|+|\beta_i\widetilde f_i|+\epsilon}
\cdot
\exp\!\left(-\frac{|\widetilde u_i-\widehat u_i|}{\widehat\sigma_i+\epsilon}\right).
$$

该分数不预设 Value 或 Momentum 方向；$|\beta_i|$ 衡量状态依赖强度，最后一项衡量当前订单是否继续执行此前的价格—主动性规则。此前不足 20 笔同侧订单时分数为 0。可另用 $\log(1+q_i)$ 替代主动性 $u_i$，形成 `price_to_size` 版本。

### 4.6 P6：盘口不稳定—报价退让因子

只对非立即成交的被动新单计算。订单进入前 500 ms 内，记：

- $n_i^{mid}$：中间价发生至少一 tick 变化的次数；
- $n_i^{dep}$：最佳买档或卖档被成交完全耗尽的次数；
- $n_i^{spr}$：价差扩大的次数。

盘口不稳定度定义为

$$
c_i=1-\exp\left[-\frac{n_i^{mid}+n_i^{dep}+n_i^{spr}}{3}\right].
$$

订单相对本侧最佳价的退让距离为

$$
d_i=
\begin{cases}
\max(0,(bid_i^- - p_i)/tick),&s_i=+1,\\
\max(0,(p_i-ask_i^-)/tick),&s_i=-1,
\end{cases}
\qquad
r_i=\min(1,d_i/3).
$$

在此前 20 笔同侧被动订单上，将 $c$、$r$ 分别标准化，并估计 $\widetilde r_h=\alpha_i+\beta_i\widetilde c_h+\varepsilon_h$。只保留“越不稳定、报价越退让”的正斜率：

$$
\phi_{P6,i}=\min(1,[\beta_i]_+)
\cdot
\exp\!\left(-\frac{|\widetilde r_i-(\alpha_i+\beta_i\widetilde c_i)|}
{\operatorname{MAD}(\varepsilon_h)+\epsilon}\right).
$$

这个分数来自新单的报价位置，不以撤单次数或撤单时间为分子。此前 20 笔不足时为 0。

### 4.7 P7：全成全撤深度阈值因子

对进入时可成交、且限价范围完全落在公开深度档位内的订单 $i$，从下单前盘口重建其对手方可成交深度 $D_i$。令订单可见结果为：在 $\tau$ 内完全成交

$$
full_i=\mathbf 1(x_i^{tot}=q_i,\Delta t_i^{fill}\leq\tau),
$$

以及零成交且在 $\tau$ 内出现撤单记录

$$
kill_i=\mathbf 1(x_i^{tot}=0,\Delta t_i^{cancel}\leq\tau).
$$

这里不区分主动撤销和交易所自动撤销，只使用逐笔数据能直接观察的结果。

单笔阈值一致性为

$$
z_i=\mathbf 1(D_i\geq q_i)\,full_i+
\mathbf 1(D_i<q_i)\,kill_i.
$$

为了体现“反复使用同一阈值”，取此前 20 笔同侧可成交订单中，申报量与 $q_i$ 相差不超过 10% 的集合 $H_i$。令

$$
n_i^+=\sum_{h\in H_i}\mathbf 1(D_h\geq q_h),
\qquad
n_i^-=\sum_{h\in H_i}\mathbf 1(D_h<q_h),
$$

分别表示历史上深度足够和深度不足的观测数，定义

$$
\phi_{P7,i}=z_i\cdot
\frac{\sum_{h\in H_i}z_h}{|H_i|+\epsilon}
\cdot \min\left(1,\frac{n_i^+}{2}\right)
\cdot \min\left(1,\frac{n_i^-}{2}\right).
$$

固定输出 $\tau=10$ ms 和 100 ms 两个版本；若行情时间精度低于该阈值，相应版本记为不可用。这个因子和“精确吃完一档”不同：它使用订单总量相对限价范围内全部可成交深度的全成/全撤结果。

### 4.8 P8：被动等待—主动追赶—被动恢复因子

寻找同侧三元组 $(j,i,k)$：

1. $j$ 是被动订单，在 $i$ 到来前已经等待至少 500 ms，且尚未完全成交；
2. $i$ 在 $j$ 之后 5 秒内到达并立即成交；
3. $k$ 在 $i$ 之后 1 秒内到达，又是同侧被动订单。

令 $R_j(i)$ 为 $i$ 到来前订单 $j$ 的未成交量，三元组分数为

$$
w_{P8}(j,i,k)=
\frac{R_j(i)}{q_j}
\cdot \min\left(1,\frac{t_i-t_j}{5\text{s}}\right)
\cdot u_i
\cdot \exp\left[-\frac{t_k-t_i}{1\text{s}}\right].
$$

三元组中的三笔新订单都获得该分数；一笔订单属于多个三元组时取最大值。该因子直接度量被动订单未成交后短暂升级为主动执行、随后重新转回被动的状态切换，不要求撤掉原被动订单。

## 5. 因子总览与项目映射

| 因子 | 厂商机制依据 | 直接使用的 L2 字段 | 数值构造的重点 |
|---|---|---|---|
| P1 POV 误差纠正 | SEC、IBKR POV、Instinet PART | 同侧主动订单、成交引用、区间市场成交量 | 参与率反馈，不是到达间隔规律 |
| P2 TWAP/VWAP 欠账填补 | Instinet、IBKR | 时间、市场累计量、订单立即成交量 | 轨迹误差被订单填补，不是一般响应时延 |
| P3 合成冰山补量 | CME 原始论文、Nasdaq reserve、IBKR Dark Ice | 订单 ID、完全成交时刻、同侧同价新单 | 成交后的补量链，不依赖撤后重挂 |
| P4 多档暴露守恒 | Instinet MAKE | 多档新增/退出、数量、价格、BBO | 多订单联合几何，不是 C6 单笔价格函数 |
| P5 价格—主动性映射 | IBKR Price Variant、Instinet IS/DynaPART | 中间价、方向、立即成交比例 | 重复状态控制，不是一次行情响应 |
| P6 不稳定—退让映射 | IEX Signal、Instinet anti-gaming | 盘口变化、档位耗尽、价差、被动报价距离 | 新单位置随状态变化，不以撤单为分子 |
| P7 全成/快撤阈值 | 深交所规则、Nasdaq、IEX | 限价范围深度、累计成交量、快速撤单 | 深度断点，不是 C7 的单档精确吃量 |
| P8 被动—主动—被动 | Instinet TWAP/IS、IBKR catch-up | 订单等待、未成交量、立即成交、后续被动单 | 执行状态切换，不是固定节拍 |

P3、P4、P7、P8 是明确的事件级模式；P1、P2、P5、P6 是逐笔滚动控制关系。八组构造都给每条实际订单一个 $[0,1]$ 分数，再按共同订单总数聚合，符合“算法行为证据平均强度”的口径。

这八项是供应商机制的数值化资料库，不是经全项目去重后的“新增因子”清单。与现有文档对照后：P1、P2 已由 B2 及相关进度控制构思覆盖；P3 对应 `f40`/B4；P4 对应 B5；P5、P6 落在 B3、B6、C4 及旧响应族的范围内；P7 已在既有 P7/C7 路线中提出；P8 与既有被动—主动切换链重叠。它们可为已有因子落公式和选参数提供依据，但不应换名后重复登记为新因子。

## 6. 计算口径和评价

### 6.1 时间与顺序

- 盘口状态使用订单到达前的快照，不能包含订单自己造成的变化。
- 同时间戳事件按交易所消息序号排序。
- P3、P7、P8 需要后续结果，只使用能在 09:35 前完整观察的订单。
- 订单引用不完整、消息序号断裂或所需盘口不能重建时，该股票日对应因子记为不可用。
- 所有滚动回归和滚动中位数只使用当前订单之前的样本。

### 6.2 正式输出

每个因子固定输出：

$$
F_k^{buy}=\frac{\sum_{i:s_i=buy}\phi_{k,i}}{N},
\qquad
F_k^{sell}=\frac{\sum_{i:s_i=sell}\phi_{k,i}}{N}.
$$

`buy+sell` 作为无方向算法关注度进入收益分析；`buy-sell` 可以保留为方向信息，但不替代两列基础输出。

### 6.3 只用三类收益评价

因子计算完成后，统一评价：

1. 日度截面 Pearson IC；
2. 日度截面 Spearman Rank_IC；
3. 分组收益率，包括组间单调性和最高组减最低组收益。

收益标签沿用项目现有口径：用 `[09:30,09:35)` 计算因子，预测 09:35 附近价格到 09:44—09:45 VWAP 的收益率。所有时间尺度、滚动笔数和公式在收益评价前固定，不根据 IC、Rank_IC 或分组结果逐日切换。

## 7. 来源清单

### 监管机构与交易所

- [U.S. SEC, *Staff Report on Algorithmic Trading in U.S. Capital Markets*](https://www.sec.gov/files/Algo_Trading_Report_2020.pdf)：算法决策维度、常见券商算法和公开数据识别边界。
- [FINRA Regulatory Notice 15-06](https://www.finra.org/rules-guidance/notices/15-06)：母子单拆分、量价路由、展示/隐藏、成交量响应、VWAP/TWAP 和篮子算法。
- [深交所 Binary 行情数据接口规范 Ver1.16](https://www.szse.cn/marketServices/technicalservice/interface/P020240531617966177309.pdf)：逐笔委托、成交、撤单字段和委托索引。
- [深交所《交易规则（2026 年修订）》](https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020260424690713155663.pdf)：竞价申报类型、IOC/FOK 类自动撤销、数量和价格单位。
- [Nasdaq Reserve Order 技术通知](https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2014-57)：展示量、隐藏量和展示耗尽后的补量。
- [Nasdaq M-ELO FAQ](https://www.nasdaqtrader.com/Content/ProductsServices/TRADING/M-ELO-FAQs.pdf)：等待期、最小成交量和公开行情标识。
- [Nasdaq Dynamic M-ELO 技术通知](https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2024-6)：等待期按股票和市场状态动态调整。
- [IEX D-Peg](https://www.iex.io/products/equities/order-types/d-peg)、[IEX Signal](https://www.iex.io/technology)、[IEX Router](https://www.iex.io/products/equities/router)：状态条件 pegging、报价信号和 IOC/FOK 路由。

### 券商与算法供应商

- [Instinet, *Electronic Trading & Training Pack*](https://www.instinet.com/sites/default/files/public/documents/2022/Electronic_Trading_and_Training_Pack_Dec_2021%28updated_-_18022022%29.pdf)：Nighthawk、WORK、MAKE、Cobra、VWAP、TWAP、IS、PART 和 DynaPART。
- [Virtu EU Algo Quick Guide](https://www.virtu.com/wp-content/themes/virtu-2019/microsite/documents/eu-algo-quick-guide.pdf)：暗池聚合、条件场所、IS、VWAP、TWAP、POV 和被动机会型执行。
- [IBKR VWAP](https://ibkrcampus.com/docs/general/order-types/algorithmic-orders/ib-algorithms/vwap)、[TWAP](https://ibkrcampus.com/campus/trading-lessons/time-weighted-average-price-twap/)、[Percentage of Volume](https://ibkrcampus.com/campus/trading-lessons/percentage-of-volume/)、[价格变体](https://ibkrcampus.com/campus/trading-lessons/price-variant-percentage-of-volume/)、[时间变体](https://ibkrcampus.com/campus/trading-lessons/time-variant-percentage-of-volume/)、[剩余数量变体](https://ibkrcampus.com/campus/trading-lessons/size-variant-percentage-of-volume/)、[Arrival Price](https://ibkrcampus.com/campus/trading-lessons/arrival-price/)、[Dark Ice](https://ibkrcampus.com/campus/trading-lessons/dark-ice/)、[Accumulate/Distribute](https://ibkrcampus.com/campus/trading-lessons/accumulate-distribute/)：基准轨迹、参与率反馈、量价时间变体、隐藏展示和随机化。

### 原始论文

- [Almgren & Chriss, *Optimal Execution of Portfolio Transactions*](https://doi.org/10.21314/JOR.2001.041)：执行成本、市场冲击与波动风险的权衡。
- [Bertsimas & Lo, *Optimal Control of Execution Costs*](https://web.mit.edu/Alo/www/Papers/bertlo98.html)：有限期内随市场状态变化的动态最优执行序列。
- [Lillo, Mike & Farmer, *A Theory for Long-memory in Supply and Demand*](https://oms-inet.files.svdcdn.com/production/files/TheoryForLongMemory.pdf?dm=1553075523)：母单拆分与订单方向、执行率长记忆。
- [Zotikov & Antonov, *CME Iceberg Order Detection and Prediction*](https://arxiv.org/abs/1909.09495)：原生和合成冰山单在完整深度消息中的检测方法。
- [Esser & Mönch, *The Navigation of an Iceberg*](https://doi.org/10.1016/j.frl.2006.12.003)：可见 peak 完全成交后的补量结构。
