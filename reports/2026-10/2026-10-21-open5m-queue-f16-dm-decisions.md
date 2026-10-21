# 沪深排队余量、f16 与 DM 口径：W0 定参影响预检

**深市默认列本轮修改数为 0；没有新定义生效提交，也没有可切换的深市生产新版本。** A、C 尚未实施，现有生产版本和注册身份保持原状。本文只交付 W0，不能作为 A、B、C 已落实或新因子已验收的凭证。

W0 命中用户规定的停止条件：八组结构参数中的 `p03_depletion_scale` 读取排队稀释冲击，最终参数为 `theta_D_p03`，运行绑定名为 `theta_p03`。因此停止 A、C 的代码改动，并停止后续 W1–W5。本轮也未实施 B，没有提交或运行任何因子定义改动。

## 执行身份与边界

- 日期：2026-10-21，Asia/Shanghai。
- 审计代码：`3aab31937ce13ac6fa60365b8f0e0f1a47f1f61d`，本地 `main`；远端为 `https://github.com/MengerWen/sirui-quant-research.git`。
- r2 依据：`cc4bad7c92ce51c45dd4d1a21a50a70d83ce6953` 的验收报告。W7 的 144 个变化源列与 DM 16 股参考属于既有证明，本轮没有重算。
- 本次核对的六核入口、结构采集、冲击、恢复和归约源码在工作区没有未提交修改；相关入口与另一任务回执的 `64bbcf065c7b10a46267d5d9c5d5ffcef2cd71ff` 无源码差异。逐文件工作区 SHA256、Git blob、行号和摘录见 evidence。
- 本轮没有连接 wenjie 或 wangly，没有查询 Doris，没有访问或修改认证缓存，没有修改回放、`event_prestate*.py`、参数、因子注册表或候选清单。
- 主会话配置与原始 turn 记录均核对为 `gpt-6.1-sol / xhigh`。没有子代理、外部模型调用或新增自动化。应用内部未提供逐调用覆盖和审计的辅助入口，不在这份主会话证据的证明范围内。

## W0：六核采集

入口为 `scripts/run_open5m_kernel_calibration_szse_history.py` 的 `CalibrationStockDayConsumer._consume`，配置为 `formal_kernel_calibration_open5m_corrected_344_v1.yaml`。

普通股票调用 `build_shared_artifacts(required_artifacts={Artifact.PAIRS})`，将候选直接送入 `_StreamingCalibrationSummarySink`；大股票先准备 `{Artifact.LIFECYCLE}`，再按撤单分片生成候选并合并充分统计。公共依赖图中 PAIRS 仅依赖 PRESTATE、LIFECYCLE，LIFECYCLE 仅依赖 PRESTATE，没有 IMPACTS。该入口不执行正式因子评分，也不执行 DM 归约。

`_StreamingCalibrationSummarySink._reduce_view` 只按配置读取距离列、价格通道和顺序，筛选正值并归约。六核的直接输入如下。

| 参数 | 输入与通道 | 是否读取 A/C 涉及的量 |
| --- | --- | --- |
| `theta_wall_seconds` | `abs_delta_t_seconds`，全部合格候选 | 否 |
| `theta_events` | `abs_delta_event_count`，全部合格候选 | 否 |
| `theta_qty` | `log1p(quantity_distance_fraction)`，全部合格候选 | 否 |
| `theta_price_ticks` | `ordinary_price_distance_ticks`，普通限价通道 | 否 |
| `theta_bbo_ticks` | `bbo_distance_ticks`，普通限价通道 | 否 |
| `theta_marketability_ticks` | `special_marketability_tick_gap`，特殊或可成交通道 | 否 |

数量距离使用候选配对的数量原语，与排队稀释冲击的数量口径不是同一个消费者。没有发现六核读取 `queue_dilution_strength`、排队冲击或 DM 订单数分母的路径。本结论只说明 A/C 的数据依赖，不扩展为任意共享代码变动均可无条件复用旧科学身份。

## W0：八组结构参数

`scripts/run_open5m_real_data_calibration.py` 从配置读取八组，构造 `StructuralCalibrationConsumer(active_groups=...)`。`formal_calibration_scope.CORRECTED344_GROUPS` 要求精确的八组集合，包含 `p03_depletion_scale`；不能在本轮擅自删去 p03 以绕过停止条件。

| 参数组 | 观测来源 | 对 A/C 的依赖 |
| --- | --- | --- |
| `f16_priority_scales` | 旧单、新单前排量及配对价格变化；`f16.queue_improvement_ratio`、`f16.price_priority_ticks` | 未发现；前排量原语不等于排队冲击强度。B 只授权改沪市评分，本轮未实施 |
| `f31_bottleneck_threshold` | 配对图的简单路径瓶颈 `f31.bottleneck_quality` | 未发现 |
| `f40_matching_gates` | 生命周期、成交 episode、搜索间隔、价格距离与匹配路径 | 未发现 |
| `lambda40` | F40 候选的 `lambda40.best_W` | 未发现 |
| `lambda42` | BBO 响应的 `lambda42.best_R` | 未发现；BBO collector 由最佳报价变化自行建立强度轴 |
| `f85_depth_scale` | 订单前态买卖最优档深度之和 | 未发现 |
| `lambda_RV` | 公开报价网格的完整 32 秒能量 `lambda_RV.v32` | 未发现 |
| **`p03_depletion_scale`** | **历史流动性冲击所对应的正耗尽 `p03.depletion`** | **读取 A 的排队冲击，命中停止条件；不读 C 的 DM 分母** |

p03 的完整消费链为：

1. `StructuralCalibrationConsumer._consume` 在公共回放后显式调用 `build_market_impacts(artifacts.event_prestate, liquidity_only=True)`。
2. `build_market_impacts` 调用 `_queue_dilution_arrays`。当前默认 `public_order_behavior=False`，数量仍取全部申报量。
3. `liquidity_only=True` 输出的是四种冲击的逐行最大值：排队稀释、主动成交压力、本方最优报价退让、价差扩大。该投影保留了排队稀释的数值依赖。
4. `collect_structural_calibration_observations` 把该表传给 `p03_depletions`；后者调用 `build_recovery_primitives`。
5. `build_recovery_primitives` 将 `liquidity_shock_strength` 放入事件轴。`_recovery_kernel` 以正强度建立候选，以 `log(strength) + 0.5 × (时间项 + 事件序号项)` 排序，在严格先行、3.11 秒范围内选冲击，再计算该冲击至订单之间的深度耗尽。
6. `p03_depletions` 只保留可观测、正耗尽样本，登记为 `p03.depletion`。`build_open5m_selected_date_calibration_result.py` 对其取 0.5 分位数，写入 `p03_depletion_scale.values.theta_D_p03`；`formal_structural_binding` 将其绑定为 `theta_p03`。

因此，A 会改变 p03 的候选冲击集合或强度排序，进而可能改变被选择的冲击及正耗尽样本。这是源码中的实际读取关系，已满足 W0 的停止条件；不要求先证明最终中位数确实变化。本轮没有运行新旧参数对照，不能报告参数变化幅度。

C 的 DM 订单数分母只在因子聚合域内。所核对的六核、八组采集和上述 p03 路径均未调用 DM 模块；没有发现其进入这些定参观测的路径。停止规则同时禁止本轮继续 A、C，因此不单独推进 C。

## 证据与检查

配套 [w0.json](2026-10-21-open5m-queue-f16-dm-decisions-evidence/w0.json) 保存结论、停止条款、版本、另一任务回执摘要及本轮动作范围；[source-evidence.json](2026-10-21-open5m-queue-f16-dm-decisions-evidence/source-evidence.json) 保存原始源码行摘录、Git blob 与工作区哈希；[parameter-impact.csv](2026-10-21-open5m-queue-f16-dm-decisions-evidence/parameter-impact.csv) 列出六核和八组的读取结果。

已阅读 `test_formal_recovery.py` 中的冲击选择、缺失冲击不可观测及耗尽测试，以及 `test_formal_structural_calibration.py` 中 p03 的正耗尽与编译/参考一致性测试。这些是既有测试设计证据，本轮没有执行测试，不将其记为本轮通过。

源码只读预检不需要函数实现或新的计算流程，故没有新增同类函数，也没有复制回放、冲击或恢复实现。报告引用现有公共函数，保留未来实施时的复用位置。

## W1–W5 与计算安排

| 项目 | 本轮状态 |
| --- | --- |
| W0 | 完成；八组中的 p03 消费排队冲击，命中停止条件 |
| W1：A、C 默认定义、注册身份及列清单 | 未实施；深市改列数 0，没有生效提交 |
| W2：沪市 f16 两个同价分量 | 未实施 |
| W3：单元/合成测试、三股双扰动 | 未运行 |
| W4：全市场三遍、86 列、f16、union A、逐列 CSV | 未运行；原 CSV 不变，不写入尚未生效的注册身份 |
| W5：其余挂单资格因子复核 | 未开展 |

本轮引擎任务数为 0，没有代表股阶段，没有全市场派发，没有重做 W7、隐藏字段全市场扰动或五股历史核对。业务墙钟、总 CPU、平均核数、000725 三遍计时、最后五分钟核利用率均为**不适用（未启动）**，不能填成一次已完成计算的零耗时。本地工具读取耗时不作为 wenjie 业务计时。

只新增本地/GitHub 的小型报告、JSON 证据和参数 CSV，合计预算不超过 256 KiB；用途为记录停止依据。服务器系统盘、S3 与热暂存均无本任务新增，也无待清理的本任务运行文件。没有为获取指标而启动额外引擎、缓存校验或存储探针。

## 分发与业务状态

本轮交付提交仅包含本报告和同名 evidence 目录，提交与远端核验结果在最终回复中单列。代码审计 SHA 与报告提交 SHA 分开记录，报告提交不代表因子定义生效。

| 环节 | 状态 |
| --- | --- |
| 本地提交 | 仅提交 W0 文档与证据，不含共享代码、现有 CSV 或其他任务修改；精确交付 SHA 见最终回复 |
| GitHub 推送 | 仅推送本项文档提交，推送后核对远端 main 包含该 SHA；最终状态见最终回复 |
| wenjie 同步 | 未执行；W0 停止后没有业务代码需要分发，本轮未连接 wenjie |
| 业务运行 | 未启动 |

wangly 仅引用另一任务已提交的 `2026-10-21-kernel-p75-60s-evidence/monitor-20261021T130448Z.json`：快照时间为 2026-10-21 21:04:48（北京时间），`server_revision=64bbcf065c7b10a46267d5d9c5d5ffcef2cd71ff`，科学身份 `67468d675043760b1bb41da09c72fd6e43a5f4937f9f055959d1fcf35653805d`，当时状态 running、签收 178/601 日。本任务没有现场复核该账户，不能将该快照称为交付时实时版本或进度。

本轮选择保留全部默认定义，并保留 wangly 原有运行。理由是用户明确要求：W0 只要发现六核或八组读取相关量，就停止并报告。本轮不自行给 p03 固定旧口径、不删除其组、不替换科学身份，也不启动新定参；这些做法均不能代替该停止条件。
