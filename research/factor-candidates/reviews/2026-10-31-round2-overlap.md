# 第2轮逐列查重

依据[现有因子表](2026-10-30-round2-inputs/existing-factors.md)与[沪市旧族附录](2026-10-30-round2-inputs/existing-factors-FAM-REF-SSE-OLD-001.md)。每个名称均核对到材料中的基础因子标题及其实际方向、窗口与分母。所有相关系数保持null，没有运行相关性计算。

| 新族 | 具体参照基础因子 | 差别与报告原说明 |
| --- | --- | --- |
| FAM-ACTIVITY-ATTENTION-001 | f54_algo_union_strength；f110_taker_buy_pressure；f111_taker_sell_pressure | 既有列描述今日开盘订单识别与主动压力，未加入昨日换手相对自身基准的注意力状态。本族不把高换手当作算法资金本身，也不等同于历史容量水平。 |
| FAM-ACTIVITY-CAPACITY-001 | f95_algo_trade_count_impact_illiquidity；f59_algo_queue_crowded；f60_algo_opponent_thin；f85_algo_opponent_best_thickness；f84_algo_same_best_thickness；f73_algo_depth_consuming | 报告a：既有量以今日开盘交易即时冲击或盘口容量为背景；本族是独立的历史成交容量。ADV也会出现在执行负载族分母中，属于显式共享基础量，不能据此宣称统计独立。 报告列名格式核对：f85_algo_same → f85_algo_opponent_best_thickness。<br>报告b：旧列是当日 09:30–09:35 即时盘口容量；本族是 T-1 以前的长期正常交易容量。 |
| FAM-ACTIVITY-GRAIN-001 | f54_algo_union_strength；f95_algo_trade_count_impact_illiquidity；f60_algo_opponent_thin | 报告a：既有分母是当日开盘窗口的有效新订单数，不能与前日全日成交笔数混同。本族加入历史撮合粒度控制，不是当前算法count比率的另一种机构资金金额估计。<br>报告b：现有 09:30–09:35 算法因子没有日频成交笔数结构；本族是控制而不是新算法识别器。 |
| FAM-AUCDEMAND-IMB-001 | f59_algo_queue_crowded；f60_algo_opponent_thin；f61_algo_book_align；f62_algo_book_oppose | 旧列测连续竞价盘口和算法订单；本族测 09:25 竞价清算后遗留的前置需求。 |
| FAM-AUCPRICE-STABILITY-001 | f81_algo_recent_jump；f76_algo_trend8_align | 现有因子只从 09:30 连续竞价开始，本族完全位于开盘集合竞价阶段。 |
| FAM-AUCTION-IMBALANCE-001 | f61_algo_book_align；f62_algo_book_oppose；f66_algo_ofi8_align；f67_algo_ofi8_oppose | 旧列取连续竞价的盘口/订单流与算法方向关系；此处是清算价上的未匹配需求，不是09:30后全簿不平衡的换分母版本 |
| FAM-AUCTION-INSTABILITY-001 | f89_algo_contiguous_path_efficiency；f80_algo_short_volatility；f93_algo_spread_normalized_realized_volatility | 均涉及价格路径，但旧列是连续竞价短时状态并带算法证据归约；本族测开盘竞价虚拟清算价的折返，和竞价后段净修正具有不同机制 |
| FAM-AUCTION-REVISION-001 | f76_algo_trend8_align；f77_algo_trend8_oppose；f78_algo_trend32_align；f79_algo_trend32_oppose | 旧列在09:30至09:35内部以算法证据调节短时趋势；本族测09:20至09:25虚拟清算价到实际竞价价的修正，不是旧列换分母 |
| FAM-AUCTION-WITHDRAWAL-001 | f04_fastcancel_1s_c；f04_fastcancel_3s_c；f12_residrep_c；f121_cancel_impact_signed_250ms | 旧列是09:30后新单的快撤、残量重报或短响应；本族固定09:25形成的原订单队列，区分撤单和成交退出，新增的是竞价订单来源和承诺存续关系 |
| FAM-BASIS-LEAD-002 | f76_algo_trend8_align；f78_algo_trend32_align | 现有 340/344 列没有股指期货或指数跨市场输入；与 FAM-BASIS-IM-001 的区别是这里测短时价格领先，不测基差水平。 逐列对照补充：f76/f78只量本股局部趋势，没有期指或期现价差；这里列作价格类最近参照，不表示已有期货输入。 |
| FAM-CROWD-COMMONFLOW-001 | f54_algo_union_strength；f110_taker_buy_pressure；f111_taker_sell_pressure；f133_directional_taker_net | 旧列描述单股算法证据或主动压力；本族增加跨股票共同状态。若只将已有买卖证据之差求全市场均值，也可作为本族的低成本证据版，但必须命名为识别证据广度，不能称金额资金流。 |
| FAM-CROWD-RETREAT-002 | cph01_cancel_phase_kernel_energy；cph02_cancel_phase_cross_cycle_coherence；f59_algo_queue_crowded | 旧列识别单股内部撤单节奏和队列拥挤；本族测不同股票之间是否在同一时刻共同撤退。 |
| FAM-CROWD-SYNC-001 | f54_algo_union_strength；f55_algo_family_breadth；f56_algo_second_strongest_family；f57_algo_third_strongest_family | 旧列在单股内部汇总不同算法模式；本族在全市场股票之间做同步与方向聚合。 |
| FAM-CROWD-WITHDRAWAL-001 | f126_algo_shock_withdrawal；f118_withdraw_spread_widening；f119_withdraw_volatility_jump | 基础信号完全复用原列，没有声称新的单股撤单识别逻辑；新增部分仅为同股历史异常阈值和全市场共同撤退广度。f118/f119作为同族不同撤退语义的变体，不再拆族。 |
| FAM-ETF-ARB-002 | f110_taker_buy_pressure；f111_taker_sell_pressure | 现有因子没有 ETF IOPV、ETF 折溢价或跨证券套利信息。 |
| FAM-ETF-BASKET-001 | f66_algo_ofi8_align；f70_algo_tradeflow8_align；f72_algo_aggressive | 这些旧列只使用本股票自己的 OFI/成交流；本族使用 ETF 本身的跨证券订单流。 |
| FAM-ETF-LEAD-001 | f64_algo_stale_quote_250ms；f65_algo_stale_quote_1000ms；f76_algo_trend8_align | 旧列度量个股订单附近的陈旧报价/趋势；本族加入ETF与成分篮子的价格先后关系，不是给旧算法列换分母。 |
| FAM-ETF-PRESSURE-001 | f110_taker_buy_pressure；f111_taker_sell_pressure；f127_algo_herding_follow | 旧列是同股算法识别证据下的主动压力/跟随；本族使用另一证券ETF的真实成交压力和历史成分网络。f110/f111不是金额，不用其乘成交额还原ETF流。 |
| FAM-EVENT-AGE-001 | f04_fastcancel_1s_c；cph01_cancel_phase_kernel_energy | 现有因子没有公告时间；它衡量信息年龄，不是订单生命周期年龄或cph撤单等待周期 逐列对照补充：f04是订单快速撤单、cph01是撤单等待相位，不是公告首发时钟；现有库没有公司公告输入。 |
| FAM-EVENT-CONGESTION-001 | f04_fastcancel_1s_c；cph01_cancel_phase_kernel_energy | 现有库没有跨股票公告到达统计；不同于算法单订单同步或市场成交拥挤 逐列对照补充：f04是订单快速撤单、cph01是撤单等待相位，不是公告首发时钟；现有库没有公司公告输入。 |
| FAM-EVENT-FIRSTWINDOW-001 | f04_fastcancel_1s_c；cph01_cancel_phase_kernel_energy | 现有 340/344 因子没有公告、财务或事件时钟。 逐列对照补充：f04是订单快速撤单、cph01是撤单等待相位，不是公告首发时钟；现有库没有公司公告输入。 |
| FAM-EXEC-CROSSDAY-001 | f54_algo_union_strength；f27_childseq_c；f30_longrun_c；f31_hcrun_c；dm12_persistent | 主量就是既有f54方向差的滞后序列，不创造新的算法识别信息；沪深公开识别口径不同，跨市场比较先作自身历史校准；新增的是跨交易日背景。现有run、childseq和persistent只覆盖当日五分钟。本族严禁将count/证据比例称作净买入金额。 |
| FAM-EXEC-LOAD-001 | f54_algo_union_strength | f54是识别证据按有效新订单数归约，不是成交金额占比。本族增加真实成交金额关联与历史容量；不能用f54乘当期成交额代替。若以后已存在同口径的识别加权主动成交金额，则本族的ADV版本只属于该金额量的标准化变体。 报告列名格式核对：f54_algo_union_strength__side_buy → f54_algo_union_strength。 |
| FAM-EXEC-PACE-001 | f27_childseq_c；f37_complete_c；f109_taker_child_execution；dm12_persistent | 既有因子测同向子单序列、候选链内完成特征或五个分钟箱的持续性熵。本族测市场成交量归一后的前后段执行速率差；不将f37名称中的complete理解为已观察到真实母单完成。 |
| FAM-GAP-ABSORB-001 | f76_algo_trend8_align；f77_algo_trend8_oppose；f81_algo_recent_jump | 旧列从 09:30 起观察本股短趋势；本族新增前收→09:25 的隔夜段，并剔除市场/行业共同跳空。 |
| FAM-GAP-REJECTION-001 | f77_algo_trend8_oppose；f79_algo_trend32_oppose；f89_algo_contiguous_path_efficiency；f51_revcycle_c | 旧列测开盘内部趋势、反向事件或路径效率；本族以真实竞价价和调整后昨收界定被否决的隔夜状态。若只剩早盘收益效果，按falsifier否定独立机制 |
| FAM-GAP-STATE-001 | f76_algo_trend8_align；f78_algo_trend32_align；f90_algo_max_drawdown_strength；f135_algo_max_runup_strength | 旧列没有隔夜基准与机械除权调整；本族新增前收至真实开盘的独立价格段，并非更长的09:30后滑窗 |
| FAM-IMPACT-ELASTICITY-001 | f60_algo_opponent_thin；f73_algo_depth_consuming；f74_algo_multilevel_sweep；f81_algo_recent_jump；f95_algo_trade_count_impact_illiquidity；f90_algo_max_drawdown_strength | 旧列测订单是否吃深度、盘口是否薄；本族把实际价格位移除以已识别算法流量，得到响应系数。 |
| FAM-IND-FLOW-001 | f54_algo_union_strength；f55_algo_family_breadth | 旧列在单股内部聚合算法族；本族在同行业内跨股票聚合，而且目标股自身从行业统计中剔除。 |
| FAM-INDUSTRY-ALGOFLOW-001 | f54_algo_union_strength；f110_taker_buy_pressure；f111_taker_sell_pressure；f133_directional_taker_net | 复用个股算法方向信息，新增的是其他股票的共同执行背景及排除本股后的行业相对量，不是将本股原列换分母。若采用f54买卖差的组均值，则只能称证据版，不能称资金金额。 |
| FAM-INDUSTRY-LEADLAG-001 | f76_algo_trend8_align；f77_algo_trend8_oppose；f78_algo_trend32_align；f79_algo_trend32_oppose；f54_algo_union_strength | 报告a：旧列将本股局部趋势与本股算法识别结合；本族使用预先指定的其他股票价格、滞后估计的共动载荷和未吸收差额，不预乘本股算法强度。普通行业收益与所谓龙头收益若只换权重，作为本族组定义变体，不另立信息扩散族。<br>报告b：现有算法库没有跨股票行业 lead-lag。 |
| FAM-MARKET-ABSORB-001 | f76_algo_trend8_align；f78_algo_trend32_align；f89_algo_contiguous_path_efficiency | 原库是个股、短响应窗、算法条件下统计；新增全市场同期分布。不能再把同一个全市场收益的均值、中位数和加权值拆成三个族。 |
| FAM-MARKET-GAP-001 | f76_algo_trend8_align；f77_algo_trend8_oppose；f78_algo_trend32_align；f79_algo_trend32_oppose | 旧列量个股订单附近价格趋势的算法加权命中；本族加入昨收至今开这一隔夜区间及外部指数共同状态。 |
| FAM-MKTOPEN-REGIME-001 | f76_algo_trend8_align；f78_algo_trend32_align；f81_algo_recent_jump | 旧列描述单只股票内算法流与本股趋势/跳跃；本族是同一天所有股票共享的市场级开盘状态。 |
| FAM-PREV-CLOSE-001 | f92_algo_trade_direction_price_change_alignment；f89_algo_contiguous_path_efficiency | 既有列观察今日开盘五分钟内的成交与价格关系；本族使用前一日连续竞价末价至最终收盘的独立价格变化，不等于既有列改分母。 |
| FAM-PREV-LIMIT-001 | dm03_price_room；dm04_price_cap；f36_escalate_c；f37_complete_c | dm03/dm04是当日订单/盘口匹配逻辑，不能当作前日法定涨跌停状态；本族增加历史制度约束背景。沪市没有对应dm03/dm04列。 |
| FAM-PREV-PATH-001 | f78_algo_trend32_align；f79_algo_trend32_oppose；f89_algo_contiguous_path_efficiency；f90_algo_max_drawdown_strength；f135_algo_max_runup_strength | 既有量只描述当日09:30至09:35内的秒级价格背景并与算法证据关联；本族添加截至前日的独立价格路径。历史窗口变体不另建族。 报告列名格式核对：f78_algo_trend8 → f78_algo_trend32_align；f79_algo_trend8 → f79_algo_trend32_oppose。 |
| FAM-PREVPATH-SHAPE-001 | f76_algo_trend8_align；f78_algo_trend32_align | 旧列是今日 09:30–09:35 的短趋势与算法流关系；本族完全使用 T-1 及更早的价格路径。 |
| FAM-PROGRESS-CAP-001 | f54_algo_union_strength；f72_algo_aggressive；f73_algo_depth_consuming；f37_complete_c | 旧列测算法痕迹和窗口内完成特征；本族新增历史正常容量分母，不使用当日收盘后的总成交额。 |
| FAM-PROGRESS-PACE-002 | f30_longrun_c；f31_hcrun_c；f37_complete_c；dm11_recent；dm12_persistent | 旧因子测窗口内持续、近期或完成形态；本族把这种时间形态相对于该股历史正常成交曲线做进度解释。 |
| FAM-RESPONSE-REFILL-001 | f100_maker_depletion_refill；f123_algo_refill_100ms；f124_algo_refill_500ms；f125_algo_refill_1000ms；f132_refill_minus_withdrawal；f95_algo_trade_count_impact_illiquidity；f90_algo_max_drawdown_strength | 旧f123–125是算法被动新单与其提交前冲击的匹配证据、按订单数归一；本族统计全体对手盘在固定价区间的净股数供给，并相对实际耗尽量衡量。若实现仅把f125的1000ms换成10秒而未增加全体对手盘净数量恢复，则只能作为旧族窗口变体。 |
| FAM-RESPONSE-RETENTION-001 | f95_algo_trade_count_impact_illiquidity；f90_algo_max_drawdown_strength；f135_algo_max_runup_strength；f121_cancel_impact_signed_250ms；f44_deplete_c；f45_spread_nar_c；f45_spread_wid_c；f46_imbflip_c；f81_algo_recent_jump | 报告a：最近的是即时冲击、整段路径回撤和撤单后250ms响应；本族以已完成主动压力事件为锚，比较同一次价格位移的保留，分离初始推动与随后回吐。不是把已有整窗最大回撤改名。<br>报告b：旧列包含局部盘口响应模板；本族以整段算法流造成的价格位移和回撤为对象，并严格截断在 09:35 前。 |
| FAM-RESPONSE-SLOPE-001 | f95_algo_trade_count_impact_illiquidity；f92_algo_trade_direction_price_change_alignment；f70_algo_tradeflow8_align；f71_algo_tradeflow8_oppose；f90_algo_max_drawdown_strength | f95是即时成交冲击状态乘算法强度，f92是相邻成交价向一致性；这里改为金额口径的多箱斜率并剔除同业共同价格移动。若实际实现仅将f95换分母或改10秒窗口，则属于旧因子的变体，不能按本族声称新增响应机制。 |
| FAM-VOL-LIMITROOM-001 | dm03_price_room；dm04_price_cap；f80_algo_short_volatility；f94_algo_detected_jump_path_share；f93_algo_spread_normalized_realized_volatility | 最近的深市dm03/dm04用于提交订单的价格空间/匹配约束，不是个股到交易所当日涨跌停的剩余收益空间；沪市参照depth族没有dm03/dm04。原波动状态也未独立给出当日边界。 |
| FAM-VOL-REGIME-001 | f80_algo_short_volatility；f81_algo_recent_jump；f47_voljump_c；f93_algo_spread_normalized_realized_volatility | 旧列只描述算法事件附近和当日开盘五分钟内的短波动；本族增加 T-1 以前的波动基准，并把今日开盘波动表示成相对异常程度。 |
| FAM-VOL-STATE-001 | f80_algo_short_volatility；f87_algo_return_excess_kurtosis；f88_algo_realized_semivariance_balance；f93_algo_spread_normalized_realized_volatility；f94_algo_detected_jump_path_share | 旧库已经包含短期波动、峰度、半方差和跳跃状态，且不少状态乘了算法强度；本族明确释放未乘算法强度的状态，并增加T−1以前的同股常态基准。单纯更换采样网格或价差分母不是新信息，不另拆族。 |
| FAM-XDAY-PERSIST-001 | f54_algo_union_strength；f55_algo_family_breadth；f30_longrun_c | 现有列只看今日开盘五分钟；本族把相同算法输出跨交易日串联。 |
| FAM-XDAY-RETENTION-002 | f76_algo_trend8_align；f78_algo_trend32_align；f81_algo_recent_jump | 旧列只测当日窗口内趋势和跳跃；本族使用历史交易日窗口之后的已实现留存作为股票级先验。 |
