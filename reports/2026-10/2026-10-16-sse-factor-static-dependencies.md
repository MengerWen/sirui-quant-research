# 沪市356列静态依赖清单

本清单逐列记录原定义的分子、委托域、实际分母与权重。CSV恰好356个唯一列：旧库284、方向撤单相位48、深度匹配24。只做本地源码读取、注册表展开与覆盖检查，未取数、未计算股票因子、未填实测误差或最终保留决定。误差可否界定、是否仍保留原定义，由后续实证材料判断。

研究依据为当前v5注册表及其实际消费者；10/07、10/08和10/15报告只用于定位，相关断言均回查源码。源码基准为`be8bb2a0e9772fc12f628c1c6f1a311b3569cec9`，后续本任务诊断入口没有修改所列生产公式。原文件字节和已发布Git对象身份见[校验清单](2026-10-16-sse-factor-error-evidence/static-dependencies-validation.json)。

|符号|范围|
|---|---|
|Z|零成交即撤且完全没有发布消息的委托；影响原始新委托域，部分配对/邻接还影响分子|
|R_Q|带成交但隐藏即时撤余，使原始Q只能得下界；不能普遍用可见成交量替代|
|R_C|隐藏撤单事件；与R_Q区分，分别检查事件是否消失和量的分母是否改变|
|P_price/P_type|纯成交订单的原始限价/类型未知；分别追价格运算和类型分支|
|U_repr|本方最优U与定价后挂单L的表示差异；还包括发布挂单/残量未必能证明原始L类型的资格问题|
|T_origin|源提交时刻资格；残量A时间晚于首成交等例外不能直接认证提交时刻。与消息轴距离/κ定标不同|

Q_equity、事件距离合同及沪市参数定标独立验收，不计入上述信息缺失源。CSV中的“来源”列同时写输入字段和缺失源，`direct_source/upstream_source`给代码位置；空的隐藏源集合表示该局部公式不直接读取这些属性，不等于上层权重和委托域已认证。

**实际消费者中需要区分的合同**

1. 旧库计数方向投影通常为`Σside s_i/N`，两方向共用全部有效新委托N。`count_eligible_pre`仅要求正订单ID与正Q，价格和类型未知不应静默删出原域。见[formal_aggregation.py:466](../../因子/algobench/src/algobench/formal_aggregation.py#L466)、[event_prestate.py:1003](../../因子/algobench/src/algobench/event_prestate.py#L1003)。
2. f131/p34为联合可观测域中的`(maker-taker)/(maker+taker)`；f132/p35为`(refill-withdraw)/(refill+withdraw)`且另有`joint_recovery_count/N>=0.8`发布门；f133/p36为本方向压力/双向总压力。三者均须按实际比值审查。f103/p06的v5两方向均为`min(buy活动,sell活动)/N`，没有旧版2倍系数。见[algorithm_purpose_factors.py:542](../../因子/algobench/src/algobench/algorithm_purpose_factors.py#L542)。
3. f91/f92的价格链为：`build_window_states_v2`取`causal_quote_rows`→每`event_pos`保留第一腿→`trade_bid.price_tick`→`_actions_before`读取`book.orders[bid_id].price_i`。加速路径同样由`order_price[bslot]`填`action_price`，再导出为`price_tick`；`order_price`在新委托入书时设置，U采用本方最优有效价。这是买单在书中的有效委托价，不是`canonical trade.price_tick`。正价过滤及P_price/P_type都可能改变z06/z07；当前SSE执行还把`trade_price_concentration`设为false，f91不出值。见[formal_window_states_v2.py:28](../../因子/algobench/src/algobench/formal_window_states_v2.py#L28)、[formal_open5m_observation.py:32](../../因子/algobench/src/algobench/formal_open5m_observation.py#L32)、[event_prestate.py:902](../../因子/algobench/src/algobench/event_prestate.py#L902)、[event_prestate_accel.py:990](../../因子/algobench/src/algobench/event_prestate_accel.py#L990)；[event_prestate_accel.py:1192](../../因子/algobench/src/algobench/event_prestate_accel.py#L1192)、[event_prestate_accel.py:1506](../../因子/algobench/src/algobench/event_prestate_accel.py#L1506)、[formal_engine.py:3114](../../因子/algobench/src/algobench/formal_engine.py#L3114)。
4. x17/f25的成交档数反而来自`lifecycle.trade_events[*].price_tick`，它在生命周期回放中保存实际trade行价格。其档数本身不直接依赖隐藏限价，但marketability和execution_speed仍分别有P_price/P_type及R_Q上游。见[formal_scorers.py:1210](../../因子/algobench/src/algobench/formal_scorers.py#L1210)、[formal_lifecycle.py:328](../../因子/algobench/src/algobench/formal_lifecycle.py#L328)。
5. 相位事件表只纳入年龄`[1s,10s)`的合格撤单，事件等权。cph04在方向运行入口实际为`event_numerator/(N_side²*kernel_normalizer)`，N_side是该方向合格生命周期委托数；其他相位列按事件对/跨周期对/跨订单对或奇偶周期概率归一。已确认为年龄0的隐藏即撤不进这个分子；只有证明所删Z订单无域内撤单贡献且其余资格不变，才可单独分析N_side²缩放。若删除订单、撤单事件或原时刻变化也改变域内事件，分子须共同分析，不能只用分母变化推出完整误差界。见[cancel_phase_factors.py:68](../../因子/algobench/src/algobench/cancel_phase_factors.py#L68)、[cancel_phase_panel.py:23](../../因子/algobench/src/algobench/cancel_phase_panel.py#L23)、[cancel_phase_factors.py:287](../../因子/algobench/src/algobench/cancel_phase_factors.py#L287)。
6. U在入书时按同侧最优价定价，`_action_level_price`、marketability、近触价均有U分支。在完整有效BBO下，部分U→同价L运算可以相同；价格候选门却对`new_kind==U`或新旧类型不同走特殊通道，F40又仅纳入L。不能把类型替换整体视作无影响。`SSEReconstruction.original_type`只在有额外证据或挂单价格越过全部初始成交价等条件下认证L；不能把所有公开A记录一律认证为原L。见[event_prestate.py:994](../../因子/algobench/src/algobench/event_prestate.py#L994)、[formal_candidate_gates.py:210](../../因子/algobench/src/algobench/formal_candidate_gates.py#L210)、[formal_structural_calibration.py:775](../../因子/algobench/src/algobench/formal_structural_calibration.py#L775)、[sse_reconstruction.py:104](../../因子/algobench/src/algobench/sse_reconstruction.py#L104)。
7. z10/z11与1s路径读取的是代码中的事件前态。主动限价单先入书再成交时，某些行会出现交叉/锁价；z11还把该行用于到下一事件的时间区间。直接换成原生严格盘口可能改变原统计对象，必须单列检查，不将其算作时钟压缩。见[formal_open5m_observation.py:32](../../因子/algobench/src/algobench/formal_open5m_observation.py#L32)、[formal_window_states_v2.py:28](../../因子/algobench/src/algobench/formal_window_states_v2.py#L28)。
8. 代码读取未知字段不等于输出必然变化。x16的`Q*execution_speed`与速度分母Q可代数抵消；x06/x15及f06在进场成交使marketability=1时有饱和或零值分支；U按同侧BBO定价后的同价L也可能局部等价。F40的L资格与Q须联立审查。CSV以`invariance_notes`单列这些候选不变量及待证明范围，避免把字段读取当作独立扰动证明。深度匹配的A硬资格已由实际SSE原语用初始成交/原生A识别，dm01/02/05/06/07/08/11/12不一概添加未知限价/类型源；dm03/04/09/10的R2/B1另有原价资格。见[sse_reconstruction.py:333](../../因子/algobench/src/algobench/sse_reconstruction.py#L333)、[formal_scorers.py:3172](../../因子/algobench/src/algobench/formal_scorers.py#L3172)、[formal_scorers.py:1168](../../因子/algobench/src/algobench/formal_scorers.py#L1168)。

**63成员权重的逐族证据**

v5先对每族原成员取max，再跨L/P/C/R取max；f55另取四族均值、f56/f57取第二/第三大族分。f02与f04的3s扩展是正式基础列，但没有进入这63个共识成员。见[formal_proxy_bank.py:249](../../因子/algobench/src/algobench/formal_proxy_bank.py#L249)；[formal_consensus.py:36](../../因子/algobench/src/algobench/formal_consensus.py#L36)。

下表列明：若新的union只接纳在原委托域可以全域认证的原评分族，哪些组不能无条件纳入。这里判断输入是否可唯一认证，不替代“误差可界定仍保留”的后续决定。按认证子集重建union会改变权重，须把原union的误差界与新定义分开记录。

|族/依赖组|原成员|原评分不能无条件认证的具体分支|一手源码|
|---|---|---|---|
|L/cancel_urgency|`f03_curg_hybrid_c`|撤单增量q/Q；R_C删除事件、R_Q改变Q|[formal_cancel_primitives.py:65](../../因子/algobench/src/algobench/formal_cancel_primitives.py#L65)|
|L/fast_cancel_1s|`f04_fastcancel_1s_c`|1s墙钟核仍计年龄0撤余；R_C、R_Q|[formal_cancel_primitives.py:65](../../因子/algobench/src/algobench/formal_cancel_primitives.py#L65)|
|L/cancel_fleet|`f05_fleet_c`|q/Q再乘q/撤前余量；R_C、R_Q|[formal_cancel_primitives.py:65](../../因子/algobench/src/algobench/formal_cancel_primitives.py#L65)|
|L/touch_cancel_fleet|`f06_touchfleet_c`|源码继承f05及有效价，但纯进场成交m=1可使贡献恒0、U→同价L可局部等价；这组的完整可行集不变量待证明，不能由字段读取直接否决|[formal_scorers.py:308](../../因子/algobench/src/algobench/formal_scorers.py#L308)|
|L/partial_fill_exit|`f07_pfexit_c`|最后成交后余量作分母；R_C、R_Q|[formal_cancel_primitives.py:65](../../因子/algobench/src/algobench/formal_cancel_primitives.py#L65)|
|P/repost_variants|`f10_repost_cf_c`、`f10_repost_rf_c`、`f10_repost_both_c`|cf/rf/both输入次序集合不同；新Q/撤量、价格类型门及local-best竞争|[formal_scorers.py:530](../../因子/algobench/src/algobench/formal_scorers.py#L530)；[formal_pairing.py:2024](../../因子/algobench/src/algobench/formal_pairing.py#L2024)|
|P/urgent_repost|`f11_urgentrep_c`|继承重挂边，再乘旧委托年龄核|[formal_scorers.py:539](../../因子/algobench/src/algobench/formal_scorers.py#L539)|
|P/residual_repost|`f12_residrep_c`|新Q/撤前余量的10%门及数量核|[formal_pairing.py:2024](../../因子/algobench/src/algobench/formal_pairing.py#L2024)|
|P/refresh|`f13_refresh_c`|有向改价绝对值核；残量配对资格|[formal_scorers.py:566](../../因子/algobench/src/algobench/formal_scorers.py#L566)|
|P/price_action|`f14_pricesave_c`、`f15_aggrep_c`|分别对节约/主动价差正部饱和|[formal_scorers.py:4951](../../因子/algobench/src/algobench/formal_scorers.py#L4951)|
|P/priority_components|`f16_queueimp_same_c`、`f16_priceprio_c`、`f16_frontkeep_c`、`f16_priorityworse_c`|四分量独立使用Δp及旧/新qty_ahead；候选仍有价格类型门|[formal_scorers.py:628](../../因子/algobench/src/algobench/formal_scorers.py#L628)|
|P/cancel_to_market|`f19_c2mkt_c`|残量边、marketability、成交q/Q时间加权速度|[formal_scorers.py:820](../../因子/algobench/src/algobench/formal_scorers.py#L820)|
|P/reverse_cycle|`f51_revcycle_c`|BBO/撤量年龄/配对/价格或队列/状态响应五项|[formal_scorers.py:1573](../../因子/algobench/src/algobench/formal_scorers.py#L1573)|
|C/burst_sequence|`f26_aggburst_c`、`f27_childseq_c`|R_Q直接改变log(Q)稳定性、完成率及recent_trade_qty/Q；Z不直接成为主动成交簇节点|[formal_chains.py:382](../../因子/algobench/src/algobench/formal_chains.py#L382)|
|C/liquidity_switch|`f28_liqswitch_c`|配对图外再读marketability路径和根Q完成率|[formal_scorers.py:1284](../../因子/algobench/src/algobench/formal_scorers.py#L1284)|
|C/run_structure|`f29_softrun_c`、`f30_longrun_c`、`f31_hcrun_c`|入射边和、简单路径GM、最弱边tau门三种归约；继承配对图R_C/R_Q/价格类型|[formal_scorers.py:1317](../../因子/algobench/src/algobench/formal_scorers.py#L1317)；[formal_simple_paths.py:58](../../因子/algobench/src/algobench/formal_simple_paths.py#L58)|
|C/reprice|`f32_reprice_c`|非零改价占比、方向一致性和幅度|[formal_scorers.py:1387](../../因子/algobench/src/algobench/formal_scorers.py#L1387)|
|C/bbo_follow|`f33_bbofollow_c`|委托价位移减BBO位移的残差|[formal_scorers.py:1423](../../因子/algobench/src/algobench/formal_scorers.py#L1423)|
|C/queue_optimize|`f34_queueopt_c`|链数量守恒乘排队改善均值|[formal_scorers.py:882](../../因子/algobench/src/algobench/formal_scorers.py#L882)|
|C/cost_save|`f35_costsave_c`|根Q完成率、数量守恒、节约价差|[formal_scorers.py:1444](../../因子/algobench/src/algobench/formal_scorers.py#L1444)|
|C/escalate|`f36_escalate_c`|主动改价和marketability提升取max|[formal_scorers.py:1462](../../因子/algobench/src/algobench/formal_scorers.py#L1462)|
|C/completion|`f37_complete_c`|链成交量/根节点原Q总量|[formal_scorers.py:1496](../../因子/algobench/src/algobench/formal_scorers.py#L1496)|
|C/adaptive|`f38_adaptive_c`|边最佳因果响应的链均值|[formal_scorers.py:6266](../../因子/algobench/src/algobench/formal_scorers.py#L6266)|
|C/iceberg_refill|`f40_iceberg_c`|episode和新单只纳入L；类型资格/原价影响候选。Q敏感须与L资格联立，不能独立扰动未知类型与Q|[formal_structural_calibration.py:746](../../因子/algobench/src/algobench/formal_structural_calibration.py#L746)；[formal_f40_stages.py:571](../../因子/algobench/src/algobench/formal_f40_stages.py#L571)|
|C/reactive|`f41_reactive_c`|状态响应再乘提交间隔CV/(1+CV)|[formal_scorers.py:1542](../../因子/algobench/src/algobench/formal_scorers.py#L1542)|
|R/best_quote_response|`f42_bq_own_c`、`f42_bq_opp_c`、`f42_bq_own_eventmatch_c`、`f42_bq_opp_eventmatch_c`、`f42_bq_own_targetrepair_c`、`f42_bq_opp_targetrepair_c`|own/opp经典匹配、事件动作及目标修复六成员；有效价与残量动作资格|[formal_scorers.py:967](../../因子/algobench/src/algobench/formal_scorers.py#L967)；[formal_response_templates.py:2846](../../因子/algobench/src/algobench/formal_response_templates.py#L2846)|
|R/queue_dilution|`f43_qdformal_c`、`f43_qdformal_eventmatch_c`|旧单存活且被动；触发单排前资格、replacement队列改善|[formal_scorers.py:935](../../因子/algobench/src/algobench/formal_scorers.py#L935)；[formal_response_templates.py:2846](../../因子/algobench/src/algobench/formal_response_templates.py#L2846)|
|R/depletion|`f44_deplete_c`、`f44_deplete_eventmatch_c`|触发量来自成交/深度，但主动/退让动作仍依赖原价格和数量|[formal_scorers.py:1018](../../因子/algobench/src/algobench/formal_scorers.py#L1018)；[formal_response_templates.py:1060](../../因子/algobench/src/algobench/formal_response_templates.py#L1060)|
|R/spread_response|`f45_spread_nar_c`、`f45_spread_wid_c`、`f45_spread_nar_eventmatch_c`、`f45_spread_wid_eventmatch_c`|窄/宽对应不同主动或退让profile；撤量/重挂动作流可能缺失|[formal_scorers.py:1038](../../因子/algobench/src/algobench/formal_scorers.py#L1038)；[formal_response_templates.py:1060](../../因子/algobench/src/algobench/formal_response_templates.py#L1060)|
|R/imbalance_flip|`f46_imbflip_c`、`f46_imbflip_eventmatch_c`|对齐用追价，反向用退让；价格类型、撤前余量、新Q|[formal_scorers.py:1054](../../因子/algobench/src/algobench/formal_scorers.py#L1054)；[formal_response_templates.py:1060](../../因子/algobench/src/algobench/formal_response_templates.py#L1060)|
|R/volatility_jump|`f47_voljump_c`、`f47_voljump_eventmatch_c`、`f81_algo_recent_jump_eventmatch_c`|旧版波动响应、eventmatch波动、recent-jump三成员均消费真实动作|[formal_scorers.py:1078](../../因子/algobench/src/algobench/formal_scorers.py#L1078)；[formal_scorers.py:729](../../因子/algobench/src/algobench/formal_scorers.py#L729)|
|R/ofi_state|`f66_algo_ofi8_align_eventmatch_c`、`f67_algo_ofi8_oppose_eventmatch_c`、`f68_algo_ofi32_align_eventmatch_c`、`f69_algo_ofi32_oppose_eventmatch_c`|8/32步且align/oppose四种事件；对应active_priority或retreat动作|[formal_response_templates.py:170](../../因子/algobench/src/algobench/formal_response_templates.py#L170)；[formal_response_templates.py:1060](../../因子/algobench/src/algobench/formal_response_templates.py#L1060)|
|R/tradeflow_state|`f70_algo_tradeflow8_align_eventmatch_c`、`f71_algo_tradeflow8_oppose_eventmatch_c`|8步成交方向状态增量；active_priority/retreat动作|[formal_response_templates.py:174](../../因子/algobench/src/algobench/formal_response_templates.py#L174)；[formal_response_templates.py:1060](../../因子/algobench/src/algobench/formal_response_templates.py#L1060)|
|R/trend_state|`f76_algo_trend8_align_eventmatch_c`、`f77_algo_trend8_oppose_eventmatch_c`、`f78_algo_trend32_align_eventmatch_c`、`f79_algo_trend32_oppose_eventmatch_c`|8/32步微价格趋势增量；chase/retreat动作|[formal_response_templates.py:176](../../因子/algobench/src/algobench/formal_response_templates.py#L176)；[formal_response_templates.py:1060](../../因子/algobench/src/algobench/formal_response_templates.py#L1060)|

每个依赖组均已回到成员公式或共享的实际消费函数；同组内部的不同价格方向、响应predicate/profile、数量口径、路径归约与次序门已写入CSV各行。上述全域认证要求下，L/P/C/R没有可以整体直接认证的族；这不表示每个股票日、每个可见订单上的每个成员都不可认证。

**交付检查与边界**

注册列集合与当前v5完全相同；相位按注册周期/核与双方向展开；深度按12定义×双方向展开。主要公式、分母、权重、源位置字段均非空。检查只涉及清单结构和源码引用，不宣称业务数值或误差已经验收。公式中的`eps/sat/GM`沿用消费者语义，精确边界及缺失处理以所引源码为准。

CSV与27个源码文件的SHA-256、已发布Git对象及注册表身份保存在上述校验清单。源码SHA-256对应本机实际读取字节，跨平台核对使用Git对象身份；CSV保留原始UTF-8 BOM与换行字节。注册表SHA-256为`47218f858d1f67121177aefbd56b74a7979203369434dbc914f4afdb4a182058`。
