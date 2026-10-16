# G1可见口径提速与270列验收实施记录

执行窗口为2026-10-17 01:13:16至11:13:16 Asia/Shanghai，上限约10小时。任务使用2026-06-30认证深市三表、既有价格参考、冻结R19和原50股样本。main主目录实施，独立完整改动分别提交、推送；服务器仅wenjie，经run_guarded.py限制16核、100G、原生库单线程。未新增Doris查询、子代理、全历史、冻结面板重算或沪市生产。wangly仅只读核对版本。

## 函数级复用

|需求|复用入口及实现边界|验收|
|---|---|---|
|认证输入与正式执行|visible_g1_audit_common.prepare/evaluate、benchmark_visible_g1._cached_engine、既有frozen gate与F40资源；选择optimized、stream、fused|输入SHA、编译运行环境及冻结参数身份逐次核对|
|响应批执行|formal_response_engine.ResponseBatchEvaluator、原ResponseKernelSignature/PairScoreSignature；公开资格先过滤，原local-best与精确匹配继续使用|13层57成员、270列、计数逐位相同|
|候选资格|VisibleCandidatePolicy每纯成交订单构造一次合法集和证书，排序索引批取证书；保留重复边、行序及出现次数语义|标量/数组合成对照与13层逐位通过|
|非响应列式派生|build_pair_stream_array_transform、ScoredPairArrays；参考变换保留作对照|六类局部变换、13层及冻结退化通过|
|公开资格域在线归约|PairReductionPlan、PairReducerSink、ReducedPairCandidateSource；仅按A和三值资格分域并提前筛选|13层57评分/observable/轴SHA、270列和计数逐位相同|
|深度可见归约|project_depth_match_events、aggregate_depth_match；visible_depth_values只提供dm09/dm10公开R2/B1定义|270列联合退化、全市场真值及来源终值核对|
|F63尺度审计|build_order_context_matrix、build_scale_audit；两种尺度复用相同公开A资格元数据，评分values/coverage不变|V/X×v1/v2四回归、13层及默认失败集合对照|
|真值与扰动|MemberTruthAudit复用feasible_set、decide/native_truth；legal_price_scenarios；不另写评分核|逐成员59项真值、两组合法隐藏赋值比较|
|Z/R/A来源|szse_visible_tables.classifications、evaluate、原深度投影/归约；旧Z探针不能独立切换R和A，source_tables只构造八种输入|六顺序Shapley分摊交互；基准残差、公开进场残差和缺失变化单列|
|交付汇总|reference_values、G0 error_summary、标准csv；保留股票前导零、SHA和未测空字段|270定义SHA、同股恢复、空幅度、CSV与证据范围检查|
|日志和存储|save_receipt、cleanup_calibration_storage.checked_stat/digest/no_references|旧清理器限定其他研究目录；本任务只清理明确列出的合成测试暂存，保护输入和业务结果|

## 验收清单

- 阶段一：301630、002001、002712分别运行original/v1/v2，9组成员和阶段计时；301630函数剖析确认参考响应扫描为主要超线性热点。13层订单/候选/耗时图及数值已保存。
- 执行优化：响应批处理、批资格索引、列式派生、公开资格域在线归约均通过13层57成员逐订单评分和可观测标记SHA、270列位模式及既有三值计数对照。基准科学模块与ef5ae7fe一致。
- 4/8/16进程：16层全部跑完，含300005、000756、000725；三组270列逐位一致。16进程单日v2保守外推3210.23秒，达一小时目标。
- 270列联合冻结退化：通过，包含dm09/dm10。
- 50股扰动：通过，270列及57成员、计数逐位一致；真实执行来源和恢复身份逐股保留。
- 全市场v2：2887股完成，59项逐成员真值矛盾0，guard端到端882.59秒；未启用约300股退路。
- 50股v1：270列全部完成，计算250.45秒；57成员纯成交正分合计为0。
- 深度来源：2887股、20列完成八组合，计算492.42秒。
- G1来源：50股、270列完成八组合，计算1519.98秒。
- Linux最新相关测试：116项通过，test_formal_engine.py既有11项失败名称集合相同；Windows对应已验收13项既有失败集合不变。该测试文件未修改。

## 判定和计数

确定性证明覆盖本市场合法原始属性的全部赋值，端点扰动不替代证明。具体价差、距离和队列幅度只用A。资格先于原local-best、精确匹配和建链执行；策略为空时保持深市默认行为。v1使用登记的I(E>0)，v2的A分支保留冻结连续marketability，因此同股恢复比例包含纯成交参与和A可成交性两项变化。

成员条件、公开资格、候选出现次数和正分订单数分别登记。上层列使用union57审计摘要时写明范围；dm09/dm10未测逐单正分摘要保留空值。未知公开盘口单列为数据质量原因。只保留股票日汇总及逐订单数组的SHA，不保存逐订单判定、候选或匹配明细。

## 存储和恢复

结果根为/home/wenjie/hdd-store/outputs/sirui/sse-visible-g1-overnight-20261017。保留预算64MiB，回读及重试峰值128MiB；单压缩收据不超过5MiB。输入与共享编译依赖保持原位，系统盘额外预算30MiB，保留至少3GiB余量。S3只核对指定任务前缀，不遍历桶，不以df推断桶余量。

逐股恢复绑定科学源码树、入口脚本SHA、输入/参数、股票/列和验收身份。仅F63规定的五行审计元数据差异，凭13层逐位与270退化证明，允许复用已通过的34股扰动收据；16股另算。源收据SHA、真实commit和旧身份保留，不把复用记为重算。

最终交付按每片最多400股保存270列股票日值和59成员计数。成员字段集中登记，空值不写0；只将有界分片和汇总拉入Git。已结束日志无损gzip，解压SHA与原件一致后移除原日志。合成pytest暂存按明确目录及无进程引用检查清理；原始输入、依赖、股票结果及guard均保留。最终前缀57,667,059 B，低于64MiB；服务器41个合成文件及70个内部别名、本地12个自有暂存目录已清理。本任务无活动scope或遗留timer；业务结果、收据和控制器日志保留至复核，2026-10-23复查。五项版本状态见报告。

## 保守选择

沿用分层外推权重，000725仍代表尾层180股。策略构造在重股约3.5秒，未为非主要热点改写规则构造。八种来源组合沿用同一精确匹配目标，交互按Shapley均分。8列原值全缺失时只报告缺失状态变化，幅度和恢复比例留空。遇到自有代码异常自主修复；实质退化/扰动不一致、真值矛盾、新Doris需求、默认失败集合扩大才停止相应部分，优化无法逐位保持时回退。

完整数据与逐项证据见[验收报告](../reports/2026-10/2026-10-17-sse-g1-overnight.md)。
