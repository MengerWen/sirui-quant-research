# 现有因子附录：FAM-REF-SSE-OLD-001

生成日期：2026-10-30。生成依据 commit：`9674901c4b6559d95a202554e5a8eeea2548e6f6`。
主文件：[existing-factors.md](existing-factors.md)。本文件与主文件一起使用。

## FAM-REF-SSE-OLD-001 · 沪市 旧因子库

市场：sse；列数：272。权威登记：`因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=old); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666`。

参照族文件：[原登记](../../families/FAM-REF-SSE-OLD-001.yaml)。

### f03_curg_hybrid_c

含义：逐次撤单加权。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:186](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L186)。

深市当前登记引用：record_id=`f03_hybrid_v2_count`；logic=`cancel_urgency`；formula_source=`PLAN §4, factor 3`。

沪市正式构造原文：version=shared：s_i=Σ(qc/Qv)·K_hybrid(t0,tC)，t0=该订单首条公开消息时刻；保持冻结核、horizon与归约。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f03_curg_hybrid_c__side_buy__den_all_orders__win_0930_0935
f03_curg_hybrid_c__side_sell__den_all_orders__win_0930_0935
```

### f04_fastcancel_1s_c

含义：与 f04_fastcancel_3s_c：逐事件计算并保持独立。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:213](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L213)。

深市当前登记引用：record_id=`f04_1s_v2_count`；logic=`subhuman_latency_cancel`；formula_source=`PLAN §4, factor 4`。

沪市正式构造原文：version=shared：1s、3s两变体各用自己的冻结墙钟核，s_i=Σ(qc/Qv)·K_wall(t0,tC)，除共同Nv。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f04_fastcancel_1s_c__side_buy__den_all_orders__win_0930_0935
f04_fastcancel_1s_c__side_sell__den_all_orders__win_0930_0935
```

### f05_fleet_c

含义：事件时点的撤余量强度。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:255](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L255)。

深市当前登记引用：record_id=`f05_default_v2_count`；logic=`fleeting_unfilled`；formula_source=`PLAN §4, factor 5`。

沪市正式构造原文：version=shared：s_i=Σ(qc/Qv)·K_hybrid(t0,tC)·(qc/rem_before)，逐次以公开C/T维护撤前余量。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f05_fleet_c__side_buy__den_all_orders__win_0930_0935
f05_fleet_c__side_sell__den_all_orders__win_0930_0935
```

### f06_touchfleet_c

含义：统一有效价格和被动近触价口径。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:300](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L300)。

深市当前登记引用：record_id=`f06_default_v2_count`；logic=`near_touch_fleeting`；formula_source=`PLAN §4, factor 6`。

沪市正式构造原文：version=shared：纯成交被动性为0；有初始成交的挂出余量按入场前盘口取被动性0。其余按进场前盘口计算原f05×被动性×近触核，沿用Qv、t0和观察期。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f06_touchfleet_c__side_buy__den_all_orders__win_0930_0935
f06_touchfleet_c__side_sell__den_all_orders__win_0930_0935
```

### f07_pfexit_c

含义：只计算最后成交之后的撤单增量。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:339](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L339)。

深市当前登记引用：record_id=`f07_default_v2_count`；logic=`partial_fill_exit`；formula_source=`PLAN §4, factor 7`。

沪市正式构造原文：version=shared：以最后公开成交后的真实可管理余量为分母，对其后的主动C用原成交→C核求和；无剩余挂单和主动C则0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f07_pfexit_c__side_buy__den_all_orders__win_0930_0935
f07_pfexit_c__side_sell__den_all_orders__win_0930_0935
```

### f10_repost_cf_c

含义：同侧候选边的时间、数量、价格核乘积，仅保留 cancel-first。 来源：[reports/2026-08/2026-08-27-旧因子源码审计与调整.md:73](../../../../reports/2026-08/2026-08-27-旧因子源码审计与调整.md#L73)。

深市当前登记引用：record_id=`f10_cancel_first_v2_count`；logic=`soft_repost`；formula_source=`PLAN §4, factor 10`。

沪市正式构造原文：version=shared：采用P_pair公开单值候选：旧主动C，Qv数量门与核，t0/C时序；新纯T走已成交通道、M=1、价格相似因子=1，A新单按pA和公开BBO走原普通/可成交核。候选先建后local-best，边分数赋回原订单。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f10_repost_cf_c__side_buy__den_all_orders__win_0930_0935
f10_repost_cf_c__side_sell__den_all_orders__win_0930_0935
```

### f10_repost_rf_c

含义：同上，仅保留 replace-first。 来源：[reports/2026-08/2026-08-27-旧因子源码审计与调整.md:74](../../../../reports/2026-08/2026-08-27-旧因子源码审计与调整.md#L74)。

深市当前登记引用：record_id=`f10_replace_first_v2_count`；logic=`soft_repost`；formula_source=`PLAN §4, factor 10`。

沪市正式构造原文：version=shared：采用P_pair公开单值候选：旧主动C，Qv数量门与核，t0/C时序；新纯T走已成交通道、M=1、价格相似因子=1，A新单按pA和公开BBO走原普通/可成交核。候选先建后local-best，边分数赋回原订单。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f10_repost_rf_c__side_buy__den_all_orders__win_0930_0935
f10_repost_rf_c__side_sell__den_all_orders__win_0930_0935
```

### f10_repost_both_c

含义：cancel-first 与 replace-first 的并集。 来源：[reports/2026-08/2026-08-27-旧因子源码审计与调整.md:75](../../../../reports/2026-08/2026-08-27-旧因子源码审计与调整.md#L75)。

深市当前登记引用：record_id=`f10_both_v2_count`；logic=`soft_repost`；formula_source=`PLAN §4, factor 10`。

沪市正式构造原文：version=shared：采用P_pair公开单值候选：旧主动C，Qv数量门与核，t0/C时序；新纯T走已成交通道、M=1、价格相似因子=1，A新单按pA和公开BBO走原普通/可成交核。候选先建后local-best，边分数赋回原订单。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f10_repost_both_c__side_buy__den_all_orders__win_0930_0935
f10_repost_both_c__side_sell__den_all_orders__win_0930_0935
```

### f11_urgentrep_c

含义：urgent_repost：急迫重挂。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:628](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L628)。

深市当前登记引用：record_id=`f11_default_v2_count`；logic=`urgent_repost`；formula_source=`PLAN §4, factor 11`。

沪市正式构造原文：version=shared：沿P_pair单值边，乘K_hybrid(旧单t0,旧C)，再按原local-best和订单max归约。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f11_urgentrep_c__side_buy__den_all_orders__win_0930_0935
f11_urgentrep_c__side_sell__den_all_orders__win_0930_0935
```

### f12_residrep_c

含义：匹配撤单前的剩余任务量。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:487](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L487)。

深市当前登记引用：record_id=`f12_default_v2_count`；logic=`residual_size_repost`；formula_source=`PLAN §4, factor 12`。

沪市正式构造原文：version=shared：P_pair数量门固定用新Qv/旧撤前公开余量（本列的10%残量门），沿原时间/数量核和可成交价格通道重选匹配。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f12_residrep_c__side_buy__den_all_orders__win_0930_0935
f12_residrep_c__side_sell__den_all_orders__win_0930_0935
```

### f13_refresh_c

含义：same_level_refresh：同价刷新。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:646](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L646)。

深市当前登记引用：record_id=`f13_default_v2_count`；logic=`same_level_refresh`；formula_source=`PLAN §4, factor 13`。

沪市正式构造原文：version=shared：旧单须有可撤显示报价，新单计入挂出与纯成交。价格分别取pA与pX；沿原配对、价格衰减核、local-best、双端归属及观察期归约。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f13_refresh_c__side_buy__den_all_orders__win_0930_0935
f13_refresh_c__side_sell__den_all_orders__win_0930_0935
```

### f14_pricesave_c

含义：price_saving_repost：向更省钱方向退价。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:658](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L658)。

深市当前登记引用：record_id=`f14_default_v2_count`；logic=`price_saving_repost`；formula_source=`PLAN §4, factor 14`。

沪市正式构造原文：version=shared：建议新因子S_save_exec：A replacement用原pA；纯T用最深成交价pX，Gx=side·(pX-p_old)，沿原L(-p)与sat((-Gx)+;c_price)重匹配、归约。纯T保留，价格标明为实际执行价，不填成原限价。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f14_pricesave_c__side_buy__den_all_orders__win_0930_0935
f14_pricesave_c__side_sell__den_all_orders__win_0930_0935
```

### f15_aggrep_c

含义：aggressive_repost：向更易成交方向追价。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:668](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L668)。

深市当前登记引用：record_id=`f15_default_v2_count`；logic=`aggressive_repost`；formula_source=`PLAN §4, factor 15`。

沪市正式构造原文：version=shared：建议S_chase_exec：A用pA，纯T用pX，Gx=side·(pX-p_old)，按原L(-p)×sat(Gx+;c_price)和原匹配归约；保留实际扫档数作执行深度核验，不把扫档数冒充愿付价。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f15_aggrep_c__side_buy__den_all_orders__win_0930_0935
f15_aggrep_c__side_sell__den_all_orders__win_0930_0935
```

### f16_queueimp_same_c

含义：同价队列改善。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:544](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L544)。

深市当前登记引用：record_id=`f16_queueimp_same_v2_count`；logic=`queueimp_same`；formula_source=`2026-08-28 old-factor revision section 13`。

沪市正式构造原文：version=shared：同价比较用新单公开价格（无挂单时为最深成交价pX）；即时完成新单前排量为0；queueimp_same与frontkeep不要求新单挂出，沿用各自原评分公式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f16_queueimp_same_c__side_buy__den_all_orders__win_0930_0935
f16_queueimp_same_c__side_sell__den_all_orders__win_0930_0935
```

### f16_priceprio_c

含义：改价后获得更高价格优先级。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:570](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L570)。

深市当前登记引用：record_id=`f16_priceprio_v2_count`；logic=`priceprio`；formula_source=`2026-08-28 old-factor revision section 13`。

沪市正式构造原文：version=shared：建议S_priceprio_exec：A用pA，纯T用pX，Gx=side·(pX-p_old)，原L(-p)·sat(Gx+;c_price)给单值；即时终点ahead=0但该价格幅度分量不依赖队列。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f16_priceprio_c__side_buy__den_all_orders__win_0930_0935
f16_priceprio_c__side_sell__den_all_orders__win_0930_0935
```

### f16_frontkeep_c

含义：同价维持队首。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:592](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L592)。

深市当前登记引用：record_id=`f16_frontkeep_v2_count`；logic=`frontkeep`；formula_source=`2026-08-28 old-factor revision section 13`。

沪市正式构造原文：version=shared：同价比较用新单公开价格（无挂单时为最深成交价pX）；即时完成新单前排量为0；queueimp_same与frontkeep不要求新单挂出，沿用各自原评分公式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f16_frontkeep_c__side_buy__den_all_orders__win_0930_0935
f16_frontkeep_c__side_sell__den_all_orders__win_0930_0935
```

### f16_priorityworse_c

含义：优先级恶化。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:621](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L621)。

深市当前登记引用：record_id=`f16_priorityworse_v2_count`；logic=`priorityworse`；formula_source=`2026-08-28 old-factor revision section 13`。

沪市正式构造原文：version=shared：与其余f16分量共用完整候选和local-best匹配；匹配后新单为纯成交单的priorityworse乘子为0。挂出新单沿原退价、同价排队劣化、双端归属、观察期及side/Nv归约。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f16_priorityworse_c__side_buy__den_all_orders__win_0930_0935
f16_priorityworse_c__side_sell__den_all_orders__win_0930_0935
```

### f19_c2mkt_c

含义：cancel_to_marketable：撤被动单后改为主动成交。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:727](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L727)。

深市当前登记引用：record_id=`f19_default_v2_count`；logic=`cancel_to_marketable`；formula_source=`PLAN §4, factor 19`。

沪市正式构造原文：version=shared：P_pair只取cf残量边；新纯T的M=1，速度X=Σ公开成交q·K(t0,tT)/Qv，为单值；有A新单按公开执行/显示M规则。s=max L(-p)·M·X，沿原分子Nv。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f19_c2mkt_c__side_buy__den_all_orders__win_0930_0935
f19_c2mkt_c__side_sell__den_all_orders__win_0930_0935
```

### f51_revcycle_c

含义：active_revision_cycle：完整主动改挂闭环（五环）。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:765](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L765)。

深市当前登记引用：record_id=`f51_default_v1_count`；logic=`active_revision_cycle`；formula_source=`PLAN §4, factor 51`。

沪市正式构造原文：version=px：f51_revcycle_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。；version=act：f51_revcycle_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f51_revcycle_c__side_buy__den_all_orders__win_0930_0935
f51_revcycle_c__side_sell__den_all_orders__win_0930_0935
```

### f26_aggburst_c

含义：aggressive_burst：同方向主动成交簇。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:834](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L834)。

深市当前登记引用：record_id=`f26_adjacent_v2_count`；logic=`aggressive_burst`；formula_source=`PLAN §4, factor 26`。

沪市正式构造原文：version=shared：同侧主动节点；3.11秒闭连接门、10%精确整数数量门；同侧相邻极大连续段；固定严格观察期限。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f26_aggburst_c__score_v2__side_buy__den_all_orders__win_0930_0935
f26_aggburst_c__score_v2__side_sell__den_all_orders__win_0930_0935
```

### f27_childseq_c

含义：child_execution_sequence：同方向子单执行序列。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:846](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L846)。

深市当前登记引用：record_id=`f27_adjacent_v2_count`；logic=`child_execution_sequence`；formula_source=`PLAN §4, factor 27`。

沪市正式构造原文：version=shared：同侧主动节点；3.11秒闭连接门、10%精确整数数量门；同侧相邻极大连续段；固定严格观察期限。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f27_childseq_c__score_v2__side_buy__den_all_orders__win_0930_0935
f27_childseq_c__score_v2__side_sell__den_all_orders__win_0930_0935
```

### f28_liqswitch_c

含义：liquidity_switching_cycle：挂单与吃单方式切换。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:856](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L856)。

深市当前登记引用：record_id=`f28_default_v1_count`；logic=`liquidity_switching_cycle`；formula_source=`PLAN §4, factor 28`。

沪市正式构造原文：version=shared：在P_pair单值图上建链；各节点M按公开执行/显示规则，Qv给完成率，沿原被动首单、后继M、正向M增量、边低分位与链长GM。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f28_liqswitch_c__side_buy__den_all_orders__win_0930_0935
f28_liqswitch_c__side_sell__den_all_orders__win_0930_0935
```

### f29_softrun_c

含义：soft_run_membership：软订单链参与度。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:876](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L876)。

深市当前登记引用：record_id=`f29_default_v1_count`；logic=`soft_run_membership`；formula_source=`PLAN §4, factor 29`。

沪市正式构造原文：version=shared：用P_pair全域重选匹配，按节点入射边质量和原饱和核归约。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f29_softrun_c__side_buy__den_all_orders__win_0930_0935
f29_softrun_c__side_sell__den_all_orders__win_0930_0935
```

### f30_longrun_c

含义：几何平均边质量 × 路径长度。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:801](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L801)。

深市当前登记引用：record_id=`f30_default_v2_count`；logic=`long_run_saturation`；formula_source=`PLAN §4, factor 30`。

沪市正式构造原文：version=shared：P_pair图保留合法cf、至少2边、唯一首尾和无分支环；路径GM边质量×原长度核，按原节点归属赋分。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f30_longrun_c__side_buy__den_all_orders__win_0930_0935
f30_longrun_c__side_sell__den_all_orders__win_0930_0935
```

### f31_hcrun_c

含义：最弱边门槛化质量 × 路径长度。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:835](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L835)。

深市当前登记引用：record_id=`f31_default_v2_count`；logic=`high_confidence_run`；formula_source=`PLAN §4, factor 31`。

沪市正式构造原文：version=shared：沿f30单值路径，以最弱边相对固定tau_hc的超额×长度饱和；门未过得0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f31_hcrun_c__side_buy__den_all_orders__win_0930_0935
f31_hcrun_c__side_sell__den_all_orders__win_0930_0935
```

### f32_reprice_c

含义：repricing_run：连续改价链。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:910](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L910)。

深市当前登记引用：record_id=`f32_default_v1_count`；logic=`repricing_run`；formula_source=`PLAN §4, factor 32`。

沪市正式构造原文：version=shared：新因子S_reprice_exec用A的pA、纯T的pX计算逐边Gx；沿原非零比例、方向一致性、平均绝对价差、链质量和长度核重建单值链。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f32_reprice_c__side_buy__den_all_orders__win_0930_0935
f32_reprice_c__side_sell__den_all_orders__win_0930_0935
```

### f33_bbofollow_c

含义：bbo_following_run：跟随最优报价的改挂链。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:920](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L920)。

深市当前登记引用：record_id=`f33_default_v1_count`；logic=`bbo_following_run`；formula_source=`PLAN §4, factor 33`。

沪市正式构造原文：version=shared：公开配对图计入纯成交新单，挂出取pA、纯成交取pX；新旧价变减对应同侧BBO变动的残差套原核，沿原匹配、建链与归约。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f33_bbofollow_c__side_buy__den_all_orders__win_0930_0935
f33_bbofollow_c__side_sell__den_all_orders__win_0930_0935
```

### f34_queueopt_c

含义：queue_optimizing_run：连续队列优化链。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:936](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L936)。

深市当前登记引用：record_id=`f34_default_v1_count`；logic=`queue_optimizing_run`；formula_source=`PLAN §4, factor 34`。

沪市正式构造原文：version=shared：P_pair图中对所有初始即成新单取ahead=0，A用真实FIFO；以原逐边(旧ahead-新ahead)+/旧ahead、Qv数量守恒、链质量和长度给单值。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f34_queueopt_c__side_buy__den_all_orders__win_0930_0935
f34_queueopt_c__side_sell__den_all_orders__win_0930_0935
```

### f35_costsave_c

含义：cost_saving_run：连续价格节省链。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:946](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L946)。

深市当前登记引用：record_id=`f35_default_v1_count`；logic=`cost_saving_run`；formula_source=`PLAN §4, factor 35`。

沪市正式构造原文：version=shared：S_saving_exec沿P_pair图，用A/pX的实际有向节约差、Qv守恒及完成率，保持原方向一致性和节约核。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f35_costsave_c__side_buy__den_all_orders__win_0930_0935
f35_costsave_c__side_sell__den_all_orders__win_0930_0935
```

### f36_escalate_c

含义：aggressive_escalation_run：逐步提高成交紧迫度。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:958](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L958)。

深市当前登记引用：record_id=`f36_default_v1_count`；logic=`aggressive_escalation_run`；formula_source=`PLAN §4, factor 36`。

沪市正式构造原文：version=shared：P_pair价格分支计入全部有公开价格的边，挂出取pA、纯成交取pX；原非零价变符号一致性×正向价变饱和核与原主动性分支取max，再乘原链质量、长度和Qv数量守恒。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f36_escalate_c__side_buy__den_all_orders__win_0930_0935
f36_escalate_c__side_sell__den_all_orders__win_0930_0935
```

### f37_complete_c

含义：execution_completing_run：任务量逐步完成。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:972](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L972)。

深市当前登记引用：record_id=`f37_default_v1_count`；logic=`execution_completing_run`；formula_source=`PLAN §4, factor 37`。

沪市正式构造原文：version=shared：P_pair单值图上，原链成交量/根节点Qv及Qv守恒、边质量、长度均按原式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f37_complete_c__side_buy__den_all_orders__win_0930_0935
f37_complete_c__side_sell__den_all_orders__win_0930_0935
```

### f38_adaptive_c

含义：state_adaptive_run：状态自适应订单链。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:982](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L982)。

深市当前登记引用：record_id=`f38_default_v1_count`；logic=`state_adaptive_run`；formula_source=`PLAN §4, factor 38`。

沪市正式构造原文：version=px：f38_adaptive_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。；version=act：f38_adaptive_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f38_adaptive_c__side_buy__den_all_orders__win_0930_0935
f38_adaptive_c__side_sell__den_all_orders__win_0930_0935
```

### f40_iceberg_c

含义：成交消耗后的受限全局补量分配。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:906](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L906)。

深市当前登记引用：record_id=`f40_default_v2_count`；logic=`iceberg_like_replenishment`；formula_source=`PLAN §4, factor 40`。

沪市正式构造原文：version=shared：完整公开生命周期计入纯成交新单；挂出价取pA、纯成交价取pX。沿原L类型门、成交片段、时间/价格/数量核、精确匹配、简单路径与归属。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f40_iceberg_c__side_buy__den_all_orders__win_0930_0935
f40_iceberg_c__side_sell__den_all_orders__win_0930_0935
```

### f41_reactive_c

含义：reactive_nonperiodic_run：事件驱动而非时钟驱动。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1006](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1006)。

深市当前登记引用：record_id=`f41_default_v1_count`；logic=`reactive_nonperiodic_run`；formula_source=`PLAN §4, factor 41`。

沪市正式构造原文：version=px：f41_reactive_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。；version=act：f41_reactive_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f41_reactive_c__side_buy__den_all_orders__win_0930_0935
f41_reactive_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_own_c

含义：与 f42_bq_opp_c：限定存活被动订单的单边 BBO 响应。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:1003](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L1003)。

深市当前登记引用：record_id=`f42_own_bbo_v2_count`；logic=`best_quote_response_own_bbo`；formula_source=`PLAN §4, factor 42`。

沪市正式构造原文：version=px：f42_bq_own_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。；version=act：f42_bq_own_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f42_bq_own_c__side_buy__den_all_orders__win_0930_0935
f42_bq_own_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_opp_c

含义：限定存活被动订单的单边 BBO 响应。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:1003](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L1003)。

深市当前登记引用：record_id=`f42_opposite_bbo_v2_count`；logic=`best_quote_response_opposite_bbo`；formula_source=`PLAN §4, factor 42`。

沪市正式构造原文：version=px：f42_bq_opp_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。；version=act：f42_bq_opp_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f42_bq_opp_c__side_buy__den_all_orders__win_0930_0935
f42_bq_opp_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_own_eventmatch_c

含义：触发事件与门控：`own_bbo_single_side_tick_change_v1` / 无；匹配动作：`aggressive` → `chase`; `retreat` → `retreat`；响应订单：新 / 旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3276](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3276)。

深市当前登记引用：record_id=`f42_bq_own_eventmatch_v1_count`；logic=`f42_bq_own_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：经典和eventmatch用R_obs单值动作：A改挂用实际pA追退，主动C用真实缩量，纯T保留实际转主动的M增量/零队列通道；保持原BBO先行、存活被动、去自触发、3.11s与各版ownership和匹配。targetrepair单独按A报价给目标距离。；version=act：经典和eventmatch用R_obs单值动作：A改挂用实际pA追退，主动C用真实缩量，纯T保留实际转主动的M增量/零队列通道；保持原BBO先行、存活被动、去自触发、3.11s与各版ownership和匹配。targetrepair单独按A报价给目标距离。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f42_bq_own_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f42_bq_own_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_opp_eventmatch_c

含义：触发事件与门控：`opponent_bbo_single_side_tick_change_v1` / 无；匹配动作：`away` → `chase`; `toward` → `retreat`；响应订单：新 / 旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3277](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3277)。

深市当前登记引用：record_id=`f42_bq_opp_eventmatch_v1_count`；logic=`f42_bq_opp_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：经典和eventmatch用R_obs单值动作：A改挂用实际pA追退，主动C用真实缩量，纯T保留实际转主动的M增量/零队列通道；保持原BBO先行、存活被动、去自触发、3.11s与各版ownership和匹配。targetrepair单独按A报价给目标距离。；version=act：经典和eventmatch用R_obs单值动作：A改挂用实际pA追退，主动C用真实缩量，纯T保留实际转主动的M增量/零队列通道；保持原BBO先行、存活被动、去自触发、3.11s与各版ownership和匹配。targetrepair单独按A报价给目标距离。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f42_bq_opp_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f42_bq_opp_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_own_targetrepair_c

含义：触发事件与门控：`own_bbo_single_side_tick_change_v1` / $|p_a^{*,own}-p_i^{old}|\ge tick$；匹配动作：`aggressive` → `target_repair_own`; `retreat` → `target_repair_own`；响应订单：新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3295](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3295)。

深市当前登记引用：record_id=`f42_bq_own_targetrepair_v1_count`；logic=`f42_bq_own_targetrepair`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=shared：目标价为对应BBO_after+(旧价-BBO_before)；挂出新单用pA、纯成交新单用pX。原目标距离改善核、1tick目标变化门、new ownership和匹配保持不变。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f42_bq_own_targetrepair_c__side_buy__den_all_orders__win_0930_0935
f42_bq_own_targetrepair_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_opp_targetrepair_c

含义：触发事件与门控：`opponent_bbo_single_side_tick_change_v1` / $|p_a^{*,opp}-p_i^{old}|\ge tick$；匹配动作：`away` → `target_repair_opp`; `toward` → `target_repair_opp`；响应订单：新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3296](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3296)。

深市当前登记引用：record_id=`f42_bq_opp_targetrepair_v1_count`；logic=`f42_bq_opp_targetrepair`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=shared：目标价为对应BBO_after+(旧价-BBO_before)；挂出新单用pA、纯成交新单用pX。原目标距离改善核、1tick目标变化门、new ownership和匹配保持不变。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f42_bq_opp_targetrepair_c__side_buy__den_all_orders__win_0930_0935
f42_bq_opp_targetrepair_c__side_sell__den_all_orders__win_0930_0935
```

### f43_qdformal_c

含义：queue_dilution_response（统一引擎正式版）。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1099](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1099)。

深市当前登记引用：record_id=`f43_formal_v2_count`；logic=`queue_dilution_response_formal`；formula_source=`PLAN §3.11 and §4, factor 43; unified market-impact response`。

沪市正式构造原文：version=shared：所有即时成的新单ahead=0；A用真实FIFO。classic按原队列改善核。eventmatch须满足trigger排旧单前、trigger_qty>0等原门：queue=(0+trigger_qty-0)/trigger_qty=1，max(chase,queue)=1；乘原pair质量、响应核并按new ownership归约。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f43_qdformal_c__side_buy__den_all_orders__win_0930_0935
f43_qdformal_c__side_sell__den_all_orders__win_0930_0935
```

### f43_qdformal_eventmatch_c

含义：触发事件与门控：`surviving_old_order_qty_ahead_strict_increase_v1` / 无；匹配动作：`matched` → `priority`；响应订单：新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3278](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3278)。

深市当前登记引用：record_id=`f43_qdformal_eventmatch_v1_count`；logic=`f43_qdformal_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=shared：所有即时成的新单ahead=0；A用真实FIFO。classic按原队列改善核。eventmatch须满足trigger排旧单前、trigger_qty>0等原门：queue=(0+trigger_qty-0)/trigger_qty=1，max(chase,queue)=1；乘原pair质量、响应核并按new ownership归约。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f43_qdformal_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f43_qdformal_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f44_deplete_c

含义：depletion_or_large_trade_response：深度消耗或大成交响应。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1109](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1109)。

深市当前登记引用：record_id=`f44_default_v1_count`；logic=`depletion_or_large_trade_response`；formula_source=`PLAN §4, factor 44`。

沪市正式构造原文：version=px：f44_deplete_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。；version=act：f44_deplete_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f44_deplete_c__side_buy__den_all_orders__win_0930_0935
f44_deplete_c__side_sell__den_all_orders__win_0930_0935
```

### f44_deplete_eventmatch_c

含义：触发事件与门控：`trade_normal_qty_or_same_side_top5_depletion_v1` / 无；匹配动作：$q\,q_e>0$ → `active_priority`; $q\,q_e<0$ → `retreat`；响应订单：新 / 旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3279](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3279)。

深市当前登记引用：record_id=`f44_deplete_eventmatch_v1_count`；logic=`f44_deplete_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：R_obs按触发方向给单值：同向纯T取已实际发生的主动性增量max(1-Mold,0)，A新单保留公开追价/主动性核；反向风险退让取真实C缩量或A退价。沿原冲击强度、pair数量核、事件核、ownership与订单max。；version=act：R_obs按触发方向给单值：同向纯T取已实际发生的主动性增量max(1-Mold,0)，A新单保留公开追价/主动性核；反向风险退让取真实C缩量或A退价。沿原冲击强度、pair数量核、事件核、ownership与订单max。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f44_deplete_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f44_deplete_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f45_spread_nar_c

含义：f45_spread_wid_c — spread_regime_response：价差变化响应。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1122](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1122)。

深市当前登记引用：record_id=`f45_narrowing_v1_count`；logic=`spread_narrowing_response`；formula_source=`PLAN §4, factor 45`。

沪市正式构造原文：version=px：收窄以R_obs的公开转主动增量和A追价给单值；扩大以公开主动C缩量、A退价给单值。保持各版本事件门、匹配及new/old_or_new归属；纯T仍可作为触发成交。；version=act：收窄以R_obs的公开转主动增量和A追价给单值；扩大以公开主动C缩量、A退价给单值。保持各版本事件门、匹配及new/old_or_new归属；纯T仍可作为触发成交。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f45_spread_nar_c__side_buy__den_all_orders__win_0930_0935
f45_spread_nar_c__side_sell__den_all_orders__win_0930_0935
```

### f45_spread_wid_c

含义：spread_regime_response：价差变化响应。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1122](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1122)。

深市当前登记引用：record_id=`f45_widening_v1_count`；logic=`spread_widening_response`；formula_source=`PLAN §4, factor 45`。

沪市正式构造原文：version=shared：f45_spread_wid_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f45_spread_wid_c__side_buy__den_all_orders__win_0930_0935
f45_spread_wid_c__side_sell__den_all_orders__win_0930_0935
```

### f45_spread_nar_eventmatch_c

含义：触发事件与门控：`complete_bbo_spread_strict_narrowing_v1` / 无；匹配动作：`matched` → `active_priority`；响应订单：新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3280](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3280)。

深市当前登记引用：record_id=`f45_spread_nar_eventmatch_v1_count`；logic=`f45_spread_nar_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：收窄以R_obs的公开转主动增量和A追价给单值；扩大以公开主动C缩量、A退价给单值。保持各版本事件门、匹配及new/old_or_new归属；纯T仍可作为触发成交。；version=act：收窄以R_obs的公开转主动增量和A追价给单值；扩大以公开主动C缩量、A退价给单值。保持各版本事件门、匹配及new/old_or_new归属；纯T仍可作为触发成交。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f45_spread_nar_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f45_spread_nar_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f45_spread_wid_eventmatch_c

含义：触发事件与门控：`complete_bbo_spread_strict_widening_v1` / 无；匹配动作：`matched` → `retreat`；响应订单：旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3281](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3281)。

深市当前登记引用：record_id=`f45_spread_wid_eventmatch_v1_count`；logic=`f45_spread_wid_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=shared：收窄以R_obs的公开转主动增量和A追价给单值；扩大以公开主动C缩量、A退价给单值。保持各版本事件门、匹配及new/old_or_new归属；纯T仍可作为触发成交。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f45_spread_wid_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f45_spread_wid_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f46_imbflip_c

含义：imbalance_flip_response：盘口不平衡翻转响应。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1133](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1133)。

深市当前登记引用：record_id=`f46_default_v1_count`；logic=`imbalance_flip_response`；formula_source=`PLAN §4, factor 46`。

沪市正式构造原文：version=px：f46_imbflip_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。；version=act：f46_imbflip_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f46_imbflip_c__side_buy__den_all_orders__win_0930_0935
f46_imbflip_c__side_sell__den_all_orders__win_0930_0935
```

### f46_imbflip_eventmatch_c

含义：触发事件与门控：`observable_top5_imbalance_strict_sign_flip_v1` / 无；匹配动作：$qI_{after}>0$ → `chase`; $qI_{after}<0$ → `retreat`；响应订单：新 / 旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3282](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3282)。

深市当前登记引用：record_id=`f46_imbflip_eventmatch_v1_count`；logic=`f46_imbflip_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：保留严格失衡过零和原冲击强度；同向用R_obs的实际主动增量/A追价，反向用主动C/A退价；按原时序、ownership和数量质量输出单值。；version=act：保留严格失衡过零和原冲击强度；同向用R_obs的实际主动增量/A追价，反向用主动C/A退价；按原时序、ownership和数量质量输出单值。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f46_imbflip_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f46_imbflip_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f47_voljump_c

含义：volatility_jump_response：短时波动上升响应。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1144](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1144)。

深市当前登记引用：record_id=`f47_default_v1_count`；logic=`volatility_jump_response`；formula_source=`PLAN §4, factor 47`。

沪市正式构造原文：version=shared：f47_voljump_c：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f47_voljump_c__side_buy__den_all_orders__win_0930_0935
f47_voljump_c__side_sell__den_all_orders__win_0930_0935
```

### f47_voljump_eventmatch_c

含义：触发事件与门控：`microprice_sigma4_strict_gt_sigma32_complete32_v1` / 无；匹配动作：`matched` → `retreat`；响应订单：旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3283](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3283)。

深市当前登记引用：record_id=`f47_voljump_eventmatch_v1_count`；logic=`f47_voljump_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=shared：波动冲击保持原式；在原活着的显示旧单上计公开C缩量，显示A replacement按pA退价，保持原响应核、pair质量和ownership；纯T不作新显示退让动作。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f47_voljump_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f47_voljump_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f81_algo_recent_jump_eventmatch_c

含义：触发事件与门控：`adjacent_observable_microprice_jump_ge_one_tick_v1` / 无；匹配动作：$q\Delta microprice>0$ → `chase`; $q\Delta microprice<0$ → `retreat`；响应订单：新 / 旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3294](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3294)。

深市当前登记引用：record_id=`f81_algo_recent_jump_eventmatch_v1_count`；logic=`f81_algo_recent_jump_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：S_81_exec：保留最近相邻微价格跳动的严格先行触发与原old_or_new ownership，不增加8事件窗口。A用pA、纯T用pX计算Gx；aligned用K(Gx+)的实际追价，opposed用主动C的qc/rem或K((-Gx)+)的实际显示/执行退价，按原动作profile、pair/事件核和max归约。纯T保留为实际执行响应；它并非显示撤退，也不是未执行愿付价。；version=act：S_81_exec：保留最近相邻微价格跳动的严格先行触发与原old_or_new ownership，不增加8事件窗口。A用pA、纯T用pX计算Gx；aligned用K(Gx+)的实际追价，opposed用主动C的qc/rem或K((-Gx)+)的实际显示/执行退价，按原动作profile、pair/事件核和max归约。纯T保留为实际执行响应；它并非显示撤退，也不是未执行愿付价。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f81_algo_recent_jump_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f81_algo_recent_jump_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f66_algo_ofi8_align_eventmatch_c

含义：触发事件与门控：`ofi8_online_state_increment_aligned_v1` / 无；匹配动作：`aligned` → `active_priority`；响应订单：新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3284](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3284)。

深市当前登记引用：record_id=`f66_algo_ofi8_align_eventmatch_v1_count`；logic=`f66_algo_ofi8_align_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：S_66_exec：保留8事件OFI原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。；version=act：S_66_exec：保留8事件OFI原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f66_algo_ofi8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f66_algo_ofi8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f67_algo_ofi8_oppose_eventmatch_c

含义：触发事件与门控：`ofi8_online_state_increment_opposed_v1` / 无；匹配动作：`opposed` → `retreat`；响应订单：旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3285](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3285)。

深市当前登记引用：record_id=`f67_algo_ofi8_oppose_eventmatch_v1_count`；logic=`f67_algo_ofi8_oppose_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：8事件OFI状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。；version=act：8事件OFI状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f67_algo_ofi8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f67_algo_ofi8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f68_algo_ofi32_align_eventmatch_c

含义：触发事件与门控：`ofi32_online_state_increment_aligned_v1` / 无；匹配动作：`aligned` → `active_priority`；响应订单：新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3286](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3286)。

深市当前登记引用：record_id=`f68_algo_ofi32_align_eventmatch_v1_count`；logic=`f68_algo_ofi32_align_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：S_68_exec：保留32事件OFI原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。；version=act：S_68_exec：保留32事件OFI原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f68_algo_ofi32_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f68_algo_ofi32_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f69_algo_ofi32_oppose_eventmatch_c

含义：触发事件与门控：`ofi32_online_state_increment_opposed_v1` / 无；匹配动作：`opposed` → `retreat`；响应订单：旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3287](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3287)。

深市当前登记引用：record_id=`f69_algo_ofi32_oppose_eventmatch_v1_count`；logic=`f69_algo_ofi32_oppose_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：32事件OFI状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。；version=act：32事件OFI状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f69_algo_ofi32_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f69_algo_ofi32_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f70_algo_tradeflow8_align_eventmatch_c

含义：触发事件与门控：`tradeflow8_event_position_state_increment_aligned_v1` / 无；匹配动作：`aligned` → `active_priority`；响应订单：新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3288](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3288)。

深市当前登记引用：record_id=`f70_algo_tradeflow8_align_eventmatch_v1_count`；logic=`f70_algo_tradeflow8_align_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：S_70_exec：保留8事件成交流原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。；version=act：S_70_exec：保留8事件成交流原触发与new ownership；A用pA、纯T用pX计算chase=K(Gx+)；active按原response_marketability_gain（纯T Mnew=1）。active_priority=max(chase,active)，乘原pair/事件核并按原动作max归约，不删纯T。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f70_algo_tradeflow8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f70_algo_tradeflow8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f71_algo_tradeflow8_oppose_eventmatch_c

含义：触发事件与门控：`tradeflow8_event_position_state_increment_opposed_v1` / 无；匹配动作：`opposed` → `retreat`；响应订单：旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3289](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3289)。

深市当前登记引用：record_id=`f71_algo_tradeflow8_oppose_eventmatch_v1_count`；logic=`f71_algo_tradeflow8_oppose_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：8事件主动成交方向流状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。；version=act：8事件主动成交方向流状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f71_algo_tradeflow8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f71_algo_tradeflow8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f76_algo_trend8_align_eventmatch_c

含义：触发事件与门控：`microprice_trend8_online_state_increment_aligned_v1` / 无；匹配动作：`aligned` → `chase`；响应订单：新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3290](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3290)。

深市当前登记引用：record_id=`f76_algo_trend8_align_eventmatch_v1_count`；logic=`f76_algo_trend8_align_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：S_76_exec：保留8事件微价格趋势原触发与new ownership；A用pA、纯T用pX，Gx=side·(p_new_obs-p_oldA)，chase=K(Gx+)；乘原pair和事件核并按原动作max归约。该模板是chase-only，Mnew=1/ahead=0不额外加进原profile，也不能据此把chase写1。；version=act：S_76_exec：保留8事件微价格趋势原触发与new ownership；A用pA、纯T用pX，Gx=side·(p_new_obs-p_oldA)，chase=K(Gx+)；乘原pair和事件核并按原动作max归约。该模板是chase-only，Mnew=1/ahead=0不额外加进原profile，也不能据此把chase写1。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f76_algo_trend8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f76_algo_trend8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f77_algo_trend8_oppose_eventmatch_c

含义：触发事件与门控：`microprice_trend8_online_state_increment_opposed_v1` / 无；匹配动作：`opposed` → `retreat`；响应订单：旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3291](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3291)。

深市当前登记引用：record_id=`f77_algo_trend8_oppose_eventmatch_v1_count`；logic=`f77_algo_trend8_oppose_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：8事件微价格趋势状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。；version=act：8事件微价格趋势状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f77_algo_trend8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f77_algo_trend8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f78_algo_trend32_align_eventmatch_c

含义：触发事件与门控：`microprice_trend32_online_state_increment_aligned_v1` / 无；匹配动作：`aligned` → `chase`；响应订单：新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3292](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3292)。

深市当前登记引用：record_id=`f78_algo_trend32_align_eventmatch_v1_count`；logic=`f78_algo_trend32_align_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：S_78_exec：保留32事件微价格趋势原触发与new ownership；A用pA、纯T用pX，Gx=side·(p_new_obs-p_oldA)，chase=K(Gx+)；乘原pair和事件核并按原动作max归约。该模板是chase-only，Mnew=1/ahead=0不额外加进原profile，也不能据此把chase写1。；version=act：S_78_exec：保留32事件微价格趋势原触发与new ownership；A用pA、纯T用pX，Gx=side·(p_new_obs-p_oldA)，chase=K(Gx+)；乘原pair和事件核并按原动作max归约。该模板是chase-only，Mnew=1/ahead=0不额外加进原profile，也不能据此把chase写1。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f78_algo_trend32_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f78_algo_trend32_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f79_algo_trend32_oppose_eventmatch_c

含义：触发事件与门控：`microprice_trend32_online_state_increment_opposed_v1` / 无；匹配动作：`opposed` → `retreat`；响应订单：旧或新。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:3293](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L3293)。

深市当前登记引用：record_id=`f79_algo_trend32_oppose_eventmatch_v1_count`；logic=`f79_algo_trend32_oppose_eventmatch`；formula_source=`2026-08-28 old-factor revision section 27`。

沪市正式构造原文：version=px：32事件微价格趋势状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。；version=act：32事件微价格趋势状态和原先行/去自触发门不变；公开主动C按qc/rem、A replacement按实际pA退价核，沿原retreat动作归属和3.11s门输出单值。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f79_algo_trend32_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935
f79_algo_trend32_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f02_cfrac_c

含义：保留基线，移出算法并集。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:158](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L158)。

深市当前登记引用：record_id=`f02_default_v1_count`；logic=`cancel_fraction`；formula_source=`PLAN §4, factor 2`。

沪市正式构造原文：version=shared：按全部有效可见订单，s_i=Σ主动C量/Qv；按原方向分子和共同Nv归约。Z删除，R删除自动C但保留其公开成交订单身份。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f02_cfrac_c__side_buy__den_all_orders__win_0930_0935
f02_cfrac_c__side_sell__den_all_orders__win_0930_0935
```

### f04_fastcancel_3s_c

含义：逐事件计算并保持独立。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:213](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L213)。

深市当前登记引用：record_id=`f04_3s_v2_count`；logic=`subhuman_latency_cancel`；formula_source=`PLAN §4, factor 4`。

沪市正式构造原文：version=shared：1s、3s两变体各用自己的冻结墙钟核，s_i=Σ(qc/Qv)·K_wall(t0,tC)，除共同Nv。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f04_fastcancel_3s_c__side_buy__den_all_orders__win_0930_0935
f04_fastcancel_3s_c__side_sell__den_all_orders__win_0930_0935
```

### f54_algo_union_strength

含义：最终成员的最强证据。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:1182](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L1182)。

深市当前登记元信息：`{"id":"cons_union","factor_id":"f54_algo_union_strength","layer":"L2","definition":"raw_observable_nested_max_63","value_range":[0.0,1.0]}`。

沪市正式构造原文：version=px：公开方案A的57个保留成员分别在L/P/C/R族内取max，再跨族取max；priorityworse采用sse-public-v5，其余成员采用sse-public-v4定义。沿原方向、Nv、观察期与可观测性归约。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：公开方案A的57个保留成员分别在L/P/C/R族内取max，再跨族取max；priorityworse采用sse-public-v5，其余成员采用sse-public-v4定义。沿原方向、Nv、观察期与可观测性归约。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f54_algo_union_strength__side_buy__den_all_orders__win_0930_0935
f54_algo_union_strength__side_sell__den_all_orders__win_0930_0935
```

### f55_algo_family_breadth

含义：四个机制族的平均强度。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:1206](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L1206)。

深市当前登记元信息：`{"id":"cons_breadth","factor_id":"f55_algo_family_breadth","layer":"L2","definition":"raw_observable_family_mean","value_range":[0.0,1.0]}`。

沪市正式构造原文：version=px：A用第1–3类逐单单值成员；B再加入报告列明的第4类执行代理。逐族先max，再四族算术均值；按原side/Nv归约。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：A用第1–3类逐单单值成员；B再加入报告列明的第4类执行代理。逐族先max，再四族算术均值；按原side/Nv归约。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f55_algo_family_breadth__side_buy__den_all_orders__win_0930_0935
f55_algo_family_breadth__side_sell__den_all_orders__win_0930_0935
```

### f56_algo_second_strongest_family

含义：原始族分数的第二顺序统计量。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:1234](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L1234)。

深市当前登记元信息：`{"id":"cons_top2","factor_id":"f56_algo_second_strongest_family","layer":"L2","definition":"raw_second_family","value_range":[0.0,1.0]}`。

沪市正式构造原文：version=px：A用第1–3类逐单单值成员；B再加入报告列明的第4类执行代理。逐族先max，再取第二强族；按原side/Nv归约。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：A用第1–3类逐单单值成员；B再加入报告列明的第4类执行代理。逐族先max，再取第二强族；按原side/Nv归约。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f56_algo_second_strongest_family__side_buy__den_all_orders__win_0930_0935
f56_algo_second_strongest_family__side_sell__den_all_orders__win_0930_0935
```

### f57_algo_third_strongest_family

含义：原始族分数的第三顺序统计量。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:1234](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L1234)。

深市当前登记元信息：`{"id":"cons_top3","factor_id":"f57_algo_third_strongest_family","layer":"L2","definition":"raw_third_family","value_range":[0.0,1.0]}`。

沪市正式构造原文：version=px：A用第1–3类逐单单值成员；B再加入报告列明的第4类执行代理。逐族先max，再取第三强族；按原side/Nv归约。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：A用第1–3类逐单单值成员；B再加入报告列明的第4类执行代理。逐族先max，再取第三强族；按原side/Nv归约。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f57_algo_third_strongest_family__side_buy__den_all_orders__win_0930_0935
f57_algo_third_strongest_family__side_sell__den_all_orders__win_0930_0935
```

### f58_algo_spread_wide

含义：价差超出最小 tick 的部分占比。$S_i=1$（最小价差）得 0，$S_i\to\infty$ 趋近 1。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1329](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1329)。

深市当前登记元信息：`{"id":"x01_spread_wide","factor_id":"f58_algo_spread_wide","layer":"L3","formula":"x01_spread_wide","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f58_algo_spread_wide__side_buy__den_all_orders__win_0930_0935
f58_algo_spread_wide__side_sell__den_all_orders__win_0930_0935
```

### f59_algo_queue_crowded

含义：同价位队伍里，「我前面的量」占「我前面的量 + 我自己」的比例。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1330](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1330)。

深市当前登记元信息：`{"id":"x02_queue_crowded","factor_id":"f59_algo_queue_crowded","layer":"L3","formula":"x02_queue_crowded","signed":false}`。

沪市正式构造原文：version=px：x02=ahead/(ahead+Qv+eps)，纯T所有类型ahead=0所以x02=0；A从公开FIFO取ahead。乘U_A/B后原归约。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：x02=ahead/(ahead+Qv+eps)，纯T所有类型ahead=0所以x02=0；A从公开FIFO取ahead。乘U_A/B后原归约。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f59_algo_queue_crowded__side_buy__den_all_orders__win_0930_0935
f59_algo_queue_crowded__side_sell__den_all_orders__win_0930_0935
```

### f60_algo_opponent_thin

含义：我这一单相对对手盘深度有多大 → 对手盘有多薄。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1331](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1331)。

深市当前登记元信息：`{"id":"x03_opponent_thin","factor_id":"f60_algo_opponent_thin","layer":"L3","formula":"x03_opponent_thin","signed":false}`。

沪市正式构造原文：version=px：x03=Qv/(Qv+Dopp+eps)；Dopp取t0前公开TopN深度，乘U_A/B。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：x03=Qv/(Qv+Dopp+eps)；Dopp取t0前公开TopN深度，乘U_A/B。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f60_algo_opponent_thin__side_buy__den_all_orders__win_0930_0935
f60_algo_opponent_thin__side_sell__den_all_orders__win_0930_0935
```

### f61_algo_book_align

含义：订单方向与盘口失衡同向（买单遇到买盘厚）。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1337](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1337)。

深市当前登记元信息：`{"id":"x04_signed_book_imbalance","factor_id":"f61_algo_book_align","layer":"L3","formula":"x04_signed_book_imbalance","signed":true}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f61_algo_book_align__side_buy__den_all_orders__win_0930_0935
f61_algo_book_align__side_sell__den_all_orders__win_0930_0935
```

### f62_algo_book_oppose

含义：订单方向与盘口失衡相反（买单遇到卖盘厚）。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1338](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1338)。

深市当前登记元信息：`{"id":"x05_absolute_book_imbalance","factor_id":"f62_algo_book_oppose","layer":"L3","formula":"x05_absolute_book_imbalance","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f62_algo_book_oppose__side_buy__den_all_orders__win_0930_0935
f62_algo_book_oppose__side_sell__den_all_orders__win_0930_0935
```

### f63_algo_passive_neartouch

含义：统一 L/U/M 的有效价格与近触价判断。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:1847](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L1847)。

深市当前登记元信息：`{"id":"x06_passive_neartouch","factor_id":"f63_algo_passive_neartouch","layer":"L3","formula":"x06_passive_neartouch","signed":false}`。

沪市正式构造原文：version=px：纯T M=1因而passive=0；A以pA、本方BBO和公开软M形成近触passive；再乘U_A/B。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：纯T M=1因而passive=0；A以pA、本方BBO和公开软M形成近触passive；再乘U_A/B。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f63_algo_passive_neartouch__side_buy__den_all_orders__win_0930_0935
f63_algo_passive_neartouch__side_sell__den_all_orders__win_0930_0935
```

### f64_algo_stale_quote_250ms

含义：同侧最优报价已经多久没变（250ms 尺度）。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1347](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1347)。

深市当前登记元信息：`{"id":"x07_stale_quote_250ms","factor_id":"f64_algo_stale_quote_250ms","layer":"L3","formula":"x07_stale_quote_250ms","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f64_algo_stale_quote_250ms__side_buy__den_all_orders__win_0930_0935
f64_algo_stale_quote_250ms__side_sell__den_all_orders__win_0930_0935
```

### f65_algo_stale_quote_1000ms

含义：同上，1 秒尺度。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1348](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1348)。

深市当前登记元信息：`{"id":"x08_stale_quote_1000ms","factor_id":"f65_algo_stale_quote_1000ms","layer":"L3","formula":"x08_stale_quote_1000ms","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f65_algo_stale_quote_1000ms__side_buy__den_all_orders__win_0930_0935
f65_algo_stale_quote_1000ms__side_sell__den_all_orders__win_0930_0935
```

### f66_algo_ofi8_align

含义：$\max(q_i z^{ofi}_{8,i},\ 0)$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1358](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1358)。

深市当前登记元信息：`{"id":"x09_ofi8_align","factor_id":"f66_algo_ofi8_align","layer":"L3","formula":"x09_ofi8_align","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f66_algo_ofi8_align__side_buy__den_all_orders__win_0930_0935
f66_algo_ofi8_align__side_sell__den_all_orders__win_0930_0935
```

### f67_algo_ofi8_oppose

含义：$\max(-q_i z^{ofi}_{8,i},\ 0)$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1359](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1359)。

深市当前登记元信息：`{"id":"x10_ofi8_oppose","factor_id":"f67_algo_ofi8_oppose","layer":"L3","formula":"x10_ofi8_oppose","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f67_algo_ofi8_oppose__side_buy__den_all_orders__win_0930_0935
f67_algo_ofi8_oppose__side_sell__den_all_orders__win_0930_0935
```

### f68_algo_ofi32_align

含义：$\max(q_i z^{ofi}_{32,i},\ 0)$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1360](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1360)。

深市当前登记元信息：`{"id":"x11_ofi32_align","factor_id":"f68_algo_ofi32_align","layer":"L3","formula":"x11_ofi32_align","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f68_algo_ofi32_align__side_buy__den_all_orders__win_0930_0935
f68_algo_ofi32_align__side_sell__den_all_orders__win_0930_0935
```

### f69_algo_ofi32_oppose

含义：$\max(-q_i z^{ofi}_{32,i},\ 0)$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1361](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1361)。

深市当前登记元信息：`{"id":"x12_ofi32_oppose","factor_id":"f69_algo_ofi32_oppose","layer":"L3","formula":"x12_ofi32_oppose","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f69_algo_ofi32_oppose__side_buy__den_all_orders__win_0930_0935
f69_algo_ofi32_oppose__side_sell__den_all_orders__win_0930_0935
```

### f70_algo_tradeflow8_align

含义：$\max(q_i z^{trade}_{8,i},\ 0)$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1362](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1362)。

深市当前登记元信息：`{"id":"x13_tradeflow8_align","factor_id":"f70_algo_tradeflow8_align","layer":"L3","formula":"x13_tradeflow8_align","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f70_algo_tradeflow8_align__side_buy__den_all_orders__win_0930_0935
f70_algo_tradeflow8_align__side_sell__den_all_orders__win_0930_0935
```

### f71_algo_tradeflow8_oppose

含义：$\max(-q_i z^{trade}_{8,i},\ 0)$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1363](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1363)。

深市当前登记元信息：`{"id":"x14_tradeflow8_oppose","factor_id":"f71_algo_tradeflow8_oppose","layer":"L3","formula":"x14_tradeflow8_oppose","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f71_algo_tradeflow8_oppose__side_buy__den_all_orders__win_0930_0935
f71_algo_tradeflow8_oppose__side_sell__den_all_orders__win_0930_0935
```

### f72_algo_aggressive

含义：$M_i$（直接复用可成交性）。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1373](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1373)。

深市当前登记元信息：`{"id":"x15_aggressive","factor_id":"f72_algo_aggressive","layer":"L3","formula":"x15_aggressive","signed":false}`。

沪市正式构造原文：version=px：M_v：初始主动执行订单为1；无初始主动执行的A按pA对t0对手BBO的原软可成交性。s=U_A/B·M_v。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：M_v：初始主动执行订单为1；无初始主动执行的A按pA对t0对手BBO的原软可成交性。s=U_A/B·M_v。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f72_algo_aggressive__side_buy__den_all_orders__win_0930_0935
f72_algo_aggressive__side_sell__den_all_orders__win_0930_0935
```

### f73_algo_depth_consuming

含义：复用 f24_depth_c 订单级分数。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1374](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1374)。

深市当前登记元信息：`{"id":"x16_depth_consuming","factor_id":"f73_algo_depth_consuming","layer":"L3","formula":"x16_depth_consuming","signed":false}`。

沪市正式构造原文：version=px：B_i=Σ本单公开成交q·K(t0,tT)；x16=M_v·[1-exp(-B_i/(Dopp·c_depth))]，再乘U_A/B。严格按原冻结核与截止。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：B_i=Σ本单公开成交q·K(t0,tT)；x16=M_v·[1-exp(-B_i/(Dopp·c_depth))]，再乘U_A/B。严格按原冻结核与截止。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f73_algo_depth_consuming__side_buy__den_all_orders__win_0930_0935
f73_algo_depth_consuming__side_sell__den_all_orders__win_0930_0935
```

### f74_algo_multilevel_sweep

含义：复用 f25_sweep_c 订单级分数。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1375](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1375)。

深市当前登记元信息：`{"id":"x17_multilevel_sweep","factor_id":"f74_algo_multilevel_sweep","layer":"L3","formula":"x17_multilevel_sweep","signed":false}`。

沪市正式构造原文：version=px：x17=M_v·min(1,ΣqK/Qv)·sat(实际T价格去重档数-1;c_level)；乘U_A/B。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：x17=M_v·min(1,ΣqK/Qv)·sat(实际T价格去重档数-1;c_level)；乘U_A/B。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f74_algo_multilevel_sweep__side_buy__den_all_orders__win_0930_0935
f74_algo_multilevel_sweep__side_sell__den_all_orders__win_0930_0935
```

### f75_algo_instant_fill

含义：复用 f23_instfill_c 订单级分数。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1376](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1376)。

深市当前登记元信息：`{"id":"x18_instant_fill","factor_id":"f75_algo_instant_fill","layer":"L3","formula":"x18_instant_fill","signed":false}`。

沪市正式构造原文：version=px：x18=Σq·K(t0,tT)/Qv，按原clip与horizon；再乘U_A/B。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：x18=Σq·K(t0,tT)/Qv，按原clip与horizon；再乘U_A/B。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f75_algo_instant_fill__side_buy__den_all_orders__win_0930_0935
f75_algo_instant_fill__side_sell__den_all_orders__win_0930_0935
```

### f76_algo_trend8_align

含义：$\max(q_i z^{trend}_{8,i},\ 0)$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1384](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1384)。

深市当前登记元信息：`{"id":"x19_trend8_align","factor_id":"f76_algo_trend8_align","layer":"L3","formula":"x19_trend8_align","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f76_algo_trend8_align__side_buy__den_all_orders__win_0930_0935
f76_algo_trend8_align__side_sell__den_all_orders__win_0930_0935
```

### f77_algo_trend8_oppose

含义：$\max(-q_i z^{trend}_{8,i},\ 0)$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1385](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1385)。

深市当前登记元信息：`{"id":"x20_trend8_oppose","factor_id":"f77_algo_trend8_oppose","layer":"L3","formula":"x20_trend8_oppose","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f77_algo_trend8_oppose__side_buy__den_all_orders__win_0930_0935
f77_algo_trend8_oppose__side_sell__den_all_orders__win_0930_0935
```

### f78_algo_trend32_align

含义：$\max(q_i z^{trend}_{32,i},\ 0)$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1386](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1386)。

深市当前登记元信息：`{"id":"x21_trend32_align","factor_id":"f78_algo_trend32_align","layer":"L3","formula":"x21_trend32_align","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f78_algo_trend32_align__side_buy__den_all_orders__win_0930_0935
f78_algo_trend32_align__side_sell__den_all_orders__win_0930_0935
```

### f79_algo_trend32_oppose

含义：$\max(-q_i z^{trend}_{32,i},\ 0)$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1387](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1387)。

深市当前登记元信息：`{"id":"x22_trend32_oppose","factor_id":"f79_algo_trend32_oppose","layer":"L3","formula":"x22_trend32_oppose","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f79_algo_trend32_oppose__side_buy__den_all_orders__win_0930_0935
f79_algo_trend32_oppose__side_sell__den_all_orders__win_0930_0935
```

### f80_algo_short_volatility

含义：局部高波动状态。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1395](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1395)。

深市当前登记元信息：`{"id":"x23_short_volatility","factor_id":"f80_algo_short_volatility","layer":"L3","formula":"x23_short_volatility","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f80_algo_short_volatility__side_buy__den_all_orders__win_0930_0935
f80_algo_short_volatility__side_sell__den_all_orders__win_0930_0935
```

### f81_algo_recent_jump

含义：刚刚发生过跳跃。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1396](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1396)。

深市当前登记元信息：`{"id":"x24_recent_jump","factor_id":"f81_algo_recent_jump","layer":"L3","formula":"x24_recent_jump","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f81_algo_recent_jump__side_buy__den_all_orders__win_0930_0935
f81_algo_recent_jump__side_sell__den_all_orders__win_0930_0935
```

### f82_algo_same_book_frontloaded

含义：同侧 Top-N 深度的前置集中度。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1404](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1404)。

深市当前登记元信息：`{"id":"x25_common_book_frontloaded","factor_id":"f82_algo_same_book_frontloaded","layer":"L3","formula":"x25_common_book_frontloaded","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f82_algo_same_book_frontloaded__side_buy__den_all_orders__win_0930_0935
f82_algo_same_book_frontloaded__side_sell__den_all_orders__win_0930_0935
```

### f83_algo_opponent_book_frontloaded

含义：对手侧 Top-N 深度的前置集中度。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1405](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1405)。

深市当前登记元信息：`{"id":"x26_relative_book_frontloaded","factor_id":"f83_algo_opponent_book_frontloaded","layer":"L3","formula":"x26_relative_book_frontloaded","signed":true}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f83_algo_opponent_book_frontloaded__side_buy__den_all_orders__win_0930_0935
f83_algo_opponent_book_frontloaded__side_sell__den_all_orders__win_0930_0935
```

### f84_algo_same_best_thickness

含义：$\dfrac{BestQty^{same}_i}{BestQty^{same}_i+BestQty^{opp}_i+\epsilon}$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1421](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1421)。

深市当前登记元信息：`{"id":"x27_relative_best_depth","factor_id":"f84_algo_same_best_thickness","layer":"L3","formula":"x27_relative_best_depth","signed":true}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f84_algo_same_best_thickness__side_buy__den_all_orders__win_0930_0935
f84_algo_same_best_thickness__side_sell__den_all_orders__win_0930_0935
```

### f85_algo_opponent_best_thickness

含义：$\dfrac{BestQty^{opp}_i}{BestQty^{same}_i+BestQty^{opp}_i+\epsilon}$。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1422](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1422)。

深市当前登记元信息：`{"id":"x28_absolute_best_depth","factor_id":"f85_algo_opponent_best_thickness","layer":"L3","formula":"x28_absolute_best_depth","signed":false}`。

沪市正式构造原文：version=px：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：自身上下文沿当前设计/版本的公开盘口、价差、OFI、真实成交方向或微价格公式；逐单乘方案U_A或U_B，再按原side/Nv求和。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f85_algo_opponent_best_thickness__side_buy__den_all_orders__win_0930_0935
f85_algo_opponent_best_thickness__side_sell__den_all_orders__win_0930_0935
```

### f91_algo_trade_price_concentration

含义：保持现行构造。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2279](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2279)。

深市当前登记元信息：`{"id":"z06_trade_price_concentration","factor_id":"f91_algo_trade_price_concentration","layer":"L4","signed":false}`。

沪市正式构造原文：version=px：成交事件按event_pos去重，真实trade_price_tick和公开方向形成原设计的熵/价向一致性；乘同方向ΣU_A/B/Nv。f91继续停用，仅提出可计算建议。 设计原文PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7.2 z06写的是逐笔真实成交价在价格tick上的集中度。10-08诊断发现旧代码读成交行上的买单委托价，市价买单价0又被过滤，因而旧实现连深市也不是该设计对象；当时停用的是该旧实现的沪市移植，不是证明真实成交价在沪市不可见。沪市公开T足以按原设计去重计价频率、算熵集中度，再乘对应算法注意力；状态自身为1类，随U_A为3、随U_B为4。当前execution-v1分支已显式读trade_price_tick，但源码路径存在不等于停用登记已解除、完整运行已通过。建议未来另行验收实际成交价路径和union权重，保持2026-10-08停用决定。本轮不再要求用户确认是否以错误旧读价对象为原问题。f92同理采用设计中的实际成交价相邻变化与成交方向，不研究买单委托价变化。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：成交事件按event_pos去重，真实trade_price_tick和公开方向形成原设计的熵/价向一致性；乘同方向ΣU_A/B/Nv。f91继续停用，仅提出可计算建议。 设计原文PLAN/2026-08-06-高频量价与微观结构新因子批量构建实施计划.md §7.2 z06写的是逐笔真实成交价在价格tick上的集中度。10-08诊断发现旧代码读成交行上的买单委托价，市价买单价0又被过滤，因而旧实现连深市也不是该设计对象；当时停用的是该旧实现的沪市移植，不是证明真实成交价在沪市不可见。沪市公开T足以按原设计去重计价频率、算熵集中度，再乘对应算法注意力；状态自身为1类，随U_A为3、随U_B为4。当前execution-v1分支已显式读trade_price_tick，但源码路径存在不等于停用登记已解除、完整运行已通过。建议未来另行验收实际成交价路径和union权重，保持2026-10-08停用决定。本轮不再要求用户确认是否以错误旧读价对象为原问题。f92同理采用设计中的实际成交价相邻变化与成交方向，不研究买单委托价变化。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f91_algo_trade_price_concentration__side_buy__den_all_orders__win_0930_0935
f91_algo_trade_price_concentration__side_sell__den_all_orders__win_0930_0935
```

### f92_algo_trade_direction_price_change_alignment

含义：严格相邻成交对。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2604](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2604)。

深市当前登记元信息：`{"id":"z07_trade_direction_price_change_alignment","factor_id":"f92_algo_trade_direction_price_change_alignment","layer":"L4","signed":true}`。

沪市正式构造原文：version=px：成交事件按event_pos去重，真实trade_price_tick和公开方向形成原设计的熵/价向一致性；乘同方向ΣU_A/B/Nv。f91继续停用，仅提出可计算建议。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：成交事件按event_pos去重，真实trade_price_tick和公开方向形成原设计的熵/价向一致性；乘同方向ΣU_A/B/Nv。f91继续停用，仅提出可计算建议。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f92_algo_trade_direction_price_change_alignment__side_buy__den_all_orders__win_0930_0935
f92_algo_trade_direction_price_change_alignment__side_sell__den_all_orders__win_0930_0935
```

### f96_algo_time_weighted_spread_wide

含义：时间加权价差。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2608](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2608)。

深市当前登记元信息：`{"id":"z11_time_weighted_spread_wide","factor_id":"f96_algo_time_weighted_spread_wide","layer":"L4","signed":false}`。

沪市正式构造原文：version=px：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f96_algo_time_weighted_spread_wide__side_buy__den_all_orders__win_0930_0935
f96_algo_time_weighted_spread_wide__side_sell__den_all_orders__win_0930_0935
```

### f98_maker_wide_spread

含义：价差宽的时候还在近触价挂被动单 → 收割价差的做市行为。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1613](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1613)。

深市当前登记元信息：`{"id":"p01_maker_wide_spread","factor_id":"f98_maker_wide_spread","layer":"L5","family":"maker"}`。

沪市正式构造原文：version=px：s=U_A/B·passive_v·x01，按原side/Nv；passive_v对纯T为0，A按近BBO和软M。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：s=U_A/B·passive_v·x01，按原side/Nv；passive_v对纯T为0，A按近BBO和软M。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f98_maker_wide_spread__side_buy__den_all_orders__win_0930_0935
f98_maker_wide_spread__side_sell__den_all_orders__win_0930_0935
```

### f99_maker_refresh

含义：同价刷新 / 冰山补量 + 被动近触价 → 持续维持显示量。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1614](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1614)。

深市当前登记元信息：`{"id":"p02_maker_refresh","factor_id":"f99_maker_refresh","layer":"L5","family":"maker"}`。

沪市正式构造原文：version=shared：max(f13_refresh_c,f40_iceberg_c)×x06_passive_neartouch，沿原side/Nv归约。刷新分量含纯成交pX，x06采用入场前被动性；不乘union。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f99_maker_refresh__side_buy__den_all_orders__win_0930_0935
f99_maker_refresh__side_sell__den_all_orders__win_0930_0935
```

### f100_maker_depletion_refill

含义：要求可观察的深度耗尽与恢复。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2662](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2662)。

深市当前登记元信息：`{"id":"p03_maker_depletion_refill","factor_id":"f100_maker_depletion_refill","layer":"L5","family":"maker"}`。

沪市正式构造原文：version=shared：max(f13_refresh_c,f40_iceberg_c)×x06_passive_neartouch×原共享恢复强度，沿原联合可观测域及side/Nv归约。刷新分量含纯成交pX，x06采用入场前被动性；不乘union。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f100_maker_depletion_refill__side_buy__den_all_orders__win_0930_0935
f100_maker_depletion_refill__side_sell__den_all_orders__win_0930_0935
```

### f101_maker_against_book

含义：逆着静态盘口压力提供流动性。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1616](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1616)。

深市当前登记元信息：`{"id":"p04_maker_against_book","factor_id":"f101_maker_against_book","layer":"L5","family":"maker"}`。

沪市正式构造原文：version=px：U_A/B·passive_v·max(-有向盘口失衡,0)，保持原side/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·passive_v·max(-有向盘口失衡,0)，保持原side/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f101_maker_against_book__side_buy__den_all_orders__win_0930_0935
f101_maker_against_book__side_sell__den_all_orders__win_0930_0935
```

### f103_maker_balanced_sides

含义：做市证据在买卖两侧的平衡程度。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1618](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1618)。

深市当前登记元信息：`{"id":"p06_maker_balanced_sides","factor_id":"f103_maker_balanced_sides","layer":"L5","family":"maker"}`。

沪市正式构造原文：version=px：min(Σbuy U_A/B·passive_v·x01,Σsell U_A/B·passive_v·x01)/Nv；买卖列同值，无旧2倍。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：min(Σbuy U_A/B·passive_v·x01,Σsell U_A/B·passive_v·x01)/Nv；买卖列同值，无旧2倍。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f103_maker_balanced_sides__side_buy__den_all_orders__win_0930_0935
f103_maker_balanced_sides__side_sell__den_all_orders__win_0930_0935
```

### f104_stale_quote_refresh

含义：在报价陈旧的环境里刷新 / 跟随报价。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1619](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1619)。

深市当前登记元信息：`{"id":"p07_stale_quote_refresh","factor_id":"f104_stale_quote_refresh","layer":"L5","family":"maker"}`。

沪市正式构造原文：version=shared：max(f13_refresh_c,f33_bbofollow_c,f42_bq_own_c,f42_bq_opp_c)×x07_stale_quote_250ms；源成员采用sse-public-v4，沿原side/Nv归约，不乘union。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f104_stale_quote_refresh__side_buy__den_all_orders__win_0930_0935
f104_stale_quote_refresh__side_sell__den_all_orders__win_0930_0935
```

### f105_queue_competition

含义：队伍拥挤时还在优化排队位置。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1620](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1620)。

深市当前登记元信息：`{"id":"p08_queue_competition","factor_id":"f105_queue_competition","layer":"L5","family":"maker"}`。

沪市正式构造原文：version=shared：W_queue=max(f16同价队列改善,f34)，x02=ahead/(ahead+Qv+eps)；s=W_queue·x02。A/B都采用同一单值队列构造。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f105_queue_competition__side_buy__den_all_orders__win_0930_0935
f105_queue_competition__side_sell__den_all_orders__win_0930_0935
```

### f106_taker_aggressive

含义：算法化主动成交。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1628](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1628)。

深市当前登记元信息：`{"id":"p09_taker_aggressive","factor_id":"f106_taker_aggressive","layer":"L5","family":"taker"}`。

沪市正式构造原文：version=px：U_A/B·M_v，纯T M_v=1，A按公开实际执行/软显示可成交性。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·M_v，纯T M_v=1，A按公开实际执行/软显示可成交性。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f106_taker_aggressive__side_buy__den_all_orders__win_0930_0935
f106_taker_aggressive__side_sell__den_all_orders__win_0930_0935
```

### f107_taker_depth_consuming

含义：算法化深度消耗。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1629](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1629)。

深市当前登记元信息：`{"id":"p10_taker_depth_consuming","factor_id":"f107_taker_depth_consuming","layer":"L5","family":"taker"}`。

沪市正式构造原文：version=px：U_A/B·M_v·[1-exp(-(ΣqK)/(Dopp·c_depth))]；直接代数消Q。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·M_v·[1-exp(-(ΣqK)/(Dopp·c_depth))]；直接代数消Q。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f107_taker_depth_consuming__side_buy__den_all_orders__win_0930_0935
f107_taker_depth_consuming__side_sell__den_all_orders__win_0930_0935
```

### f108_taker_multilevel_sweep

含义：算法化扫多档。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1630](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1630)。

深市当前登记元信息：`{"id":"p11_taker_multilevel_sweep","factor_id":"f108_taker_multilevel_sweep","layer":"L5","family":"taker"}`。

沪市正式构造原文：version=px：U_A/B·M_v·min(1,ΣqK/Qv)·sat(真实成交档数-1)，保持原冻结尺度。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·M_v·min(1,ΣqK/Qv)·sat(真实成交档数-1)，保持原冻结尺度。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f108_taker_multilevel_sweep__side_buy__den_all_orders__win_0930_0935
f108_taker_multilevel_sweep__side_sell__den_all_orders__win_0930_0935
```

### f109_taker_child_execution

含义：母单拆分式的主动执行。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1631](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1631)。

深市当前登记元信息：`{"id":"p12_taker_child_execution","factor_id":"f109_taker_child_execution","layer":"L5","family":"taker"}`。

沪市正式构造原文：version=shared：child_A=max(f27,f36交易方式升级)；child_B再加入f32实际执行路径代理。s=child_A/B·M_v，保持原side/Nv；这里依赖child，不直接依赖U。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文采用sse-public-v4。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f109_taker_child_execution__side_buy__den_all_orders__win_0930_0935
f109_taker_child_execution__side_sell__den_all_orders__win_0930_0935
```

### f110_taker_buy_pressure

含义：买向主动压力（且顺 OFI）。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1632](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1632)。

深市当前登记元信息：`{"id":"p13_taker_buy_pressure","factor_id":"f110_taker_buy_pressure","layer":"L5","family":"taker"}`。

沪市正式构造原文：version=px：U_A/B·M_v·x09·I(side=buy)；sell发布投影恒0另外归1。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·M_v·x09·I(side=buy)；sell发布投影恒0另外归1。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy；den=den_all_orders；win=win_0930_0935。

```text
f110_taker_buy_pressure__side_buy__den_all_orders__win_0930_0935
```

### f111_taker_sell_pressure

含义：卖向主动压力。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1633](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1633)。

深市当前登记元信息：`{"id":"p14_taker_sell_pressure","factor_id":"f111_taker_sell_pressure","layer":"L5","family":"taker"}`。

沪市正式构造原文：version=px：U_A/B·M_v·x09·I(side=sell)；buy发布投影恒0另外归1。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·M_v·x09·I(side=sell)；buy发布投影恒0另外归1。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_sell；den=den_all_orders；win=win_0930_0935。

```text
f111_taker_sell_pressure__side_sell__den_all_orders__win_0930_0935
```

### f112_trend_execution_buy

含义：买向顺势（32 事件趋势）执行。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1634](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1634)。

深市当前登记元信息：`{"id":"p15_trend_execution_buy","factor_id":"f112_trend_execution_buy","layer":"L5","family":"taker"}`。

沪市正式构造原文：version=shared：child_A/B·x21·I(side=buy)，child按f109方案；sell发布方向恒0另归1。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文采用sse-public-v4。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy；den=den_all_orders；win=win_0930_0935。

```text
f112_trend_execution_buy__side_buy__den_all_orders__win_0930_0935
```

### f113_trend_execution_sell

含义：卖向顺势执行。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1635](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1635)。

深市当前登记元信息：`{"id":"p16_trend_execution_sell","factor_id":"f113_trend_execution_sell","layer":"L5","family":"taker"}`。

沪市正式构造原文：version=shared：child_A/B·x21·I(side=sell)，child按f109方案；buy投影恒0另归1。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文采用sse-public-v4。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_sell；den=den_all_orders；win=win_0930_0935。

```text
f113_trend_execution_sell__side_sell__den_all_orders__win_0930_0935
```

### f114_counterflow_buy_liquidity

含义：买单逆着 OFI 承接（卖压来了我接着）。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1643](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1643)。

深市当前登记元信息：`{"id":"p17_counterflow_buy_liquidity","factor_id":"f114_counterflow_buy_liquidity","layer":"L5","family":"absorption"}`。

沪市正式构造原文：version=px：U_A/B·passive_v·x10·I(side=buy)，sell恒0另归1。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·passive_v·x10·I(side=buy)，sell恒0另归1。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy；den=den_all_orders；win=win_0930_0935。

```text
f114_counterflow_buy_liquidity__side_buy__den_all_orders__win_0930_0935
```

### f115_counterflow_sell_liquidity

含义：卖单逆着 OFI 供给。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1644](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1644)。

深市当前登记元信息：`{"id":"p18_counterflow_sell_liquidity","factor_id":"f115_counterflow_sell_liquidity","layer":"L5","family":"absorption"}`。

沪市正式构造原文：version=px：U_A/B·passive_v·x10·I(side=sell)，buy恒0另归1。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·passive_v·x10·I(side=sell)，buy恒0另归1。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_sell；den=den_all_orders；win=win_0930_0935。

```text
f115_counterflow_sell_liquidity__side_sell__den_all_orders__win_0930_0935
```

### f118_withdraw_spread_widening

含义：交易成本上升后撤退。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1654](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1654)。

深市当前登记元信息：`{"id":"p21_withdraw_spread_widening","factor_id":"f118_withdraw_spread_widening","layer":"L5","family":"withdrawal"}`。

沪市正式构造原文：version=px：max(L_A/B,R_A/B)·retreat_obs·实际撤退动作前<=1s的价差扩大强度；retreat_obs由真实C缩量或A退价给单值，获胜动作时刻随本构造重选。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文采用sse-public-v4。；version=act：max(L_A/B,R_A/B)·retreat_obs·实际撤退动作前<=1s的价差扩大强度；retreat_obs由真实C缩量或A退价给单值，获胜动作时刻随本构造重选。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文采用sse-public-v4。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f118_withdraw_spread_widening__side_buy__den_all_orders__win_0930_0935
f118_withdraw_spread_widening__side_sell__den_all_orders__win_0930_0935
```

### f119_withdraw_volatility_jump

含义：波动风险上升后撤退。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1655](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1655)。

深市当前登记元信息：`{"id":"p22_withdraw_volatility_jump","factor_id":"f119_withdraw_volatility_jump","layer":"L5","family":"withdrawal"}`。

沪市正式构造原文：version=px：max(L_A/B,R_A/B)·retreat_obs·实际撤退动作前<=1s的波动升高强度；retreat_obs由真实C缩量或A退价给单值，获胜动作时刻随本构造重选。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文采用sse-public-v4。；version=act：max(L_A/B,R_A/B)·retreat_obs·实际撤退动作前<=1s的波动升高强度；retreat_obs由真实C缩量或A退价给单值，获胜动作时刻随本构造重选。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文采用sse-public-v4。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f119_withdraw_volatility_jump__side_buy__den_all_orders__win_0930_0935
f119_withdraw_volatility_jump__side_sell__den_all_orders__win_0930_0935
```

### f120_withdraw_imbalance_flip

含义：盘口方向改变后撤退。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1656](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1656)。

深市当前登记元信息：`{"id":"p23_withdraw_imbalance_flip","factor_id":"f120_withdraw_imbalance_flip","layer":"L5","family":"withdrawal"}`。

沪市正式构造原文：version=px：max(L_A/B,R_A/B)·retreat_obs·实际撤退动作前<=1s的失衡翻转强度；retreat_obs由真实C缩量或A退价给单值，获胜动作时刻随本构造重选。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文采用sse-public-v4。；version=act：max(L_A/B,R_A/B)·retreat_obs·实际撤退动作前<=1s的失衡翻转强度；retreat_obs由真实C缩量或A退价给单值，获胜动作时刻随本构造重选。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文采用sse-public-v4。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f120_withdraw_imbalance_flip__side_buy__den_all_orders__win_0930_0935
f120_withdraw_imbalance_flip__side_sell__den_all_orders__win_0930_0935
```

### f121_cancel_impact_signed_250ms

含义：算法撤单的有向价格关联。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1657](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1657)。

深市当前登记元信息：`{"id":"p24_cancel_impact_signed_250ms","factor_id":"f121_cancel_impact_signed_250ms","layer":"L5","family":"withdrawal"}`。

沪市正式构造原文：version=px：U_A/B·cancel_v·side·tanh(Δmu_250ms/spread)，cancel_v=max(f03,f04_1s,f05,f06,f07)。首个主动C作锚，严格09:35截止与原horizon。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·cancel_v·side·tanh(Δmu_250ms/spread)，cancel_v=max(f03,f04_1s,f05,f06,f07)。首个主动C作锚，严格09:35截止与原horizon。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f121_cancel_impact_signed_250ms__side_buy__den_all_orders__win_0930_0935
f121_cancel_impact_signed_250ms__side_sell__den_all_orders__win_0930_0935
```

### f122_cancel_impact_abs_250ms

含义：撤单对应的冲击强度。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1658](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1658)。

深市当前登记元信息：`{"id":"p25_cancel_impact_abs_250ms","factor_id":"f122_cancel_impact_abs_250ms","layer":"L5","family":"withdrawal"}`。

沪市正式构造原文：version=px：U_A/B·cancel_v·abs(tanh(Δmu_250ms/spread))，cancel_v=max(f03,f04_1s,f05,f06,f07)。首个主动C作锚，严格09:35截止与原horizon。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·cancel_v·abs(tanh(Δmu_250ms/spread))，cancel_v=max(f03,f04_1s,f05,f06,f07)。首个主动C作锚，严格09:35截止与原horizon。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f122_cancel_impact_abs_250ms__side_buy__den_all_orders__win_0930_0935
f122_cancel_impact_abs_250ms__side_sell__den_all_orders__win_0930_0935
```

### f123_algo_refill_100ms

含义：极快算法补单（100ms 内）。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1672](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1672)。

深市当前登记元信息：`{"id":"p26_algo_refill_100ms","factor_id":"f123_algo_refill_100ms","layer":"L5","family":"resilience"}`。

沪市正式构造原文：version=px：U_A/B·passive_v·提交前100ms最强同侧流动性冲击；t0、因果TriggerIndex和原side/Nv不变。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·passive_v·提交前100ms最强同侧流动性冲击；t0、因果TriggerIndex和原side/Nv不变。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f123_algo_refill_100ms__side_buy__den_all_orders__win_0930_0935
f123_algo_refill_100ms__side_sell__den_all_orders__win_0930_0935
```

### f124_algo_refill_500ms

含义：中等时延补单。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1673](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1673)。

深市当前登记元信息：`{"id":"p27_algo_refill_500ms","factor_id":"f124_algo_refill_500ms","layer":"L5","family":"resilience"}`。

沪市正式构造原文：version=px：U_A/B·passive_v·提交前500ms最强同侧流动性冲击；t0、因果TriggerIndex和原side/Nv不变。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·passive_v·提交前500ms最强同侧流动性冲击；t0、因果TriggerIndex和原side/Nv不变。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f124_algo_refill_500ms__side_buy__den_all_orders__win_0930_0935
f124_algo_refill_500ms__side_sell__den_all_orders__win_0930_0935
```

### f125_algo_refill_1000ms

含义：较完整的韧性恢复。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1674](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1674)。

深市当前登记元信息：`{"id":"p28_algo_refill_1000ms","factor_id":"f125_algo_refill_1000ms","layer":"L5","family":"resilience"}`。

沪市正式构造原文：version=px：U_A/B·passive_v·提交前1000ms最强同侧流动性冲击；t0、因果TriggerIndex和原side/Nv不变。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·passive_v·提交前1000ms最强同侧流动性冲击；t0、因果TriggerIndex和原side/Nv不变。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f125_algo_refill_1000ms__side_buy__den_all_orders__win_0930_0935
f125_algo_refill_1000ms__side_sell__den_all_orders__win_0930_0935
```

### f126_algo_shock_withdrawal

含义：冲击后抽离流动性。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1675](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1675)。

深市当前登记元信息：`{"id":"p29_algo_shock_withdrawal","factor_id":"f126_algo_shock_withdrawal","layer":"L5","family":"withdrawal"}`。

沪市正式构造原文：version=px：U_A/B·retreat_obs·获胜实际撤退动作前1000ms最强流动性冲击；C/A两种真实退让动作重选max及其时刻。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·retreat_obs·获胜实际撤退动作前1000ms最强流动性冲击；C/A两种真实退让动作重选max及其时刻。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f126_algo_shock_withdrawal__side_buy__den_all_orders__win_0930_0935
f126_algo_shock_withdrawal__side_sell__den_all_orders__win_0930_0935
```

### f127_algo_herding_follow

含义：羊群 / 跟随。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1676](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1676)。

深市当前登记元信息：`{"id":"p30_algo_herding_follow","factor_id":"f127_algo_herding_follow","layer":"L5","family":"herding"}`。

沪市正式构造原文：version=px：U_A/B·t0前250ms最强方向冲击·I(订单方向与冲击相同)，原side/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·t0前250ms最强方向冲击·I(订单方向与冲击相同)，原side/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f127_algo_herding_follow__side_buy__den_all_orders__win_0930_0935
f127_algo_herding_follow__side_sell__den_all_orders__win_0930_0935
```

### f128_algo_herding_contrarian

含义：逆向吸收。 来源：[reports/2026-08/2026-08-27-旧因子解释.md:1677](../../../../reports/2026-08/2026-08-27-旧因子解释.md#L1677)。

深市当前登记元信息：`{"id":"p31_algo_herding_contrarian","factor_id":"f128_algo_herding_contrarian","layer":"L5","family":"herding"}`。

沪市正式构造原文：version=px：U_A/B·t0前250ms最强方向冲击·I(订单方向与冲击相反)，原side/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：U_A/B·t0前250ms最强方向冲击·I(订单方向与冲击相反)，原side/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f128_algo_herding_contrarian__side_buy__den_all_orders__win_0930_0935
f128_algo_herding_contrarian__side_sell__den_all_orders__win_0930_0935
```

### f131_maker_minus_taker

含义：同尺度供给—需求归一化净值。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2800](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2800)。

深市当前登记元信息：`{"id":"p34_maker_minus_taker","factor_id":"f131_maker_minus_taker","layer":"L5","family":"contrast"}`。

沪市正式构造原文：version=px：(Σjoint U_A/B·passive_v-Σjoint U_A/B·M_v)/(两者之和)，joint按公开局部资格，分母用活动总量，保留原零活动/可用性约定。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：(Σjoint U_A/B·passive_v-Σjoint U_A/B·M_v)/(两者之和)，joint按公开局部资格，分母用活动总量，保留原零活动/可用性约定。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f131_maker_minus_taker__side_buy__den_all_orders__win_0930_0935
f131_maker_minus_taker__side_sell__den_all_orders__win_0930_0935
```

### f132_refill_minus_withdrawal

含义：深度恢复—撤退归一化净值。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2835](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2835)。

深市当前登记元信息：`{"id":"p35_refill_minus_withdrawal","factor_id":"f132_refill_minus_withdrawal","layer":"L5","family":"contrast"}`。

沪市正式构造原文：version=px：refill=显示refresh_v·passive_v·公开恢复量；withdraw=U_A/B·retreat_obs·公开冲击。共同joint域内算(refill-withdraw)/(refill+withdraw)，原joint_count/Nv>=0.8门不改。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：refill=显示refresh_v·passive_v·公开恢复量；withdraw=U_A/B·retreat_obs·公开冲击。共同joint域内算(refill-withdraw)/(refill+withdraw)，原joint_count/Nv>=0.8门不改。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f132_refill_minus_withdrawal__side_buy__den_all_orders__win_0930_0935
f132_refill_minus_withdrawal__side_sell__den_all_orders__win_0930_0935
```

### f133_directional_taker_net

含义：买卖主动压力的两方向构成。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2862](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2862)。

深市当前登记元信息：`{"id":"p36_directional_taker_net","factor_id":"f133_directional_taker_net","layer":"L5","family":"contrast"}`。

沪市正式构造原文：version=px：本方向ΣU_A/B·M_v·x09 / 双方向总主动压力；原零活动约定和各方向门不改。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：本方向ΣU_A/B·M_v·x09 / 双方向总主动压力；原零活动约定和各方向门不改。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f133_directional_taker_net__side_buy__den_all_orders__win_0930_0935
f133_directional_taker_net__side_sell__den_all_orders__win_0930_0935
```

### f87_algo_return_excess_kurtosis

含义：signed 超额峰度。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2598](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2598)。

深市当前登记元信息：`{"id":"z02_return_excess_kurtosis","factor_id":"f87_algo_return_excess_kurtosis","layer":"L4","signed":true}`。

沪市正式构造原文：version=px：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f87_algo_return_excess_kurtosis__side_buy__den_all_orders__win_0930_0935
f87_algo_return_excess_kurtosis__side_sell__den_all_orders__win_0930_0935
```

### f88_algo_realized_semivariance_balance

含义：收缩半方差平衡。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2599](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2599)。

深市当前登记元信息：`{"id":"z03_realized_semivariance_balance","factor_id":"f88_algo_realized_semivariance_balance","layer":"L4","signed":true}`。

沪市正式构造原文：version=px：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f88_algo_realized_semivariance_balance__side_buy__den_all_orders__win_0930_0935
f88_algo_realized_semivariance_balance__side_sell__den_all_orders__win_0930_0935
```

### f89_algo_contiguous_path_efficiency

含义：连续路径效率。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2600](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2600)。

深市当前登记元信息：`{"id":"z04_contiguous_path_efficiency","factor_id":"f89_algo_contiguous_path_efficiency","layer":"L4","signed":false}`。

沪市正式构造原文：version=px：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f89_algo_contiguous_path_efficiency__side_buy__den_all_orders__win_0930_0935
f89_algo_contiguous_path_efficiency__side_sell__den_all_orders__win_0930_0935
```

### f90_algo_max_drawdown_strength

含义：连续区段最大回撤。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2601](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2601)。

深市当前登记元信息：`{"id":"z05_max_drawdown_strength","factor_id":"f90_algo_max_drawdown_strength","layer":"L4","signed":false}`。

沪市正式构造原文：version=px：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f90_algo_max_drawdown_strength__side_buy__den_all_orders__win_0930_0935
f90_algo_max_drawdown_strength__side_sell__den_all_orders__win_0930_0935
```

### f93_algo_spread_normalized_realized_volatility

含义：固定网格实现波动。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2605](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2605)。

深市当前登记元信息：`{"id":"z08_spread_normalized_realized_volatility","factor_id":"f93_algo_spread_normalized_realized_volatility","layer":"L4","signed":false}`。

沪市正式构造原文：version=px：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f93_algo_spread_normalized_realized_volatility__side_buy__den_all_orders__win_0930_0935
f93_algo_spread_normalized_realized_volatility__side_sell__den_all_orders__win_0930_0935
```

### f94_algo_detected_jump_path_share

含义：连续强度加权。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2606](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2606)。

深市当前登记元信息：`{"id":"z09_detected_jump_path_share","factor_id":"f94_algo_detected_jump_path_share","layer":"L4","signed":false}`。

沪市正式构造原文：version=px：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f94_algo_detected_jump_path_share__side_buy__den_all_orders__win_0930_0935
f94_algo_detected_jump_path_share__side_sell__den_all_orders__win_0930_0935
```

### f95_algo_trade_count_impact_illiquidity

含义：成交即时冲击均值。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2607](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2607)。

深市当前登记元信息：`{"id":"z10_trade_count_impact_illiquidity","factor_id":"f95_algo_trade_count_impact_illiquidity","layer":"L4","signed":false}`。

沪市正式构造原文：version=px：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f95_algo_trade_count_impact_illiquidity__side_buy__den_all_orders__win_0930_0935
f95_algo_trade_count_impact_illiquidity__side_sell__den_all_orders__win_0930_0935
```

### f135_algo_max_runup_strength

含义：最大上行。 来源：[reports/2026-08/2026-08-28-旧因子修改idea.md:2602](../../../../reports/2026-08/2026-08-28-旧因子修改idea.md#L2602)。

深市当前登记元信息：`{"factor_id":"f135_algo_max_runup_strength","layer":"L4","id":"z05b_max_runup_strength","signed":false}`。

沪市正式构造原文：version=px：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。；version=act：按当前已明确的原生执行价与后态持有合同，沿原1s路径/时间加权状态、冻结尺度、覆盖发布门形成一个状态值；乘同方向ΣU_A/B/Nv。 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4。 priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
f135_algo_max_runup_strength__side_buy__den_all_orders__win_0930_0935
f135_algo_max_runup_strength__side_sell__den_all_orders__win_0930_0935
```
