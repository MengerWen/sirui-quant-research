# 沪市因子逻辑分类：单值构造修订稿

执行日期：2026-10-20（Asia/Shanghai）。覆盖143个逻辑因子、167张卡片、356列。分类按设计行为和单值构造；主分类采用union方案A，方案B单列。源码、冻结参数、已登记定义和停用状态均未修改。

## 新旧分类对照

上一轮基线为fd84659a。本轮取消“区间/集合也算第3类”的判据，已决定的自动撤单、Qv和首消息时刻直接采用。表内逻辑因子按同一ID所有变体的最高类别计一次；列按实际方向/变体计，因此两种计数不必同比例。

|类别|上一轮逻辑数|A逻辑数|B逻辑数|上一轮列数|A列数|B列数|A/B卡数|
|---|---|---|---|---|---|---|---|
|1 不受影响|0|6|6|6|46|46|12/12|
|2 口径受影响、行为不变|2|16|16|4|40|40|17/17|
|3 构造改变、原行为可单值回答|107|107|34|262|242|102|124/51|
|4 改为相近行为，待裁定|34|12|85|84|24|164|12/85|
|5 核心不可见、无合理改法，待裁定|0|2|2|0|4|4|2/2|

逻辑数各方案合计143，列数356，卡数167。6个用途恒零方向仍归1；这些逻辑ID的另一方向可能归3/4。第5类的4列是已停用dm03/dm04，表中保留其身份，不承诺输出原因子值。

各类变动的主要原因如下。数量统计仅是报告清单核对，不涉及因子数值计算。

|新类别|归类原因|主要对象|
|---|---|---|
|1|相位所需信息公开，Z/R年龄0本不在[1s,10s)带；保留原恒零方向。|cph01/02/03/05/06/07；6个用途恒零方向|
|2|Qv、主动C、t0已定，撤销原Q和提交端点区间；dm08相邻域为已定可见经济订单域。|f02–05、f07、f26/27、cph04、dm01/02/05–08/11/12|
|3|显示报价维护的A域符合原意；即时完成ahead=0；实际执行方式/公开状态可给单值，改源码资格约定。|f13、f16部分、f19、f33/34/36、f40、f42–47、f99/100/104、f132及上层A|
|4|实际执行代理改变愿付报价问题；没有冻结核近饱和的现成证明。B还将这些代理影响传到上层。|f14/15、f16 priceprio、f32/35/51、主动/追价精确模板；B上层|
|5|规则界不能区分原价本可触及第二档还是价格封顶一档；实际结果代理抹掉核心反事实。|dm03、dm04|

|上一轮→A（列）|列数|
|---|---|
|1→1|6|
|2→2|4|
|3→1|40|
|3→2|34|
|3→3|178|
|3→4|6|
|3→5|4|
|4→2|2|
|4→3|64|
|4→4|18|

逐列及逐卡的新旧类别、变动理由、A/B类别和实测状态见同名CSV；列映射同时保留v5 recommended_class背景字段。v5的秩相关和相对差未参与本轮归类。

## 需要用户裁定的事项

以下均为建议，未启用。已决定的Z/R、Qv、首消息t0和f91真实成交价设计对象不再列为待确认事项。

### 全部第4、5类主分类

|卡片 / 逻辑变体|A类|原问题|单值新问题或无合理改法|主要差别/理由|
|---|---|---|---|---|
|LC012 f14 全部注册变体|4|识别买单降价或卖单提价以节约潜在执行成本。|建议新因子S_save_exec：A replacement用原pA；纯T用最深成交价pX，Gx=side·(pX-p_old)，沿原L(-p)与sat((-Gx)+;c_price)重匹配、归约。纯T保留，价格标明为实际执行价，不填成原限价。|原问题：愿意牺牲速度，调整愿付/愿售价；新问题：实际执行或显示报价取得了多大价格改善。市场本身移动也可产生后者。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 同一成交可对应不同原限价，甚至原退价方向不同；目前不能证明差异只在已饱和尾部。|
|LC013 f15 全部注册变体|4|识别买单提价或卖单降价以提高成交概率。|建议S_chase_exec：A用pA，纯T用pX，Gx=side·(pX-p_old)，按原L(-p)×sat(Gx+;c_price)和原匹配归约；保留实际扫档数作执行深度核验，不把扫档数冒充愿付价。|原问题：为成交愿把报价推远多少；新问题：已执行到多激进的价位。两者相关，但未执行的价格容忍度不同。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 存在pX=p_old而原限价显著更激进的合法情形，故当前没有统一接近饱和的证明；保守归4。|
|LC015 f16 价格优先改善|4|识别通过提高报价优先级换取成交机会的幅度。|建议S_priceprio_exec：A用pA，纯T用pX，Gx=side·(pX-p_old)，原L(-p)·sat(Gx+;c_price)给单值；即时终点ahead=0但该价格幅度分量不依赖队列。|原问题是设定报价提高多少价格优先；新问题是已实际付出多少追价代价。ahead=0能说明执行优先高，不给出原限价幅度。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 原c_price饱和核的下界并不全域接近1，因此保守4；不因共享primitives读队列就说价格分量需要原ahead。|
|LC019 f51 全部注册变体|4|识别近盘口、非机械撤单、合理替代、成本或队列改善、状态响应五环齐全的主动改挂闭环。|S_cycle_obs：旧被撤显示报价用pA，新增A用pA、纯T用pX，沿原两端BBO近触核得k_bbo；cancel_evidence按主动撤单比例与t0→C核的原GM；pair=P_pair。cost_exec=sat(∣side·(p_new_obs-p_oldA)∣;c_price)，queue沿原改善核且即时完成ahead=0，cost_or_queue=1-(1-cost_exec)·(1-queue)。response用R_obs；边分数=GM(k_bbo,cancel_evidence,pair,cost_or_queue,response)，再按原匹配/连通分量归约。保留全部五环与纯T，不增加未定义环。|原问题含交易者设定价格的成本/优先取舍；新问题要求公开可证实的五环闭环，不计未执行报价的额外让步。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 有些纯T队列环可精确还原，但不足以保证原五环GM中的价格/响应强度；保守4而非用区间凑3。|
|LC026 f32 全部注册变体|4|识别链上持续、方向一致且有幅度的重新定价。|新因子S_reprice_exec用A的pA、纯T的pX计算逐边Gx；沿原非零比例、方向一致性、平均绝对价差、链质量和长度核重建单值链。|原问题：报价策略持续如何调整；新问题：实际显示或执行价格沿何方向变化，未成交的价格容忍度不在其中。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 原价未知可改变符号、零改价比例和链的方向一致性，单靠幅度核接近饱和也修不好这些硬结构量。|
|LC029 f35 全部注册变体|4|识别在数量守恒并完成任务的链条中持续节约报价成本。|S_saving_exec沿P_pair图，用A/pX的实际有向节约差、Qv守恒及完成率，保持原方向一致性和节约核。|原问题：愿牺牲速度换更优报价；新问题：可见任务最终在更好价格完成。市场移动可能解释改善。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 原报价方向与总节约量均可不识别，不能用末端成交价自动还原其意图。|
|LC053 f81 全部注册变体|4|识别最近相邻微价格跳动的先行状态变化后，真实动作是否形成aligned=chase / opposed=retreat响应；精确模板原意由代码推断。|S_81_exec：保留最近相邻微价格跳动的严格先行触发与原old_or_new ownership，不增加8事件窗口。A用pA、纯T用pX计算Gx；aligned用K(Gx+)的实际追价，opposed用主动C的qc/rem或K((-Gx)+)的实际显示/执行退价，按原动作profile、pair/事件核和max归约。纯T保留为实际执行响应；它并非显示撤退，也不是未执行愿付价。|原精确模板原意由代码推断，缺少文字确认其max是否只关注交易方式；保守按含报价激进幅度解释。新问题是已实现的方向响应强度。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 aligned chase与opposed retreat都读取有向原价变化；实际跳动与成交不能唯一确定未执行的愿付报价变化方向/幅度。原精确模板只有代码原意证据，保守采用实际执行响应代理归4。|
|LC054 f66 全部注册变体|4|识别8事件OFI的先行状态变化后，真实动作是否形成active_priority响应；精确模板原意由代码推断。|S_66_exec：保留8事件OFI原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。|原精确模板原意由代码推断，缺少文字确认其max是否只关注交易方式；保守按含报价激进幅度解释。新问题是已实现的方向响应强度。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 active_gain可确定不代表max(active_gain,chase)确定；一般active_gain<1，且没有所有纯T的chase均已接近饱和的证据。|
|LC056 f68 全部注册变体|4|识别32事件OFI的先行状态变化后，真实动作是否形成active_priority响应；精确模板原意由代码推断。|S_68_exec：保留32事件OFI原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。|原精确模板原意由代码推断，缺少文字确认其max是否只关注交易方式；保守按含报价激进幅度解释。新问题是已实现的方向响应强度。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 active_gain可确定不代表max(active_gain,chase)确定；一般active_gain<1，且没有所有纯T的chase均已接近饱和的证据。|
|LC058 f70 全部注册变体|4|识别8事件主动成交方向流的先行状态变化后，真实动作是否形成active_priority响应；精确模板原意由代码推断。|S_70_exec：保留8事件成交流原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。|原精确模板原意由代码推断，缺少文字确认其max是否只关注交易方式；保守按含报价激进幅度解释。新问题是已实现的方向响应强度。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 active_gain可确定不代表max(active_gain,chase)确定；一般active_gain<1，且没有所有纯T的chase均已接近饱和的证据。|
|LC060 f76 全部注册变体|4|识别8事件微价格趋势的先行状态变化后，真实动作是否形成chase响应；精确模板原意由代码推断。|S_76_exec：保留8事件微价格趋势原触发与new ownership；A用pA、纯T用pX，Gx=side·(p_new_obs-p_oldA)，chase=K(Gx+)；乘原pair和事件核并按原动作max归约。该模板是chase-only，Mnew=1/ahead=0不额外加进原profile，也不能据此把chase写1。|原chase-only精确模板原意由代码推断，保守理解为原报价有向追价幅度；新问题是实际显示/执行到的追价幅度。纯T原愿付上限可能更远，经济含义相近但不相同。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 该精确模板只有chase价格幅度通道，没有active_gain可支配未知原价。最深成交价和扫档确定实际执行深度，但不能恢复未执行的愿付上限；没有冻结核近饱和证据，保守4。|
|LC062 f78 全部注册变体|4|识别32事件微价格趋势的先行状态变化后，真实动作是否形成chase响应；精确模板原意由代码推断。|S_78_exec：保留32事件微价格趋势原触发与new ownership；A用pA、纯T用pX，Gx=side·(p_new_obs-p_oldA)，chase=K(Gx+)；乘原pair和事件核并按原动作max归约。该模板是chase-only，Mnew=1/ahead=0不额外加进原profile，也不能据此把chase写1。|原chase-only精确模板原意由代码推断，保守理解为原报价有向追价幅度；新问题是实际显示/执行到的追价幅度。纯T原愿付上限可能更远，经济含义相近但不相同。 原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 该精确模板只有chase价格幅度通道，没有active_gain可支配未知原价。最深成交价和扫档确定实际执行深度，但不能恢复未执行的愿付上限；没有冻结核近饱和证据，保守4。|
|LC158 dm03 全部注册变体|5|区分数量止于一档、但交易者价格本允许进入第二档的委托。|不提出伪还原单值。现有停用状态继续；若接口强制数值，只能将停用占位与因子值分开，不能把恒0命名为原因子。|没有同义的合理改法。把它改成实际成交第二档会与一档数量匹配条件脱离；A子域通常不保留其核心已全成的一档样本，也不能替代这个反事实区别。 核心是未被执行揭示的反事实原价边界；只给规则界不能还原，实际成交代理不能保留该区分，建议继续停用。 两个合法原限价/类型可产生同一公开T，目标谓词相反；规则界或未知不是单值。因子核心就是未执行的价格意图，归5。|
|LC159 dm04 全部注册变体|5|区分原量匹配一档且价格本身封顶第一档的委托。|不提出伪还原单值。现有停用状态继续；若接口强制数值，只能将停用占位与因子值分开，不能把恒0命名为原因子。|没有同义的合理改法。把它改成实际成交第二档会与一档数量匹配条件脱离；A子域通常不保留其核心已全成的一档样本，也不能替代这个反事实区别。 核心是未被执行揭示的反事实原价边界；只给规则界不能还原，实际成交代理不能保留该区分，建议继续停用。 两个合法原限价/类型可产生同一公开T，目标谓词相反；规则界或未知不是单值。因子核心就是未执行的价格意图，归5。|

第4类建议保留纯T实际执行终点，不用A子样本回避最激进订单；这些代理属于方案B候选。第5类保持停用，不能为满足数值接口而给一个冒名的0。

### 第3/4类的语义分界

本轮采用设计文档中的行为解释。下表列出仍值得裁定的边界，并给出已采用的单值方案；不以尚未实测的稀少性或饱和性作理由。

|对象|本稿采用的解释与类|如采用另一研究问题|
|---|---|---|
|f16同价/前排保持|显示报价队列维护；无新A就没有新显示报价可维护，3。即时完成ahead=0的事实仍成立。|若要比较纯T未显示的原限价是否恰与旧价相同，这是另一个不可点识别的原价问题。|
|f16 priorityworse|已显示且仍等待的实际执行优先级变差；纯T即时完成不是更差等待位置，3。|若目标是原愿付价下降本身，用价格节约代理，4。|
|f36、f38/41、f42经典/eventmatch、f44–46及相关实际响应|按设计的交易方式升级/实际追退给R_obs单值；A改价、主动C缩量、纯T实际转主动，3。|若要求原max包含的未执行愿付价额外位移仍是目标核心，则该幅度按4处理；当前方案不声称旧max逐值相等。|
|f42 targetrepair、f13/33/40、f99/100/104、f132补量|实际显示目标报价、刷新/补量维护，A域就是行为域，3。|不把纯T的未显示假设限价当作已显示报价；这不属于待恢复的维护行为。|
|dm10|实际吃完一档、显示余量、100ms内主动撤余且无被动T，3。|若原始价格封顶p1的反事实标签不可删除，则公开停止/撤余只能是相近问题，备用4。|
|代码推断的active_priority/chase精确模板|未找到足够文字说明允许去掉原价格幅度核心；保守4。|先用E2查最深成交、扫档和真实冻结核饱和性；不套用更宽泛的R_obs解释直接升3。|

### 可计算的union：方案A与B

推荐A作为保守研究方案。A使用第1–3类原行为证据；B额外使用第4类“实际显示/执行”代理，扩大可观察算法执行证据。两者都是逐订单单值，均不是算法概率，也不承诺与旧63成员原始报价版本逐值相等。尚未选择部署方案或修改注册。

对每个订单i、每族F，F_A(i)=max(本表纳入A成员的公开单值s_m(i))；F_B(i)=max(纳入B成员的原行为单值或明确改问代理)。定义U_A=max(L_A,P_A,C_A,R_A)，U_B同理。成员按订单身份赋回分数后取max，不能对已除Nv的股票日列取max。没有该族行为证据的订单，该族分数为0；不能把一个应参与而未识别的隐藏原属性静默设0。候选、匹配、建链必须先按各卡资格重建。

- L族：A保留5项：f03_curg_hybrid_c、f04_fastcancel_1s_c、f05_fleet_c、f06_touchfleet_c、f07_pfexit_c。B保留5项，在A基础上增加：无。

- P族：A保留10项：f10_repost_cf_c、f10_repost_rf_c、f10_repost_both_c、f11_urgentrep_c、f12_residrep_c、f13_refresh_c、f16_queueimp_same_c、f16_frontkeep_c、f16_priorityworse_c、f19_c2mkt_c。B保留14项，在A基础上增加：f14_pricesave_c（LC012的实际执行代理）、f15_aggrep_c（LC013的实际执行代理）、f16_priceprio_c（LC015的实际执行代理）、f51_revcycle_c（LC019的实际执行代理）。

- C族：A保留13项：f26_aggburst_c、f27_childseq_c、f28_liqswitch_c、f29_softrun_c、f30_longrun_c、f31_hcrun_c、f33_bbofollow_c、f34_queueopt_c、f36_escalate_c、f37_complete_c、f38_adaptive_c、f40_iceberg_c、f41_reactive_c。B保留15项，在A基础上增加：f32_reprice_c（LC026的实际执行代理）、f35_costsave_c（LC029的实际执行代理）。

- R族：A保留23项：f42_bq_own_c、f42_bq_opp_c、f42_bq_own_eventmatch_c、f42_bq_opp_eventmatch_c、f42_bq_own_targetrepair_c、f42_bq_opp_targetrepair_c、f43_qdformal_c、f43_qdformal_eventmatch_c、f44_deplete_c、f44_deplete_eventmatch_c、f45_spread_nar_c、f45_spread_wid_c、f45_spread_nar_eventmatch_c、f45_spread_wid_eventmatch_c、f46_imbflip_c、f46_imbflip_eventmatch_c、f47_voljump_c、f47_voljump_eventmatch_c、f67_algo_ofi8_oppose_eventmatch_c、f69_algo_ofi32_oppose_eventmatch_c、f71_algo_tradeflow8_oppose_eventmatch_c、f77_algo_trend8_oppose_eventmatch_c、f79_algo_trend32_oppose_eventmatch_c。B保留29项，在A基础上增加：f81_algo_recent_jump_eventmatch_c（LC053的实际执行代理）、f66_algo_ofi8_align_eventmatch_c（LC054的实际执行代理）、f68_algo_ofi32_align_eventmatch_c（LC056的实际执行代理）、f70_algo_tradeflow8_align_eventmatch_c（LC058的实际执行代理）、f76_algo_trend8_align_eventmatch_c（LC060的实际执行代理）、f78_algo_trend32_align_eventmatch_c（LC062的实际执行代理）。

A共51项（L/P/C/R=5/10/13/23）；B共63项（5/14/15/29）。四族在A、B都存在。f02、f04_3s原本不属于63成员，本轮两个方案都不额外加入；dm03/dm04也不是union成员。

f55仍可取四族分数均值，f56取四族第二强，f57取四族第三强；全部是四种机制的证据强弱，不是独立机制计数。A的f54–57建议3；B因混入改问代理，建议4。族内成员数不同不会使四族结构消失，但会改变证据灵敏度，未来按EU核对族/union赢家与上层贡献。

63成员逐项清单如下；“代理”表示使用对应第4类卡的新构造，名称仅作分析定位，未登记。

|族|成员|卡片|上轮类→本轮类|A|B|精确列名（buy / sell）|
|---|---|---|---|---|---|---|
|L|f03_curg_hybrid_c|LC001|3→2|保留|保留|f03_curg_hybrid_c__side_buy__den_all_orders__win_0930_0935 / f03_curg_hybrid_c__side_sell__den_all_orders__win_0930_0935|
|L|f04_fastcancel_1s_c|LC002|3→2|保留|保留|f04_fastcancel_1s_c__side_buy__den_all_orders__win_0930_0935 / f04_fastcancel_1s_c__side_sell__den_all_orders__win_0930_0935|
|L|f05_fleet_c|LC003|3→2|保留|保留|f05_fleet_c__side_buy__den_all_orders__win_0930_0935 / f05_fleet_c__side_sell__den_all_orders__win_0930_0935|
|L|f06_touchfleet_c|LC004|3→3|保留|保留|f06_touchfleet_c__side_buy__den_all_orders__win_0930_0935 / f06_touchfleet_c__side_sell__den_all_orders__win_0930_0935|
|L|f07_pfexit_c|LC005|2→2|保留|保留|f07_pfexit_c__side_buy__den_all_orders__win_0930_0935 / f07_pfexit_c__side_sell__den_all_orders__win_0930_0935|
|P|f10_repost_cf_c|LC006|3→3|保留|保留|f10_repost_cf_c__side_buy__den_all_orders__win_0930_0935 / f10_repost_cf_c__side_sell__den_all_orders__win_0930_0935|
|P|f10_repost_rf_c|LC007|3→3|保留|保留|f10_repost_rf_c__side_buy__den_all_orders__win_0930_0935 / f10_repost_rf_c__side_sell__den_all_orders__win_0930_0935|
|P|f10_repost_both_c|LC008|3→3|保留|保留|f10_repost_both_c__side_buy__den_all_orders__win_0930_0935 / f10_repost_both_c__side_sell__den_all_orders__win_0930_0935|
|P|f11_urgentrep_c|LC009|3→3|保留|保留|f11_urgentrep_c__side_buy__den_all_orders__win_0930_0935 / f11_urgentrep_c__side_sell__den_all_orders__win_0930_0935|
|P|f12_residrep_c|LC010|3→3|保留|保留|f12_residrep_c__side_buy__den_all_orders__win_0930_0935 / f12_residrep_c__side_sell__den_all_orders__win_0930_0935|
|P|f13_refresh_c|LC011|4→3|保留|保留|f13_refresh_c__side_buy__den_all_orders__win_0930_0935 / f13_refresh_c__side_sell__den_all_orders__win_0930_0935|
|P|f14_pricesave_c|LC012|4→4|排除|实际执行代理|f14_pricesave_c__side_buy__den_all_orders__win_0930_0935 / f14_pricesave_c__side_sell__den_all_orders__win_0930_0935|
|P|f15_aggrep_c|LC013|4→4|排除|实际执行代理|f15_aggrep_c__side_buy__den_all_orders__win_0930_0935 / f15_aggrep_c__side_sell__den_all_orders__win_0930_0935|
|P|f16_queueimp_same_c|LC014|3→3|保留|保留|f16_queueimp_same_c__side_buy__den_all_orders__win_0930_0935 / f16_queueimp_same_c__side_sell__den_all_orders__win_0930_0935|
|P|f16_priceprio_c|LC015|4→4|排除|实际执行代理|f16_priceprio_c__side_buy__den_all_orders__win_0930_0935 / f16_priceprio_c__side_sell__den_all_orders__win_0930_0935|
|P|f16_frontkeep_c|LC016|3→3|保留|保留|f16_frontkeep_c__side_buy__den_all_orders__win_0930_0935 / f16_frontkeep_c__side_sell__den_all_orders__win_0930_0935|
|P|f16_priorityworse_c|LC017|4→3|保留|保留|f16_priorityworse_c__side_buy__den_all_orders__win_0930_0935 / f16_priorityworse_c__side_sell__den_all_orders__win_0930_0935|
|P|f19_c2mkt_c|LC018|3→3|保留|保留|f19_c2mkt_c__side_buy__den_all_orders__win_0930_0935 / f19_c2mkt_c__side_sell__den_all_orders__win_0930_0935|
|P|f51_revcycle_c|LC019|4→4|排除|实际执行代理|f51_revcycle_c__side_buy__den_all_orders__win_0930_0935 / f51_revcycle_c__side_sell__den_all_orders__win_0930_0935|
|C|f26_aggburst_c|LC020|3→2|保留|保留|f26_aggburst_c__side_buy__den_all_orders__win_0930_0935 / f26_aggburst_c__side_sell__den_all_orders__win_0930_0935|
|C|f27_childseq_c|LC021|3→2|保留|保留|f27_childseq_c__side_buy__den_all_orders__win_0930_0935 / f27_childseq_c__side_sell__den_all_orders__win_0930_0935|
|C|f28_liqswitch_c|LC022|3→3|保留|保留|f28_liqswitch_c__side_buy__den_all_orders__win_0930_0935 / f28_liqswitch_c__side_sell__den_all_orders__win_0930_0935|
|C|f29_softrun_c|LC023|3→3|保留|保留|f29_softrun_c__side_buy__den_all_orders__win_0930_0935 / f29_softrun_c__side_sell__den_all_orders__win_0930_0935|
|C|f30_longrun_c|LC024|3→3|保留|保留|f30_longrun_c__side_buy__den_all_orders__win_0930_0935 / f30_longrun_c__side_sell__den_all_orders__win_0930_0935|
|C|f31_hcrun_c|LC025|3→3|保留|保留|f31_hcrun_c__side_buy__den_all_orders__win_0930_0935 / f31_hcrun_c__side_sell__den_all_orders__win_0930_0935|
|C|f32_reprice_c|LC026|4→4|排除|实际执行代理|f32_reprice_c__side_buy__den_all_orders__win_0930_0935 / f32_reprice_c__side_sell__den_all_orders__win_0930_0935|
|C|f33_bbofollow_c|LC027|4→3|保留|保留|f33_bbofollow_c__side_buy__den_all_orders__win_0930_0935 / f33_bbofollow_c__side_sell__den_all_orders__win_0930_0935|
|C|f34_queueopt_c|LC028|3→3|保留|保留|f34_queueopt_c__side_buy__den_all_orders__win_0930_0935 / f34_queueopt_c__side_sell__den_all_orders__win_0930_0935|
|C|f35_costsave_c|LC029|4→4|排除|实际执行代理|f35_costsave_c__side_buy__den_all_orders__win_0930_0935 / f35_costsave_c__side_sell__den_all_orders__win_0930_0935|
|C|f36_escalate_c|LC030|4→3|保留|保留|f36_escalate_c__side_buy__den_all_orders__win_0930_0935 / f36_escalate_c__side_sell__den_all_orders__win_0930_0935|
|C|f37_complete_c|LC031|3→3|保留|保留|f37_complete_c__side_buy__den_all_orders__win_0930_0935 / f37_complete_c__side_sell__den_all_orders__win_0930_0935|
|C|f38_adaptive_c|LC032|3→3|保留|保留|f38_adaptive_c__side_buy__den_all_orders__win_0930_0935 / f38_adaptive_c__side_sell__den_all_orders__win_0930_0935|
|C|f40_iceberg_c|LC033|4→3|保留|保留|f40_iceberg_c__side_buy__den_all_orders__win_0930_0935 / f40_iceberg_c__side_sell__den_all_orders__win_0930_0935|
|C|f41_reactive_c|LC034|3→3|保留|保留|f41_reactive_c__side_buy__den_all_orders__win_0930_0935 / f41_reactive_c__side_sell__den_all_orders__win_0930_0935|
|R|f42_bq_own_c|LC035|4→3|保留|保留|f42_bq_own_c__side_buy__den_all_orders__win_0930_0935 / f42_bq_own_c__side_sell__den_all_orders__win_0930_0935|
|R|f42_bq_opp_c|LC036|4→3|保留|保留|f42_bq_opp_c__side_buy__den_all_orders__win_0930_0935 / f42_bq_opp_c__side_sell__den_all_orders__win_0930_0935|
|R|f42_bq_own_eventmatch_c|LC037|4→3|保留|保留|f42_bq_own_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f42_bq_own_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f42_bq_opp_eventmatch_c|LC038|4→3|保留|保留|f42_bq_opp_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f42_bq_opp_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f42_bq_own_targetrepair_c|LC039|4→3|保留|保留|f42_bq_own_targetrepair_c__side_buy__den_all_orders__win_0930_0935 / f42_bq_own_targetrepair_c__side_sell__den_all_orders__win_0930_0935|
|R|f42_bq_opp_targetrepair_c|LC040|4→3|保留|保留|f42_bq_opp_targetrepair_c__side_buy__den_all_orders__win_0930_0935 / f42_bq_opp_targetrepair_c__side_sell__den_all_orders__win_0930_0935|
|R|f43_qdformal_c|LC041|3→3|保留|保留|f43_qdformal_c__side_buy__den_all_orders__win_0930_0935 / f43_qdformal_c__side_sell__den_all_orders__win_0930_0935|
|R|f43_qdformal_eventmatch_c|LC042|3→3|保留|保留|f43_qdformal_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f43_qdformal_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f44_deplete_c|LC043|3→3|保留|保留|f44_deplete_c__side_buy__den_all_orders__win_0930_0935 / f44_deplete_c__side_sell__den_all_orders__win_0930_0935|
|R|f44_deplete_eventmatch_c|LC044|3→3|保留|保留|f44_deplete_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f44_deplete_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f45_spread_nar_c|LC045|3→3|保留|保留|f45_spread_nar_c__side_buy__den_all_orders__win_0930_0935 / f45_spread_nar_c__side_sell__den_all_orders__win_0930_0935|
|R|f45_spread_wid_c|LC046|4→3|保留|保留|f45_spread_wid_c__side_buy__den_all_orders__win_0930_0935 / f45_spread_wid_c__side_sell__den_all_orders__win_0930_0935|
|R|f45_spread_nar_eventmatch_c|LC047|3→3|保留|保留|f45_spread_nar_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f45_spread_nar_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f45_spread_wid_eventmatch_c|LC048|4→3|保留|保留|f45_spread_wid_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f45_spread_wid_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f46_imbflip_c|LC049|4→3|保留|保留|f46_imbflip_c__side_buy__den_all_orders__win_0930_0935 / f46_imbflip_c__side_sell__den_all_orders__win_0930_0935|
|R|f46_imbflip_eventmatch_c|LC050|4→3|保留|保留|f46_imbflip_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f46_imbflip_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f47_voljump_c|LC051|4→3|保留|保留|f47_voljump_c__side_buy__den_all_orders__win_0930_0935 / f47_voljump_c__side_sell__den_all_orders__win_0930_0935|
|R|f47_voljump_eventmatch_c|LC052|4→3|保留|保留|f47_voljump_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f47_voljump_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f81_algo_recent_jump_eventmatch_c|LC053|4→4|排除|实际执行代理|f81_algo_recent_jump_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f81_algo_recent_jump_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f66_algo_ofi8_align_eventmatch_c|LC054|3→4|排除|实际执行代理|f66_algo_ofi8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f66_algo_ofi8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f67_algo_ofi8_oppose_eventmatch_c|LC055|4→3|保留|保留|f67_algo_ofi8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f67_algo_ofi8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f68_algo_ofi32_align_eventmatch_c|LC056|3→4|排除|实际执行代理|f68_algo_ofi32_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f68_algo_ofi32_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f69_algo_ofi32_oppose_eventmatch_c|LC057|4→3|保留|保留|f69_algo_ofi32_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f69_algo_ofi32_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f70_algo_tradeflow8_align_eventmatch_c|LC058|3→4|排除|实际执行代理|f70_algo_tradeflow8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f70_algo_tradeflow8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f71_algo_tradeflow8_oppose_eventmatch_c|LC059|4→3|保留|保留|f71_algo_tradeflow8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f71_algo_tradeflow8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f76_algo_trend8_align_eventmatch_c|LC060|4→4|排除|实际执行代理|f76_algo_trend8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f76_algo_trend8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f77_algo_trend8_oppose_eventmatch_c|LC061|4→3|保留|保留|f77_algo_trend8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f77_algo_trend8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f78_algo_trend32_align_eventmatch_c|LC062|4→4|排除|实际执行代理|f78_algo_trend32_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f78_algo_trend32_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935|
|R|f79_algo_trend32_oppose_eventmatch_c|LC063|4→3|保留|保留|f79_algo_trend32_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935 / f79_algo_trend32_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935|

### 上层因子的A/B分类

自身公开、仅乘U者不能与自身隐藏依赖混列。表中逐行写明依赖；自身1且仅通过U的行，在A为3、B为4。f99/100/104/105不依赖U，A/B都为3；f109/112/113单独依赖child，A取max(f27,f36公开交易方式升级)，B再加f32实际路径代理，因此A3/B4。其6个方向互斥投影仍为1。f118–120要重选实际退让赢家时刻及L/R；f131–133保留各自活动分母和共同域，不能只替换U。

|卡片 / 上层逻辑变体|自身类|A|B|依赖|
|---|---|---|---|---|
|LC066 f54_algo_union_strength 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC067 f55_algo_family_breadth 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC068 f56_algo_second_strongest_family 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC069 f57_algo_third_strongest_family 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC070 f58_algo_spread_wide 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC071 f59_algo_queue_crowded 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC072 f60_algo_opponent_thin 全部注册变体|2|3|4|自身局部构造2；另经U或L/R传播：A=3，B=4|
|LC073 f61_algo_book_align 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC074 f62_algo_book_oppose 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC075 f63_algo_passive_neartouch 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC076 f64_algo_stale_quote_250ms 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC077 f65_algo_stale_quote_1000ms 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC078 f66_algo_ofi8_align 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC079 f67_algo_ofi8_oppose 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC080 f68_algo_ofi32_align 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC081 f69_algo_ofi32_oppose 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC082 f70_algo_tradeflow8_align 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC083 f71_algo_tradeflow8_oppose 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC084 f72_algo_aggressive 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC085 f73_algo_depth_consuming 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC086 f74_algo_multilevel_sweep 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC087 f75_algo_instant_fill 全部注册变体|2|3|4|自身局部构造2；另经U或L/R传播：A=3，B=4|
|LC088 f76_algo_trend8_align 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC089 f77_algo_trend8_oppose 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC090 f78_algo_trend32_align 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC091 f79_algo_trend32_oppose 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC092 f80_algo_short_volatility 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC093 f81_algo_recent_jump 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC094 f82_algo_same_book_frontloaded 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC095 f83_algo_opponent_book_frontloaded 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC096 f84_algo_same_best_thickness 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC097 f85_algo_opponent_best_thickness 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC098 f87_algo_return_excess_kurtosis 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC099 f88_algo_realized_semivariance_balance 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC100 f89_algo_contiguous_path_efficiency 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC101 f90_algo_max_drawdown_strength 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC102 f135_algo_max_runup_strength 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC103 f91_algo_trade_price_concentration 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC104 f92_algo_trade_direction_price_change_alignment 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC105 f93_algo_spread_normalized_realized_volatility 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC106 f94_algo_detected_jump_path_share 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC107 f95_algo_trade_count_impact_illiquidity 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC108 f96_algo_time_weighted_spread_wide 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC109 f97_algo_time_weighted_two_sided_depth_thinness 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC110 f98_maker_wide_spread 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC111 f99_maker_refresh 全部注册变体|3|3|3|无union；公开显示/队列结构权重|
|LC112 f100_maker_depletion_refill 全部注册变体|3|3|3|无union；公开显示/队列结构权重|
|LC113 f101_maker_against_book 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC114 f103_maker_balanced_sides 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC115 f104_stale_quote_refresh 全部注册变体|3|3|3|无union；公开显示/队列结构权重|
|LC116 f105_queue_competition 全部注册变体|3|3|3|无union；公开显示/队列结构权重|
|LC117 f106_taker_aggressive 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC118 f107_taker_depth_consuming 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC119 f108_taker_multilevel_sweep 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC120 f109_taker_child_execution 全部注册变体|3|3|4|无union；独立结构权重，按child_A/B分别选成员|
|LC121 f110_taker_buy_pressure 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC122 f110_taker_buy_pressure 方向互斥恒零：sell|1|1|1|无；方向互斥恒零|
|LC123 f111_taker_sell_pressure 方向互斥恒零：buy|1|1|1|无；方向互斥恒零|
|LC124 f111_taker_sell_pressure 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC125 f112_trend_execution_buy 全部注册变体|3|3|4|无union；独立结构权重，按child_A/B分别选成员|
|LC126 f112_trend_execution_buy 方向互斥恒零：sell|1|1|1|无；方向互斥恒零|
|LC127 f113_trend_execution_sell 方向互斥恒零：buy|1|1|1|无；方向互斥恒零|
|LC128 f113_trend_execution_sell 全部注册变体|3|3|4|无union；独立结构权重，按child_A/B分别选成员|
|LC129 f114_counterflow_buy_liquidity 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC130 f114_counterflow_buy_liquidity 方向互斥恒零：sell|1|1|1|无；方向互斥恒零|
|LC131 f115_counterflow_sell_liquidity 方向互斥恒零：buy|1|1|1|无；方向互斥恒零|
|LC132 f115_counterflow_sell_liquidity 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC133 f118_withdraw_spread_widening 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC134 f119_withdraw_volatility_jump 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC135 f120_withdraw_imbalance_flip 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC136 f121_cancel_impact_signed_250ms 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC137 f122_cancel_impact_abs_250ms 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC138 f123_algo_refill_100ms 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC139 f124_algo_refill_500ms 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC140 f125_algo_refill_1000ms 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC141 f126_algo_shock_withdrawal 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC142 f127_algo_herding_follow 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC143 f128_algo_herding_contrarian 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC144 f129_high_algo_illiquid 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC145 f130_low_algo_illiquid 全部注册变体|1|3|4|取决于union；自身构造全部公开；A=3，B=4|
|LC146 f131_maker_minus_taker 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC147 f132_refill_minus_withdrawal 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|
|LC148 f133_directional_taker_net 全部注册变体|3|3|4|自身局部构造3；另经U或L/R传播：A=3，B=4|

## 需实测清单

所有下列检验均未运行。实测标记区分“建议构造尚待实现/经济参考验收”与“需要证明原价误差很小”：E2是后者，当前相应行保持4。没有任何行仅凭“类型未知订单大概很少”归3。第3类的自然值/显示资格是逻辑建议，E1/E3/E4用于检查实现是否忠实于该行为解释。

本稿没有把“原类型未知的订单大概很少”当作已确认的第3类依据。明确的自然约定与行为范围可以建议3，但代码实现和经济参考仍须按E1/E3/E4验收。若某个解释事实上依赖稀少性，必须量该分支候选/赢家/分子贡献及完整股票日误差，本轮一律不声称已小；相应价格幅度模板保守列4，并标需实测。

未来共同遮蔽步骤：先在深市按同一Z/R、Qv、t0定义建立经济参考，再遮掉纯T原价和类型、遮掉A原始类型；公开成交、显示报价、方向和前态保留。不能拿未统一口径的深市源码值当唯一真值，也不能仅以ρ、纯T总体占比或原价误差替代完整因子的分子/分母/权重/发布状态核对。

### E1 公开经济通道与显示行为范围

涉及f10族、刷新、显示报价链、F40及其结构权重。第3类依据行为与自然约定，不依据原类型歧义“很少”；实测用于核对这套单值约定是否落实，不能用高ρ替代。

深市先按同一Z/R、Qv、t0规则建对照，再遮掉纯T原价/原类型、把A原类型遮掉。逐因子保留候选资格、被拒原因、local-best/全局赢家、图拓扑和股票日贡献。分别核对：纯T在cf被保留、rf按原存活门判假；显示刷新/补量的纯T0确属无显示行为；U/市场转挂的A被正确纳入。比较有原始属性的经济行为参考与遮蔽后的同一公开构造，不要求复现被废除的类型标签约定。

涉及卡片：LC004 f06、LC006 f10（cf）、LC007 f10（rf）、LC008 f10（both）、LC009 f11、LC010 f12、LC011 f13、LC018 f19、LC022 f28、LC023 f29、LC024 f30、LC025 f31、LC027 f33、LC031 f37、LC033 f40、LC039 f42（本方BBO targetrepair）、LC040 f42（对手BBO targetrepair）、LC075 f63_algo_passive_neartouch、LC110 f98_maker_wide_spread、LC111 f99_maker_refresh、LC112 f100_maker_depletion_refill、LC113 f101_maker_against_book、LC114 f103_maker_balanced_sides、LC115 f104_stale_quote_refresh、LC120 f109_taker_child_execution、LC125 f112_trend_execution_buy、LC128 f113_trend_execution_sell、LC129 f114_counterflow_buy_liquidity、LC132 f115_counterflow_sell_liquidity、LC136 f121_cancel_impact_signed_250ms、LC137 f122_cancel_impact_abs_250ms、LC138 f123_algo_refill_100ms、LC139 f124_algo_refill_500ms、LC140 f125_algo_refill_1000ms、LC147 f132_refill_minus_withdrawal。

### E2 最深成交价、扫档与冻结饱和核

所有4类实际执行价代理及B方案。现阶段没有小误差或近饱和证明；不先给3再用稀少性兜底。

在深市保留同一Qv/t0基线，只遮P价格/类型。对每个受影响纯T记录p_limit与pX的有向差、K_limit-K_exec、方向/同价/非零门翻转，按实际冻结params_set/响应θ计算饱和剩余exp(-Gx+/c)。同时保留扫档数、是否真价核已近1、该分支在max中是否获胜、匹配赢家/链拓扑/ownership是否改变。按股票日重新归约完整分子、共同分母/活动分母、权重和发布状态，报告p99、最大值及代码、受影响股票日占比、缺失变化；按板块、方向、开盘阶段与活跃度分层。不能以纯T总体占比或原价误差小代替因子贡献误差。

涉及卡片：LC012 f14、LC013 f15、LC015 f16（价格优先改善）、LC019 f51、LC026 f32、LC029 f35、LC053 f81、LC054 f66、LC056 f68、LC058 f70、LC060 f76、LC062 f78。

### E3 零队列、同价维护与即时终点

f16、f34、f43和x02。原M的missing没有可直接对比的原评分真值，不能把其NA变0后宣称逐值恢复。

深市遮P后，公开构造对即时执行订单统一ahead=0；原L用完整入场前FIFO核对规则零值，原M用实际完成/无新挂单的经济参考核对，单列原源码缺失约定。对f16逐分量核查同价显示维护、价格追优、前排保持、劣化范围；对f43分别统计classic核值与eventmatch中moves_ahead/触发量门，证明max支配条件逐条满足。量化原代码类型约定与经济参考的差别及其union赢家影响，不把类型样本少当证据。

涉及卡片：LC014 f16（同价队列改善）、LC016 f16（同价前排保持）、LC017 f16（优先劣化）、LC028 f34、LC041 f43（经典formal）、LC042 f43（eventmatch priority）、LC071 f59_algo_queue_crowded、LC116 f105_queue_competition。

### E4 R_obs单值响应约定

涉及BBO/耗深度/价差/翻转/退让和链自适应等3类建议。改动的是按设计识别实际动作的约定，不宣称旧原价max逐值不变；需验收公开动作和原意是否一致。

深市固定Qv/t0和先行公开状态，遮P。按动作类别分层：A改价、主动C缩量、纯T实际转主动、零队列终点。核对旧单事件时存活被动、去自触发、严格先行、3.11s、经典全局匹配/eventmatch ownership。分开保存“实际转主动通道”的经济参考与旧价格max影子值，量化纯T被保留的正分、旧价通道额外贡献及赢家变化。若研究解释被限定为愿付价幅度或发现实际主动通道遗漏设计中的核心动作，改列4；不凭尚未测的稀少性维持3。

涉及卡片：LC030 f36、LC032 f38、LC034 f41、LC035 f42（本方BBO经典）、LC036 f42（对手BBO经典）、LC037 f42（本方BBO eventmatch）、LC038 f42（对手BBO eventmatch）、LC043 f44（经典）、LC044 f44（eventmatch）、LC045 f45（收窄经典）、LC046 f45（扩大经典）、LC047 f45（收窄eventmatch）、LC048 f45（扩大eventmatch）、LC049 f46（经典）、LC050 f46（eventmatch）、LC051 f47（经典）、LC052 f47（eventmatch）、LC055 f67、LC057 f69、LC059 f71、LC061 f77、LC063 f79、LC084 f72_algo_aggressive、LC085 f73_algo_depth_consuming、LC086 f74_algo_multilevel_sweep、LC117 f106_taker_aggressive、LC118 f107_taker_depth_consuming、LC119 f108_taker_multilevel_sweep、LC120 f109_taker_child_execution、LC121 f110_taker_buy_pressure、LC124 f111_taker_sell_pressure、LC125 f112_trend_execution_buy、LC128 f113_trend_execution_sell、LC133 f118_withdraw_spread_widening、LC134 f119_withdraw_volatility_jump、LC135 f120_withdraw_imbalance_flip、LC141 f126_algo_shock_withdrawal、LC146 f131_maker_minus_taker、LC147 f132_refill_minus_withdrawal、LC148 f133_directional_taker_net。

### E5 DM实际执行边界与反事实价格界的区分

dm09/10的3类方案和dm03/04的5类证明分开。不得把执行到某档直接推广成所有未执行价界已知。

深市固定Qv后遮P，逐单核对dm09两档初始执行及闭合、Qv精确匹配，dm10一档执行后A余量和主动100ms全撤、无被动T。用完整原价/类型检查哪些差异只来自已改变的经济执行资格，哪些仍需反事实愿付/保护价。量化到股票日的分子/分母和发布状态；若dm10的核心解释必须是原价格不达p2，按报告保守备用4类，不使用未知=0伪还原。

涉及卡片：LC164 dm09、LC165 dm10。

### EU A/B union与上层传递

A/B都是建议单值，未实施；所有通过U、L/R、child或活动比值受影响的上层必须整体归约。

取得同一冻结成员分数后，分别计算A、B的逐族max、族赢家、U、四族均值/第二/第三强，核对四族成员各自版本。原F40/经典F42需要先重匹配。对上层检查U与1-U、child_A/child_B、refresh、joint_maker/joint_recovery、0.8门及f131/132/133各自分母。对B单列每个4类代理的新增正贡献和是否成为族/union赢家；不把加入更多代理自动解释为更高准确性。

涉及卡片：LC066 f54_algo_union_strength、LC067 f55_algo_family_breadth、LC068 f56_algo_second_strongest_family、LC069 f57_algo_third_strongest_family、LC070 f58_algo_spread_wide、LC071 f59_algo_queue_crowded、LC072 f60_algo_opponent_thin、LC073 f61_algo_book_align、LC074 f62_algo_book_oppose、LC075 f63_algo_passive_neartouch、LC076 f64_algo_stale_quote_250ms、LC077 f65_algo_stale_quote_1000ms、LC078 f66_algo_ofi8_align、LC079 f67_algo_ofi8_oppose、LC080 f68_algo_ofi32_align、LC081 f69_algo_ofi32_oppose、LC082 f70_algo_tradeflow8_align、LC083 f71_algo_tradeflow8_oppose、LC084 f72_algo_aggressive、LC085 f73_algo_depth_consuming、LC086 f74_algo_multilevel_sweep、LC087 f75_algo_instant_fill、LC088 f76_algo_trend8_align、LC089 f77_algo_trend8_oppose、LC090 f78_algo_trend32_align、LC091 f79_algo_trend32_oppose、LC092 f80_algo_short_volatility、LC093 f81_algo_recent_jump、LC094 f82_algo_same_book_frontloaded、LC095 f83_algo_opponent_book_frontloaded、LC096 f84_algo_same_best_thickness、LC097 f85_algo_opponent_best_thickness、LC098 f87_algo_return_excess_kurtosis、LC099 f88_algo_realized_semivariance_balance、LC100 f89_algo_contiguous_path_efficiency、LC101 f90_algo_max_drawdown_strength、LC102 f135_algo_max_runup_strength、LC103 f91_algo_trade_price_concentration、LC104 f92_algo_trade_direction_price_change_alignment、LC105 f93_algo_spread_normalized_realized_volatility、LC106 f94_algo_detected_jump_path_share、LC107 f95_algo_trade_count_impact_illiquidity、LC108 f96_algo_time_weighted_spread_wide、LC109 f97_algo_time_weighted_two_sided_depth_thinness、LC110 f98_maker_wide_spread、LC113 f101_maker_against_book、LC114 f103_maker_balanced_sides、LC117 f106_taker_aggressive、LC118 f107_taker_depth_consuming、LC119 f108_taker_multilevel_sweep、LC120 f109_taker_child_execution、LC121 f110_taker_buy_pressure、LC124 f111_taker_sell_pressure、LC125 f112_trend_execution_buy、LC128 f113_trend_execution_sell、LC129 f114_counterflow_buy_liquidity、LC132 f115_counterflow_sell_liquidity、LC133 f118_withdraw_spread_widening、LC134 f119_withdraw_volatility_jump、LC135 f120_withdraw_imbalance_flip、LC136 f121_cancel_impact_signed_250ms、LC137 f122_cancel_impact_abs_250ms、LC138 f123_algo_refill_100ms、LC139 f124_algo_refill_500ms、LC140 f125_algo_refill_1000ms、LC141 f126_algo_shock_withdrawal、LC142 f127_algo_herding_follow、LC143 f128_algo_herding_contrarian、LC144 f129_high_algo_illiquid、LC145 f130_low_algo_illiquid、LC146 f131_maker_minus_taker、LC147 f132_refill_minus_withdrawal、LC148 f133_directional_taker_net。

小误差合同按decisions/2026-10-16-sse-bounded-error-factor-contract.md执行：p99相对差不高于1e-4还须结合最大值、受影响股票日比例、缺失状态和代表性检查；不能单凭p99通过，更不能把1e-2级差异自动放行。本轮没有计算任何此类指标。

## 单值构造的共同口径与证据

### 分类对象

本报告的分类针对设计中的行为问题和明确的单值构造。第3类不是原源码逐值不变承诺；改变原类型、队列缺失或候选门等建模约定，须说明为什么经济行为相同。只剩区间、集合或隐藏属性未知时，不算还原。

### 已决定的事件、数量和提交时刻

Z不进入订单域和分母；R不算主动C，但其公开成交身份保留。Qv=同笔初始公开成交量+已发布挂单余量，后续被动T不得重复相加；所有申报量、数量门、数量权重和完成率统一用Qv。t0=带该订单号的首条公开消息时刻，初始T或A均可。毫秒级例外按已采用的小误差原则保留，不再给时间区间。本轮未找到需要另列的非毫秒级提交时刻机制。

### 单值与原发布资格

单值指原定义适用且通过原输入/发布门的每个股票日，隐藏属性分支均落实为一个确定构造，不以区间或未知作结果。没有该行为时给0；输入损坏、数学分母不足、coverage/horizon不满足等原有不可发布状态单独保留，不能伪造为经济值0。第5类不具备合法原问题单值，继续停用。保守选择是保留已登记的适用性与发布门，不在分析报告中擅自扩大发布范围。

### P_pair公开候选

P_pair：旧节点是有真实显示暴露的主动C；新节点为公开A报价或纯T实际执行订单。Qv、t0、原方向、cf/rf/both存活/重叠/3.11s等原门不变。新纯T可成交性=1、特殊通道价格相似因子=1；A用公开pA及原BBO/距离核。原“类型变化”“U”等特殊标签门换成经济动作通道，防止同一显示价因未知原标签走不同道路。每个用途先按行为资格构候选，再local-best/精确匹配/建链，不能从旧赢家删除节点。Qv和首消息口径在所有分支一致。

### 实际交易方式

M_act：纯T及明确初始主动执行订单的实际主动通道取1；无初始主动执行的A，用公开pA与t0前对手BBO的原软marketability。M_disp用于显示被动维护：只在真实A显示episode评价pA到A出现前对手BBO的原软marketability，passive_v=原近本方BBO核×(1-M_disp)；纯T未显示所以passive_v=0。存在初始主动T又有残量A的订单，可有主动执行与随后被动显示两个阶段，不能把M_act=1拿去抹掉残量的真实显示维护。仅在需要的维护阶段改评价时点，提交t0始终不变。A中原L/U/市价转挂的标签不再决定真实供给资格。pA、pX都不冒充已识别原限价；各公式里的M按其主动索取或被动显示用途分别取M_act/M_disp，所有选择均确定。

### R_obs实际响应

R_obs：A改挂用公开显示价的追退/目标距离核，主动C用qc/rem的缩量，队列改善用公开FIFO且即时完成新单ahead=0。对设计明确允许实际主动执行的响应，纯T按已发生的M=1及其相对旧单的主动性增量参与，不附加一个未显示的假设报价幅度；纯T保留正的主动响应机会。对显示退让/目标报价维护，纯T本身不形成新显示动作，但旧主动C仍计入，纯T也继续进入公开触发流和Nv。保留原严格先行、旧单存活被动、去自触发、horizon、3.11s、动作ownership及版本各自匹配。这里改变的是设计层的实际动作评分约定；若研究对象要求原愿付价的连续位移，改归4，不能称逐值还原。 单值原语固定为：A追价H_A=K((side·ΔpA)+)，A退价V_A=K((-side·ΔpA)+)；纯T不产生显示报价H_A/V_A（行为分量0），但主动增量A_v=clip(1-M_old,0,1)。有A新单的主动增量为clip(M_new-M_old,0,1)，M_old按原函数在动作时刻对手BBO评价，不能误用旧入场BBO。主动响应profile=max(H_A,A_v)，真实撤退profile为主动C的qc/rem或A的V_A，按原动作各自ownership赋回，不把旧C挪到新单。普通价格核K沿该版本冻结参数；queue/profile=priority沿各卡专门公式。f42/44/45/46的实际主动分支用该主动profile，退让分支用真实撤退profile；保持原事件强度、pair质量、先行核和归约。

### 即时完成的零前排量

原FIFO new_ahead=本方更优价位量+同价量。严格未交叉前态里，进场可成交限价买单价>=ask>bid，故两项均0；卖单镜像。经济上即时完成的市价订单也不再等待，因此将原M缺失改为0，回答的仍是实际排队/执行机会。f16同价显示维护、frontkeep和优先劣化逐分量按其显示行为判断；不能由ahead=0证明未知原限价与旧价相等。

### 最深成交价、扫档和饱和核审查

对纯T先试pX（买最高/卖最低成交价）和实际扫档。买原限价>=pX、卖镜像；对有向追价，K(G_exec+)是原价格核可得的下限，但K(x)=1-exp(-x/c)在有限x不等于1，且公开G_exec可很小。模板θ_price=5.7707801635558535、θ_marketability=2.8853900817779268只是当前源码的明确常量；其他scorer仍须用各自冻结params_set的c_price等，不能拿模板常量或新定参包冒充。没有本轮数值计算或现成逐分支证据证明所有相关贡献接近饱和，因此对仍以愿付价格为核心的行保守归4；只有E2按冻结参数证明完整因子误差符合已采用标准后，才考虑改3。核近饱和也不能修复方向/同价/非零门和匹配拓扑差别。

对股票日输出的要求：本稿的第1–4类构造在原定义适用、输入完整且通过原发布门的每个股票日，给出一个确定值。纯T隐藏属性不能再制造“未知”结果。原有因数学分母/覆盖门不适用的情况保留发布资格，单独记录可用性；本轮不擅自将其改为经济值0。停用第5类不冒充可用因子。这是保守保留已登记定义的选择，不是给第3类留下隐藏属性区间通道。

f43须分版本：eventmatch的queue=1证明依赖moves_ahead和正触发量等原门；经典版先得到改善比例1，再套其自身冻结核，不能把经典版也直接写成1。f73/f107的Q×成交速度=ΣqK是代数消去，不依赖原始Q估计。f19、f10-cf的纯T可成交通道由实际执行确定。

### f91：实际成交价设计与历史停用

设计原文PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7.2 z06写的是逐笔真实成交价在价格tick上的集中度。10-08诊断发现旧代码读成交行上的买单委托价，市价买单价0又被过滤，因而旧实现连深市也不是该设计对象；当时停用的是该旧实现的沪市移植，不是证明真实成交价在沪市不可见。沪市公开T足以按原设计去重计价频率、算熵集中度，再乘对应算法注意力；状态自身为1类，随U_A为3、随U_B为4。当前execution-v1分支已显式读trade_price_tick，但源码路径存在不等于停用登记已解除、完整运行已通过。建议未来另行验收实际成交价路径和union权重，保持2026-10-08停用决定。本轮不再要求用户确认是否以错误旧读价对象为原问题。f92同理采用设计中的实际成交价相邻变化与成交方向，不研究买单委托价变化。

建议：将真实成交价状态视为自身第1类，算法权重随A为3/B为4；未来恢复须另作登记及验收。本报告既不改变2026-10-08停用状态，也不把当时旧实现的买单委托价对象当成设计原意。

### 频率证据（沿用，未重算）

F1：沪市2026-06-30开盘[09:30,09:35)，披露订单10,572,792、纯T 2,980,985；2024-01-02同口径订单4,444,290、纯T 1,321,167。来源：2026-10-14-sse-original-order-v2-feasible-sets.md及其feasible.json。F2：深市2026-06-30开盘五分钟，2,888合格股票日，有撤单订单分类Z=437、R=150、主动撤单=3,252,152；R入场年龄均0，Z按识别定义年龄0。来源10-08原类型结果表和10-16可见变换/相位核对。16,377,405前缀订单含开盘前上下文，不用作437/150的比例分母。F3：已有材料没有逐卡候选/赢家/分子贡献内纯T、U_repr及R的统一占比；沪市Z/R发生率不可见，不能把深市外推。市场级纯T数量不作为分类或分支小误差证据。所有数值仅引用既有报告，本轮不重算。

U_repr的逐分支发生率、纯T类型不可判定进入特定分支的比例、t0例外的完整逐因子影响，现有材料不足以给统一数字。提交时刻按用户已定首消息口径处理，不将这个证据缺口变回时间区间。本轮未发现需要另列的非毫秒级机制。

### 对10-16/17 G1 v2统一规则的建议修订（仅建议）

统一“条件三值、幅度只取A”不能继续作为本轮默认。建议按下表分开；所有精确影响列可由对应卡片columns字段和63成员表定位，本轮不改原定义文件。

|分支|成员/用途|建议|
|---|---|---|
|即时零队列|f16队列维护分量、f34、f43、x02/f59/f105|即时完成L/M均ahead=0；分清是否有新显示报价维护。eventmatch特定触发max=1，经典核仍按经典。|
|可成交通道|f10-cf/both、f11/12/19、f28–31/37|纯T实际可成交M=1，价格相似特殊通道=1；保留原Qv/t0、重叠/存活和候选重选。|
|显示维护资格|f06/13/33/40、f16显示分量、f42 targetrepair、f99/100/104、f132补量|A是原行为范围；原类型门换成真实显示报价资格，不再将A限制统归4。|
|实际响应约定|f36/38/41、f42经典/event、f44–47、退让模板及相关用途|按R_obs给实际A追退、C缩量、纯T转主动单值；明示原价max约定的改变，不称原点值不变。|
|原报价幅度核心|f14/15、f16 priceprio、f32/35/51、f66/68/70/76/78/81基础模板|改为4类实际执行代理；A方案排除，B显式加入。不得一律删纯T或声称已近饱和。|
|代数与公开成交|f73/f107、f91/f92|消去Q×speed中的Q；状态按真实成交价原设计，不继承旧回放买单价偏差。|
|深度反事实|dm03/04、dm09/10|前两者5类继续停用；后两者按公开实际执行/余量主动C的单值行为方案3，dm10保留3/4语义分界。|

### 原始资料与版本

分析基线：fd84659afe3992203aaf0d8b0668dc342bb9a390。旧167卡的原意、逻辑信息、公式/分母/来源沿用，并以本稿的Qv、t0、显示/执行约定覆盖相关实现资格。静态356列清单只证明源码依赖，不能替代行为判断。

主要文字来源：PLAN/最初构建因子.md §4；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md；PLAN/下上下文、窗口状态、用途设计及PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml。找不到精确文字的模板继续标“原意由代码推断”。各卡intent_source/source保留精确定位。

公开性/历史来源：2026-10-13/14原始委托系列；2026-10-14-sse-original-order-v2-feasible-sets.md；2026-10-16-sse-visible-factor-contract.md；2026-10-16-sse-visible-order-transform.md；2026-10-16-sse-factor-static-dependencies.md/.csv；2026-10-16-sse-visible-g1-v2-definitions.csv及-branches.csv；2026-10-16-sse-visible-union-members.csv；2026-10-08-f91-f96-visibility-diagnosis.md。时钟和序号（Q_equity等）继续另行处理，不在本轮引入新的分类差别。

源码定位：event_prestate.py::_PriceTimeFifo.qty_ahead；formal_response_templates.py::response_*及_profile_strength；formal_scorers.py各因子；formal_contexts.py；formal_window_states_v2.py；algorithm_purpose_factors.py；depth_match_registry.py与对应深度匹配实现。符号定位优先于历史行号。未引入另一个任务正在更新的定参结果。

|关键文件|基线Git blob|工作区核对|
|---|---|---|
|因子/algobench/src/algobench/event_prestate.py|cd7ea889d4adebe17575a9865e909698ad07a47b|与基线一致（忽略CRLF）|
|因子/algobench/src/algobench/formal_response_templates.py|d99840c58b860050d751a76502c81deb30f39b02|与基线一致（忽略CRLF）|
|因子/algobench/src/algobench/formal_scorers.py|fa5b49e6368d969208851f7ceca2b7f559c628f0|与基线一致（忽略CRLF）|
|因子/algobench/src/algobench/formal_chains.py|8e1b541205fc5569088c34b9065846ac02031232|与基线一致（忽略CRLF）|
|因子/algobench/src/algobench/formal_primitives.py|ec2ce54477665df484b9d729c27c9ca090c79844|与基线一致（忽略CRLF）|
|因子/algobench/src/algobench/algorithm_purpose_factors.py|2cc2592a5864893b0f892c969a89cea14f5040c9|与基线一致（忽略CRLF）|
|因子/algobench/src/algobench/depth_match_factors.py|70bd550f9235b9ba6ec02351aa0e25ae31b8572b|与基线一致（忽略CRLF）|
|因子/algobench/src/algobench/formal_contexts.py|81c4386cbb15f8726254515b5c6814710e6f066d|与基线一致（忽略CRLF）|
|因子/algobench/src/algobench/formal_window_states_v2.py|194b75cfbcce3629248706625d882fb95fc3c58d|与基线一致（忽略CRLF）|
|因子/algobench/src/algobench/formal_proxy_bank.py|4a74fda4f7609f53ce1cc383e697435eece1991b|与基线一致（忽略CRLF）|
|因子/algobench/src/algobench/depth_match_registry.py|70354e9e9741cb86e25098398fa4a6f77239237a|与基线一致（忽略CRLF）|
|PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml|1bcb5626695396a7545b277c023d902cd978ea43|与基线一致（忽略CRLF）|
|decisions/2026-10-16-sse-bounded-error-factor-contract.md|44eb004e1ddc106d3898f48c108686eb28a3e857|与基线一致（忽略CRLF）|
|decisions/2026-10-16-sse-visible-order-factor-contract.md|fe9e464790c799960bf8fd65fe37c6309d14cd1c|与基线一致（忽略CRLF）|

仅用本地代码/文档和既有报告。表格装配、列名/行数枚举、Git身份和文件完整性核对只检查报告元数据；未导入或调用因子库，未运行任何因子数值、内核、回放、测试、定参、训练或收益计算；未连公司服务器、未查Doris。

交付文件仅本Markdown、同名.csv和-columns.csv。CSV的recommended_class采用A，另列方案B分类；旧row_id/列名/变体身份保持一一对应。新增“上一轮分类”“变动原因”“是否需实测”，并补纯T行为资格、单值方案、实现约定及遮蔽检验计划。只提交本任务这3个新增报告文件；GitHub推送与本地提交在交付消息中按现场核实。服务器同步、Doris和业务运行不在本轮范围。

## 逐因子卡片（全部167张）

每卡先回答纯T是否属于原行为，再给单值路径和经济差别。分子/域/分母/权重继承已核查设计与当前合同；其中Q统一按Qv，原价/类型资格以卡片“实现约定”明确替换。F1/F2/F3为上文频率证据，不代表该卡贡献内占比。

### W2.1 自身无纯T原价/类型依赖的22个逻辑

#### LC001 f03 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：否：原单必须有交易者主动C；纯T可留在Nv但s=0。
- 原意：衡量交易者越早撤回投入量，证据越强的撤单紧迫度。 出处：PLAN/最初构建因子.md §4 因子3
- 逻辑必需：每次主动撤量/Qv、提交至撤单年龄、冻结混合核；不是只看首撤。
- 分子/订单范围：Σbuy方向s_i；s_i=Σ撤单事件(q_cancel/Q)*K_hybrid(提交→撤单) || Σsell方向s_i；s_i=Σ撤单事件(q_cancel/Q)*K_hybrid(提交→撤单)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：s_i=Σ(qc/Qv)·K_hybrid(t0,tC)，t0=该订单首条公开消息时刻；保持冻结核、horizon与归约。
- 改了哪个实现约定：采用已定首消息进场时刻，不给提交时间区间。  采用已定首消息进场时刻，不给提交时间区间。
- 与原问题的差别：仍是主动撤单紧迫度。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 时间误差按已采用的小误差原则处理；未找到本因子特有的非毫秒级机制。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f03_curg_hybrid_c__side_buy__den_all_orders__win_0930_0935;f03_curg_hybrid_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子3；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:290；因子/algobench/src/algobench/formal_cancel_primitives.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC002 f04 / 1s墙钟

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：否：没有主动C就无快撤行为。
- 原意：识别物理时间上很快撤回的订单；1s 与 3s 是独立冻结尺度。 出处：PLAN/最初构建因子.md §4 因子4
- 逻辑必需：主动 C 增量/Qv、墙钟提交年龄、对应 1s/3s 核；不需要价格和类型。
- 分子/订单范围：Σbuy方向s_i；s_i=Σ撤单事件(q_cancel/Q)*K_wall(提交→撤单；scale_1s尺度) || Σsell方向s_i；s_i=Σ撤单事件(q_cancel/Q)*K_wall(提交→撤单；scale_1s尺度)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：1s、3s两变体各用自己的冻结墙钟核，s_i=Σ(qc/Qv)·K_wall(t0,tC)，除共同Nv。
- 改了哪个实现约定：Z/R不算交易者快撤，t0取首消息；不改变两个尺度。 冻结1s墙钟核；保留本规格horizon，仍只在原有效窗口取证。 Z/R不算交易者快撤，t0取首消息；不改变两个尺度。
- 与原问题的差别：仍是物理时间上的快速主动撤单。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 已定事件、量与时刻口径足以给单值。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f04_fastcancel_1s_c__side_buy__den_all_orders__win_0930_0935;f04_fastcancel_1s_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子4；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:296；因子/algobench/src/algobench/formal_cancel_primitives.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC003 f05 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：否：它寻找挂出后撤回的短命暴露；纯T从未暴露挂单。
- 原意：衡量短命订单撤回其当时剩余暴露量的强度。 出处：PLAN/最初构建因子.md §4 因子5
- 逻辑必需：逐 C 的 qc/Qv、qc/remaining_before 与提交年龄核；撤前余量必须逐次更新。
- 分子/订单范围：Σbuy方向s_i；s_i=Σ(q_cancel/Q)*K_hybrid*(q_cancel/remaining_before) || Σsell方向s_i；s_i=Σ(q_cancel/Q)*K_hybrid*(q_cancel/remaining_before)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：s_i=Σ(qc/Qv)·K_hybrid(t0,tC)·(qc/rem_before)，逐次以公开C/T维护撤前余量。
- 改了哪个实现约定：采用Qv、主动C与t0；不再给年龄界。  采用Qv、主动C与t0；不再给年龄界。
- 与原问题的差别：仍是短命挂单撤回，未换成成交结果。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 纯T无主动C自然为0；不需要其原价/类型。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f05_fleet_c__side_buy__den_all_orders__win_0930_0935;f05_fleet_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子5；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:302；因子/algobench/src/algobench/formal_cancel_primitives.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC005 f07 / 全部注册变体

分类：上一轮2；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：否：需要成交后仍有挂单余量并发生主动C。
- 原意：衡量拿到部分成交后，交易者很快撤回剩余任务。 出处：PLAN/最初构建因子.md §4 因子7
- 逻辑必需：最后一次成交、其后主动 C、成交后可管理余量、成交至 C 的冻结核。
- 分子/订单范围：Σbuy方向s_i；s_i=Σ最后成交之后撤单(q_cancel/最后成交后余量)*K_hybrid(最后成交→撤单) || Σsell方向s_i；s_i=Σ最后成交之后撤单(q_cancel/最后成交后余量)*K_hybrid(最后成交→撤单)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：以最后公开成交后的真实可管理余量为分母，对其后的主动C用原成交→C核求和；无剩余挂单和主动C则0。
- 改了哪个实现约定：R排除是已定事项；公开残量守恒，t0只用于原窗口资格。  R排除是已定事项；公开残量守恒，t0只用于原窗口资格。
- 与原问题的差别：仍是部分成交后主动撤余。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮2→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 不再重新讨论自动IOC结果是否是新的撤单决定。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f07_pfexit_c__side_buy__den_all_orders__win_0930_0935;f07_pfexit_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子7；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:363；因子/algobench/src/algobench/formal_cancel_primitives.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC020 f26 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：是：同方向主动成交簇的核心节点，包括纯T。
- 原意：识别同方向主动成交是否组成紧密、数量稳定的切片簇。 出处：PLAN/最初构建因子.md §4 因子26
- 逻辑必需：正式主动成交身份、成交量/首节点对手深度、相邻时间质量、原 Q 的对数稳定性。
- 分子/订单范围：Σbuy方向s_i；s_cluster=sat(n-1,theta_length)*GM(相邻执行时间质量,原Q稳定性,主动成交量/首节点对手深度的饱和量)；分配到簇内订单 || Σsell方向s_i；s_cluster=sat(n-1,theta_length)*GM(相邻执行时间质量,原Q稳定性,主动成交量/首节点对手深度的饱和量)；分配到簇内订单；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：以公开主动T确定节点与方向；子单尺寸全部用Qv，时间以t0；按原时间质量、Qv稳定度、主动成交/对手深度、簇长饱和与GM给单值。
- 改了哪个实现约定：只统一量与时刻口径；原始类型和限价不进入簇构造。  只统一量与时刻口径；原始类型和限价不进入簇构造。
- 与原问题的差别：仍是紧密且尺寸稳定的主动切片簇。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 原Q不再未知，上一轮数量界没有必要。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f26_aggburst_c__side_buy__den_all_orders__win_0930_0935;f26_aggburst_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子26；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1236；因子/algobench/src/algobench/formal_chains.py:382;因子/algobench/src/algobench/formal_scorers.py:2980;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC021 f27 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：是：纯T是完成子任务的常见终点。
- 原意：识别有稳定切片、逐步完成并与市场成交或状态相关的子单序列。 出处：PLAN/最初构建因子.md §4 因子27
- 逻辑必需：主动簇、原 Q 稳定度、Σ成交/Σ原Q、recent_trade_qty/Q、后续公开响应。
- 分子/订单范围：Σbuy方向s_i；s_cluster=sat(n-1)*GM(相邻执行时间质量,原Q稳定性,主动成交总量/原Q总量)*(0.5+0.5*max(后续状态响应,市场成交量对齐)) || Σsell方向s_i；s_cluster=sat(n-1)*GM(相邻执行时间质量,原Q稳定性,主动成交总量/原Q总量)*(0.5+0.5*max(后续状态响应,市场成交量对齐))；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：沿原主动簇；Qv同时用于尺寸稳定性、Σ成交/ΣQv、recent_trade_qty/Qv；保持原状态响应、时间质量与簇长归约。
- 改了哪个实现约定：Qv与首消息时刻为已定，不拟合隐藏余量。  Qv与首消息时刻为已定，不拟合隐藏余量。
- 与原问题的差别：仍是同方向子单执行与任务完成序列。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 不再把已决定的任务量口径误判成改问。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f27_childseq_c__side_buy__den_all_orders__win_0930_0935;f27_childseq_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子27；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1258；因子/algobench/src/algobench/formal_chains.py:382;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC064 f02 / 全部注册变体

分类：上一轮2；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：否：它统计交易者主动撤回；纯T没有主动C，贡献自然为0。
- 原意：衡量交易者撤回已投入委托量的比例，作为撤单行为基线。 出处：PLAN/最初构建因子.md §4 因子2
- 逻辑必需：主动撤量、投入后可继续管理的数量；逐单等权，按全部有效经济订单归约。
- 分子/订单范围：Σbuy方向s_i；s_i=cancelled_qty_i/submit_qty_i || Σsell方向s_i；s_i=cancelled_qty_i/submit_qty_i；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：按全部有效可见订单，s_i=Σ主动C量/Qv；按原方向分子和共同Nv归约。Z删除，R删除自动C但保留其公开成交订单身份。
- 改了哪个实现约定：直接执行已定Z/R与Qv口径；无原价、原类型需求。  直接执行已定Z/R与Qv口径；无原价、原类型需求。
- 与原问题的差别：行为不变；数量与事件域采用用户已定口径。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮2→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 不再把原始含自动撤余的申报量当待裁定事项。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f02_cfrac_c__side_buy__den_all_orders__win_0930_0935;f02_cfrac_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子2；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:263；因子/algobench/src/algobench/formal_lifecycle.py:1114;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC065 f04 / 3s墙钟

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：否：没有主动C就无快撤行为。
- 原意：识别物理时间上很快撤回的订单；1s 与 3s 是独立冻结尺度。 出处：PLAN/最初构建因子.md §4 因子4
- 逻辑必需：主动 C 增量/Qv、墙钟提交年龄、对应 1s/3s 核；不需要价格和类型。
- 分子/订单范围：Σbuy方向s_i；s_i=Σ撤单事件(q_cancel/Q)*K_wall(提交→撤单；scale_3s尺度) || Σsell方向s_i；s_i=Σ撤单事件(q_cancel/Q)*K_wall(提交→撤单；scale_3s尺度)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：1s、3s两变体各用自己的冻结墙钟核，s_i=Σ(qc/Qv)·K_wall(t0,tC)，除共同Nv。
- 改了哪个实现约定：Z/R不算交易者快撤，t0取首消息；不改变两个尺度。 冻结3s墙钟核；原本不在63成员union，A、B都不另加。 Z/R不算交易者快撤，t0取首消息；不改变两个尺度。
- 与原问题的差别：仍是物理时间上的快速主动撤单。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 已定事件、量与时刻口径足以给单值。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f04_fastcancel_3s_c__side_buy__den_all_orders__win_0930_0935;f04_fastcancel_3s_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子4；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:296；因子/algobench/src/algobench/formal_cancel_primitives.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC149 cph01 / 全部注册变体

分类：上一轮3；本轮A=1，B=1；自身=1。无union；自身构造1。

- 纯T是否属于原行为：否：只统计年龄[1s,10s)的主动C相位；初始即成无主动C。
- 原意：检测撤单等待年龄的任意多峰相位集中。 出处：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认
- 逻辑必需：只用提交与 C 的年龄[1s,10s)、cycle/phase、订单身份、事件等权；全部域内事件对及对角扣除，heat 核归一。
- 分子/订单范围：Σ非零频率 multiplicity*heat_weight*(|Σcycle F|²-n)；buy方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件 || sell方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件
- 分母/权重：n*(n-1)*heat_normalizer；事件等权；period=500ms；kernel=heat_20ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=500ms；kernel=heat_50ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=heat_20ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=heat_50ms，频率权重由cancel_phase_kernel固定
- 沪市缺口与常见程度：无逻辑必需的隐藏属性；首消息时刻按已定误差口径。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：域内所有事件对的heat核能量，扣对角，沿原归一。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。
- 改了哪个实现约定：首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。  首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。
- 与原问题的差别：原相位问题不变。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 所需相位年龄与订单身份公开；没有新增隐藏属性依赖。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_event_pairs__win_0930_0935__side_buy;cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_event_pairs__win_0930_0935__side_buy;cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_event_pairs__win_0930_0935__side_buy;cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_event_pairs__win_0930_0935__side_buy;cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_event_pairs__win_0930_0935__side_sell;cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_event_pairs__win_0930_0935__side_sell;cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_event_pairs__win_0930_0935__side_sell;cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_event_pairs__win_0930_0935__side_sell
- 证据定位：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认；静态分子/域/分母入口：因子/algobench/src/algobench/cancel_phase_factors.py:287;因子/algobench/src/algobench/cancel_phase_factors.py:449；因子/algobench/src/algobench/formal_lifecycle.py:413;因子/algobench/src/algobench/sse_reconstruction.py:314;因子/algobench/src/algobench/cancel_phase_factors.py:68；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC150 cph02 / 全部注册变体

分类：上一轮3；本轮A=1，B=1；自身=1。无union；自身构造1。

- 纯T是否属于原行为：否：只统计年龄[1s,10s)的主动C相位；初始即成无主动C。
- 原意：检测同一相位结构是否跨等待周期重复。 出处：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认
- 逻辑必需：只用提交与 C 的年龄[1s,10s)、cycle/phase、订单身份、事件等权；跨 cycle 事件对及周期内自贡献扣除。
- 分子/订单范围：Σ非零频率 multiplicity*heat_weight*(|Σcycle F|²-Σcycle|F|²)；buy方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件 || sell方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件
- 分母/权重：(n²-Σcycle n_cycle²)*heat_normalizer；事件等权；period=500ms；kernel=heat_20ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=500ms；kernel=heat_50ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=heat_20ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=heat_50ms，频率权重由cancel_phase_kernel固定
- 沪市缺口与常见程度：无逻辑必需的隐藏属性；首消息时刻按已定误差口径。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：不同cycle之间的heat核相干，沿原跨周期分母。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。
- 改了哪个实现约定：首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。  首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。
- 与原问题的差别：原相位问题不变。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 所需相位年龄与订单身份公开；没有新增隐藏属性依赖。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935__side_buy;cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935__side_buy;cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935__side_buy;cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935__side_buy;cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935__side_sell;cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935__side_sell;cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935__side_sell;cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935__side_sell
- 证据定位：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认；静态分子/域/分母入口：因子/algobench/src/algobench/cancel_phase_factors.py:287;因子/algobench/src/algobench/cancel_phase_factors.py:449；因子/algobench/src/algobench/formal_lifecycle.py:413;因子/algobench/src/algobench/sse_reconstruction.py:314;因子/algobench/src/algobench/cancel_phase_factors.py:68；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC151 cph03 / 全部注册变体

分类：上一轮3；本轮A=1，B=1；自身=1。无union；自身构造1。

- 纯T是否属于原行为：否：只统计年龄[1s,10s)的主动C相位；初始即成无主动C。
- 原意：衡量奇偶周期都能复现的异常相位概率质量。 出处：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认
- 逻辑必需：只用提交与 C 的年龄[1s,10s)、cycle/phase、订单身份、事件等权；奇偶完整 cycle 概率向量、交叉 sign 与 TV；不是事件数分母。
- 分子/订单范围：0.5*(0.5*sign(p_even-uniform)·(p_odd-uniform)+0.5*sign(p_odd-uniform)·(p_even-uniform))；buy方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件 || sell方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件
- 分母/权重：偶周期事件数与奇周期事件数分别归一成概率；无all-order分母；事件等权；period=500ms；kernel=heat_20ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=500ms；kernel=heat_50ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=heat_20ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=heat_50ms，频率权重由cancel_phase_kernel固定
- 沪市缺口与常见程度：无逻辑必需的隐藏属性；首消息时刻按已定误差口径。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：奇偶完整cycle交叉拟合的相位TV，沿原概率归一。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。
- 改了哪个实现约定：首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。  首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。
- 与原问题的差别：原相位问题不变。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 所需相位年龄与订单身份公开；没有新增隐藏属性依赖。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935__side_buy;cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935__side_buy;cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935__side_buy;cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935__side_buy;cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935__side_sell;cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935__side_sell;cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935__side_sell;cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935__side_sell
- 证据定位：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认；静态分子/域/分母入口：因子/algobench/src/algobench/cancel_phase_factors.py:287;因子/algobench/src/algobench/cancel_phase_factors.py:461；因子/algobench/src/algobench/formal_lifecycle.py:413;因子/algobench/src/algobench/sse_reconstruction.py:314;因子/algobench/src/algobench/cancel_phase_factors.py:68；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC152 cph04 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：否：只统计年龄[1s,10s)的主动C相位；初始即成无主动C。
- 原意：衡量全部有效新订单上的相位注意力强度。 出处：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认
- 逻辑必需：只用提交与 C 的年龄[1s,10s)、cycle/phase、订单身份、事件等权；域内相位能量；实际分母是本方向合格生命周期订单数 Nv_side²×核常数。
- 分子/订单范围：Σ非零频率 multiplicity*heat_weight*(|Σcycle F|²-n)；buy方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件 || sell方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件
- 分母/权重：该方向合格生命周期新委托数N_side²*heat_normalizer；事件等权；period=500ms；kernel=heat_20ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=500ms；kernel=heat_50ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=heat_20ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=heat_50ms，频率权重由cancel_phase_kernel固定
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：域内heat能量/(Nv_side²·原核常数)，Nv_side是本方向通过原质量门的有效可见生命周期订单数。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。
- 改了哪个实现约定：唯一经济口径改动是已决定的可见方向订单域；不是双边Nv²。  唯一经济口径改动是已决定的可见方向订单域；不是双边Nv²。
- 与原问题的差别：仍是相位活动相对有效订单强度。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 按已定自动撤单和可见分母口径归2；不用时间区间抬成3。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935__side_buy;cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935__side_buy;cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935__side_buy;cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935__side_buy;cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935__side_sell;cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935__side_sell;cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935__side_sell;cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935__side_sell
- 证据定位：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认；静态分子/域/分母入口：因子/algobench/src/algobench/cancel_phase_factors.py:287;因子/algobench/src/algobench/cancel_phase_factors.py:449；因子/algobench/src/algobench/formal_lifecycle.py:413;因子/algobench/src/algobench/sse_reconstruction.py:314;因子/algobench/src/algobench/cancel_phase_factors.py:68；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC153 cph05 / 全部注册变体

分类：上一轮3；本轮A=1，B=1；自身=1。无union；自身构造1。

- 纯T是否属于原行为：否：只统计年龄[1s,10s)的主动C相位；初始即成无主动C。
- 原意：检测不同订单之间的相位集中，避免一单多次撤单自相关。 出处：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认
- 逻辑必需：只用提交与 C 的年龄[1s,10s)、cycle/phase、订单身份、事件等权；跨 order 事件对，扣同订单自贡献。
- 分子/订单范围：Σ非零频率 multiplicity*heat_weight*(|Σcycle F|²-Σorder|F_order|²)；buy方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件 || sell方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件
- 分母/权重：(n²-Σorder n_order²)*heat_normalizer；事件等权；period=500ms；kernel=heat_20ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=500ms；kernel=heat_50ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=heat_20ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=heat_50ms，频率权重由cancel_phase_kernel固定
- 沪市缺口与常见程度：无逻辑必需的隐藏属性；首消息时刻按已定误差口径。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：不同订单之间的heat核能量，扣同单自贡献。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。
- 改了哪个实现约定：首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。  首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。
- 与原问题的差别：原相位问题不变。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 所需相位年龄与订单身份公开；没有新增隐藏属性依赖。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935__side_buy;cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935__side_buy;cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935__side_buy;cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935__side_buy;cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935__side_sell;cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935__side_sell;cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935__side_sell;cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935__side_sell
- 证据定位：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认；静态分子/域/分母入口：因子/algobench/src/algobench/cancel_phase_factors.py:287;因子/algobench/src/algobench/cancel_phase_factors.py:449；因子/algobench/src/algobench/formal_lifecycle.py:413;因子/algobench/src/algobench/sse_reconstruction.py:314;因子/algobench/src/algobench/cancel_phase_factors.py:68；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC154 cph06 / 全部注册变体

分类：上一轮3；本轮A=1，B=1；自身=1。无union；自身构造1。

- 纯T是否属于原行为：否：只统计年龄[1s,10s)的主动C相位；初始即成无主动C。
- 原意：衡量20–50ms差核下的窄锐相位结构。 出处：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认
- 逻辑必需：只用提交与 C 的年龄[1s,10s)、cycle/phase、订单身份、事件等权；全部域内事件对，sharp 差核；保留有限样本负值。
- 分子/订单范围：Σ非零频率 multiplicity*sharp_weight*(|Σcycle F|²-n)；buy方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件 || sell方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件
- 分母/权重：n*(n-1)*sharp_normalizer；事件等权；period=500ms；kernel=sharp_20_50ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=sharp_20_50ms，频率权重由cancel_phase_kernel固定
- 沪市缺口与常见程度：无逻辑必需的隐藏属性；首消息时刻按已定误差口径。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：所有事件对20–50ms差核锐度，沿原分母，保留负值。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。
- 改了哪个实现约定：首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。  首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。
- 与原问题的差别：原相位问题不变。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 所需相位年龄与订单身份公开；没有新增隐藏属性依赖。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935__side_buy;cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935__side_buy;cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935__side_sell;cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935__side_sell
- 证据定位：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认；静态分子/域/分母入口：因子/algobench/src/algobench/cancel_phase_factors.py:287;因子/algobench/src/algobench/cancel_phase_factors.py:449；因子/algobench/src/algobench/formal_lifecycle.py:413;因子/algobench/src/algobench/sse_reconstruction.py:314;因子/algobench/src/algobench/cancel_phase_factors.py:68；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC155 cph07 / 全部注册变体

分类：上一轮3；本轮A=1，B=1；自身=1。无union；自身构造1。

- 纯T是否属于原行为：否：只统计年龄[1s,10s)的主动C相位；初始即成无主动C。
- 原意：衡量不同订单之间的窄锐相位结构。 出处：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认
- 逻辑必需：只用提交与 C 的年龄[1s,10s)、cycle/phase、订单身份、事件等权；跨 order 事件对，sharp 差核；扣同订单贡献。
- 分子/订单范围：Σ非零频率 multiplicity*sharp_weight*(|Σcycle F|²-Σorder|F_order|²)；buy方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件 || sell方向，提交和撤单均在窗口内、提交后[1s,10s)且生命周期资格通过的撤单事件
- 分母/权重：(n²-Σorder n_order²)*sharp_normalizer；事件等权；period=500ms；kernel=sharp_20_50ms，频率权重由cancel_phase_kernel固定 || 事件等权；period=1000ms；kernel=sharp_20_50ms，频率权重由cancel_phase_kernel固定
- 沪市缺口与常见程度：无逻辑必需的隐藏属性；首消息时刻按已定误差口径。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：跨订单20–50ms差核锐度，扣同单自贡献。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。
- 改了哪个实现约定：首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。  首消息t0沿已定时间近似；Z/R年龄0本不在年龄带，原统计无需改构造。
- 与原问题的差别：原相位问题不变。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 所需相位年龄与订单身份公开；没有新增隐藏属性依赖。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935__side_buy;cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935__side_buy;cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935__side_sell;cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935__side_sell
- 证据定位：PLAN/2026-09-01-cancel-phase-factor-library-implementation.md §0.2、§1.1、§2；方向实际分母由cancel_phase_panel/factors确认；静态分子/域/分母入口：因子/algobench/src/algobench/cancel_phase_factors.py:287;因子/algobench/src/algobench/cancel_phase_factors.py:449；因子/algobench/src/algobench/formal_lifecycle.py:413;因子/algobench/src/algobench/sse_reconstruction.py:314;因子/algobench/src/algobench/cancel_phase_factors.py:68；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC156 dm01 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：是：进场成交的尺寸匹配是本组核心；纯T必须保留。
- 原意：识别进场可成交且原申报量精确等于对手一档深度。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：A_hard 与 Q=D1；Q 的精确性是信号核心。
- 分子/订单范围：Σ本方向订单s_i；A and Q == D1；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；订单等计数，分子按布尔合同评分
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：I(A_hard且Qv=D1)；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。
- 改了哪个实现约定：Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。  Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。
- 与原问题的差别：仍是订单尺寸对公开深度的匹配及其时序变体。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 不再给Q或时间区间；百股网格、1%核、严格lag、相邻门、半衰期及分钟熵均保留。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：dm01_exact_buy;dm01_exact_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC157 dm02 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：是：进场成交的尺寸匹配是本组核心；纯T必须保留。
- 原意：识别原量恰好对应一档，且初始执行确认只吃完该一档。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：dm01 与已结束初始撮合的 E。
- 分子/订单范围：Σ本方向订单s_i；dm01 and E；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；订单等计数，分子按布尔合同评分
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：dm01·I(初始撮合已闭合且主动成交总量=一档成交量=D1)；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。
- 改了哪个实现约定：Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。  Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。
- 与原问题的差别：仍是订单尺寸对公开深度的匹配及其时序变体。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 不再给Q或时间区间；百股网格、1%核、严格lag、相邻门、半衰期及分钟熵均保留。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：dm02_confirmed_buy;dm02_confirmed_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC160 dm05 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：是：进场成交的尺寸匹配是本组核心；纯T必须保留。
- 原意：识别原量是否按100股网格向下对应对手一档深度。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：A_hard、D1>=100、Q=floor(D1/100)*100。
- 分子/订单范围：Σ本方向订单s_i；A and D1 >= 100 and Q == (D1 // 100) * 100；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；订单等计数，分子按布尔合同评分
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：I(A_hard且D1>=100且Qv=floor(D1/100)·100)；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。
- 改了哪个实现约定：Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。  Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。
- 与原问题的差别：仍是订单尺寸对公开深度的匹配及其时序变体。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 不再给Q或时间区间；百股网格、1%核、严格lag、相邻门、半衰期及分钟熵均保留。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：dm05_lot_floor_buy;dm05_lot_floor_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC161 dm06 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：是：进场成交的尺寸匹配是本组核心；纯T必须保留。
- 原意：识别原量从下方贴近一档深度的程度。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：A_hard、Q<=D1、一档下方1%线性核。
- 分子/订单范围：Σ本方向订单s_i；A * I(Q<=D1) * max(0, 1-(D1-Q)/(0.01*D1))；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；dm06：I(Q<=D1)*max(0,1-(D1-Q)/(0.01*D1))
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：A_hard·I(Qv<=D1)·max(0,1-(D1-Qv)/(0.01D1))，D1=0沿原0/不可用约定；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。
- 改了哪个实现约定：Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。  Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。
- 与原问题的差别：仍是订单尺寸对公开深度的匹配及其时序变体。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 不再给Q或时间区间；百股网格、1%核、严格lag、相邻门、半衰期及分钟熵均保留。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：dm06_soft_under_buy;dm06_soft_under_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC162 dm07 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：是：进场成交的尺寸匹配是本组核心；纯T必须保留。
- 原意：识别委托是否跟上价格未动但一秒内数量已变的新一档深度。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：dm01、严格提交前1s的 p1/D1、当前 p1/D1。
- 分子/订单范围：Σ本方向订单s_i；dm01 and D1_now != D1_lag and p1_now == p1_lag；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；订单等计数，分子按布尔合同评分
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：dm01·I(D1(t0)≠D1(t0-1s-)且p1(t0)=p1(t0-1s-))；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。
- 改了哪个实现约定：Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。  Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。
- 与原问题的差别：仍是订单尺寸对公开深度的匹配及其时序变体。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 不再给Q或时间区间；百股网格、1%核、严格lag、相邻门、半衰期及分钟熵均保留。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：dm07_fresh_match_buy;dm07_fresh_match_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC163 dm08 / 全部注册变体

分类：上一轮4；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：是：进场成交的尺寸匹配是本组核心；纯T必须保留。
- 原意：识别相邻可成交委托是否在1s内随深度变化改变尺寸并都匹配一档。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：两单 dm01、同方向可成交候选的相邻关系、原Q不同与时间门。
- 分子/订单范围：Σ本方向订单s_i；dm01 and adjacent_marketable_dm01 and gap<=1000ms and Q!=previous_Q；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；订单等计数，分子按布尔合同评分
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：本单与同方向紧邻可见可成交候选都命中dm01、t0间隔<=1s且Qv不同；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。
- 改了哪个实现约定：Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。  Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。
- 与原问题的差别：仍是订单尺寸对公开深度的匹配及其时序变体。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 不再给Q或时间区间；百股网格、1%核、严格lag、相邻门、半衰期及分钟熵均保留。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：dm08_adaptive_repeat_buy;dm08_adaptive_repeat_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC166 dm11 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：是：进场成交的尺寸匹配是本组核心；纯T必须保留。
- 原意：强调靠近09:35发生的原量一档匹配。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：dm01、原提交时间、固定60s半衰期；分母仍双边 N。
- 分子/订单范围：Σ本方向订单s_i；dm01 * 2**(-(09:35-t_submit)/60s)；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；dm11：2**(-(09:35-t_submit)/60s)
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：dm01·2^(-(09:35-t0)/60s)；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。
- 改了哪个实现约定：Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。  Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。
- 与原问题的差别：仍是订单尺寸对公开深度的匹配及其时序变体。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 不再给Q或时间区间；百股网格、1%核、严格lag、相邻门、半衰期及分钟熵均保留。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：dm11_recent_buy;dm11_recent_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC167 dm12 / 全部注册变体

分类：上一轮3；本轮A=2，B=2；自身=2。无union；自身构造2。

- 纯T是否属于原行为：是：进场成交的尺寸匹配是本组核心；纯T必须保留。
- 原意：识别一档原量匹配在五个分钟内是否持续分布。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：本方向 dm01 总数 C、五个分钟的匹配频率熵、共同双边 N。
- 分子/订单范围：C*H；C=本方向Σdm01，H=-Σp_m log(p_m)/log(5)；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；dm12：-Σp_m log(p_m)/log(5)
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：本方向dm01计数C·五个分钟命中频率熵H/Nv；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。
- 改了哪个实现约定：Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。  Qv和t0直接采用用户已定值；dm08的相邻对象是已确定排除Z后的可见经济订单候选流，不再把不可见Z作为反事实前单。
- 与原问题的差别：仍是订单尺寸对公开深度的匹配及其时序变体。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A2：统一采用用户已定主动C、Qv与首消息t0；这些是口径处理，不再因原Q/提交端点给区间。 不再给Q或时间区间；百股网格、1%核、严格lag、相邻门、半衰期及分钟熵均保留。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：dm12_persistent_buy;dm12_persistent_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

### W2.2 涉及纯T的44个基础逻辑

#### LC004 f06 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：短命被动挂单需实际显示报价；纯T也可直接证明(1-M)=0。
- 原意：识别接近本方盘口、短暂暴露后退出的被动订单。 出处：PLAN/最初构建因子.md §4 因子6
- 逻辑必需：f05 增量撤单证据、(1-M)、有效价到同侧 BBO 距离；只在乘积可能非零时需要距离。
- 分子/订单范围：Σbuy方向s_i；s_i=f05_i*(1-marketability_i)*exp(-|effective_price-same_BBO|/theta_BBO) || Σsell方向s_i；s_i=f05_i*(1-marketability_i)*exp(-|effective_price-same_BBO|/theta_BBO)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：纯T取s=0。有A的订单在实际开始显示后按pA到当时本方BBO的距离及公开主动C计算原f05×被动性×近触核；入场主动成交部分M=1，不误算成被动挂单。统一Qv和t0。
- 改了哪个实现约定：把A原始类型不明改为“公开显示报价”资格；市场余量转挂也有真实被动暴露；不再要求认证原L/U。  把A原始类型不明改为“公开显示报价”资格；市场余量转挂也有真实被动暴露；不再要求认证原L/U。
- 与原问题的差别：仍寻找近触价的短暂显示流动性；没有删除本来属于该行为的纯T。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计对象是短暂挂单，不是原始委托类型标签。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f06_touchfleet_c__side_buy__den_all_orders__win_0930_0935;f06_touchfleet_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子6；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:308；因子/algobench/src/algobench/formal_cancel_primitives.py:65;因子/algobench/src/algobench/formal_scorers.py:3172;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC006 f10 / cf

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：cf/both的纯T新单可代表撤被动任务后立即执行；rf按原存活重叠门判断。
- 原意：识别撤单与同方向、时序和数量合理的替代订单之间的软联系。 出处：PLAN/最初构建因子.md §4 因子10
- 逻辑必需：候选时序、存活/重叠门、撤量或撤前余量、新 Q；普通通道需价格距离，特殊可成交通道用 M。
- 分子/订单范围：Σbuy方向s_i；s_i=max分配到订单i的local-best撤单—重挂边质量；边质量=时间核*数量核*价格核；仅撤单先于replacement的候选 || Σsell方向s_i；s_i=max分配到订单i的local-best撤单—重挂边质量；边质量=时间核*数量核*价格核；仅撤单先于replacement的候选；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：采用P_pair公开单值候选：旧主动C，Qv数量门与核，t0/C时序；新纯T走已成交通道、M=1、价格相似因子=1，A新单按pA和公开BBO走原普通/可成交核。候选先建后local-best，边分数赋回原订单。
- 改了哪个实现约定：原类型变化/U特批门改为经济动作通道（显示被动或实际主动）；不再以未知原类型阻断同一行为。 cf：纯T新单走实际可成交通道；只要原时间/数量/方向门通过，不能因无A排除。 原类型变化/U特批门改为经济动作通道（显示被动或实际主动）；不再以未知原类型阻断同一行为。
- 与原问题的差别：仍是时间、方向、数量和经济价格状态合理的替代联系；不声称原标签门逐值一致。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 纯T可成交通道已被规则确定，不能为不需要的原限价额外造缺失。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f10_repost_cf_c__side_buy__den_all_orders__win_0930_0935;f10_repost_cf_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子10；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:530；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC007 f10 / rf

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：cf/both的纯T新单可代表撤被动任务后立即执行；rf按原存活重叠门判断。
- 原意：识别撤单与同方向、时序和数量合理的替代订单之间的软联系。 出处：PLAN/最初构建因子.md §4 因子10
- 逻辑必需：候选时序、存活/重叠门、撤量或撤前余量、新 Q；普通通道需价格距离，特殊可成交通道用 M。
- 分子/订单范围：Σbuy方向s_i；s_i=max分配到订单i的local-best撤单—重挂边质量；边质量=时间核*数量核*价格核；仅replacement先于撤单且满足存活/未提前成交重叠合同的候选 || Σsell方向s_i；s_i=max分配到订单i的local-best撤单—重挂边质量；边质量=时间核*数量核*价格核；仅replacement先于撤单且满足存活/未提前成交重叠合同的候选；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：采用P_pair公开单值候选：旧主动C，Qv数量门与核，t0/C时序；新纯T走已成交通道、M=1、价格相似因子=1，A新单按pA和公开BBO走原普通/可成交核。候选先建后local-best，边分数赋回原订单。
- 改了哪个实现约定：原类型变化/U特批门改为经济动作通道（显示被动或实际主动）；不再以未知原类型阻断同一行为。 rf：纯T若在旧C前已经全部成交，按原存活/未提前成交重叠门确定不合格；不把同刻当作同时。未闭合初始块不得宣称全成。 原类型变化/U特批门改为经济动作通道（显示被动或实际主动）；不再以未知原类型阻断同一行为。
- 与原问题的差别：仍是时间、方向、数量和经济价格状态合理的替代联系；不声称原标签门逐值一致。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 纯T可成交通道已被规则确定，不能为不需要的原限价额外造缺失。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f10_repost_rf_c__side_buy__den_all_orders__win_0930_0935;f10_repost_rf_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子10；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:530；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC008 f10 / both

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：cf/both的纯T新单可代表撤被动任务后立即执行；rf按原存活重叠门判断。
- 原意：识别撤单与同方向、时序和数量合理的替代订单之间的软联系。 出处：PLAN/最初构建因子.md §4 因子10
- 逻辑必需：候选时序、存活/重叠门、撤量或撤前余量、新 Q；普通通道需价格距离，特殊可成交通道用 M。
- 分子/订单范围：Σbuy方向s_i；s_i=max分配到订单i的local-best撤单—重挂边质量；边质量=时间核*数量核*价格核；同时纳入cancel_first与replace_first合法候选，允许跨次序竞争local-best || Σsell方向s_i；s_i=max分配到订单i的local-best撤单—重挂边质量；边质量=时间核*数量核*价格核；同时纳入cancel_first与replace_first合法候选，允许跨次序竞争local-best；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：采用P_pair公开单值候选：旧主动C，Qv数量门与核，t0/C时序；新纯T走已成交通道、M=1、价格相似因子=1，A新单按pA和公开BBO走原普通/可成交核。候选先建后local-best，边分数赋回原订单。
- 改了哪个实现约定：原类型变化/U特批门改为经济动作通道（显示被动或实际主动）；不再以未知原类型阻断同一行为。 both：两种各自合法候选合并后再local-best；不能只拼cf/rf旧赢家。 原类型变化/U特批门改为经济动作通道（显示被动或实际主动）；不再以未知原类型阻断同一行为。
- 与原问题的差别：仍是时间、方向、数量和经济价格状态合理的替代联系；不声称原标签门逐值一致。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 纯T可成交通道已被规则确定，不能为不需要的原限价额外造缺失。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f10_repost_both_c__side_buy__den_all_orders__win_0930_0935;f10_repost_both_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子10；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:530；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC009 f11 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：急迫重挂可以以纯T立即执行结束。
- 原意：识别原单本身短命且马上出现合理替代单的急迫重挂。 出处：PLAN/最初构建因子.md §4 因子11
- 逻辑必需：f10 合法边质量、旧单提交至 C 的年龄核。
- 分子/订单范围：Σbuy方向s_i；s_i=max[重挂边质量*K_hybrid(旧单提交→撤单)] || Σsell方向s_i；s_i=max[重挂边质量*K_hybrid(旧单提交→撤单)]；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：沿P_pair单值边，乘K_hybrid(旧单t0,旧C)，再按原local-best和订单max归约。
- 改了哪个实现约定：只把原类型标签门改为公开经济通道，年龄不再给区间。  只把原类型标签门改为公开经济通道，年龄不再给区间。
- 与原问题的差别：仍同时要求旧单短命与合理替代，没有只剩公开挂单子样本。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 f10的单值路径和已定t0足以支持原急迫行为。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f11_urgentrep_c__side_buy__den_all_orders__win_0930_0935;f11_urgentrep_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子11；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:539；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:4951;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC010 f12 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：纯T可能执行被撤回的剩余任务。
- 原意：识别把原订单当时的剩余任务重新部署为新单。 出处：PLAN/最初构建因子.md §4 因子12
- 逻辑必需：新原 Q/旧撤前余量的残量门及数量核、合法顺序和价格通道。
- 分子/订单范围：Σbuy方向s_i；s_i=max[残量数量基准(新Q/撤前余量)及价格/时间核的重挂边质量] || Σsell方向s_i；s_i=max[残量数量基准(新Q/撤前余量)及价格/时间核的重挂边质量]；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：P_pair数量门固定用新Qv/旧撤前公开余量（本列的10%残量门），沿原时间/数量核和可成交价格通道重选匹配。
- 改了哪个实现约定：Qv已定；旧残量由C前公开守恒，新纯T不要求价格幅度。  Qv已定；旧残量由C前公开守恒，新纯T不要求价格幅度。
- 与原问题的差别：仍是按剩余任务再部署；不再把Qv改问当成新问题。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 原问题不依赖纯T愿报到哪里的连续幅度。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f12_residrep_c__side_buy__den_all_orders__win_0930_0935;f12_residrep_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子12；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:554；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC011 f13 / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：同价刷新是显示报价撤换；纯T从未显示新报价，不属于刷新。
- 原意：识别同价或很近价格的撤单刷新。 出处：PLAN/最初构建因子.md §4 因子13
- 逻辑必需：L(-p)、新旧有效申报价差的连续指数、原匹配竞争。
- 分子/订单范围：Σbuy方向s_i；s_i=max[重挂边质量*exp(-|directed_price_change_ticks|/same_level_theta)] || Σsell方向s_i；s_i=max[重挂边质量*exp(-|directed_price_change_ticks|/same_level_theta)]；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：旧单须有被撤的显示报价，新单须有A；以pA新旧价、Qv和t0在P_pair显示子通道构候选，L(-p)×exp(-|pAnew-pAold|/theta_same)，重做原local-best；其他订单s=0并留Nv。
- 改了哪个实现约定：原L/U标签和原限价候选门改为真实显示报价；过滤A来自行为资格，不是为解决价格缺失才删活跃交易。  原L/U标签和原限价候选门改为真实显示报价；过滤A来自行为资格，不是为解决价格缺失才删活跃交易。
- 与原问题的差别：问题仍是同价刷新；原始市价余量转挂后再主动刷新也属于显示维护。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 上一轮错误把“显示报价的刷新”扩大成必须涵盖纯T原限价的反事实刷新。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f13_refresh_c__side_buy__den_all_orders__win_0930_0935;f13_refresh_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子13；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:566；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:4951;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC012 f14 / 全部注册变体

分类：上一轮4；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：买入降愿付价/卖出抬愿售价之后，仍可能马上成交。
- 原意：识别买单降价或卖单提价以节约潜在执行成本。 出处：PLAN/最初构建因子.md §4 因子14
- 逻辑必需：L(-p)、交易者新旧有效报价的有向负价差及饱和幅度。
- 分子/订单范围：Σbuy方向s_i；s_i=max[重挂边质量*sat(max(-directed_price_change_ticks,0),c_price)] || Σsell方向s_i；s_i=max[重挂边质量*sat(max(-directed_price_change_ticks,0),c_price)]；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：建议新因子S_save_exec：A replacement用原pA；纯T用最深成交价pX，Gx=side·(pX-p_old)，沿原L(-p)与sat((-Gx)+;c_price)重匹配、归约。纯T保留，价格标明为实际执行价，不填成原限价。
- 改了哪个实现约定：从设定报价的成本让步改为实际执行/显示报价成本让步。  从设定报价的成本让步改为实际执行/显示报价成本让步。
- 与原问题的差别：原问题：愿意牺牲速度，调整愿付/愿售价；新问题：实际执行或显示报价取得了多大价格改善。市场本身移动也可产生后者。
- 最深成交/扫档/饱和核审查：买单pX是原限价下界，不能证明p_new<p_old；即使pX<p_old，原限价也可高于p_old。节约方向与核可能均不同；冻结核不消除这一不可识别性。
- 分类理由与变动：上一轮4→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 同一成交可对应不同原限价，甚至原退价方向不同；目前不能证明差异只在已饱和尾部。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f14_pricesave_c__side_buy__den_all_orders__win_0930_0935;f14_pricesave_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子14；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:581；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC013 f15 / 全部注册变体

分类：上一轮4；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：纯T常是追价最激进的终点，不能删除。
- 原意：识别买单提价或卖单降价以提高成交概率。 出处：PLAN/最初构建因子.md §4 因子15
- 逻辑必需：L(-p)、原始有效报价有向正价差的连续幅度。
- 分子/订单范围：Σbuy方向s_i；s_i=max[重挂边质量*sat(max(directed_price_change_ticks,0),c_price)] || Σsell方向s_i；s_i=max[重挂边质量*sat(max(directed_price_change_ticks,0),c_price)]；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：建议S_chase_exec：A用pA，纯T用pX，Gx=side·(pX-p_old)，按原L(-p)×sat(Gx+;c_price)和原匹配归约；保留实际扫档数作执行深度核验，不把扫档数冒充愿付价。
- 改了哪个实现约定：原报价追价幅度换成已实际付出的追价幅度。  原报价追价幅度换成已实际付出的追价幅度。
- 与原问题的差别：原问题：为成交愿把报价推远多少；新问题：已执行到多激进的价位。两者相关，但未执行的价格容忍度不同。
- 最深成交/扫档/饱和核审查：K_chase原值至少K(Gx+)；但Gx可为0或很小。K(x)=1-exp(-x/c_price)，尾部误差由exp(-Gx+/c_price)控制；本轮不求值、不认定已小。
- 分类理由与变动：上一轮4→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 存在pX=p_old而原限价显著更激进的合法情形，故当前没有统一接近饱和的证明；保守归4。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f15_aggrep_c__side_buy__den_all_orders__win_0930_0935;f15_aggrep_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子15；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:596；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC014 f16 / 同价队列改善

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：本分量找同价显示报价撤换后的排队改善。无A的即时完成订单并未维持一个新同价挂单；可给ahead=0，但不能据此伪证原限价相等。
- 原意：识别保持同价却减少前排队列的改挂；须同时满足原同价条件。 出处：PLAN/最初构建因子.md §4 因子16；四分量原意由当前注册及score_queue_priority_component代码推断
- 逻辑必需：不含价格核的残量配对质量、pnew=pold、旧撤前ahead>0及新入场ahead；改善比例(旧ahead-新ahead)/旧ahead。
- 分子/订单范围：Σbuy方向s_i；s_i=max[不含价格核的残量配对质量*(I(Δp=0,new_ahead<old_ahead,old_ahead>0)*sat((old_ahead-new_ahead)/old_ahead,c_queue))] || Σsell方向s_i；s_i=max[不含价格核的残量配对质量*(I(Δp=0,new_ahead<old_ahead,old_ahead>0)*sat((old_ahead-new_ahead)/old_ahead,c_queue))]；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：仅实际显示新报价的A replacement进入同价维护分量，以pAnew=pAold、old_ahead>0和原队列比例饱和核给单值；其他新单该维护分量为0，仍留在Nv及主动终点分量中。
- 改了哪个实现约定：类型门改为真实同价显示报价；不再为纯T未知的“同原限价”造集合。  类型门改为真实同价显示报价；不再为纯T未知的“同原限价”造集合。
- 与原问题的差别：仍是同价显示报价的队列优化；纯T不被当成有新挂单的同价维护。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 单值0来自该分量的行为不适用，不能把它解释成纯T前排量未知；零队列规则继续适用于f34/f43。
- 是否需实测：是（尚未运行）。项目E3，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f16_queueimp_same_c__side_buy__den_all_orders__win_0930_0935;f16_queueimp_same_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子16；四分量原意由当前注册及score_queue_priority_component代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:628；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_structural_calibration.py:143;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC015 f16 / 价格优先改善

分类：上一轮4；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：以即时成交获得最高执行优先级，是价格追优的极端终点。
- 原意：识别通过提高报价优先级换取成交机会的幅度。 出处：PLAN/最初构建因子.md §4 因子16；四分量原意由当前注册及score_queue_priority_component代码推断
- 逻辑必需：不含价格核的残量配对质量、有向有效原价差Δp>0及其饱和幅度；经济构造不需要旧/新ahead，当前共用可观测门需另行核对。
- 分子/订单范围：Σbuy方向s_i；s_i=max[不含价格核的残量配对质量*(I(Δp>0)*sat(Δp,c_price))] || Σsell方向s_i；s_i=max[不含价格核的残量配对质量*(I(Δp>0)*sat(Δp,c_price))]；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：建议S_priceprio_exec：A用pA，纯T用pX，Gx=side·(pX-p_old)，原L(-p)·sat(Gx+;c_price)给单值；即时终点ahead=0但该价格幅度分量不依赖队列。
- 改了哪个实现约定：原M队列缺失门删除；未知原报价幅度换成实际执行追价幅度。  原M队列缺失门删除；未知原报价幅度换成实际执行追价幅度。
- 与原问题的差别：原问题是设定报价提高多少价格优先；新问题是已实际付出多少追价代价。ahead=0能说明执行优先高，不给出原限价幅度。
- 最深成交/扫档/饱和核审查：K(Gx+)可能很小；同一pX能兼容不同原限价，未知超额愿付空间未由队列0消除。
- 分类理由与变动：上一轮4→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 原c_price饱和核的下界并不全域接近1，因此保守4；不因共享primitives读队列就说价格分量需要原ahead。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f16_priceprio_c__side_buy__den_all_orders__win_0930_0935;f16_priceprio_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子16；四分量原意由当前注册及score_queue_priority_component代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:628；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_structural_calibration.py:143;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC016 f16 / 同价前排保持

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：保持前排位置需要改挂后仍有一个显示报价；已全部成交没有待保持的队列位置。
- 原意：识别改挂后仍保持同价最前排的订单。 出处：PLAN/最初构建因子.md §4 因子16；四分量原意由当前注册及score_queue_priority_component代码推断
- 逻辑必需：残量配对质量、原同价条件、旧/新ahead均不大于0；不需要连续改价幅度。
- 分子/订单范围：Σbuy方向s_i；s_i=max[不含价格核的残量配对质量*(I(Δp=0,old_ahead<=0,new_ahead<=0))] || Σsell方向s_i；s_i=max[不含价格核的残量配对质量*(I(Δp=0,old_ahead<=0,new_ahead<=0))]；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：A新报价与旧价相同且old_ahead<=0、new_ahead<=0时，原P_pair残量边分数直接赋值；不符合则0。纯T只在本维护分量0，ahead统一0的自然约定仍保留。
- 改了哪个实现约定：原类型/假设同限价门改为有实际新报价可维护；不依赖纯T原价。  原类型/假设同限价门改为有实际新报价可维护；不依赖纯T原价。
- 与原问题的差别：仍是保持同价前排显示位置，不把任务完成当成继续排队。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计按队列维护解释，纯T未显示过报价，A是行为范围。
- 是否需实测：是（尚未运行）。项目E3，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f16_frontkeep_c__side_buy__den_all_orders__win_0930_0935;f16_frontkeep_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子16；四分量原意由当前注册及score_queue_priority_component代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:628；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_structural_calibration.py:143;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC017 f16 / 优先劣化

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：本分量识别仍在等待的显示报价退到更差的价格/队列；即时全部成交没有更差的待成交优先级。
- 原意：识别退价损失价格优先级，或同价却排到更后方的调整。 出处：PLAN/最初构建因子.md §4 因子16；四分量原意由当前注册及score_queue_priority_component代码推断
- 逻辑必需：残量配对质量；退价分支用Δp<0的连续幅度；同价分支用新ahead>旧ahead的劣化比例，两个分支分别判断。
- 分子/订单范围：Σbuy方向s_i；s_i=max[不含价格核的残量配对质量*(I(Δp<0)*sat(-Δp,c_price)+I(Δp=0,new_ahead>old_ahead)*sat((new_ahead-old_ahead)/new_ahead,c_queue))] || Σsell方向s_i；s_i=max[不含价格核的残量配对质量*(I(Δp<0)*sat(-Δp,c_price)+I(Δp=0,new_ahead>old_ahead)*sat((new_ahead-old_ahead)/new_ahead,c_queue))]；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：A replacement保留原退价sat((-Δp)+)及同价队列劣化分式；纯T作为已完成终点取本劣化分量0，并统一ahead=0。旧/新公开显示价、Qv与队列都确定。
- 改了哪个实现约定：原代码按假设原限价下降即判价格优先劣化；改为实际仍显示的优先劣化。成交完成而价格更省不称作“更难成交”。  原代码按假设原限价下降即判价格优先劣化；改为实际仍显示的优先劣化。成交完成而价格更省不称作“更难成交”。
- 与原问题的差别：仍衡量实际成交位置变差；若把本分量解释成愿付报价下降本身，则应按f14另立4类，报告明示这一设计解释。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 经济优先级不能只看一个已不再排队的假设限价；采用队列/报价维护原意归3。
- 是否需实测：是（尚未运行）。项目E3，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用实际待成交位置劣化解释归3；若坚持单独度量原愿付报价下降，应采用第4类价格节约代理。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f16_priorityworse_c__side_buy__den_all_orders__win_0930_0935;f16_priorityworse_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子16；四分量原意由当前注册及score_queue_priority_component代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:628；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_structural_calibration.py:143;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC018 f19 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：它正是撤被动任务后改用主动执行；纯T不可排除。
- 原意：识别撤掉被动任务后，改用可成交新单并迅速完成。 出处：PLAN/最初构建因子.md §4 因子19
- 逻辑必需：cancel-first 残量 L(-p)、Mnew、Σ公开成交qK/原Q。
- 分子/订单范围：Σbuy方向s_i；s_i=max[不含价格核的残量边质量*新单marketability*新单execution_speed] || Σsell方向s_i；s_i=max[不含价格核的残量边质量*新单marketability*新单execution_speed]；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：P_pair只取cf残量边；新纯T的M=1，速度X=Σ公开成交q·K(t0,tT)/Qv，为单值；有A新单按公开执行/显示M规则。s=max L(-p)·M·X，沿原分子Nv。
- 改了哪个实现约定：市价类型不明改为由实际入场执行认证可成交；Qv已定，不能再说完成率不识别。  市价类型不明改为由实际入场执行认证可成交；Qv已定，不能再说完成率不识别。
- 与原问题的差别：仍是被动转主动并快速执行，未换成愿付价格问题。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 M=1、Qv、成交与时间都已确定，单值成立。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f19_c2mkt_c__side_buy__den_all_orders__win_0930_0935;f19_c2mkt_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子19；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:820；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:3271;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC019 f51 / 全部注册变体

分类：上一轮4；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：闭环可以以即时执行完成；不能统一限A。
- 原意：识别近盘口、非机械撤单、合理替代、成本或队列改善、状态响应五环齐全的主动改挂闭环。 出处：PLAN/最初构建因子.md §4 因子51
- 逻辑必需：五项同一闭环的几何平均、候选连通成员及原 horizon。
- 分子/订单范围：Σbuy方向s_i；s_i=分配到连通分量的五项几何均值(BBO接近、撤单比例与年龄、边质量、价格或排队优化、市场状态响应) || Σsell方向s_i；s_i=分配到连通分量的五项几何均值(BBO接近、撤单比例与年龄、边质量、价格或排队优化、市场状态响应)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：S_cycle_obs：旧被撤显示报价用pA，新增A用pA、纯T用pX，沿原两端BBO近触核得k_bbo；cancel_evidence按主动撤单比例与t0→C核的原GM；pair=P_pair。cost_exec=sat(|side·(p_new_obs-p_oldA)|;c_price)，queue沿原改善核且即时完成ahead=0，cost_or_queue=1-(1-cost_exec)·(1-queue)。response用R_obs；边分数=GM(k_bbo,cancel_evidence,pair,cost_or_queue,response)，再按原匹配/连通分量归约。保留全部五环与纯T，不增加未定义环。
- 改了哪个实现约定：成本/队列环和响应环从全部设定报价的经济优化强度，改成已发生的公开优化证据。  成本/队列环和响应环从全部设定报价的经济优化强度，改成已发生的公开优化证据。
- 与原问题的差别：原问题含交易者设定价格的成本/优先取舍；新问题要求公开可证实的五环闭环，不计未执行报价的额外让步。
- 最深成交/扫档/饱和核审查：任何已知环的高分都不能支配五环GM里的未知环；单边核近饱和还需整闭环贡献检验，未测不认定。
- 分类理由与变动：上一轮4→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 有些纯T队列环可精确还原，但不足以保证原五环GM中的价格/响应强度；保守4而非用区间凑3。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f51_revcycle_c__side_buy__den_all_orders__win_0930_0935;f51_revcycle_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子51；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1573；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:2896;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC022 f28 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：被动→主动切换的纯T终点应保留。
- 原意：识别订单链从提供流动性逐步转为索取流动性的执行方式切换。 出处：PLAN/最初构建因子.md §4 因子28
- 逻辑必需：首单被动、后继最大 M、累计 M 提升、链完成率和边质量。
- 分子/订单范围：Σbuy方向s_i；edge_q20*sat(n-1)*GM(首单被动性,后继最大marketability,累计marketability提升,链完成率)；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；edge_q20*sat(n-1)*GM(首单被动性,后继最大marketability,累计marketability提升,链完成率)；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：在P_pair单值图上建链；各节点M按公开执行/显示规则，Qv给完成率，沿原被动首单、后继M、正向M增量、边低分位与链长GM。
- 改了哪个实现约定：原类型/原Q约定改为已定可见任务与实际交易方式。  原类型/原Q约定改为已定可见任务与实际交易方式。
- 与原问题的差别：仍是挂单等待后转而主动完成。
- 最深成交/扫档/饱和核审查：不靠幅度近饱和或歧义稀少性成立。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 信息缺口不再制造区间；纯T给出明确主动终点。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f28_liqswitch_c__side_buy__den_all_orders__win_0930_0935;f28_liqswitch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子28；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1284；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC023 f29 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：软改挂网络包括即时执行替代单。
- 原意：衡量订单参与软关联改挂网络的强度。 出处：PLAN/最初构建因子.md §4 因子29
- 逻辑必需：节点入射边质量之和及原饱和归约。
- 分子/订单范围：Σbuy方向s_i；s_i=sat(与i相连的匹配边质量之和,theta_incident)；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；s_i=sat(与i相连的匹配边质量之和,theta_incident)；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：用P_pair全域重选匹配，按节点入射边质量和原饱和核归约。
- 改了哪个实现约定：原标签门改成经济通道，图只生成一次且可重复。  原标签门改成经济通道，图只生成一次且可重复。
- 与原问题的差别：仍是软改挂关联强度。
- 最深成交/扫档/饱和核审查：不靠幅度近饱和或歧义稀少性成立。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 候选已可单值定义，不能再以图可能不同而只给图集合。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f29_softrun_c__side_buy__den_all_orders__win_0930_0935;f29_softrun_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子29；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1317；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC024 f30 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：长改挂路径可由纯T终止。
- 原意：识别至少两条连续高质量改挂边形成的长简单路径。 出处：PLAN/最初构建因子.md §4 因子30
- 逻辑必需：严格 cf、无分支环、至少2边；GM 边质量与路径长度饱和。
- 分子/订单范围：Σbuy方向s_i；s_path=GM(路径边质量)*(1-exp(-边数/theta_length))；至少2边、无分支环、严格cancel_first的合法简单路径，否则0；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；s_path=GM(路径边质量)*(1-exp(-边数/theta_length))；至少2边、无分支环、严格cancel_first的合法简单路径，否则0；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：P_pair图保留合法cf、至少2边、唯一首尾和无分支环；路径GM边质量×原长度核，按原节点归属赋分。
- 改了哪个实现约定：不改变简单路径合同，只替换已说明的标签门。  不改变简单路径合同，只替换已说明的标签门。
- 与原问题的差别：仍是长而连续的改挂路径。
- 最深成交/扫档/饱和核审查：不靠幅度近饱和或歧义稀少性成立。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 先重做匹配，再建合法路径；不能删旧赢家。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f30_longrun_c__side_buy__den_all_orders__win_0930_0935;f30_longrun_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子30；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1339；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC025 f31 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：纯T可作为高置信路径末端。
- 原意：识别连最弱边也超过置信门槛的长改挂路径。 出处：PLAN/最初构建因子.md §4 因子31
- 逻辑必需：f30 路径资格、min(edge)>tau_hc 和长度。
- 分子/订单范围：Σbuy方向s_i；s_path=max(min(路径边质量)-tau_hc,0)/(1-tau_hc)*(1-exp(-边数/theta_length))；合法简单路径资格同f30；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；s_path=max(min(路径边质量)-tau_hc,0)/(1-tau_hc)*(1-exp(-边数/theta_length))；合法简单路径资格同f30；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：沿f30单值路径，以最弱边相对固定tau_hc的超额×长度饱和；门未过得0。
- 改了哪个实现约定：统一可见候选通道，不改tau或最弱边定义。  统一可见候选通道，不改tau或最弱边定义。
- 与原问题的差别：仍是所有环节都强的长链。
- 最深成交/扫档/饱和核审查：不靠幅度近饱和或歧义稀少性成立。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 不能用均值或候选上界替代瓶颈门。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f31_hcrun_c__side_buy__den_all_orders__win_0930_0935;f31_hcrun_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子31；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1355；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC026 f32 / 全部注册变体

分类：上一轮4；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：为完成任务持续追价的链，可在纯T处结束。
- 原意：识别链上持续、方向一致且有幅度的重新定价。 出处：PLAN/最初构建因子.md §4 因子32
- 逻辑必需：非零改价占比、方向一致性、平均绝对原价差和链质量。
- 分子/订单范围：Σbuy方向s_i；edge_mean*sat(n-1)*非零改价边占比*价格方向一致性*sat(平均绝对改价,c_price)；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；edge_mean*sat(n-1)*非零改价边占比*价格方向一致性*sat(平均绝对改价,c_price)；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：新因子S_reprice_exec用A的pA、纯T的pX计算逐边Gx；沿原非零比例、方向一致性、平均绝对价差、链质量和长度核重建单值链。
- 改了哪个实现约定：全部设定报价路径换成显示/实际执行路径。  全部设定报价路径换成显示/实际执行路径。
- 与原问题的差别：原问题：报价策略持续如何调整；新问题：实际显示或执行价格沿何方向变化，未成交的价格容忍度不在其中。
- 最深成交/扫档/饱和核审查：尝试最深成交价和实际扫档；它们不能唯一恢复未执行的原报价路径，且方向/非零门可先于饱和核改变。冻结参数下需E2量化，未测不假定接近饱和。
- 分类理由与变动：上一轮4→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 原价未知可改变符号、零改价比例和链的方向一致性，单靠幅度核接近饱和也修不好这些硬结构量。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f32_reprice_c__side_buy__den_all_orders__win_0930_0935;f32_reprice_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子32；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1387；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC027 f33 / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：设计明确动态维护相对本方BBO的目标报价，纯T没有新显示报价可维护。
- 原意：识别订单改价是否紧随 BBO 移动而非独立乱改。 出处：PLAN/最初构建因子.md §4 因子33
- 逻辑必需：委托价位移减 BBO 位移的绝对残差、非零改价和链质量。
- 分子/订单范围：Σbuy方向s_i；edge_q20*sat(n-1)*非零改价边占比*exp(-平均(委托价位移-BBO位移)绝对残差/theta_BBO)；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；edge_q20*sat(n-1)*非零改价边占比*exp(-平均(委托价位移-BBO位移)绝对残差/theta_BBO)；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：只连接真实显示报价的A节点，以pA变动减对应同侧BBO变动的残差套原核；P_pair显示候选先重匹配再建链。
- 改了哪个实现约定：原始L/U类型门换成显示报价资格；源代码误纳纯T假设报价的情形不保留。  原始L/U类型门换成显示报价资格；源代码误纳纯T假设报价的情形不保留。
- 与原问题的差别：仍是动态维护目标显示报价位置；没有把主动执行当作挂单跟随。
- 最深成交/扫档/饱和核审查：不靠幅度近饱和或歧义稀少性成立。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计§4因子33明确r_j是所维护的目标报价距离，因此A限制属于行为原意。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f33_bbofollow_c__side_buy__den_all_orders__win_0930_0935;f33_bbofollow_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子33；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1423；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC028 f34 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：已在原单后方等待、最后改为立即成交，是队列优化的自然终点。
- 原意：识别链条在数量守恒下持续改善前方排队量。 出处：PLAN/最初构建因子.md §4 因子34
- 逻辑必需：边质量、链数量守恒、旧/新 ahead 改善均值。
- 分子/订单范围：Σbuy方向s_i；edge_q20*sat(n-1)*数量守恒*平均旧/新qty_ahead改善强度；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；edge_q20*sat(n-1)*数量守恒*平均旧/新qty_ahead改善强度；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：P_pair图中对所有初始即成新单取ahead=0，A用真实FIFO；以原逐边(旧ahead-新ahead)+/旧ahead、Qv数量守恒、链质量和长度给单值。
- 改了哪个实现约定：原M队列缺失约定改为0；旧ahead=0时改善仍取0，不能造额外改善。  原M队列缺失约定改为0；旧ahead=0时改善仍取0，不能造额外改善。
- 与原问题的差别：仍是实际前方队列与成交机会改善，不需要具体纯T原限价。
- 最深成交/扫档/饱和核审查：不靠幅度近饱和或歧义稀少性成立。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 改约定可保留最强的执行终点，原价格标签不是核心。
- 是否需实测：是（尚未运行）。项目E3，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f34_queueopt_c__side_buy__den_all_orders__win_0930_0935;f34_queueopt_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子34；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:882；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC029 f35 / 全部注册变体

分类：上一轮4；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：更省价重新部署后仍可能即时成交。
- 原意：识别在数量守恒并完成任务的链条中持续节约报价成本。 出处：PLAN/最初构建因子.md §4 因子35
- 逻辑必需：完成率、数量守恒、方向一致性、累计原报价节约量。
- 分子/订单范围：Σbuy方向s_i；edge_mean*sat(n-1)*数量守恒*链完成率*价格方向一致性*sat(累计节约价差)；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；edge_mean*sat(n-1)*数量守恒*链完成率*价格方向一致性*sat(累计节约价差)；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：S_saving_exec沿P_pair图，用A/pX的实际有向节约差、Qv守恒及完成率，保持原方向一致性和节约核。
- 改了哪个实现约定：报价成本权衡换成实际执行/显示价格改善。  报价成本权衡换成实际执行/显示价格改善。
- 与原问题的差别：原问题：愿牺牲速度换更优报价；新问题：可见任务最终在更好价格完成。市场移动可能解释改善。
- 最深成交/扫档/饱和核审查：尝试最深成交价和实际扫档；它们不能唯一恢复未执行的原报价路径，且方向/非零门可先于饱和核改变。冻结参数下需E2量化，未测不假定接近饱和。
- 分类理由与变动：上一轮4→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 原报价方向与总节约量均可不识别，不能用末端成交价自动还原其意图。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f35_costsave_c__side_buy__den_all_orders__win_0930_0935;f35_costsave_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子35；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1444；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC030 f36 / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：设计明确M逐步上升，纯T是M=1的执行升级终点。
- 原意：识别链上逐渐追价或增加可成交性的执行升级。 出处：PLAN/最初构建因子.md §4 因子36
- 逻辑必需：主动改价累计幅度与 M 提升的 max、数量守恒和链质量。
- 分子/订单范围：Σbuy方向s_i；edge_mean*sat(n-1)*数量守恒*价格方向一致性*max(sat(累计主动改价),sat(累计marketability提升))；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；edge_mean*sat(n-1)*数量守恒*价格方向一致性*max(sat(累计主动改价),sat(累计marketability提升))；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：在P_pair图上分别构造两条单值升级路径：显示价格路径仅取两端都有A的边，G=side·(pAnew-pAold)，C_A沿原非零价变符号一致性；若无此边则本路径0。执行方式路径取所有边ΔM=M_v,new-M_v,old，C_M=Σ(ΔM)+/Σ|ΔM|（分母0时本路径0）。链分数=原edge_quality_mean×sat(n-1;theta_chain_length)×原Qv数量守恒×max[C_A·sat(Σ显示边G+;c_price),C_M·sat(Σ边ΔM+;c_marketability_gain)]；沿原链到订单归约。纯T以M=1保留，不添加未显示愿付价幅度。
- 改了哪个实现约定：原代码用同一个原报价方向一致性乘整个max；改为设计明示的“显示报价追价”与“实际交易方式升级”分别评价一致性，再取max。明确是同一紧迫度升级行为的新计算约定，并非旧max逐值复现。  原代码用同一个原报价方向一致性乘整个max；改为设计明示的“显示报价追价”与“实际交易方式升级”分别评价一致性，再取max。明确是同一紧迫度升级行为的新计算约定，并非旧max逐值复现。
- 与原问题的差别：仍是从等待到更主动执行的紧迫度升级，未研究未执行愿付价的额外空间；不宣称原max逐值相等。
- 最深成交/扫档/饱和核审查：未用pX代原限价；纯T已发生的M=1直接进入方式升级通道，不以冻结价格核饱和为论据。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计§4因子36直接列出M_i上升，是公开实际执行能回答的行为；无需假定核近饱和。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f36_escalate_c__side_buy__den_all_orders__win_0930_0935;f36_escalate_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子36；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1462；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC031 f37 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：纯T末端代表可见任务完成。
- 原意：识别数量可衔接的订单链是否逐步完成原始任务。 出处：PLAN/最初构建因子.md §4 因子37
- 逻辑必需：链成交总量/根节点原Q、数量守恒、链质量和长度。
- 分子/订单范围：Σbuy方向s_i；edge_mean*sat(n-1)*数量守恒*链完成率；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；edge_mean*sat(n-1)*数量守恒*链完成率；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：P_pair单值图上，原链成交量/根节点Qv及Qv守恒、边质量、长度均按原式。
- 改了哪个实现约定：Qv已定，原类型候选门由经济通道替代。  Qv已定，原类型候选门由经济通道替代。
- 与原问题的差别：仍是任务连续完成；不用原Q区间。
- 最深成交/扫档/饱和核审查：不靠幅度近饱和或歧义稀少性成立。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 没有新增原限价幅度需求。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f37_complete_c__side_buy__den_all_orders__win_0930_0935;f37_complete_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子37；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1496；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC032 f38 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：对状态变化后立即执行的响应必须保留。
- 原意：识别链条各次动作与先行市场状态变化是否持续一致。 出处：PLAN/最初构建因子.md §4 因子38
- 逻辑必需：边的原质量、逐边最大因果响应、均值和链长度。
- 分子/订单范围：Σbuy方向s_i；edge_q20*sat(n-1)*mean(各链边最佳市场状态响应，缺失按0)；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；edge_q20*sat(n-1)*mean(各链边最佳市场状态响应，缺失按0)；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：用R_obs动作原语（主动执行增量、A追退价、公开C缩量、实际队列改善）按原事件先行、核和ownership评价每条P_pair边；沿原链边低分位、长度及逐边最大可观察响应均值。
- 改了哪个实现约定：纯T响应按已采取的主动执行/零队列通道，A价格通道只评价显示报价；不再要求未展示过的假设报价。  纯T响应按已采取的主动执行/零队列通道，A价格通道只评价显示报价；不再要求未展示过的假设报价。
- 与原问题的差别：仍衡量链是否随状态而动，而非愿付价能延伸到哪里。
- 最深成交/扫档/饱和核审查：不靠幅度近饱和或歧义稀少性成立。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计是状态自适应行为；明确重写动作约定即可给单值，没有凭类型稀少性排除纯T。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f38_adaptive_c__side_buy__den_all_orders__win_0930_0935;f38_adaptive_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子38；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1514；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC033 f40 / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：冰山/补量寻找先成交的显示量和新显示报价，纯T没有补充显示量。
- 原意：识别成交后同价或近价反复补量的程序化显示流动性维护。 出处：PLAN/最初构建因子.md §4 因子40
- 逻辑必需：原 L episode、补量新 L 的数量/价格核、净边权精确匹配、简单路径。
- 分子/订单范围：Σbuy方向s_i；s_path=GM(匹配边W)*[1-exp(-匹配边数/theta_length)]；episode—新单正净权重精确匹配后，仅合法简单路径成员得分 || Σsell方向s_i；s_path=GM(匹配边W)*[1-exp(-匹配边数/theta_length)]；episode—新单正净权重精确匹配后，仅合法简单路径成员得分；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：旧episode只取已有A之后的被动成交消耗；新补量节点需A。以pA、Qv、公开消耗量和原时间/价格/数量核建净权重图，按原精确匹配和简单路径赋分。
- 改了哪个实现约定：原L资格改为实际显示报价；市场转挂也能成为真实显示补量。初始主动纯T仍可作为冲击，但不是补量节点。  原L资格改为实际显示报价；市场转挂也能成为真实显示补量。初始主动纯T仍可作为冲击，但不是补量节点。
- 与原问题的差别：仍是反复补充显示流动性；没有把用户原本要研究的pureT补量行为删掉。
- 最深成交/扫档/饱和核审查：不靠幅度近饱和或歧义稀少性成立。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 原设计“反复补充显示量”而非原始L标签是行为核心，A子域在这里就是原意。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f40_iceberg_c__side_buy__den_all_orders__win_0930_0935;f40_iceberg_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子40；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1825；因子/algobench/src/algobench/formal_structural_calibration.py:222;因子/algobench/src/algobench/formal_f40_candidates.py:85;因子/algobench/src/algobench/formal_f40_stages.py:380;因子/algobench/src/algobench/formal_f40_stages.py:571;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC034 f41 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：事件驱动的执行链允许纯T终止。
- 原意：识别响应市场事件、且申报间隔不呈等周期的改挂链。 出处：PLAN/最初构建因子.md §4 因子41
- 逻辑必需：f38 响应均值、提交间隔 CV/(1+CV)、链质量。
- 分子/订单范围：Σbuy方向s_i；edge_q20*sat(n-1)*mean(各链边最佳市场状态响应，缺失按0)*CV(提交间隔)/(1+CV)；链分数分配给成员订单(soft_run为节点分) || Σsell方向s_i；edge_q20*sat(n-1)*mean(各链边最佳市场状态响应，缺失按0)*CV(提交间隔)/(1+CV)；链分数分配给成员订单(soft_run为节点分)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：采用f38的R_obs链响应单值，乘该链t0申报间隔CV/(1+CV)，保持原链质量和长度项。
- 改了哪个实现约定：不读取未知提交时刻；采用已定t0。纯T不提供假设报价，但实际响应保留。  不读取未知提交时刻；采用已定t0。纯T不提供假设报价，但实际响应保留。
- 与原问题的差别：仍是随状态变化且非等周期的链。
- 最深成交/扫档/饱和核审查：不靠幅度近饱和或歧义稀少性成立。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 不周期性始终与同链状态响应相乘，不能因时间不唯一再给区间。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f41_reactive_c__side_buy__den_all_orders__win_0930_0935;f41_reactive_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子41；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1542；因子/algobench/src/algobench/formal_chains.py:134;因子/algobench/src/algobench/formal_scorers.py:2778;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC035 f42 / 本方BBO经典

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：按版本：BBO响应可以包括立即执行终点；targetrepair维护新显示报价，不含从未显示报价的纯T。
- 原意：识别本方最优报价变化后，存活被动订单的追价或退让响应。 出处：PLAN/最初构建因子.md §4 因子42
- 逻辑必需：公开 BBO 冲击、旧单事件时存活且被动、真实响应动作；classic/eventmatch/targetrepair 分别按自身匹配和 ownership。
- 分子/订单范围：Σbuy方向s_i；本方BBO单边变动后的追价/退让：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单；v2 BboResponseCollector以replacement唯一性约束完成全局分配 || Σsell方向s_i；本方BBO单边变动后的追价/退让：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单；v2 BboResponseCollector以replacement唯一性约束完成全局分配；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：经典和eventmatch用R_obs单值动作：A改挂用实际pA追退，主动C用真实缩量，纯T保留实际转主动的M增量/零队列通道；保持原BBO先行、存活被动、去自触发、3.11s与各版ownership和匹配。targetrepair单独按A报价给目标距离。
- 改了哪个实现约定：设计的响应是撤、重挂、切换执行方式；纯T不提供未展示愿付价，改用实际主动动作。targetrepair的原L/非市价标签改为实际显示新报价资格。 本方BBO经典版：保留原replacement唯一性的全局分配；R_obs行为约定在候选评分前生效。 设计的响应是撤、重挂、切换执行方式；纯T不提供未展示愿付价，改用实际主动动作。targetrepair的原L/非市价标签改为实际显示新报价资格。
- 与原问题的差别：仍回答BBO变化后采取的响应有多强；不把该分数解释成原限价愿意超出成交价多少。
- 最深成交/扫档/饱和核审查：先试pX追价核：只能给已付出的幅度，不能保证原限价核近饱和。本方案不据此等同原价，而按设计允许的实际转主动动作给单值；若研究目标被限定为愿付价响应幅度，应改归4，另列用户裁定。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 实际执行是响应行为，单值来自公开动作；显示目标修复只取A符合其维护目标报价的设计。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f42_bq_own_c__side_buy__den_all_orders__win_0930_0935;f42_bq_own_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子42；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:967；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:5832;因子/algobench/src/algobench/formal_scorers.py:5871;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC036 f42 / 对手BBO经典

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：按版本：BBO响应可以包括立即执行终点；targetrepair维护新显示报价，不含从未显示报价的纯T。
- 原意：识别对手最优价远离或靠近后，存活被动订单的追价或退让响应。 出处：PLAN/最初构建因子.md §4 因子42
- 逻辑必需：公开 BBO 冲击、旧单事件时存活且被动、真实响应动作；classic/eventmatch/targetrepair 分别按自身匹配和 ownership。
- 分子/订单范围：Σbuy方向s_i；对手BBO远离/靠近后的追价/退让：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单；v2 BboResponseCollector以replacement唯一性约束完成全局分配 || Σsell方向s_i；对手BBO远离/靠近后的追价/退让：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单；v2 BboResponseCollector以replacement唯一性约束完成全局分配；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：经典和eventmatch用R_obs单值动作：A改挂用实际pA追退，主动C用真实缩量，纯T保留实际转主动的M增量/零队列通道；保持原BBO先行、存活被动、去自触发、3.11s与各版ownership和匹配。targetrepair单独按A报价给目标距离。
- 改了哪个实现约定：设计的响应是撤、重挂、切换执行方式；纯T不提供未展示愿付价，改用实际主动动作。targetrepair的原L/非市价标签改为实际显示新报价资格。 对手BBO经典版：away/toward方向与原全局分配保持；纯T实际转主动不被A门删掉。 设计的响应是撤、重挂、切换执行方式；纯T不提供未展示愿付价，改用实际主动动作。targetrepair的原L/非市价标签改为实际显示新报价资格。
- 与原问题的差别：仍回答BBO变化后采取的响应有多强；不把该分数解释成原限价愿意超出成交价多少。
- 最深成交/扫档/饱和核审查：先试pX追价核：只能给已付出的幅度，不能保证原限价核近饱和。本方案不据此等同原价，而按设计允许的实际转主动动作给单值；若研究目标被限定为愿付价响应幅度，应改归4，另列用户裁定。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 实际执行是响应行为，单值来自公开动作；显示目标修复只取A符合其维护目标报价的设计。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f42_bq_opp_c__side_buy__den_all_orders__win_0930_0935;f42_bq_opp_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子42；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:967；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:5832;因子/algobench/src/algobench/formal_scorers.py:5871;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC037 f42 / 本方BBO eventmatch

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：按版本：BBO响应可以包括立即执行终点；targetrepair维护新显示报价，不含从未显示报价的纯T。
- 原意：以事件匹配识别本方BBO变化后的chase/retreat，只给实际响应动作订单评分；精确模板原意由代码推断。 出处：PLAN/最初构建因子.md §4 因子42；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断
- 逻辑必需：公开 BBO 冲击、旧单事件时存活且被动、真实响应动作；classic/eventmatch/targetrepair 分别按自身匹配和 ownership。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=own_bbo_single_side_tick_change_v1；动作profile={'aggressive': 'chase', 'retreat': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：经典和eventmatch用R_obs单值动作：A改挂用实际pA追退，主动C用真实缩量，纯T保留实际转主动的M增量/零队列通道；保持原BBO先行、存活被动、去自触发、3.11s与各版ownership和匹配。targetrepair单独按A报价给目标距离。
- 改了哪个实现约定：设计的响应是撤、重挂、切换执行方式；纯T不提供未展示愿付价，改用实际主动动作。targetrepair的原L/非市价标签改为实际显示新报价资格。 本方eventmatch：事件严格先于实际动作，old_or_new；按实际动作订单赋分，不沿整条链分摊。 设计的响应是撤、重挂、切换执行方式；纯T不提供未展示愿付价，改用实际主动动作。targetrepair的原L/非市价标签改为实际显示新报价资格。
- 与原问题的差别：仍回答BBO变化后采取的响应有多强；不把该分数解释成原限价愿意超出成交价多少。
- 最深成交/扫档/饱和核审查：先试pX追价核：只能给已付出的幅度，不能保证原限价核近饱和。本方案不据此等同原价，而按设计允许的实际转主动动作给单值；若研究目标被限定为愿付价响应幅度，应改归4，另列用户裁定。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 实际执行是响应行为，单值来自公开动作；显示目标修复只取A符合其维护目标报价的设计。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f42_bq_own_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f42_bq_own_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子42；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC038 f42 / 对手BBO eventmatch

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：按版本：BBO响应可以包括立即执行终点；targetrepair维护新显示报价，不含从未显示报价的纯T。
- 原意：以事件匹配识别对手BBO变化后的chase/retreat，只给实际响应动作订单评分；精确模板原意由代码推断。 出处：PLAN/最初构建因子.md §4 因子42；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断
- 逻辑必需：公开 BBO 冲击、旧单事件时存活且被动、真实响应动作；classic/eventmatch/targetrepair 分别按自身匹配和 ownership。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=opponent_bbo_single_side_tick_change_v1；动作profile={'away': 'chase', 'toward': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：经典和eventmatch用R_obs单值动作：A改挂用实际pA追退，主动C用真实缩量，纯T保留实际转主动的M增量/零队列通道；保持原BBO先行、存活被动、去自触发、3.11s与各版ownership和匹配。targetrepair单独按A报价给目标距离。
- 改了哪个实现约定：设计的响应是撤、重挂、切换执行方式；纯T不提供未展示愿付价，改用实际主动动作。targetrepair的原L/非市价标签改为实际显示新报价资格。 对手eventmatch：away主动、toward退让；保持原old_or_new和去自触发。 设计的响应是撤、重挂、切换执行方式；纯T不提供未展示愿付价，改用实际主动动作。targetrepair的原L/非市价标签改为实际显示新报价资格。
- 与原问题的差别：仍回答BBO变化后采取的响应有多强；不把该分数解释成原限价愿意超出成交价多少。
- 最深成交/扫档/饱和核审查：先试pX追价核：只能给已付出的幅度，不能保证原限价核近饱和。本方案不据此等同原价，而按设计允许的实际转主动动作给单值；若研究目标被限定为愿付价响应幅度，应改归4，另列用户裁定。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 实际执行是响应行为，单值来自公开动作；显示目标修复只取A符合其维护目标报价的设计。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f42_bq_opp_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f42_bq_opp_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子42；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC039 f42 / 本方BBO targetrepair

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：目标修复是新显示报价相对本方BBO位置的维护；纯T没有新显示报价可修复。
- 原意：识别本方BBO变化后，新报价是否缩短到保持旧相对偏移的目标价的距离；精确模板原意由代码推断。 出处：PLAN/最初构建因子.md §4 因子42；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断
- 逻辑必需：公开 BBO 冲击、旧单事件时存活且被动、真实响应动作；classic/eventmatch/targetrepair 分别按自身匹配和 ownership。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=own_bbo_single_side_tick_change_v1；动作profile={'aggressive': 'target_repair_own', 'retreat': 'target_repair_own'}；ownership=new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；额外门=target_changed_at_least_one_tick_v1；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1；target=事件后目标BBO+(旧有效价-事件前目标BBO)，repair=(|old-target|-|new-target|)/max(|old-target|,tick)，市场replacement不合格
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：目标p*=BBO_after+(pAold-BBO_before)；A新单按原max(|pAold-p*|-|pAnew-p*|,0)及冻结核评分，保留目标至少变化1tick、new ownership和原匹配。
- 改了哪个实现约定：原new_not_market/原L资格改为真实显示新报价；市场余量转挂若确有报价可以维护目标，纯T不作为新报价。  原new_not_market/原L资格改为真实显示新报价；市场余量转挂若确有报价可以维护目标，纯T不作为新报价。
- 与原问题的差别：仍是实际显示报价恢复目标相对距离；不研究纯T未显示的愿付价是否靠近目标。
- 最深成交/扫档/饱和核审查：先试pX追价核：只能给已付出的幅度，不能保证原限价核近饱和。本方案不据此等同原价，而按设计允许的实际转主动动作给单值；若研究目标被限定为愿付价响应幅度，应改归4，另列用户裁定。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 A限制由报价维护原意决定，不能再归4；原类型只是实现的资格约定。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f42_bq_own_targetrepair_c__side_buy__den_all_orders__win_0930_0935;f42_bq_own_targetrepair_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子42；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC040 f42 / 对手BBO targetrepair

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：目标是相对对手BBO的新显示报价位置，必须有真实报价。
- 原意：识别对手BBO变化后，新报价是否恢复其相对对手最优价的目标偏移；精确模板原意由代码推断。 出处：PLAN/最初构建因子.md §4 因子42；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断
- 逻辑必需：公开 BBO 冲击、旧单事件时存活且被动、真实响应动作；classic/eventmatch/targetrepair 分别按自身匹配和 ownership。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=opponent_bbo_single_side_tick_change_v1；动作profile={'away': 'target_repair_opp', 'toward': 'target_repair_opp'}；ownership=new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；额外门=target_changed_at_least_one_tick_v1；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1；target=事件后目标BBO+(旧有效价-事件前目标BBO)，repair=(|old-target|-|new-target|)/max(|old-target|,tick)，市场replacement不合格
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：目标p*=opponent_BBO_after+(pAold-opponent_BBO_before)，其余原目标修复距离核、1tick目标变化门、new ownership不变；只给实际显示A新报价。
- 改了哪个实现约定：原始非市价资格换成显示报价资格，不以A认证原L。  原始非市价资格换成显示报价资格，不以A认证原L。
- 与原问题的差别：仍是显示目标报价修复，纯T未发生此行为。
- 最深成交/扫档/饱和核审查：先试pX追价核：只能给已付出的幅度，不能保证原限价核近饱和。本方案不据此等同原价，而按设计允许的实际转主动动作给单值；若研究目标被限定为愿付价响应幅度，应改归4，另列用户裁定。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 实际A价格就是被维护的报价，无需纯T原限价。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f42_bq_opp_targetrepair_c__side_buy__den_all_orders__win_0930_0935;f42_bq_opp_targetrepair_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子42；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC041 f43 / 经典formal

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：插队后改为立即执行，是摆脱队列稀释的自然终点。
- 原意：识别旧单前方被新报价插队后，是否重新取得更好的优先级。 出处：PLAN/最初构建因子.md §4 因子43
- 逻辑必需：触发者在旧单前方的价格资格、事件时旧单存活/被动、replacement 队列改善及对应动作通道。
- 分子/订单范围：Σbuy方向s_i；存活旧委托qty_ahead严格增加后的排队改善：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单 || Σsell方向s_i；存活旧委托qty_ahead严格增加后的排队改善：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：所有即时成的新单ahead=0；A用真实FIFO。classic按原队列改善核。eventmatch须满足trigger排旧单前、trigger_qty>0等原门：queue=(0+trigger_qty-0)/trigger_qty=1，max(chase,queue)=1；乘原pair质量、响应核并按new ownership归约。
- 改了哪个实现约定：原M前排量缺失改0；纯T不要求知道L/M。eventmatch有已知饱和值支配，不需推断未知chase。 经典formal：old_ahead>0时纯T新ahead=0，队列改善比例确定为1，再套本版冻结饱和核；不是直接把本版分数写成1。 原M前排量缺失改0；纯T不要求知道L/M。eventmatch有已知饱和值支配，不需推断未知chase。
- 与原问题的差别：仍是被稀释后争取更优成交位置；不需要假设纯T显示过报价。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 确定的是原max单值1，而不是只给下界；oldahead=0等不符合门的情况沿原0。
- 是否需实测：是（尚未运行）。项目E3，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f43_qdformal_c__side_buy__den_all_orders__win_0930_0935;f43_qdformal_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子43；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:935；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:5832;因子/algobench/src/algobench/formal_scorers.py:5871;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC042 f43 / eventmatch priority

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：插队后改为立即执行，是摆脱队列稀释的自然终点。
- 原意：识别旧单前方被新报价插队后，是否重新取得更好的优先级。 出处：PLAN/最初构建因子.md §4 因子43；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断
- 逻辑必需：触发者在旧单前方的价格资格、事件时旧单存活/被动、replacement 队列改善及对应动作通道。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=surviving_old_order_qty_ahead_strict_increase_v1；动作profile={'matched': 'priority'}；ownership=new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1；priority在触发单价格确实排到旧单前时取max(chase,trigger_qty/max(new_ahead+trigger_qty,1))
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：所有即时成的新单ahead=0；A用真实FIFO。classic按原队列改善核。eventmatch须满足trigger排旧单前、trigger_qty>0等原门：queue=(0+trigger_qty-0)/trigger_qty=1，max(chase,queue)=1；乘原pair质量、响应核并按new ownership归约。
- 改了哪个实现约定：原M前排量缺失改0；纯T不要求知道L/M。eventmatch有已知饱和值支配，不需推断未知chase。 eventmatch priority：只有moves_ahead、正触发量等原门成立，queue才是1且支配chase；这一版才有max=1的精确结论。 原M前排量缺失改0；纯T不要求知道L/M。eventmatch有已知饱和值支配，不需推断未知chase。
- 与原问题的差别：仍是被稀释后争取更优成交位置；不需要假设纯T显示过报价。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 确定的是原max单值1，而不是只给下界；oldahead=0等不符合门的情况沿原0。
- 是否需实测：是（尚未运行）。项目E3，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f43_qdformal_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f43_qdformal_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子43；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC043 f44 / 经典

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：大成交/耗深度后立即执行是主动响应，不能删除。
- 原意：识别大成交或深度消耗后，同向加速执行、反向撤退的状态响应。 出处：PLAN/最初构建因子.md §4 因子44
- 逻辑必需：公开成交/深度触发、原被动旧单、响应数量质量、active_priority/retreat、动作归属和核。
- 分子/订单范围：Σbuy方向s_i；大额主动成交/深度消耗的同向主动和反向退让：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单 || Σsell方向s_i；大额主动成交/深度消耗的同向主动和反向退让：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：R_obs按触发方向给单值：同向纯T取已实际发生的主动性增量max(1-Mold,0)，A新单保留公开追价/主动性核；反向风险退让取真实C缩量或A退价。沿原冲击强度、pair数量核、事件核、ownership与订单max。
- 改了哪个实现约定：原max中纯T的未展示报价幅度通道改为“实际转主动”通道；不是把未知原价核当已知0，纯T仍有主动正贡献。  原max中纯T的未展示报价幅度通道改为“实际转主动”通道；不是把未知原价核当已知0，纯T仍有主动正贡献。
- 与原问题的差别：仍是公开冲击后的实际主动/退让反应；不解释为未执行愿付价格的容忍度。
- 最深成交/扫档/饱和核审查：以pX套追价核仍不能统一证明近饱和，因此不声称原max点值恢复；采用设计层的实际主动响应约定。若用户要保留原愿付价额外激进幅度，该解释属于4类候选。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计§4因子44明确包括改变被动/主动执行方式，经济问题可用公开执行回答。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f44_deplete_c__side_buy__den_all_orders__win_0930_0935;f44_deplete_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子44；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1018；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:5832;因子/algobench/src/algobench/formal_scorers.py:5871;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC044 f44 / eventmatch

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：大成交/耗深度后立即执行是主动响应，不能删除。
- 原意：识别大成交或深度消耗后，同向加速执行、反向撤退的状态响应。 出处：PLAN/最初构建因子.md §4 因子44；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断
- 逻辑必需：公开成交/深度触发、原被动旧单、响应数量质量、active_priority/retreat、动作归属和核。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=trade_normal_qty_or_same_side_top5_depletion_v1；动作profile={'aligned': 'active_priority', 'opposed': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1；active_priority=max(正向追价强度,marketability提升强度)
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：R_obs按触发方向给单值：同向纯T取已实际发生的主动性增量max(1-Mold,0)，A新单保留公开追价/主动性核；反向风险退让取真实C缩量或A退价。沿原冲击强度、pair数量核、事件核、ownership与订单max。
- 改了哪个实现约定：原max中纯T的未展示报价幅度通道改为“实际转主动”通道；不是把未知原价核当已知0，纯T仍有主动正贡献。  原max中纯T的未展示报价幅度通道改为“实际转主动”通道；不是把未知原价核当已知0，纯T仍有主动正贡献。
- 与原问题的差别：仍是公开冲击后的实际主动/退让反应；不解释为未执行愿付价格的容忍度。
- 最深成交/扫档/饱和核审查：以pX套追价核仍不能统一证明近饱和，因此不声称原max点值恢复；采用设计层的实际主动响应约定。若用户要保留原愿付价额外激进幅度，该解释属于4类候选。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计§4因子44明确包括改变被动/主动执行方式，经济问题可用公开执行回答。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f44_deplete_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f44_deplete_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子44；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC045 f45 / 收窄经典

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：收窄版是，纯T代表由maker转taker；扩大版纯T不能作为新显示挂单的退让，旧主动C仍照计。
- 原意：识别价差收窄之后，原被动订单是否通过主动执行或追价提高成交机会。 出处：PLAN/最初构建因子.md §4 因子45
- 逻辑必需：完整双侧 BBO 价差变化、active_priority 或 retreat、时序和数量质量。
- 分子/订单范围：Σbuy方向s_i；价差收窄后的主动动作：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单 || Σsell方向s_i；价差收窄后的主动动作：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：收窄以R_obs的公开转主动增量和A追价给单值；扩大以公开主动C缩量、A退价给单值。保持各版本事件门、匹配及new/old_or_new归属；纯T仍可作为触发成交。
- 改了哪个实现约定：不把无A当数据缺失；按设计收窄=taker-seeking、扩大=maker-seeking区分实际行为通道。 收窄经典：taker-seeking，纯T走已实际转主动通道，保留原归约。 不把无A当数据缺失；按设计收窄=taker-seeking、扩大=maker-seeking区分实际行为通道。
- 与原问题的差别：仍是价差变化后的交易方式调整；扩大版统计降低显示暴露，不把即时执行误称新被动报价退让。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 两个方向经济行为相反，不共用错误的A过滤或原类型要求。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f45_spread_nar_c__side_buy__den_all_orders__win_0930_0935;f45_spread_nar_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子45；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1038；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:5832;因子/algobench/src/algobench/formal_scorers.py:5871;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC046 f45 / 扩大经典

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：收窄版是，纯T代表由maker转taker；扩大版纯T不能作为新显示挂单的退让，旧主动C仍照计。
- 原意：识别价差扩大之后，原被动订单是否通过撤量或退价降低风险暴露。 出处：PLAN/最初构建因子.md §4 因子45
- 逻辑必需：完整双侧 BBO 价差变化、active_priority 或 retreat、时序和数量质量。
- 分子/订单范围：Σbuy方向s_i；价差扩大后的退让动作：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单 || Σsell方向s_i；价差扩大后的退让动作：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：收窄以R_obs的公开转主动增量和A追价给单值；扩大以公开主动C缩量、A退价给单值。保持各版本事件门、匹配及new/old_or_new归属；纯T仍可作为触发成交。
- 改了哪个实现约定：不把无A当数据缺失；按设计收窄=taker-seeking、扩大=maker-seeking区分实际行为通道。 扩大经典：maker-seeking，只对已有/新的显示暴露作主动撤量或退价；旧C不因新单纯T被丢。 不把无A当数据缺失；按设计收窄=taker-seeking、扩大=maker-seeking区分实际行为通道。
- 与原问题的差别：仍是价差变化后的交易方式调整；扩大版统计降低显示暴露，不把即时执行误称新被动报价退让。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 两个方向经济行为相反，不共用错误的A过滤或原类型要求。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f45_spread_wid_c__side_buy__den_all_orders__win_0930_0935;f45_spread_wid_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子45；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1038；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:5832;因子/algobench/src/algobench/formal_scorers.py:5871;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC047 f45 / 收窄eventmatch

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：收窄版是，纯T代表由maker转taker；扩大版纯T不能作为新显示挂单的退让，旧主动C仍照计。
- 原意：用事件匹配识别价差收窄后的active_priority新单响应；精确动作归属由代码确认。 出处：PLAN/最初构建因子.md §4 因子45；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断
- 逻辑必需：完整双侧 BBO 价差变化、active_priority 或 retreat、时序和数量质量。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=complete_bbo_spread_strict_narrowing_v1；动作profile={'matched': 'active_priority'}；ownership=new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1；active_priority=max(正向追价强度,marketability提升强度)
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：收窄以R_obs的公开转主动增量和A追价给单值；扩大以公开主动C缩量、A退价给单值。保持各版本事件门、匹配及new/old_or_new归属；纯T仍可作为触发成交。
- 改了哪个实现约定：不把无A当数据缺失；按设计收窄=taker-seeking、扩大=maker-seeking区分实际行为通道。 收窄eventmatch：new ownership，不能把旧C赋成本模板新单响应。 不把无A当数据缺失；按设计收窄=taker-seeking、扩大=maker-seeking区分实际行为通道。
- 与原问题的差别：仍是价差变化后的交易方式调整；扩大版统计降低显示暴露，不把即时执行误称新被动报价退让。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 两个方向经济行为相反，不共用错误的A过滤或原类型要求。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f45_spread_nar_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f45_spread_nar_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子45；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC048 f45 / 扩大eventmatch

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：收窄版是，纯T代表由maker转taker；扩大版纯T不能作为新显示挂单的退让，旧主动C仍照计。
- 原意：用事件匹配识别价差扩大后的retreat，动作可以是旧单撤量或新单退价。 出处：PLAN/最初构建因子.md §4 因子45；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断
- 逻辑必需：完整双侧 BBO 价差变化、active_priority 或 retreat、时序和数量质量。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=complete_bbo_spread_strict_widening_v1；动作profile={'matched': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：收窄以R_obs的公开转主动增量和A追价给单值；扩大以公开主动C缩量、A退价给单值。保持各版本事件门、匹配及new/old_or_new归属；纯T仍可作为触发成交。
- 改了哪个实现约定：不把无A当数据缺失；按设计收窄=taker-seeking、扩大=maker-seeking区分实际行为通道。 扩大eventmatch：old_or_new，按真实主动C或显示新报价的动作身份给分。 不把无A当数据缺失；按设计收窄=taker-seeking、扩大=maker-seeking区分实际行为通道。
- 与原问题的差别：仍是价差变化后的交易方式调整；扩大版统计降低显示暴露，不把即时执行误称新被动报价退让。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 两个方向经济行为相反，不共用错误的A过滤或原类型要求。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f45_spread_wid_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f45_spread_wid_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子45；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC049 f46 / 经典

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：压力翻转后可以立即执行；纯T不能全删。
- 原意：识别盘口压力翻转后，订单是否按方向追价或退让。 出处：PLAN/最初构建因子.md §4 因子46
- 逻辑必需：严格失衡过零触发、方向一致性、chase/retreat 幅度、数量质量。
- 分子/订单范围：Σbuy方向s_i；盘口不平衡翻转后的同向主动/反向退让：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单 || Σsell方向s_i；盘口不平衡翻转后的同向主动/反向退让：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：保留严格失衡过零和原冲击强度；同向用R_obs的实际主动增量/A追价，反向用主动C/A退价；按原时序、ownership和数量质量输出单值。
- 改了哪个实现约定：用已采取的方向一致动作定义响应，不追求未知原限价上的额外让步。  用已采取的方向一致动作定义响应，不追求未知原限价上的额外让步。
- 与原问题的差别：仍是失衡翻转后实际追击或撤退的反应；不变为仅显示报价样本。
- 最深成交/扫档/饱和核审查：最深成交价可给实际追价，但无全域核饱和保证；不把pX填成原限价。若将问题限定为原报价有向位移，保守转4，见裁定说明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计§4因子46指向动作的一致性，执行方式改变有直接公开证据。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f46_imbflip_c__side_buy__den_all_orders__win_0930_0935;f46_imbflip_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子46；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1054；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:5832;因子/algobench/src/algobench/formal_scorers.py:5871;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC050 f46 / eventmatch

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：压力翻转后可以立即执行；纯T不能全删。
- 原意：识别盘口压力翻转后，订单是否按方向追价或退让。 出处：PLAN/最初构建因子.md §4 因子46；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断
- 逻辑必需：严格失衡过零触发、方向一致性、chase/retreat 幅度、数量质量。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=observable_top5_imbalance_strict_sign_flip_v1；动作profile={'aligned': 'chase', 'opposed': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：保留严格失衡过零和原冲击强度；同向用R_obs的实际主动增量/A追价，反向用主动C/A退价；按原时序、ownership和数量质量输出单值。
- 改了哪个实现约定：用已采取的方向一致动作定义响应，不追求未知原限价上的额外让步。  用已采取的方向一致动作定义响应，不追求未知原限价上的额外让步。
- 与原问题的差别：仍是失衡翻转后实际追击或撤退的反应；不变为仅显示报价样本。
- 最深成交/扫档/饱和核审查：最深成交价可给实际追价，但无全域核饱和保证；不把pX填成原限价。若将问题限定为原报价有向位移，保守转4，见裁定说明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计§4因子46指向动作的一致性，执行方式改变有直接公开证据。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f46_imbflip_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f46_imbflip_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子46；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC051 f47 / 经典

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：降低挂单量、退让显示报价要求已有暴露。纯T可触发风险，也可终结执行，但无新的被动挂单退让。
- 原意：识别短时波动跳升后交易者减少暴露的响应。 出处：PLAN/最初构建因子.md §4 因子47
- 逻辑必需：原波动冲击、主动缩量/退价动作及其时刻，旧单存活/被动、数量质量。
- 分子/订单范围：Σbuy方向s_i；波动跳升后的退让：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单 || Σsell方向s_i；波动跳升后的退让：合格撤单—重挂边质量*先行冲击强度*事件到动作核*动作强度，按对应响应规则选择并投影订单；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；逐单等计数；无algo_union
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：波动冲击保持原式；在原活着的显示旧单上计公开C缩量，显示A replacement按pA退价，保持原响应核、pair质量和ownership；纯T不作新显示退让动作。
- 改了哪个实现约定：原类型及假设新限价退价门改为实际减少显示暴露；即时执行与显示风险撤回分开。  原类型及假设新限价退价门改为实际减少显示暴露；即时执行与显示风险撤回分开。
- 与原问题的差别：仍是波动上升后的挂单风险管理；旧单C不因replacement为纯T而丢失。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计§4因子47明确减少挂单量/暴露；A/C域不是因看不到价格才删的子样本。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f47_voljump_c__side_buy__den_all_orders__win_0930_0935;f47_voljump_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子47；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:1078；因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:5832;因子/algobench/src/algobench/formal_scorers.py:5871;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC052 f47 / eventmatch

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：降低挂单量、退让显示报价要求已有暴露。纯T可触发风险，也可终结执行，但无新的被动挂单退让。
- 原意：识别短时波动跳升后交易者减少暴露的响应。 出处：PLAN/最初构建因子.md §4 因子47；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断
- 逻辑必需：原波动冲击、主动缩量/退价动作及其时刻，旧单存活/被动、数量质量。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=microprice_sigma4_strict_gt_sigma32_complete32_v1；动作profile={'matched': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：波动冲击保持原式；在原活着的显示旧单上计公开C缩量，显示A replacement按pA退价，保持原响应核、pair质量和ownership；纯T不作新显示退让动作。
- 改了哪个实现约定：原类型及假设新限价退价门改为实际减少显示暴露；即时执行与显示风险撤回分开。  原类型及假设新限价退价门改为实际减少显示暴露；即时执行与显示风险撤回分开。
- 与原问题的差别：仍是波动上升后的挂单风险管理；旧单C不因replacement为纯T而丢失。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计§4因子47明确减少挂单量/暴露；A/C域不是因看不到价格才删的子样本。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f47_voljump_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f47_voljump_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/最初构建因子.md §4 因子47；精确eventmatch/targetrepair原意由formal_response_templates::RESPONSE_TEMPLATE_SPECS代码推断；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC053 f81 / 全部注册变体

分类：上一轮4；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：aligned追击/active_priority模板应包含即时成交的最激进订单。
- 原意：识别最近相邻微价格跳动的先行状态变化后，真实动作是否形成aligned=chase / opposed=retreat响应；精确模板原意由代码推断。 出处：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义
- 逻辑必需：公开 最近相邻微价格跳动 增量触发、旧单存活/被动与排除触发自身、aligned=chase / opposed=retreat、数量质量和3.11s门；不得用同名上下文静态乘积替代。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=adjacent_observable_microprice_jump_ge_one_tick_v1；动作profile={'aligned': 'chase', 'opposed': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：S_81_exec：保留最近相邻微价格跳动的严格先行触发与原old_or_new ownership，不增加8事件窗口。A用pA、纯T用pX计算Gx；aligned用K(Gx+)的实际追价，opposed用主动C的qc/rem或K((-Gx)+)的实际显示/执行退价，按原动作profile、pair/事件核和max归约。纯T保留为实际执行响应；它并非显示撤退，也不是未执行愿付价。
- 改了哪个实现约定：原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。  原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。
- 与原问题的差别：原精确模板原意由代码推断，缺少文字确认其max是否只关注交易方式；保守按含报价激进幅度解释。新问题是已实现的方向响应强度。
- 最深成交/扫档/饱和核审查：aligned的K(Gx+)可作为意愿追价核下限，但Gx可很小；opposed节约/退价方向本身可翻转，没有同样的单调下限。必须按两个分支各自冻结参数检查完整贡献与赢家，不能从实际扫档推出未执行愿付价或全域近饱和。
- 分类理由与变动：上一轮4→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 aligned chase与opposed retreat都读取有向原价变化；实际跳动与成交不能唯一确定未执行的愿付报价变化方向/幅度。原精确模板只有代码原意证据，保守采用实际执行响应代理归4。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f81_algo_recent_jump_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f81_algo_recent_jump_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC054 f66 / 全部注册变体

分类：上一轮3；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：aligned追击/active_priority模板应包含即时成交的最激进订单。
- 原意：识别8事件OFI的先行状态变化后，真实动作是否形成active_priority响应；精确模板原意由代码推断。 出处：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义
- 逻辑必需：公开 8事件OFI 增量触发、旧单存活/被动与排除触发自身、active_priority、数量质量和3.11s门；不得用同名上下文静态乘积替代。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=ofi8_online_state_increment_aligned_v1；动作profile={'aligned': 'active_priority'}；ownership=new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1；active_priority=max(正向追价强度,marketability提升强度)
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：S_66_exec：保留8事件OFI原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。
- 改了哪个实现约定：原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。  原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。
- 与原问题的差别：原精确模板原意由代码推断，缺少文字确认其max是否只关注交易方式；保守按含报价激进幅度解释。新问题是已实现的方向响应强度。
- 最深成交/扫档/饱和核审查：先用pX构造Gx和K(Gx+)；其与原限价核的剩余差最多按exp(-Gx+/theta_price)检查，但Gx可很小。实际扫档可证明执行深度，不能恢复未执行愿付空间。未量化，不凭“这类歧义很少”归3。
- 分类理由与变动：上一轮3→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 active_gain可确定不代表max(active_gain,chase)确定；一般active_gain<1，且没有所有纯T的chase均已接近饱和的证据。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f66_algo_ofi8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f66_algo_ofi8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC055 f67 / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：此opposed模板寻找显示挂单风险退让；纯T可作方向触发，不能作新显示退价，但旧C仍是动作。
- 原意：识别8事件OFI的先行状态变化后，真实动作是否形成retreat响应；精确模板原意由代码推断。 出处：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义
- 逻辑必需：公开 8事件OFI 增量触发、旧单存活/被动与排除触发自身、retreat、数量质量和3.11s门；不得用同名上下文静态乘积替代。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=ofi8_online_state_increment_opposed_v1；动作profile={'opposed': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：8事件OFI状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。
- 改了哪个实现约定：原始L/M类型门改为实际显示暴露与主动撤量；即时执行不虚构成待成交退价单。  原始L/M类型门改为实际显示暴露与主动撤量；即时执行不虚构成待成交退价单。
- 与原问题的差别：仍是逆向状态后的显示流动性撤回；这套行为解释由代码retreat模板和原风险撤退设计推断。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 没有为不可见原价保留集合；纯T排除来自该退让行为的显示前提，而非活跃交易都忽略。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f67_algo_ofi8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f67_algo_ofi8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC056 f68 / 全部注册变体

分类：上一轮3；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：aligned追击/active_priority模板应包含即时成交的最激进订单。
- 原意：识别32事件OFI的先行状态变化后，真实动作是否形成active_priority响应；精确模板原意由代码推断。 出处：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义
- 逻辑必需：公开 32事件OFI 增量触发、旧单存活/被动与排除触发自身、active_priority、数量质量和3.11s门；不得用同名上下文静态乘积替代。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=ofi32_online_state_increment_aligned_v1；动作profile={'aligned': 'active_priority'}；ownership=new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1；active_priority=max(正向追价强度,marketability提升强度)
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：S_68_exec：保留32事件OFI原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。
- 改了哪个实现约定：原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。  原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。
- 与原问题的差别：原精确模板原意由代码推断，缺少文字确认其max是否只关注交易方式；保守按含报价激进幅度解释。新问题是已实现的方向响应强度。
- 最深成交/扫档/饱和核审查：先用pX构造Gx和K(Gx+)；其与原限价核的剩余差最多按exp(-Gx+/theta_price)检查，但Gx可很小。实际扫档可证明执行深度，不能恢复未执行愿付空间。未量化，不凭“这类歧义很少”归3。
- 分类理由与变动：上一轮3→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 active_gain可确定不代表max(active_gain,chase)确定；一般active_gain<1，且没有所有纯T的chase均已接近饱和的证据。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f68_algo_ofi32_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f68_algo_ofi32_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC057 f69 / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：此opposed模板寻找显示挂单风险退让；纯T可作方向触发，不能作新显示退价，但旧C仍是动作。
- 原意：识别32事件OFI的先行状态变化后，真实动作是否形成retreat响应；精确模板原意由代码推断。 出处：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义
- 逻辑必需：公开 32事件OFI 增量触发、旧单存活/被动与排除触发自身、retreat、数量质量和3.11s门；不得用同名上下文静态乘积替代。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=ofi32_online_state_increment_opposed_v1；动作profile={'opposed': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：32事件OFI状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。
- 改了哪个实现约定：原始L/M类型门改为实际显示暴露与主动撤量；即时执行不虚构成待成交退价单。  原始L/M类型门改为实际显示暴露与主动撤量；即时执行不虚构成待成交退价单。
- 与原问题的差别：仍是逆向状态后的显示流动性撤回；这套行为解释由代码retreat模板和原风险撤退设计推断。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 没有为不可见原价保留集合；纯T排除来自该退让行为的显示前提，而非活跃交易都忽略。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f69_algo_ofi32_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f69_algo_ofi32_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC058 f70 / 全部注册变体

分类：上一轮3；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：aligned追击/active_priority模板应包含即时成交的最激进订单。
- 原意：识别8事件主动成交方向流的先行状态变化后，真实动作是否形成active_priority响应；精确模板原意由代码推断。 出处：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义
- 逻辑必需：公开 8事件主动成交方向流 增量触发、旧单存活/被动与排除触发自身、active_priority、数量质量和3.11s门；不得用同名上下文静态乘积替代。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=tradeflow8_event_position_state_increment_aligned_v1；动作profile={'aligned': 'active_priority'}；ownership=new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1；active_priority=max(正向追价强度,marketability提升强度)
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：S_70_exec：保留8事件成交流原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。
- 改了哪个实现约定：原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。  原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。
- 与原问题的差别：原精确模板原意由代码推断，缺少文字确认其max是否只关注交易方式；保守按含报价激进幅度解释。新问题是已实现的方向响应强度。
- 最深成交/扫档/饱和核审查：先用pX构造Gx和K(Gx+)；其与原限价核的剩余差最多按exp(-Gx+/theta_price)检查，但Gx可很小。实际扫档可证明执行深度，不能恢复未执行愿付空间。未量化，不凭“这类歧义很少”归3。
- 分类理由与变动：上一轮3→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 active_gain可确定不代表max(active_gain,chase)确定；一般active_gain<1，且没有所有纯T的chase均已接近饱和的证据。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f70_algo_tradeflow8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f70_algo_tradeflow8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC059 f71 / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：此opposed模板寻找显示挂单风险退让；纯T可作方向触发，不能作新显示退价，但旧C仍是动作。
- 原意：识别8事件主动成交方向流的先行状态变化后，真实动作是否形成retreat响应；精确模板原意由代码推断。 出处：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义
- 逻辑必需：公开 8事件主动成交方向流 增量触发、旧单存活/被动与排除触发自身、retreat、数量质量和3.11s门；不得用同名上下文静态乘积替代。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=tradeflow8_event_position_state_increment_opposed_v1；动作profile={'opposed': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：8事件主动成交方向流状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。
- 改了哪个实现约定：原始L/M类型门改为实际显示暴露与主动撤量；即时执行不虚构成待成交退价单。  原始L/M类型门改为实际显示暴露与主动撤量；即时执行不虚构成待成交退价单。
- 与原问题的差别：仍是逆向状态后的显示流动性撤回；这套行为解释由代码retreat模板和原风险撤退设计推断。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 没有为不可见原价保留集合；纯T排除来自该退让行为的显示前提，而非活跃交易都忽略。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f71_algo_tradeflow8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f71_algo_tradeflow8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC060 f76 / 全部注册变体

分类：上一轮4；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：aligned追击/active_priority模板应包含即时成交的最激进订单。
- 原意：识别8事件微价格趋势的先行状态变化后，真实动作是否形成chase响应；精确模板原意由代码推断。 出处：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义
- 逻辑必需：公开 8事件微价格趋势 增量触发、旧单存活/被动与排除触发自身、chase、数量质量和3.11s门；不得用同名上下文静态乘积替代。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=microprice_trend8_online_state_increment_aligned_v1；动作profile={'aligned': 'chase'}；ownership=new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：S_76_exec：保留8事件微价格趋势原触发与new ownership；A用pA、纯T用pX，Gx=side·(p_new_obs-p_oldA)，chase=K(Gx+)；乘原pair和事件核并按原动作max归约。该模板是chase-only，Mnew=1/ahead=0不额外加进原profile，也不能据此把chase写1。
- 改了哪个实现约定：原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。  原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。
- 与原问题的差别：原chase-only精确模板原意由代码推断，保守理解为原报价有向追价幅度；新问题是实际显示/执行到的追价幅度。纯T原愿付上限可能更远，经济含义相近但不相同。
- 最深成交/扫档/饱和核审查：先用pX构造Gx和K(Gx+)；其与原限价核的剩余差最多按exp(-Gx+/theta_price)检查，但Gx可很小。实际扫档可证明执行深度，不能恢复未执行愿付空间。未量化，不凭“这类歧义很少”归3。
- 分类理由与变动：上一轮4→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 该精确模板只有chase价格幅度通道，没有active_gain可支配未知原价。最深成交价和扫档确定实际执行深度，但不能恢复未执行的愿付上限；没有冻结核近饱和证据，保守4。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f76_algo_trend8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f76_algo_trend8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC061 f77 / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：此opposed模板寻找显示挂单风险退让；纯T可作方向触发，不能作新显示退价，但旧C仍是动作。
- 原意：识别8事件微价格趋势的先行状态变化后，真实动作是否形成retreat响应；精确模板原意由代码推断。 出处：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义
- 逻辑必需：公开 8事件微价格趋势 增量触发、旧单存活/被动与排除触发自身、retreat、数量质量和3.11s门；不得用同名上下文静态乘积替代。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=microprice_trend8_online_state_increment_opposed_v1；动作profile={'opposed': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：8事件微价格趋势状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。
- 改了哪个实现约定：原始L/M类型门改为实际显示暴露与主动撤量；即时执行不虚构成待成交退价单。  原始L/M类型门改为实际显示暴露与主动撤量；即时执行不虚构成待成交退价单。
- 与原问题的差别：仍是逆向状态后的显示流动性撤回；这套行为解释由代码retreat模板和原风险撤退设计推断。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 没有为不可见原价保留集合；纯T排除来自该退让行为的显示前提，而非活跃交易都忽略。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f77_algo_trend8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f77_algo_trend8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC062 f78 / 全部注册变体

分类：上一轮4；本轮A=4，B=4；自身=4。无union；自身构造4。

- 纯T是否属于原行为：是：aligned追击/active_priority模板应包含即时成交的最激进订单。
- 原意：识别32事件微价格趋势的先行状态变化后，真实动作是否形成chase响应；精确模板原意由代码推断。 出处：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义
- 逻辑必需：公开 32事件微价格趋势 增量触发、旧单存活/被动与排除触发自身、chase、数量质量和3.11s门；不得用同名上下文静态乘积替代。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=microprice_trend32_online_state_increment_aligned_v1；动作profile={'aligned': 'chase'}；ownership=new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：纯T原限价/原类型及未执行的价格容忍度不可见；Qv、t0已定，不再列为未知。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：S_78_exec：保留32事件微价格趋势原触发与new ownership；A用pA、纯T用pX，Gx=side·(p_new_obs-p_oldA)，chase=K(Gx+)；乘原pair和事件核并按原动作max归约。该模板是chase-only，Mnew=1/ahead=0不额外加进原profile，也不能据此把chase写1。
- 改了哪个实现约定：原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。  原模板的愿付价格/优先幅度，换成实际执行深度与已采取动作的强度。
- 与原问题的差别：原chase-only精确模板原意由代码推断，保守理解为原报价有向追价幅度；新问题是实际显示/执行到的追价幅度。纯T原愿付上限可能更远，经济含义相近但不相同。
- 最深成交/扫档/饱和核审查：先用pX构造Gx和K(Gx+)；其与原限价核的剩余差最多按exp(-Gx+/theta_price)检查，但Gx可很小。实际扫档可证明执行深度，不能恢复未执行愿付空间。未量化，不凭“这类歧义很少”归3。
- 分类理由与变动：上一轮4→本轮A4：原愿付报价/价格上限的连续幅度或路径不能单值识别；保留纯T并改测实际显示/执行的相近行为，明确属于改问。 该精确模板只有chase价格幅度通道，没有active_gain可支配未知原价。最深成交价和扫档确定实际执行深度，但不能恢复未执行的愿付上限；没有冻结核近饱和证据，保守4。
- 是否需实测：是（尚未运行）。项目E2，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：第4类新问题由用户决定；不启用或覆盖原登记。若未来E2证明完整因子小误差符合10-16合同，再另行评估3；现无此证明。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f78_algo_trend32_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f78_algo_trend32_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC063 f79 / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：此opposed模板寻找显示挂单风险退让；纯T可作方向触发，不能作新显示退价，但旧C仍是动作。
- 原意：识别32事件微价格趋势的先行状态变化后，真实动作是否形成retreat响应；精确模板原意由代码推断。 出处：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义
- 逻辑必需：公开 32事件微价格趋势 增量触发、旧单存活/被动与排除触发自身、retreat、数量质量和3.11s门；不得用同名上下文静态乘积替代。
- 分子/订单范围：Σ本方向action_order_id上的最大(kernel*pair_quality*profile_strength)；trigger=microprice_trend32_online_state_increment_opposed_v1；动作profile={'opposed': 'retreat'}；ownership=old_or_new（new仅replacement，old_or_new也允许旧单撤量动作；均只赋分实际动作订单）；旧单须在事件时存活且被动，剔除触发自身；事件严格先行且<=3.11s；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；pair_quality=K_hybrid*exp(-|log(新Q/撤前余量)|/theta_Q)，再乘动作强度与事件动作核；纯撤单retreat动作pair_quality=1
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：32事件微价格趋势状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。
- 改了哪个实现约定：原始L/M类型门改为实际显示暴露与主动撤量；即时执行不虚构成待成交退价单。  原始L/M类型门改为实际显示暴露与主动撤量；即时执行不虚构成待成交退价单。
- 与原问题的差别：仍是逆向状态后的显示流动性撤回；这套行为解释由代码retreat模板和原风险撤退设计推断。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 没有为不可见原价保留集合；纯T排除来自该退让行为的显示前提，而非活跃交易都忽略。
- 是否需实测：是（尚未运行）。项目E4，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用设计中的实际响应/显示维护解释归3；如果要求未执行愿付价幅度本身，则该部分须按4处理。不是靠原类型歧义稀少或价格核已饱和得出3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f79_algo_trend32_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935;f79_algo_trend32_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断；formal_response_templates.py::RESPONSE_TEMPLATE_SPECS，raw_bank_v5注册的响应模板；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6给同类状态的经济含义；静态分子/域/分母入口：因子/algobench/src/algobench/formal_scorers.py:729;因子/algobench/src/algobench/formal_response_templates.py:162；因子/algobench/src/algobench/formal_response_templates.py:491;因子/algobench/src/algobench/formal_response_templates.py:1060;因子/algobench/src/algobench/formal_response_templates.py:356;因子/algobench/src/algobench/formal_response_templates.py:2526;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_response_templates.py:2846;因子/algobench/src/algobench/formal_response_templates.py:2912；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC158 dm03 / 全部注册变体

分类：上一轮3；本轮A=5，B=5；自身=5。无union；自身构造5。

- 纯T是否属于原行为：是，而且核心正是数量已吃完一档后，仍未被执行揭示的原价格约束。
- 原意：区分数量止于一档、但交易者价格本允许进入第二档的委托。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：dm01、第二档存在、原价/原类型允许到 p2 的 R2。
- 分子/订单范围：Σ本方向订单s_i；dm01 and R2；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；订单等计数，分子按布尔合同评分
- 沪市缺口与常见程度：缺失核心原价是否允许到第二档的反事实信息；相同公开成交兼容相反目标标签。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：不提出伪还原单值。现有停用状态继续；若接口强制数值，只能将停用占位与因子值分开，不能把恒0命名为原因子。
- 改了哪个实现约定：要区分原价本可到第二档与原价不允许；Qv=D1、实际只吃一档在两种情形下完全一样。  要区分原价本可到第二档与原价不允许；Qv=D1、实际只吃一档在两种情形下完全一样。
- 与原问题的差别：没有同义的合理改法。把它改成实际成交第二档会与一档数量匹配条件脱离；A子域通常不保留其核心已全成的一档样本，也不能替代这个反事实区别。
- 最深成交/扫档/饱和核审查：不适用：这里是资格的反事实差别，不是可借连续核饱和压小的幅度误差。
- 分类理由与变动：上一轮3→本轮A5：核心是未被执行揭示的反事实原价边界；只给规则界不能还原，实际成交代理不能保留该区分，建议继续停用。 两个合法原限价/类型可产生同一公开T，目标谓词相反；规则界或未知不是单值。因子核心就是未执行的价格意图，归5。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：建议第5类并继续停用；最终由用户裁定。不用恒0、未知或区间冒充原因子。
- 登记状态：停用登记保留
- 对应列：dm03_price_room_buy;dm03_price_room_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC159 dm04 / 全部注册变体

分类：上一轮3；本轮A=5，B=5；自身=5。无union；自身构造5。

- 纯T是否属于原行为：是，而且核心正是数量已吃完一档后，仍未被执行揭示的原价格约束。
- 原意：区分原量匹配一档且价格本身封顶第一档的委托。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：dm01、第二档存在、B1=A_hard且不能到p2。
- 分子/订单范围：Σ本方向订单s_i；dm01 and B1；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；订单等计数，分子按布尔合同评分
- 沪市缺口与常见程度：缺失核心原价是否允许到第二档的反事实信息；相同公开成交兼容相反目标标签。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：不提出伪还原单值。现有停用状态继续；若接口强制数值，只能将停用占位与因子值分开，不能把恒0命名为原因子。
- 改了哪个实现约定：要区分因为原价格封顶第一档而停止，与仅因数量耗尽而停止；成交结果不能区分。  要区分因为原价格封顶第一档而停止，与仅因数量耗尽而停止；成交结果不能区分。
- 与原问题的差别：没有同义的合理改法。把它改成实际成交第二档会与一档数量匹配条件脱离；A子域通常不保留其核心已全成的一档样本，也不能替代这个反事实区别。
- 最深成交/扫档/饱和核审查：不适用：这里是资格的反事实差别，不是可借连续核饱和压小的幅度误差。
- 分类理由与变动：上一轮3→本轮A5：核心是未被执行揭示的反事实原价边界；只给规则界不能还原，实际成交代理不能保留该区分，建议继续停用。 两个合法原限价/类型可产生同一公开T，目标谓词相反；规则界或未知不是单值。因子核心就是未执行的价格意图，归5。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：建议第5类并继续停用；最终由用户裁定。不用恒0、未知或区间冒充原因子。
- 登记状态：停用登记保留
- 对应列：dm04_price_cap_buy;dm04_price_cap_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC164 dm09 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：是：前两档累计量匹配通常直接以纯T执行。
- 原意：识别原申报量精确对应前两档累计量且原价格允许第二档。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：A_hard、D2>0、R2、Q=D1+D2。
- 分子/订单范围：Σ本方向订单s_i；A and R2 and D2>0 and Q == D1+D2；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；订单等计数，分子按布尔合同评分
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：Qv按已定值。若Qv=D1+D2、D1,D2>0且闭合初始执行实际遍历p1和p2，则R2由实际执行证明为1；有A余量且Qv>已执行量时，用公开停止价/剩余挂单和当时仍在的p2判断有效执行边界。按原两档尺寸意图归约，不要求原市价子类型。
- 改了哪个实现约定：原R2的未知类型标签，改成公开已发生执行及仍显示报价的有效可达性；有足够余量却在p2前停止，不把它记为已可达两档。  原R2的未知类型标签，改成公开已发生执行及仍显示报价的有效可达性；有足够余量却在p2前停止，不把它记为已可达两档。
- 与原问题的差别：仍是可见申报量匹配两档可执行深度；不额外回答未执行的保护价容忍度。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 Qv决定以后，实际执行可以给本行为的确定单值；不能沿用上一轮原Q区间。
- 是否需实测：是（尚未运行）。项目E5，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：dm09_two_level_buy;dm09_two_level_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC165 dm10 / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；自身构造3。

- 纯T是否属于原行为：否：核心是吃完一档后有挂单余量并主动撤掉；纯T没有主动挂单撤余。
- 原意：识别申报超一档、价格封顶一档、拿到一档后主动迅速撤余的选择。 出处：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS
- 逻辑必需：Q>D1、A_hard、B1、E、初始结束后<=100ms主动全撤、无期间被动成交。
- 分子/订单范围：Σ本方向订单s_i；Q>D1 and A and B1 and E and full_remainder_cancel<=100ms and no_passive_trade；[09:30,09:35)全部通过原输入质量门的有效可见经济订单；Z排除，Qv/t0已定，分子分方向。第5类仅保留停用身份，不发布替代值。
- 分母/权重：Nv=两方向全部有效可见经济订单数；dm12原式已含Nv，不再重复除。；订单等计数，分子按布尔合同评分
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：Qv>D1，初始撮合闭合且只吃完p1，随后同价A显示余量、<=100ms主动全撤、无期间被动T；p2存在时由公开停止/显示报价界限定有效一档执行。按原方向/Nv归约；无A主动C的纯T贡献0。
- 改了哪个实现约定：原B1的原始类型/价格标签改成实际只执行一档并在该价显示余量的执行约束；R按已定政策不计主动撤余。  原B1的原始类型/价格标签改成实际只执行一档并在该价显示余量的执行约束；R按已定政策不计主动撤余。
- 与原问题的差别：仍是拿到当前一档后主动放弃剩余任务；不研究尚未执行的原保护价是否本可更远。
- 最深成交/扫档/饱和核审查：
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 设计行为可由A、T、主动C完整给单值；若用户要求反事实原价格封顶作为核心，须归4而非3，报告列此解释分界。
- 是否需实测：是（尚未运行）。项目E5，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：采用吃完一档后主动放弃余量的设计行为归3；若原价格封顶p1的反事实标签是不可删核心，则改列4，按实际停止/显示/主动C测相近行为。
- 登记状态：登记状态不变；仅分析建议
- 对应列：dm10_excess_cancel_buy;dm10_excess_cancel_sell
- 证据定位：PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md §3.2–3.4；depth_match_registry.py::TITLES/FORMULAS；静态分子/域/分母入口：因子/algobench/src/algobench/depth_match_factors.py:33;因子/algobench/src/algobench/depth_match_factors.py:108；因子/algobench/src/algobench/depth_match_panel.py:175;因子/algobench/src/algobench/depth_match_panel.py:26;因子/algobench/src/algobench/sse_reconstruction.py:333；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

### W2.3 77个上层逻辑

#### LC066 f54_algo_union_strength / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：按各成员行为资格；主动/执行类保留纯T，显示维护类的纯T0来自原意。
- 原意：衡量一张订单最强的算法化行为证据。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §5；formal_consensus.py::FORMAL_FAMILY_GROUPS、formal_proxy_bank.py::_build_raw_member_evidence
- 逻辑必需：逐单四族最大值；族内先取成员max。
- 分子/订单范围：Σbuy方向 max(L,P,C,R)=U；每族先对本族原评分成员取max，缺失成员按observability处理 || Σsell方向 max(L,P,C,R)=U；每族先对本族原评分成员取max，缺失成员按observability处理；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；max(L,P,C,R)=U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：A用第1–3类逐单单值成员；B再加入报告列明的第4类执行代理。逐族先max，再跨族max；按原side/Nv归约。
- 改了哪个实现约定：不再用区间union；A/B各有独立成员清单与身份，缺席成员不被伪称评分0。  不再用区间union；A/B各有独立成员清单与身份，缺席成员不被伪称评分0。
- 与原问题的差别：A仍度量原行为问题中可单值构造的算法证据；B增加实际执行代理，证据口径扩大。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 四族都存在，故f55–f57算术与族含义仍可成立；不能以同族多个变体凑族数。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f54_algo_union_strength__side_buy__den_all_orders__win_0930_0935;f54_algo_union_strength__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §5；formal_consensus.py::FORMAL_FAMILY_GROUPS、formal_proxy_bank.py::_build_raw_member_evidence；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:501；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC067 f55_algo_family_breadth / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：按各成员行为资格；主动/执行类保留纯T，显示维护类的纯T0来自原意。
- 原意：衡量算法化证据是否覆盖多种机制。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §5；formal_consensus.py::FORMAL_FAMILY_GROUPS、formal_proxy_bank.py::_build_raw_member_evidence
- 逻辑必需：四族分数均值，分母固定4。
- 分子/订单范围：Σbuy方向 (L+P+C+R)/4；每族先对本族原评分成员取max，缺失成员按observability处理 || Σsell方向 (L+P+C+R)/4；每族先对本族原评分成员取max，缺失成员按observability处理；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；(L+P+C+R)/4
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：A用第1–3类逐单单值成员；B再加入报告列明的第4类执行代理。逐族先max，再四族算术均值；按原side/Nv归约。
- 改了哪个实现约定：不再用区间union；A/B各有独立成员清单与身份，缺席成员不被伪称评分0。  不再用区间union；A/B各有独立成员清单与身份，缺席成员不被伪称评分0。
- 与原问题的差别：A/B都保留四个原机制族和同一族顺序统计量；B的部分族分数改成实际执行代理。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 四族都存在，故f55–f57算术与族含义仍可成立；不能以同族多个变体凑族数。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f55_algo_family_breadth__side_buy__den_all_orders__win_0930_0935;f55_algo_family_breadth__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §5；formal_consensus.py::FORMAL_FAMILY_GROUPS、formal_proxy_bank.py::_build_raw_member_evidence；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:501；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC068 f56_algo_second_strongest_family / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：按各成员行为资格；主动/执行类保留纯T，显示维护类的纯T0来自原意。
- 原意：衡量至少两个不同机制是否同时支持。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §5；formal_consensus.py::FORMAL_FAMILY_GROUPS、formal_proxy_bank.py::_build_raw_member_evidence
- 逻辑必需：四族的第二顺序统计量。
- 分子/订单范围：Σbuy方向 四族第二大值；每族先对本族原评分成员取max，缺失成员按observability处理 || Σsell方向 四族第二大值；每族先对本族原评分成员取max，缺失成员按observability处理；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；四族第二大值
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：A用第1–3类逐单单值成员；B再加入报告列明的第4类执行代理。逐族先max，再取第二强族；按原side/Nv归约。
- 改了哪个实现约定：不再用区间union；A/B各有独立成员清单与身份，缺席成员不被伪称评分0。  不再用区间union；A/B各有独立成员清单与身份，缺席成员不被伪称评分0。
- 与原问题的差别：A/B都保留四个原机制族和同一族顺序统计量；B的部分族分数改成实际执行代理。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 四族都存在，故f55–f57算术与族含义仍可成立；不能以同族多个变体凑族数。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f56_algo_second_strongest_family__side_buy__den_all_orders__win_0930_0935;f56_algo_second_strongest_family__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §5；formal_consensus.py::FORMAL_FAMILY_GROUPS、formal_proxy_bank.py::_build_raw_member_evidence；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:501；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC069 f57_algo_third_strongest_family / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：按各成员行为资格；主动/执行类保留纯T，显示维护类的纯T0来自原意。
- 原意：衡量至少三个不同机制是否同时支持。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §5；formal_consensus.py::FORMAL_FAMILY_GROUPS、formal_proxy_bank.py::_build_raw_member_evidence
- 逻辑必需：四族的第三顺序统计量。
- 分子/订单范围：Σbuy方向 四族第三大值；每族先对本族原评分成员取max，缺失成员按observability处理 || Σsell方向 四族第三大值；每族先对本族原评分成员取max，缺失成员按observability处理；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；四族第三大值
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：A用第1–3类逐单单值成员；B再加入报告列明的第4类执行代理。逐族先max，再取第三强族；按原side/Nv归约。
- 改了哪个实现约定：不再用区间union；A/B各有独立成员清单与身份，缺席成员不被伪称评分0。  不再用区间union；A/B各有独立成员清单与身份，缺席成员不被伪称评分0。
- 与原问题的差别：A/B都保留四个原机制族和同一族顺序统计量；B的部分族分数改成实际执行代理。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 四族都存在，故f55–f57算术与族含义仍可成立；不能以同族多个变体凑族数。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f57_algo_third_strongest_family__side_buy__den_all_orders__win_0930_0935;f57_algo_third_strongest_family__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §5；formal_consensus.py::FORMAL_FAMILY_GROUPS、formal_proxy_bank.py::_build_raw_member_evidence；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:501；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC070 f58_algo_spread_wide / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否集中在价差较宽的环境。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：提交前公开价差及其宽价差变换。
- 分子/订单范围：Σbuy方向 U_i*(max(spread_ticks-1,0)/max(spread_ticks,1))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(max(spread_ticks-1,0)/max(spread_ticks,1))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f58_algo_spread_wide__side_buy__den_all_orders__win_0930_0935;f58_algo_spread_wide__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:234；因子/algobench/src/algobench/formal_contexts.py:234;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC071 f59_algo_queue_crowded / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：纯T不是拥挤显示队列，但作为即时完成终点ahead=0；订单身份仍在Nv。
- 原意：算法证据是否出现在前排拥挤、相对自身尺寸不利的位置。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：ahead/(ahead+原Q+eps)，不是仅同价量。
- 分子/订单范围：Σbuy方向 U_i*(qty_ahead/(qty_ahead+原Q+eps))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(qty_ahead/(qty_ahead+原Q+eps))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：x02=ahead/(ahead+Qv+eps)，纯T所有类型ahead=0所以x02=0；A从公开FIFO取ahead。乘U_A/B后原归约。
- 改了哪个实现约定：删除原M队列missing约定，统一即时完成前排量0。  删除原M队列missing约定，统一即时完成前排量0。
- 与原问题的差别：仍度量实际排队拥挤程度，不需要原限价或原类型。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 0是已完成订单无待成交前排量的自然值，不是假装识别原类型。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E3;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f59_algo_queue_crowded__side_buy__den_all_orders__win_0930_0935;f59_algo_queue_crowded__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:244；因子/algobench/src/algobench/formal_contexts.py:244;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC072 f60_algo_opponent_thin / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=2。自身局部构造2；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：是：纯T尺寸也可相对进场前对手深度比较。
- 原意：算法证据订单相对对手深度是否较大。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：原Q/(原Q+对手TopN深度+eps)。
- 分子/订单范围：Σbuy方向 U_i*(原Q/(原Q+opponent_depth_topn+eps))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(原Q/(原Q+opponent_depth_topn+eps))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：x03=Qv/(Qv+Dopp+eps)；Dopp取t0前公开TopN深度，乘U_A/B。
- 改了哪个实现约定：直接使用已定Qv，不再给Q区间。  直接使用已定Qv，不再给Q区间。
- 与原问题的差别：仍是本单相对对手深度的尺寸。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 自身只有已定数量口径的2类变化；最终取决于union。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f60_algo_opponent_thin__side_buy__den_all_orders__win_0930_0935;f60_algo_opponent_thin__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:251；因子/algobench/src/algobench/formal_contexts.py:251;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC073 f61_algo_book_align / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据与提交前盘口有向失衡的关系；当前v2保留正负。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：side*(bid_depth-ask_depth)/(bid_depth+ask_depth)。
- 分子/订单范围：Σbuy方向 U_i*(side*(bid_depth_topn-ask_depth_topn)/(bid_depth_topn+ask_depth_topn))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(side*(bid_depth_topn-ask_depth_topn)/(bid_depth_topn+ask_depth_topn))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f61_algo_book_align__side_buy__den_all_orders__win_0930_0935;f61_algo_book_align__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:263；因子/algobench/src/algobench/formal_contexts.py:263;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC074 f62_algo_book_oppose / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据与盘口失衡幅度的关系；当前v2为绝对值。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：盘口有向失衡的绝对值，不再按名称猜成反向正部。
- 分子/订单范围：Σbuy方向 U_i*(|side*(bid_depth_topn-ask_depth_topn)/(bid_depth_topn+ask_depth_topn)|)；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(|side*(bid_depth_topn-ask_depth_topn)/(bid_depth_topn+ask_depth_topn)|)；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f62_algo_book_oppose__side_buy__den_all_orders__win_0930_0935;f62_algo_book_oppose__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:263；因子/algobench/src/algobench/formal_contexts.py:263;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC075 f63_algo_passive_neartouch / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：近触价被动供给需要真实显示报价；纯T的被动贡献0。
- 原意：算法证据是否以近盘口的被动报价提供流动性。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：距本侧BBO<=1tick、类型L/U及(1-M)。
- 分子/订单范围：Σbuy方向 U_i*(I(有效价距同侧BBO<=1tick且类型L/U)*(1-marketability))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(I(有效价距同侧BBO<=1tick且类型L/U)*(1-marketability))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：纯T M=1因而passive=0；A以pA、本方BBO和公开软M形成近触passive；再乘U_A/B。
- 改了哪个实现约定：原L/U原始类型门改为公开显示报价，实际初始已执行部分不算被动供给。  原L/U原始类型门改为公开显示报价，实际初始已执行部分不算被动供给。
- 与原问题的差别：仍是近触价显示流动性，A域是原行为范围。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 无需认证A原L，也没有因缺失原价删掉应研究的主动行为。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f63_algo_passive_neartouch__side_buy__den_all_orders__win_0930_0935;f63_algo_passive_neartouch__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:283；因子/algobench/src/algobench/formal_contexts.py:283;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC076 f64_algo_stale_quote_250ms / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据在同侧最优报价已持续较久时是否出现。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：公开同侧BBO年龄与0.25s指数尺度。
- 分子/订单范围：Σbuy方向 U_i*(1-exp(-同侧报价年龄/0.25s))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(1-exp(-同侧报价年龄/0.25s))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f64_algo_stale_quote_250ms__side_buy__den_all_orders__win_0930_0935;f64_algo_stale_quote_250ms__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:334；因子/algobench/src/algobench/formal_contexts.py:334;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC077 f65_algo_stale_quote_1000ms / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：在1s尺度的陈旧报价环境中观察算法证据。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：公开同侧BBO年龄与1s指数尺度。
- 分子/订单范围：Σbuy方向 U_i*(1-exp(-同侧报价年龄/1s))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(1-exp(-同侧报价年龄/1s))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f65_algo_stale_quote_1000ms__side_buy__den_all_orders__win_0930_0935;f65_algo_stale_quote_1000ms__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:334；因子/algobench/src/algobench/formal_contexts.py:334;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC078 f66_algo_ofi8_align / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否顺着短事件订单簿流。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：前8步公开OFI的同向正部及公开深度归一。
- 分子/订单范围：Σbuy方向 U_i*(max(side*OFI8/(|OFI8|+双侧TopN深度+eps),0))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(max(side*OFI8/(|OFI8|+双侧TopN深度+eps),0))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f66_algo_ofi8_align__side_buy__den_all_orders__win_0930_0935;f66_algo_ofi8_align__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:352；因子/algobench/src/algobench/formal_contexts.py:352;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC079 f67_algo_ofi8_oppose / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否逆着短事件订单簿流。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：前8步公开OFI的反向正部及公开深度归一。
- 分子/订单范围：Σbuy方向 U_i*(max(-side*OFI8/(|OFI8|+双侧TopN深度+eps),0))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(max(-side*OFI8/(|OFI8|+双侧TopN深度+eps),0))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f67_algo_ofi8_oppose__side_buy__den_all_orders__win_0930_0935;f67_algo_ofi8_oppose__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:352；因子/algobench/src/algobench/formal_contexts.py:352;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC080 f68_algo_ofi32_align / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否顺着较长事件订单簿流。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：前32步公开OFI同向正部及公开深度。
- 分子/订单范围：Σbuy方向 U_i*(max(side*OFI32/(|OFI32|+双侧TopN深度+eps),0))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(max(side*OFI32/(|OFI32|+双侧TopN深度+eps),0))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f68_algo_ofi32_align__side_buy__den_all_orders__win_0930_0935;f68_algo_ofi32_align__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:352；因子/algobench/src/algobench/formal_contexts.py:352;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC081 f69_algo_ofi32_oppose / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否逆着较长事件订单簿流。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：前32步公开OFI反向正部及公开深度。
- 分子/订单范围：Σbuy方向 U_i*(max(-side*OFI32/(|OFI32|+双侧TopN深度+eps),0))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(max(-side*OFI32/(|OFI32|+双侧TopN深度+eps),0))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f69_algo_ofi32_oppose__side_buy__den_all_orders__win_0930_0935;f69_algo_ofi32_oppose__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:352；因子/algobench/src/algobench/formal_contexts.py:352;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC082 f70_algo_tradeflow8_align / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否与近期主动成交方向流一致。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：当前消费者的8事件实际成交方向流及归一；采用当前注册/代码口径。
- 分子/订单范围：Σbuy方向 U_i*(max(side*signed_tradeflow8/(absolute_tradeflow8+eps),0))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(max(side*signed_tradeflow8/(absolute_tradeflow8+eps),0))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f70_algo_tradeflow8_align__side_buy__den_all_orders__win_0930_0935;f70_algo_tradeflow8_align__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:378；因子/algobench/src/algobench/formal_contexts.py:378;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC083 f71_algo_tradeflow8_oppose / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否与近期主动成交方向流相反。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：当前消费者的8事件成交方向流反向正部。
- 分子/订单范围：Σbuy方向 U_i*(max(-side*signed_tradeflow8/(absolute_tradeflow8+eps),0))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(max(-side*signed_tradeflow8/(absolute_tradeflow8+eps),0))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f71_algo_tradeflow8_oppose__side_buy__den_all_orders__win_0930_0935;f71_algo_tradeflow8_oppose__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:378；因子/algobench/src/algobench/formal_contexts.py:378;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC084 f72_algo_aggressive / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：是：纯T是主动索取流动性核心。
- 原意：算法证据是否表现为主动索取流动性。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：原软marketability M；不能统一替换为有无初始成交。
- 分子/订单范围：Σbuy方向 U_i*(marketability：M=1；L/U按有效委托价对对手BBO的非负距离指数衰减)；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(marketability：M=1；L/U按有效委托价对对手BBO的非负距离指数衰减)；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：M_v：初始主动执行订单为1；无初始主动执行的A按pA对t0对手BBO的原软可成交性。s=U_A/B·M_v。
- 改了哪个实现约定：用实际执行与显示报价的经济主动性代替原始类型标签。  用实际执行与显示报价的经济主动性代替原始类型标签。
- 与原问题的差别：仍衡量主动索取/接近可成交的行为，不研究未执行愿付价格上限。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 所有输入公开，单值；保留纯T的最高可成交性。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f72_algo_aggressive__side_buy__den_all_orders__win_0930_0935;f72_algo_aggressive__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:283；因子/algobench/src/algobench/formal_contexts.py:283;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC085 f73_algo_depth_consuming / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：是：纯T通常直接消耗深度，不能因无A排除。
- 原意：算法证据是否快速消耗较多对手深度。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：M*sat((Q*execution_speed)/Dopp)，快成交量核为核心。
- 分子/订单范围：Σbuy方向 U_i*(marketability*[1-exp(-(原Q*execution_speed)/(对手深度*c_depth))])；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(marketability*[1-exp(-(原Q*execution_speed)/(对手深度*c_depth))])；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：B_i=Σ本单公开成交q·K(t0,tT)；x16=M_v·[1-exp(-B_i/(Dopp·c_depth))]，再乘U_A/B。严格按原冻结核与截止。
- 改了哪个实现约定：先代数消去Q×speed中的Q；M用公开执行/显示约定。  先代数消去Q×speed中的Q；M用公开执行/显示约定。
- 与原问题的差别：仍是实际快速深度消耗；没有把Qv完成率与原Q误差混入。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 Q×speed=ΣqK，原Q逻辑上不需要；也不需要把成交档价当原限价。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f73_algo_depth_consuming__side_buy__den_all_orders__win_0930_0935;f73_algo_depth_consuming__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:396；因子/algobench/src/algobench/formal_contexts.py:396;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_scorers.py:1168;因子/algobench/src/algobench/formal_scorers.py:3271;因子/algobench/src/algobench/formal_lifecycle.py:328；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC086 f74_algo_multilevel_sweep / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：是：多档纯T是扫档的核心样本。
- 原意：算法证据是否快速扫过多个实际成交价位。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：M、ΣqK/原Q、真实trade_events成交档数。
- 分子/订单范围：Σbuy方向 U_i*(marketability*min(1,execution_speed)*sat(实际成交价格档数-1,c_level))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(marketability*min(1,execution_speed)*sat(实际成交价格档数-1,c_level))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：x17=M_v·min(1,ΣqK/Qv)·sat(实际T价格去重档数-1;c_level)；乘U_A/B。
- 改了哪个实现约定：类型可成交性由已发生执行确定；Qv已定，档数用真实成交价。  类型可成交性由已发生执行确定；Qv已定，档数用真实成交价。
- 与原问题的差别：仍是跨档快速执行，没有改成愿付价距离。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 实际扫档行为全部公开，单值构造无需饱和近似。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f74_algo_multilevel_sweep__side_buy__den_all_orders__win_0930_0935;f74_algo_multilevel_sweep__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:396；因子/algobench/src/algobench/formal_contexts.py:396;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_scorers.py:1210;因子/algobench/src/algobench/formal_scorers.py:3271;因子/algobench/src/algobench/formal_lifecycle.py:328；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC087 f75_algo_instant_fill / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=2。自身局部构造2；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：是：即时完成订单应被保留。
- 原意：算法证据订单提交后有多大比例迅速成交。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：Σ实际成交qK/原Q，含未完成原任务。
- 分子/订单范围：Σbuy方向 U_i*(execution_speed=Σ实际成交q*K_hybrid(提交→成交)/原Q)；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(execution_speed=Σ实际成交q*K_hybrid(提交→成交)/原Q)；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：原Z/R和原申报量不可见，但已定排除自动C并统一Qv；逻辑所需量已明确，无待求区间。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：x18=Σq·K(t0,tT)/Qv，按原clip与horizon；再乘U_A/B。
- 改了哪个实现约定：Qv/t0直接沿已定值；没有P类型/原价需求。  Qv/t0直接沿已定值；没有P类型/原价需求。
- 与原问题的差别：仍是可见任务快速成交比例。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 上一轮原Q区间已不适用；自身2，最终随union。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f75_algo_instant_fill__side_buy__den_all_orders__win_0930_0935;f75_algo_instant_fill__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:396；因子/algobench/src/algobench/formal_contexts.py:396;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_scorers.py:1155;因子/algobench/src/algobench/formal_scorers.py:3271;因子/algobench/src/algobench/formal_lifecycle.py:328；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC088 f76_algo_trend8_align / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否顺短事件微价格趋势。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：前8步公开微价格、价差和side。
- 分子/订单范围：Σbuy方向 U_i*(max(side*tanh((mu_now-mu_8步前)/max(spread,tick)),0))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(max(side*tanh((mu_now-mu_8步前)/max(spread,tick)),0))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f76_algo_trend8_align__side_buy__den_all_orders__win_0930_0935;f76_algo_trend8_align__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:408；因子/algobench/src/algobench/formal_contexts.py:408;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC089 f77_algo_trend8_oppose / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否逆短事件微价格趋势。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：前8步公开微价格的反向趋势正部。
- 分子/订单范围：Σbuy方向 U_i*(max(-side*tanh((mu_now-mu_8步前)/max(spread,tick)),0))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(max(-side*tanh((mu_now-mu_8步前)/max(spread,tick)),0))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f77_algo_trend8_oppose__side_buy__den_all_orders__win_0930_0935;f77_algo_trend8_oppose__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:408；因子/algobench/src/algobench/formal_contexts.py:408;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC090 f78_algo_trend32_align / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否顺较长事件微价格趋势。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：前32步公开微价格趋势同向正部。
- 分子/订单范围：Σbuy方向 U_i*(max(side*tanh((mu_now-mu_32步前)/max(spread,tick)),0))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(max(side*tanh((mu_now-mu_32步前)/max(spread,tick)),0))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f78_algo_trend32_align__side_buy__den_all_orders__win_0930_0935;f78_algo_trend32_align__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:408；因子/algobench/src/algobench/formal_contexts.py:408;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC091 f79_algo_trend32_oppose / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否逆较长事件微价格趋势。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：前32步公开微价格趋势反向正部。
- 分子/订单范围：Σbuy方向 U_i*(max(-side*tanh((mu_now-mu_32步前)/max(spread,tick)),0))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(max(-side*tanh((mu_now-mu_32步前)/max(spread,tick)),0))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f79_algo_trend32_oppose__side_buy__den_all_orders__win_0930_0935;f79_algo_trend32_oppose__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:408；因子/algobench/src/algobench/formal_contexts.py:408;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC092 f80_algo_short_volatility / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否出现在局部高波动状态。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：前8步公开微价格标准化RMS的有界变换。
- 分子/订单范围：Σbuy方向 U_i*(前8步标准化微价格变化RMS/(1+RMS))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(前8步标准化微价格变化RMS/(1+RMS))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f80_algo_short_volatility__side_buy__den_all_orders__win_0930_0935;f80_algo_short_volatility__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:433；因子/algobench/src/algobench/formal_contexts.py:433;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC093 f81_algo_recent_jump / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据是否紧随最近的价格跳动状态。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：前8事件公开jump_strength最大值；这是上下文，不是eventmatch响应。
- 分子/订单范围：Σbuy方向 U_i*(前8步jump_strength的最大值)；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(前8步jump_strength的最大值)；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f81_algo_recent_jump__side_buy__den_all_orders__win_0930_0935;f81_algo_recent_jump__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:433；因子/algobench/src/algobench/formal_contexts.py:433;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC094 f82_algo_same_book_frontloaded / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据与双侧深度共同前置程度的关系；按当前v2解释。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：两侧按价格距离核加权深度/总深度的均值。
- 分子/订单范围：Σbuy方向 U_i*((本方frontloaded+对手frontloaded)/2；frontloaded为按价格距离核加权深度/总深度)；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*((本方frontloaded+对手frontloaded)/2；frontloaded为按价格距离核加权深度/总深度)；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f82_algo_same_book_frontloaded__side_buy__den_all_orders__win_0930_0935;f82_algo_same_book_frontloaded__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:451；因子/algobench/src/algobench/formal_contexts.py:451;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC095 f83_algo_opponent_book_frontloaded / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据与本侧相对对侧的前置深度差的关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：本方frontloaded减对手frontloaded，保留符号。
- 分子/订单范围：Σbuy方向 U_i*(本方frontloaded-对手frontloaded)；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(本方frontloaded-对手frontloaded)；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f83_algo_opponent_book_frontloaded__side_buy__den_all_orders__win_0930_0935;f83_algo_opponent_book_frontloaded__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:451；因子/algobench/src/algobench/formal_contexts.py:451;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC096 f84_algo_same_best_thickness / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据与双侧一档相对厚度的关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：(本方一档量-对手一档量)/两侧一档总量。
- 分子/订单范围：Σbuy方向 U_i*((same_best_qty-opponent_best_qty)/(same_best_qty+opponent_best_qty))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*((same_best_qty-opponent_best_qty)/(same_best_qty+opponent_best_qty))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f84_algo_same_best_thickness__side_buy__den_all_orders__win_0930_0935;f84_algo_same_best_thickness__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:468；因子/algobench/src/algobench/formal_contexts.py:468;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC097 f85_algo_opponent_best_thickness / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按全部有效可见订单的公开状态取值，纯T以t0前公开状态参与。
- 原意：算法证据与双侧一档总厚度的关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对
- 逻辑必需：1-exp(-两侧一档总量/depth_scale)。
- 分子/订单范围：Σbuy方向 U_i*(1-exp(-(same_best_qty+opponent_best_qty)/depth_scale))；context或U不可观测时raw_bank贡献置0 || Σsell方向 U_i*(1-exp(-(same_best_qty+opponent_best_qty)/depth_scale))；context或U不可观测时raw_bank贡献置0；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U=max四族max，共63成员
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。
- 改了哪个实现约定：自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。  自身不需原价或类型；时刻直接用t0，源列的signed/magnitude、相对/绝对深度版本不凭列名猜。
- 与原问题的差别：自身问题不变；A、B差异只通过union与已定经济订单域。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这是仅通过union受影响的上层，A归3、B归4；不能把同号eventmatch的缺口搬到静态上下文。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f85_algo_opponent_best_thickness__side_buy__den_all_orders__win_0930_0935;f85_algo_opponent_best_thickness__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §6；当前v2精确有向/共同/相对状态由formal_contexts.py::build_order_contexts代码核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:496;因子/algobench/src/algobench/formal_contexts.py:468；因子/algobench/src/algobench/formal_contexts.py:468;因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC098 f87_algo_return_excess_kurtosis / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与窗口收益尾厚程度的关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：1s标准化微价格变化、样本/方差及0.8覆盖门；excess/(1+abs(excess))。
- 分子/订单范围：(excess_kurtosis/(1+|excess_kurtosis|))*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || (excess_kurtosis/(1+|excess_kurtosis|))*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。
- 改了哪个实现约定：自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。  自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 只通过union受影响；本轮未重评参数或运行窗口计算。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f87_algo_return_excess_kurtosis__side_buy__den_all_orders__win_0930_0935;f87_algo_return_excess_kurtosis__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:56；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC099 f88_algo_realized_semivariance_balance / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与上行/下行已实现波动相对强弱的关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：1s正负平方和、冻结lambda_RV与覆盖门。
- 分子/订单范围：((RV_plus-RV_minus)/(RV_plus+RV_minus+n*lambda_RV))*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || ((RV_plus-RV_minus)/(RV_plus+RV_minus+n*lambda_RV))*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。
- 改了哪个实现约定：自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。  自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 只通过union受影响；本轮未重评参数或运行窗口计算。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f88_algo_realized_semivariance_balance__side_buy__den_all_orders__win_0930_0935;f88_algo_realized_semivariance_balance__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:60；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC100 f89_algo_contiguous_path_efficiency / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与连续可观测价格路径的趋势效率关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：连续段位移/段内绝对变动；不跨缺失段连线。
- 分子/订单范围：(Σ连续可观测段首尾位移绝对值/Σ段内绝对变化)*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || (Σ连续可观测段首尾位移绝对值/Σ段内绝对变化)*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。
- 改了哪个实现约定：自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。  自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 只通过union受影响；本轮未重评参数或运行窗口计算。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f89_algo_contiguous_path_efficiency__side_buy__den_all_orders__win_0930_0935;f89_algo_contiguous_path_efficiency__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:64；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC101 f90_algo_max_drawdown_strength / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与窗口最大连续回撤的关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：公开连续1s路径与中位价差。
- 分子/订单范围：(最大连续段内回撤/(中位价差+最大回撤))*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || (最大连续段内回撤/(中位价差+最大回撤))*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。
- 改了哪个实现约定：自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。  自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 只通过union受影响；本轮未重评参数或运行窗口计算。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f90_algo_max_drawdown_strength__side_buy__den_all_orders__win_0930_0935;f90_algo_max_drawdown_strength__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:64；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC102 f135_algo_max_runup_strength / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与窗口最大连续上行的关系。 出处：原意由代码推断（f135上行对照）；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：公开连续1s路径的runup与中位价差。
- 分子/订单范围：(最大连续段内上行/(中位价差+最大上行))*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || (最大连续段内上行/(中位价差+最大上行))*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。
- 改了哪个实现约定：自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。  自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 只通过union受影响；本轮未重评参数或运行窗口计算。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f135_algo_max_runup_strength__side_buy__den_all_orders__win_0930_0935;f135_algo_max_runup_strength__side_sell__den_all_orders__win_0930_0935
- 证据定位：原意由代码推断（f135上行对照）；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:64；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC103 f91_algo_trade_price_concentration / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与真实成交价格集中度的关系；原设计文字明确是逐笔成交价。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：去重成交事件真实价格的频率熵、正价和覆盖资格。
- 分子/订单范围：(1+Σ价格频率p*log(p)/log(正price_tick取值数)，单一取值为1)*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || (1+Σ价格频率p*log(p)/log(正price_tick取值数)，单一取值为1)*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：成交事件按event_pos去重，真实trade_price_tick和公开方向形成原设计的熵/价向一致性；乘同方向ΣU_A/B/Nv。f91继续停用，仅提出可计算建议。 设计原文PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7.2 z06写的是逐笔真实成交价在价格tick上的集中度。10-08诊断发现旧代码读成交行上的买单委托价，市价买单价0又被过滤，因而旧实现连深市也不是该设计对象；当时停用的是该旧实现的沪市移植，不是证明真实成交价在沪市不可见。沪市公开T足以按原设计去重计价频率、算熵集中度，再乘对应算法注意力；状态自身为1类，随U_A为3、随U_B为4。当前execution-v1分支已显式读trade_price_tick，但源码路径存在不等于停用登记已解除、完整运行已通过。建议未来另行验收实际成交价路径和union权重，保持2026-10-08停用决定。本轮不再要求用户确认是否以错误旧读价对象为原问题。f92同理采用设计中的实际成交价相邻变化与成交方向，不研究买单委托价变化。
- 改了哪个实现约定：原设计从来就是实际成交价；旧买单委托价来源是实现差异，不能把修回设计称为改问。  原设计从来就是实际成交价；旧买单委托价来源是实现差异，不能把修回设计称为改问。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 自身信息全公开；当前execution-v1路径也已有源码能力。停用不等于信息不可见，最终仍需union A/B。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：停用登记保留
- 对应列：f91_algo_trade_price_concentration__side_buy__den_all_orders__win_0930_0935;f91_algo_trade_price_concentration__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:102；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/event_prestate.py:902;因子/algobench/src/algobench/event_prestate.py:511;因子/algobench/src/algobench/event_prestate_accel.py:990;因子/algobench/src/algobench/event_prestate_accel.py:1192;因子/algobench/src/algobench/event_prestate_accel.py:1506;因子/algobench/src/algobench/formal_engine.py:3114；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7.2；reports/2026-10/2026-10-08-f91-f96-visibility-diagnosis.md

#### LC104 f92_algo_trade_direction_price_change_alignment / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与成交方向及相邻真实成交价变化的一致性。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：真实成交价格相邻差、成交方向、至少10有效对及覆盖门。
- 分子/订单范围：(mean(成交方向_t*sign(trade_bid委托价_t-trade_bid委托价_t-1))，有效相邻对>=10)*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || (mean(成交方向_t*sign(trade_bid委托价_t-trade_bid委托价_t-1))，有效相邻对>=10)*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：成交事件按event_pos去重，真实trade_price_tick和公开方向形成原设计的熵/价向一致性；乘同方向ΣU_A/B/Nv。f91继续停用，仅提出可计算建议。
- 改了哪个实现约定：原设计从来就是实际成交价；旧买单委托价来源是实现差异，不能把修回设计称为改问。  原设计从来就是实际成交价；旧买单委托价来源是实现差异，不能把修回设计称为改问。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 自身信息全公开；当前execution-v1路径也已有源码能力。停用不等于信息不可见，最终仍需union A/B。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f92_algo_trade_direction_price_change_alignment__side_buy__den_all_orders__win_0930_0935;f92_algo_trade_direction_price_change_alignment__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:110；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/event_prestate.py:902;因子/algobench/src/algobench/event_prestate.py:511;因子/algobench/src/algobench/event_prestate_accel.py:990;因子/algobench/src/algobench/event_prestate_accel.py:1192;因子/algobench/src/algobench/event_prestate_accel.py:1506;因子/algobench/src/algobench/formal_engine.py:3114；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。；PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7.2；reports/2026-10/2026-10-08-f91-f96-visibility-diagnosis.md

#### LC105 f93_algo_spread_normalized_realized_volatility / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与价差标准化后的已实现波动强度的关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：1s变化平方和、有效变化数量、299尺度及覆盖门。
- 分子/订单范围：(E/(1+E)，E=sqrt(299/有效变化数*Σ标准化变化²))*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || (E/(1+E)，E=sqrt(299/有效变化数*Σ标准化变化²))*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。
- 改了哪个实现约定：自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。  自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 只通过union受影响；本轮未重评参数或运行窗口计算。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f93_algo_spread_normalized_realized_volatility__side_buy__den_all_orders__win_0930_0935;f93_algo_spread_normalized_realized_volatility__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:81；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC106 f94_algo_detected_jump_path_share / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与被检测为跳跃的价格路径份额的关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：连续36变化窗、前32/后4能量、lambda_RV、幅度加权及覆盖门。
- 分子/订单范围：(Σ|窗口最后变化|*max((短4步能量-基准32步能量)/(两者之和+lambda_RV),0)/Σ|窗口最后变化|)*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || (Σ|窗口最后变化|*max((短4步能量-基准32步能量)/(两者之和+lambda_RV),0)/Σ|窗口最后变化|)*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。
- 改了哪个实现约定：自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。  自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 只通过union受影响；本轮未重评参数或运行窗口计算。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f94_algo_detected_jump_path_share__side_buy__den_all_orders__win_0930_0935;f94_algo_detected_jump_path_share__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:85；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC107 f95_algo_trade_count_impact_illiquidity / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与每笔成交对应的局部价格弹性关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：去重成交、相邻公开微价格和成交前价差、至少10笔及0.8覆盖门。
- 分子/订单范围：(平均(|相邻微价格变化|/max(成交前价差,tick))/(1+该均值))*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || (平均(|相邻微价格变化|/max(成交前价差,tick))/(1+该均值))*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。
- 改了哪个实现约定：自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。  自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 只通过union受影响；本轮未重评参数或运行窗口计算。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f95_algo_trade_count_impact_illiquidity__side_buy__den_all_orders__win_0930_0935;f95_algo_trade_count_impact_illiquidity__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:118；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC108 f96_algo_time_weighted_spread_wide / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与窗口时间加权交易价差的关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：当前后态持有合同、每段至多1s、有效时长与300s覆盖门。
- 分子/订单范围：(Σ[min(相邻事件时间差,1s)*max(spread_ticks-1,0)/max(spread_ticks,1)]/有效盘口时长)*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || (Σ[min(相邻事件时间差,1s)*max(spread_ticks-1,0)/max(spread_ticks,1)]/有效盘口时长)*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。
- 改了哪个实现约定：自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。  自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 只通过union受影响；本轮未重评参数或运行窗口计算。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f96_algo_time_weighted_spread_wide__side_buy__den_all_orders__win_0930_0935;f96_algo_time_weighted_spread_wide__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:127；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC109 f97_algo_time_weighted_two_sided_depth_thinness / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：按公开成交/盘口形成窗口状态；U按各自成员规则保留纯T。
- 原意：算法关注与时间加权双侧薄盘口状态的关系。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对
- 逻辑必需：公开双侧TopN深度、当前后态持有时长、冻结双侧深度尺度及覆盖门。
- 分子/订单范围：(Σduration*0.5*(S_bid/(S_bid+bid_depth)+S_ask/(S_ask+ask_depth))/有效深度时长)*Σbuy方向U_i；窗口状态不满足coverage则整列缺失 || (Σduration*0.5*(S_bid/(S_bid+bid_depth)+S_ask/(S_ask+ask_depth))/有效深度时长)*Σsell方向U_i；窗口状态不满足coverage则整列缺失；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；方向算法注意力=Σside U_i/N
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。
- 改了哪个实现约定：自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。  自身无隐藏原价/类型；不把旧前态持有缺陷当作沪市特有缺口。
- 与原问题的差别：窗口状态本身的问题不变；A/B仅改变算法证据权重。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 只通过union受影响；本轮未重评参数或运行窗口计算。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f97_algo_time_weighted_two_sided_depth_thinness__side_buy__den_all_orders__win_0930_0935;f97_algo_time_weighted_two_sided_depth_thinness__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7；当前v2公式/coverage由formal_window_states_v2.py::build_window_states_v2核对；静态分子/域/分母入口：因子/algobench/src/algobench/formal_proxy_bank.py:630;因子/algobench/src/algobench/formal_window_states_v2.py:136；因子/algobench/src/algobench/formal_proxy_bank.py:249;因子/algobench/src/algobench/formal_consensus.py:36;因子/algobench/src/algobench/formal_open5m_observation.py:32;因子/algobench/src/algobench/formal_open5m_observation.py:65;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC110 f98_maker_wide_spread / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：被动供给/报价维护需要实际显示报价；纯T仍可成为冲击或U证据，但被动动作本身0。
- 原意：衡量算法证据以近盘口被动报价参与宽价差环境的程度。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*passive*x01；双边全部有效订单N。
- 分子/订单范围：Σbuy方向贡献；U*passive*x01 || Σsell方向贡献；U*passive*x01；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：s=U_A/B·passive_v·x01，按原side/Nv；passive_v对纯T为0，A按近BBO和软M。
- 改了哪个实现约定：passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。  passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。
- 与原问题的差别：仍是实际近触被动供给，A域来自行为原意。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 与原始类型无关的显示供给行为。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f98_maker_wide_spread__side_buy__den_all_orders__win_0930_0935;f98_maker_wide_spread__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:371；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC111 f99_maker_refresh / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；公开显示/队列结构权重。

- 纯T是否属于原行为：否：被动供给/报价维护需要实际显示报价；纯T仍可成为冲击或U证据，但被动动作本身0。
- 原意：衡量同价刷新/补量是否构成被动流动性维护。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：refresh=max(f13,f40)，再乘passive；不是仅U。
- 分子/订单范围：Σbuy方向贡献；refresh*passive || Σsell方向贡献；refresh*passive；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；refresh=max(f13,f40)
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：refresh_v=max(f13显示刷新,f40显示补量)，s=refresh_v·passive_v；原side/Nv。A、B都用同一refresh，不依赖U。
- 改了哪个实现约定：passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。原L限定改为实际显示报价。  passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。原L限定改为实际显示报价。
- 与原问题的差别：仍是实际近触被动供给，A域来自行为原意。纯T没有显示刷新，不是漏掉最激进执行。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 前一轮把A维护子域当成改问，此处修正。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f99_maker_refresh__side_buy__den_all_orders__win_0930_0935;f99_maker_refresh__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:372；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:4951;因子/algobench/src/algobench/formal_structural_calibration.py:222;因子/algobench/src/algobench/formal_f40_candidates.py:85;因子/algobench/src/algobench/formal_f40_stages.py:380;因子/algobench/src/algobench/formal_f40_stages.py:571；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC112 f100_maker_depletion_refill / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；公开显示/队列结构权重。

- 纯T是否属于原行为：否：被动供给/报价维护需要实际显示报价；纯T仍可成为冲击或U证据，但被动动作本身0。
- 原意：衡量深度受损后，被动刷新能否补回流动性。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：refresh、passive、shock、depletion与min(可见提交量,实际净增)/depletion。
- 分子/订单范围：Σbuy方向贡献；refresh*passive*shock_weight*sat(depletion,theta_p03)*clip(added_depth/depletion,0,1) || Σsell方向贡献；refresh*passive*shock_weight*sat(depletion,theta_p03)*clip(added_depth/depletion,0,1)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；refresh=max(f13,f40)
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：refresh_v·passive_v·shock·sat(depletion)·clip(added_depth/depletion,0,1)；added_depth=min(实际A新增量,同侧TopN真实净增)。无补量为0；A/B相同。
- 改了哪个实现约定：passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。旧episode只用A后的被动消耗，新补量必须A。  passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。旧episode只用A后的被动消耗，新补量必须A。
- 与原问题的差别：仍是实际近触被动供给，A域来自行为原意。深度耗尽的纯T触发照常保留，不作为补量节点。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 这在测显示深度恢复，不是在辨认原限价类型。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f100_maker_depletion_refill__side_buy__den_all_orders__win_0930_0935;f100_maker_depletion_refill__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:422；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/formal_pairing.py:2024;因子/algobench/src/algobench/formal_pairing.py:2036;因子/algobench/src/algobench/formal_pairing.py:2664;因子/algobench/src/algobench/formal_scorers.py:3642;因子/algobench/src/algobench/formal_scorers.py:4951;因子/algobench/src/algobench/formal_structural_calibration.py:222;因子/algobench/src/algobench/formal_f40_candidates.py:85;因子/algobench/src/algobench/formal_f40_stages.py:380;因子/algobench/src/algobench/formal_f40_stages.py:571;因子/algobench/src/algobench/formal_recovery.py:152;因子/algobench/src/algobench/formal_recovery.py:22；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC113 f101_maker_against_book / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：被动供给/报价维护需要实际显示报价；纯T仍可成为冲击或U证据，但被动动作本身0。
- 原意：衡量算法证据逆着盘口压力提供近触价被动流动性。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*passive*max(-当前有向盘口失衡,0)。
- 分子/订单范围：Σbuy方向贡献；U*passive*max(-x04_signed_book_imbalance,0) || Σsell方向贡献；U*passive*max(-x04_signed_book_imbalance,0)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·passive_v·max(-有向盘口失衡,0)，保持原side/Nv。
- 改了哪个实现约定：passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。  passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。
- 与原问题的差别：仍是实际近触被动供给，A域来自行为原意。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 公开盘口和真实被动报价可单值构造。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f101_maker_against_book__side_buy__den_all_orders__win_0930_0935;f101_maker_against_book__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:375；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC114 f103_maker_balanced_sides / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：被动供给/报价维护需要实际显示报价；纯T仍可成为冲击或U证据，但被动动作本身0。
- 原意：衡量宽价差被动算法活动是否在买卖两侧都存在。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：min(Σbuy U*passive*x01,Σsell U*passive*x01)/N；买卖发布列同值。
- 分子/订单范围：min(Σbuy U*passive*x01,Σsell U*passive*x01)，买卖列同值；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N；Σbuy与Σsell中较小一侧活动量/N；v5没有旧版2倍系数；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：min(Σbuy U_A/B·passive_v·x01,Σsell U_A/B·passive_v·x01)/Nv；买卖列同值，无旧2倍。
- 改了哪个实现约定：passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。  passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。
- 与原问题的差别：仍是实际近触被动供给，A域来自行为原意。两侧同时维持才有正分。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 不是每侧各除N_side，也不需要未知原类型。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f103_maker_balanced_sides__side_buy__den_all_orders__win_0930_0935;f103_maker_balanced_sides__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:542；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC115 f104_stale_quote_refresh / 全部注册变体

分类：上一轮4；本轮A=3，B=3；自身=3。无union；公开显示/队列结构权重。

- 纯T是否属于原行为：否：被动供给/报价维护需要实际显示报价；纯T仍可成为冲击或U证据，但被动动作本身0。
- 原意：衡量报价较陈旧时是否刷新、跟随BBO或重挂。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：max(f13,f33,f42own,f42opp)*报价年龄x07。
- 分子/订单范围：Σbuy方向贡献；max(f13,f33,f42_own,f42_opp)*x07 || Σsell方向贡献；max(f13,f33,f42_own,f42_opp)*x07；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；max(f13,f33,f42_own,f42_opp)
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：W_stale=max(显示f13,显示f33,本方/对手BBO后的显示目标报价调整)；s=W_stale·x07。相关源函数复用显示动作子通道，A/B相同，不乘U。
- 改了哪个实现约定：原代码可能通过f42带入主动终点；本用途原意是陈旧报价刷新，明确按显示报价维护资格重建这些分量，不继承“原类型L”门。  原代码可能通过f42带入主动终点；本用途原意是陈旧报价刷新，明确按显示报价维护资格重建这些分量，不继承“原类型L”门。
- 与原问题的差别：仍是在报价陈旧时维护显示报价，不研究纯T是否也有一个从未显示的假设报价可刷新。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 有A才有被维护的新报价；pureT可作状态变化触发但非刷新对象。
- 是否需实测：是（尚未运行）。项目E1，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f104_stale_quote_refresh__side_buy__den_all_orders__win_0930_0935;f104_stale_quote_refresh__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:378；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC116 f105_queue_competition / 全部注册变体

分类：上一轮3；本轮A=3，B=3；自身=3。无union；公开显示/队列结构权重。

- 纯T是否属于原行为：主要是显示队列竞争；纯T作为即时完成终点ahead=0，x02也为0，所以不需删除其订单身份。
- 原意：衡量算法式改挂是否针对排队拥挤。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：max(f16_queueimp_same,f34)*ahead/(ahead+原Q+eps)。
- 分子/订单范围：Σbuy方向贡献；max(f16_queueimp_same,f34)*x02 || Σsell方向贡献；max(f16_queueimp_same,f34)*x02；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；max(f16_queueimp_same,f34)
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：W_queue=max(f16同价队列改善,f34)，x02=ahead/(ahead+Qv+eps)；s=W_queue·x02。A/B都采用同一单值队列构造。
- 改了哪个实现约定：原M队列missing→即时完成ahead=0；保留oldahead=0时原改善0。  原M队列missing→即时完成ahead=0；保留oldahead=0时原改善0。
- 与原问题的差别：仍是拥挤队列中的竞争，纯T零乘积有确定经济理由。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 结构权重独立于U，不能按union B把它误升4。
- 是否需实测：是（尚未运行）。项目E3，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f105_queue_competition__side_buy__den_all_orders__win_0930_0935;f105_queue_competition__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:386；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC117 f106_taker_aggressive / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：是：纯T必须作为实际主动索取核心。
- 原意：衡量具有算法证据的订单主动索取流动性的程度。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*原软M。
- 分子/订单范围：Σbuy方向贡献；U*aggressive || Σsell方向贡献；U*aggressive；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·M_v，纯T M_v=1，A按公开实际执行/软显示可成交性。
- 改了哪个实现约定：原类型改为实际交易方式。  原类型改为实际交易方式。
- 与原问题的差别：仍是主动索取流动性。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 不需要原愿付上限。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f106_taker_aggressive__side_buy__den_all_orders__win_0930_0935;f106_taker_aggressive__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:389；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC118 f107_taker_depth_consuming / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：是：纯T深度消耗保留。
- 原意：衡量算法证据对应的快速深度消耗。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*x16；Q*speed/Dopp。
- 分子/订单范围：Σbuy方向贡献；U*x16_depth_consuming || Σsell方向贡献；U*x16_depth_consuming；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·M_v·[1-exp(-(ΣqK)/(Dopp·c_depth))]；直接代数消Q。
- 改了哪个实现约定：不用未知Q或原限价，M按已实际执行/显示软M。  不用未知Q或原限价，M按已实际执行/显示软M。
- 与原问题的差别：仍是快速实际耗深度。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 Q×speed约掉的事实继续成立，不额外加R_Q不确定。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f107_taker_depth_consuming__side_buy__den_all_orders__win_0930_0935;f107_taker_depth_consuming__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:390；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC119 f108_taker_multilevel_sweep / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：是：跨档纯T是核心。
- 原意：衡量算法证据对应的快速跨档执行。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*M*min(1,ΣqK/原Q)*sat(实际成交档数-1)。
- 分子/订单范围：Σbuy方向贡献；U*x17_multilevel_sweep || Σsell方向贡献；U*x17_multilevel_sweep；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·M_v·min(1,ΣqK/Qv)·sat(真实成交档数-1)，保持原冻结尺度。
- 改了哪个实现约定：纯T M=1、Qv已定；真实T价格决定档数。  纯T M=1、Qv已定；真实T价格决定档数。
- 与原问题的差别：仍是实际跨档快速执行，未变成愿付价格。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 所有局部输入公开。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f108_taker_multilevel_sweep__side_buy__den_all_orders__win_0930_0935;f108_taker_multilevel_sweep__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:391；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC120 f109_taker_child_execution / 全部注册变体

分类：上一轮4；本轮A=3，B=4；自身=3。无union；独立结构权重，按child_A/B分别选成员。

- 纯T是否属于原行为：是：主动子单执行包括纯T。
- 原意：衡量有连续子单结构证据的主动执行。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：child=max(f27,f32,f36)*aggressive；child独立于U。
- 分子/订单范围：Σbuy方向贡献；child*aggressive || Σsell方向贡献；child*aggressive；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；child=max(f27,f32,f36)
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：child_A=max(f27,f36交易方式升级)；child_B再加入f32实际执行路径代理。s=child_A/B·M_v，保持原side/Nv；这里依赖child，不直接依赖U。
- 改了哪个实现约定：A排除尚不能单值恢复的原报价路径成员；B用其明确4类执行代理，不能冒称原成员。  A排除尚不能单值恢复的原报价路径成员；B用其明确4类执行代理，不能冒称原成员。
- 与原问题的差别：A仍是原主动子单行为的可计算证据；B加入显示/已实现价格路径，属于4类扩展。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 原结构权重单独列方案，不用union替代。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f109_taker_child_execution__side_buy__den_all_orders__win_0930_0935;f109_taker_child_execution__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:392；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC121 f110_taker_buy_pressure / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：是：实际主动买入，保留纯T。
- 原意：衡量算法主动买入与短OFI同向的买压力。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*aggressive*x09*I(side=buy)，再做buy/sell投影。
- 分子/订单范围：Σbuy方向贡献；U*aggressive*x09*I(order_side=buy)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·M_v·x09·I(side=buy)；sell发布投影恒0另外归1。
- 改了哪个实现约定：实际主动性代原类型；Qv/t0已定。  实际主动性代原类型；Qv/t0已定。
- 与原问题的差别：仍是同向短OFI买压力。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 六个互斥恒零方向单独保持1。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f110_taker_buy_pressure__side_buy__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:393；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC122 f110_taker_buy_pressure / 方向互斥恒零：sell

分类：上一轮1；本轮A=1，B=1；自身=1。无；方向互斥恒零。

- 纯T是否属于原行为：不适用：订单方向和本用途方向互斥，本发布方向按原定义恒0。
- 原意：当前用途因子的固定行为方向门与发布方向互斥；这是原定义中的恒零投影。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：核对固定买/卖方向门与当前发布方向互斥；N>0时分子恒0。
- 分子/订单范围：Σsell方向贡献；U*aggressive*x09*I(order_side=buy)；[09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：无。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：该列每个合格股票日按方向投影恒为0；不读取U、原价、类型或child。
- 改了哪个实现约定：无修改；保留原方向投影。  无修改；保留原方向投影。
- 与原问题的差别：问题和数值均不变。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮1→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 不是union受损列；互斥方向已由定义排除。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f110_taker_buy_pressure__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:393；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC123 f111_taker_sell_pressure / 方向互斥恒零：buy

分类：上一轮1；本轮A=1，B=1；自身=1。无；方向互斥恒零。

- 纯T是否属于原行为：不适用：订单方向和本用途方向互斥，本发布方向按原定义恒0。
- 原意：当前用途因子的固定行为方向门与发布方向互斥；这是原定义中的恒零投影。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：核对固定买/卖方向门与当前发布方向互斥；N>0时分子恒0。
- 分子/订单范围：Σbuy方向贡献；U*aggressive*x09*I(order_side=sell)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：无。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：该列每个合格股票日按方向投影恒为0；不读取U、原价、类型或child。
- 改了哪个实现约定：无修改；保留原方向投影。  无修改；保留原方向投影。
- 与原问题的差别：问题和数值均不变。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮1→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 不是union受损列；互斥方向已由定义排除。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f111_taker_sell_pressure__side_buy__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:394；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC124 f111_taker_sell_pressure / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：是：实际主动卖出，保留纯T。
- 原意：衡量算法主动卖出与短OFI同向的卖压力。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*aggressive*x09*I(side=sell)。
- 分子/订单范围：Σsell方向贡献；U*aggressive*x09*I(order_side=sell)；[09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·M_v·x09·I(side=sell)；buy发布投影恒0另外归1。
- 改了哪个实现约定：实际主动性代原类型。  实际主动性代原类型。
- 与原问题的差别：仍是同向短OFI卖压力。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 非零方向才受union影响。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f111_taker_sell_pressure__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:394；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC125 f112_trend_execution_buy / 全部注册变体

分类：上一轮4；本轮A=3，B=4；自身=3。无union；独立结构权重，按child_A/B分别选成员。

- 纯T是否属于原行为：是：顺趋势买入的子单可即时完成。
- 原意：衡量具有子单结构的买入是否顺较长事件价格趋势。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：child*x21*I(side=buy)，child独立于U。
- 分子/订单范围：Σbuy方向贡献；child*x21*I(order_side=buy)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；child=max(f27,f32,f36)
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：child_A/B·x21·I(side=buy)，child按f109方案；sell发布方向恒0另归1。
- 改了哪个实现约定：原子单证据单独按A/B选择，不把child当U。  原子单证据单独按A/B选择，不把child当U。
- 与原问题的差别：A仍是顺趋势执行；B加入实际价格路径代理而归4。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 方向门是行为资格，纯T主动执行保留。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f112_trend_execution_buy__side_buy__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:395；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC126 f112_trend_execution_buy / 方向互斥恒零：sell

分类：上一轮1；本轮A=1，B=1；自身=1。无；方向互斥恒零。

- 纯T是否属于原行为：不适用：订单方向和本用途方向互斥，本发布方向按原定义恒0。
- 原意：当前用途因子的固定行为方向门与发布方向互斥；这是原定义中的恒零投影。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：核对固定买/卖方向门与当前发布方向互斥；N>0时分子恒0。
- 分子/订单范围：Σsell方向贡献；child*x21*I(order_side=buy)；[09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；child=max(f27,f32,f36)
- 沪市缺口与常见程度：无。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：该列每个合格股票日按方向投影恒为0；不读取U、原价、类型或child。
- 改了哪个实现约定：无修改；保留原方向投影。  无修改；保留原方向投影。
- 与原问题的差别：问题和数值均不变。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮1→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 不是union受损列；互斥方向已由定义排除。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f112_trend_execution_buy__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:395；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC127 f113_trend_execution_sell / 方向互斥恒零：buy

分类：上一轮1；本轮A=1，B=1；自身=1。无；方向互斥恒零。

- 纯T是否属于原行为：不适用：订单方向和本用途方向互斥，本发布方向按原定义恒0。
- 原意：当前用途因子的固定行为方向门与发布方向互斥；这是原定义中的恒零投影。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：核对固定买/卖方向门与当前发布方向互斥；N>0时分子恒0。
- 分子/订单范围：Σbuy方向贡献；child*x21*I(order_side=sell)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；child=max(f27,f32,f36)
- 沪市缺口与常见程度：无。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：该列每个合格股票日按方向投影恒为0；不读取U、原价、类型或child。
- 改了哪个实现约定：无修改；保留原方向投影。  无修改；保留原方向投影。
- 与原问题的差别：问题和数值均不变。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮1→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 不是union受损列；互斥方向已由定义排除。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f113_trend_execution_sell__side_buy__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:396；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC128 f113_trend_execution_sell / 全部注册变体

分类：上一轮4；本轮A=3，B=4；自身=3。无union；独立结构权重，按child_A/B分别选成员。

- 纯T是否属于原行为：是：顺趋势卖出的子单可即时完成。
- 原意：衡量具有子单结构的卖出是否顺较长事件价格趋势。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：child*x21*I(side=sell)。
- 分子/订单范围：Σsell方向贡献；child*x21*I(order_side=sell)；[09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；child=max(f27,f32,f36)
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：child_A/B·x21·I(side=sell)，child按f109方案；buy投影恒0另归1。
- 改了哪个实现约定：child独立按A/B选择。  child独立按A/B选择。
- 与原问题的差别：A保持顺趋势执行，B含实际价格路径代理。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 不把互斥方向0列也判成结构受损。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f113_trend_execution_sell__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:396；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC129 f114_counterflow_buy_liquidity / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：被动供给/报价维护需要实际显示报价；纯T仍可成为冲击或U证据，但被动动作本身0。
- 原意：衡量算法证据在逆OFI时以被动买单承接。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*passive*x10*I(side=buy)。
- 分子/订单范围：Σbuy方向贡献；U*passive*x10*I(order_side=buy)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·passive_v·x10·I(side=buy)，sell恒0另归1。
- 改了哪个实现约定：passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。  passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。
- 与原问题的差别：仍是实际近触被动供给，A域来自行为原意。保持逆OFI买入承接。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 自身被动动作公开。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f114_counterflow_buy_liquidity__side_buy__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:397；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC130 f114_counterflow_buy_liquidity / 方向互斥恒零：sell

分类：上一轮1；本轮A=1，B=1；自身=1。无；方向互斥恒零。

- 纯T是否属于原行为：不适用：订单方向和本用途方向互斥，本发布方向按原定义恒0。
- 原意：当前用途因子的固定行为方向门与发布方向互斥；这是原定义中的恒零投影。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：核对固定买/卖方向门与当前发布方向互斥；N>0时分子恒0。
- 分子/订单范围：Σsell方向贡献；U*passive*x10*I(order_side=buy)；[09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：无。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：该列每个合格股票日按方向投影恒为0；不读取U、原价、类型或child。
- 改了哪个实现约定：无修改；保留原方向投影。  无修改；保留原方向投影。
- 与原问题的差别：问题和数值均不变。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮1→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 不是union受损列；互斥方向已由定义排除。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f114_counterflow_buy_liquidity__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:397；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC131 f115_counterflow_sell_liquidity / 方向互斥恒零：buy

分类：上一轮1；本轮A=1，B=1；自身=1。无；方向互斥恒零。

- 纯T是否属于原行为：不适用：订单方向和本用途方向互斥，本发布方向按原定义恒0。
- 原意：当前用途因子的固定行为方向门与发布方向互斥；这是原定义中的恒零投影。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：核对固定买/卖方向门与当前发布方向互斥；N>0时分子恒0。
- 分子/订单范围：Σbuy方向贡献；U*passive*x10*I(order_side=sell)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：无。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：该列每个合格股票日按方向投影恒为0；不读取U、原价、类型或child。
- 改了哪个实现约定：无修改；保留原方向投影。  无修改；保留原方向投影。
- 与原问题的差别：问题和数值均不变。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮1→本轮A1：自身所需信息公开；自动撤单年龄0本不在相位年龄带，或该方向按定义恒零。首消息时刻采用已定误差处理。 不是union受损列；互斥方向已由定义排除。
- 是否需实测：否（本轮逻辑判断不依赖稀少性；常规实现验收另计）。
- 待裁定边界：无新增边界；已定口径直接采用。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f115_counterflow_sell_liquidity__side_buy__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:398；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC132 f115_counterflow_sell_liquidity / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：被动供给/报价维护需要实际显示报价；纯T仍可成为冲击或U证据，但被动动作本身0。
- 原意：衡量算法证据在逆OFI时以被动卖单供给。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*passive*x10*I(side=sell)。
- 分子/订单范围：Σsell方向贡献；U*passive*x10*I(order_side=sell)；[09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·passive_v·x10·I(side=sell)，buy恒0另归1。
- 改了哪个实现约定：passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。  passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。
- 与原问题的差别：仍是实际近触被动供给，A域来自行为原意。保持逆OFI卖方供给。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 自身被动动作公开。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f115_counterflow_sell_liquidity__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:398；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC133 f118_withdraw_spread_widening / 全部注册变体

分类：上一轮4；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：该用途测已有显示暴露的风险撤回；pureT可触发风险或终结任务，旧C仍保留。
- 原意：衡量价差扩大之后有算法证据的流动性退让。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：max(L,R)*retreat*实际撤退动作前<=1s触发；retreat=max(cancel,shared_retreat)。
- 分子/订单范围：Σbuy方向贡献；max(L,R)*retreat*先行价差扩大强度 || Σsell方向贡献；max(L,R)*retreat*先行价差扩大强度；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；max(L,R)*retreat
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：max(L_A/B,R_A/B)·retreat_obs·实际撤退动作前<=1s的价差扩大强度；retreat_obs由真实C缩量或A退价给单值，获胜动作时刻随本构造重选。
- 改了哪个实现约定：取消原类型/假设纯T退价资格，改为已发生的显示暴露降低；不能用提交时刻替代撤退动作时刻。  取消原类型/假设纯T退价资格，改为已发生的显示暴露降低；不能用提交时刻替代撤退动作时刻。
- 与原问题的差别：仍是风险状态后的流动性撤回，未研究未显示报价的愿付价下降。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 未知原限价不进入真实撤量/显示退价；族权重仍需A/B区分。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f118_withdraw_spread_widening__side_buy__den_all_orders__win_0930_0935;f118_withdraw_spread_widening__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:403；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/algorithm_purpose_factors.py:93;因子/algobench/src/algobench/algorithm_purpose_factors.py:587；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC134 f119_withdraw_volatility_jump / 全部注册变体

分类：上一轮4；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：该用途测已有显示暴露的风险撤回；pureT可触发风险或终结任务，旧C仍保留。
- 原意：衡量波动跳升之后有算法证据的流动性退让。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：max(L,R)*retreat*实际撤退动作前<=1s触发；retreat=max(cancel,shared_retreat)。
- 分子/订单范围：Σbuy方向贡献；max(L,R)*retreat*先行波动跳升强度 || Σsell方向贡献；max(L,R)*retreat*先行波动跳升强度；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；max(L,R)*retreat
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：max(L_A/B,R_A/B)·retreat_obs·实际撤退动作前<=1s的波动升高强度；retreat_obs由真实C缩量或A退价给单值，获胜动作时刻随本构造重选。
- 改了哪个实现约定：取消原类型/假设纯T退价资格，改为已发生的显示暴露降低；不能用提交时刻替代撤退动作时刻。  取消原类型/假设纯T退价资格，改为已发生的显示暴露降低；不能用提交时刻替代撤退动作时刻。
- 与原问题的差别：仍是风险状态后的流动性撤回，未研究未显示报价的愿付价下降。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 未知原限价不进入真实撤量/显示退价；族权重仍需A/B区分。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f119_withdraw_volatility_jump__side_buy__den_all_orders__win_0930_0935;f119_withdraw_volatility_jump__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:403；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/algorithm_purpose_factors.py:93;因子/algobench/src/algobench/algorithm_purpose_factors.py:587；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC135 f120_withdraw_imbalance_flip / 全部注册变体

分类：上一轮4；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：该用途测已有显示暴露的风险撤回；pureT可触发风险或终结任务，旧C仍保留。
- 原意：衡量盘口失衡翻转之后有算法证据的流动性退让。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：max(L,R)*retreat*实际撤退动作前<=1s触发；retreat=max(cancel,shared_retreat)。
- 分子/订单范围：Σbuy方向贡献；max(L,R)*retreat*先行不平衡翻转强度 || Σsell方向贡献；max(L,R)*retreat*先行不平衡翻转强度；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；max(L,R)*retreat
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：max(L_A/B,R_A/B)·retreat_obs·实际撤退动作前<=1s的失衡翻转强度；retreat_obs由真实C缩量或A退价给单值，获胜动作时刻随本构造重选。
- 改了哪个实现约定：取消原类型/假设纯T退价资格，改为已发生的显示暴露降低；不能用提交时刻替代撤退动作时刻。  取消原类型/假设纯T退价资格，改为已发生的显示暴露降低；不能用提交时刻替代撤退动作时刻。
- 与原问题的差别：仍是风险状态后的流动性撤回，未研究未显示报价的愿付价下降。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 未知原限价不进入真实撤量/显示退价；族权重仍需A/B区分。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f120_withdraw_imbalance_flip__side_buy__den_all_orders__win_0930_0935;f120_withdraw_imbalance_flip__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:403；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/algorithm_purpose_factors.py:93;因子/algobench/src/algobench/algorithm_purpose_factors.py:587；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC136 f121_cancel_impact_signed_250ms / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：关联锚点是交易者主动C；纯T不生成该C，仍可影响后续公开价格。
- 原意：衡量有算法证据的主动撤单随后250ms内价格关联的有向强度；不作因果冲击断言。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*cancel*250ms微价格变动，cancel=max(f03,f04_1s,f05,f06,f07)。
- 分子/订单范围：Σbuy方向贡献；U*cancel*side_sign*tanh((mu_首撤+250ms前最后有效状态-mu_首撤)/max(首撤价差,tick)) || Σsell方向贡献；U*cancel*side_sign*tanh((mu_首撤+250ms前最后有效状态-mu_首撤)/max(首撤价差,tick))；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U*cancel
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·cancel_v·side·tanh(Δmu_250ms/spread)，cancel_v=max(f03,f04_1s,f05,f06,f07)。首个主动C作锚，严格09:35截止与原horizon。
- 改了哪个实现约定：自动Z/R已排除，取消旧“R会改变首撤”的争议；cancel评分沿已定Qv/t0。  自动Z/R已排除，取消旧“R会改变首撤”的争议；cancel评分沿已定Qv/t0。
- 与原问题的差别：仍是主动撤单之后的短时价格关联，不作因果断言。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 主动C和后续路径公开，cancel与U都是单值。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f121_cancel_impact_signed_250ms__side_buy__den_all_orders__win_0930_0935;f121_cancel_impact_signed_250ms__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:407；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/algorithm_purpose_factors.py:608；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC137 f122_cancel_impact_abs_250ms / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：关联锚点是交易者主动C；纯T不生成该C，仍可影响后续公开价格。
- 原意：衡量有算法证据的主动撤单随后250ms内价格关联的绝对强度；不作因果冲击断言。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*cancel*250ms微价格变动，cancel=max(f03,f04_1s,f05,f06,f07)。
- 分子/订单范围：Σbuy方向贡献；U*cancel*abs(tanh((mu_首撤+250ms前最后有效状态-mu_首撤)/max(首撤价差,tick))) || Σsell方向贡献；U*cancel*abs(tanh((mu_首撤+250ms前最后有效状态-mu_首撤)/max(首撤价差,tick)))；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U*cancel
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·cancel_v·abs(tanh(Δmu_250ms/spread))，cancel_v=max(f03,f04_1s,f05,f06,f07)。首个主动C作锚，严格09:35截止与原horizon。
- 改了哪个实现约定：自动Z/R已排除，取消旧“R会改变首撤”的争议；cancel评分沿已定Qv/t0。  自动Z/R已排除，取消旧“R会改变首撤”的争议；cancel评分沿已定Qv/t0。
- 与原问题的差别：仍是主动撤单之后的短时价格关联，不作因果断言。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 主动C和后续路径公开，cancel与U都是单值。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f122_cancel_impact_abs_250ms__side_buy__den_all_orders__win_0930_0935;f122_cancel_impact_abs_250ms__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:410；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/algorithm_purpose_factors.py:608；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC138 f123_algo_refill_100ms / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：被动供给/报价维护需要实际显示报价；纯T仍可成为冲击或U证据，但被动动作本身0。
- 原意：衡量冲击后100ms内算法证据是否以近触价被动报价补充流动性。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*passive*提交前100ms内最强公开流动性冲击；因果TriggerIndex。
- 分子/订单范围：Σbuy方向贡献；U*passive*提交前100ms内最强流动性冲击 || Σsell方向贡献；U*passive*提交前100ms内最强流动性冲击；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·passive_v·提交前100ms最强同侧流动性冲击；t0、因果TriggerIndex和原side/Nv不变。
- 改了哪个实现约定：passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。  passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。
- 与原问题的差别：仍是冲击后的近触价显示补单；纯T属于耗流动性的触发，不冒充补量。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 不因无A删掉补量行为，因为无A本来未补充显示深度。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f123_algo_refill_100ms__side_buy__den_all_orders__win_0930_0935;f123_algo_refill_100ms__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:411；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC139 f124_algo_refill_500ms / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：被动供给/报价维护需要实际显示报价；纯T仍可成为冲击或U证据，但被动动作本身0。
- 原意：衡量冲击后500ms内算法证据是否以近触价被动报价补充流动性。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*passive*提交前500ms内最强公开流动性冲击；因果TriggerIndex。
- 分子/订单范围：Σbuy方向贡献；U*passive*提交前500ms内最强流动性冲击 || Σsell方向贡献；U*passive*提交前500ms内最强流动性冲击；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·passive_v·提交前500ms最强同侧流动性冲击；t0、因果TriggerIndex和原side/Nv不变。
- 改了哪个实现约定：passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。  passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。
- 与原问题的差别：仍是冲击后的近触价显示补单；纯T属于耗流动性的触发，不冒充补量。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 不因无A删掉补量行为，因为无A本来未补充显示深度。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f124_algo_refill_500ms__side_buy__den_all_orders__win_0930_0935;f124_algo_refill_500ms__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:412；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC140 f125_algo_refill_1000ms / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：被动供给/报价维护需要实际显示报价；纯T仍可成为冲击或U证据，但被动动作本身0。
- 原意：衡量冲击后1000ms内算法证据是否以近触价被动报价补充流动性。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*passive*提交前1000ms内最强公开流动性冲击；因果TriggerIndex。
- 分子/订单范围：Σbuy方向贡献；U*passive*提交前1000ms内最强流动性冲击 || Σsell方向贡献；U*passive*提交前1000ms内最强流动性冲击；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·passive_v·提交前1000ms最强同侧流动性冲击；t0、因果TriggerIndex和原side/Nv不变。
- 改了哪个实现约定：passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。  passive按公开显示报价和软M定义，不认证原L；量与时刻直接Qv/t0。
- 与原问题的差别：仍是冲击后的近触价显示补单；纯T属于耗流动性的触发，不冒充补量。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 不因无A删掉补量行为，因为无A本来未补充显示深度。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f125_algo_refill_1000ms__side_buy__den_all_orders__win_0930_0935;f125_algo_refill_1000ms__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:413；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC141 f126_algo_shock_withdrawal / 全部注册变体

分类：上一轮4；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：否：该用途测真实显示流动性抽离；纯T本身无可撤的新暴露，旧C仍计。
- 原意：衡量流动性冲击后有算法证据的风险撤回。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*retreat*获胜实际撤退动作前1000ms冲击。
- 分子/订单范围：Σbuy方向贡献；U*retreat*实际撤退动作前1000ms内流动性冲击 || Σsell方向贡献；U*retreat*实际撤退动作前1000ms内流动性冲击；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U*retreat
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·retreat_obs·获胜实际撤退动作前1000ms最强流动性冲击；C/A两种真实退让动作重选max及其时刻。
- 改了哪个实现约定：不再让原始类型与假设纯T退价决定撤退资格。  不再让原始类型与假设纯T退价决定撤退资格。
- 与原问题的差别：仍是流动性冲击后的显示风险抽离。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 修改的是动作约定；不是区间，也不是删掉所有主动纯T。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f126_algo_shock_withdrawal__side_buy__den_all_orders__win_0930_0935;f126_algo_shock_withdrawal__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:414；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/algorithm_purpose_factors.py:93;因子/algobench/src/algobench/algorithm_purpose_factors.py:587；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC142 f127_algo_herding_follow / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：订单方向与先行冲击公开，纯T照常参与。
- 原意：衡量算法证据订单是否顺着最近方向性冲击出现。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*提交前250ms最强方向冲击*I(委托方向=冲击方向)。
- 分子/订单范围：Σbuy方向贡献；U*提交前250ms内最强方向冲击*I(委托方向=冲击方向) || Σsell方向贡献；U*提交前250ms内最强方向冲击*I(委托方向=冲击方向)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·t0前250ms最强方向冲击·I(订单方向与冲击相同)，原side/Nv。
- 改了哪个实现约定：自身无隐藏属性，t0已定。  自身无隐藏属性，t0已定。
- 与原问题的差别：行为不变，仅U_A/B不同。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 仅通过union受影响。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f127_algo_herding_follow__side_buy__den_all_orders__win_0930_0935;f127_algo_herding_follow__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:415；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC143 f128_algo_herding_contrarian / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：订单方向与先行冲击公开，纯T照常参与。
- 原意：衡量算法证据订单是否逆着最近方向性冲击出现。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*提交前250ms最强方向冲击*I(委托方向=-冲击方向)。
- 分子/订单范围：Σbuy方向贡献；U*提交前250ms内最强方向冲击*I(委托方向=-冲击方向) || Σsell方向贡献；U*提交前250ms内最强方向冲击*I(委托方向=-冲击方向)；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·t0前250ms最强方向冲击·I(订单方向与冲击相反)，原side/Nv。
- 改了哪个实现约定：自身无隐藏属性，t0已定。  自身无隐藏属性，t0已定。
- 与原问题的差别：行为不变，仅U_A/B不同。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 仅通过union受影响。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f128_algo_herding_contrarian__side_buy__den_all_orders__win_0930_0935;f128_algo_herding_contrarian__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:418；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC144 f129_high_algo_illiquid / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：公开状态与订单域按原构造使用纯T。
- 原意：衡量局部非流动性环境中的高可观察算法证据关注；低证据不等于已知人工。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：U*mean(z10,z11,z12)，三个状态coverage必须均有效；side归约沿当前代码。
- 分子/订单范围：Σside U_i*illiquidity；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；U
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：U_A/B·mean(z10,z11,z12)，保持三项原coverage和方向归约。
- 改了哪个实现约定：状态自身公开，当前后态持有与实际成交价合同不再受旧回放实现误导。  状态自身公开，当前后态持有与实际成交价合同不再受旧回放实现误导。
- 与原问题的差别：仍是局部非流动性环境下的高/低可观察算法证据；低证据不等于已知人工。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 U已是单值，1-U也单值，不再取区间补集。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f129_high_algo_illiquid__side_buy__den_all_orders__win_0930_0935;f129_high_algo_illiquid__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:542；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC145 f130_low_algo_illiquid / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=1。取决于union；自身构造全部公开；A=3，B=4。

- 纯T是否属于原行为：是：公开状态与订单域按原构造使用纯T。
- 原意：衡量局部非流动性环境中的低可观察算法证据关注；低证据不等于已知人工。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：(1-U)*mean(z10,z11,z12)，三个状态coverage必须均有效；side归约沿当前代码。
- 分子/订单范围：Σside(1-U_i)*illiquidity；[09:30,09:35)全部count_eligible_pre订单；buy方向分子 || [09:30,09:35)全部count_eligible_pre订单；sell方向分子
- 分母/权重：N=股票日[09:30,09:35)全部有效去重新委托数（count_eligible_pre）；买卖方向只筛分子，分母两方向共用N；1-U
- 沪市缺口与常见程度：自身无隐藏P依赖；差别仅来自所选单值union成员。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：(1-U_A/B)·mean(z10,z11,z12)，保持三项原coverage和方向归约。
- 改了哪个实现约定：状态自身公开，当前后态持有与实际成交价合同不再受旧回放实现误导。  状态自身公开，当前后态持有与实际成交价合同不再受旧回放实现误导。
- 与原问题的差别：仍是局部非流动性环境下的高/低可观察算法证据；低证据不等于已知人工。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 U已是单值，1-U也单值，不再取区间补集。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f130_low_algo_illiquid__side_buy__den_all_orders__win_0930_0935;f130_low_algo_illiquid__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:542；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC146 f131_maker_minus_taker / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：买卖目的共同域包含实际taker纯T；其passive贡献0。
- 原意：比较有算法证据的近触价被动供给与主动索取活动。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：joint_maker域；(ΣU*passive-ΣU*M)/(ΣU*passive+ΣU*M)，保留零活动缺失。
- 分子/订单范围：Σjoint_side U*passive - Σjoint_side U*aggressive；本方向base & U_observed & passive_valid & aggressive_valid
- 分母/权重：同方向joint_maker中ΣU*passive+ΣU*aggressive；总活动为0时结果为0，不除N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：(Σjoint U_A/B·passive_v-Σjoint U_A/B·M_v)/(两者之和)，joint按公开局部资格，分母用活动总量，保留原零活动/可用性约定。
- 改了哪个实现约定：passive/M使用已采取的流动性方式，不认证原类型。  passive/M使用已采取的流动性方式，不认证原类型。
- 与原问题的差别：仍是实际供给与索取的相对目的差。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 两项和joint同时重建，不能统一除Nv；没有未知属性集合。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f131_maker_minus_taker__side_buy__den_all_orders__win_0930_0935;f131_maker_minus_taker__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:542；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC147 f132_refill_minus_withdrawal / 全部注册变体

分类：上一轮4；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：补量不含从未显示报价的纯T；撤退计旧主动C/显示A，纯T冲击和U证据保留。
- 原意：比较冲击后的补回与撤走活动的相对强弱。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：joint_recovery域；(refill-withdraw)/(refill+withdraw)，joint_count/N>=0.8发布门。
- 分子/订单范围：Σjoint_side p03 - Σjoint_side p29；本方向base & refill_valid & withdrawal_valid；全域joint_share>=0.8
- 分母/权重：同方向joint_recovery中Σp03+Σp29；分母为0输出0；另以两方向joint_recovery订单数/N>=0.8决定能否出值；p03的refresh与p29的U/retreat
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：refill=显示refresh_v·passive_v·公开恢复量；withdraw=U_A/B·retreat_obs·公开冲击。共同joint域内算(refill-withdraw)/(refill+withdraw)，原joint_count/Nv>=0.8门不改。
- 改了哪个实现约定：补量的A限定来自显示深度维护；撤退按真实暴露降低，不再要求未知纯T原价。  补量的A限定来自显示深度维护；撤退按真实暴露降低，不再要求未知纯T原价。
- 与原问题的差别：仍是实际流动性恢复与抽离的平衡；B仅经U中的执行代理扩展证据口径。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮4→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 上一轮把补量改问归4不成立；两边的实际动作都能单值构造，活动分母和发布门各自保留。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E1;E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f132_refill_minus_withdrawal__side_buy__den_all_orders__win_0930_0935;f132_refill_minus_withdrawal__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:542；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466;因子/algobench/src/algobench/algorithm_purpose_factors.py:93;因子/algobench/src/algobench/algorithm_purpose_factors.py:587；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。

#### LC148 f133_directional_taker_net / 全部注册变体

分类：上一轮3；本轮A=3，B=4；自身=3。自身局部构造3；另经U或L/R传播：A=3，B=4。

- 纯T是否属于原行为：是：有实际方向的taker纯T是核心。
- 原意：衡量算法主动压力在买卖两方向的相对份额。 出处：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准
- 逻辑必需：本方向U*M*x09 / 双方向总主动压力；不按N归约。
- 分子/订单范围：Σ本方向 U*aggressive*x09（买/卖门分别来自p13/p14）；base中双方向压力全域；分子选择本方向压力
- 分母/权重：Σ全部buy压力+Σ全部sell压力（p13+p14）；总压力为0输出0，不除N；U
- 沪市缺口与常见程度：原始类型标签/纯T原限价不可见；本构造只取设计行为需要的显示报价、实际执行、主动C与公开队列，不反推未执行限价。 频率引用F1/F2/F3；无该分支独立占比。
- 单值还原或改法：本方向ΣU_A/B·M_v·x09 / 双方向总主动压力；原零活动约定和各方向门不改。
- 改了哪个实现约定：实际M代原类型；两侧压力共用同一单值U。  实际M代原类型；两侧压力共用同一单值U。
- 与原问题的差别：仍是实际主动压力的方向份额。
- 最深成交/扫档/饱和核审查：不依赖未知价格核接近饱和作本行3类证明。
- 分类理由与变动：上一轮3→本轮A3：给出可计算的公开单值；以设计行为解释显示资格、实际交易方式或自然零队列，替换旧源码类型/缺失等约定；不再用规则区间充当还原。 分母是总压力而非Nv，不产生原价集合。 B采用4类实际执行代理，经相应U/L/R或child传递为4；不把“可算”误称原问题完全恢复。
- 是否需实测：是（尚未运行）。项目E4;EU，按前述深市遮蔽方案逐分支及完整股票日检验。
- 待裁定边界： A/B为待选分析方案；B的4类成员不会因上层状态公开而自动变回3。
- 登记状态：登记状态不变；仅分析建议
- 对应列：f133_directional_taker_net__side_buy__den_all_orders__win_0930_0935;f133_directional_taker_net__side_sell__den_all_orders__win_0930_0935
- 证据定位：PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §8；当前v5公式及joint比值以algorithm_purpose_factors.py为准；静态分子/域/分母入口：因子/algobench/src/algobench/algorithm_purpose_factors.py:542；因子/algobench/src/algobench/algorithm_purpose_factors.py:212;因子/algobench/src/algobench/algorithm_purpose_factors.py:542;因子/algobench/src/algobench/formal_contexts.py:179;因子/algobench/src/algobench/formal_aggregation.py:466；频率：10-14可行集报告、10-16可见变换/G0报告、10-08深市委托类型原结果表；本轮口径：decisions/2026-10-16-sse-bounded-error-factor-contract.md、decisions/2026-10-16-sse-visible-order-factor-contract.md；逐卡修订见本报告。
