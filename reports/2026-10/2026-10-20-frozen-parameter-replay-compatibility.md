# 冻结参数与当前盘口的适用性核验

2026-10-20，Asia/Shanghai。核验代码：`72dc5a11cf46244998384da7da51d950d74f1642`。本轮只读正式来源、追踪生成与消费代码、运行合成回归及实际旧包拒绝探针；没有启动全期定参或因子重算。

**现存冻结包不能直接用于当前盘口的正式全量计算。文件没有损坏，但它的定参观测来自旧实现，缺少当前盘口合同的来源证明。应先按修正后的盘口重新取得适用的定参观测并冻结新输入。** 这项判断不需要比较因子收益或表现，也不意味着每个新参数数值必然改变。

## 已核对的正式来源

实际读取 wangly 发布目录下的 `structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z/calibration/runtime_parameters_v2.json`。文件 1,343,562 字节，SHA-256 为 `b9571e893fe92a514731dcfbd73c2ac9a976391122b62a63777d59959fcd5461`；内容身份为 `aad67bc31b68cc580408913526bbdb9209bc08138263c0b372b9e29bcd11db29`。两者与既有冻结身份一致。完整路径、逐组来源和实际拒绝输出见[只读核验凭证](2026-10-20-full-recompute-admission-evidence/frozen-parameter-lineage-acceptance.json)。

结构归约记录的业务与数值版本为 `dba0d3a01b1548e81fc247c7560d3c40896a3fe3`，分组核参数表的版本为 `b1e882531697d01710b7d7545d63082603d19768`。实际参数表 manifest SHA 为 `ee9d01e99e606e946c00f28e7bceef98a4efcee300ccfd3367310017b512d6f7`，绑定的尺度包 SHA 为 `34a71f477c1087471dab61c972866c359a3139c138033178f32e1f75b91ffcf5`。

七组结构参数使用 2024-01-02 至 2026-06-30 的 601 个选定交易日；`lambda_RV` 和 `z12_depth_scales` 沿用 R19 的 200 日来源。**“full-601d”不代表九组均在 601 日重估。** 这项七组 601 日、两组 200 日的取样合同继续保留；重新取得正确观测时不能悄悄改变研究范围。

旧结构事件前态使用旧 `OrderBook` 路径。当前公共默认合同为 `native-corrected-v1`，包括事件后状态保持与网格滞后、同通道 native 后继确认终结、execution 成交价，以及 XSHE/XSHG 各自的输入质量和市场语义。旧包的 kernel、structural 和实际参数表均没有这份来源绑定。旧版本号、调用链和缺失凭证相互吻合，不能由当前评分程序的版本替旧定参样本作证。

## 六个核尺度为什么也受影响

核尺度由 `calibrate_kernel_scales._estimate_fixed_period` 归约，历史采集器调用公共配对视图。`formal_pairing` 的候选数组先按 BBO 是否可观测、是否立即可成交、订单类型、接纳量和价格分配 limit/special lane，再形成核的有效样本。

| 核尺度 | 度量 | 当前盘口的关联 |
| --- | --- | --- |
| `theta_wall_seconds` | 事件间时长 | 时间戳本身可能不变，但被选中的有效订单对、路径和支持样本可能改变 |
| `theta_events` | 消息间隔 | 消息编号本身不能证明候选集合未变 |
| `theta_qty` | 数量距离的 `log1p` 变换 | 原始数量不变仍不足以证明接纳量、样本资格和支持分布相同 |
| `theta_price_ticks` | 价格距离 | 接纳价格、有效配对与门限路径可能改变 |
| `theta_bbo_ticks` | 相对最佳买卖价的距离 | 直接依赖事件时点的正确 BBO |
| `theta_marketability_ticks` | 可成交方向的不利价差 | 直接依赖 BBO 和 marketability 判定 |

因此，不能把前三项称作“与盘口无关，可以原样保留”。只有证明整个观测、样本资格和支持分布等价，才有复用依据；本轮没有运行全期等价性计算，也没有据推测认证旧值。

## 九组结构参数逐项判断

| 参数组 | 主要观测与盘口依赖 | 本次适用性结论 |
| --- | --- | --- |
| `f16_priority_scales` | 前方排队量与价格优先级，取决于订单的真实剩余量、价位和存续状态 | 需取得当前盘口来源的观测 |
| `f31_bottleneck_threshold` | 配对路径和边质量；同时依赖核尺度与候选集合 | 与当前核来源一并重核 |
| `f40_matching_gates` | 原始订单/成交片段和匹配门限；部分原始间隔可能不变，但路径与匹配样本不独立 | 不能整体复用旧组 |
| `lambda40` | F40 匹配权重的支持分布 | 不能脱离新的匹配门限与核单独沿用 |
| `lambda42` | 同侧/对侧最佳价响应 | 直接依赖正确 BBO 及事件前后状态 |
| `f85_depth_scale` | 双侧最佳档挂单量之和 | 直接依赖回放深度；虽然与距离核独立，仍须核对盘口来源 |
| `lambda_RV` | 连续 32 秒网格上的价差归一能量 | 状态保持、网格滞后和 BBO 均影响；旧 200 日来源不能自动沿用 |
| `z12_depth_scales` | 买卖各侧前五档深度 | 直接依赖价位和剩余量；旧 200 日来源也需重核 |
| `p03_depletion_scale` | 最强冲击下的耗尽与恢复观测 | 冲击资格、深度和恢复路径均依赖盘口 |

公共结构观测入口仍为 `collect_structural_calibration_observations`；没有另写一套估计量。本轮没有改分位数、权重、回退层级、日期选择或随机性合同。

## 另行发现并修正的估计量说明错误

`PARAMETER_CONTRACTS` 曾把 F85 和 z12 标作 `median/ln(2)`。核对[原实施计划](../../PLAN/2026-09-02-open5m-real-data-calibration-implementation.md)、[全期准备约定](../../PLAN/2026-10-10-szse-old-factor-recompute-preparation.md)及两个实际归约器后，确认二者约定与实现均为**正值加权中位数**，错误在 estimator 身份说明。

举例：深度中位数是 100，F85 的尺度就是 100；深度等于尺度时，`1-exp(-D/scale)` 约为 0.6321。z12 单侧薄度 `scale/(scale+D)` 在同一点为 0.5。F16 和六个距离核原有的 `median/ln(2)` 则保留原义，不混用。

修正只影响新合同说明，没有修改历史包字节或把现存数值除以 `ln(2)`。这项说明修正也不能替代旧观测来源核验。

## 正式入口的保护与后续条件

`formal_runtime_v2.current_replay_parameter_binding` 检查 kernel、structural、实际参数表，以及复用 R19 的真实源文件，要求其 `replay_options` 与公共默认合同一致；继续核对原来源文件和参数表哈希。正式 raw-bank 全期入口在读日历前执行；328 输入 preflight 保存绑定，正式全期控制器将其纳入科学身份并核对九组日期数。

实际旧包探针在当前 Linux 环境返回 `frozen parameters require current replay calibration provenance: kernel_calibration`，新增 SQL 为 0、因子计算为 0。缺失绑定、错误合同、旧复用来源、参数表不符和旧 preflight 均有回归覆盖。

下一次正式计算前，须在同一取样合同下，用修正后的盘口生成或证明等价的观测，冻结核、九组结构来源和参数表，并从实际生成凭证向运行包传播来源身份，再更新正式冻结输入哈希。原定参流水线的旧控制文件不能只补写当前 `replay_options` 后重新签名。既有大原料已按生命周期退役，剩余支持数组也不能恢复原始观测；未来重新定参所需取数和空间见[全期预算](2026-10-20-full-period-storage-budget.md)。本轮未执行这些全期计算。
