# 第2批变体登记（第11轮）

只登记7族已有主量、明确候选与适用形式，交审核；不写预注册、不计算。共30个变体，market层16个、类别变量0个。七族仍为reviewed；不机械展开窗口、分母和标准化的笛卡尔积，cs_rank不单列。market只登记raw和ts_zscore_own_history，当前逻辑没有明确的逐日变化差分量，未按computed_forms中的change_vs_prev_day机械增加列。

## 数量

|族|变体|market层|类别|
|---|---:|---:|---:|
|FAM-BREADTH-ONESIDED-001|3|3|0|
|FAM-BREADTH-SECTOR-001|2|2|0|
|FAM-STYLE-ROTATION-001|5|5|0|
|FAM-FUTLEAD-DOMINANCE-001|6|6|0|
|FAM-TPLUSONE-GAINMASS-001|5|0|0|
|FAM-CLOSE-CONCENTRATION-001|6|0|0|
|FAM-PREV-CLOSE-001|3|0|0|

FUTLEAD按第6轮审核3.1.5只登记IC、IM，各3列；不把IF/IH或同品种的全部合约笛卡尔展开。类别变量清单为空；宽度中的上涨/下跌分类是数值主量的构造步骤，不另作类别特征。

## 定义与统一口径

每列的量、窗口、方向、分母、inputs截止、computed_form、basis和适用通用规则均写入族文件variants；[JSON](2026-11-03-round11-batch2-variants.json)逐列保留同一内容。只用事件时刻早于09:35:00的数据，最晚09:35标签，09:36不用，股票/指数/期指终点一致；股票09:31含9:25开盘集合竞价，不重复加入。

TPLUSONE只用T−1的240根分钟线近似成本分布，不补盘后固定价格交易；这些股份在现有数据不可见，族observation及computed_forms_note已按第8轮审核第4节同步。CLOSE主分母是240根分钟成交额之和，分子是15:00线成交额。D1五例中一例三项全符、四例不符；PREV-CLOSE三列及CLOSE方向参与度保持待定，不将分钟指示价当连续竞价末价。

行业使用快照日期早于D−1的最近月末申万一级映射；industry层不做industry_relative。行业相对剔除本股后至少5个其他有效成员；市场/行业聚合覆盖至少90%。一般历史20/15，自身历史60/40和样本标准差；T−1主量的历史基准止于T−2，当日主量的基准止于T−1；正的规模量在行业相对或自身历史标准化前取自然对数，不对收益差或比例套用规模对数。原文特殊窗口优先，未明确的冲突列待定。

七族涉及的现货股票交易阶段均附条款：开盘集合竞价9:15–9:25，连续竞价9:30–11:30、13:00–14:57，收盘集合竞价14:57–15:00且15:00一次撮合，依据沪2.4.2、3.3.1，深2.3.2、3.3.1。PREV收盘价依据沪4.1.3、深4.2.3；TPLUSONE的可卖股份约束依据沪3.1.4、深3.1.4，盘后成交范围及不可见边界见规则摘要第5、9节。期指的交易阶段不从沪深股票条款外推。

## 待定参数和依赖

|编号|族|待定内容|原文依据|
|---|---|---|---|
|P01|FAM-FUTLEAD-DOMINANCE-001|一分钟收益的价点/简单收益或对数收益构造|族只写一分钟收益，未给公式|
|P02|FAM-FUTLEAD-DOMINANCE-001|VAR/回归阶数、估计方案和增量解释力度量|族只写固定VAR/回归和增量解释力，未给数值或公式|
|P03|FAM-CLOSE-CONCENTRATION-001|偏移方向参与度的具体映射/加权公式|族只写带收盘集合竞价价格偏移方向的参与度|
|D1|FAM-PREV-CLOSE-001及CLOSE-CONCENTRATION方向变体|14:58末价数据切分口径的五样本验证|第6轮审核2.2、2.5；本轮D1|
|P04|FAM-CLOSE-CONCENTRATION-001|ADV20及历史比例中位数的20有效日与统一20交易日/15有效的停牌计数边界|族computed_forms_note特指过去20个有效日；统一规则20交易日且至少15有效|

待定项没有自行设值。P01影响FUTLEAD全部6列，P02另影响两列VAR/回归方向量；P03影响CLOSE方向参与度，P04影响CLOSE的ADV及历史中位数形式；D1影响PREV三列和CLOSE方向参与度。

## 数据就绪

已读完整封存与传输报告`reports/2026-10/2026-10-30-rqdata-minute-full-history.md`的最终封存表，以及1a签收的参考记录；已在wangly原生回读manifest、TRANSFER_MANIFEST和_IMPORT_VERIFIED，四类身份均匹配签收SHA，未发新下载。

|数据|wangly规范根|已签收覆盖/用途|
|---|---|---|
|股票/指数/主力期指1m|`/home/wangly/hdd-store/outputs/sirui/imported/wenjie/rqdata-1m/rq1m-full-20261031-r01/`|2024-01-02–2026-10-30；股票5,328、683日，6指数、4期指主力；按coverage_index复用旧源|
|具体合约分钟及属性|`/home/wangly/hdd-store/outputs/sirui/imported/wenjie/rqdata-futures-contracts/rq-futures-contracts-20261102-r01/`|2023-12-01–2026-10-30，704日、156合约；当月/下月分钟不等同原族所写主力|
|指数月末成分|`/home/wangly/hdd-store/outputs/sirui/imported/wenjie/rqdata-index-components/rq-components-202312-202610-r01/`|2023-12–2026-10，35月末×2指数、70快照；不能代替申万行业|
|月末行业/指数日线等既有参考|`/home/wangly/hdd-store/outputs/sirui/imported/wenjie/factor-candidates-reference/fc-batch1a-rq-20261102-r01/`|2023-07-31–2026-09-30共39个月末行业快照，1a已签收；使用snapshot_date < D−1|
|日线/股本/公司行动/状态|既有1a/1c签收输入合同与输出|本轮只读签收元数据；后续计算PLAN逐字段绑定，不能以分钟线替代股本或公司行动|

分钟源从2024-01-02开始，不补取更早分钟；首日缺T−1及历史热身不足的列保留缺失。封存身份不意味着待定公式已能生产；参数和D1未过的列维持待审。每列实际所需源、是否待定及当前元数据状态见下表和JSON，不将公开计划当下载签收。

|变体|形式|数据需求|当前就绪|
|---|---|---|---|
|VAR-BREADTH-ONESIDED-001-01|raw|米筐全期股票1m|封存副本及导入身份已核，登记交审核|
|VAR-BREADTH-ONESIDED-001-02|ts_zscore_own_history|米筐全期股票1m|封存副本及导入身份已核，登记交审核|
|VAR-BREADTH-ONESIDED-001-03|raw|米筐全期股票1m；既有1a/1c日线、股本、公司行动签收|封存副本及导入身份已核，登记交审核|
|VAR-BREADTH-SECTOR-001-01|raw|米筐全期股票1m；既有1a参考：fc-batch1a-rq-20261102-r01，39个月末申万一级快照|封存副本及导入身份已核，登记交审核|
|VAR-BREADTH-SECTOR-001-02|ts_zscore_own_history|米筐全期股票1m；既有1a参考：fc-batch1a-rq-20261102-r01，39个月末申万一级快照|封存副本及导入身份已核，登记交审核|
|VAR-STYLE-ROTATION-001-01|raw|米筐全期股票1m；既有1a参考：fc-batch1a-rq-20261102-r01，39个月末申万一级快照；既有1a/1c日线、股本、公司行动签收|封存副本及导入身份已核，登记交审核|
|VAR-STYLE-ROTATION-001-02|ts_zscore_own_history|米筐全期股票1m；既有1a参考：fc-batch1a-rq-20261102-r01，39个月末申万一级快照；既有1a/1c日线、股本、公司行动签收|封存副本及导入身份已核，登记交审核|
|VAR-STYLE-ROTATION-001-03|raw|米筐全期股票1m；既有1a参考：fc-batch1a-rq-20261102-r01，39个月末申万一级快照；既有1a/1c日线、股本、公司行动签收|封存副本及导入身份已核，登记交审核|
|VAR-STYLE-ROTATION-001-04|raw|米筐全期股票1m；既有1a/1c日线、股本、公司行动签收|封存副本及导入身份已核，登记交审核|
|VAR-STYLE-ROTATION-001-05|raw|米筐全期股票1m；既有1a/1c日线、股本、公司行动签收|封存副本及导入身份已核，登记交审核|
|VAR-FUTLEAD-DOMINANCE-001-01|raw|米筐全期IC、IM主力1m（主分钟根）；米筐6指数1m，2024-01-02–2026-10-30|待参数/依赖P01|
|VAR-FUTLEAD-DOMINANCE-001-02|ts_zscore_own_history|米筐全期IC、IM主力1m（主分钟根）；米筐6指数1m，2024-01-02–2026-10-30|待参数/依赖P01|
|VAR-FUTLEAD-DOMINANCE-001-03|raw|米筐全期IC、IM主力1m（主分钟根）；米筐6指数1m，2024-01-02–2026-10-30|待参数/依赖P01,P02|
|VAR-FUTLEAD-DOMINANCE-001-04|raw|米筐全期IC、IM主力1m（主分钟根）；米筐6指数1m，2024-01-02–2026-10-30|待参数/依赖P01|
|VAR-FUTLEAD-DOMINANCE-001-05|ts_zscore_own_history|米筐全期IC、IM主力1m（主分钟根）；米筐6指数1m，2024-01-02–2026-10-30|待参数/依赖P01|
|VAR-FUTLEAD-DOMINANCE-001-06|raw|米筐全期IC、IM主力1m（主分钟根）；米筐6指数1m，2024-01-02–2026-10-30|待参数/依赖P01,P02|
|VAR-TPLUSONE-GAINMASS-001-01|raw|米筐全期股票1m；既有1a/1c日线、股本、公司行动签收|封存副本及导入身份已核，登记交审核|
|VAR-TPLUSONE-GAINMASS-001-02|industry_relative|米筐全期股票1m；既有1a/1c日线、股本、公司行动签收；既有1a参考：fc-batch1a-rq-20261102-r01，39个月末申万一级快照|封存副本及导入身份已核，登记交审核|
|VAR-TPLUSONE-GAINMASS-001-03|ts_zscore_own_history|米筐全期股票1m；既有1a/1c日线、股本、公司行动签收|封存副本及导入身份已核，登记交审核|
|VAR-TPLUSONE-GAINMASS-001-04|raw|米筐全期股票1m；既有1a/1c日线、股本、公司行动签收|封存副本及导入身份已核，登记交审核|
|VAR-TPLUSONE-GAINMASS-001-05|ratio_to_float_cap|米筐全期股票1m；既有1a/1c日线、股本、公司行动签收|封存副本及导入身份已核，登记交审核|
|VAR-CLOSE-CONCENTRATION-001-01|raw|米筐全期股票1m|封存副本及导入身份已核，登记交审核|
|VAR-CLOSE-CONCENTRATION-001-02|industry_relative|米筐全期股票1m；既有1a参考：fc-batch1a-rq-20261102-r01，39个月末申万一级快照|封存副本及导入身份已核，登记交审核|
|VAR-CLOSE-CONCENTRATION-001-03|ts_zscore_own_history|米筐全期股票1m|封存副本及导入身份已核，登记交审核|
|VAR-CLOSE-CONCENTRATION-001-04|ratio_to_adv|米筐全期股票1m|待参数/依赖P04|
|VAR-CLOSE-CONCENTRATION-001-05|vs_prior_window|米筐全期股票1m|待参数/依赖P04|
|VAR-CLOSE-CONCENTRATION-001-06|other|米筐全期股票1m|待参数/依赖P03,D1|
|VAR-PREV-CLOSE-001-01|raw|米筐全期股票1m|待参数/依赖D1|
|VAR-PREV-CLOSE-001-02|industry_relative|米筐全期股票1m；既有1a参考：fc-batch1a-rq-20261102-r01，39个月末申万一级快照|待参数/依赖D1|
|VAR-PREV-CLOSE-001-03|ts_zscore_own_history|米筐全期股票1m|待参数/依赖D1|

## 附录：其他提到分钟线但无批次标记的reviewed族

只列清单与需要的资料，不登记、不改这些族的文件。识别范围为data/logic中实际提到分钟数据或分钟级测量，排除所有族共有的09:35截止套用文字；“分钟级事件”也列出，并明确它不是价格1m数据。

|族|是否能只靠分钟行情|需要的数据|
|---|---|---|
|FAM-BASIS-IM-001|行情可用期指/现货指数分钟线，另需具体合约到期属性和既定换月规则；不能只靠价格分钟线。|rqdata get_price 1m（期货、指数）|
|FAM-BASIS-LEAD-002|行情可用现货指数/期指分钟线，另需合约属性及事前选择；P1a补充和历史领先模型设定待各自审核。|RQData 指数与股指期货 1m；RQData 期货合约属性|
|FAM-CROWD-SYNC-001|不能；需要逐单/逐事件算法流和时间同步，分钟线不足以恢复算法身份。|公司股票 L2 与现有算法因子结果|
|FAM-CROWD-WITHDRAWAL-001|不能；需要现有算法因子及L2委托/撤单/快照。|现有两市算法因子历史表；公司股票 L2 cancel/order/snapshot|
|FAM-ETF-LEAD-001|不能；还需ETF自身行情、跟踪指数关系、月末成分权重及可能的逐笔/快照；封存股票/指数分钟线不等于ETF源就绪。|RQData index_weights及ETF到跟踪指数当前映射；Doris日线/快照|
|FAM-EVENT-AGE-001|不能；核心是公告首次公开/到达时间，分钟价格不能代替事件时间；现有首次公开时间证据仍缺。|RQData get_announcement 与PIT财务；公告首次公开/首次到达核验层（目前缺少已验收历史）；公司交易日历与停复牌参考；RQData PIT 财务；RQData get_announcement 元信息；公司交易日历与停复牌参考数据；RQData get_announcement 的分钟级首次公开时间字段|
|FAM-EVENT-CONGESTION-001|不能；需要完整公告事件集和首次公开/到达时间，价格分钟线无法补足。|RQData get_announcement / PIT财务；首次公开/首次到达和完整性核验层（目前待补）；RQData get_announcement 的分钟级首次公开时间字段|
|FAM-EXEC-CROSSDAY-001|不能；需要跨日既有算法因子/订单信息及日线，分钟价格仅可作价格路径辅助。|现有两市算法因子历史结果；用户明确已有前几日开盘五分钟的值；公司历史 L2 与现有算法结果；公司股票日线|
|FAM-EXEC-LOAD-001|不能；主量需要订单级算法归因工件，分钟线只能提供历史容量对照。|公司L2成交、委托及现有识别引擎的逐单归因工件；若只保留344/340列，须重新生成工件；公司股票日线和交易日历；公司股票 L2；公司股票日线；公司历史 L2 或 RQData 股票 1m|
|FAM-EXEC-PACE-001|不能；需要订单级算法归因/节奏，分钟线仅供历史常态基准。|公司L2及现有引擎逐单归因；与FAM-EXEC-LOAD-001共享工件；公司股票 L2；历史股票 L2 或分钟线|
|FAM-GAP-REJECTION-001|不能完整只用分钟线；需公司行动、开盘集合竞价快照/盘口；部分价格路径可用股票/指数分钟线。|Doris日线及公司行动参考；Doris l2.snapshot / book_3s；公司股票日线与复权/分红；公司集合竞价快照；公司股票 L2 或 RQData 股票 1m；RQData 指数 1m 与历史行业映射|
|FAM-INDUSTRY-LEADLAG-001|行情可只用股票/指数分钟线，另需历史行业映射和日线参考；不必为价格领先量新取L2。|Doris股票日线、历史行业及RQData股票/指数1分钟线|
|FAM-MARKET-ABSORB-001|行情可只用全市场股票分钟线，另需交易日历及事前证券/交易状态。|RQData股票1分钟线及公司交易日历/证券状态|
|FAM-RESPONSE-RETENTION-001|不能；需订单级识别中间结果、L2成交和报价。|Doris L2成交、现有订单识别中间结果及官方报价|
|FAM-RESPONSE-SLOPE-001|不能；需L2成交/快照、订单级算法归因和行业参考；指数分钟线只是辅助。|Doris l2.trade及现有订单级算法识别中间结果；Doris l2.snapshot/book_3s、股票日线及历史行业；公司股票 L2；公司日线；RQData 指数 1m 与行业映射|
|FAM-XDAY-RETENTION-002|不能；需历史算法因子、日线和公司行动，分钟线只提供价格测量。|公司股票日线与 RQData 股票分钟线；历史现有算法因子结果|

当前附录共16族，文件SHA见JSON，未修改。七族登记通过目录校验，OVERVIEW由脚本生成；本报告随D1与数据元数据核对补齐后提交。

D1没有进一步扩大查询或选择容差；差异逐例见[核对报告](2026-11-03-round11-checks.md#d1五个1458样本)。当前元数据原生回读证据、四根规范路径、manifest/传输SHA、导入标记和按文件名列出的日期范围见JSON signed_metadata；calendar_summary为空表示该manifest根未直接列calendar，不表示零日覆盖，覆盖用file_groups或原封存记录。封存输入已核与变体获准计算是两件事；本轮30列全部交审核，不写预注册。
