# 深市 344 模型代码审查与本地验收

## 范围与身份

依据 `PLAN/2026-10-31-model-szse344-baseline.md` 执行 A 部分，第 0 节保持原文。本次仅使用本机源码、归档和合成数据，不连接服务器，不查询数据，不拟合模型。旧 330 合同、配置和测试断言保持原文；共享训练块仅把重复逐日计数改为一次 `Counter` 计数，输出契约不变。

PLAN 提交：`83bd88bc5face072c940d9a8b514bc6387b7c775`，已核对 GitHub main。归档基准：`a44b5ee98dcb6e9713313e5660967072f18768f3`。

归档源：`D:/MG/_LocalArchives/sirui/2026-10-30-local-closeout/`。先核对 SHA256SUMS 中的清单、身份、补丁和 ZIP，再执行归档工具完整验证，29 个成员通过。恢复到独立目录 `D:/MG/_LocalArchives/sirui/open5m-review-2026-10-31`。23 个修改文件的当前 main 内容均与基准相同；5 个新增代码文件在基准中不存在。

## 开发前函数级复用决定

| 功能 | 已读实现与调用链 | 决定及边界 |
|---|---|---|
| 正式 344 输入 | `formal_factor_run_schedule.ReceiptStore.load/validate_receipt` → `formal_model328_sources.source_panel_frame`；生产入口 `run_corrected344_factor_production.py`；`formal_corrected344_manifest.CURRENT_METHOD_SCOPE/load_corrected344_manifest` | 复用签收校验及面板读取。历史、增量分开传入 store，按日选择唯一来源，验证 344 列、列序、日期和股票键。生产内部目录仍叫 model328，不能按目录名误判列数。禁止读旧 330 四源路径。 |
| 分钟线与标签 | `run_signal_horizon_study.py` → `signal_horizon_study.verify_dataset`、`signal_horizon.minute_frame/build_exit_prices`；`anchors.rqdata_minute_dataset.MinuteDataset.stock_day`；旧 `open5m_330_data.compute_day_labels/labels_from_window_aggregates` | 直接复用 `minute_frame` 的北京时间、结束标签、成交与 VWAP 归一。新建三个精确出场标签；不调用带回退的 `build_exit_prices`。复用旧合同的停牌、新股、方向标记和有效标签门槛语义；不改米筐取数入口。 |
| 截面预处理 | `open5m_330_data.robust_scale/standardize_day_features/standardize_day_label` | 复用 median/MAD→IQR→std 和软压缩；在完整因子 universe 上处理，再按入场 eligibility 筛选。127 特征的 `ml.preprocessing.transform_feature_day` 固定维数和 clip10，不适用。 |
| 市场特征 | 因子表 README 的 scope；族定义的过去 60 观测、至少 40、样本标准差 | 新增按日去重后 shift(1) 的 rolling mean/std；不使用当日及未来值；同日不同股票值不一致即拒绝。 |
| 方法与树覆盖 | `open5m_330_contract.MethodContract.method_candidates`、`monthly_expanding_folds`；`open5m_330_candidates.build_tree_candidates/build_formal_candidates` | 复用 133 方法、月扩展折、确定性覆盖生成。新研究以归档 PLAN 2.1 的 L2 轴 `[0,1,10,100,1000]` 为准；当前旧 YAML 的 `[0,0.1,1,10]` 保留用于旧合同。第一段树集合和第二段方法选择必须来自用户批准的不可变清单，不在 A 部分确定规模。 |
| 训练数据与 CPU 身份 | `open5m_330_runtime.assemble_training_block/assemble_validation_block`；`open5m_330_ranking.build_training_spec/build_dataset/assert_effective_identity` | 复用标签、历史权重、连续 query 及 CPU 参数回读；新合同按随机源使用公共 seed，候选身份包含周期与清单。检查点沿同一原生 Booster 路径前进；不会调用旧的固定上限 fit 接口。 |
| 检查点与停止 | 归档 `open5m_330_cohort.run_cohort/CohortStopper` | 保留共同 OOF 检查点和终止树固定预测的思想，重写停止指标为 q5/q20 的 L/A，收益或 Sharpe 任一改善则刷新各自记录；所有折共同判断。旧归档缓存、自动后续流程不直接合入。 |
| 评价与累计量 | `open5m_330_evaluation.select_quantile_group`；`signal_horizon.tail_metrics/summarize_daily` | 复用 ceil(qN)+边界全同分；按本 PLAN 用实际有价集合均值，S 取负，A=(L+S)/2，按日等权。保存每折每策略及两腿的 n/sum/sum_sq。周期代码固定数量并列、回退估值及旧 330 预算分母均不直接复用。 |
| 成分股 | `anchors.rqdata_fetch.fetch_index_components/normalize_index_components` | 只读其标准化离线结果。D 日使用 D−1 之前最近月末快照；在子集内排序，报告结果不能进入停止或选优。实际取成分股属于 B 部分。 |
| 后处理与 test | 旧 `open5m_330_selection` 和旧 study/test runner | 新建独立后处理：无门槛只输出指标，有门槛按每笔收益选。Development 完成停止。最终重训与 test 分开，入口要求门槛及用户确认记录；test 按已看/未看两段统计。 |

## 归档逐文件审查

“保留”指将适用能力用于新合同，不表示覆盖旧 330 文件；“改写”指按照新 PLAN 在独立模块实现；“不要”指不纳入新研究入口。全部 28 个代码文件均已与基准逐文件比较，完整差异由归档清单和补丁可重建。

| 文件（相对仓库根） | 归档改动与用途 | 与新 PLAN 的关系及处置 |
|---|---|---|
| `scripts/_open5m_330_common.py` | 输入/标签哈希、冻结 test 窗口、method组工作单元、2×8默认拓扑 | 保留身份和配对；改写344/周期身份和阶段清单；不要临时limit作为正式范围。 |
| `scripts/build_intraday_ml_open5m_330_review.py` | 按method/策略从完整OOF选Sharpe，核对收据和检查点 | 改写为独立后处理；M8收益主选、M9无门槛只汇总；保留来源核验。 |
| `scripts/render_intraday_ml_open5m_330_launcher.py` | 2×8、28GiB任务、7200秒watchdog及精确revision渲染 | 保留参数引用与revision约束；不要旧自动test入口；资源值须B实测。 |
| `scripts/run_intraday_ml_open5m_330_development.py` | 完整折cohort、进程池、缓存和工件发布，另含canary | 保留同步检查点思想；改写阶段/周期身份和停止；canary预算不能复用为正式。 |
| `scripts/run_intraday_ml_open5m_330_resource_calibration.py` | 真实子进程采样、CPU/RSS和结果摘要比较 | 保留测量边界；旧200轮/8任务不能外推新15折和三周期。A不运行。 |
| `scripts/run_intraday_ml_open5m_330_study.py` | 自动Development→选优→refit→test→验收 | 不要自动后半程，与M9直接冲突；新Development发布后返回。 |
| `scripts/run_intraday_ml_open5m_330_test.py` | 冻结模型哈希和参数核验、连续test预测，替代逐月refit | 保留零重训和冻结身份；改写四档评价、子集、两段统计和用户确认。 |
| `scripts/validate_intraday_ml_open5m_330_study.py` | 133方法、231结果、238模型及冻结test验收 | 改写为阶段validator；不要固定旧结果数量，须核对完整manifest×fold。 |
| `因子/algobench/configs/intraday_ml_open5m_330_lightgbm_v1.yaml` | v2、L2轴、3 probes、0.02轮上限、Sharpe选择与冻结test | 旧配置保留原文；树轴/probes/共同seed符合恢复旧合同；其余由独立新配置覆盖。 |
| `因子/algobench/src/algobench/ml/open5m_330_candidates.py` | probes、有效深度去重、method组和配对结果数量 | 保留生成原语、探针及配对；改写阶段范围与周期身份，不带入固定231/238。 |
| `因子/algobench/src/algobench/ml/open5m_330_contract.py` | cohort停止、策略结果、最终重训与冻结test合同 | 保留日期/CPU等原语；不要强制Sharpe选优、禁止淘汰和两回归lane约束。新建合同。 |
| `因子/algobench/src/algobench/ml/open5m_330_data.py` | 列投影、键归一、异日拒绝、热面板自校验、涨跌停边界修正 | 保留校验意图；改写344双批输入、分钟OHLC标签及scope预处理；不使用Doris聚合。 |
| `因子/algobench/src/algobench/ml/open5m_330_evaluation.py` | rankdata/partition、累计量、拼接Sharpe、配对评价 | 保留排序边界与累计结构；改写预算分母及L+S为集合均值与A；补两腿累计。 |
| `因子/algobench/src/algobench/ml/open5m_330_ranking.py` | 公共seed、保留dtype、释放Dataset原数组、允许原生分裂终止 | 在新合同保留公共seed和原生终止；旧入口与断言不变。 |
| `因子/algobench/src/algobench/ml/open5m_330_runtime.py` | selection身份、内容SHA收据、全因子池标准化、严格标签覆盖、冻结预测 | 保留身份/覆盖和数据装配；扩展周期/阶段；市场列不能全部截面标准化。 |
| `因子/algobench/src/algobench/ml/open5m_330_selection.py` | 每method/策略按拼接Sharpe选tree×round、诊断不选优 | 保留累计核验思想；改写为收益主选+用户门槛；不要自动选优及所有阶段强制133方法。 |
| `因子/algobench/tests/test_intraday_ml_open5m_330_candidates.py` | 5000轮和配对/结果计数断言 | 不覆盖旧测试；新测试保留计数不变量，从新manifest推导数量。 |
| `因子/algobench/tests/test_intraday_ml_open5m_330_contract.py` | 冻结test、Sharpe及两lane、v2身份 | 不覆盖旧测试；改写新合同测试为Development终点与三周期/阶段。 |
| `因子/algobench/tests/test_intraday_ml_open5m_330_evaluation.py` | 放宽最后一轮RankIC断言 | 不要此断言替换；新收益用手算已知答案。 |
| `因子/algobench/tests/test_intraday_ml_open5m_330_ranking.py` | 达不到上限失败改为允许自然终止 | 新合同保留自然终止语义；不修改旧断言迁就。 |
| `因子/algobench/tests/test_intraday_ml_open5m_330_runtime.py` | selection身份、分组任务、冻结test和准入测试 | 保留测试意图；新测试补周期/阶段/列序隔离，不带入旧计数。 |
| `因子/algobench/tests/test_intraday_ml_open5m_330_scripts.py` | 全自动流程、共同检查点、一次重训和冻结test集成 | 不要自动后半程成功条件；新集成必须在Development后停止并拒绝无门槛命令。 |
| `因子/algobench/tests/test_intraday_ml_open5m_330_selection.py` | 拼接Sharpe、两回归lane、配对、缺折失败 | 保留累计等价和完整性意图；改写收益主选及门槛后处理，旧文件不动。 |
| `scripts/benchmark_intraday_ml_open5m_330_cohort.py`（新增） | 真实cohort有界测速、身份和模型/指标保存 | 改写到新输入后可用于B；不要把first-fold/200轮当完整验收。A不执行。 |
| `scripts/build_intraday_ml_open5m_330_labels.py`（新增） | Doris窗口聚合、reference覆盖、门槛和哈希标签 | 不要取数路径；移植审计/完整性语义至米筐分钟标签。 |
| `scripts/run_intraday_ml_open5m_330_final_refit.py`（新增） | 每选定策略最终重训一次并冻结身份 | 保留冻结语义；改写门槛及用户确认记录；A不执行。 |
| `因子/algobench/src/algobench/ml/open5m_330_cohort.py`（新增） | 原生增量、验证缓存、15折共同检查点及RSS检查 | 保留共同推进/缓存原理；重写双指标四序列停止、两腿累计和实时内存准入。 |
| `因子/algobench/tests/test_intraday_ml_open5m_330_cohort.py`（新增） | 原生路径等价、缓存、输入身份、共同停止 | 保留验证意图；不要缺退出记零与旧L+S断言；新合成测试固定新口径。 |

恢复的09-20 PLAN是本次“旧合同”的来源。它第3节明确登记三个正则探针、共同随机源seed和无效深度去重；这些不是本任务新增研究决定。学习率0.02的5000轮来自该文2.2节。

## 两轴审查及待核事项

规范轴发现四项风险：canary轮数未进入任务身份，部分树范围可被报为全候选完成，新增标签入口使用未分页Doris聚合，固定槽位/单worker RSS不能代替实时账户内存准入。另有热面板仅与自身marker比SHA、未绑定调用方预期input身份的问题。新合同不直接继承这些入口。

合同轴要求重写收益分母、A定义、停止序列、选优与Development终点，并补三个周期、阶段清单、成分股和市场特征。归档新增缺退出测试要求收益为0，但实际 `_leg` 遇NaN抛错；该测试不能证明已有正确行为。

待用户审核的事项：恢复旧PLAN 4.2仍提到未批准的同分选优细则，而归档YAML把未批准列表清空；清空列表不构成授权。新后处理保留门槛后每笔收益完全相同的全部并列配置，不擅自用诊断指标打破并列。成分日期“D−1之前”按严格早于D−1实现；月初若希望包含D−1恰为月末的快照，须在B的运行合同明确。缺退出不改变入场选股集合，部分有价时只在有价集合内计算；全部缺退出的日收益保持缺失，累计量保存有效天数；没有可交易头寸沿旧合同记0。实际数据影响人数留B逐日核对。

## 效率与证据边界

09-21 留存本机日志为 209 passed / 156.62 秒，只能证明当时那批测试；不能替代本次验证，也不能作为正式训练耗时。归档仅记录语法检查，不能据此认定待审源码已验收。

新输入按日读取，避免先拼全历史大表；列式标准化与日收益累计不保留每轮全股预测。正式训练统一预算最多 16 核，多个 fold 与每个 Booster 线程合计受限。15 折驻留、代表性回归/排序训练、CPU 利用率、内存及三个周期的三天工期均留给 B 部分实测，本次不宣称已通过。

共享函数 `open5m_330_runtime.assemble_training_block` 的回归分支原先对每个日期重复扫描 `row_dates`。在本机20万行、425个日期的有界计数对照中，原表达式为0.6352秒，新 `Counter` 为0.0096秒，答案均为471。这仅证明该计数步骤的等价和局部耗时，不能外推为模型训练提速。原始计量见 `2026-10-31-model-baseline-local-evidence/validation.json`。

## 新合同和命令边界

基础代码提交：`418a33c6035c7461ed375a99b63a44f97f9ba538`；冻结模型按策略方向复用的提交：`72177a69e74ccba672845a144730add7f817a030`。新合同为 `szse344_multih_v1`，配置位于 `因子/algobench/configs/szse344_multih_v1.yaml`。

新模块为 `ml/szse344_contract.py`、`szse344_data.py`、`szse344_evaluation.py`、`szse344_inputs.py`、`szse344_search.py` 和 `szse344_runtime.py`；统一入口为 `scripts/run_szse344_multih.py`。旧 330 API 继续保留，不能用旧的 study 总入口启动新研究。

入口形式为 `python scripts/run_szse344_multih.py <阶段> --request <JSON> --output <路径>`。A 部分没有执行这些业务阶段。

| 阶段 | 请求与产物 |
|---|---|
| `prepare` | 请求绑定历史/增量生产根及独立热目录、逐日分钟/参考分片的路径和SHA、独立日历、已完成日期、分钟导入根与历史成分分片。只消费生产已签收的 `model328` 面板和匹配 `_IMPORT_VERIFIED` 的分钟身份；逐日输出标准化344列及三个标签，再发布含来源身份的 `inputs.json`。 |
| `manifest` | 请求含 `stage`、`horizon`、`tree_ids`、`method_ids`、`input_hash`，第二段另含第一段 `parent`。必须提供 `--authorization`；确认记录绑定树集合、方法和筛选规则。第一段覆盖133方法，第二段覆盖入选方法×完整树集合，Long10/Short10成对。输出不可覆盖的清单；不在A确定实际搜索规模。 |
| `development` | 请求含manifest和准备输入路径；须提供本阶段确认记录。按完整425日、15折、308个OOF日期检查，训练时用全市场；两个子集只进入报告。完成后发布累计量与 `development.json`，状态为 `await_sharpe_threshold`，不调用后续阶段。恢复同时检查业务源码、依赖版本、执行引擎、工件哈希和完整检查点集合。 |
| `select` | 请求含Development汇总路径。无 `--sharpe-threshold` 时仅输出指标；有门槛时每method/策略在满足门槛的全市场检查点内按每笔收益选优。收益完全同分保留全部并列；无合格结果明确返回 `no_eligible_results`。 |
| `final-refit` | 另外的命令，必须给门槛及确认记录，后者绑定selection哈希；回读Development累计量验证后处理结果，并核对周期、阶段和manifest身份。相同配置/轮数供多个策略使用时复用同一冻结模型。 |
| `test` | 另外的命令，必须给门槛和绑定冻结清单哈希的确认记录；只加载冻结模型预测。按独立日历核对完整共同覆盖，再对全市场和两个指数子集分别输出已看/未看两段的每笔收益、Sharpe、t值与天数，训练调用数为0。 |

确认记录的共同字段为 `user_confirmed`、`reference`、`phases`、`contract_hash`、`input_hash`；最终阶段另绑定门槛及对应选择/冻结工件。测试中的确认记录和模型均为显式合成替身，不是B部分授权或正式模型。

## 本地验证与未验证范围

两批最终检查均由 `scripts/run_windows_pytest.py` 启动独立无窗口进程，运行前确认本机没有其他pytest，一次一批，超时300秒，均未超时：

- 新合同：`test_szse344_multih.py`，33 passed，pytest 89.41秒，入口完整墙钟91.86秒。覆盖三个精确时间标签、缺成交、涨跌停、停牌/新股、四档同分边界、L/S/A、两腿累计、两种单指标改善和小步累计改善、市场特征历史窗口、344列/键、阶段清单、15折停止/恢复、周期隔离、门槛/确认记录、test分段与内存准入。流程使用 `FakePath`，没有原生拟合。
- 旧330：明确选择合同、候选、数据、runtime、选择、评价、ranking及四个无拟合脚本节点，173 passed、10 deselected，pytest 55.25秒，入口完整墙钟57.70秒。测试原断言未改。
- 冻结模型按策略方向复用：在 `72177a69` 上针对性验证4个节点，4 passed，pytest 5.58秒，入口完整墙钟8.09秒；其中1个新增用例核对纯多只用多腿、纯空只用空腿、多空复用相同冻结模型，另3个为相关门槛/方向回归。仍使用替身，没有原生拟合。

旧330的10个用例涉及实际拟合或LightGBM依赖，本机当前缺少LightGBM，且本任务明确禁止训练，故未纳入最终批次。旧study集成中会实际拟合的流程节点也未执行，不能称“旧330全套测试已全部通过”。首轮旧测试有两个依赖缺失失败；新流程有一轮因源码身份在测试期间改变而被保护拒绝，原始运行记录保留。最终通过结论只对应上列固定源码和批次。

`2026-10-31-model-baseline-local-evidence/validation.json` 保存6轮真实退出码、耗时、日志哈希和命令、归档校验、局部计数对照，以及10个交付源码文件与上述两个代码commit的逐字节身份核对。主会话和3个只读审查代理的原始运行记录均核实为 `gpt-6.1-sol / xhigh`。`executing-plans` 所引用的 `finishing-a-development-branch` 不在当前技能安装中；收尾遵循项目的检查、定向提交、推送和清理规约。

## B部分前置条件

本次没有访问服务器，以下状态均未在现场核验，不能据本地提交宣称数据已就绪：

1. 深市344的601日批次和2026-07-01起增量批次完成签收；两批同列序、完整日历和股票键。
2. 米筐分钟全期已传至wangly，传输清单和 `_IMPORT_VERIFIED` 匹配；分钟、参考数据及独立交易日历覆盖全部Development及最近共同test截止日。
3. 中证500/1000历史月末成分快照齐全，确认月初的D−1边界解释。
4. 用旧预测和同一批分钟数据复现周期报告，逐日量出不回退标签的影响；本次只验证了合成答案。
5. 服务器原生LightGBM/CPU身份、完整15折的驻留与连续稳定性、恢复成本、实际核利用率和吞吐；8日输入缓存及反复回读的IO成本需实测。现有完成单元可复用，未签收单元保留并拒绝覆盖；中途恢复的处置仍须在B的正式运行前验收中验证。
6. 按一回归/一排序的完整实测提出两段规模与筛选规则，三个周期合计不超过3天，取得用户批准后才发布正式清单并启动Development。Development结束后仍须等待Sharpe门槛；五种子波动、最终重训和test另行授权。

## 本地产物登记

任务运行目录 `D:/MG/_TaskRuntime/sirui/szse344-model-a-20261031/`：审查diff、清单和测试日志供本报告验收；预算100 MiB、8000文件，包含两次完整合成流程的模型替身文件。恢复目录只供逐字节审查，唯一原始保留源仍为已校验ZIP；29个恢复文件共562292字节和23个基准Git blob已逐项核对。验收后释放本任务恢复副本、合成测试载荷及本任务新增字节码，保留最终日志和必要异常记录；2026-11-06复查保留日志。未创建worktree、独立环境或服务器产物。

实际处置见同目录证据中的 `closeout.json`：普通删除6216个文件，逻辑字节71353229（约68.0 MiB），删除前单链接文件分配量76722336字节；全部目标已逐项核对消失，无遗留测试目录。原ZIP保留，新增归档包为0。外部运行目录保留12个日志/清单文件，共1797074字节，供本地验收回查；这是明确保留项，非未处理载荷。文件分配量由Windows `FileStandardInfo.AllocationSize`读取，仅计单链接文件；不把它写成全卷可用空间变化，也不把收尾释放量当作相对任务开始时的净释放。可读取进程未发现任务引用；Codex sandbox服务拒绝句柄检查的范围如实记入收据，所有本任务测试PID已退出。

本任务的版本分别为：PLAN `83bd88bc5face072c940d9a8b514bc6387b7c775`；归档审查 `304ca5d57651919c6aeae8c79693482200df4129`；基础代码 `418a33c6035c7461ed375a99b63a44f97f9ba538`；按策略冻结 `72177a69e74ccba672845a144730add7f817a030`。各项均独立提交并核对GitHub main；本地提交、GitHub推送已完成，服务器同步与业务运行均未执行。
