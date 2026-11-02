# 第6轮因子候选整合（2026-11-02）

依据：PLAN/2026-11-02-factor-candidates-round6.md、用户已确认的P1a审核（commit `b57842adc5540a1f6b0a72685fcced87ed123061`）。本轮只落实审核、小核对和1c变体登记，不写预注册、计算因子或训练模型，不修改冻结的1a/1b预注册。

## A：规则和逐族修改

前两项已分别推送：`b57842adc5540a1f6b0a72685fcced87ed123061` 保存PLAN/审核意见；`95f57d2200b402f9125a9bf4d08b858f3f757641` 保存README的industry约束及校验/测试。README只含用户已写好的那一条；未修改审核意见开头的决定。

- market/industry状态量改conditioner；有方向的一方用于诊断，不预设理由移入direction.note；control保持none/unknown。
- 个股暴露控制统一A且至少Q4，保留Q2/Q3；b的B/无直接关系记入note。既有MARKET-GAP等角色不回改。
- industry删除industry_relative；默认实现按审核2.5及第3轮20/15、60/40、正规模先log等规则；行业取快照日期早于D−1的最近月末映射。
- 18个新族reviewed、2个idea；目录63族，目前reviewed 46、computed 6、parked 1、idea 2、参照in_model 8。其他会话提交的1a状态保留，不混入本轮改动。

下表的改前/改后依次为route、a_question、role、direction、cost、status；逐字段原文及完整前后对象见[同名JSON](2026-11-02-round6-integration.json)的changes。自然语言改写末尾加确认标记；枚举、ID、频率和列表保持合法值，标记放在相邻note/review.comments。

| 族 | 改前 | 改后 | 落实条目 |
|---|---|---|---|
| FAM-BREADTH-CONSTRAINT-001 | A；Q2/Q4；conditioner；algo_signal_strength/negative；C2；specified | A；Q2/Q4；conditioner；algo_signal_strength/negative；C2；reviewed | 3.1：主量为a跌停阻塞占比，方向只针对买向；b触板各形式留第3批。 |
| FAM-BREADTH-SECTOR-001 | A；Q4；control；none/unknown；C1；specified | A；Q4；conditioner；algo_signal_strength/unknown；C1；reviewed | 2.1、2.2：改conditioner，诊断目标为algo_signal_strength，未给方向则unknown。 |
| FAM-LIQUIDITY-COMMON-001 | A；Q2/Q4；conditioner；algo_signal_strength/nonmonotonic；C2；specified | A；Q2/Q4；conditioner；algo_signal_strength/nonmonotonic；C2；reviewed | 3.3：不做合成分数；主量为深度低于历史10%分位占比，历史20日且至少15有效日，其他形式留候选。 |
| FAM-FUT-EXPIRYCLOCK-001 | A；Q1/Q3/Q4；control；none/unknown；C0；specified | A；Q1/Q3/Q4；conditioner；algo_signal_strength/negative；C0；reviewed | 2.1、2.2：改conditioner并采用b的algo_signal_strength/negative，a不预设的理由留note。 |
| FAM-FUT-OIMIGRATION-001 | A；Q1/Q3/Q4；control；none/unknown；C1；specified | A；Q1/Q3/Q4；conditioner；algo_signal_strength/negative；C0；reviewed | 2.1、2.2、4.2：改conditioner/negative；主量用a日线，补取期指合约依赖记to_check。 |
| FAM-FUT-CURVESTATE-001 | A；Q3/Q4；control；none/unknown；C1；specified | A；Q3/Q4；conditioner；algo_signal_strength/negative；C0；reviewed | 2.1、2.2、4.2：改conditioner/negative；主量用a日线，盘中结构留候选，合约数据待第10节。 |
| FAM-TPLUSONE-GAINMASS-001 | A；Q2/Q4；predictor；return/negative；C2；specified | A；Q2/Q4；predictor；return/negative；C1；reviewed | 2.2、4.1：predictor/return/negative；用分钟量和均价近似昨日成本分布，C1，逐笔留候选。 |
| FAM-CLOSE-CONCENTRATION-001 | A；Q3/Q4；control；none/unknown；C2；specified | A；Q3/Q4；control；none/unknown；C1；reviewed | 2.2、4.1：control/none/unknown；主量为15:00分钟成交额占全天，C1，逐笔留候选。 |
| FAM-FLOAT-SUPPLY-001 | A；Q2/Q4；control；none/unknown；C0；specified | A；Q2/Q4；control；none/unknown；C0；reviewed | 2.3：A路线且至少Q4，b的B/无直接关系留note。 |
| FAM-TICK-DISCRETENESS-001 | A；Q2/Q4；control；none/unknown；C0；specified | A；Q2/Q4；control；none/unknown；C0；reviewed | 2.3、4.3：A路线至少Q4，主量100/有效参考前收，官方tick原文待B4。 |
| FAM-STYLE-ROTATION-001 | A；Q3/Q4；control；none/unknown；C1；specified | A；Q3/Q4；conditioner；algo_signal_strength/negative；C1；reviewed | 2.1、2.2、3.2：改conditioner/negative，主量行业内小盘减大盘；合单位的其他形式留第2批。 |
| FAM-REGIME-RULESET-001 | A；Q4；control；none/unknown；C0；specified | A；Q4；control；none/unknown；C0；reviewed | 2.3：A路线至少Q4，保留Q2/Q3及原生规则类别。 |
| FAM-REGIME-LISTINGAGE-001 | A；Q3/Q4；control；none/unknown；C0；specified | A；Q3/Q4；control；none/unknown；C0；reviewed | 2.3：A路线至少Q4，保留Q3和上市阶段类别。 |
| FAM-REGIME-REOPEN-001 | A；Q3/Q4；control；none/unknown；C0；specified | A；Q3/Q4；control；none/unknown；C0；reviewed | 2.3：A路线至少Q4，保留Q3，不用T日事后停牌状态。 |
| FAM-BREADTH-ONESIDED-001 | A；Q3/Q4；conditioner；algo_signal_strength/negative；C1；specified | A；Q3/Q4；conditioner；algo_signal_strength/negative；C1；reviewed | 3.7：主量相对开盘；相对昨收只作候选，删掉误写非主力合约的数据备注。 |
| FAM-LIQCOMMON-INDUSTRY-002 | A；Q2/Q4；conditioner；algo_signal_strength/nonmonotonic；C2；specified | A；Q2/Q4；conditioner；algo_signal_strength/nonmonotonic；C2；reviewed | 2.4：删除industry_relative，保留行业共同值及独立scope。 |
| FAM-FUTLEAD-DOMINANCE-001 | A；Q3/Q4；conditioner；algo_signal_strength/negative；C1；specified | A；Q3/Q4；conditioner；algo_signal_strength/negative；C1；reviewed | 2.5：历史估计20日且至少15有效日，采用已确认默认实现。 |
| FAM-CLOSEAUC-RESID-002 | A；Q1/Q2/Q3；predictor；return/positive；C3；specified | A；Q1/Q2/Q3；predictor；return/positive；C2；reviewed | 3.5：改最后可见残余，买一量减卖一量除收盘竞价量，C2；最终残余重建留第4批。 |
| FAM-STYLE-EXPOSURE-001 | B；；control；none/unknown；C0；idea | A；Q4；control；none/unknown；C0；idea | 2.3、4.4：改A/Q4，风险暴露历史PIT未有证据，保持idea，暂不下载。 |
| FAM-LIMIT-CAGE-003 | A；Q3/Q4；conditioner；algo_signal_strength/negative；C3；idea | A；Q3/Q4；conditioner；algo_signal_strength/negative；C3；idea | 4.5：逐笔重建申报基准价放第4批，保持idea。 |

主定义的前后对照要点：

| 族 | 原主定义/并列定义 | 审核后的主定义 |
|---|---|---|
| BREADTH-CONSTRAINT | 跌停阻塞与b双边触板并列 | 主量只取a跌停阻塞；b各方向触板留第3批，负方向只针对算法买向 |
| STYLE-ROTATION | a行业内风格篮子与b权重裂口并列 | 主量行业内小盘减大盘；赢家减输家、等权减市值权重的有符号/绝对差留第2批，宽度减收益不登记 |
| LIQUIDITY-COMMON | a深度阈值至少10历史日与b合成收缩分数并列 | 主量深度低于历史10%分位占比，20日且至少15有效日；价差、深度比分别作候选，不合成 |
| FUT-EXPIRYCLOCK | 最近到期时钟与当前期现用合约时钟并列 | a最近仍可交易到期合约时钟；其他类别为1c候选，采用b负向诊断 |
| FUT-OIMIGRATION | a前日OI减近增远与b盘初迁移并列 | a T−2至T−1同对实际合约的匹配迁移比例，主量C0；盘初形式留第2批 |
| FUT-CURVESTATE | a前日近远月对数价差与b盘初年化斜率并列 | a日末结构代理，主量C0；盘初形式留第2批 |
| TPLUSONE-GAINMASS | T−1全天逐笔成本分布，C2 | T−1全天分钟volume及total_turnover/volume近似240个成本价位，正浮盈量加权，C1；B2待核；逐笔留第4批 |
| CLOSE-CONCENTRATION | 逐笔收盘成交额占全日额，C2 | T−1标为15:00分钟total_turnover/全天分钟total_turnover，C1；B2待核；逐笔留第4批 |
| CLOSEAUC-RESID | 最终残余及封板最终队列，C3 | 15:00撮合后快照最后可见买一量减卖一量/收盘竞价量，C2；B3待核；最终重建留第4批 |
| TICK-DISCRETENESS | 逐日期规则tick/参考价 | 100/有效参考前收，规则原文及2024年以来变化由B4核对 |
| BREADTH-ONESIDED | 相对开盘或昨收；数据备注误带非主力合约 | 主量相对首根09:31 open；昨收留第2批候选，删误写备注 |
| FUTLEAD-DOMINANCE | 过去若干日 | 历史20日/至少15有效日，参数只在T−1及以前拟合 |

四项已有族只追加computed_forms_note，来源和一句话内容如下；variants及其他字段逐对象核对未变，冻结预注册未动。

| 已有族 | 来源提案 | 候选内容 |
|---|---|---|
| FAM-BASIS-LEAD-002 | FAM-FUTLEAD-RESIDUAL-002 | 仅用T−1以前历史模型校准当日期现尚未吸收收益残差。 |
| FAM-INDUSTRY-ALGOFLOW-001 | FAM-LEADER-ALGO-001 | 事前ADV定义的行业leader之f54/f133净方向，剔除自引用并减市场共同流。 |
| FAM-INDUSTRY-LEADLAG-001 | FAM-LEADER-AUCTION-002 | 事前leader的09:25跳空或09:20–09:25重定价减市场开盘重估，映射同行。 |
| FAM-PREV-LIMIT-001 | FAM-LIMIT-BREAK-001 | 前日触及真实涨跌停但收盘未封住，以及触后距离、打开时刻/次数的历史状态。 |

STYLE-EXPOSURE仍缺风险暴露历史起点/PIT版本证据，改A/Q4后保持idea，暂不下载；LIMIT-CAGE需逐笔法定基准价和历史规则合同，保持idea，放第4批。期指三个族已注明米筐全期PLAN第10节依赖未下载，状态to_check；本轮不启动下载。错误DOI仅在对应sources.note注明正确编号，原报告不改。

## B：四项小核对

结果见[核对记录](2026-11-02-round6-checks.md)和同名JSON。深市静默期消息不能识别真实提交时刻，建议SILENT parked交审；沪市已有重建通道缓存未取得，未发出该项查询。8个分钟样本首根有7例不符两种待验公式，TPLUSONE输入保留to_check；15:00量8/8吻合、额差最大0.76元，CLOSE-CONCENTRATION仅核对样本标verified。四个收盘末帧匹配价格/全天量/盘口，CLOSEAUC-RESID最后可见版仅所列末帧verified。两市场2023/2026第3.3.11均为0.01元，TICK删除版本映射依赖，规则项verified。静默期未新建族文件，README和用户决定不改。

## C：1c批变体

仅按已写出的量、方向、分母和标准化登记8族62个变体；其中market 33个、类别15个（有3个重叠），21个变体涉及9项待定参数。表、逐变体输入与就绪状态、待定参数见[1c变体表](2026-11-02-round6-batch1c-variants.md)和同名JSON。自由流通三个形式已登记，数据保持to_check，先核get_shares历史定义及PIT；期指只登记日线口径，等米筐全期PLAN第10节实际合约日线/属性，不下载。

| 族 | 变体数 | market数 | 类别数 |
|---|---|---|---|
| FAM-FLOAT-SUPPLY-001 | 9 | 0 | 0 |
| FAM-TICK-DISCRETENESS-001 | 3 | 0 | 0 |
| FAM-REGIME-RULESET-001 | 9 | 0 | 9 |
| FAM-REGIME-LISTINGAGE-001 | 4 | 0 | 1 |
| FAM-REGIME-REOPEN-001 | 4 | 0 | 2 |
| FAM-FUT-EXPIRYCLOCK-001 | 4 | 4 | 3 |
| FAM-FUT-OIMIGRATION-001 | 16 | 16 | 0 |
| FAM-FUT-CURVESTATE-001 | 13 | 13 | 0 |


类别变量在各definition明写“类别变量，按原生类别输入，不做截面标准化”。模型PLAN须为这15个变体另设原生类别路径，并为market数值另设时间序列路径；本轮只记录要求，模型代码/PLAN未改。cs_rank不单列，FLOAT/TICK未写逐日变化的逻辑不登记change_vs_prev_day，价格倒数等常数倍不造重复列；共同到期日/间隔共用一列。所有变体待Claude审核后才可预注册或生产。

## 验证、复用与本地产物

A2相邻3例通过，A8完整文件209例通过；C7登记后再次209例通过（7.76秒，wrapper 8.713秒）；校验72维度/63族，总览由既有生成器生成。复用现有_family/Checks/load_catalog和write_catalog，不另建校验器；复用既有有界取数网关，不改1a/沪市生产/米筐下载代码。完整运行记录与函数级决定见JSON。

本轮测试临时根 `D:/MG/_TaskRuntime/sirui/factor-candidates-round6-20261102-01a1901d` 已核对绝对边界、父目录/成员无链接、无运行引用，普通PowerShell删除后Test-Path为False。移除852个文件、833个子目录，逻辑字节404,751；归档新增0，逻辑净变化−404,751。正式保留源为本JSON中三次成功测试日志、运行记录、SHA及载荷清单，已回读核验；测试载荷可按已提交源码重建。未新建worktree或服务器临时文件，本任务无本地临时遗留。其他任务文件、共享缓存未清理。

## 当前受阻事项

- B1沪市：需要可读的历史生产重建通道凭证；本轮不重建、也不替代排序时钟。
- B2 TPLUSONE：首分钟成交归属仍不符合两种公式，成本分布输入未签收，不回退逐笔或截短研究终点。
- C：9项参数待审，包括切换窗口、交割周、上市阶段日龄、期指逐日变化算子/跨换月历史配对、期限间隔天数口径、相对tick行业变换适用归类。只登记形态，未定前不生产对应21个变体；真实合约属性若与共同列假设冲突也停在该列交审。
