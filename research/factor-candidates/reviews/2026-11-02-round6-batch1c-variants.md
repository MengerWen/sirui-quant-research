# 第6轮1c批变体登记（2026-11-02）

依据第6轮PLAN C、第3轮审核2.1及用户确认的P1a审核。本轮登记8族62个变体，market层33个，类别变量15个；其中3个类别也是market层，两个计数不可相加。21个变体依赖9项待定参数。全部变体待Claude审核，本轮未写预注册、未计算。完整定义和输入在族YAML，逐项凭证见[同名JSON](2026-11-02-round6-batch1c-variants.json)。

## 数量

| 族 | scope | 变体数 | 类别数 | 含待定参数数 |
|---|---|---|---|---|
| [FAM-FLOAT-SUPPLY-001](../families/FAM-FLOAT-SUPPLY-001.yaml) | stock | 9 | 0 | 0 |
| [FAM-TICK-DISCRETENESS-001](../families/FAM-TICK-DISCRETENESS-001.yaml) | stock | 3 | 0 | 1 |
| [FAM-REGIME-RULESET-001](../families/FAM-REGIME-RULESET-001.yaml) | stock | 9 | 9 | 0 |
| [FAM-REGIME-LISTINGAGE-001](../families/FAM-REGIME-LISTINGAGE-001.yaml) | stock | 4 | 1 | 1 |
| [FAM-REGIME-REOPEN-001](../families/FAM-REGIME-REOPEN-001.yaml) | stock | 4 | 2 | 0 |
| [FAM-FUT-EXPIRYCLOCK-001](../families/FAM-FUT-EXPIRYCLOCK-001.yaml) | market | 4 | 3 | 2 |
| [FAM-FUT-OIMIGRATION-001](../families/FAM-FUT-OIMIGRATION-001.yaml) | market | 16 | 0 | 8 |
| [FAM-FUT-CURVESTATE-001](../families/FAM-FUT-CURVESTATE-001.yaml) | market | 13 | 0 | 9 |


## 登记口径

- cs_rank不独立登记，vs_prior_window不与同主量自身历史标准化重复登记。
- FLOAT、TICK虽然旧computed_forms列change_vs_prev_day，逻辑没有逐日变化，未登记。
- 自由流通三个形式登记但保持to_check，须核get_shares历史定义与当时可知版本。
- TICK的1/有效参考价与100/有效参考价仅差常数，不另登记重复列；即时09:35价格版留第2批。
- EXPIRYCLOCK共同时钟/类别及CURVESTATE共同到期间隔不机械复制四份；实际属性若不同则停在该共同列交审核，不任选品种。
- OIMIGRATION、CURVESTATE只登记a日线形式；b分钟版留第2批，C输入不依赖合约分钟线。

每个数值definition均写入适用的20日/至少15日、60观测/至少40值/样本标准差，以及正规模量先log、有符号量不log；已取log的市值及价差不再取第二次log。滚动历史按各自因子日的事前信息构造。类别本身不适用数值历史标准化。

## 类别变量与模型前置条件

15个类别变体按原生类别输入，必须另设模型预处理路径，不走现有逐日截面标准化；33个market变体也不做截面标准化，其中3个类别与类别清单重叠。数值market变体按定义做自身历史处理，不能为补列而机械添加zscore。当前模型代码/PLAN未修改。

| 变体ID | 量 | scope |
|---|---|---|
| VAR-REGIME-RULESET-001-01 | 交易所 | stock |
| VAR-REGIME-RULESET-001-02 | 板块 | stock |
| VAR-REGIME-RULESET-001-03 | ST或风险警示状态 | stock |
| VAR-REGIME-RULESET-001-04 | 退市整理状态 | stock |
| VAR-REGIME-RULESET-001-05 | 当日生效规则版本 | stock |
| VAR-REGIME-RULESET-001-06 | 涨跌幅限制类别 | stock |
| VAR-REGIME-RULESET-001-07 | 最小申报数量类别 | stock |
| VAR-REGIME-RULESET-001-08 | 数量步长类别 | stock |
| VAR-REGIME-RULESET-001-09 | 价格笼子类别 | stock |
| VAR-REGIME-LISTINGAGE-001-04 | 上市阶段类别 | stock |
| VAR-REGIME-REOPEN-001-03 | 历史停牌类别 | stock |
| VAR-REGIME-REOPEN-001-04 | 复牌阶段类别 | stock |
| VAR-FUT-EXPIRYCLOCK-001-02 | 到期日类别 | market |
| VAR-FUT-EXPIRYCLOCK-001-03 | 交割周类别 | market |
| VAR-FUT-EXPIRYCLOCK-001-04 | 主力切换窗口类别 | market |


## 待定参数

原文没有明确的参数保留待审，不补值。已有20/15和60/40不列待定。

| 编号 | 族 | 待定内容 | 依据/候选 | 受影响变体 |
|---|---|---|---|---|
| P01 | FAM-FUT-EXPIRYCLOCK-001 | 主力切换窗口起止边界及提前多少交易日 | 报告b FAM-FUTTERM-EXPIRY-001 observation：事前固定的主力切换窗口；原文未给；不挪用其他族的5日换月阈值 | VAR-FUT-EXPIRYCLOCK-001-04 |
| P02 | FAM-FUT-EXPIRYCLOCK-001 | 交割周的周界及休市跨周处理 | 报告b FAM-FUTTERM-EXPIRY-001 observation：交割周；原文未给 | VAR-FUT-EXPIRYCLOCK-001-03 |
| P03 | FAM-REGIME-LISTINGAGE-001 | 分段使用交易所交易日龄还是实际有效交易日龄；T日如何计入 | 报告a区分上市交易日龄和截至T−1有效交易天数；b以有效交易日年龄分段；原文只有第1–5、第6–20日边界；不补新的阶段边界 | VAR-REGIME-LISTINGAGE-001-04 |
| P04 | FAM-FUT-OIMIGRATION-001 | 迁移主量逐日变化的算子 | 报告a computed_forms_note：前日变化固定使用本日同一对合约重算两个观察期；原文未给差分/比例/对数差；不对含零比例擅自取log | VAR-FUT-OIMIGRATION-001-03、VAR-FUT-OIMIGRATION-001-07、VAR-FUT-OIMIGRATION-001-11、VAR-FUT-OIMIGRATION-001-15 |
| P05 | FAM-FUT-OIMIGRATION-001 | 历史zscore序列中合约配对跨换月的口径 | 同对合约要求明确用于逐日比较；自身历史标准化只写同口径观测；原文未明确每日事前配对序列还是固定本日合约对重算历史 | VAR-FUT-OIMIGRATION-001-04、VAR-FUT-OIMIGRATION-001-08、VAR-FUT-OIMIGRATION-001-12、VAR-FUT-OIMIGRATION-001-16 |
| P06 | FAM-FUT-CURVESTATE-001 | 两合约到期天数间隔采用日历日还是交易日 | 报告a observation：另保留两合约最后交易日的天数间隔；未明确；不把剩余交易日时钟的规则自动搬过来 | VAR-FUT-CURVESTATE-001-13 |
| P07 | FAM-FUT-CURVESTATE-001 | 期限价差逐日变化的算子 | 报告a observation：前日变化必须对同一对实际合约比较T−1和T−2；原文未给差分/比例等算子 | VAR-FUT-CURVESTATE-001-02、VAR-FUT-CURVESTATE-001-05、VAR-FUT-CURVESTATE-001-08、VAR-FUT-CURVESTATE-001-11 |
| P08 | FAM-FUT-CURVESTATE-001 | 历史zscore序列跨换月合约配对口径 | 报告a computed_forms及同对合约逐日比较要求；未明确；窗口长度/最少有效值已有60/40，不再列待定 | VAR-FUT-CURVESTATE-001-03、VAR-FUT-CURVESTATE-001-06、VAR-FUT-CURVESTATE-001-09、VAR-FUT-CURVESTATE-001-12 |
| P09 | FAM-TICK-DISCRETENESS-001 | 相对tick做industry_relative前是否属于须取log的正规模量 | 报告a给相对tick和industry_relative；已定规则举金额、笔数、粒度、波动等正规模量；该正比例的适用归类未明写，登记形态但变换口径待审，不补造算子 | VAR-TICK-DISCRETENESS-001-03 |


## 逐变体输入与就绪状态

Doris L1价格、常规股本、ST、真实限价已有入口，per_inventory不等于全历史签收；历史证券/规则映射、停复牌事前状态仍按逐变体表的to_check验收。期指日线/合约属性等米筐全期取数PLAN第10节，本轮没有下载。

| 变体ID | 量/形式 | 所需数据及最晚时点 | 当前就绪状态 | 待定 |
|---|---|---|---|---|
| VAR-FLOAT-SUPPLY-001-01 | 流通A股市值对数；raw | T−1未复权收盘价；T−1已知且已生效的circulation_a，单位股；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：Doris L1价格、常规股本和参考数据已有；股本字段单位、可知/生效版本及全历史覆盖仍须签收，族数据保持to_check。 | 无 |
| VAR-FLOAT-SUPPLY-001-02 | A股总股本；raw | T−1已知且已生效的total_a，单位股；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：Doris L1价格、常规股本和参考数据已有；股本字段单位、可知/生效版本及全历史覆盖仍须签收，族数据保持to_check。 | 无 |
| VAR-FLOAT-SUPPLY-001-03 | 流通A股股数；raw | T−1已知且已生效的circulation_a，单位股；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：Doris L1价格、常规股本和参考数据已有；股本字段单位、可知/生效版本及全历史覆盖仍须签收，族数据保持to_check。 | 无 |
| VAR-FLOAT-SUPPLY-001-04 | 流通A股占总A股比例；other | T−1同一版本circulation_a和total_a，单位股；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：Doris L1价格、常规股本和参考数据已有；股本字段单位、可知/生效版本及全历史覆盖仍须签收，族数据保持to_check。 | 无 |
| VAR-FLOAT-SUPPLY-001-05 | 自由流通股本；raw | T−1当时可知free_circulation；get_shares历史PIT待核；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：RQ get_shares free_circulation历史定义和PIT尚未核清；不得用当前值回填历史。 | 无 |
| VAR-FLOAT-SUPPLY-001-06 | 自由流通市值对数；raw | T−1未复权收盘价；T−1当时可知free_circulation；get_shares历史PIT待核；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：RQ get_shares free_circulation历史定义和PIT尚未核清；不得用当前值回填历史。 | 无 |
| VAR-FLOAT-SUPPLY-001-07 | 自由流通占流通股本比例；other | T−1当时可知free_circulation和circulation_a；两字段版本须可比；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：RQ get_shares free_circulation历史定义和PIT尚未核清；不得用当前值回填历史。 | 无 |
| VAR-FLOAT-SUPPLY-001-08 | 流通市值行业相对；industry_relative | T−1未复权收盘价与已生效circulation_a；行业使用快照日期早于D−1的最近月末申万一级映射；同业值同一时点、剔除本股且至少5个其他有效成员。；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：Doris L1价格、常规股本和参考数据已有；股本字段单位、可知/生效版本及全历史覆盖仍须签收，族数据保持to_check。 行业月末映射沿第4轮已定规则。 | 无 |
| VAR-FLOAT-SUPPLY-001-09 | 流通市值自身历史zscore；ts_zscore_own_history | 本次主量：T−1未复权收盘价和当时已生效circulation_a；本次因子日前60个逐日按当时截止构造的历史主量，至少40有效值；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：Doris L1价格、常规股本和参考数据已有；股本字段单位、可知/生效版本及全历史覆盖仍须签收，族数据保持to_check。 | 无 |
| VAR-TICK-DISCRETENESS-001-01 | 参考前收相对一跳；raw | T−1未复权收盘价；除权送转日用T日开盘前已知的有效参考前收；沪深A股最小报价单位0.01元；官方条款与版本见本轮B4；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：Doris L1前收/有效参考价已有；verified：B4官方0.01元常数。industry_relative另等P09，不能称全历史已验收。 | 无 |
| VAR-TICK-DISCRETENESS-001-02 | 名义参考前收；raw | T−1未复权收盘价；除权送转日用T日开盘前已知的有效参考前收；沪深A股最小报价单位0.01元；官方条款与版本见本轮B4；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：Doris L1前收/有效参考价已有；verified：B4官方0.01元常数。industry_relative另等P09，不能称全历史已验收。 | 无 |
| VAR-TICK-DISCRETENESS-001-03 | 相对tick行业相对；industry_relative | T−1未复权收盘价；除权送转日用T日开盘前已知的有效参考前收；沪深A股最小报价单位0.01元；官方条款与版本见本轮B4；行业使用快照日期早于D−1的最近月末申万一级映射；同业值同一时点、剔除本股且至少5个其他有效成员。；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：Doris L1前收/有效参考价已有；verified：B4官方0.01元常数。industry_relative另等P09，不能称全历史已验收。 | P09 |
| VAR-REGIME-RULESET-001-01 | 交易所；raw | T日开盘前已知证券参考属性及已生效的exchange；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：证券交易所、板块和ST入口已有，历史逐期PIT仍需签收，族项to_check。 | 无 |
| VAR-REGIME-RULESET-001-02 | 板块；raw | T日开盘前已知证券参考属性及已生效的board；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：证券交易所、板块和ST入口已有，历史逐期PIT仍需签收，族项to_check。 | 无 |
| VAR-REGIME-RULESET-001-03 | ST或风险警示状态；raw | T日开盘前已知证券参考属性及已生效的ST/风险警示状态；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：证券交易所、板块和ST入口已有，历史逐期PIT仍需签收，族项to_check。 | 无 |
| VAR-REGIME-RULESET-001-04 | 退市整理状态；raw | T日开盘前已知证券参考属性及已生效的退市整理状态；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：退市整理/限幅/规则版本/申报单位/价格笼子需完整历史证券日期映射，不能靠当前属性补历史。 | 无 |
| VAR-REGIME-RULESET-001-05 | 当日生效规则版本；raw | T日开盘前已知证券参考属性及已生效的当日生效规则版本；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：退市整理/限幅/规则版本/申报单位/价格笼子需完整历史证券日期映射，不能靠当前属性补历史。 | 无 |
| VAR-REGIME-RULESET-001-06 | 涨跌幅限制类别；raw | T日开盘前已知证券参考属性及已生效的涨跌幅限制类别；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：退市整理/限幅/规则版本/申报单位/价格笼子需完整历史证券日期映射，不能靠当前属性补历史。 | 无 |
| VAR-REGIME-RULESET-001-07 | 最小申报数量类别；raw | T日开盘前已知证券参考属性及已生效的minimum_order_size类别；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：退市整理/限幅/规则版本/申报单位/价格笼子需完整历史证券日期映射，不能靠当前属性补历史。 | 无 |
| VAR-REGIME-RULESET-001-08 | 数量步长类别；raw | T日开盘前已知证券参考属性及已生效的quantity_step类别；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：退市整理/限幅/规则版本/申报单位/价格笼子需完整历史证券日期映射，不能靠当前属性补历史。 | 无 |
| VAR-REGIME-RULESET-001-09 | 价格笼子类别；raw | T日开盘前已知证券参考属性及已生效的price_cage_class；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：退市整理/限幅/规则版本/申报单位/价格笼子需完整历史证券日期映射，不能靠当前属性补历史。 | 无 |
| VAR-REGIME-LISTINGAGE-001-01 | 上市交易所交易日龄；raw | T日开盘前已知原始上市日及当时交易日历；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：instruments上市日、交易日历入口已核；原始上市日全证券覆盖仍需签收。 | 无 |
| VAR-REGIME-LISTINGAGE-001-02 | 截至前日有效交易历史长度；raw | T日开盘前已知原始上市日及当时交易日历；截至T−1全上市历史的实际有效交易状态；T日仅用09:35前已确认状态；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：上市日/日历入口已有，完整实际交易历史与退市覆盖尚未签收；阶段另等P03。 | 无 |
| VAR-REGIME-LISTINGAGE-001-03 | 上市日龄log1p；other | T日开盘前已知原始上市日及当时交易日历；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | per_inventory_1027：instruments上市日、交易日历入口已核；原始上市日全证券覆盖仍需签收。 | 无 |
| VAR-REGIME-LISTINGAGE-001-04 | 上市阶段类别；raw | T日开盘前已知原始上市日及当时交易日历；截至T−1全上市历史的实际有效交易状态；T日仅用09:35前已确认状态；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：上市日/日历入口已有，完整实际交易历史与退市覆盖尚未签收；阶段另等P03。 | P03 |
| VAR-REGIME-REOPEN-001-01 | 最近复牌前停牌长度；raw | 截至T−1完整日的逐日停牌状态；不能以缺成交推断；T日09:35前可核的生效复牌通知或既有股票池已核可交易状态；当时已知交易日历和全上市历史状态；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：截至T−1 is_suspended入口有单日样本；T日09:35前复牌可知状态、全历史完整性未签收。不得使用T日盘后全天标志。 | 无 |
| VAR-REGIME-REOPEN-001-02 | 复牌有效交易日龄；raw | 截至T−1完整日的逐日停牌状态；不能以缺成交推断；T日09:35前可核的生效复牌通知或既有股票池已核可交易状态；当时已知交易日历和全上市历史状态；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：截至T−1 is_suspended入口有单日样本；T日09:35前复牌可知状态、全历史完整性未签收。不得使用T日盘后全天标志。 | 无 |
| VAR-REGIME-REOPEN-001-03 | 历史停牌类别；raw | 截至T−1完整日的逐日停牌状态；不能以缺成交推断；T日09:35前可核的生效复牌通知或既有股票池已核可交易状态；当时已知交易日历和全上市历史状态；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：截至T−1 is_suspended入口有单日样本；T日09:35前复牌可知状态、全历史完整性未签收。不得使用T日盘后全天标志。 | 无 |
| VAR-REGIME-REOPEN-001-04 | 复牌阶段类别；raw | 截至T−1完整日的逐日停牌状态；不能以缺成交推断；T日09:35前可核的生效复牌通知或既有股票池已核可交易状态；当时已知交易日历和全上市历史状态；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | to_check：截至T−1 is_suspended入口有单日样本；T日09:35前复牌可知状态、全历史完整性未签收。不得使用T日盘后全天标志。 | 无 |
| VAR-FUT-EXPIRYCLOCK-001-01 | 共同到期剩余交易日；raw | T日开盘前公布并冻结的IH/IF/IC/IM实际合约listed_date、last_trading_date和仍可交易状态；T日事前已知交易日历；四品种一致时复用共同时钟；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | 米筐第10节实际合约信息/日线未下载，to_check | 无 |
| VAR-FUT-EXPIRYCLOCK-001-02 | 到期日类别；raw | T日开盘前公布并冻结的IH/IF/IC/IM实际合约listed_date、last_trading_date和仍可交易状态；T日事前已知交易日历；四品种一致时复用共同时钟；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | 合约信息待米筐第10节，to_check | 无 |
| VAR-FUT-EXPIRYCLOCK-001-03 | 交割周类别；raw | T日开盘前公布并冻结的IH/IF/IC/IM实际合约listed_date、last_trading_date和仍可交易状态；T日事前已知交易日历；四品种一致时复用共同时钟；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | 合约信息/交易日历to_check；周界未定 | P02 |
| VAR-FUT-EXPIRYCLOCK-001-04 | 主力切换窗口类别；raw | T日开盘前公布并冻结的IH/IF/IC/IM实际合约listed_date、last_trading_date和仍可交易状态；T日事前已知交易日历；四品种一致时复用共同时钟；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | 合约属性/历史主力映射待取，窗口未定 | P01 |
| VAR-FUT-OIMIGRATION-001-01 | IH日线匹配移仓比例；raw | T日开盘前已知IH实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 第10节全部挂牌合约日线及OI，未下载to_check | 无 |
| VAR-FUT-OIMIGRATION-001-02 | IH合约对总持仓净变化；raw | T日开盘前已知IH实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 第10节挂牌合约OI，to_check | 无 |
| VAR-FUT-OIMIGRATION-001-03 | IH迁移比例逐日变化；change_vs_prev_day | T日开盘前已知IH实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 同对OI至T−3，第10节待下载 | P04 |
| VAR-FUT-OIMIGRATION-001-04 | IH迁移比例自身历史zscore；ts_zscore_own_history | T日开盘前已知IH实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 挂牌OI历史未下载，to_check | P05 |
| VAR-FUT-OIMIGRATION-001-05 | IF日线匹配移仓比例；raw | T日开盘前已知IF实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 第10节全部挂牌合约日线及OI，未下载to_check | 无 |
| VAR-FUT-OIMIGRATION-001-06 | IF合约对总持仓净变化；raw | T日开盘前已知IF实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 第10节挂牌合约OI，to_check | 无 |
| VAR-FUT-OIMIGRATION-001-07 | IF迁移比例逐日变化；change_vs_prev_day | T日开盘前已知IF实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 同对OI至T−3，第10节待下载 | P04 |
| VAR-FUT-OIMIGRATION-001-08 | IF迁移比例自身历史zscore；ts_zscore_own_history | T日开盘前已知IF实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 挂牌OI历史未下载，to_check | P05 |
| VAR-FUT-OIMIGRATION-001-09 | IC日线匹配移仓比例；raw | T日开盘前已知IC实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 第10节全部挂牌合约日线及OI，未下载to_check | 无 |
| VAR-FUT-OIMIGRATION-001-10 | IC合约对总持仓净变化；raw | T日开盘前已知IC实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 第10节挂牌合约OI，to_check | 无 |
| VAR-FUT-OIMIGRATION-001-11 | IC迁移比例逐日变化；change_vs_prev_day | T日开盘前已知IC实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 同对OI至T−3，第10节待下载 | P04 |
| VAR-FUT-OIMIGRATION-001-12 | IC迁移比例自身历史zscore；ts_zscore_own_history | T日开盘前已知IC实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 挂牌OI历史未下载，to_check | P05 |
| VAR-FUT-OIMIGRATION-001-13 | IM日线匹配移仓比例；raw | T日开盘前已知IM实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 第10节全部挂牌合约日线及OI，未下载to_check | 无 |
| VAR-FUT-OIMIGRATION-001-14 | IM合约对总持仓净变化；raw | T日开盘前已知IM实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 第10节挂牌合约OI，to_check | 无 |
| VAR-FUT-OIMIGRATION-001-15 | IM迁移比例逐日变化；change_vs_prev_day | T日开盘前已知IM实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 同对OI至T−3，第10节待下载 | P04 |
| VAR-FUT-OIMIGRATION-001-16 | IM迁移比例自身历史zscore；ts_zscore_own_history | T日开盘前已知IM实际合约上市/最后交易日及交易日历，冻结最近到期n和下一到期f；T−1和T−2同一对实际合约的收盘持仓量；逐日比较另需T−3；仅采用09:35:00以前已知版本，历史基准为先前因子日的事前同口径观测 | 挂牌OI历史未下载，to_check | P05 |
| VAR-FUT-CURVESTATE-001-01 | IH日末近远月对数价差；raw | T日开盘前冻结IH最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 第10节实际合约日线close/volume，未下载to_check | 无 |
| VAR-FUT-CURVESTATE-001-02 | IH期限价差逐日变化；change_vs_prev_day | T日开盘前冻结IH最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 同对实际日线及成交量待第10节 | P07 |
| VAR-FUT-CURVESTATE-001-03 | IH期限价差自身历史zscore；ts_zscore_own_history | T日开盘前冻结IH最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 挂牌合约历史日线待第10节，to_check | P08 |
| VAR-FUT-CURVESTATE-001-04 | IF日末近远月对数价差；raw | T日开盘前冻结IF最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 第10节实际合约日线close/volume，未下载to_check | 无 |
| VAR-FUT-CURVESTATE-001-05 | IF期限价差逐日变化；change_vs_prev_day | T日开盘前冻结IF最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 同对实际日线及成交量待第10节 | P07 |
| VAR-FUT-CURVESTATE-001-06 | IF期限价差自身历史zscore；ts_zscore_own_history | T日开盘前冻结IF最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 挂牌合约历史日线待第10节，to_check | P08 |
| VAR-FUT-CURVESTATE-001-07 | IC日末近远月对数价差；raw | T日开盘前冻结IC最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 第10节实际合约日线close/volume，未下载to_check | 无 |
| VAR-FUT-CURVESTATE-001-08 | IC期限价差逐日变化；change_vs_prev_day | T日开盘前冻结IC最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 同对实际日线及成交量待第10节 | P07 |
| VAR-FUT-CURVESTATE-001-09 | IC期限价差自身历史zscore；ts_zscore_own_history | T日开盘前冻结IC最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 挂牌合约历史日线待第10节，to_check | P08 |
| VAR-FUT-CURVESTATE-001-10 | IM日末近远月对数价差；raw | T日开盘前冻结IM最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 第10节实际合约日线close/volume，未下载to_check | 无 |
| VAR-FUT-CURVESTATE-001-11 | IM期限价差逐日变化；change_vs_prev_day | T日开盘前冻结IM最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 同对实际日线及成交量待第10节 | P07 |
| VAR-FUT-CURVESTATE-001-12 | IM期限价差自身历史zscore；ts_zscore_own_history | T日开盘前冻结IM最近到期n、下一到期f及各自最后交易日；T−1两腿未拼接close、volume；逐日变化另需T−2同一对价格/成交量；历史观测只用先前因子日的事前已知版本，所有信息在09:35:00之前 | 挂牌合约历史日线待第10节，to_check | P08 |
| VAR-FUT-CURVESTATE-001-13 | 共同到期天数间隔；raw | T日开盘前冻结的IH/IF/IC/IM最近到期n与下一到期f实际合约及最后交易日；四品种同值时共用一列；天数口径待定P06；输入仅限事件时刻早于T日09:35:00、当时已知且生效的版本；不使用T日盘后状态。 | 第10节合约属性未下载，to_check | P06 |
