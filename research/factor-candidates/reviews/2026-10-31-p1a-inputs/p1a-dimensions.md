# P1 第一批维度登记

生成日期：2026-10-31。生成依据 commit：`cf028c18e2171d4e60440b379d6b393cb1ca3b48`（生成时核对的 origin/main 快照）。本材料只转写该提交中的登记和第 2–4 轮核对结论。

## 数据说明

### 现有因子说明

直接复用以下两个文件，不重新生成；它们原有的生成 commit、逐列说明和出处保持不变：

- [research/factor-candidates/reviews/2026-10-30-round2-inputs/existing-factors.md](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-30-round2-inputs/existing-factors.md)，104659 字节；深市 344 列和沪市 340 列的分组与含义。
- [research/factor-candidates/reviews/2026-10-30-round2-inputs/existing-factors-FAM-REF-SSE-OLD-001.md](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-30-round2-inputs/existing-factors-FAM-REF-SSE-OLD-001.md)，191201 字节；沪市旧因子附录。

本批已有族和已登记变体见同目录 existing-families.md。

### 数据种类与已核范围

1. **公司库清单。** 沪深股票和 ETF 的逐笔委托、成交、撤单、官方快照与竞价快照，清单覆盖自 2020-01-02；股票日线最早至 2000 年，含昨收、开高低收、涨跌停价、成交量、成交额、成交笔数。另有股本、ST 状态、复权因子、分红送转、交易日历、行业和 ETF 成分。公司库没有指数点位、期货分钟线、期权、商品期货、港美股、宏观或利率数据。`per_inventory_1027` 来自历史探测清单，不等于本次实测或全历史签收。出处：[数据清单·公司库及米筐](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/data-inventory-20261027.md)。

2. **竞价成交的取法。** 从 trade 取开盘竞价实际成交，成交股数按 qty 单边求和，不把买卖两腿各算一次。第 2 轮深市 000001/2026-06-30 在 09:25:00–09:25:01 取得 235 笔、241600 股、成交价 10.22，与日线 open 一致；沪市同轮窄窗无记录。第 3 轮将沪市 600000/2026-06-30 窗口扩大至 09:15–09:30，取得 118 笔、214700 股，时间均为 09:25:01.280，价格 8.69，与日线一致。第 4 轮 30 个股票日的最终竞价成交价均与日线 open 一致。所查样本 side=N；网关未投影独立 trade_type，不将 N 当成跨市场通用识别码。出处：[第 2 轮·开盘价与竞价匹配量](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-30-round2-data-checks.md)；[第 3 轮第 4 节](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-31-round3-feasibility.md)；[第 4 轮第 1 节](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-31-round4-checks.md)。

3. **竞价快照与未匹配量。** `external_gateway(history=False)` 可直接读取 `l2.snapshot` 的竞价时段投影，无须修改研究网关。第 3 轮样本支持撮合前“虚拟价=买卖一价、虚拟匹配量=单边一档数量、未匹配量候选=买二量−卖二量”的映射，但方向和最终清算业务语义仍待核。第 4 轮使用 [09:15,09:25) 快照与 [09:25,09:30) 成交，30 个股票日、3673 帧均一档同价同量，二档没有双侧同时为正，19 帧双侧为零；撮合前末帧虚拟价仅 13/30 与最终成交价一致。相关快照数据项仍为 `to_check`，不能以末帧虚拟量替代最终成交量。出处：[第 2 轮·官方快照](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-30-round2-data-checks.md)；[第 3 轮第 5 节](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-31-round3-feasibility.md)；[第 4 轮第 1 节](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-31-round4-checks.md)。

4. **竞价回放的输入与数量。** 通用完整事件快照回放从 09:15 起消费委托、成交和撤单；撮合后全簿残量字段是 total_bid_sz、total_ask_sz，虚拟清算价口径是 indic_matched_vol、indic_imbalance，二者不是同一个量。若竞价成交晚于整点发布，最终撮合后残量应在最后一笔竞价成交之后取。普通 09:30–09:35 生产输入不能代替完整竞价事件；第 2 轮只审代码，未签收真实未匹配量。出处：[第 2 轮·竞价未匹配量：代码审查](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-30-round2-data-checks.md)。

5. **米筐分钟标签与 09:35 截止。** 既有代码用结束标签，minute_start=timestamp−1min。第 2 轮股票样本 09:31–09:36 六根线与逐笔对照，结束对齐 OHLC 为 18/24 字段一致，开始对齐为 2/20；两种对齐的成交量均未逐分钟全等。结束标签更符合样本和既有代码，但精确端点、量额及首次到达仍待核。若结束标签成立，且线已完成并实际收到，09:35 决策理论最晚使用 09:35 标签（约对应 09:34–09:35）；09:36 包含决策后的成交，不能作特征。09:35 整点能否收到 09:35 线未实测；指数、期货未另作本次逐笔对照。既有 09:36 入场评价线属于成交/收益评价价格。出处：[第 2 轮·分钟标签与 09:35 截止](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-30-round2-data-checks.md)。

6. **公告入库时间。** get_announcement 的 info_date 是日精度发布日期，create_tm 是入库时点，rice_create_tm 的首次公开语义未获确认；该接口没有已确认的分钟级首次公开字段。第 4 轮固定深沪各 150 只、偏低代码的样本，2026-04-29、08-28、10-29 发布的公告在下一交易日 09:35 前入库比例分别为 99.11%、100.00%、98.99%，不能推广为全部日期和股票。逐条可用条件仍为 create_tm < T 日 09:35；不能把日期标签或入库时间当成首次公开时间，分钟级公告年龄未就绪。出处：[第 3 轮第 6 节](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-31-round3-feasibility.md)；[第 4 轮第 2 节](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-31-round4-checks.md)。

7. **IOPV 的当前缺口。** 第 3 轮直接投影 iopv 被拒绝；第 4 轮核对 l2.snapshot 的 82 列与历史原表的 60 列，没有已确认的 IOPV/NAV 映射。历史快照 510300/2026-06-25 [09:30,09:35) 返回 0 行。当前可访问快照显式列及该 ETF 单日路径没有可提供的已确认 IOPV，FAM-ETF-ARB-002 的该数据项记 unavailable；这不证明全公司、全部供应商、米筐其他接口或嵌套载荷都没有 IOPV。10-27 清单曾登记 ETF 日线和米筐 ETF 分钟线含 IOPV，不能据此覆盖第 4 轮对当前快照路径的限定结论。出处：[10-27 数据清单](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/data-inventory-20261027.md)；[第 3 轮第 2 节](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-31-round3-feasibility.md)；[第 4 轮第 3 节](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-31-round4-checks.md)。

8. **指数权重与申万行业。** RQData index_weights 客户端说明月度更新，日期查询返回无 source_date、effective_date、publication_time 的 Series；第 3 轮七个指数的单日权重可取，但最早覆盖、真实生效/公布时刻、09:35 可见性及无未来回填仍待核。index_weights_ex 是另一种日度自算口径，未替代前者。行业清单包含米筐 83 个行业及 Doris factors.industry_mapping 的申万一、二级；10-29 已下载按当时口径的申万一级。族登记中 T−1 申万成员的使用见第 3 轮第 1 节，不能将现有一级下载表扩为全历史二级签收。出处：[第 3 轮第 1、3 节](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-31-round3-feasibility.md)；[数据清单·公司库与已有米筐数据](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/data-inventory-20261027.md)。

9. **米筐全期取数范围。** 已定计划为 2024-01-02 至开始取数时已完整的最近交易日，实际截止日写 manifest；深沪 A 股、不含 B 股、按当日上市退市状态取池，包括之后退市的股票。不复权 1 分钟 OHLC、成交量和成交额。六个指数为 000016 上证 50、000300 沪深 300、000905 中证 500、000852 中证 1000、399006 创业板指、000688 科创 50；期指为 IF/IH/IC/IM 每日主力（rule=0、rank=1）及最后交易日、乘数。已有深市 176 天数据不重取，缺失股票补取。非主力合约分钟线、ETF、转债等不在该计划范围内。本材料仅转写计划范围，不确认正在进行的下载、封存或传输已经完成。出处：[米筐全期取数 PLAN 第 0 节 D1–D4及不在范围内](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/PLAN/2026-10-30-rqdata-minute-full-history.md)；[数据清单·已有米筐数据](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/data-inventory-20261027.md)。

10. **股本与参考数据的限定。** Doris 日线、股本、复权、ST、涨跌停价按清单登记；日线最早到 2000 年不代表其他参考表也到同日起点。RQData free_circulation、上市属性、停牌标志、单实际期货合约 close/open_interest 和合约到期属性只完成第 1 轮单日单证券核对，详见下列维度原登记；账户真实可售库存 unavailable，风险暴露的历史版本与发布时点未认证。出处：[数据清单](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/data-inventory-20261027.md)；[第 1 轮数据凭证](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/reviews/2026-10-30-round1-data-checks.json)；[本批维度的数据各项及状态](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)。

### 登记口径

以下作用机制、数据状态与待解决问题逐项转写自上述 commit 的 dimensions.yaml，保留历史登记原文；它们的历史备注与第 2–4 轮进展同时展示，后者见本节出处。routes 是“报告的说法”的并集，只作参考；实际回答的问题以族层 a_question 为准。第 2 轮 PLAN 和第 1 轮审核已说明这一口径，本材料不更改登记或 README 规则。

## DIM-AUCTION-CARRY · 竞价需求向连续交易的承接

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：和 DIM-AUCTION-DEMAND 用同一份数据，跟在它后面做。报告建议 a：P0，b：未提及，c：P0。

### 各报告的作用机制

a（DIM-AUCTION-CARRY）：【推测】观察竞价方向进入09:30—09:35后是继续成交、继续排队还是反向消失，可区分跨阶段执行与竞价结束即完成的订单；更直接涉及09:35之后是否还有持续压力。

c（DIM-AUC-EQUIL；组合项，本维度承接“竞价需求向连续交易的承接”，其余部分见对照表）：09:20至09:25是A股开盘集合竞价的不可撤单阶段，所有在此期间进入系统的委托单均需承担真实的资金或筹码锁定成本1。09:25撮合瞬间形成的开盘价、集合竞价成交量、以及撮合后留在买一或卖一档位上的未匹配量（Unmatched Volume），外加09:25至09:30这5分钟静默期内交易所接收但暂不撮合的新增订单（在09:30首帧快照与逐笔中瞬间释放），构成了09:30连续竞价开启时的初始条件9。在10分钟至收盘的周期上，由于许多机构VWAP算法会将全天母单的一定比例分配至开盘集合竞价执行，若09:25集合竞价成交量显著放大且存在大额买方未匹配残余量，意味着买方需求在集合竞价阶段未能完全满足，被动未成交的买单会自动结转进入09:30连续竞价订单簿，而主动算法母单则会在09:30–09:35及后续时段加速拆单追买；同时，09:20–09:25期间虚拟撮合价格的斜率与稳定性直接反映了多空双方在无撤单退路下的真实保留价格底线1。

### routes（报告的说法）

Q1、Q2、Q3

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: to_check
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: Doris l2.`order` 跨 09:25/09:30 的委托字段
  status: verified
  item_id: auction-carry
  evidence: reviews/2026-10-30-round1-data-checks.json#auction-carry
  note: 仅验证该单日单证券样本；不证明完整历史、全市场或盘前发布时点。
- source: 竞价末态数量及方向
  status: to_check
  item_id: auction-unmatched
  evidence: reviews/2026-10-30-round2-data-checks.json#outcomes
  note: 现有快照投影可用；深市09:25成交价与日线一致，沪市所查窄窗无成交；虚拟价、最终价、匹配量与未匹配量方向须分别核对，见本轮数据核对报告。
reported_requirements:
- report: a
  section: DIM-AUCTION-CARRY
  claim: '**可得性：已有：公司，沪深事件口径需对齐。** 竞价末态、09:30初始簿、前五分钟成交/委托方向；公司有。只有订单编号可正确延续时才做订单级关联，否则只做股票级方向承接。'
- report: c
  section: DIM-AUC-EQUIL
  claim: 需要09:20–09:25集合竞价快照序列（含虚拟参考价、匹配量、未匹配量及方向）以及逐笔委托数据。我们有，公司本地库已完整具备2020年起的开盘集合竞价快照与L2逐笔数据。
```

### 待解决的问题

- a（DIM-AUCTION-CARRY）：09:25—09:30接收/暂存规则和行情口径须按交易所、日期区分；不能假定订单号跨日或跨市场连续。
- c（DIM-AUC-EQUIL）：09:25至09:30静默期内场外发出的订单在交易所主机缓存并在09:30:00集中涌入，需要从09:30:00首秒的逐笔委托时间戳与序列号中精确剥离静默期积压单与09:30后实时触发的算法单。
- 已取到委托字段不等于认证沪深跨阶段订单编号延续语义；需对照交易所数据字典和已有事件规范化合同，不能靠单日样本直接认定同一订单。
- 现有参照族重叠：开盘五分钟订单、成交、撤单、深度或其历史/截面聚合存在输入或统计口径重叠；对照两市 FAM-REF-*-OLD-001、CANCEL-BUY/SELL-001、DEPTH-001 的 columns。这里只登记关系，未计算相关性、未认证增量，不能以改名视为新信息。
- 外部出处中有 failed/no；报告原件只证明建议来自哪里，不认证实证结论。未查实或对不上的出处不能作为该维度的唯一依据，见出处核查表。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## DIM-MARKET-BREADTH · 市场宽度、涨跌停扩散与板块分化

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：和 DIM-MARKET-OPEN 用同一份数据，跟在它后面做。报告建议 a：P0，b：P0，c：P0。

### 各报告的作用机制

a（DIM-MARKET-BREADTH）：【推测】09:35时上涨/下跌分布、触板/封板与行业参与广度，显示共同需求是少数权重集中还是广泛扩散；全市场单边时对手盘资源和套保能力可能同时受限。

b（DIM-MARKET-OPEN；组合项，本维度承接“市场宽度、涨跌停扩散与板块分化”，其余部分见对照表）：全市场同向低开/高开会改变单股算法单的信息含量。若股票算法买单只是跟随指数 beta 修复，则 Q3 较弱；若在全市场大跌中逆势持续买入，信息含量可能不同。你们已有“市场低开日信号更准”的观测，因此这一类应该从单一大盘涨跌扩展为市场、宽基、行业、风格的多层 opening regime。

b（DIM-STYLE-BREADTH；组合项，本维度承接“市场宽度、涨跌停扩散与板块分化”，其余部分见对照表）：同样的单股母单，在“多数股票上涨、少数大盘股拖累指数”和“全市场普跌”中含义不同。宽度、涨停/跌停家数、上涨股票比例、大小盘/成长价值相对表现可以标记 risk-on/risk-off 和资金扩散程度，主要作为 Q4 条件变量。

c（DIM-MKT-CROWD；组合项，本维度承接“市场宽度、涨跌停扩散与板块分化”，其余部分见对照表）：现有核心信号本质上是识别09:30–09:35的算法拆单痕迹，而在当今A股市场（日成交额中程序化与量化交易占比已相当可观），算法拆单本身面临着严峻的同质化拥挤与反身性风险。该维度通过全市场截面聚合，在09:35至收盘周期上发挥核心的Q4风控与状态过滤作用：其一是全市场算法单同向拥挤度（Algorithmic Crowding），在09:35打分时刻，计算全市场5000余只股票在09:30–09:35的算法单占比截面均值、净买入算法单股票占比以及小市值股票（如中证1000/国证2000成分股）上的算法单集中度；当某一时段全市场量化私募在早盘前5分钟同时向同一批股票发出同向算法子单时，会导致09:35截面算法单强度异常偏高，这种因量化模型同质化共振造成的拥挤买入，不仅迅速透支了09:30–09:35的价格空间，且在09:35之后缺乏后续承接资金，甚至在市场稍有风吹草动时引发日内量化多杀多踩踏。其二是早盘市场宽度（Market Breadth）与大小盘剪刀差，09:30–09:35全市场上涨家数占比、早盘前5分钟触及涨停与跌停家数比、以及沪深300指数与中证1000指数在09:30–09:35的收益率剪刀差，直接刻画了当日资金是在“拉大盘权重护盘、中小盘失血”（二八分化）还是“全市场普涨活跃”。其三是信号自身近期滚动有效性（Factor Momentum / Regime Health），记录过去3–5个交易日09:35算法单信号在日内的实际表现，当市场处于量化调仓换血或流动性枯竭状态时，及时降低高拥挤度信号的权重。

### routes（报告的说法）

Q2、Q3、Q4、B

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: per_inventory_1027
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: Doris l1 股票日线、股本、ST、复权、分红、交易日历
  status: per_inventory_1027
  history: 10-27 清单：日线最早至 2000 年；其他表最早日期未给出。
- source: Doris l2.`order` / trade / cancel、l2.snapshot、book_3s（按实际所需表取用）
  status: per_inventory_1027
  history: 10-27 清单：股票/ETF L2 和官方快照自 2020-01-02；本轮未重查全历史。
reported_requirements:
- report: a
  section: DIM-MARKET-BREADTH
  claim: '**可得性：已有：公司全市场行情/真实限价。** 09:35前全市场价格、当日已知上下限、板块、停牌状态与股本；公司有。只统计截止时已经发生的触板。'
- report: b
  section: DIM-MARKET-OPEN
  claim: 指数 1 分钟、全市场股票 09:30–09:35 收益；有。
- report: b
  section: DIM-STYLE-BREADTH
  claim: 全市场 09:35 截面的价格、涨跌停价、申万行业、风险模型暴露；有。
- report: c
  section: DIM-MKT-CROWD
  claim: 需要将全市场个股在09:30–09:35的L2逐笔特征（含现有340/344列算法单特征）、个股早盘涨跌幅、日线涨跌停价、市值及宽基指数1分钟线在09:35时刻进行全截面统计聚合。我们有，公司本地库与米筐（RQData）完全覆盖，无需任何外部数据。
```

### 待解决的问题

- a（DIM-MARKET-BREADTH）：当天最终涨跌停家数禁用；无成交股票不能当平盘；区分数量广度与市值广度。
- b（DIM-MARKET-OPEN）：大盘指数点位公司库没有，但 RQData 有指数分钟；应避免供应商时间戳不同步。
- b（DIM-STYLE-BREADTH）：不能用当日 09:35 后才形成的涨跌停家数。
- c（DIM-MKT-CROWD）：全局状态特征（如市场宽度、全市场算法单拥挤度均值）在同一个交易日的横截面上对所有5000只股票取值完全相同，单棵决策树在单日截面排序中只有通过“全局状态特征×个股微观特征”的上下层联合分裂才能改变个股相对排序，因此需合理设置树模型的最大深度（Max Depth）与列采样率（Colsample），确保全局状态变量能与核心算法单特征充分交互。
- 外部出处中有 failed/no；报告原件只证明建议来自哪里，不认证实证结论。未查实或对不上的出处不能作为该维度的唯一依据，见出处核查表。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## DIM-LIQUIDITY-COMMON · 市场和行业流动性的共同变化

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：和 DIM-MARKET-OPEN 用同一份数据，跟在它后面做。报告建议 a：P0，b：未提及，c：未提及。

### 各报告的作用机制

a（DIM-LIQUIDITY-COMMON）：【推测】多个股票同时变宽价差、变薄或补单变慢，可能是共同资金约束或报价者撤退；单股余单在这种环境下可产生不同冲击，压力可能延续到午前/全日。

### routes（报告的说法）

Q2、Q4

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: per_inventory_1027
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: Doris l2.`order` / trade / cancel、l2.snapshot、book_3s（按实际所需表取用）
  status: per_inventory_1027
  history: 10-27 清单：股票/ETF L2 和官方快照自 2020-01-02；本轮未重查全历史。
reported_requirements:
- report: a
  section: DIM-LIQUIDITY-COMMON
  claim: '**可得性：已有：公司全市场盘口。** 截至09:35的市场/行业价差、深度、成交与撤补单；公司有，可共享横截面聚合。'
```

### 待解决的问题

- a（DIM-LIQUIDITY-COMMON）：本身缺失/行情延迟也会表现为深度下降；不能据此认定有特定机构强平。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## DIM-FUT-LEAD · 期现同步方向与领先滞后状态

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：和 DIM-FUT-BASIS 用同一份数据，跟在它后面做。报告建议 a：P0，b：P0，c：P0。

### 各报告的作用机制

a（DIM-FUT-LEAD）：【推测】期货先反映共同消息时，股票算法流可能是指数篮子追随；现货先动则可能由股票端需求驱动。09:35可用的是已经出现的方向和同步程度，不能假定秒级领先还留下10分钟可预测空间。

b（DIM-FUT-LEADLAG）：与静态 basis 不同，这里观察 09:30–09:35 内期货是否先动、现货是否已跟完。如果期货已出现方向性价格发现而股票指数尚未完全调整，单股算法单的后续收益可能混有系统性“补涨/补跌”。

c（DIM-FUT-BASIS；组合项，本维度承接“期现同步方向与领先滞后状态”，其余部分见对照表）：中金所四大股指期货——上证50（IH）、沪深300（IF）、中证500（IC）、中证1000（IM）与对应现货指数在09:30–09:35的开盘状态及期现基差（基差=期货价格-现货指数价格）动态，是决定日内全市场机构算法单成败的宏观总阀门7。首先，在期现领先滞后与宏观情绪定价层面，由于股指期货实行T+0交易、双向开仓且杠杆率高，当市场面临隔夜或早盘突发系统性信息时，知情宏观资金与对冲基金首先在股指期货上建仓，导致股指期货在日内显著领先于现货个股8；若09:30–09:35期间IF/IC/IM相对于各自现货指数迅速拉升（升水走阔或贴水快速收敛），预示着09:35之后大盘现货将迎来买盘推升；反之，若现货在09:35看似平稳，但期指基差在09:30–09:35急剧恶化（深度贴水扩大），则预示着系统性抛压即将传导至现货7。其次，在期现套利与量化中性策略调仓层面，当09:30–09:35股指期货升贴水突破无套利区间上沿（正向套利：买现货一篮子股票或ETF、空期指）或触发量化市场中性策略（DMA/对冲产品）调仓阈值时，套利盘与中性策略会在09:35至收盘通过算法拆单在全市场（尤其是IC/IM成分股及高权重股）执行一篮子买卖7。再者，在开盘大盘涨跌状态对信号纯度的非对称过滤层面，当宽基指数低开但09:30–09:35期指基差保持坚挺（未出现恐慌性贴水走阔）时，个股层面的逆势买方算法单具有极高的胜率。

### routes（报告的说法）

Q1、Q3、Q4、B

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: per_inventory_1027
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: RQData 股票、指数、股指期货 1 分钟线
  status: per_inventory_1027
  history: 10-27 样本确认：股票/股指期货在 2020 年有分钟线；指数逐品种起点未核。全期取数任务不在本轮核验范围。
reported_requirements:
- report: a
  section: DIM-FUT-LEAD
  claim: '**可得性：已有：RQ分钟；秒级/亚分钟领先无法直接测。** 同步指数、实际期货合约、ETF及股票分钟；RQ有。需要历史估计关系与当前五分钟状态分开。'
- report: b
  section: DIM-FUT-LEADLAG
  claim: 1 分钟期指和指数；有。
- report: c
  section: DIM-FUT-BASIS
  claim: 需要沪深300、中证500、中证1000、上证50现货指数的1分钟线，以及中金所IH、IF、IC、IM当月、下月及主力合约的1分钟线与日线数据。我们有，公司本地库有股指期货主力合约日线，米筐（RQData）完整提供指数与股指期货的1分钟线数据。
```

### 待解决的问题

- a（DIM-FUT-LEAD）：五个一分钟观测不足以稳健估计当日领先模型；报价频率差异可制造表观领先。
- b（DIM-FUT-LEADLAG）：1 分钟频率可能低估几秒级关系；但就你的持有期而言仍足够作为 regime。
- c（DIM-FUT-BASIS）：股指期货主力合约在每月第三个周五交割前会发生移仓换月，且因A股分红集中在5–8月导致自然分红贴水，计算期现基差时需使用连续主力合约或按持仓量加权合成，并对09:30–09:35的日内基差变化量（差分）赋予比绝对基差水平更高的权重，以规避跨月与分红季的静态偏差。
- 外部出处中有 failed/no；报告原件只证明建议来自哪里，不认证实证结论。未查实或对不上的出处不能作为该维度的唯一依据，见出处核查表。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## DIM-FUT-TERM · 期货期限结构、到期与移仓状态

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：和 DIM-FUT-BASIS 用同一份数据，跟在它后面做。报告建议 a：P1，b：P0，c：未提及。

### 各报告的作用机制

a（DIM-FUT-TERM）：【推测】临近到期和移仓，套保者可能转移合约、调整股票腿或改变对冲比重，使基差和股票算法流含义不同。其作用在当日任务安排中，而不是期限结构自动预测个股方向。

b（DIM-FUT-BASIS；组合项，本维度承接“期货期限结构、到期与移仓状态”，其余部分见对照表）：期货相对现货的基差反映风险偏好、对冲需求和跨市场定价压力。若期货显著领先现货下跌，而单股算法买单逆势，则母单可能面对更强系统性逆风；若期货和算法方向一致，则后续全市场价格发现可能继续配合。

### routes（报告的说法）

Q1、Q3、Q4

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: verified
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: RQData 单实际合约 1m close/open_interest
  status: verified
  item_id: futures-open-interest
  evidence: reviews/2026-10-30-round1-data-checks.json#futures-open-interest
  note: 仅验证该单日单证券样本；不证明完整历史、全市场或盘前发布时点。
- source: RQData 单实际合约到期/上市属性
  status: verified
  item_id: futures-metadata
  evidence: reviews/2026-10-30-round1-data-checks.json#futures-metadata
  note: 仅验证该单日单证券样本；不证明完整历史、全市场或盘前发布时点。
reported_requirements:
- report: a
  section: DIM-FUT-TERM
  claim: '**可得性：部分：RQ合约分钟有，历史合约/OI口径待核。** 同品种多到期合约分钟、到期日、成交与可得持仓量、事前合约选择规则；部分有，持仓频率和权限需核。'
- report: b
  section: DIM-FUT-BASIS
  claim: 沪深 300、中证 500、中证 1000 等期指 1 分钟和对应指数 1 分钟；RQData 有。公司库只有期货日线，不够本任务。
```

### 待解决的问题

- a（DIM-FUT-TERM）：双向移仓会增加成交但不一定新增方向风险；交割结算信息不能提前使用。
- b（DIM-FUT-BASIS）：09:35 只能使用当时可见主力合约价格；换月、分红预期和资金成本会影响基差。
- 外部出处中有 failed/no；报告原件只证明建议来自哪里，不认证实证结论。未查实或对不上的出处不能作为该维度的唯一依据，见出处核查表。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## DIM-LEADER-OPEN · 事前定义龙头的开盘与信息传播

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：和 DIM-INDUSTRY-FLOW 用同一份数据，跟在它后面做。报告建议 a：P1，b：P0，c：P0。

### 各报告的作用机制

a（DIM-LEADER-OPEN）：【推测】流动性更好或信息覆盖更强的行业代表先完成价格发现，其他成员可能随后调整；其开盘表现可检验算法方向是否与行业信息一致。单独做行业先后传播则是B。

b（DIM-INDUSTRY-LEAD；组合项，本维度承接“事前定义龙头的开盘与信息传播”，其余部分见对照表）：行业共同信息往往先进入流动性最好、最受关注的龙头，再扩散到同行；09:35 时可以观察龙头/行业篮子是否已经出现一致开盘趋势，而目标股票是否滞后。高频 lead-lag 研究在其他市场发现个股间的领先关系在日内频率更明显，日频反而弱化。[48]

c（DIM-SECT-LEAD；组合项，本维度承接“事前定义龙头的开盘与信息传播”，其余部分见对照表）：在A股日内交易中，机构调仓与主题投资高度呈现行业与板块集群化特征3。09:30–09:35期间，同行业（申万一级、二级行业）内部其他股票的量价表现及算法单分布，通过三条微观渠道影响目标个股在09:35至收盘的价格走势：其一是行业一篮子调仓共振（Q1/Q3），当公募行业主题基金、保险机构或行业ETF在早盘对某一行业进行整体增配或减配时，该行业内多只成分股会在09:30–09:35同时出现同向算法拆单；若目标个股出现买方算法单，且其所属申万二级行业内的截面算法单净买入均值同步显著为正，则验证了这是一笔行业级中观配置资金，而非单票偶发噪音，其在11:29及15:00的趋势确定性成倍提升。其二是板块龙头股（Leader-Laggard）日内溢出效应（B路线），每个行业或板块内部存在高关注度的领涨龙头（如板块内流通市值最大股、或09:30–09:35率先大涨乃至冲击涨停的领头羊），当板块龙头在09:35前强势爆发甚至封板（因涨停买不进），踏空资金会在09:35之后迅速涌入同行业尚未大涨的二线跟风股（Laggards）进行补涨套利。其三是隔夜收益协同群组联动，历史隔夜收益高度协同的股票群组在日内受同类信息驱动，早盘前5分钟存在显著的领先滞后价格发现3。

### routes（报告的说法）

Q1、Q2、Q3、Q4、B

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: per_inventory_1027
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: Doris l2.`order` / trade / cancel、l2.snapshot、book_3s（按实际所需表取用）
  status: per_inventory_1027
  history: 10-27 清单：股票/ETF L2 和官方快照自 2020-01-02；本轮未重查全历史。
- source: Doris l1 股票日线、股本、ST、复权、分红、交易日历
  status: per_inventory_1027
  history: 10-27 清单：日线最早至 2000 年；其他表最早日期未给出。
- source: Doris/RQData 行业映射
  status: per_inventory_1027
  history: 10-27 清单确认种类可得；本轮未核全历史、全市场及 09:35 实际到达时间。
reported_requirements:
- report: a
  section: DIM-LEADER-OPEN
  claim: '**可得性：已有：量价/行业；龙头新闻未确认。** T−1以前确定的行业龙头/权重及09:35前价量、行业映射；数据有，新闻补充需另取。'
- report: b
  section: DIM-INDUSTRY-LEAD
  claim: 申万一级、二级行业；所有股票 L2；有。
- report: c
  section: DIM-SECT-LEAD
  claim: 需要申万一级、二级行业分类映射表，以及全市场个股在09:15–09:35的集合竞价、L2逐笔与分钟线数据（用于实时聚合计算行业内其他成分股的加权收益率、行业内龙头股涨幅、以及行业内现有算法单因子的截面均值与一致性）。我们部分有，公司本地库与米筐（RQData）均具备申万一、二级行业及全市场个股行情，核心数据完整覆盖，仅缺乏高频动态更新的游资题材或概念板块标签。
```

### 待解决的问题

- a（DIM-LEADER-OPEN）：不能把当天最终领涨股定义为龙头；事前龙头、开盘最活跃股与大市值股并不相同。
- b（DIM-INDUSTRY-LEAD）：需要防止把市场 beta 当作行业 lead-lag。
- c（DIM-SECT-LEAD）：申万一、二级行业分类相对静态且颗粒度较粗，对于跨行业的产业链联动（如人工智能算力、低空经济等概念板块），仅靠申万分类难以完全覆盖，后续可利用过去20日个股隔夜或日内分钟收益率相关性矩阵聚类生成数据驱动的动态联动簇3。
- 外部出处中有 failed/no；报告原件只证明建议来自哪里，不认证实证结论。未查实或对不上的出处不能作为该维度的唯一依据，见出处核查表。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## DIM-TPLUSONE-INVENTORY · T+1下的可卖库存与隔日释放压力

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：和 DIM-PREV-ACTIVITY 用同一份数据，跟在它后面做。报告建议 a：P1，b：未提及，c：P0。

### 各报告的作用机制

a（DIM-TPLUSONE-INVENTORY）：【推测】昨日买入者今天才可卖出，今天新买入者不能当日反向平掉这批股份；算法买卖两侧面对不对称供给。昨日成交与路径可提供今日日内卖压的弱代理。

c（DIM-OVN-GAP；组合项，本维度承接“T+1下的可卖库存与隔日释放压力”，其余部分见对照表）：A股休市时间长达18.5小时（前日15:00至次日09:30），期间累积的宏观政策、行业新闻与公司公告统一在09:25体现为个股开盘跳空（Overnight Return）3。在09:35至收盘的周期上，隔夜跳空通过信息消化充分度与T+1获利盘兑现两条渠道调节算法单信号：若个股因实质性利好出现适度高开（跳空未一步到位触及涨停），且09:30–09:35伴随强劲的买方算法拆单，说明机构正在顺应隔夜信息进行日内建仓，价格将在09:35后沿跳空方向产生日内漂移；而在A股T+1制度下，前一日及更早期买入的持仓者在当日09:30起获得卖出权，若个股在无基本面支撑下大幅高开，极易诱发隔夜多头在早盘获利了结，导致日内反转；反之，当个股或大盘在早盘出现低开（负向隔夜跳空）时，浮亏持仓者受处置效应（Disposition Effect）影响惜售锁仓，上方抛压反而减轻，此时若09:30–09:35出现逆势买入的机构算法单，其推升价格的阻力更小、信噪比更高12。

### routes（报告的说法）

Q1、Q2、Q3、Q4、B

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: per_inventory_1027
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: Doris l1 股票日线、股本、ST、复权、分红、交易日历
  status: per_inventory_1027
  history: 10-27 清单：日线最早至 2000 年；其他表最早日期未给出。
- source: Doris l2.`order` / trade / cancel、l2.snapshot、book_3s（按实际所需表取用）
  status: per_inventory_1027
  history: 10-27 清单：股票/ETF L2 和官方快照自 2020-01-02；本轮未重查全历史。
- source: 真实账户持仓、买入日及可售库存
  status: unavailable
  note: 10-27 清单没有账户数据，公开量价仅为代理。
reported_requirements:
- report: a
  section: DIM-TPLUSONE-INVENTORY
  claim: '**可得性：部分：交易代理有，账户可售库存无。** 昨日量价、开盘卖流、融资融券滞后数据；均有。真实持仓、买入日和账户库存没有。'
- report: c
  section: DIM-OVN-GAP
  claim: 需要个股前一日收盘价（考虑除权除息复权因子）、当日09:25开盘价、09:30–09:35最高/最低/成交价，以及同期宽基指数与申万行业指数的隔夜收益率。我们有，公司本地库提供个股日线、复权因子与竞价快照，米筐（RQData）提供指数1分钟线，数据完全具备。
```

### 待解决的问题

- a（DIM-TPLUSONE-INVENTORY）：公开成交无法恢复09:35各账户可卖库存、底仓和出售意愿；新买入部分与原有可卖底仓须分开。
- c（DIM-OVN-GAP）：极端高开（如接近涨停板）或极端低开（接近跌停板）时，跳空幅度受涨跌停限制截断，需结合集合竞价未匹配量还原隐含的真实隔夜跳空意愿。
- 外部出处中有 failed/no；报告原件只证明建议来自哪里，不认证实证结论。未查实或对不上的出处不能作为该维度的唯一依据，见出处核查表。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## DIM-HIST-TRDSIZE · 历史收盘集合竞价异动

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：和 DIM-PREV-ACTIVITY 用同一份数据，跟在它后面做。报告建议 a：未提及，b：未提及，c：P0。

### 各报告的作用机制

c（DIM-HIST-TRDSIZE；组合项，本维度承接“历史收盘集合竞价异动”，其余部分见对照表）：其二，A股大量被动指数基金与量化指增策略会在14:57–15:00收盘集合竞价阶段集中交易以减小跟踪误差，若前一日收盘集合竞价出现异常大额买单或卖单冲击，次日09:30–09:35往往会出现价格过度反应的日内修正，或者跨日调仓母单在次日早盘的接力执行1。

### routes（报告的说法）

Q1、Q2、Q3

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: to_check
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: Doris l2.trade 前一日 14:57–15:00 竞价成交字段
  status: verified
  item_id: closing-auction
  evidence: reviews/2026-10-30-round1-data-checks.json#closing-auction
  note: 仅验证该单日单证券样本；不证明完整历史、全市场或盘前发布时点。
- source: 收盘竞价官方快照字段
  status: to_check
  note: QueryPlan 不支持 snapshot，复用本次快照入口能力核对；不绕过网关。
  item_id: closing-snapshot
reported_requirements:
- report: c
  section: DIM-HIST-TRDSIZE
  claim: 需要股票日线数据中的成交额、成交量、成交笔数，以及前一日14:57–15:00收盘集合竞价的L2逐笔与快照数据。我们有，公司本地库已完整包含上述全部数据。
```

### 待解决的问题

- c（DIM-HIST-TRDSIZE）：由于全面推进量化交易与拆单算法普及，全市场整体的单笔成交额中位数近年来呈趋势性下降，因此笔均成交额指标必须在截面（同行业或同市值分位）及个股自身时间序列滚动窗口内进行双重标准化。
- 现有参照族重叠：开盘五分钟订单、成交、撤单、深度或其历史/截面聚合存在输入或统计口径重叠；对照两市 FAM-REF-*-OLD-001、CANCEL-BUY/SELL-001、DEPTH-001 的 columns。这里只登记关系，未计算相关性、未认证增量，不能以改名视为新信息。
- 外部出处中有 failed/no；报告原件只证明建议来自哪里，不认证实证结论。未查实或对不上的出处不能作为该维度的唯一依据，见出处核查表。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## DIM-FLOAT-CAPACITY · 流通规模、可交易供给与价格离散度

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：主要起控制作用，都是日线数据，计算 P0 的日线维度时可以一起算。报告建议 a：P0，b：P0，c：未提及。

### 各报告的作用机制

a（DIM-FLOAT-CAPACITY）：【推测】相同金额的持续买卖，在自由流通供给较小、价格跳动较粗、盘口更薄的股票上面对不同供给弹性；可调节算法流在整个日内的价格推动。

b（DIM-LIQUIDITY-CAPACITY；组合项，本维度承接“流通规模、可交易供给与价格离散度”，其余部分见对照表）：同样金额的母单对不同流通市值、平均成交额、成交笔数和盘口深度的股票影响完全不同。早期机构交易研究发现相对交易规模与市值会影响机构交易的价格冲击。[25]

### routes（报告的说法）

Q2

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: per_inventory_1027
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: Doris l1 股票日线、股本、ST、复权、分红、交易日历
  status: per_inventory_1027
  history: 10-27 清单：日线最早至 2000 年；其他表最早日期未给出。
- source: RQData get_shares.free_circulation
  status: verified
  item_id: free-float
  evidence: reviews/2026-10-30-round1-data-checks.json#free-float
  note: 仅验证该单日单证券样本；不证明完整历史、全市场或盘前发布时点。
- source: 账户真实可售库存
  status: unavailable
  note: 基础自由流通股本不是账户可售股数。
reported_requirements:
- report: a
  section: DIM-FLOAT-CAPACITY
  claim: '**可得性：已有：公司股本/行情；真实自由流通口径待核。** 当时已知流通股本、流通市值、价格、最小报价单位、盘口；公司已有基础字段，长期锁定/实际可售库存并不完全可见。'
- report: b
  section: DIM-LIQUIDITY-CAPACITY
  claim: 流通股本、成交额、成交量、深度、价格；有。
```

### 待解决的问题

- a（DIM-FLOAT-CAPACITY）：总股本、流通股本、自由流通股本要分开；股本变更须按生效/可知时点处理。
- b（DIM-LIQUIDITY-CAPACITY）：流通市值本身只是慢变量，应尽量转成“当前可交易容量状态”。
- 现有参照族重叠：开盘五分钟订单、成交、撤单、深度或其历史/截面聚合存在输入或统计口径重叠；对照两市 FAM-REF-*-OLD-001、CANCEL-BUY/SELL-001、DEPTH-001 的 columns。这里只登记关系，未计算相关性、未认证增量，不能以改名视为新信息。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## DIM-STYLE-STATE · 市值、价值、成长、动量等风格状态

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：主要起控制作用，都是日线数据，计算 P0 的日线维度时可以一起算。报告建议 a：P0，b：P0，c：P0。

### 各报告的作用机制

a（DIM-STYLE-STATE）：【推测】风格篮子在开盘集体调整，可能是组合再平衡或共同风险控制，带来持续母单。个股算法方向与其风格共同方向的关系，可调节10分钟至收盘的解释。

b（DIM-STYLE-BREADTH；组合项，本维度承接“市值、价值、成长、动量等风格状态”，其余部分见对照表）：同样的单股母单，在“多数股票上涨、少数大盘股拖累指数”和“全市场普跌”中含义不同。宽度、涨停/跌停家数、上涨股票比例、大小盘/成长价值相对表现可以标记 risk-on/risk-off 和资金扩散程度，主要作为 Q4 条件变量。

c（DIM-MKT-CROWD；组合项，本维度承接“市值、价值、成长、动量等风格状态”，其余部分见对照表）：现有核心信号本质上是识别09:30–09:35的算法拆单痕迹，而在当今A股市场（日成交额中程序化与量化交易占比已相当可观），算法拆单本身面临着严峻的同质化拥挤与反身性风险。该维度通过全市场截面聚合，在09:35至收盘周期上发挥核心的Q4风控与状态过滤作用：其一是全市场算法单同向拥挤度（Algorithmic Crowding），在09:35打分时刻，计算全市场5000余只股票在09:30–09:35的算法单占比截面均值、净买入算法单股票占比以及小市值股票（如中证1000/国证2000成分股）上的算法单集中度；当某一时段全市场量化私募在早盘前5分钟同时向同一批股票发出同向算法子单时，会导致09:35截面算法单强度异常偏高，这种因量化模型同质化共振造成的拥挤买入，不仅迅速透支了09:30–09:35的价格空间，且在09:35之后缺乏后续承接资金，甚至在市场稍有风吹草动时引发日内量化多杀多踩踏。其二是早盘市场宽度（Market Breadth）与大小盘剪刀差，09:30–09:35全市场上涨家数占比、早盘前5分钟触及涨停与跌停家数比、以及沪深300指数与中证1000指数在09:30–09:35的收益率剪刀差，直接刻画了当日资金是在“拉大盘权重护盘、中小盘失血”（二八分化）还是“全市场普涨活跃”。其三是信号自身近期滚动有效性（Factor Momentum / Regime Health），记录过去3–5个交易日09:35算法单信号在日内的实际表现，当市场处于量化调仓换血或流动性枯竭状态时，及时降低高拥挤度信号的权重。

### routes（报告的说法）

Q1、Q2、Q3、Q4、B

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: per_inventory_1027
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: Doris l1 股票日线、股本、ST、复权、分红、交易日历
  status: per_inventory_1027
  history: 10-27 清单：日线最早至 2000 年；其他表最早日期未给出。
- source: RQData 股票、指数、股指期货 1 分钟线
  status: per_inventory_1027
  history: 10-27 样本确认：股票/股指期货在 2020 年有分钟线；指数逐品种起点未核。全期取数任务不在本轮核验范围。
- source: RQData get_factor_exposure.size
  status: verified
  item_id: risk-exposure
  evidence: reviews/2026-10-30-round1-data-checks.json#risk-exposure
  note: 确认单日暴露字段有值；是否按当时版本及何时发布仍未认证。
reported_requirements:
- report: a
  section: DIM-STYLE-STATE
  claim: '**可得性：已有：公司/RQ风险暴露；PIT口径待核。** 截至T−1可知的风险模型暴露、股本/价格/报表与开盘行情；有，不能使用含当天完整收益估计的暴露。'
- report: b
  section: DIM-STYLE-BREADTH
  claim: 全市场 09:35 截面的价格、涨跌停价、申万行业、风险模型暴露；有。
- report: c
  section: DIM-MKT-CROWD
  claim: 需要将全市场个股在09:30–09:35的L2逐笔特征（含现有340/344列算法单特征）、个股早盘涨跌幅、日线涨跌停价、市值及宽基指数1分钟线在09:35时刻进行全截面统计聚合。我们有，公司本地库与米筐（RQData）完全覆盖，无需任何外部数据。
```

### 待解决的问题

- a（DIM-STYLE-STATE）：风格定义及暴露版本；风格同向不等于真实量化持仓同向。
- b（DIM-STYLE-BREADTH）：不能用当日 09:35 后才形成的涨跌停家数。
- c（DIM-MKT-CROWD）：全局状态特征（如市场宽度、全市场算法单拥挤度均值）在同一个交易日的横截面上对所有5000只股票取值完全相同，单棵决策树在单日截面排序中只有通过“全局状态特征×个股微观特征”的上下层联合分裂才能改变个股相对排序，因此需合理设置树模型的最大深度（Max Depth）与列采样率（Colsample），确保全局状态变量能与核心算法单特征充分交互。
- 外部出处中有 failed/no；报告原件只证明建议来自哪里，不认证实证结论。未查实或对不上的出处不能作为该维度的唯一依据，见出处核查表。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## DIM-TRADING-REGIME · 板块、ST、上市年龄、停复牌与规则版本

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：主要起控制作用，都是日线数据，计算 P0 的日线维度时可以一起算。报告建议 a：P0，b：未提及，c：P0。

### 各报告的作用机制

a（DIM-TRADING-REGIME）：【推测】复牌和上市早期会集中释放此前积累的信息；ST与规则状态改变参与资格、可申报价和交易约束。相同算法痕迹在这些状态中代表不同供需与价格发现过程。

c（DIM-HIST-LIMIT；组合项，本维度承接“板块、ST、上市年龄、停复牌与规则版本”，其余部分见对照表）：A股特有的涨跌停板制度（主板10%、创业板与科创板20%、ST股5%）以及全面注册制下推行的“2%有效申报价格范围”（价格笼子）在日内周期上深刻扭曲了订单簿的流动性供给与算法单执行逻辑。首先，在日内上行空间截断与磁吸效应（Magnet Effect）方面，若09:35时个股价格已上涨7%（主板）或15%（双创），上方距离涨停板的空间已被物理压缩，限制了持有至15:00的最大潜在毛收益上限；而当价格逼近涨停阈值时，害怕踏空的买方与急于平仓的卖方会加速主动成交，产生强烈的涨停磁吸效应，促使价格在09:35–09:45（10分钟周期）内迅速封板，但一旦封板失败（炸板），由于T+1无法当日纠错，日内回撤也极其剧烈。其次，在前日涨跌停的跨日溢价与分歧方面，前一日封死涨停的股票在次日09:30–09:35往往伴随极高的换手与多空分歧，而前一日曾触及涨停但收盘炸板的股票在次日早盘面临巨大的套牢盘解套抛压（因T+1限制前日打板资金只能在次日卖出）。再者，在2%价格笼子约束方面，连续竞价阶段限价申报不得偏离基准价2%（或十个最小变动单位），迫使激进扫货资金无法直接一笔挂涨停价通吃全盘口，只能通过高频连续拆单向上推进，这会导致09:30–09:35在强势股上检测到的算法拆单痕迹混入大量受价格笼子约束而被迫拆单的游资打板资金。

### routes（报告的说法）

Q1、Q2、Q3、Q4、B

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: per_inventory_1027
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: Doris l1 股票日线、股本、ST、复权、分红、交易日历
  status: per_inventory_1027
  history: 10-27 清单：日线最早至 2000 年；其他表最早日期未给出。
- source: RQData instruments 上市日及证券属性
  status: verified
  item_id: stock-metadata
  evidence: reviews/2026-10-30-round1-data-checks.json#stock-metadata
  note: 单证券静态属性；不证明历史板块/规则状态完整。
- source: RQData is_suspended 单日停牌标志
  status: verified
  item_id: suspension
  evidence: reviews/2026-10-30-round1-data-checks.json#suspension
  note: 仅验证该单日单证券样本；不证明完整历史、全市场或盘前发布时点。
reported_requirements:
- report: a
  section: DIM-TRADING-REGIME
  claim: '**可得性：部分：ST/限价有；上市/停复牌等状态待核。** 公司明确有ST、股本、实际上下限；板块/上市日/停复牌与临停的历史字段、生效时间和精细交易规则需逐项确认。'
- report: c
  section: DIM-HIST-LIMIT
  claim: 需要股票日线中的涨跌停价、前几日最高/最低/收盘价、09:30–09:35分钟及L2快照价格、所属板块标识（主板、创业板、科创板、ST）。我们有，公司本地库完整包含股票日线（含涨跌停价）、ST标识与L2盘口。
```

### 待解决的问题

- a（DIM-TRADING-REGIME）：不能将状态缺失当普通股票；2020创业板改革、2026规则更新等按当日处理。
- c（DIM-HIST-LIMIT）：主板（10%）与科创板/创业板（20%）的涨跌停阈值不同，在构建距离涨跌停板相对空间特征时，需要做板块标准化或引入板块交互项供树模型学习非线性分裂点。
- 外部出处中有 failed/no；报告原件只证明建议来自哪里，不认证实证结论。未查实或对不上的出处不能作为该维度的唯一依据，见出处核查表。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## DIM-PRICE-LIMIT · 涨跌停距离、封板历史与供需截断

来源：[dimensions.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/dimensions.yaml)；priority：`P1`；status：`idea`。

优先级理由原文：用户 2026-10-30 确认：主要起控制作用，都是日线数据，计算 P0 的日线维度时可以一起算。报告建议 a：P0，b：P0，c：P0。

### 各报告的作用机制

a（DIM-PRICE-LIMIT）：【推测】接近涨跌停时，剩余需求可能排队而不能即时转成价格；前日未成交需求可延续至今天。封板、开板和对侧供给会改变算法信号到09:45、午前及收盘的含义。

b（DIM-LIMIT-STATE）：当价格接近涨跌停，可执行价格空间变窄、队列价值急剧变化，母单可能无法完成；因此同样的剩余母单在接近涨停时对价格的边际推动与离涨停较远时完全不同。A 股研究记录了涨跌停附近的交易强度、价差、价格发现延迟和上下限非对称。[15]

c（DIM-HIST-LIMIT；组合项，本维度承接“涨跌停距离、封板历史与供需截断”，其余部分见对照表）：A股特有的涨跌停板制度（主板10%、创业板与科创板20%、ST股5%）以及全面注册制下推行的“2%有效申报价格范围”（价格笼子）在日内周期上深刻扭曲了订单簿的流动性供给与算法单执行逻辑。首先，在日内上行空间截断与磁吸效应（Magnet Effect）方面，若09:35时个股价格已上涨7%（主板）或15%（双创），上方距离涨停板的空间已被物理压缩，限制了持有至15:00的最大潜在毛收益上限；而当价格逼近涨停阈值时，害怕踏空的买方与急于平仓的卖方会加速主动成交，产生强烈的涨停磁吸效应，促使价格在09:35–09:45（10分钟周期）内迅速封板，但一旦封板失败（炸板），由于T+1无法当日纠错，日内回撤也极其剧烈。其次，在前日涨跌停的跨日溢价与分歧方面，前一日封死涨停的股票在次日09:30–09:35往往伴随极高的换手与多空分歧，而前一日曾触及涨停但收盘炸板的股票在次日早盘面临巨大的套牢盘解套抛压（因T+1限制前日打板资金只能在次日卖出）。再者，在2%价格笼子约束方面，连续竞价阶段限价申报不得偏离基准价2%（或十个最小变动单位），迫使激进扫货资金无法直接一笔挂涨停价通吃全盘口，只能通过高频连续拆单向上推进，这会导致09:30–09:35在强势股上检测到的算法拆单痕迹混入大量受价格笼子约束而被迫拆单的游资打板资金。

### routes（报告的说法）

Q1、Q2、Q4、B

### 数据各项及状态（登记原文）

```yaml
source: 各项来源、状态及证据见 items；以 10-27 清单和本轮小样本为准。
history: 本轮只核单日单证券字段；没有核验全历史、全证券或 09:35 实际到达时间。
status: per_inventory_1027
note: 总状态只概括已登记输入；unavailable 项、代理与真实状态的差别及待核时点均须同时阅读。
items:
- source: Doris l1 股票日线、股本、ST、复权、分红、交易日历
  status: per_inventory_1027
  history: 10-27 清单：日线最早至 2000 年；其他表最早日期未给出。
- source: Doris l2.`order` / trade / cancel、l2.snapshot、book_3s（按实际所需表取用）
  status: per_inventory_1027
  history: 10-27 清单：股票/ETF L2 和官方快照自 2020-01-02；本轮未重查全历史。
reported_requirements:
- report: a
  section: DIM-PRICE-LIMIT
  claim: '**可得性：已有：公司真实涨跌停价/ST/行情。** 每日真实上下限、ST/板块/上市日、前日封板状态、09:35前价格及队列；公司有。'
- report: b
  section: DIM-LIMIT-STATE
  claim: 当日涨跌停价、昨收、09:35 价格、前日是否触板/封板、开板次数；日线和 L2 都有。
- report: c
  section: DIM-HIST-LIMIT
  claim: 需要股票日线中的涨跌停价、前几日最高/最低/收盘价、09:30–09:35分钟及L2快照价格、所属板块标识（主板、创业板、科创板、ST）。我们有，公司本地库完整包含股票日线（含涨跌停价）、ST标识与L2盘口。
```

### 待解决的问题

- a（DIM-PRICE-LIMIT）：不要对2020年以来全样本硬编码10%/20%；IPO无涨跌幅期、ST和制度切换单独标记。
- b（DIM-LIMIT-STATE）：主板、创业板、科创板以及 ST 等不同限幅应分开建模。
- c（DIM-HIST-LIMIT）：主板（10%）与科创板/创业板（20%）的涨跌停阈值不同，在构建距离涨跌停板相对空间特征时，需要做板块标准化或引入板块交互项供树模型学习非线性分裂点。
- 外部出处中有 failed/no；报告原件只证明建议来自哪里，不认证实证结论。未查实或对不上的出处不能作为该维度的唯一依据，见出处核查表。
- 09:35 可用性须以实际公布/接收时刻为准；小样本不验证首次发布、全历史或因子效果。

## 生成与保留说明

复用第 2 轮 p0-dimensions.md、p0-report-leads.md 的组织方式，沿用第 1 轮对照表的章节映射。解析复用 scripts/validate_factor_candidates.py 的 CandidateLoader（保留 yes/no 字符串语义并拒绝重复字段），并以 _dimension、_family 校验内存中的提交快照；没有调用会读取工作区的 load_catalog，也未调用会写 OVERVIEW.md 的生成入口。相关契约已有 scripts/tests/test_factor_candidates.py 的 checked 字符串、重复字段和总览测试覆盖；本次仅做文本提取与回读核对，不运行行情或因子计算。

本目录三份文件属于本 PLAN 的 A 部分，消费者为 GPT 研究和后续 B 部分整合。预算为三个文件、合计不超过 600000 字节，单文件超过约 200 KB 时按维度拆分。正式保留源为提交到 GitHub main 的本目录；保留到研究与整合验收后复查，复查日期 2026-11-06，复查不自动删除。源文件只读 Git 对象并驻内存，未新建临时检出、下载副本或落地脚本，无临时载荷需要释放。
