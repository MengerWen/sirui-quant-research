# 第 3 轮因子候选整合说明

审核依据 commit：`3815ff97671728657161d6544197d923a044bcaa`。README 与用户确认的审核意见保持原文；A、B、C 分别提交。

## A：审核决定

完成13组合并，48个新族现为35个；第13组MKTOPEN-REGIME的拆分受阻，未删除该族。另有既有 IM 基差族 1 个、参照族 8 个，目录共 44 个。审核表34族均照抄第5节结论/意见记录Claude的pass；合并后的全部依赖缺字段时保留idea，不以pass替代specified字段合同。

| 并入族 | 第3轮保留族 |
| --- | --- |
| FAM-PROGRESS-CAP-001 | FAM-EXEC-LOAD-001 |
| FAM-PROGRESS-PACE-002 | FAM-EXEC-PACE-001 |
| FAM-XDAY-PERSIST-001 | FAM-EXEC-CROSSDAY-001 |
| FAM-AUCPRICE-STABILITY-001 | FAM-AUCTION-INSTABILITY-001、FAM-AUCTION-REVISION-001 |
| FAM-AUCDEMAND-IMB-001 | FAM-AUCTION-IMBALANCE-001 |
| FAM-GAP-ABSORB-001 | FAM-GAP-REJECTION-001 |
| FAM-IMPACT-ELASTICITY-001 | FAM-RESPONSE-SLOPE-001 |
| FAM-VOL-REGIME-001 | FAM-VOL-STATE-001 |
| FAM-CROWD-RETREAT-002 | FAM-CROWD-WITHDRAWAL-001 |
| FAM-EVENT-FIRSTWINDOW-001 | FAM-EVENT-AGE-001 |
| FAM-ETF-BASKET-001 | FAM-ETF-PRESSURE-001 |
| FAM-PREVPATH-SHAPE-001 | FAM-PREV-PATH-001 |
| FAM-IND-FLOW-001 | FAM-INDUSTRY-ALGOFLOW-001 |

AUCPRICE-STABILITY 的反复/翻转/离散度归 INSTABILITY，单向漂移/最终偏离归 REVISION。MKTOPEN-REGIME 本组保留原族不合并：PLAN要求a_question取并集，但MARKET-ABSORB的route为B，README明确禁止B填写a_question；审核表没有决定改路线或舍弃这些问题，按组停止。MARKET-GAP独立的C0主定义修改仍执行。

留给 DIM-MARKET-BREADTH 的原文：用宽基指数和全 A 股票聚合分别量化市场隔夜开盘收益、09:30–09:35 的共同收益、上涨股票占比，以及“开盘跳空被前五分钟回补的比例”；不使用目标股自身信息构造市场值。

MARKET-GAP 主定义按用户确认取全 A 固定名单的共同值；报告b“剔除目标股”只保留在来源分支，不能同时当成 market 主定义。方向按审核表；角色与成本沿保留族主定义。

改归：BASIS-LEAD → DIM-FUT-LEAD；VOL-LIMITROOM、PREV-LIMIT → DIM-PRICE-LIMIT；族ID不变。INDUSTRY-ALGOFLOW scope 为 stock。

成本较高的变体：MARKET-GAP 的指数分钟版本 C1（主定义 C0）；PREV-PATH 的分钟路径 C1（主定义 C0）；EXEC-CROSSDAY 金额/ADV 与节奏相似度需逐单证据 C3（主定义复用已有值）；CROWD-WITHDRAWAL 的全市场深度/续单率需 L2 C2 或回放 C3，不能凭 f126 直接还原。

### 主定义修改前后

**FAM-MARKET-GAP-001 / logic.observation**

改前：基准使用中证全指第一根已完成分钟线的open与T-1指数收盘之比减1，单位bp；若该指数不在已拉取品种中，事先固定使用沪深300并明确只代表大盘股。不同宽基不能按当天表现择优切换。该量当天对所有股票相同。

改后：主量为 T-1 已确定的沪深 A 股名单里，各股机械调整后开盘跳空的等权截面中位数，用当日日线 open 和开盘前已知有效参考昨收，计算 (open / 有效参考昨收 - 1) × 10000，单位 bp。只使用 09:35 前已经形成且已收到的开盘价；当日其他日线字段不作输入。指数跳空保留为变体：报告a的中证全指首根已完成分钟线 open 相对 T-1 收盘，未拉取时事先固定沪深300；报告b的宽基指数隔夜开盘收益。市场值当天对所有股票相同；报告b逐目标剔除本股的口径不用于本主定义。（第 2 轮审核修改，用户 2026-10-31 确认）

**FAM-GAP-STATE-001 / logic.observation**

改前：用已确认竞价成交价相对T日有效除权除息参考昨收的价格变化bp；没有竞价成交时仅可另标连续竞价首笔开盘，不能混作同一状态。保留原始有符号值，并可扣除以T-1行业归属建立的同业中位跳空。机械调整只用当日开盘前已知公司行动，不使用未来事件回溯生成的价格尺度；参考价或开盘来源无法确认时缺失。

改后：用已确认竞价成交价相对T日有效除权除息参考昨收的价格变化bp；没有竞价成交时仅可另标连续竞价首笔开盘，不能混作同一状态。保留原始有符号值，并可扣除以T-1行业归属建立的同业中位跳空。机械调整只用当日开盘前已知公司行动，不使用未来事件回溯生成的价格尺度；参考价或开盘来源无法确认时缺失。 数据来源采用当日日线 open 与开盘前已知有效参考昨收；T 日只读取 09:35 前已形成且收到的 open，其余日线数据截至 T-1。（第 2 轮审核修改，用户 2026-10-31 确认）

**FAM-XDAY-RETENTION-002 / logic.observation**

改前：对过去若干交易日每次与今日同方向的开盘算法流，比较 09:30–09:35 已实现的同方向价格移动与当日 11:29、收盘或下一交易日开盘仍保留的比例，再对这些历史留存率做稳健汇总。

改后：历史留存率按买向、卖向分别计算，不按“与今日方向相同”筛选。用历史已有算法因子值确定各日买向、卖向，比较历史日 09:30–09:35 已实现的同方向价格移动与该日 11:29、收盘或下一交易日开盘仍保留的比例，再做稳健汇总。只使用截至 T-1 已完整可得的历史收益；输入为已有因子值、日线和分钟线价格，不恢复逐单成交。（第 2 轮审核修改，用户 2026-10-31 确认）

**FAM-INDUSTRY-LEADLAG-001 / logic.observation**

改前：报告a：
在T−1按过去20日平均成交额，为每股选同业中排除自身的前三只高流动性股票，按这些历史成交额加权形成固定同业篮子；不按当天涨幅选股。用截至T−1的60日日收益分别估计本股与篮子的市场beta，再在市场残差上估计本股对篮子的回归载荷。因子为该载荷乘篮子09:30–09:35的市场残差收益，再减本股同窗市场残差收益，单位bp。至少40个历史有效日、至少3个有效同业及同步价格，否则缺失；大盘基准使用同一时点可得的固定宽基指数或预先固定股票篮子。

报告b：
在每个行业内用前期成交额/流通市值确定若干稳定候选 leader，再用 09:30–09:35 的行业相对收益识别当日领先；目标股因子是 leader 的行业相对收益减目标股行业相对收益，并排除目标股自身。

改后：主定义（报告a）：
在T−1按过去20日平均成交额，为每股选同业中排除自身的前三只高流动性股票，按这些历史成交额加权形成固定同业篮子；不按当天涨幅选股。用截至T−1的60日日收益分别估计本股与篮子的市场beta，再在市场残差上估计本股对篮子的回归载荷。因子为该载荷乘篮子09:30–09:35的市场残差收益，再减本股同窗市场残差收益，单位bp。至少40个历史有效日、至少3个有效同业及同步价格，否则缺失；大盘基准使用同一时点可得的固定宽基指数或预先固定股票篮子。

变体（报告b）：
在每个行业内用前期成交额/流通市值确定若干稳定候选 leader，再用 09:30–09:35 的行业相对收益识别当日领先；目标股因子是 leader 的行业相对收益减目标股行业相对收益，并排除目标股自身。 （第 2 轮审核修改，用户 2026-10-31 确认）

**FAM-BASIS-IM-001 / logic.mechanism**

改前：量化中性产品用 IM 空头对冲。贴水加深、快速走阔，说明对冲成本上升，中性产品承压，可能被动减仓。

改后：量化中性产品用 IM 空头对冲。贴水加深、快速走阔时，已有空头按市值计是盈利的，但新开对冲和移仓的成本上升，中性产品的对冲成本变高、承压，可能被动减仓。（第 2 轮审核修改，用户 2026-10-31 确认）

**FAM-BASIS-IM-001 / logic.observation**

改前：IM 主力合约相对中证 1000 的年化基差，看水平和相对前一日的变化。

改后：用实际持有的 IM 主力合约相对中证 1000 计算年化基差，观察水平及相对前一日的变化；主力规则沿用米筐全期取数 PLAN（rule=0, rank=1），相对前一日变化使用同一实际合约，不用连续合约拼接。报告a未给到期前 N 个交易日的具体数值，换月天数待定；到期日不年化。分钟价格只取09:35前已完成且实际可得的共同端点。（第 2 轮审核修改，用户 2026-10-31 确认）

### 缺失字段与状态

| 族 | 状态 | 缺口 |
| --- | --- | --- |
| FAM-AUCTION-WITHDRAWAL-001 | idea | data[1].history_from: 缺少必填字段 |
| FAM-BASIS-LEAD-002 | idea | data[0].frequency: 缺少必填字段；data[0].history_from: 缺少必填字段；data[0].coverage: 缺少必填字段；data[0].point_in_time: 缺少必填字段；data[1].frequency: 缺少必填字段；data[1].history_from: 缺少必填字段；data[1].coverage: 缺少必填字段；data[1].point_in_time: 缺少必填字段 |
| FAM-ETF-ARB-002 | idea | data[1].frequency: 缺少必填字段；data[1].history_from: 缺少必填字段；data[1].coverage: 缺少必填字段；data[1].point_in_time: 缺少必填字段；data[2].frequency: 缺少必填字段；data[2].history_from: 缺少必填字段；data[2].coverage: 缺少必填字段；data[2].point_in_time: 缺少必填字段 |
| FAM-ETF-PRESSURE-001 | idea | data[2].frequency: 缺少必填字段；data[2].history_from: 缺少必填字段；data[2].coverage: 缺少必填字段；data[2].point_in_time: 缺少必填字段 |
| FAM-EVENT-AGE-001 | idea | data[0].history_from: 缺少必填字段；data[1].history_from: 缺少必填字段；data[2].history_from: 缺少必填字段；data[3].frequency: 缺少必填字段；data[3].history_from: 缺少必填字段；data[3].coverage: 缺少必填字段；data[3].point_in_time: 缺少必填字段；data[4].frequency: 缺少必填字段；data[4].history_from: 缺少必填字段；data[4].coverage: 缺少必填字段；data[4].point_in_time: 缺少必填字段；data[5].frequency: 缺少必填字段；data[5].history_from: 缺少必填字段；data[5].coverage: 缺少必填字段；data[5].point_in_time: 缺少必填字段 |
| FAM-EVENT-CONGESTION-001 | idea | data[0].history_from: 缺少必填字段；data[1].history_from: 缺少必填字段 |
| FAM-EXEC-CROSSDAY-001 | idea | data[1].frequency: 缺少必填字段；data[1].history_from: 缺少必填字段；data[1].coverage: 缺少必填字段；data[1].point_in_time: 缺少必填字段 |
| FAM-GAP-REJECTION-001 | idea | data[5].frequency: 缺少必填字段；data[5].history_from: 缺少必填字段；data[5].coverage: 缺少必填字段；data[5].point_in_time: 缺少必填字段 |
| FAM-INDUSTRY-ALGOFLOW-001 | idea | data[1].frequency: 缺少必填字段；data[1].history_from: 缺少必填字段；data[1].coverage: 缺少必填字段；data[1].point_in_time: 缺少必填字段；data[2].frequency: 缺少必填字段；data[2].history_from: 缺少必填字段；data[2].coverage: 缺少必填字段；data[2].point_in_time: 缺少必填字段 |
| FAM-RESPONSE-SLOPE-001 | idea | data[4].frequency: 缺少必填字段；data[4].history_from: 缺少必填字段；data[4].coverage: 缺少必填字段；data[4].point_in_time: 缺少必填字段 |
| FAM-VOL-STATE-001 | idea | data[4].frequency: 缺少必填字段；data[4].history_from: 缺少必填字段；data[4].coverage: 缺少必填字段；data[4].point_in_time: 缺少必填字段 |
| FAM-XDAY-RETENTION-002 | idea | data[1].frequency: 缺少必填字段；data[1].history_from: 缺少必填字段；data[1].coverage: 缺少必填字段；data[1].point_in_time: 缺少必填字段 |

此外 FAM-BASIS-IM-001 保持 idea：本次不在34族逐族审核表内，换月天数待定；FAM-MKTOPEN-REGIME-001 保持 idea：本组合并冲突，尚缺 data 元数据。

状态计数：{'reviewed': 22, 'idea': 14, 'in_model': 8}。既有 BASIS-IM 保持 idea，未冒记第5节中没有的审核。

元数据只补数据清单和第2轮核验已经覆盖的类别；逐项添加值见同名 JSON 的 metadata_fills。已有元数据中的“待核”如实保留，不代表数据已就绪。未被两份证据涵盖的派生工件、ETF历史成分、公告首发时间等不填占位起点。

### 待定事项

- BASIS-IM 换月天数：报告a只给到期日不年化，未给提前N日；沿用 rule=0, rank=1，不自行定N。
- 仍缺元数据的族见上表；数据 to_check 不因为逻辑通过而自动 verified。
- 变体参数与数据就绪情况在 C 部分逐项列出。

## B：可行性核查

执行结果见 [可行性核查](2026-10-31-round3-feasibility.md) 和同名 JSON。

## C：第一批变体

登记结果见 [第一批变体](2026-10-31-round3-batch1-variants.md)。只登记、不计算，待后续审核；不创建预注册或计算 PLAN。

## 复用、验收与产物

函数级复用：validate_factor_candidates.CandidateLoader 保留 checked 字符串且拒绝重复字段；_family/load_catalog 检查状态、data、ID与引用；render_factor_candidates.render_overview 生成确定性总览；run_windows_pytest.main 负责独立无窗口进程及日志。既有 test_factor_candidates.py 覆盖上述合同。整理脚本仅编排审核表明确给定的合并与字段补充，既有工具不负责语义合并，因此无须另造公共校验器。B复用明细写在可行性JSON。

本地目录 D:/MG/_TaskRuntime/sirui/factor-candidates-round3-20261031/，任务独占，预算5000文件、30MB；测试fixture、临时整理脚本验收后释放，关键凭证以本仓库reviews及GitHub main为唯一正式保留源。必要原始日志保留供验收复核，2026-11-06复查。无临时分支或worktree；不修改/同步其他会话检出，不启动服务器计算。只做小型文档处理与有界查询，无CPU重阶段，不做16核性能试验。

测试中的既有基差全文示例断言改为核对用户要求保留的方向、证伪、口述和已批准主力规则；README示例不改。测试没有写死新族数量。

## 停止条件

| 条件 | 结果 |
| --- | --- |
| 审核表外合并冲突 | MKTOPEN-REGIME→MARKET-GAP/MARKET-ABSORB 受阻：a_question并集与B路线禁止填写冲突，本组保留原族；其余13组完成。 |
| 数据查询失败/无权限 | 按B逐项记录，失败保持to_check，其余继续。 |
| 快照需改研究网关 | 若触发则停该项，不改公共网关。 |
| 代码读不出结论 | B列出缺口，不运行引擎。 |
| 参数原文未给 | A换月天数及C待定表，不自行定值。 |
| README外字段/枚举 | 未新增；variants使用本PLAN明确授权字段。 |
| 自写脚本错误 | 修复并续做，最终验证记录随各阶段补齐。 |

A验收：72个维度、44个族，校验通过；208项Windows隔离测试通过，启动器墙钟10.079秒，退出码0、未超时。README、dimensions、两份报告原件和审核意见与审核commit逐字一致；测试调整原因是已批准的既有基差主定义变更。

B验收：已写可行性MD/JSON，数据签收仅限600000单日竞价成交；IOPV查询失败保持to_check；get_announcement分钟首发字段在该接口内unavailable。其余完整PIT、历史覆盖、事件时union均按可行性报告列出未验证范围。未改引擎、网关或服务器检出。

C验收：13族登记66个变体形态，深沪各66列；35个定义不含待定参数、31个依赖参数，24项待定见变体表。现有输入列全批去重后深沪各6列（f54、f126、f133买卖两侧）；没有cs_rank变体，未产生计算值或预注册。校验器和总览检查通过，变体必填字段、ID、标准化枚举及所有实际消费列另行完整核对。下一步交用户安排的审核，不在本机规则下冒用Claude或其他模型执行。

本轮受阻项集中保留：MKTOPEN-REGIME拆分的A问题/B路线冲突；data元数据缺口；IM换月天数；IOPV物理字段；指数权重最早覆盖及PIT；最终竞价数量/方向语义；分钟首发字段；事件时union/首次成熟、PACE可比窗口；C表参数。没有改README或用户审核决定。

本地产物收尾：已核对独占任务根、全部链接、文件哈希与运行引用，普通删除9个明确目标，共918个文件、14,293,539逻辑字节；清理后目标均不存在，无失败。未测磁盘实际分配差额，未新增归档。正式族文件、审核/查询凭证及变体表保存在本仓库并分项推送；本地仅保留a-tests.log、a-tests.log.json、probe_b.py、code-identity.json、cleanup-preflight.json、cleanup-result.json六份必要原始日志/探测源/清理凭证，供后续数据合同复查，2026-11-06复查。不保留临时检出、测试fixture或重复源码副本；没有其他任务目录的清理。
