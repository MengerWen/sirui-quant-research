# 沪市 G1 三值判定与270列实施计划

**目标：** 保留 G1 v1，登记 v2；按公开观测及市场规则判定纯成交订单资格，复用正式评分、匹配、建链及归约，计算2026-06-30深市定义差。

**执行：** 当前会话顺序完成 W1–W4，使用主工作目录 main。Codex运行记录已核对为 `gpt-6.1-sol / xhigh`。不启动其他模型调用或子代理。使用 writing-plans、Code、brainstorming 的需求核对及验证步骤；用户已经明确授权实施，不另设计划审批或 worktree。

## 输入、输出与限制

- 输入复用已认证三表、日限价表、R19参数、原始冻结面板及上一轮50股名单；不新增Doris查询。
- 可见订单进场为首次公开成交或A；Qv为成交量加已发布余量。排除Z/R，有A按L及挂单价处理。纯成交原始限价和类型保持未知。
- G0的80列保持既有定义。G1有276列，其中6列停用，活跃270列包含114个成员投影、152个上层列及dm09/dm10双方向4列。上层154列的名义数包含停用的f91双方向。
- 只在wenjie计算，经run_guarded.py、16核/100G，wangly只读核对版本。既有冻结面板只读，不写生产目录。
- 已完成检验出现真值矛盾、退化/扰动逐位不一致、Linux相关失败集合扩大、新查询需求、v1/v2合计全日外推超过3600秒时停止并报告。新代码异常、接入错误及模式不匹配自行修复后继续；修复若需改变冻结公式、参数或深市默认路径行为则先报告。

## 函数级复用评核

|入口|已核对的契约、测试及成本|决定|
|---|---|---|
|sse_original_order_rules.feasible_set / price_bounds|整数tick、市场独立类型、笼子和日界限、潜在数量；test_sse_original_order_rules覆盖；缺创业板上限|扩展公共数量规则；删除legal_price_scenarios重复补过滤|
|visible_order_flow.szse_visible_tables / szse_initial_processing|原生初始块、Z/R、A余量、公开盘口上下文；真实守恒及50股已认证；完整日分类/计算证据见G0报告|复用；三值模块仅读公开上下文，真值核对独立读取原始属性|
|visible_factor_contract.legal_price_scenarios|两个合法类型/价格端点，固定可见数量，端点SHA；G0样本257935纯成交单|复用共同可行集，测试创业板边界|
|formal_pairing._evaluate_candidate_gates_vectorized / score_candidate_components|数量门、普通限价距离门、市价/确定可成交分支；special分支价格相似度等于marketability|候选过滤必须先于local-best；纯成交不能为幅度项提供价格|
|formal_scorers.build_pair_stream_transform / build_formal_scorer_registry|f19复用时间/数量边质量、marketability及成交速度；f14/f15等读取连续价差；f16读取队列幅度|保留原核，按分支限制资格；不得以成交价计算委托价差|
|formal_chains.build_order_chains / formal_simple_paths|重建匹配图、路径、严格时序及链归约|复用合法候选图，禁止删旧赢家替代重算|
|formal_response_templates.build_response_action_table / score_response_factor_bank|chase/retreat读连续价差，active分支读marketability gain，targetrepair读目标距离|分别限制幅度、类型及可判定条件；保留ownership与事件窗|
|depth_match_panel.project_depth_match_events / depth_match_factors.aggregate_depth_match|两档公开盘口、初始主动执行、主动撤余及分母N；需要Numba投影|复用；dm09用实际两档执行证明R2，dm10只允许已发布A余量及保留C，新增入口只替换公开资格字段|
|formal_proxy_bank.build_formal_proxy_bank / reduce_source_projections|63成员四族、union、上层列及原分母；长轴逐位测试已通过|复用原归约，不另写评分引擎|
|audit_visible_factor_dependencies.reference_values / save_receipt / error_summary|原冻结值只读；误差abs(v-o)/max(abs(o),s)，s为原当日有限绝对值中位数、零时正绝对值中位数、全零1|复用来源核验、摘要、位模式比较|

现有G0全日：读取18.27秒，计算133.05秒，16进程平均15.50核；50股含000725尾部77.66秒。G1包含候选匹配/F40/响应，不能以G0吞吐代替G1计时。先测小样本各阶段，再估算全日；有足够独立任务时比较4/8/16进程，核对结果身份。

## W1 定义与规则

1. 公共可行集应用主板100万、创业板限价30万/市价15万的上限；验证上下边界、纯成交大单仅剩L、空集及既有沪市规则。
2. 为57成员和dm09/dm10列出条件、下界/幅度/类型分类、量词及来源函数。市价没有原始限价；类型分支先确定该条件对市价的原有语义，不能把保护价当限价。
3. 每列v2绑定冻结参数、候选条件及公开状态，SHA-256登记；v1文件不变。连续幅度只用A。无纯成交等特殊输入时保持原评分公式，不能将A订单的原软marketability改成执行指示。
4. 核对覆盖、SHA、v1字节身份后独立提交推送。

## W2 实现与合成验收

依次接入成员候选、union、114基础投影、152活跃上层投影、dm09/dm10；逐成员汇总确定成立/确定不成立/无法确定。复用原核及归约，未知分支贡献0并计数，未知数据资格与条件不确定分别登记。

合成测试覆盖三种判定、市场类型差异、相等及不相等价界、区间跨阈值、整笔分支的类型语义；退化输入逐位比较57成员与上层列。Windows经scripts/run_windows_pytest.py，Linux经guard；不修改tests/test_formal_engine.py，核对其既有失败集合。

## W3 单日验证

先核对50股公开规则可行集与真实L价格/类型不矛盾，再做合成退化、50股270列端点逐位检验和逐条件真值核对。小样本分阶段计时，合计外推低于1小时才扩至全日。逐列记录v1/v2相对冻结原值的受影响比例、p99、最大值/股票、缺失变化及找回量；G0深度列拆Z、R和A按L三个来源，说明交互及拆分顺序。

## W4 交付、保存与版本

输出factor-decisions-v4 CSV、清单报告、decisions规则补充及现有决定更新。各项通过必要检查后分别提交推送，提交前列暂存文件，用pathspec；核对GitHub目标祖先关系，再同步wenjie。不得夹带其他任务的未提交文件。

服务器只写小型压缩股票日结果和计数摘要、运行日志、guard及身份收据；不保存逐订单判定、候选边或匹配明细。单次结果上限5MiB，全部本任务保留预算40MiB；内存处理逐股数据，用完释放。系统盘额外峰值20MiB，S3额外峰值80MiB（含写入回读双份），热暂存上限256MiB及内存按100G guard统一预算。已有输入、共享Numba环境不复制、不清理。无全期新增量：仅本任务单日。

输出读取方为v4登记器及本任务验收；完成后保留压缩充分汇总、来源SHA、测试与guard收据，可重新归约并复核结论，不能从摘要还原逐订单/逐候选。任务完成时核对实际占用和临时目录。启动前核对当次配额、指定前缀存储和其他运行预算；不以S3FS df推断桶剩余。

## 初始状态

本地主目录main存在其他任务未提交修改，包括formal_engine.py、formal_proxy_bank.py和ML文件；本任务不提交这些既有修改。2026-10-16只读核对：wenjie为821a4ada，工作区清洁；wangly为89228db0，main清洁。后续状态以当次核验为准。

## 验收状态

W1登记完成，规则、布尔原语和候选接入分别发布。业务版本28c7e45c的Linux相关46项测试通过，Windows13项既有失败集合不变。50股257935纯成交单的规则/布尔预检矛盾0，仅为原语预检。

2026-10-17：模式修复完整引擎回归通过。Windows默认引擎13项既有失败集合不变；Linux修复前后11项既有失败集合不变，46项默认引擎测试及48项本任务相关测试通过。冻结退化已比较57成员逐订单分数/可观测标记和266列，全部逐位一致；dm09/dm10的4项Linux测试通过。证据位于reports/2026-10/2026-10-17-sse-g1-mode-fix-evidence/。

W2验收继续进行。内存候选源通过既有store评分及归约入口执行，配置stream只控制原有在线候选源；不改变深市默认路径。完整run_stock_day回归覆盖纯成交与无纯成交输入，并与store配置逐位比较。冻结退化比较通过后，依次接入dm09/dm10、逐成员计数与真值、50股扰动、分阶段计时及全日定义差。策略构造单独计时。

本任务没有创建公司逐订单或候选/匹配明细文件，停止后无业务进程；指定S3结果及规范guard正文共47936逻辑字节，输入和共享环境保留。最终清单提交后仅同步wenjie并核对版本，wangly只读核对。
