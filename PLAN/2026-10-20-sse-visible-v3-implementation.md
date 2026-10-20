# 沪市可见口径 v3 实施与深市验收

执行账户仅 wenjie；日期 2026-06-30；冻结参数沿用 R19；回放固定 native-corrected-v1 / szse-matching-episodes-v3。不得查询 Doris、改深市默认输出、启动沪市生产或定参。dm03/dm04 保持停用。

## 实施顺序

1. 核对认证三表 manifest、分片、参数及回放身份，保存有界预检证据。缺缓存即停止，不取数。
2. 实现独立 sse-visible-v3 注册和公开订单属性投影；回放读取原始输入，因子只读公开投影。响应同时提供 px、act；union A 保留 57 成员。
3. 验证共同原语、响应分支、f91 和原路径隔离；提交前 fetch、快进 main，仅暂存本任务改动。
4. wenjie 快进同步后用 run_guarded.py 验证。30 股票沿用 13 层覆盖，测 4/8/16 进程；外推全日超过 3600 秒即停止并报告热点。
5. 通过速度门才运行全部深市股票，完成遮蔽、两组占位、E2、原定义、union 及 E1/E3/E4/E5 比较。保留原发布资格，输入不合格不得填 0。
6. 生成报告、逐列 CSV 和证据；逐项核对本地提交、GitHub、wenjie 同步与运行状态。wangly 不连接、不改动；其版本仅从当前本地原始运行回执核实，缺证据明确注明。

## 函数级复用评核

|公共入口|现有契约与证据|本次决定|
|---|---|---|
|snapshot.replay.szse.ReplayPlan / 默认 ReplayOptions|原生订单块、Z/R、显示余量、来源身份；10-19 起默认修正回放，原生迁移测试覆盖计划身份|直接复用，不改盘口；公开属性由已分类处理块投影|
|snapshot.replay.visible.szse_visible_tables|Qv、Z/R、A、初始执行；已认证单日三表、守恒及可见变换测试|复用分类依据；因子投影另取修正回放计划的实际显示价，保留来源和发布门|
|FormalFactorEngine / shared_replay / build_lifecycle|生命周期与前态共享回放，fused 模式；既有默认回放测试|只增加显式 v3 policy 钩子，空 policy 行为不变；盘口状态与原生事件不改|
|VisiblePairReducerSink / PairReducerSink|10-17 在线归约与正式批评分；13 层逐订单 57 成员及 270 列逐位对照|保留在线执行；扩展 policy 选择域和公开价格差投影，资格先于 local-best/匹配|
|ResponseBatchEvaluator / encoded_response_actions|经典批评分及 21 模板列式动作；原时间、去自触发、ownership 和匹配|扩展纯执行追价和零队列规则；模板核与经典冻结核分别沿用|
|build_mechanism_evidence / MechanismEvidence|四族逐订单 max，63 成员原身份|v3 另算 57 成员 max，原列与代理仍各自保留；通过显式 policy 传递上层|
|build_order_context_matrix / build_window_states_v2|公开前态、实际成交价格状态；旧 v1/v2 可见上下文测试|扩展实际主动与显示被动分离；f91 只在 v3 新身份开启|
|server_inputs.load_raw / visible_factors.read_receipt|manifest 与分片 SHA 校验，无隐式查询；三表常驻内存|直接复用有界读取，禁用查询入口；不复用旧回放数值|
|run_guarded.py / server-env.sh|16 核、100 GiB、交易冻结、CPU/IO/内存回执；默认环境 COMPLETE 身份|全部服务器计算经既有入口，原生线程各 1，股票级并行|

原 G1 v2 的“所有价格幅度只收 A”不能满足纯执行响应与公开经济配对；v3 因此需要独立 policy。公共候选、匹配、评分和归约不另写一套。未对旧性能数字作修正回放成本承诺；本轮必须实测。

## 空间与生命周期

- 认证三表只读复用（当前目录约 0.57 GB）；不复制或落盘原始逐笔。读入后按股票内存切片，进程 fork 共享，只产生派生结果。
- 临时计算仅用 /tmp/wenjie-sse-visible-v3-20261020，最多 4 GiB；不持久化候选、订单评分或加工回放。
- 持久结果 /home/wenjie/hdd-store/outputs/sirui/sse-visible-v3-20261020：压缩股票日派生向量、分支统计、身份及资源回执，预算 128 MiB；本地报告及摘要预算 16 MiB。证据用于复核定义，不保存标签或模型。
- wenjie 初始个人配额用量 5,864,296/10,000,000 KiB，约余 3.94 GiB；不在系统盘新建大型载荷。启动时重核。S3 可靠实时配额待运行前查验，未知不等于可用；仅做有界任务。
- 验收完成并回读持久结果后，清理本任务无消费者的热暂存，保留认证输入、冻结参数、JIT/默认环境及其他任务材料。报告实际保留字节与未清事项。

## 保守约定

不增加原发布范围；隐藏属性不制造 UNKNOWN。原数学分母、覆盖不足或源异常单独记状态。两个响应版本传到所有依赖 union 的上层列；没有版本依赖的基础构造复用。第 4 类成交价代理不进入 union。新参数未冻结前，本轮只验证定义与实现。

冻结来源使用 wenjie 已有 G1 R19 文件，SHA-256 为 d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc。当前代码已更正 F85/z12 的 estimator 名称，原文件仍保留旧拼写；v3 研究入口只对这个精确文件识别这两个历史名称，再执行其余原有完整校验，不修改文件、数值或默认校验器。旧参数的回放来源不具备当前正式生产准入资格，不能把本轮定义验收当作重新定参或全期生产验收。依据为 2026-10-20-frozen-parameter-replay-compatibility.md 及文件现场哈希。
