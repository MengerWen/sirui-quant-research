# Open5m 旧因子改造与单日 300 秒验收 Implementation Plan

> 执行者：使用已安装的 `executing-plans` skill 逐任务实施；提速前先用 `diagnosing-bugs` 检查阶段证据。本文是待执行计划，不是已完成实现报告。

**Goal:** 按旧因子 idea 的最终批准合同，完成全部正式因子及必要派生项，在公司服务器以完整单日真实数据迭代优化，达到300秒业务墙钟目标。

**Architecture:** 保留现有正式数据入口、冻结参数、事件回放与因子注册设施。每股票日只生成一次共享状态，用有界候选流、精确匹配和融合归约完成评分；reference路径用于正确性比对。先修复合同/定标血缘，再启用正式评分，最后进行同口径完整单日提速。

**Tech Stack:** Python、NumPy、Numba、Arrow/pandas边界层、现有精确图匹配与量化支持集、pytest、Doris、SSH、Git、`run_guarded.py`。

本地根目录：`D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research`。下文源码相对路径均以此为根；`A`专指`因子/algobench/src/algobench`，`T`专指`因子/algobench/tests`，用于缩短任务表中的重复前缀。

---

## 1. 先决条件与范围

依据：[idea](../reports/2026-08/2026-08-28-旧因子修改idea.md)、[合同审阅](../reports/2026-09/2026-09-07-old-factor-contract-and-design-review.md)、[经济机制研究](../reports/2026-09/2026-09-07-old-factor-economic-primary-source-review.md)、[核验记录](../reports/2026-09/2026-09-07-old-factor-review-evidence.json)。

实施口径按[执行合同](../decisions/2026-09-08-old-factor-bank-execution-contract.md)固定：六通用核采用601日冻结结果，九结构参数采用已授权200日清单，单位、匹配、覆盖率和小样本处理按合同执行。缺失的工程细节由实施者依此确定并测试，无需再次逐项确认。正式参数和面板仍须通过真实数据验收；单日试算参数仅用于明确标记的单日验收。

| 项目 | 固定范围 |
|---|---|
| 原始证据 | 深市正式日universe的真实L2，Open5m `[09:30:00,09:35:00)`；第27节不借用盘前状态、不读取窗口后数据 |
| 六通用核 | 验证并绑定既有601日bundle；只用于单位/运算含义兼容的距离，不把所有常数替换为核参数 |
| 九结构参数 | 已授权的L1市场状态选定200日；日期文件及SHA沿用，不扩为601日 |
| 正式因子 | idea保留及修改的全部基础/派生因子；最终consensus输入63=5L+14P+15C+29R；21新增响应=19 eventmatch+2 targetrepair，共42买卖列 |
| L3/L4/L5 | L3七项；L4十二个状态及相应算法投影；L5 p03/p34—p36和依赖闭包；其他保留项结构不变 |
| 删除/不激活 | f17/f18/f20/f21、f52、z01/f86、p05/p19/p20、ctrl及全部派生依赖移除；f134留空；f08/f09不恢复正式输出 |
| 发布列总数 | 从最终registry展开并生成签名清单；不得把旧495列或63成员数当作最终面板列数 |
| 全期评估 | idea规定的601日形状及分组收益是后续面板/评估阶段，不等于重新授权601日结构参数定标 |

没有账户/母单真值时，因子解释为行为代理；不声称算法身份、真实目的、最优报价或因果冲击。rolling state增量解释与公式变更分别管理。

## 2. 300秒的可检查定义

**主门：** `business_wall_s <= 300.0`，对一个全新业务进程、单个完整交易日、完整正式universe和完整registry计时。起点为guard启动业务命令，终点为业务命令完成本日所有必要输出和业务验收后退出；启动/import/JIT、正式原始数据查询/解析、调度、共享回放、候选/匹配、全部scorer、聚合、coverage/必要telemetry、写盘及业务产物哈希均计入。不得通过计时前加载数据、预热JIT、预计算面板或计时后补做因子缩短数字。

guard等待heavy锁单列`lock_wait_s`，不属于计算性能；包括排队和guard最终收尾、证据SHA回验的总交付时长另列`ready_wall_s`。guard最终记录只能在业务进程结束后生成，不能假装在业务计时内已有最终guard。两种时钟均保存原始monotonic时间及边界说明。

全期收益标签查询、601日评估和HTML/Notebook图表不在单日因子计算300秒范围，分别计时；如一个运行模式包含它们，必须同时报告该模式总墙钟，不能把其中factor子阶段当成整个任务时长。旧`run_open5m_single_day_benchmark.py`及`build_open5m_performance_result.py`的600秒总门/300秒panel_labels门、旧open3m响应验收均不能直接复用为本门。

工程验收建议如下；这些是本PLAN提出的性能验证配置，尚未实际执行，不是额外研究参数授权：

| 条件 | 建议配置 |
|---|---|
| 主基准日 | 2026-04-22：已有完整九参数基准，可对照输入体量；首次执行先核对正式universe，不固定抄2889只 |
| 压力日 | 按已有真实事件量/候选量/组件规模选择一日并在运行前冻结；优先核对2026-01-13是否确为重日，未核实前不声称最重 |
| 重复 | 每个验收日同revision至少3次独立完整运行；分别全部≤300秒，报告min/median/max。仅一个典型日通过只能称该日通过 |
| 缓存 | 每次新业务进程与新output/scratch；`cold_process`不冒称OS页缓存冷。首轮含JIT新编译，后续允许正常持久JIT缓存但必须标记；首轮超时不得以热轮替代 |
| 资源初值 | extract16、compute16、queue64、parser每流2、worker内部1线程、materialized_day_limit1、单日运行；核对实际CPU配额和线程总量后写入配置 |
| 硬保护 | memory-max固定100G、heavy_task锁、watchdog idle建议600秒、check30秒；不以增内存或缩universe过门 |
| 比较方法 | 旧/新同日期、universe、输入身份、冻结合同和资源；保存comparison JSON。顺序运行受数据库与缓存影响，称观察性比较 |

阶段预算只用于定位，初始可设查询/解析60秒、共享回放60秒、候选及全局匹配90秒、其余评分/聚合45秒、写盘验收/启动45秒，总300秒。它不是测量，也不是各阶段已获保证的上限。重叠阶段不能简单相加，记录关键路径和worker CPU总量。

超过300秒但正确完成时保存`business_correctness_passed=true`、`performance_passed=false`，继续分析；300秒不是杀进程时限。OOM、watchdog、非零业务退出或长期CPU/进度/IO均无变化才调查运行失败。若已经确认算法/数据服务下限使目标无法达成，保留最佳正确版本和证据，明确差额与可选工程改变，不伪造通过。

## 3. 实施任务与检查点

所有任务在本地修改、运行适当测试、按任务范围commit/push。一次只修改一个可解释的行为或热点；先写有独立预期的边界测试，再实现和跑针对性测试。不要为纯文档编辑重复整套重计算。以下新增文件/CLI均是**计划接口**，在对应任务完成前不能当作已有命令启动服务器。

### Task 1：冻结合同、参数血缘和发布清单

**文件：** 新建`decisions/2026-09-07-old-factor-bank-contract.md`、`因子/algobench/configs/formal_old_factor_bank_open5m_v2.yaml`、`A/formal_factor_bank_contract.py`、`T/test_formal_factor_bank_contract.py`；修改`PLAN/factor_preregister.yaml`的相关规格，参考`A/formal_preregister_loader.py`与`A/formal_parameter_semantics.py`。

1. 将C01—C11拆成决定/工程定义/解释三类；记录批准的单位、图节点、tie、liquidity边界、variance门、p35门及local-best顺序。未解决项保持`pending`，loader拒绝生产发布。
2. 为每个参数记录来源日期、sample unit、正值过滤、股票日/日期权重、单位、fallback、schema、代码与bundle哈希，生成有向依赖图。
3. 写失败测试：`_tick`字段实际raw单位、200日被声明601日、缺层映射、缺p35门、错误引用旧bundle必须拒绝。有效200日授权不触发扩日请求。
4. 实现参数适用性和registry闭包校验。生成确定排序的scorer签名/方向/值域/coverage/分母/依赖清单；验证63与29R及42新增列，完整面板列数从展开结果得出。
5. 运行`python -m pytest 因子/algobench/tests/test_formal_factor_bank_contract.py -q`，要求全部通过；只提交上述本任务路径。

### Task 2：建立共享价格、观察网格和事件身份

**文件：** 修改`A/formal_price_units.py`、`A/formal_contexts.py`、`A/formal_impacts.py`、`A/formal_event_replay.py`；新建`A/formal_open5m_observation.py`、`T/test_formal_open5m_observation.py`。

1. 写跨价格单位不变、1秒staleness含边界、缺失段不桥接、同毫秒不同seq、09:30首可信baseline、09:35右开和零变动路径的独立fixtures。
2. 实现统一的原始价格→quote tick转换与微价格连续量；保留`raw_units_per_tick`，微价格允许分数tick，不能套用要求整tick价格的转换器。
3. 构造固定1秒网格及相邻收益mask，r用`Δμ/[tick×max(S,1)]`；固定S锚取自最终合同。32项必须连续有效，不能dropna后拼接。
4. 保留event ID/seq和同一真实事件的pre/post映射，poststate只服务已发生事件，不使未来状态进入先行事件。第27节初始化与其他任务盘前上下文隔离。
5. 跑`python -m pytest 因子/algobench/tests/test_formal_open5m_observation.py 因子/algobench/tests/test_formal_contexts.py -q`；通过后提交。

### Task 3：修复九参数依赖，最大限度复用已验证支持

**文件：** 修改`A/formal_structural_calibration.py`、`A/formal_real_data_calibration.py`、`scripts/run_open5m_real_data_calibration.py`、`scripts/run_open5m_selected_date_calibration.py`、`scripts/build_open5m_selected_date_calibration_result.py`、`T/test_formal_structural_calibration.py`；新建`T/test_formal_structural_calibration_lineage.py`。

1. 先建`reuse_decision.json`规则：逐支持集核对schema、公式、单位、日期/universe、输入收据和上游参数。给出reuse/remerge/recollect及理由，不能笼统作废200个日包。
2. lambda_RV共用Task2网格/r/mask；构造相同Δμ不同spread、长缺失与完整32项反例，证明修正口径；禁止把旧lambda乘一个常数当修复。
3. p03 collector与最终scorer共用`argmax(ShockStrength×K)`、tie、min-depth和资格mask，支持较近小冲击胜过远处大drop的fixture；正样本入样条件按Task1。
4. F40实现阶段receipt：原始gap→episode→首合法后继anchor（不预受待估cap截断）→gates→W→lambda→匹配→路径尺度。执行规定两轮，并记录每轮的上游参数哈希、候选/匹配指纹和样本数。不得用同一supports二次merge充当重提取。
5. f16、f31、lambda42逐项检查价格单位、local-best签名、暴露条件、路径和权重；f85/z12检查冻结层映射及两侧fallback。任何上游变化只使受影响支持失效。
6. 跑`python -m pytest 因子/algobench/tests/test_formal_structural_calibration.py 因子/algobench/tests/test_formal_structural_calibration_lineage.py -q`；测试需证明缺第二轮receipt无法冻结、已验证无依赖支持可复用、变更r口径旧支持被拒绝。
7. 本地commit/push后按第5节部署；只对确需重采且已经获准的200日运行guard任务。长批先经过代表日正确性检查。重采输出另建RUN_ROOT，不覆盖历史bundle；输出`parameter_conformance.json`后才能给Task4—8生产评分使用。

### Task 4：生命周期、配对与简单路径scorer

**文件：** 修改`A/formal_scorers.py`、`A/formal_lifecycle.py`、`A/formal_pair_stream.py`、`A/formal_pair_reducers.py`、`A/formal_chains.py`、`T/test_formal_scorers.py`、`T/test_formal_chain_scorers.py`。

1. 按idea2—16写增量撤单、部分成交后撤单、多个fill锚、Hθ右截尾、cancel-first/replace-first和3.11秒边界fixtures。
2. 实现f03—f07的增量和核接入，f10/f12区分cancelled/residual；f16四分量使用正确队列时点与价格单位；f13—f15/f19只改允许的通用核依赖。
3. 简单路径检查有向入/出度、唯一首尾、edges=nodes−1及严格正时间；拒绝分支/环。计算f30几何质量及f31瓶颈门，不把无向组件当路径。
4. 检查共同有效输入下f05≤f03、f06≤f05、f31≤f30，分拆一次撤单为等量增量的预期按时间/剩余量语义分别判断，不能假定所有scorer均分拆不变。
5. 跑`python -m pytest 因子/algobench/tests/test_formal_scorers.py 因子/algobench/tests/test_formal_chain_scorers.py -q`；提交通过的实现。

### Task 5：F40与旧F42的精确全局匹配

**文件：** 修改`A/formal_structural_calibration.py`、`A/formal_scorers.py`、`A/formal_response_engine.py`；新建`A/formal_exact_matching.py`、`T/test_formal_exact_matching.py`；修改`T/test_formal_response_scorers.py`。

1. 从已通过验证的匹配内核提取共享API，先保留小图穷举reference：最大化净权重、允许未匹配、按Task1精确破同分。用贪心失败2×2图、零净值、极近权重、重排/batch变化和同单多episode反例核对。
2. F40使用被动成交episode消耗量，完整候选边不TopK截断；依据批准的节点/路径合同求匹配并回写订单，同时保存必要edge-level匹配表。
3. F42严格检查旧单先存活、单边BBO、动作锚、自触发排除及replacement唯一性；node key需真实覆盖该约束。按同一lambda42校准身份评分own/opp。
4. 按互不相连组件和订单侧分解；证明子问题独立后可并行。小图dense、大图sparse的选择只影响执行，不改变边集合和最优目标；任何bounds剪枝必须能证明不丢最优解，保留exact fallback。
5. 跑`python -m pytest 因子/algobench/tests/test_formal_exact_matching.py 因子/algobench/tests/test_formal_response_scorers.py -q`；保存匹配ID完全一致、目标值误差及组件长尾统计后提交。

### Task 6：21新增响应模板与五个动作函数

**文件：** 修改`A/formal_response_templates.py`、`A/formal_response_engine.py`、`A/formal_impacts.py`、`A/formal_scorers.py`、`T/test_formal_response_templates.py`、`T/test_formal_response_engine.py`。

1. 盘点已有`ResponseTemplateSpec`、公开动作函数和adapter，复用可验证代码；不因名字存在就认定已执行最终合同，也不另写21套scorer。
2. 共享纯函数实现price/shrink/queue/marketability/pair_quality；旧U单价格冻结在提交前，marketability用动作前共同BBO，M单适用分支先判型。错误/缺失不补0。
3. 将19 eventmatch、2 targetrepair声明式登记；candidate共享10% best-of门与专属residual门、local-best顺序按Task1，事件→动作及撤单↔新单的两个3.11秒门分别记录。
4. 逐谓词构造单边/双边BBO、旧单队前量增加、tradeflow非成交事件离窗、OFI深度归一化、完整prior32和一tick微价格变动fixture；语义归因按批准合同。
5. target repair以事件前偏移构造目标、动作前当前BBO重算目标、改变量≥tick；多次行情变化、无repair、M价格不可用与U冻结价要有明确答案。
6. 所有适用通道均观察才取max；分别存通道分布、winner/tie/gap和买卖分层；retreat按action kind唯一归属旧单或新单。
7. 跑`python -m pytest 因子/algobench/tests/test_formal_response_templates.py 因子/algobench/tests/test_formal_response_engine.py -q`；42方向列完整且输入重排一致后提交。

### Task 7：L3/L4/L5与raw nested max

**文件：** 修改`A/formal_contexts.py`、`A/formal_aggregation.py`、`A/formal_proxy_bank.py`、`A/formal_consensus.py`、`A/formal_scorers.py`、`T/test_formal_contexts.py`、`T/test_formal_window_contexts.py`、`T/test_formal_layer2_scorers.py`；新建`T/test_formal_raw_nested_max.py`。

1. L3七项实现signed/magnitude、有效价marketability、前置压力和相对/绝对深度，按合同单独输出coverage；正负边界以及M/U/L分支独立验证。
2. L4共享Task2网格：signed kurtosis、收缩半方差、分段效率、DD/RU、方向切换、路径能量、短长波动、trade impact、时间加权spread/depth。z06保持；检查全平路径有观测0、高阶矩零方差不可用、低coverage不可发布。
3. p03调用Task3共享冲击选择及恢复输入；p34/p35共同mask、p35发布门、p36双侧份额与无活动(0,0)按不同分母验证。p32/p33的z10/z11/z12依赖一起更新。
4. consensus只取最终63成员raw值，按5/14/15/29族内max、族间次序统计生成f54—f57；NotApplicable→Observed0、Unobservable不参与max、全缺失coverage为假；全部订单仍入共同分母。不得调用CDF/依赖分组/noisy-OR。
5. 检查同族重复不变、跨族复制可改变f55/f56、买卖可加和、范围/NaN/缺失原因、winner canonical tie以及f02/3秒f04的成员排除。
6. 跑`python -m pytest 因子/algobench/tests/test_formal_contexts.py 因子/algobench/tests/test_formal_window_contexts.py 因子/algobench/tests/test_formal_layer2_scorers.py 因子/algobench/tests/test_formal_raw_nested_max.py -q`；提交。

### Task 8：正式路由、依赖闭包与完整性验收

**文件：** 修改`A/formal_engine.py`、`A/formal_panel.py`、`A/formal_preregister_loader.py`、`A/formal_scoring_workspace.py`、`PLAN/factor_preregister.yaml`；新建`scripts/validate_open5m_factor_bank_result.py`、`T/test_open5m_factor_bank_result.py`。

1. 将Task4—7接入实际正式路由，验证运行trace调用的是目标规格；历史scorer函数的存在不能替代路由证据。
2. 用registry生成依赖图及output manifest。删项的活动依赖、投影、Notebook和manifest引用归零，其他保留因子定义不变。共享中间态只构建一次且仅在有消费者时构建。
3. 结果验收逐正式universe计账：有效、确无证据、不可观察、失败分别列明，失败不允许“成功空结果”；无重复股票日、无轻股票完成偏差、无缺失方向列。
4. Validator验证公式/参数身份、预注册列数、值域、三态coverage、common denominator例外、63成员、输出schema及文件哈希，不只比较文件数。
5. 跑`python -m pytest 因子/algobench/tests/test_open5m_factor_bank_result.py 因子/algobench/tests/test_formal_factor_bank_contract.py -q`及受影响的既有正式路由测试，随后提交。

### Task 9：独立300秒运行器、计时与比较JSON

**文件：** 新建`scripts/run_open5m_factor_bank_benchmark.py`、`scripts/build_open5m_factor_bank_result.py`、`scripts/compare_open5m_factor_bank_runs.py`、`因子/algobench/configs/formal_old_factor_bank_single_day_300s_v1.yaml`、`T/test_open5m_factor_bank_benchmark.py`；复用`scripts/run_guarded.py`与`scripts/run_formal_panel.py`设施。

1. 实现下文CLI与`progress.json`，包含date、phase、submitted/completed/failed/universe、events/candidates/components、updated_at和真实进度计数。外层perf_counter覆盖子进程exec至退出，避免import计时漏项。
2. 每阶段记录wall/CPU、输入输出数量、峰值RSS/cgroup、queue wait和worker长尾。记录Doris查询身份、输入行数与事件hash、并发/线程/CPU配额、缓存/JIT状态和I/O设备类型。
3. 输出`BUSINESS_RESULT.json`、`FACTOR_BANK_RESULT.json`、`stage_metrics.parquet`、`universe_accounting.parquet`、`factor_manifest.json`、必要coverage/winner/edge表；所有路径纳入manifest。
4. 比较器检查精确ID/mask/候选漏斗/列签名/输入身份；数值误差容限逐算子预注册。离散选择与阈值跨越不得以allclose通过；浮点近界必须exact fallback。
5. performance与correctness独立布尔值，缺result/非终态/超时/缺universe不可通过。测试包含业务299秒但漏启动开销、resume快跑、仅轻股票完成、mask变化、缺第二轮参数receipt等拒绝情形。
6. 跑`python -m pytest 因子/algobench/tests/test_open5m_factor_bank_benchmark.py 因子/algobench/tests/test_open5m_factor_bank_result.py -q`，再`git diff --check`；通过后commit/push。

### Task 10：真实reference验证和完整单日基线

1. 按第5节部署精确revision；先以真实小/中/重股票canary核对reference与optimized逐值结果。canary只是定位错误，不能替代完整universe验收。
2. 同revision完整主基准日运行optimized，所有正式列与必要telemetry启用，冻结资源，保存基线result及原始计时。
3. 对完整日输出作业务校验；reference若资源允许可整日对照，否则明确逐值reference覆盖范围，使用完整日独立不变量/抽查复算补证，不能写成“完整日reference逐值一致”。
4. 若不正确先修语义；若正确但>300秒，进入Task11。等待heavy锁不另开重任务；任何数据库故障保留输入/退出证据，不改取数口径。

### Task 11：按完整单日证据迭代提速

每轮固定执行：读上一轮阶段/长尾→选一个瓶颈→写必要正确性边界测试→本地改代码/验证/commit/push→精确部署→新RUN_ROOT完整日→业务比较→性能比较。迭代编号、revision与资源写入`comparison.json`，不以局部kernel快了就判整库快了。

| 顺序按实测调整 | 对应源码 | 优化候选与不可改变项 |
|---|---|---|
| 查询/解析占主导 | 正式scheduler/query入口、`A/formal_engine.py` | 时间/列条件下推、order/trade/cancel有界并行、流式Arrow、提取与计算重叠；客户端继续检查窗口/事件hash |
| 回放/重复扫描占主导 | `A/formal_event_replay.py`、`A/formal_contexts.py`、`A/formal_impacts.py` | 一次规范化/排序/回放，order/event索引、紧凑整数ID与数组；滚动统计在线更新，L3/L4底层状态共享 |
| 候选与reducer占主导 | `A/formal_pair_stream.py`、`A/formal_pair_reducers.py`、`A/formal_response_engine.py` | 前置合法gate、searchsorted时间窗、有界批、一次数组投影、按scorer签名共享local-best、融合输出；不收窄3.11秒/10%或添价格硬门 |
| F40/F42长尾占主导 | `A/formal_exact_matching.py`、`A/formal_structural_calibration.py` | 独立组件/侧分解、dense/sparse精确求解、带证明的界与fallback；不TopK/抽边，不用贪心替代全局最优 |
| Python对象开销占主导 | scorers/contexts/aggregation | 去掉每候选DataFrame/groupby/逐行回调，Numba融合；保留数值dtype、tie规则和missing mask |
| IO/启动占主导 | `A/formal_scoring_workspace.py`、benchmark runner | 热progress、spool和Numba缓存放已核验的本地文件系统；持久盘只写必要证据，合并小文件，避免写后回读 |
| 尾部股票/内存占主导 | scheduler、matching、pair stream | 确定有界batch/队列、重股票优先但全部计账；匹配大组件独立剖析；不靠单日并行扩多日期挤内存 |

输出允许不保存全部候选明细，但F40匹配edge表、合同规定的telemetry、resume收据与正确性证据不能省略。精确分位支持可RLE/有序归并，禁止直方图/近似分位。磁盘路径不能仅因叫`/tmp`就视为本地盘，使用`findmnt`核验；tmpfs占用计入cgroup100G。

每轮出现新瓶颈再选下一项。一次可测改动无净收益时不纳入最终实现；报告只描述保留实现及支持结论的比较，不把多项变化全部归因一个优化。

### Task 12：最终重复、压力与发布验收

1. 固定候选最终revision，在Task2定义的缓存条件下分别完成主基准日和压力日的独立重复；同一组不得跨revision拼接通过记录。
2. 每次业务正确、完整universe、guard退出0、OOM/watchdog0，且business≤300秒；comparison保存所有轮次身份和误差，不只保存最佳时间。
3. 非达标日列出实际耗时、阶段和长尾；不删除正确的慢结果。检查launcher/guard/业务进程均退出，scratch orphan=0。
4. 最终性能报告按ISO日期新建于`reports/2026-09/`，包括分阶段wall、CPU核利用、cgroup峰值、事件/候选/组件规模、输入/输出字节、冷/热状态、min/median/max及未验证日期边界。

### Task 13：全期面板、收益与形状评价

**文件：** 复用/修改`A/formal_study.py`、`A/formal_evaluation_specs.py`、`A/formal_label_pipeline.py`及现有形状/分组收益脚本；测试使用相应模块已有测试，并为新的signed域/日期权重增加独立fixture。

1. 仅在合同、参数和单日业务验收通过后生成完整601日面板；先核对原idea与既有任务对该业务阶段的授权范围。不把获准200日定标当作任意新数据任务授权。
2. 按日期原子提交、identity校验resume；保留全部有效日分片，不跨日重复提取与重复验证全历史。修复/提速后仅复用数学与数据身份兼容的结果。
3. 固定10/40组、average ranks、不拆ties、日期等权、raw/excess、配对差与明确NW滞后；对应signed域的100箱形状、全601日、无截尾和coverage分层全部生成。
4. 输出按机制族/方向的winner、代数支配、候选度数、coverage、活动度/价差/深度条件诊断；不得恢复ctrl因子、随机null、CDF或noisy-OR来美化结果。
5. 标记回顾性参数使用；未来时间外验证或滚动重定标实验另列批准合同。没有做的交易成本/延迟/身份真值验证如实列出。

## 4. 与用户提速记录的对应

| 记录绝对路径 | 采用的原则 |
|---|---|
| `D:\MG\！Internship\BUILD\汇报\content\daily\2026-07-22.md` | 数据源裁剪、一次共享回放、列式候选、在线归约、按需依赖、全市场完整对账 |
| `D:\MG\！Internship\BUILD\汇报\content\daily\2026-07-29.md` | 合法gate前置、Response全链数组化、shared projection、local spool、最重股票长尾 |
| `D:\MG\！Internship\BUILD\汇报\content\daily\2026-08-06.md` | 冻结参数score-only、消除每股票训练、热写入/缓存离开FUSE、全日墙钟验证微优化 |
| `D:\MG\！Internship\BUILD\汇报\content\daily\2026-09-02.md` | 查询/计算重叠、共享中间结果、CPU预算内有界并行、阶段计时与小产物 |
| `D:\MG\！Internship\BUILD\汇报\content\daily\2026-09-03.md` | 九参数内核的精确组件匹配、融合统计、有界队列与精确supports；不把其115.892秒当全库速度 |

9月3日重复引用按同一份记录处理。9月2日预筛选的盘前初始化、任务特有GPU统计及删减研究范围不直接复制到本任务。参考报告内的测量不是本PLAN新测量。

## 5. 公司服务器执行规程

本节是Task9接口完成后的命令模板，不在本次PLAN交付中执行。所有代码、测试、commit/push只在本地原仓库完成；若创建额外worktree，任务结束合入main并删除本任务worktree。原有用户修改不得reset/clean/stash/覆盖或一并提交。

### 5.1 本地记录和部署前提

```powershell
Set-Location -LiteralPath 'D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research'
git rev-parse HEAD
git branch --show-current
git status --short
# 先完成任务范围的修改与测试；git add 逐项列出本任务文件。
git diff --check
git commit -m 'Implement validated Open5m factor bank'
git push origin main
if ($LASTEXITCODE -ne 0) { throw 'Push failed; stop deployment' }
$expectedRevision = (git rev-parse HEAD).Trim()
```

上面commit前需确实已精准暂存本任务文件；不是可跳过修改/测试的整段一键命令。记录`EXPECTED_REVISION`为上述完整40位值。

```powershell
$remotePreflight = @'
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
git ls-remote --exit-code origin refs/heads/main
git status --short
test -z "$(git status --porcelain=v1)"
pgrep -af 'run_guarded.py|run_formal_panel|run_open5m_factor_bank_benchmark|run_open5m_selected_date_calibration' || true
# End of remote script.
'@
$remotePreflight | ssh sirui-server bash -s
if ($LASTEXITCODE -ne 0) { throw 'Server preflight failed; stop' }
```

认证失败、checkout不clean立即停止，不用scp、bundle或手工源码复制绕过。有重任务先辨认是否冲突，等待heavy锁；不终止其他任务。部署也应避开正在从该checkout运行的重任务，以免运行中混用源码。

```powershell
$remoteDeploy = @'
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
git fetch --prune origin
git switch main
git pull --ff-only origin main
test "$(git rev-parse HEAD)" = "__EXPECTED_REVISION__"
test -z "$(git status --porcelain=v1)"
source scripts/server-env.sh
nproc
free -h
df -h /home/wenjie/hdd-store/outputs/sirui /home/wenjie/hdd-store/scratch/sirui
findmnt -T /home/wenjie/hdd-store/scratch/sirui
findmnt -T /tmp
# End of remote script.
'@
$remoteDeploy.Replace('__EXPECTED_REVISION__', $expectedRevision) | ssh sirui-server bash -s
if ($LASTEXITCODE -ne 0) { throw 'Exact revision deployment failed; stop' }
```

禁止把包含Bash `$变量`、`$!`、`$(...)`的脚本放在PowerShell双引号。保留here-string末尾的注释行，使PowerShell管道可能追加的CR不附着在最后一条业务命令上。若使用Bash heredoc生成launcher，先确保远程输入的换行是LF，且结束标记后另有注释行；不要让CR使结束标记失效。

### 5.2 launcher与输出接口

下面Bash内容在本地写入部署命令的单引号here-string，再通过SSH执行。替换revision、run ID、日期和配置应来自已冻结manifest；先验证目标不存在。创建运行launcher是运行工件，不是修改服务器源码。

```bash
set -euo pipefail
RUN_ID='open5m-factor-bank-20260422-<shortrev>-r01'
RUN_ROOT="/home/wenjie/hdd-store/outputs/sirui/factor-bank-benchmarks/$RUN_ID"
SCRATCH_ROOT="/home/wenjie/hdd-store/scratch/sirui/$RUN_ID"
test ! -e "$RUN_ROOT"
test ! -e "$SCRATCH_ROOT"
mkdir -p "$RUN_ROOT" "$SCRATCH_ROOT"
# 将下面launcher正文写入 "$RUN_ROOT/launcher.sh"，并保存运行manifest。
nohup bash "$RUN_ROOT/launcher.sh" > "$RUN_ROOT/launcher.log" 2>&1 < /dev/null &
printf '%s\n' "$!" > "$RUN_ROOT/launcher.pid"
cat "$RUN_ROOT/launcher.pid"
```

launcher正文模板：

```bash
#!/usr/bin/env bash
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
source scripts/server-env.sh
EXPECTED_REVISION='<full-40-character-revision>'
RUN_ROOT='/home/wenjie/hdd-store/outputs/sirui/factor-bank-benchmarks/<RUN_ID>'
SCRATCH_ROOT='/home/wenjie/hdd-store/scratch/sirui/<RUN_ID>'
test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain=v1)"
set +e
python scripts/run_guarded.py \
  --name '<RUN_ID>' \
  --memory-max 100G \
  --manifest-out "$RUN_ROOT/guard_manifest.json" \
  --log "$RUN_ROOT/formal.log" \
  --lock-name heavy_task \
  --watchdog-timeout 600 \
  --watchdog-check-interval 30 \
  --watchdog-path "$RUN_ROOT/progress.json" \
  --watchdog-cpu-progress \
  -- python scripts/run_open5m_factor_bank_benchmark.py \
       --date 2026-04-22 \
       --config '因子/algobench/configs/formal_old_factor_bank_single_day_300s_v1.yaml' \
       --expected-revision "$EXPECTED_REVISION" \
       --output-root "$RUN_ROOT" \
       --scratch-root "$SCRATCH_ROOT" \
       --execution-mode optimized
guard_exit=$?
set -e
printf '%s\n' "$guard_exit" > "$RUN_ROOT/guard.exit_code"
python scripts/build_open5m_factor_bank_result.py \
  --run-root "$RUN_ROOT" --guard-exit-code "$guard_exit"
exit "$guard_exit"
```

Task9须实现结果构建器：即使业务失败也生成明确失败JSON，读guard真实状态与业务文件，不把guard exit0单独当业务正确。benchmark从config读取Task1批准的registry/bundle及资源，不能自动训练参数。性能失败与进程失败分开记录。

启动后立即报告实际PID、RUN_ROOT、output、scratch、launcher/formal log、guard manifest、`FACTOR_BANK_RESULT.json`预期路径和业务revision。只启动不算完成。

### 5.3 监控、验收和证据

运行中每30—50秒发起短SSH，查PID树、CPU/RSS、formal log末尾、guard和`progress.json`真实计数。长匹配/排序阶段日志不变时结合cgroup累计CPU和I/O判断，不能把安静等同失败。不得每次启动新监控任务或并行重跑。

完成后检查：result全部实际合同门、guard exit/OOM/watchdog、峰值内存、完整universe、输出文件、scratch orphan；launcher、guard与业务均退出。多模式/多轮比较输出路径固定为该轮`comparison.json`，包含双方revision/date/universe/resources/输入身份和观测计时。

证据哈希在文件中保存，最终guard/result生成后执行：

```bash
EVIDENCE_FILES=(
  "$RUN_ROOT/launcher.sh"
  "$RUN_ROOT/guard_manifest.json"
  "$RUN_ROOT/FACTOR_BANK_RESULT.json"
  "$RUN_ROOT/factor_manifest.json"
)
if test -f "$RUN_ROOT/comparison.json"; then
  EVIDENCE_FILES+=("$RUN_ROOT/comparison.json")
fi
if test -f "$RUN_ROOT/evidence.tar.gz"; then
  EVIDENCE_FILES+=("$RUN_ROOT/evidence.tar.gz")
fi
mkdir -p "$RUN_ROOT/evidence"
for f in "${EVIDENCE_FILES[@]}"; do test -f "$f"; done
sha256sum "${EVIDENCE_FILES[@]}" > "$RUN_ROOT/evidence/SHA256SUMS"
sha256sum --check "$RUN_ROOT/evidence/SHA256SUMS"
```

factor_manifest还需覆盖具体业务文件的内容哈希。SHA只证明文件完整，不能替代逐值/不变量/业务验收。`formal-results`仅在验收后创建易读符号链接，真实结果始终写output下独立RUN_ROOT。

清理仅限本任务经绝对路径检查的已发布日暂存、已失效worker缓存和不再需要的孤儿；先证明没有活进程/receipt消费者。保留output、scratch比较结果、launcher、日志、guard、result和SHA256SUMS；失败结果也不为让目录好看而删除。历史源码归档`/home/wenjie/src/sirui-quant-research-archive-open3m-derived-20260806`只读审计，禁止运行新任务。

## 6. 最终交付清单

1. 合同决定与关闭证据、最终registry/参数血缘、复用/重采清单、代码/测试和本地commit/push。
2. 每轮完整日result、guard、comparison、原始阶段指标及SHA文件；最终重复/压力结果，不能只交最快一次。
3. 分开汇报：业务运行revision、当前服务器HEAD、当前本地HEAD；正确性证据与实测性能；未执行/证据不足项；任何机械外推；未经人工批准的默认值；全部结果路径。
4. 最后检查服务器clean且仍为业务revision；本地原有无关修改哈希不变；本任务worktree若有已合main并清除；后台重任务均退出。
5. 若尚有研究决定未关闭、参数不符合新公式或整日超过300秒，清楚标记具体未通过项。不得将历史九参数任务完成写成完整新因子库已完成。
