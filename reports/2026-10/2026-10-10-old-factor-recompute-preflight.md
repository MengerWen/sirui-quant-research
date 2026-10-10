# 深市老因子重算准备：只读预检

预检未通过。结构观测采集仍使用 `QueryPlan.create`，单日测速、结构结果验收和 v1 结构绑定仍限制为固定的 200 日合同，与本计划要求的研究取数入口、601 日结构定标不符。依据[执行计划第 2 节](../../PLAN/2026-10-10-szse-old-factor-recompute-preparation.md)，保存证据并停止后续实施与业务计算，等待研究者决定是否修正这些入口后继续。Task 1–5 均未启动。

核尺度消费点和九组结构参数依赖已核对。当前正式调用链没有把多只股票的事件合并后用同一个 θ 计算的情形。参数包、预检面板、R19 运行参数和旧因子同日分片的身份检查通过。本次未发送 Doris 查询、未计算因子或结构观测、未更新服务器检出、未创建 worktree，也未回传面板或因子值。

## 版本与工作区

审计日期为 2026-10-10，北京时间。源码身份和各次服务器观察时间见[证据目录](2026-10-10-old-factor-recompute-preflight-evidence/)。不同检查的版本分别保存，不用本地版本替代服务器版本。

| 对象 | revision / 状态 |
| --- | --- |
| 本地正式工作目录 | `D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\sirui-quant-research`；`main` |
| 本次源码检查 revision | `62820538e5b71eae1dfa9122604eeba40ad1cd86`；各被检查文件另记 SHA-256 |
| GitHub | `https://github.com/MengerWen/sirui-quant-research.git`；本地当前版本已发布，见 `local-state.json` |
| 本地已有修改 | 330 因子模型等任务的已修改和未跟踪文件保留；只提交本报告及本任务证据 |
| wangly 观察版本 | `5e1b5cf9f0587597522adfb58eb07a9ff5f0e220`；`main`，工作区清洁 |
| wenjie 观察版本 | `983a3c2619073213e7e9fd96211769615972b76c`；`main`，工作区清洁 |
| 两台服务器所见 GitHub main | 观察时均为 `983a3c2619073213e7e9fd96211769615972b76c` |
| 服务器运行引用 | 按本账户 `/proc` 检查进程命令、cwd、maps、fd；当次没有检出引用，未发现 guard 或研究重计算进程，引用读取无报错 |
| 其他运行材料 | 各有一个常规 `main` worktree；子模块状态为空。ignored 文件数量分别为 wangly 88、wenjie 2,300，均未修改或清理 |
| wangly 环境 | Python `3.14.4`；环境、输出和 scratch 根目录与 `AGENT.md` 一致。本次未做业务环境验收或安装 |

服务器状态是证据中的时点观察。开始后续业务运行前仍须重新检查进程依赖，并将 wangly 快进到本任务已发布的精确 revision。

## 核尺度消费点

对 `因子/algobench/src/algobench/` 顶层 Python 模块搜索六个正式字段和 `theta_price`、`c_price`、`theta_wall` 别名，共命中 22 个文件、394 个源码行。完整逐行位置、函数作用域、字段和源码片段见 [kernel-consumers.csv](2026-10-10-old-factor-recompute-preflight-evidence/kernel-consumers.csv)；函数索引和文件哈希见 [kernel-consumers-index.json](2026-10-10-old-factor-recompute-preflight-evidence/kernel-consumers-index.json)。声明和字段清单也纳入索引。

| 模块 | 用途与需要绑定的位置 |
| --- | --- |
| `formal_pairing` | `score_candidate_components`、`iter_scored_pair_frames` 用 wall、events、qty、price 计算配对权重 |
| `formal_scorers` | 各评分函数、响应和链条权重；响应回看窗口；F16、响应评分及 transform 的缓存身份；F40 参数对象、价格和数量尺度 |
| `formal_pair_reducers` | `PairScoreSignature` 包含 wall、events、qty、price；两处 `consume` 使用 `(-ln 0.01)^(1/p)` 乘 wall / events 过滤回看窗口（源码 1219–1230、1554–1564）；流式权重和响应 reducer |
| `formal_f40_candidates` | 线性候选的 wall、event、price 特征和 qty 权重；接收每股票日的结构参数对象 |
| `formal_bbo_matching` | 价格行动强度和 BBO 响应时间权重；参数 profile 用于缓存身份 |
| `formal_chains` | 主动簇的 wall、events、qty 权重和数量对齐权重；正式调用输入为一个股票日 |
| `formal_aggregation` | `HorizonSpec` 和 `kernel_horizon_seconds` 计算 θ 对应的聚合窗口 |
| `formal_response_actions` | replacement 行动特征和价格、时间权重 |
| `formal_response_engine` | 响应时间核、上界索引和行动强度；时间核及行动 profile signature / query cache key |
| `formal_response_templates` | 价格、可交易性、配对质量和事件行动核；参考、Numba、indexed 三条评分路径的参数传递 |
| `formal_response_audit` | winner 汇总与核评分一致性检查的参数传递 |
| `formal_bbo_response_features` | BBO 响应的 wall / event 指数权重 |
| `formal_primitives` | `time_kernels` 的 wall / event 权重 |
| `formal_cancel_primitives` | 撤单原语的 wall / event 权重 |
| `formal_recovery` | 恢复原语与 reference / rank 核权重 |
| `algorithm_purpose_factors` | 共享 retreat profile 的价格行动尺度；由当前股票日参数对象传入 |
| `formal_scoring_workspace` | 配对、簇、评分、聚合等缓存键；`score_parameters_signature` 收录 dataclass 全字段 |
| `formal_engine` | `ScoreParameters` 及旧别名解析；评分、聚合窗口、上下文、恢复和 p03 参数；`_merge_intraday_gate_parameters` 当前把六个全局尺度覆盖进注册参数集 |
| `formal_structural_calibration` | 局部最佳边、F40 候选权重和 θ 倍数上限、F42 响应、p03 耗尽；这些观测按股票日采集 |
| `formal_structural_binding` | 六核字段清单、v1 合同与结构参数覆盖。F16 的 `c_price` 来自 `c_priceprio`，是结构尺度，不能作为普通 θ_price 别名覆盖 |
| `formal_real_data_calibration` | `_structural_pair_reducer_sink` 和 `StructuralCalibrationConsumer` 在构造 reducer 与采集观测时传核参数；当前 consumer 使用全局冻结对象 |
| `grouped_calibration_precheck` | 六核字段定义；不属于正式因子评分消费 |

`formal_panel` 本身没有上述字段的直接命中，但它构造并复用因子 consumer，属于按股票日绑定的调用边界。F40 的持久匹配缓存还需核对 `formal_f40_cache.cached_f40_matching`：当前 identity 已包含 `stock`、`asdict(parameters)`、tick 及 episode / order 内容哈希；绑定后必须确保这里收到当前股票日的参数。不能只改外层运行参数的目录。

股票日隔离依据：`build_shared_artifacts` 在 `formal_engine.py:1898` 拒绝多个 code / date；`run_stock_day` 在 `formal_engine.py:2578` 新建 `ScoringWorkspace`；`run_day` 逐股票调用它。`StructuralCalibrationConsumer` 在 `formal_real_data_calibration.py:739` 起核对每张源表属于 `item.code`，之后才构建 replay 和收集观测。跨股票、跨日阶段合并的是已计算的结构 supports，不在合并后的事件上再次套共同 θ。此结论限于已核对的正式调用链。

## 结构参数依赖

`collect_structural_calibration_observations` 的当前实现与计划第 1 节一致。结构参数估计合同及先后顺序保持 R19，不能由日期兼容改动改变。

| 参数组 | 是否依赖六核 | 源码依据 / 后续动作 |
| --- | --- | --- |
| `f16_priority_scales` | 是 | `priority_edges` 经 `_scored_local_best_edges(..., residual_no_price=True)` 选出，再计算 queue / price priority；新核下重估 |
| `f31_bottleneck_threshold` | 是 | `simple_path_bottlenecks(edges)` 的 edges 经核评分选出；新核下重估 |
| `f40_matching_gates` | 是 | F40 候选使用 wall、events、price、qty 权重及价格 / 数量尺度倍数上限，匹配决定 path 支持；含 `theta40_L` 的分阶段估计需重做 |
| `lambda40` | 是 | `lambda40.best_W` 来自上述核权重；新核下重估 |
| `lambda42` | 是 | BBO 响应 reducer 或完整候选响应计算使用核参数；新核下重估 |
| `p03_depletion_scale` | 是 | `p03_depletions(..., theta_wall=..., theta_events=...)`；新核下重估 |
| `f85_depth_scale` | 否 | `two_sided_best_depth(order_prestate)` 只读取盘口深度；在 601 日按 R19 的原分组与回退合同重估，来源说明为“601 日重估、与核尺度无关” |
| `z12_depth_scales` | 否 | bid / ask top-N 深度来自因果事件状态；沿用 R19 |
| `lambda_RV` | 否 | `complete_v32(event_prestate, raw_units_per_tick=...)` 使用事件状态和 tick；沿用 R19 |

## 取数与日期合同：未通过项

1. 老因子取数入口已经接入研究方式：`scripts/run_open5m_raw_bank.py:93` 调用 `run_formal_windows`，第 94 行明确传入 `research_queries=True`。计划中“目前没有传入”的描述不符合当前源码，无需重复添加这个参数。
2. 结构采集没有接入研究方式。`run_open5m_selected_date_calibration.py` 逐日启动 `run_open5m_real_data_calibration.py`；后者第 826 行使用 `QueryPlan.create`，设置三表并发和 `order_by_code_only=True`，没有代码区间页参数。这条旧路径不满足 `AGENT.md` 和 `compute-efficiency.md` 对新任务的要求。后续必须在实际采集脚本中接入 `QueryPlan.for_research`，并用计划规定的资源起始配置验收。
3. 日期读取函数 `read_selected_dates` 的数量和哈希由参数传入，但测速路径仍有三个固定 200 日约束：`collection_dates` 的 `len(dates) != 200`（第 885 行）、CLI 的数量 / 固定哈希校验（第 915 行）、`run` 的固定哈希校验（第 585 行）。
4. 已用实际 601 日文件执行原样提取的 `collection_dates` 函数，分别传入 2025-04-02 和 2024-12-30；两次均抛出 `ValueError: collection date must belong to the complete authorized 200-date list`。这是本地纯函数检查，没有运行采集或发 SQL。见 [601-date-entry-probe.json](2026-10-10-old-factor-recompute-preflight-evidence/601-date-entry-probe.json)。
5. 跨日结果验收在 `build_open5m_selected_date_calibration_result.py:820` 仍要求完成 200 日及对应 scope；`validate_structural_binding` 在 `formal_structural_binding.py:39` 仍要求 200 日及旧固定日期哈希。因此增加 601 日支持需要覆盖入口、结果验收和 v2 绑定，保留 v1 的历史复核合同。

上述检查和源码文件哈希见 [contract-checks.json](2026-10-10-old-factor-recompute-preflight-evidence/contract-checks.json)。本次没有改动这些代码。

## 输入与对照分片

| 对象 | 核验结果 |
| --- | --- |
| 六核参数包 | wangly 正式入口解析至 `published/grouped-kernel-calibration/szse-v1-5e1b5cf9-20261009T160920Z`；在该目录执行 `sha256sum --check evidence/SHA256SUMS`，22 项全部通过 |
| 参数包 JSON | `34a71f477c1087471dab61c972866c359a3139c138033178f32e1f75b91ffcf5` |
| `cells.parquet` | `7b50692875ccab4ad3df792d612bc505c9162c3d86f49731a1d833a7ac432d62` |
| `fallback_usage.csv` | `3015a088540d7f98085fd4b2c222c765fa8806a307923d9576e16118981ec95b` |
| 本地参数包副本 | 上述三个文件均与服务器身份相同 |
| 预检面板 | 969,578,824 字节；实际 SHA-256 为 `1c1700c32d440c5c2b18387ac20143242254ae866bd3ae774759474a2b96ee9e`，符合计划 |
| 601 日文件 | 601 个唯一递增日期；SHA-256 为 `1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1` |
| 本地 R19 参数 | 文件 SHA-256 为 `d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc`；重新计算内容身份得到 `40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27`，符合计划；含九组结构参数、200 日结构定标记录 |
| wenjie 旧因子同日分片 | 指定历史目录的 `panel_win0930_0935/shards/date=2026-04-22.parquet` 存在；8,779,213 字节；SHA-256 为 `0ebebc3c40cc32fc0ba1ff16858436eb7ff40ac3ec522f35f107f20ca6584883`；Parquet 元数据为 2,889 行、2,226 个展开列 |

面板绝对路径、分片绝对路径和哈希见 [verified-inputs.json](2026-10-10-old-factor-recompute-preflight-evidence/verified-inputs.json)。旧分片本次仅验证存在、文件身份和元数据；未读取或比对因子值，正式注册列的兼容检查仍属于 Task 2。

## 阶段交付状态

| 汇报项 | 状态 |
| --- | --- |
| 业务运行 revision | 本次未启动业务计算；源码核对 revision 及逐文件身份见 `contract-checks.json` |
| 当前服务器 HEAD | 本次未更新；两台观察值见上表和服务器状态 JSON |
| 本地 HEAD / GitHub | 源码审计版本已发布；本报告及证据单独提交、推送，提交身份由 Git 历史记录 |
| 正确性证据 | 消费点、结构依赖、输入哈希、旧分片存在性已核对；取数和 601 日合同不通过 |
| 实测性能 | 无。本次没有绑定回归、结构测速或因子试算 |
| 未执行项 | Task 1 参数表、Task 2 v2 绑定及真实回归、Task 3 结构重估、Task 4 两日试算、Task 5 最终准备报告 |
| 机械外推 | 无；不使用 R19 耗时代替新代码、新核的实测 |
| 执行者默认值 | 本次只读，未选择资源或科学参数。下一次若继续，失败重试次数需显式为 1，以执行计划的“不自动重试”要求 |
| 结果和证据位置 | 本地本报告及同名 `-evidence/`；旧服务器材料保持原位置 |
| 封存和同步 | 本地摘要证据附 `SHA256SUMS`；没有新业务结果需要封存或同步到 wenjie |

后续需要研究者确认：将结构采集迁移至 `QueryPlan.for_research`，增加 601 日测速、结果验收和 v2 绑定支持，同时保留 v1 的 200 日合同，之后继续 Task 1–5。日期范围、九组结构估计合同和两次测速关卡均按原计划执行。
