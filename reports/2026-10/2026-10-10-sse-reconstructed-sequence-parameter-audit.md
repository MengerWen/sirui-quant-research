# 2026-10-10 沪市候选序号的正式参数核对

序号单位只读核对已完成。正式路径含固定 **1 条通道消息**的端点修正 `max(|Δseq|-1,0)`，它不会随定标改变。该值来自“两个通道序号之间严格间隔的消息数”的距离定义；已核对的 θ、簇门和 F40 门限均有定标来源，没有据此认定存在固定经验序号门限。端点修正属于距离定义，不是定标参数，保持原样；它不构成候选实现的停止条件。Q 为整数消息计数，在两市的端点含义一致。

候选草案保存为 [proposed 决策](../../decisions/2026-10-10-sse-reconstructed-channel-sequence.md)。本清单的 source-receipt 记录核对完成时的状态；后续实现、R10/R10-native 和沪市两日诊断分别记录于各项交付报告。深市源码、结果和入口、v2 封存代码/配置/测试均未修改。原 [v2 合同](2026-10-10-sse-v2-clock-contract.md) 和 [往返报告](2026-10-08-sse-adapter-roundtrip.md) 的历史数值保持原样。

## 核对范围与证据

读取 `AGENTS.md`、`AGENT.md`、`docs/agents/compute-efficiency.md` 后，从 `scripts/run_open5m_raw_bank.py` 进入 `formal_panel`、冻结参数校验、正式 `ScoreParameters` 与 scorers/reducers/response/F40 消费点。源码基准为 `d95c3e8ba58e7d96dc7fbc051bf69e45cf5f7988`。字段、单位和默认值核对使用当前源码；R19 数值只作为已冻结深市实例，不用于沪市参数。

源码哈希、固定常数位置、既有 R1/R9 逐列值和本次查询计数保存于 [source-receipt.json](2026-10-10-sse-reconstructed-sequence-parameter-audit-evidence/source-receipt.json)。本清单记录已核实的消费类别；本项没有执行真实数据验收，不能据此宣称后续候选已通过或不存在其他限制。

## 序号单位量及来源

以下路径均相对 `因子/algobench/src/algobench/`。

|量|单位与来源|正式消费点与结论|
|---|---|---|
|`theta_events`|通道序号距离；正距离股票日中位数、单元当天股票中位数、有效日期中位数，再除 `ln(2)`|`grouped_kernel_calibration.py:168,230`；`formal_grouped_kernel_parameters.py`；v1 冻结六核或 v2 股票日表绑定，不能使用缺失时的默认值作为沪市参数|
|事件核、wall/event 混合核|距离/θ；`exp(-(d/θ)^p)`，混合取平方根|`formal_primitives.py:275,289`、`formal_pairing.py:2115`、`formal_cancel_primitives.py:88`、`formal_scorers.py:6839`；配对、撤单、主动簇、订单链、响应等共享该序号尺度|
|主动簇序号连接门|`theta_events × (-ln(0.01))^(1/p)`；p=1 时倍数约 4.605170186|`formal_chains.py:485,512-520`；0.01 为无量纲核质量界，序号门随 θ 改变|
|撤单重挂 burst 序号连接门|同上|`formal_scorers.py:4489-4495`；stream reducer 对应 `formal_pair_reducers.py:1221-1232,1557-1566`，均随 θ 改变|
|`episode_event_gate` / `f40_episode_event_gap`|被动成交 episode 正序号差的加权 P99，向上取整|`formal_calibration_statistics.py:691-696`；`formal_structural_calibration.py:264-276`；正式 scorer 读取冻结结构组，不使用默认上限|
|`search_event_gate` / `f40_search_event_gap`|episode 至首个合法 anchor 正序号差的加权 P99.9，向上取整|`formal_calibration_statistics.py:703-708`；`formal_f40_candidates.py:25-26,62`；随独立结构定标改变|
|F40 候选成本中的事件距离|原始正序号差/θ，距离定义不额外减 1|`formal_f40_candidates.py:25,41`；消费已绑定六核和冻结 search gate；与排除端点的普通核分别记录|
|响应动作/事件序号距离|响应 pair 可用排除端点距离，event→action 部分核直接用正序号差；各自除 θ|`formal_response_actions.py:45,190`、`formal_response_templates.py:431-434`；不能把这两种距离的字段名当作统一定义|
|`pair_candidate_window_events` / `event_horizon`|可选通道序号门；正式值为 null|`formal_engine.py:971`、`formal_parameter_semantics.py:320-321`；正式候选没有固定正整数序号窗口；墙钟 3.0/3.11 秒按对应冻结合同，不属于序号常数|
|核距离的端点修正|固定 1 条通道消息，`max(|Δseq|-1,0)`|见下表；属于距离定义，保持原样|

`theta_chain_length`、`theta40_L` 是链/路径边数尺度，`group_max_orders=6` 是组内订单数量上限；支持量 50/200/1000 是样本计数；250 ms 是墙钟。它们不是通道序号跨度，不能混入序号常数清单。`theta_activity` 对历史流率积分是另一种距离，不将其等同于原生序号。

## 固定序号常数的位置

|路径|行|数值和含义|
|---|---:|---|
|`formal_primitives.py`|164|`max(abs(second-first)-1,0)`，固定端点修正 1|
|`formal_cancel_primitives.py`|88|`maximum(gap-1.,0.)`，撤单事件核中的同一修正|
|`formal_chains.py`|515|主动首成交间距减 1，再比较 θ 倍数门|
|`formal_pairing.py`|2588、3128|配对序号距离减 1|
|`formal_scorers.py`|6828|混合核序号距离减 1|
|`formal_response_engine.py`|2549|响应核序号距离减 1|
|`formal_bbo_response_features.py`|29|BBO 响应核序号距离减 1|
|`formal_response_engine.py`|6936|上界指数补 `0.5/theta_events`，对应混合核固定减 1 的补偿；不是独立半条消息门限|

对原始差 g 做均匀比例变换后，`max(a·g-1,0)` 一般不等于 `a·max(g-1,0)`。例如 g=2、a=2 时分别为 3 和 2；这是表达式核对，不是 R3 复测，也不改写 R3 已测面板结果。重建序号的结构恢复仍可能保持原距离，但不能在此停止点声称所有变化可由单一 θ 严格吸收。

默认 `theta_events=24785.500802472394` 见 `formal_recovery.py:152` 及 `StructuralCalibrationParameters`；`2**31-1` 的 episode/search 默认门见 `formal_structural_calibration.py:96,98`。已读正式入口会显式传入冻结六核/结构参数：`formal_engine.py:3077`、`formal_scorers.py:1776-1778`；这些默认值不据此认定为正式生效的未定标门限。停止后未为候选增加 fallback 或复用深市参数。

## 已有往返对照与本任务状态

既有结果从原始逐列 CSV 重新汇总；R10 空值表示未运行，不能解释为 0 或失败相关性。比较口径为双方有限值，不填零。

|运行|模型列数|模型列 ≥0.99|B 类 ≥0.99|B 类最低|B 类中位|
|---|---:|---:|---:|---:|---:|
|R1|258|232|9/9|0.992052828|0.999873462|
|R9|258|228|6/9|0.972660519|0.991931100|
|R10|未启动|未启动|未启动|未启动|未启动|
|R10-native|未启动|未启动|未启动|未启动|未启动|

B 类逐列结果，列名省略 `__den_all_orders__win_0930_0935`：

|列|R1|R9|R10|R10-native|
|---|---:|---:|---|---|
|f122_cancel_impact_abs_250ms__side_sell|0.992052828|0.991931100|未启动|未启动|
|f26_aggburst_c__side_buy|0.999885656|0.996452051|未启动|未启动|
|f26_aggburst_c__side_sell|0.999972775|0.993516494|未启动|未启动|
|f27_childseq_c__side_buy|0.999916818|0.995617668|未启动|未启动|
|f27_childseq_c__side_sell|0.999936941|0.992796102|未启动|未启动|
|f30_longrun_c__side_buy|0.999873462|0.986854440|未启动|未启动|
|f30_longrun_c__side_sell|0.999821968|0.990074651|未启动|未启动|
|f31_hcrun_c__side_buy|0.999567628|0.972660519|未启动|未启动|
|f31_hcrun_c__side_sell|0.998011472|0.982256161|未启动|未启动|

R10 通道成员覆盖、Q 与原深市序号逐条差异分布、隐藏撤余/零成交市价单分解：未启动，未产生证据。既有 R1/R9 是历史模拟面板，不能替代这些检查。R9 每批 83 SQL，运行前估时 1,300 秒；完整已完成入口为 719.310 秒、guard 731.910 秒、scope 峰值 36.816 GiB。这些是 R9 历史记录，不是本任务 R10 耗时。

## 沪市诊断与查询计数

|日期|通道完整度|10 秒 B/原生消息数|重建窗口消息数与描述性 κ|Q/v2 距离档及开盘空窗|
|---|---|---|---|---|
|2024-01-02|未取数|未计算|未计算|未计算|
|2026-06-30|未取数|未计算|未计算|未计算|

κ 的后续采用检验、输入资格与 20 日历史需求见 proposed 决策。本次没有补取通道标签或历史窗口，尚不能给出正式检验的新增取数量；已有面板位于另一账户的历史路径不构成本任务访问授权，只能检查 wenjie 已存副本。

|本任务新增取数|SQL 次数|字节|读取行|保留行|超预算丢弃行|
|---|---:|---:|---:|---:|---:|
|深市 XSHE|0|0|0|0|0|
|沪市 XSHG|0|0|0|0|0|

本任务业务计算、Windows/Linux 新候选测试、R10/R10-native、沪市两日诊断、κ 固定效应检验、沪市定标及真实评分均未启动。仅文档内容与源码位置核对，不编造耗时或资源峰值。没有创建服务器临时实验副本，因此没有需要归档清理的本任务实验检出；wangly 未访问、未同步。
