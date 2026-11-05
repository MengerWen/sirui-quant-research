# 第 17 轮：剩余 13 族的输入、代码复用与分批建议

依据 [第 17 轮 PLAN F](../../../PLAN/2026-11-05-factor-candidates-round17.md)、[第 16 轮审核及用户决定](2026-11-05-round16-claude-review.md)编写。本报告只核对仓库内的族文件、既有签收记录和实现；没有为 F 计算因子、查询 Doris、调用米筐或修改族文件。源码核对基准为 `5b4bdd8f286860bf8c608dd498497dfdab5de200`。

13 族当前均为 `reviewed`，`variants` 均未登记，因而没有已冻结的 `variant_id`。下文的计算形式、方向分支和候选变体来自族文件，并不构成新登记。批次名称及工作量都是供审核的建议；新批次须另做参数冻结和运行准入，本轮不启动第 4 批。

## 可复用输入与共同约束

| 输入 | 已有证据及位置 | 能用于什么；仍需核对什么 |
| --- | --- | --- |
| 日线、证券属性、上市区间、成交额、有效限制价及日历 | 1a 原输入 `/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/manifest.json`，SHA `ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a`；[1a 验收](2026-11-02-batch1a-acceptance.md)、[1c 验收](2026-11-02-batch1c-acceptance.md) | 可复用历史容量、PIT 股票池、机械调整参考及限制价格。不是所有族要求的收益、公司行动和事件状态都已形成同口径输入签收；不得从当日最终日线倒推 09:35 状态。 |
| 两市股票、六指数及 IF/IH/IC/IM 实际主力分钟线 | [全期分钟线报告](../../../reports/2026-10/2026-10-30-rqdata-minute-full-history.md)，683 日至 2026-10-30；wenjie 原根 `/home/wenjie/hdd-store/outputs/sirui/published/rqdata-1m/rq1m-full-20261031-r01/`，wangly 镜像在 `outputs/sirui/imported/wenjie/rqdata-1m/`；主清单 SHA `1fdbbf7df987e24e99b07b9eafec37125f2d88bdb9a4aa518232fe56ccc8bc4f`，旧 176 日联合根 SHA `51bea75412779bda89d2752ceeaae7729a0a20969da188b45845f6939c7da3d2` | 已有签收源和联合覆盖索引，应按索引读新根与旧根。全期报告注明 K2 的因子池对照范围有限；本报告不把源封存等同于每个新族逐列验收。后续仍核对该族的实际池、端点、字段、停牌与退市覆盖。 |
| 近月、次月实际期指合约、日线和合约属性 | 同上报告第 10 节及 [期指传输凭证](../../../reports/2026-10/2026-10-30-rqdata-minute-full-history-evidence/K5-futures-transferred.json)；wenjie `published/rqdata-futures-contracts/rq-futures-contracts-20261102-r01/`，wangly `imported/wenjie/rqdata-futures-contracts/rq-futures-contracts-20261102-r01/`；SHA `121199cdfd45bd31205e811183f4e9cd1a9330bea169f39c53f81e42594933ee` | 可复用实际合约身份、到期日和同合约价格。近月/次月不等于 rule=0、rank=1 的主力；须联合主力映射检验换月所需合约和前收是否存在。不得把主力连续价格当同一合约。 |
| PIT 行业 | 1a 参考源为两市 39 个历史月末快照，manifest SHA `1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db`，见第 3b 批冻结预注册的 `input_versions.industry` | 可复用严格 `snapshot_date < D−1` 的最近月末映射，保留未知。旧族文件仍有只提到深市 176 日的文字，不能用该旧文字否认后续签收，也不能据后续签收宣称新族的全部历史行业回归已生成。 |
| 两市正式算法因子库 | [第 16 轮审核第 4 节](2026-11-05-round16-claude-review.md)：两市均为 2024-01-02 至 2026-10-30、683 日；第 17 轮会话一负责实际清单核对 | XDAY 可消费历史汇总列；EXEC/RESPONSE 的真实金额和事件标签不能由 344/340 列反演。具体签收根、六列以外的方向列及新族映射须在其后续 PLAN 绑定，不能拿“库已签收”替代列合同。 |
| 官方快照、竞价状态与公开逐笔事件 | 第 3a 批已签收快照计算；[第 3 轮可行性报告](2026-10-31-round3-feasibility.md)核对过逐单机制证据和成交关联 | 快照及派生竞价摘要可复用语义与已有有界材料，不证明全期原始快照仍留存。第 3a 批部分逐日原料已退役，不能把已签收因子面板当完整事件源。逐单联合证据、前缀轨迹和 09:25 原队列目前没有本报告可引用的全期持久签收。 |

后续计算继续遵守 README 的统一 09:35 截止：只用 09:35:00 前事件，分钟线可以用 09:35 结束标签，09:36 及以后不进入特征。旧族文字中的“最后共同可得”“实际到达”不能自行解释成默认截到 09:34；缺端点如何处理须在预注册中按现行规则写清，实盘到达延迟另处理。涉及制度的历史日期匹配 [交易规则摘要](../../../docs/trading-rules.md)：竞价阶段按沪 2.4.2、深 2.3.2及两所 3.3.1，竞价价格按沪 3.5.2、深 3.4.3；涨跌幅、除权参考和历史风险警示安排按摘要第 3、9 节。

代码路径下文以 `scripts/` 或 `因子/algobench/src/algobench/` 为根。已有 runner 多处固定 wangly 路径，后续须参数化来源并绑定 wenjie 的签收根；“复用”不表示可以在 wenjie 原样执行整个旧 runner。

## 各族安排

### 1. AUCTION-WITHDRAWAL-001：开盘原队列撤回

- **主量与已有形式：** 完整开盘集合竞价撮合结束后，固定有余额且可按竞价成交价执行的原订单；跟踪到 09:35，卖方真实撤单股数减买方真实撤单股数，除以冻结时双边初始剩余股数。成交退出不计撤单，零分母缺失。已有形式为 `raw / ratio_to_adv / other`；尚无变体 ID，额外容量口径未冻结。
- **输入与证据接口：** 需 09:15 起的完整委托、成交、撤单、精确订单键、竞价成交价和撮合结束后的余额。无需算法 union，但需要比常规 09:30 起输入更早的生命周期前缀。现有 3a 竞价快照摘要不能恢复原订单 ID；到 09:35 仍不能确认完整撮合时整族缺失，不按 09:25:00 时戳直接冻结。
- **函数级复用：** `formal_lifecycle.FormalLifecycleReplay.consume/finish` 复用生命周期及数量守恒；`sse_public_adapter.public_order_facts` 复用沪市公开可见订单事实，不能由不可见量恢复真实母单；`factor_candidates_batch3a.canonical/opening` 只复用行情身份、竞价价格核对，不能替代逐单队列。需新增撮合阶段完成判定、原队列冻结及后续撤单归约，已有函数没有此消费者。
- **建议：** 最后一批 6，C3；约 5–10 人日，含两市协议、完整撮合和队列守恒验证，不含全期回放墙钟。待定：撮合完成标记、跨频道订单身份、无法追踪范围和 `ratio_to_adv/other` 的确切公式。

### 2. XDAY-RETENTION-002：历史同向流的留存

- **主量与已有形式：** 用历史算法方向和强度，买向、卖向分别汇总历史 09:30–09:35 价格移动在 11:29、收盘或次日开盘保留的比例。只用截至 T−1 已完整实现的样本；次日开盘尚未完成的样本不能进入。已有形式为 `raw / ts_zscore_own_history / other`，无变体 ID；不按今日方向先筛选。
- **输入与证据接口：** 正式因子库、股票日线和联合分钟线已有签收来源；具体历史方向列、11:29/收盘/次日开盘端点以及当前池的交集仍需绑定。无需逐单证据或正式引擎前缀接口，不恢复逐笔成交。
- **函数级复用：** `run_factor_candidates_batch1a.read_checked/load_inputs` 读有 SHA 的日线；`check_factor_candidates_round12.SignedMinutes.frame` 读联合分钟源；`factor_candidates_batch2.minute_summary` 可复用首五根的时间和早盘价字段，但现有摘要没有本族全部留存端点，需有界扩展读取；`factor_candidates_batch1a.history_z` 和 `verify_factor_candidates_batch2.scalar_z` 在参数冻结后复用标准化及独立前缀验证。需新增买卖向历史样本和成熟日期归约。
- **建议：** 4b，C1；约 2–3 人日。待定：算法方向/强度所用列及阈值、历史窗口、至少样本数、冲击分母接近零的规则、稳健汇总方法、各留存终点的明确价格和标准化参数。不能直接套用其他批次参数。

### 3. EXEC-LOAD-001：识别加权主动成交容量负载

- **主量与已有形式：** 每笔真实主动成交金额乘订单正式 union 证据，买正卖负、同一成交仅一次，除以 T−1 以前 20 日日均成交额，至少 15 个有效日。已有形式 `ratio_to_adv / ts_zscore_own_history / cs_rank / industry_relative`；报告 b 的同时段历史容量分母和全市场曲线修正仍是同族候选口径，无变体 ID。
- **输入与证据接口：** 日线/容量来源已有；逐单 union、成熟 mask 和主动方成交关联在引擎内存在，未有本族全期持久输入签收。主量使用 09:35 前已成熟的终点证据，不要求每笔成交发生时的 union 轨迹；仍须签收成熟性与未知主动方处理。不能用 f54 乘股票总成交额代替。
- **函数级复用：** `formal_proxy_bank.build_mechanism_evidence`、`formal_engine._StockDayExecution._aggregate_scoring_matrix` 复用正式 union 和可观测 mask；`formal_lifecycle._classify_formal_aggressor` 及 `sse_public_adapter.public_order_facts` 复用各市场主动方与公开语义；`formal_price_units.QuoteTickMetadata` 核量价单位；`factor_candidates_batch1a.positive/history_z/industry_relative` 复用容量有效性及冻结后的变换。需新增 canonical 成交到整数订单轴的一次性金额关联，不能依赖诊断字典一定保留全部字段。
- **建议：** 5a，C3；共享成交接口约 2–4 人日，本族归约与验证约 1–2 人日。追加归约约 O(N+T)，不含原回放和识别。待定：各变体、历史同时段分母窗口、覆盖合格线、标准化参数和共享证据持久保留范围。

### 4. EXEC-PACE-001：相对成交量时钟的执行加速

- **主量与已有形式：** [09:33,09:35) 的有符号 union 加权主动金额/全体成交金额，减 [09:30,09:32) 的同口径比例；中间一分钟不参与。任一段无有效成交、证据未成熟或覆盖不合格则缺失。已有 `raw / vs_prior_window / ts_zscore_own_history / other`，买卖侧加速和历史正常分钟曲线是待登记分支。
- **输入与证据接口：** 共享 LOAD 的逐单金额工件；历史分钟线已有来源，但正常曲线尚未按本族生成。必须补可比成熟度接口；现有 horizon mask 只保证各成员观察窗在截止前，并不保证前后段拥有相同可用成员和观察机会。不能把尾段右删失当减速，也不能把订单提交时刻当首次识别时刻。
- **函数级复用：** 共享 LOAD 的 `build_mechanism_evidence`、`_classify_formal_aggressor` 和单位合同；`formal_engine._StockDayExecution._scoring_horizon_mask`、`formal_scoring_workspace.ScorerMatrix.from_outputs` 复用成员级可观测性，不能直接解决共同成熟规则；`factor_candidates_batch2.minute_summary` 仅可复用分钟身份验证，前后两段和历史曲线需新增归约。
- **建议：** 5a，在成熟合同通过后做；共享接口外约 2–3 人日，O(T+B)，重新前缀评分成本另计。待定：共同成熟规则、有效覆盖线、历史正常曲线及各变体参数。主量已有固定两段不擅改。

### 5. BASIS-IM-001：IM 年化基差

- **主量与已有形式：** 实际 IM 主力相对中证 1000 的年化基差及相对前一交易日收盘基差的变化，主力用 rule=0、rank=1；距最后交易日不足 5 个交易日改下一合约，到期日不年化。相对前日变化用同一实际合约。已有 `raw / change_vs_prev_day / ts_zscore_own_history`，尚无变体 ID。
- **输入与证据接口：** 指数/主力分钟、近次月合约数据、日线与到期属性已有封存来源；还需核对换月所需实际合约的前日价格。无需逐单识别、订单回放或前缀证据接口。
- **函数级复用：** `SignedMinutes.frame` 读取签收指数/期货片；`anchors.rqdata_futures_contracts.immutable_json` 校验合约元信息，`active_contracts` 枚举在市合约，后者不能替代主力或 5 日换月规则；`FuturesContracts.source_day` 的签收源读取合同可复用，`minute_day` 是取数入口，本轮不调用。`factor_candidates_batch2.paired_returns` 的共同网格检查可参考，但它固定 09:31–10:00 的另一旧族口径，不能直接作为本族公式。新增同合约基差及年化归约。
- **建议：** 4a，C1；约 1–2 人日。待定：年化日数和剩余期限计量约定、基差符号公式、缺共同端点和标准化参数；前收基差还需核对同合约输入字段，已确定的前收端点与 5 交易日换月不列为待定。

### 6. BASIS-LEAD-002：期指相对现货的开盘领先

- **主量与已有形式：** IH/IF/IC/IM 在同一 [09:30,09:35) 已完成分钟内的期货收益减对应现货指数收益；最后若干分钟差分、`raw / vs_prior_window / change_vs_prev_day / other` 已在族中描述。`FAM-FUTLEAD-RESIDUAL-002` 是 P1a 补充的 T−1 历史模型残差候选，未登记变体 ID，不提前实现。
- **输入与证据接口：** 四期指实际合约、对应指数分钟和合约属性已有封存源；不是事后连续主力价格。无需逐单或前缀接口。按股票指数归属映射只作为下一次登记候选，不能把 market 族直接变成 stock 族。
- **函数级复用：** 同 BASIS-IM 的 `SignedMinutes.frame/immutable_json/active_contracts`；`factor_candidates_batch2.paired_returns` 只复用同步和有效价检查思路，须按本族窗口扩展，不能沿用其 30 分钟及滞后相关公式；`r_squared` 可在残差模型形式经审核后复用最小二乘核心，不能借此自行确定模型。新增短窗收益差及同实际合约回看。
- **建议：** 4a，C1；与 IM 共享来源检查后约 1–2 人日，残差模型另估。待定：收益定义、09:30 起点的价格标签、最后几分钟的长度、合约选择及换月规则是否沿用 IM、跨品种合并和残差模型规格。

### 7. INDUSTRY-LEADLAG-001：固定同业篮子未吸收差额

- **主量与已有形式：** T−1 按过去 20 日成交额选排除自身的同业前三股，以该成交额加权。用截至 T−1 的 60 日日收益估计本股/篮子市场 beta，再在市场残差上估计载荷；载荷乘同业早盘市场残差收益减本股同窗市场残差收益，单位 bp；至少 40 历史有效日及 3 个有效同业。已有 `raw / cs_rank / industry_relative / ts_zscore_own_history / other`。报告 b 的事前候选、当天相对收益 leader 和 P1a 的 `FAM-LEADER-AUCTION-002` 是候选变体，无 ID；主量不能改成按当天涨幅挑龙头。
- **输入与证据接口：** 日线/复权、历史行业、股票及指数分钟都有可复用来源；固定篮子、两层历史回归和同步端点尚未形成新族输入签收。无需算法逐单证据或前缀接口；竞价 leader 候选需另核竞价数据。
- **函数级复用：** `run_factor_candidates_batch1a.attach_industry` 复用滞后映射；`factor_candidates_batch1a.lifecycle_grid/positive/industry_relative/history_z` 复用池与变换；`SignedMinutes.frame` 读同步分钟；`factor_candidates_batch2.historical_groups` 可复用历史先 shift 再归约的约束，`r_squared` 仅可复用最小二乘计算方式，现有函数不返回本族两层回归系数，须新增系数消费者。横截面按行业预排序后选剔除自身前三股，避免逐股重扫全市场。
- **建议：** 4b，族成本仍 C2（分钟方案可形成另经冻结的 C1 实现）；约 2–4 人日。待定：固定市场基准、复权收益的精确口径、回归缺值和秩不足处理、最少 ADV 有效日、并列选择规则及各候选变体参数。

### 8. MARKET-ABSORB-001：开盘共同价格压力

- **主量与已有形式：** T−1 确定的全市场名单中，09:31 首根分钟 `open` 到统一终点 `close` 的个股对数收益 bp，取等权截面中位数；首分钟必须实际有成交，价格有效且未停牌，缺失不补零，保留覆盖数。已有 `raw / ts_zscore_own_history / vs_prior_window`；宽基加权为同族候选，无变体 ID。
- **输入与证据接口：** 股票分钟线、PIT 名单和停复牌参考已有签收来源；现有早盘摘要的五分钟总成交量不能证明“首分钟实际有成交”，须回到已签收分钟片读取 09:31 的 volume。无需逐单识别或前缀接口。
- **函数级复用：** `SignedMinutes.frame`、`factor_candidates_batch2.minute_summary` 复用时间网格与早盘端点；`run_factor_candidates_batch2.read_inputs` 复用池/停牌语义，固定路径需参数化；`factor_candidates_batch2.market_day` 提供按日市场归约结构，但其均值、宽度及 90% 覆盖门属于其他族，不能原样套用本族；需新增对数收益中位数和覆盖数消费者。标准化可在冻结后复用 `history_z`。
- **建议：** 4a，C1；约 0.5–1.5 人日。待定：有效覆盖最低要求、历史标准化窗口、`vs_prior_window` 的明确窗口及加权变体；终点按现行 README 固定，不能各股自行回退到不同分钟。

### 9. GAP-REJECTION-001：隔夜定价被否决

- **主量与已有形式：** 有效竞价价相对机械调整昨收的跳空须严格超过两个最小价格单位；低开且最新有效双边中价回到参考昨收及以上为 +1，高开且回到昨收及以下为 −1，其他为 0。无竞价成交、除权参考失效、单边锁死或快照陈旧超过 15 秒则缺失。已有 `raw / other / industry_relative / cs_rank / ts_zscore_own_history`；连续回补比例、市场/行业特质 gap 是同族候选，无变体 ID。
- **输入与证据接口：** 1a/1c 参考输入及 3a 已签收竞价价和行情归约可供复用；当前 3a 最终因子值没有完整保存本族截止中价和逐股最新帧时间，不能据此宣称主量全部输入已经齐备。无需算法逐单证据或前缀接口，主量需快照读取；分钟收盘方案只能作为另经登记的 C1 变体，不能替代主量中价。
- **函数级复用：** `factor_candidates_batch3a.canonical/auction_valid/opening` 复用竞价/连续竞价的时钟和价格核对；`grid` 可按本族已给 15 秒鲜度做截止前帧选择，不沿用 3a 默认网格来改变观察终点；`bbo` 仅复用盘口字段校验，本族还须落实双边及单边锁死排除；`factor_candidates_batch1c.stock_features` 的参考昨收选择可参考，但不得无条件沿用其兜底掩盖无效除权参考。新增状态判断、回补比例及明确的公司行动有效性检查。
- **建议：** 4c，C2；约 1.5–3 人日。待定：连续回补比例分母与截断、特质 gap 的基准和回归、行业/截面变体的缺值要求及标准化参数。主量两 tick、15 秒、±1/0 已定，不重新选择。

### 10. VOL-LIMITROOM-001：价格限制下剩余空间

- **主量与已有形式：** 相对 09:35 前最近、且在最近 60 秒内实际成交的价格，分别计算到当日有效涨停、跌停价格的 bp 距离；无价格限制日为不适用，不能填 0 或无限大。已有 `raw / other`，上下两个方向已在族定义中，但未登记变体 ID。
- **输入与证据接口：** 有效限制价及参考属性有 1c 签收来源，最近成交需逐笔或另经登记的 09:35 标签分钟收盘方案；分钟方案至少核对该分钟实际成交，不能接受无量沿用价。无需 union 或前缀接口。ST、板块及上市阶段只能辅助规则匹配，不能替代逐股票日真实限制价。
- **函数级复用：** `factor_candidates_batch1c.limit_category/stock_features` 复用来源存在、未知和无涨跌幅限制的区别，`sse_original_order_rules.half_up_ratio` 复用整数四舍五入；这些函数并不直接给本族上下距离，需新增距离归约。`factor_candidates_batch3b.minute_primitives` 的有成交端点验证可参考，不能直接拿 ETF 选择或股票篮子收益作价格输入；`QuoteTickMetadata` 复用证券日期单位身份。原深市 dm03/dm04 是订单提交价格空间，不能当当日涨跌停剩余空间。
- **建议：** 4c，主量 C2；约 1–2 人日。待定：上下距离的精确分母/符号列合同、无价格限制日的现有 schema 表达、参考价格缺失处理和分钟替代分支。若现有 schema 不能表达，不新增可选值，列入审核。

### 11. RESPONSE-REFILL-001：对侧净补单吸收

- **主量与已有形式：** 10 秒算法净流冲击箱前冻结对侧最佳五档的绝对价格区间，事件后 10 秒区间新增被动股数减全部撤单股数，除以该箱内区间被主动成交消耗股数；买卖向分别取中位数。阈值为此前 20 日开盘箱值的 75% 分位；选中后跳过 10 秒，结束不晚于 09:34:50；每向至少 2 事件，零分母或数量不守恒缺失。已有 `raw / ratio_to_depth / ts_zscore_own_history / other`，无变体 ID。
- **输入与证据接口：** 需完整簿初始化、订单事件、逐单识别、事件结束时已可见分数及历史箱阈值；日线 ADV 已有来源，事件源和历史箱阈值尚无本族全期签收。必须扩展/签收事件时点前缀证据接口，不能用 09:35 最终标签选较早冲击。
- **函数级复用：** LOAD 的主动方/金额映射、`FormalLifecycleReplay.consume/finish` 及 `formal_recovery.build_recovery_primitives` 可复用事件因果排序、公开量和原价附近恢复的基础。当前 recovery 是既有局部匹配与衰减核，含其自身时长/深度定义，不能把默认延迟改为 10 秒就声称实现本族；须新增固定绝对价区间、全体对手盘新增减撤单和消耗量的守恒归约。`formal/artifacts.ArtifactGraph.get` 支持同股票日依赖共享，不提供历史前缀数据库。
- **建议：** 5b，C3；前缀接口之外约 3–5 人日，复用回放后 O(E+K) 有序扫描，若需查找端点则 O(E+K log E)。先核与 f132、f100、f123–125 的相关，按适用审核门槛处理。待定：历史 20 日阈值最少有效样本、分位计算细节、前缀接口、报价未知/区间不可见处理和 `ratio_to_depth` 的具体时点与定义。

### 12. RESPONSE-RETENTION-001：已完成冲击的价格保留

- **主量与已有形式：** 10 秒箱算法主动净额/ADV 超过此前 20 日箱值 75% 分位、且同向位移至少 1 tick 时选事件；按箱结束时可见分数固定标签，选中后跳过 30 秒。事件后 30 秒相对事件前的同向中价位移，除以事件结束时位移，买卖向分别取中位数；事件结束不晚于 09:34:30，每向至少 2 个；比值可负或大于 1，不机械截断。已有 `raw / ts_zscore_own_history / other / cs_rank / industry_relative`，无变体 ID。
- **输入与证据接口：** 需事件时点 union、主动方成交、前/末/后 30 秒报价及历史箱分布；现有终点 `MechanismEvidence` 和 344/340 列不够。前缀接口是硬前提，不能用后 30 秒子单形成的分数反向定义较早事件。日线/行业/报价类别已有来源，不等于本族事件时标签已保存。
- **函数级复用：** `formal_engine._StockDayExecution._scoring_horizon_mask` 和 `formal_proxy_bank.build_mechanism_evidence` 复用在给定截止下的可观测性，须增加截止随事件变化的接口；`formal_lifecycle._classify_formal_aggressor` 复用真实成交方向；`factor_candidates_batch3a.grid` 的只向后取帧思路可复用，但报价陈旧阈值未给定，不能擅借 3a 的 15 秒；`history_z/industry_relative` 仅在变体冻结后复用。新增事件跳过、成熟窗口、三端点匹配和方向内中位数。
- **建议：** 5b，C3；前缀接口之外约 2–4 人日。朴素每事件截断重评分可能达到 K 倍识别成本，不能按一次 O(N+T) 归约估全期。待定：前缀实现、历史分位最少样本及算法、事件网格边界、报价鲜度/缺口处理和各变换参数。

### 13. RESPONSE-SLOPE-001：单位算法流的已发生价格响应

- **主量与已有形式：** 30 个不重叠 10 秒箱，x 为 union 加权主动净额/前 20 日 ADV×100（1% ADV 单位），y 为双边中价收益 bp 减同箱剔除本股后的行业等权收益；带常数项斜率 cov(x,y)/var(x)。至少 20 个有效报价箱、其中至少 10 个有算法主动成交且 x 方差正。已有 `raw / ts_zscore_own_history / industry_relative / other / ratio_to_adv / ratio_to_depth / cs_rank`；报告 b 的净量/深度比例仍待登记，无变体 ID。
- **输入与证据接口：** 共享 LOAD 的逐单终点权重、真实主动方金额，另需全行业同步报价和历史 ADV/行业。主定义允许 09:35 截断权重，不要求每箱结束时重新识别；仍依赖逐单接口，不能由 f54/f95 汇总值恢复。若改成箱末当时识别的分支，则需另定前缀合同，不在本报告自动修改。
- **函数级复用：** LOAD 的 `build_mechanism_evidence/_classify_formal_aggressor/QuoteTickMetadata`；`run_factor_candidates_batch1a.attach_industry` 的 PIT 关联；`factor_candidates_batch3a.canonical/grid/bbo` 的报价规范化与向后端点方法，但 3a 以 3 秒网格、6 秒鲜度和可见单边盘口服务原定义，不能直接套本族。`factor_candidates_batch2.r_squared` 只有 R² 输出，不能当斜率，需新增约 30 箱的协方差/方差归约，并在行业日层算总和/计数后减本股，避免每股重扫全市场。
- **建议：** 5a，保守 C3；若将来逐单工件有同口径签收可降 C2，不能据“引擎里有”降成本。共享接口外约 2–3 人日，新增 O(N+T+Q)+O(B)，行业归约 O(S+I)。待定：ADV 最少有效日、正常快照间隔及报价鲜度、箱端点缺失处理、行业有效同业最低数和各变体的标准化/分母。

## 共用逐单接口的范围

[第 3 轮核对](2026-10-31-round3-feasibility.md)与本次源码阅读一致：`MechanismEvidence` 保存整数订单轴、union 及可观测性，`ScorerMatrix` 保存成员分数/贡献/mask；这是证据强度，不是概率。正式主动方和沪市公开语义可复用；canonical 成交要逐笔去重，不能把买卖两腿各计一次，也不能假设加速生命周期诊断字典总保留成交时价。

因此五族的接口需求不同：LOAD、SLOPE 的主定义需要终点逐单证据；PACE 还需要前后段可比成熟度；REFILL、RETENTION 必须有事件结束时的前缀证据。当前 `formal/artifacts.persisted_artifacts('score')` 返回空集合，`ArtifactGraph` 只在同次股票日内共享工件，不承诺已有全期逐单持久结果。应在现有引擎生成共享证据后增加有界消费者，登记依赖和列合同；保留恢复必需摘要，不默认另铺永久逐单大表。本轮不修改正式引擎。

## 待审核参数与工作量口径

以上每族“待定”均保持待定。公共 `history_z` 的默认 60/40、其他批次 90%/95% 覆盖门、回放 recovery 默认时长及 3a 默认报价鲜度，只能说明已有代码的行为，不能自动成为这 13 族的参数。新变体 ID、列数、分母、缺失/不适用表达、各标准化窗口及门槛须随各批次预注册一次冻结；需新增 README 未有 schema 时停止对应项并交审核。

人日为静态代码评核后的开发、登记和有界验证工作量建议，按有经验的一位开发者估计，不是已实测工期，也不含审核等待、数据迁移、全期历史回放或服务器排队。共享接口只算一次，不能把逐族区间机械相加。N 为订单数，T 为成交数，Q 为报价数，E 为事件数，K 为入选冲击数，B 为箱数，S 为股票数，I 为行业数；复杂度只描述新增归约，不代表正式引擎全期耗时。全期 CPU、内存、IO 和墙钟均待各后续 PLAN 在授权范围内测量。

## 分批建议表

| 建议批次 | 族（合计 13） | 必须先完成的条件 | 建议工作量与成本 |
| --- | --- | --- | --- |
| 4a：已有分钟来源的市场量 | BASIS-IM、BASIS-LEAD、MARKET-ABSORB（3） | 签收实际输入交集；固定 09:35 端点；IM 同合约前收、5 交易日换月及年化约定；冻结市场覆盖、收益与各变体 | 约 3–5 人日，共享读取/日历；C1。先做，避免新增 L2 回放。 |
| 4b：历史价格及行业映射 | XDAY-RETENTION、INDUSTRY-LEADLAG（2） | 正式算法方向列与已实现样本成熟日期；行业/日线/分钟联合身份；固定基准、篮子选择和历史回归；先解决各族待定参数 | 约 4–7 人日；XDAY C1，INDUSTRY 登记 C2，分钟实现须另外冻结。 |
| 4c：价格参考与限制状态 | GAP-REJECTION、VOL-LIMITROOM（2） | 有效除权参考、真实限制价及规则版本；最新报价/成交源；不适用值的现有 schema 表达；快照输入全期可恢复性 | 约 3–5 人日；主量 C2。分钟变体与主量分别登记，不用低成本方案悄改主量。 |
| 5a：共享逐单金额与成熟度 | EXEC-LOAD、EXEC-PACE、RESPONSE-SLOPE（3） | 已获正式引擎修改授权；union/整数订单轴/成交/单位接口；未知主动方及 mask；PACE 共同成熟合同；SLOPE 同步行业报价 | 共享接口约 2–4 人日，三族归约与验证合计约 5–8 人日；保守 C3。历史金额不能由现有聚合列反演，全期重建另批。 |
| 5b：事件时点价格响应 | RESPONSE-REFILL、RESPONSE-RETENTION（2） | 5a 的逐单关联；事件前缀接口与历史阈值；固定价区间和数量守恒；报价质量合同；与 f132 等近邻列核对 | 前缀接口工作量待定，接口外约 5–8 人日；C3。先做有界成熟度验证，再给历史重建计划。 |
| 6：开盘原订单队列 | AUCTION-WITHDRAWAL（1） | 两市 09:15 起完整回放；竞价撮合结束身份；公开可见原订单余额及撤单可追踪；守恒检查 | 约 5–10 人日，C3；按既有审核意见排最后。 |

本轮交付止于本报告。13 族状态和族文件均保持原样；本报告不授权后续下载、引擎改动、计算或入模。
