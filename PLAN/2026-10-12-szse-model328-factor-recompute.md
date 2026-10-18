# 深市 328 列模型输入因子全期重算 PLAN

> **执行者：** 使用已安装的 `executing-plans` skill，按任务顺序实施；操作公司服务器前读取本仓库 `AGENT.md`。在本地主工作目录的 `main` 工作，每个最小完整改动检查后及时提交、推送。

**Goal：** 使用已验收的完整 328 列计算方案，按实际耗时记录速度；通过输入、正确性与资源验收后，在 2024-01-02 至 2026-06-30 的全部 601 个交易日重新计算此前冻结模型的全部输入列。老因子使用已验收的逐股票日六核参数表和正式结构参数 v2；正式生产先完成压力日，再完成其余日期，交付完整面板、按日验收和可恢复的运行证据。

**Architecture：** 从冻结模型映射生成唯一的列清单，分别计算 256 个老因子、撤单相位买卖各 24 个因子和 24 个深度匹配因子。按保留输出的依赖计算共享原语，用真实完整日基线定位瓶颈，验证全部输出与科学审计精确等价，再放行全期调度。压力日与普通日共用科学代码、参数绑定和验收，只在性能门槛、资源调度和执行顺序上区分。

**Tech Stack：** Python、NumPy、pandas、PyArrow、LightGBM 文本模型只读解析、`QueryPlan.for_research`、`DailyScheduler`、`run_guarded.py`、pytest、GitHub 与公司对象存储。

编制日期：2026-10-12，北京时间。完成状态：2026-10-18 已完成 601/601 个交易日、1,719,612 个股票日和全部 328 列的科学验收，正式入口已发布并独立回读通过，服务器自有暂存已清理。历史已验收 271 日复用，本次补齐 330 日，来源缺口和未解决失败均为零；全期使用 `record_only`，性能门槛未达标。完整结果、真实耗时、存储与保留限制见[续算完成报告](../reports/2026-10/2026-10-16-szse-model328-production-continuation.md)。此前断点证据保存在[暂停记录](../reports/2026-10/2026-10-14-szse-model328-factor-recompute-paused.md)。

---

## 1. 计算范围与验收口径

### 1.1 唯一列清单

以 2026-09-21 r03 冻结模型的训练映射为准，保留全部输入列，包括没有参与这份树模型分裂的输入。按方向展开后的列数如下：

| 来源 | 本次重新计算的列数 | 输出要求 |
|---|---:|---|
| 老因子 | 256 | 从 v5 注册表中选择模型映射的精确列名 |
| 撤单相位 Buy | 24 | 保留买侧定义、分母及模型命名空间 |
| 撤单相位 Sell | 24 | 保留卖侧定义、分母及模型命名空间 |
| 深度匹配 | 24 | 保留该来源的原注册合同 |
| 合计 | **328** | 最终顺序逐项等于冻结模型映射 |

模型共有 718 棵树，328 个输入中 325 个至少参与一次分裂；老因子 256 列中 253 列参与分裂。`f12_residrep_c` 买卖两列与 `f96_algo_time_weighted_spread_wide` 卖列均保留，不用分裂次数筛选本次范围。

权威输入位于 wenjie，仅作只读核验，不复制整个模型或历史因子库到 wangly：

| 文件 | 路径与 SHA-256 |
|---|---|
| 训练映射 | `/home/wenjie/hdd-store/outputs/sirui/ml-single-fit-causal/ml-causal-328-20260921-r03-train/output/feature_mapping_328.json`；`111a94be44c49ef21da889581a8e2cc4adbdc0af1fdb233e7577d18285bb5137` |
| 冻结模型 | `/home/wenjie/hdd-store/outputs/sirui/ml-single-fit-causal/ml-causal-328-20260921-r03-test/output/selected_lightgbm_booster_i0718.txt`；`8be36ae9667bd3ea4080da5e8b1e22c47b55cd8120c8f65f25aafc841f616372` |

2026-10-12 编制时已再次通过 SSH 核对上述两个哈希、全部模型输入的名称与顺序、来源列数及树数。此前的逐列审计见本地 [模型使用审计](../reports/2026-10/2026-10-10-calibration-model-usage-audit.md)和[328 列清单](../reports/2026-10/2026-10-10-calibration-model-usage-audit-evidence/selected_model_features_328.csv)。执行时重新核验权威文件并生成任务自己的 `feature_manifest.json`，不依赖这些本地审计文件已发布到 GitHub。

老因子原注册表有 284 个正式输出和 4 个诊断输出，本次排除其中 32 列：

| 排除方式 | 精确范围 | 列数 |
|---|---|---:|
| 买卖两侧 | `f87, f88, f89, f90, f93, f94, f95, f97, f129, f130, f135` | 22 |
| 指定方向 | `f110 sell, f111 buy, f112 sell, f113 buy, f114 sell, f115 buy` | 6 |
| 诊断列 | `f22_mktfill_c, f23_instfill_c, f24_depth_c, f25_sweep_c` 的 `status_diagnostic` 输出 | 4 |

撤单相位 Total 方向不进入本次因子输出。合同要求的订单审计、缺失原因和资源遥测继续保存为证据，不计入 328 个输入列。

冻结特征合同的筛选依据如下；这些理由描述历史面板与研究范围，不构成本次新参数下的数据质量结论：

| 范围 | 列数 | 历史筛选依据 |
|---|---:|---|
| `f87, f88, f89, f90, f93, f94, f95, f129, f130, f135` 双侧 | 20 | 历史面板几乎全为缺失值，未纳入模型输入 |
| `f110 sell, f111 buy, f112 sell, f113 buy, f114 sell, f115 buy` | 6 | 历史 601 日全为零，只保留各机制对应的有效方向 |
| `f22–f25` 的 `status_diagnostic` 列 | 4 | 诊断状态，用于解释计算结果，不作为数值特征 |
| `f97` 双侧 | 2 | 冻结研究范围明确排除；现存决议没有附带效果差或未来信息的独立实验证据 |

上述范围共 32 列。没有逐项删除消融或统一按重要性筛选的证据；不能把排除理由改写成“预测能力差”。撤单相位 Total 属于范围选择，同样没有据此证明效果差。新参数可能改变缺失率，但本次重算保持 328 列冻结合同；恢复排除列属于后续独立研究。

### 1.2 输出范围与内部依赖

只生成模型保留的输出；内部计算由保留输出的依赖决定。F40 匹配、F42/BBO 响应、f12 原始分数、共识和 refresh/p03 等仍有保留消费者，必须保留。对每项拟省略的状态、scorer 或共享制品，列出全部消费点；仅在它无法到达任何保留输出和必要审计时省略。

特别核对 F40 → f54–f57 共识、f99/f104 refresh、f100/f132 depletion/refill 的依赖。不能通过删除原始成员、改变共识分母、减少候选、Top-K、抽样、近似匹配或改变缺失规则实现筛选。冻结运行参数仍保留完整九组结构参数，参数合法性检查继续执行。

本计划不修改任何因子公式、核尺度、结构参数或模型映射，不重新定标，不训练模型，不计算标签、IC、收益、组合或沪市因子。其他 72 列保持各自原有参数与定义，不把老因子的六核参数强行应用到独立机制。

## 2. 已完成前置条件与固定输入

601 日结构定标、正式参数 v2、验收、封存和发布已完成，见[参数完成报告](../reports/2026-10/2026-10-12-old-factor-recompute-preparation.md)及[交接清单](../reports/2026-10/2026-10-12-old-factor-recompute-preparation-evidence/handoff.json)。本计划读取这些成果，不重复采集或归约结构支持。

| 输入 | 固定身份 |
|---|---|
| 结构参数正式入口 | `/home/wangly/hdd-store/outputs/sirui/formal-results/structural-parameters-grouped-v1` |
| 实际运行参数 | `/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z/calibration/runtime_parameters_v2.json` |
| 参数文件 SHA-256 | `b9571e893fe92a514731dcfbd73c2ac9a976391122b62a63777d59959fcd5461` |
| 参数内容身份 | `aad67bc31b68cc580408913526bbdb9209bc08138263c0b372b9e29bcd11db29` |
| 股票日六核表 | `/home/wangly/hdd-store/outputs/sirui/published/grouped-kernel-parameter-table/full-601d-b1e88253-20261010T0145Z/table` |
| 六核表 manifest SHA-256 | `ee9d01e99e606e946c00f28e7bceef98a4efcee300ccfd3367310017b512d6f7` |
| 六核参数包 SHA-256 | `34a71f477c1087471dab61c972866c359a3139c138033178f32e1f75b91ffcf5` |
| 规范日期文件 | `因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt` |
| 日期文件 SHA-256 | `1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1` |
| 已验收定参业务版本 | `dba0d3a01b1548e81fc247c7560d3c40896a3fe3`；仅作来源身份，本次业务使用后续已检查、已发布的实施版本 |
| 原股票日集合 | 1,719,612 个股票日；其中 4,999 个无 L2 事实，也纳入日期、股票集合与状态验收 |

执行预检重新核对来源清单、日表文件哈希、日期与股票日集合。与上表不一致时保存具体差异，停止启动，不调整目标股票池或忽略缺失记录。

### 2.1 计时边界与生产关卡

全期任务使用 `performance_policy=record_only`，以完整正确计算和可恢复交付为验收条件。普通日与压力日均保存实际耗时；完整流程超过 300 秒时，`performance_passed` 如实为 false，正确结果继续用于生产。科学范围、SQL 纪律、100G 内存及 16 核配额保持固定。

当前方案的 2026-04-22 测量为计算调度窗口 268.73 秒、完整 328 列流程 471.17 秒，全部 2889 行、328 列及 NaN 位置与参考结果精确一致。这个测量只说明该日期的表现，不证明其余日期的吞吐或全期完成时间。

单日独立测量从全新业务进程启动至四个来源、328 列合并、必要日验收、持久提交、哈希读回及命令退出为止。保存 guard 业务时间和包含锁等待、交易冻结及 guard 收尾的总交付时间。全期连续运行按日期保存从首次来源工作到完整提交回执读回的耗时；独立补算另标 `complete_business_timing=false`，不能写成完整日性能。

`benchmark_dates.json` 固定压力日为 2026-01-13、2024-12-30、2026-01-07、2026-01-08、2026-01-14，保持已有历史负载依据。不得因为生产耗时改变分类。

`performance_gate.json` 绑定当前科学代码、参数、全部列、资源配置和日期分类。放行前使用当前实施版本的新进程完整计算一个普通日，从 guard、对象存储及四来源回执验证正确性和资源，并与已接受参考结果逐值及逐项科学审计精确对照。关卡不要求重复运行已验证日期来证明 300 秒目标，也不要求为压力日重算另一套慢基线；固定压力日先按当前方案完成并接受后，才派发其余日期。

缺列、缺股票日、参数或输入身份漂移、科学差异、资源失败、存储读回失败及未解决失败均阻止完成。原 `strict` 性能模式仍可供另行指定的时限验收使用，本次生产和最终验收统一绑定 `record_only`。

## 3. 实施位置、资源与存储

本地任务工作目录为 `D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research`，默认直接使用主目录的 `main`。保留其他任务已有的未提交文件；本计划不修改正在开发的 `intraday_ml_open5m_330_lightgbm_v1.yaml` 或其训练代码，因子生产使用任务专用的 328 列清单与配置。

计算账户为 `sirui-server-wangly`，运行检出为 `/home/wangly/src/sirui-quant-research`。wenjie 只提供模型身份及必要的历史汇总核对；不在其账户启动业务，不自动同步本次结果。

遵循 [`AGENT.md`](../AGENT.md)、[计算效率规约](../docs/agents/compute-efficiency.md)和[wangly 运行说明](../docs/prompts/wangly-compute-task.md)。要求冲突时以当前用户范围和 `AGENT.md` 为准。

| 项目 | 起始配置与限制 |
|---|---|
| guard | `--memory-max 100G --lock-name heavy_task`，账户总 CPU 上限 1600%，默认交易窗口 freeze |
| 日期并发 | 重日期阶段为 1；普通日期起始也为 1，只有真实总资源证据支持时才调整 |
| 混合取数/计算 | 提取 1、解析 4、计算进程最多 12、内部线程 1；解析、计算和压缩发布重叠时统一控制在账户 16 核内 |
| 队列与计算内存准入 | 初始队列 24、计算准入预算 80 GiB、每输入行估计 20,000 字节；依据性能试算的实际峰值核对估计 |
| 发布 | 起始 4 个发布线程；限制 CPU 阶段重叠、暂存总字节与待提交日期数，不能将线程数当作内存预算 |
| 热暂存 | 经启动检查的 `/tmp/wangly-szse-model328-<RUN_ID>`，派生暂存初始上限 8 GiB；`/tmp` 若为 tmpfs，计入实际内存预算 |
| F40 候选重放 | 使用既有 16 MiB 有界内存重放；超过预算时重新生成完整候选流。资源身份记录 `f40_candidate_spool=false`，保留全部候选、精确匹配和审计片段 |
| watchdog | 初始 600 秒无进展、每 30 秒检查，检查业务进度和 CPU 进展；正常计算超过 600 秒不构成超时，冻结期间扣时 |
| 资源验收 | 无 OOM、guard 强杀或 swap；压力试算以峰值不超过 90 GiB 为起始余量目标，超过时在生产前调整并重验资源设置 |

上述并发、队列、每行估计、暂存和 watchdog 为实施起始值，不是已测最优配置。所有调整写入 `effective_config.json` 和尝试记录，保持科学合同与缓存身份可核验。

每条 Doris SQL 使用单日条件、简单取数、代码区间分页和账户公共 SQL 锁。沿用 `QueryPlan.for_research` 的行数/字节预算及超预算二分；单股仍超预算时停止并报告，不能删记录或擅自缩短科学时间窗。老因子及两个新来源分别保留原来的上下文窗和 `[09:30,09:35)` 因子窗，不能仅按因子窗取数而丢掉必需的早前上下文。

| 产物 | 位置 |
|---|---|
| 持久运行根目录 | `/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/<RUN_ID>/` |
| 因子分片 | 运行根下的 `old256/`、`cancel-buy24/`、`cancel-sell24/`、`depth24/`，按日保存 |
| 最终模型面板 | `model328/shards/date=YYYY-MM-DD.parquet`，328 个特征及合同键 |
| 恢复与证据 | `feature_manifest.json`、`run_identity.json`、`schedule.json`、`day_receipts/`、`attempts/`、`launcher.sh`、guard、日志、清单与验收 |
| 持久 scratch | `/home/wangly/hdd-store/scratch/sirui/szse-model328-factor-bank/<RUN_ID>/` |
| 新正式入口 | `/home/wangly/hdd-store/outputs/sirui/formal-results/szse-model328-factor-bank-grouped-v1`，验收后链接到实际目录 |
| 本地完成报告 | `reports/2026-10/YYYY-MM-DD-szse-model328-factor-recompute.md` 及同名 `-evidence/` |

不覆盖历史 R19 因子库或已封存结构参数目录。高频进度、锁、字节码和热数组使用经核对的本地暂存；结果与恢复点持久化。不能依赖 S3FS 上的 SQLite/WAL 或本地文件锁语义协调运行。

## 4. 实施任务

### Task 0：冻结模型列清单和运行输入

**Files：** 新增 `scripts/build_szse_model328_feature_manifest.py`、`因子/algobench/configs/formal_scoring_open5m_model328_v1.yaml`、`因子/algobench/tests/test_szse_model328_feature_manifest.py`。现有审计脚本仅作参考。

1. 在 wenjie 只读核验两个权威文件的哈希、映射索引及模型 `feature_names`。生成包含 328 个有序模型名、原始列名、来源、方向、32 个老输出排除项和两个来源哈希的机器清单。只经本机中转必要的映射汇总，不导出模型或行情。
2. 将清单与 v5 老注册表、撤单相位和深度匹配注册表逐项匹配；名称、来源或方向匹配不唯一时失败。核对 256/24/24/24、328 个唯一模型名和精确列序。清单本身记录规范内容哈希。
3. 配置只描述任务来源与窗口；股票日、日期集合、冻结参数和完整列名由已验收输入及清单约束，不从通用 330 列训练配置推导本次范围。
4. 生成 `input_preflight.json`：规范日期文件、参数字节及内容身份、六核表、L1 manifest、报价/tick 校验来源、各注册表、代码和环境身份。预检不发 L2 SQL、不计算因子。
5. 测试拒绝重复/未知列、错误方向、哈希漂移、错位列序、缺少任一输入、重新纳入排除列以及把 325 个分裂特征当作 328 个输入。

通过清单检查及相关测试后，提交、推送这一完整改动，再继续 Task 1。

### Task 1：按 256 个老输出实施计算与验收

**Files：** 修改 `scripts/run_open5m_raw_bank.py`、`scripts/build_open5m_raw_bank_acceptance.py`、`因子/algobench/src/algobench/formal_raw_bank_startup.py`、`formal_panel.py`、`formal_engine.py`、`formal_proxy_bank.py` 及实际消费点；新增 `formal_feature_scope.py` 和 `因子/algobench/tests/test_formal_feature_scope.py`，扩展 `test_formal_raw_bank_startup.py`、`test_raw_bank_acceptance.py`。

1. 新增任务入口参数 `--feature-manifest <文件>`，生产目标为清单中的 256 个老输出。现有完整注册表保持完整，历史整库模式仍可复核；本次模式的启动身份、分片和验收都绑定清单哈希。
2. 输出选择必须传入实际引擎，建立“保留输出 → 原始 scorer/共识成员/上下文/窗口状态/目的因子 → 共享制品”的依赖清单。只删最终 parquet 列不算完成范围控制。
3. 对仅服务排除输出的计算增加可核验跳过；对共享依赖继续完整计算。清单明确内部仍执行但不发布的原始机制、原因与保留消费者。没有充分依赖证据的共享计算保留，并报告耗时，不能为了少算而改变保留列。
4. 沿用正式 v2 的逐股票日参数绑定、窗口和 F40 缓存身份。完整九组参数均验证；日表缺行直接失败。不得引用旧 R19 参数下的 F40 缓存或旧因子分片作为本次新值。
5. 验收从清单取得所需输出和状态，检查 256 列、原股票日集合、合法 NaN、数值边界、订单审计和派生守恒。诊断列不作为必需因子输出；仍保留计算正确性所需的审计证据。
6. 用覆盖共识、F40/refresh/p03、窗口状态和单侧选择的相同输入/参数测试，比较限定计算与完整参考路径的保留列：值及 NaN 位置精确一致。加入 spy/计数检查，证明无保留消费者的昂贵计算没有被调用，而必需共享依赖确实执行。真实数据验证使用已验收输入制品或性能试算中的有界股票样本，不另跑一轮完整 288 列全期任务。

通过必要测试后，独立提交、推送；记录已省略输出、内部依赖及尚保留的共享成本。

### Task 2：重日期顺序、阶段屏障与按日恢复

**Files：** 修改 `formal_panel.py`、`formal_raw_bank_startup.py` 和实际 `DailyScheduler` 调用边界；新增 `scripts/run_szse_model328_factor_recompute.py`、`因子/algobench/src/algobench/formal_factor_run_schedule.py`、`因子/algobench/tests/test_formal_factor_run_schedule.py`、`因子/algobench/tests/test_szse_model328_factor_recompute.py`。若需改动 `lv2_snapshot_workspace/src/snapshot/scheduler.py`，先检查其 Git 所属仓库，并按该仓库单独提交和分发。

1. 新增 `--priority-dates-file` 接口。规范日期集合仍为排序后的完整 601 日；实际顺序为“已选重日期，按优先级排列 + 剩余规范日期”。日期哈希、最终覆盖验收与恢复身份使用规范集合，调度顺序另存 `schedule.json`。必须在构造计划之后、送入 scheduler 之前应用顺序，防止 `formal_panel` 的日期排序覆盖优先级。
2. 设置性能与日期两道屏障：没有与实际代码/参数/配置相符的 `performance_gate.json` 时拒绝全期调度；放行后，所有选定压力日的四个来源及合并面板通过日验收后，才调度其余日期。性能试算与正式生产分别记录，试算结果只能按 Task 6 的身份规则纳入覆盖。
3. 运行总身份包含来源映射、参数及表哈希、科学代码身份、输入范围、各注册表和科学配置；实际执行 commit、尝试日期、资源设置和顺序另存。改变资源设置或纯工程版本后，必须有输出等价证据并记录兼容性，不能只凭文件存在复用。
4. 每个日期、每个来源保存 `pending/running/computed/accepted/failed` 状态。只有因子分片、审计、来源身份、哈希和日验收都完成后，才写 `accepted` 回执。合并日回执另存 `date_class`、`business_correctness_passed`、完整 328 列墙钟、`performance_passed` 或压力日 `performance_target_kind=best_effort`；计算正确且超时的普通日不能标成性能通过。S3 提交采用项目已验证的对象发布/提交清单方式，重启检查完整标记及内容，不能把半写入文件视为完成。
5. 日期局部失败进入失败清单，保留异常、attempt、PID、guard 和已有结果。清洁退出、资源恢复且错误确定仅影响该日期时，可以继续其他可调度日期；未解决的重日期仍阻止普通阶段开始。OOM、guard/watchdog 强杀、全局参数/列合同不符、共享数据库或交易窗口违规等导致整轮停止。
6. 首轮每个日期来源最多尝试一次，修复后通过新的 attempt 显式补算失败项；不无限重试。中断恢复只运行未验收项，跳过已验收的日期来源。控制器不能因一个日期的失败删除整批结果，也不能将进程被杀当作整轮从零开始的理由。
7. 测试实际提取启动顺序、性能关卡与压力日屏障、601 日集合不变、重日期重复/越界拒绝、故障后保留已接受结果、半提交不复用、参数/列清单漂移拒绝，以及一个来源失败后仅补算该来源。包括控制器异常退出与恢复、record_only 普通日超时继续并保留真实指标、strict 模式时限检查、性能关卡身份失效和分类不能随耗时改变。

通过测试后独立提交、推送。必要的来源运行器接口在 Task 3 接入，Task 2 不在接口未完成时启动业务。

### Task 3：计算其余 72 个模型输入并接入同一运行合同

**Files：** 修改 `scripts/run_open5m_cancel_phase_directions.py`、`scripts/run_open5m_cancel_phase_panel.py`、`scripts/run_open5m_depth_match_panel.py`、`因子/algobench/src/algobench/cancel_phase_panel.py`、`depth_match_panel.py`、`depth_match_run.py` 的必要边界；扩展各自相关测试，并在总运行器中接入。

1. 撤单相位使用现有 `compute_cancel_phase_directions_stock_day`，只请求 Buy/Sell，各 24 列，保持方向分母、事件资格和上下文。接入完整 601 日及总运行器指定日期；不为了方向结果重新生产一个 Total 面板。
2. 将历史 `iter_source` 的手写 `code IN` 取数、深度匹配的 `QueryPlan.create` 迁移到 `QueryPlan.for_research`，保留所需原字段、类型、行序、重复行、完整上下文和股票集合。使用统一账户 SQL 锁、页预算及查询失败规则。
3. 在来源适配器中关闭伴随标签、收益评价和报告分析入口。本任务只计算因子、必要审计及验收。深度匹配已有完整日历和启动 gate 的边界，要接入本计划的正式日期选择与真实资源验收，不能伪造旧 gate 或删除安全检查。
4. 添加与总清单一致的来源身份、按日恢复、优先日期和失败状态；日验收分别要求 24/24/24 个列。旧脚本的“只允许新 panel 目录”不能阻止恢复已经验收的日期，也不能覆盖历史已封存目录。
5. 同一日期可复用本任务已验收的原始事实或共享事件制品，前提是字段、上下文、股票、输入更新身份和单位完全兼容，逐项记录证据。不能默认把结构观测支持包或 F40 匹配摘要当作原始行情；不额外保存全期重复 L2 副本。
6. 对研究分页入口与现有因子消费做保真测试；对迁移前后的同一有界输入比较 72 个保留值与 NaN 位置。测试只生成 Buy/Sell、不触发标签/收益/Total 生产，并覆盖合法空事实股票和恢复状态。

撤单相位与深度匹配属于可独立检查的改动，分别测试、提交、推送；总运行器接入作为必要的完整改动提交。

### Task 4：测试、精确版本部署与全期启动预检

**Files：** 新增 `scripts/run_szse_model328_factor_recompute.sh`；完善总运行器的 `--preflight-only`、启动身份、退出记录和任务专用配置。launcher 与清单放入持久运行目录。

1. Windows 的相关测试通过 `scripts/run_windows_pytest.py` 运行，按清单/范围、调度/恢复、来源适配器分批执行，每批使用唯一日志。选择 Task 0–3 新增测试及直接受影响的现有回归，不启动训练测试或无关全套业务。
2. 本地提交后检查全部待推送 commit，推送并验证 GitHub main 包含目标完整 SHA。服务器按 `AGENT.md` 检查账号、origin、main、dirty/ignored 成果、进程 cwd/maps/fd 和既有任务；仅在无运行依赖、可快进时同步 wangly 到精确业务 revision。wenjie 保持其实际状态并单独记录。
3. 核对环境、基础 guard helper、库路径、已验收运行依赖及实际系统盘配额、tmpfs/磁盘空间。继续复用已经核验的依赖环境；环境有缺口时按项目安装入口处理，不让业务脚本临时安装。
4. 核对 601 日全部股票集合、完整六核表、九组参数、报价/tick 校验覆盖及其原始验证身份。绑定回归用过的单日报价缓存只覆盖那一天，不能代替本次 601 日覆盖；缺少时以符合当前查询规约的入口补齐必要验证，不调用历史 L1 范围聚合入口。
5. 总 `--preflight-only` 输出实际来源、列清单、规范日期、重日期顺序、参数表、配置、数据库策略和资源身份，明确四个来源均能接受该配置。L2 SQL 与评分调用数必须为零。通过后保存 launcher、RUN_ID、路径及 `EXPECTED_REVISION`。
6. Linux 上只运行相关环境/语法和必要回归，使用资源约束入口。验证 `--trading-window freeze` 可用；执行当天处于交易窗口时等待规则放行，不以历史数据日期推断是否可以计算。

源码分发、环境和启动预检全部通过后，实施者才进入 Task 5；实际生产需遵循本计划的已授权范围。

### Task 5：验证当前计算方案并放行全期执行

**Files：** `scripts/run_szse_model328_factor_benchmark.py`、`scripts/build_szse_model328_performance_gate.py`、`因子/algobench/src/algobench/formal_factor_run_schedule.py`、总运行器及相关测试。

1. 性能策略写入完整运行身份，生产、恢复和最终验收必须一致。测试普通日超过 300 秒时继续接受正确结果，同时保留 false 的速度标记；严格模式仍执行原时限检查。
2. 当前版本重新执行全期输入预检，不发 L2 SQL、不预先算因子。维持已接受的资源配置与独立来源恢复协议。
3. 新进程、新 output/scratch 完整计算 2026-04-22。使用正式 v2、完整股票池及实际持久提交；guard 和全部来源验收成功后生成完整过程测量回执。
4. 与已接受的正式参数参考日比较全部 328 列、NaN 位置、候选/匹配、订单归属、状态、目的、上下文及其他来源审计。任何差异停止全期放行。
5. 生成绑定当前代码和配置的 gate、精确对照与实际耗时。必要测试通过后及时提交、推送并同步精确版本，压力日与其余日期共用该版本和科学合同。

### Task 6：先完成几个最重日期

**输入：** 历史正式因子逐日计时、资源/失败记录，本次已完成结构计算的逐日计时与 F40 规模。结构计时只作为候选依据，不作为因子耗时实测。

1. 使用 Task 5 已冻结并验收的压力日名单，优先覆盖历史正式评分最慢日、最大内存/大图日、曾异常退出日以及本次结构计算的明显长尾。纳入 `2026-01-13` 和 `2024-12-30`；不按行情涨跌大小虚构算力排名。
2. `schedule.json` 记录每个选日的来源路径、版本、计时边界、实测指标、选择原因与优先级，并绑定 `benchmark_dates.json`。重日期数量 5 是起始值；增加时保存独立负载依据并重验受影响的性能关卡。
3. 在同一总资源预算下以一个日期槽依次完成该日四个来源及最终 328 列合并；来源可以按阶段共用资源，不并行启动四套各占 16 核的任务。大 F40 图沿用内存准入、互斥和精确求解。
4. 逐日记录启动/import/JIT、取数、解析、分组、各来源计算、F40/BBO、写出、日验收、CPU、scope 总内存及暂存峰值。计时包含关系和阶段重叠如实标明。
5. 最终性能试算的单日结果若与生产的科学代码、正式参数、输入、列合同、已验收配置及持久提交身份一致，可以核验后直接计入 601 日，记录来源 attempt；重复测速只计一个日期。优化过程中的基线或失效版本结果不能混入生产。其他压力日完整通过后持久提交正式因子与回执；资源或正确性失败先保存并修复。
6. 压力日期全部验收后形成 `heavy_dates_acceptance.json`。据实报告完整日耗时和外推范围；第一批数据偏重，不能以其均值直接宣称普通日吞吐或全期耗时。压力日超过 300 秒保留实际耗时和瓶颈，不因此判失败；300 秒也不是计算进程终止线。

### Task 7：完成其余日期和失败项

1. 继续同一总运行身份下未验收的日期来源；重日期结果直接复用。其余日期按规范顺序执行，来源值仍绑定该股票日自己的 θ，执行顺序不影响定参或最终列序。
2. 使用 Task 5 实测验收通过的配置；日期槽 1、计算 12 只是优化前的起始值。只有已经测得总 CPU、峰值和存储余量后才调整，并记录等价性和尝试身份，重验受影响性能关卡；新设置不能突破 100G guard 与账户配额。
3. 运行控制器持续保存热进度与持久恢复点；会话内约每 30–60 秒检查进度和 guard，阶段变化、完成或异常时报告。独立完整日期回执核对频率约 120 秒。不创建 Codex automation、heartbeat 或会话外定时监控；guard 的交易窗口保护 timer 按规约保留。
4. 日局部失败遵循 Task 2 的失败分类。所有日期保存真实耗时，速度超出 300 秒只记录指标，不阻止后续正确计算。补算保存独立来源及计时边界。压力日保持固定分类。所有失败和未验收项清空前，总任务不能标为完成。
5. 收集普通日真实耗时分布、最长日期、最大单股、取数/计算/发布占比及写出大小。使用已经产生的正式结果更新剩余耗时估计，不为估计另做重复全日计算，也不套用定参阶段的 15 小时或一分钟采集门槛。
6. 外部服务恢复后，以新的 attempt 执行 `scripts/continue_szse_model328_factor_recompute.sh`，复用原运行身份、科学代码、配置和已验收来源。入口完成剩余生产后执行全期验收、封存和正式入口发布；只对日局部失败追加一次指定 retry，数据库或 guard 失败仍停止。`SIRUI_RUNTIME_REPO` 指向保持原业务 commit 的清洁 `main`；`CONTINUATION_REVISION` 单独绑定已推送的入口版本。需要保留原业务身份时，服务器 fetch 后将该 commit 中的入口提取至 `.git/sirui-run-launchers/<commit>/`，不改变业务检出。入口核对自身字节与 Git 对象一致，记录两个版本和独立退出文件；所有生产尝试都进入最终验收。

### Task 8：全期验收、封存与交接

**Files：** 新增 `scripts/build_szse_model328_factor_acceptance.py`、`因子/algobench/tests/test_szse_model328_factor_acceptance.py`；报告使用日期前缀。

1. 分来源核对 601 日和每日期预期股票日键；全期每个来源覆盖同一 1,719,612 个股票日。校验全部分片、完整提交回执、哈希、参数/清单身份和尝试来源，不能仅数文件。
2. 按模型映射的名称、方向与次序合并 `256 + 24 + 24 + 24 = 328` 列，逐日处理，避免全期矩阵常驻内存。检查唯一键、完整股票集合、禁止重复/缺列/额外特征、合法 NaN 与缺失原因，不填零、不重标度。
3. 老因子验证既有值域、订单归属、共识及派生守恒；另外 72 列按各自合同验收，不能对所有因子套用老库的 `[-1,1]` 检查。生成覆盖和缺失汇总，不把因无事实而合法缺失的股票日删除。
4. `FACTOR_BANK_RESULT.json` 的通过条件包括四个来源全期通过、模型列映射通过、328 列合并通过、所有日回执 accepted、有效 record_only gate、全部日期真实耗时和补算边界、压力日正确性及资源验收齐全、无未处理失败；`final_acceptance.json` 汇总所有尝试的 guard/业务退出及最终修复状态。测试缺日、错列序、错参数、错源哈希、合法缺失、普通日超时、事后改分类和未解决失败。
5. 保存 manifest、输入/代码/资源身份、全期和逐日耗时、失败补算、内部依赖清单、固定日期分类、性能优化对照及峰值证据。对正式值文件、元数据、回执和引用来源生成完整校验清单，并从对象存储回读核验。
6. 全部验收后封存运行目录，再发布新的 `formal-results/szse-model328-factor-bank-grouped-v1` 链接。已有正式入口只在本次成果完整可读时切换，历史物理目录继续保留。
7. 只回传报告与汇总证据到本地，不回传原始 L2、逐股票日参数表或全期因子面板。结果仍保存在 wangly；跨账户传输及模型训练作为后续独立任务。
8. 确认本任务业务、launcher、scope 和保护 timer 已结束；核对必要 scratch 与恢复材料，列出保留路径及理由。本计划不授权删除历史结果或依赖来源；释放本任务临时文件须在成果验收和路径核对后按 `AGENT.md` 执行。
9. 按最小完整改动分别提交、推送完成报告和证据，验证目标 commit 已包含在 GitHub main。分开报告本地提交、GitHub 推送、wangly 同步和实际业务运行状态。

## 5. 测试执行与交付清单

Windows 示例命令（Task 0–2 实施后；后续来源测试按实际修改追加独立批次）：

```powershell
python scripts/run_windows_pytest.py --log .artifacts/model328-scope-<RUN_ID>.log --timeout 300 -- 因子/algobench/tests/test_szse_model328_feature_manifest.py 因子/algobench/tests/test_formal_feature_scope.py 因子/algobench/tests/test_formal_raw_bank_startup.py 因子/algobench/tests/test_raw_bank_acceptance.py -v --tb=short
python scripts/run_windows_pytest.py --log .artifacts/model328-schedule-<RUN_ID>.log --timeout 300 -- 因子/algobench/tests/test_formal_factor_run_schedule.py 因子/algobench/tests/test_szse_model328_factor_recompute.py -v --tb=short
```

所有命令中的新文件/参数是本计划要求实施的接口，完成前不能作为现有可运行入口。性能合同测试新增独立批次 `python scripts/run_windows_pytest.py --log .artifacts/model328-performance-<RUN_ID>.log --timeout 300 -- 因子/algobench/tests/test_szse_model328_factor_performance.py -v --tb=short`。这里的测试启动器超时与真实业务的 300 秒目标是不同口径。预检、性能试算、首批正式重日期、其余日期和最终验收分别记录；执行者保存实际可重放命令到持久 `launcher.sh`。

完成报告必须给出：

- 328 个有序输入及四个来源列数、601 日与股票日覆盖、合法缺失数量；
- 冻结参数与表身份、业务 revision、模型映射/来源身份和实际数据窗；
- 排除的 32 个老输出、保留的内部共享依赖及实际跳过的计算；
- 重日期选择、正式验收、实际执行顺序和全部补算记录；
- 固定日期分类、完整 328 列计时边界、性能优化对照、全部日期真实耗时、完整日 300 秒指标及压力日剩余瓶颈；
- 全期与逐日耗时、取数/计算/发布边界、CPU/内存/暂存及 OOM/watchdog 结果；
- 面板、正式入口、报告、校验清单、恢复材料及封存状态；
- 本地/GitHub/服务器版本分别记录，结果是否仍待转给 wenjie；
- 所有实施者默认值、未执行的训练/标签/收益任务和仍有的限制。

**完成条件：性能优化关卡通过，四个来源的全部 601 日通过，全部日期真实耗时及补算边界完整，压力日正确性/资源验收齐全，面板与模型映射完全一致，所有失败处理完毕，成果封存及正式入口发布通过，报告和证据保存并推送。**
