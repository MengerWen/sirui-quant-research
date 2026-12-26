# 开发期同折预测

## 函数复用与边界

- `t0_modular/run_modular_dev_experiments.py` 的滚动折在主流程内构造。按同一 87/30/22 日历抽出本模块的独立折表，实际成熟日分别严格早于校准首日、测试首日。Track A 的 `_build_folds` 是扩展月折，不能用于此处。
- 复用 `t0_wave4_joint_oof/decay_curve_engine._standardize_core_keep_nan` 的训练折统计和 `t0_wave3_synth/split_regime_lgbm._make_lgb_params`。沿用 `fit_predict_wave4_asymmetric_fold` 在同一分箱上换标签的做法。该入口会选簇并按机制切换树类型，本比较要求三臂在完全相同的行、列上并列拟合。分箱复用有 `test_w4_p14_3seed_dataset_reuse_lcb_and_empty_fold_contract` 覆盖。
- 复用 `t0_modular/m2_pure_prediction.fit_group_weighted_ridge_multi` 共享 Gram，克隆列约束见 `test_group_weighted_ridge_clone_invariance`。Track A 的 `_fit_predict_arm_folds` 只拟合残差并加回一半。保留其 Ridge 惩罚 40、60 轮与半权重，独立树与残差树共用树参数。历史数值复现归原预测线。
- 消费 `t0_modular/tools/run_wangly_track_a_screen._load_d4b_predictions` 的分数字典。其日期、代码键不能证明时钟，仅可在深市早盘指定买先事件诊断。正式匹配需要逐事件证据。禁止在预测模块拉取原始归档。
- 复用 `algobench.ml.artifacts.atomic_write_bytes` 发布合成回执。仅保留脱敏计数和摘要，按源码、输入与参数验签重入。无真实数据读写入口。
- 单进程串行分市场、板块、方向和时段。LightGBM 原生训练与 BLAS 共享 1–16 线程预算。内存按常驻折面板线性估计，主要开销是浮点矩阵、分箱和预测副本。Ridge 约 O(NF²)，四次树训练共用一次分箱。状态为 partial-kernel，未作服务器速度准入。

## 调用

`comparison.compare_fold(days, fold_id, frame, features, source_sha256=..., threads=1)` 消费单折 DataFrame。日历按交易日严格递增，前 117 日预热，首个预测日为 2024-07-01。上游须在读取前限定日期、核验覆盖和来源摘要。合成日历只模拟折边界。

- 事件键为 `date, exchange, code, decision_ns, event_id, side`。代码为六位字符串，交易所为 XSHE/XSHG，方向为 buy/sell，`board` 对应 `BoardId`。合成早盘约定 `event_id=open` 且决策为北京时间 09:35:00，其他事件单独训练。接入时须核实该锚点和归档时钟。
- 上游提供含个股波动率在内所有事前输入的最晚 `source_received_ns, feature_available_ns`、正值 `sigma_bp` 和显式 `x_` 列白名单。纳秒字段用整数，空值用可空整数。未取到证据保留缺失状态，已知越时拒绝该批。
- 历史两列 `absolute_bp, relative_bp` 由上游按方向给出，分别为绝对价差折算的基点和去基准后的相对基点。两者共用较晚的实际 `mature_date`，需计入延迟退出。预测行这三列可空。纯预测不接入成交流程。
- 返回预测长表和分组折记录。三个模型各输出两个目标，`model_id` 包含目标后缀。校准折估计每个标准化目标的平均残差，校准后乘当行事前波动率。只有 `status=ok` 有可用预测。
- `comparison.align_frozen(predictions, verified=...)` 消费上游已核验的同折原预测。除事件键外还要有 `fold, test_start, model_id, score, source_sha256, mature_max` 及两个时钟。原始 B/D 分数在 `score` 列，保留原单位。返回逐事件记录及覆盖、共同可比数。仅有简键字典时用 `legacy=...`，不进入可比数。

仓库根目录将 `因子/algobench/src` 与根目录加入 PYTHONPATH，依赖版本见 `requirements/server-py314.lock`。执行 `python -B -m research.t0_index_alpha.model.smoke --output research/t0_index_alpha/model/.local/receipts`，同目录重跑核验两个阶段回执。合成样本仅验证流程，不计新增业务试验。

## 深市 344 列早盘分片

- 复用 Track A 的 `WanglyNativeMinIO.get_bytes`、两份固定 SHA 和 `DevSealedCatalog.read_parquet_bytes`。沿用 base 的来源核验原则，只取签收日分片。混期报价集合只打开清单，日期和路径通过后才读当日对象。代码和数据均留在各自工作区。
- 按 `export_szse344_dev425_sealed._export_one_day` 的日期、代码和 344 个原列读取。早盘解锁用签收清单的 09:35:05。历史诊断取 `szse344_quotes.build_quote_labels` 的 morning 入出窗中价，报价有效性只影响标签。该口径不模拟成交，也不假设缺失退出能按原价清算。`settle_quote_windows` 需要额外复权、日收和后续报价，不能据此补标签。
- 诊断波动率复用 `track_a_factor_factory.compute_causal_stock_slot_sigma_bp`，20 日同板块收缩，只传已结束的同日标签。严格模式依赖独立签收的事前名单、实收时钟、波动率和成熟标签。两者均复用 `compare_fold`、原生树训练、共享 Gram 和原子发布。按折保留本机事件供下游读取，匿名计数供验收。单折常驻内存随股日数和 344 列线性增长，训练和校准均不截样。

### 运行入口

在 wangly 的研究环境从仓库根目录调用，PYTHONPATH 包含仓库根目录和 `因子/algobench/src`。由负责调度的入口套用资源保护。以下仅列程序参数，输出目录用本次运行专属热区。

```sh
python -m research.t0_index_alpha.model.run_folds --mode diagnostic --gate-days 4 --gate-end 2024-09-30 --threads 16 --output "$gate_root"
python -m research.t0_index_alpha.model.run_folds --mode strict --proof-dir "$proof_root" --proof-sha256 "$manifest_sha256" --gate-days 4 --gate-end 2024-09-30 --threads 16 --output "$gate_root"
```

工程门可选 3 或 4 个连续预测日，默认截至 2024-09-30。完整开发期用 `--full` 替换两个 gate 参数，换独立输出根，保持线程数不变。两者均使用 87/30 日训练和校准、每 22 日滚动、344 列、无行数截样、`resident_linear`。工程门按正式折起点加载至测试末日，只有选定日进入输出。全期 14 折，308 个预测日。合成测试不构成真实速度或收益验收。

- 诊断模式读取 Track A 固定 SHA 对应的 344 列因子与 quotes-v3 morning 日片。仅诊断 09:35–09:36 入场窗与 11:00–11:30 出场窗中价变化，按板块去均值得相对目标。报价窗开始早于解锁 5 秒，实收与特征可用时刻保持空值。只填 `diagnostic_score_bp`，`score_bp` 为空，`usable=false`。
- 严格模式要求另行签收的同机目录。使用 `manifest.json` 原始字节 SHA，字段 `schema=xshe344.pit.v1`、`factor_sha256`（344 清单 SHA）、`decision_ns=34505000000000`、`side=buy`、`independent_received_clock=true`、`full_universe=true`。按 ISO 日期索引的 `days` 含 `clock_sha256`，历史日另有 `labels_sha256` 和 `mature_max`。每个 Parquet 仅含单日，键为 `date,code`。
- `clock/YYYY-MM-DD.parquet` 是全市场事前名单，提供 `decision_ns,source_received_ns,feature_available_ns,sigma_bp`。时钟覆盖全部事前输入，包括个股波动率。没有 344 因子的名单行仍保留。解锁和决策都在 09:35:05，不能同 09:40 互换。
- `labels/YYYY-MM-DD.parquet` 仅对历史日读取。上游负责签收真实决策后成交尺、板块去均值及其成熟上界，列为 `absolute_bp,relative_bp,label_start_ns,label_end_ns,mature_date,mature_ns`。入口时间为决策后 3 至 6 秒内，结束和成熟时刻按实际成熟日计，延迟标签按两目标较晚的成熟边界隔离。标签不全仅影响历史拟合。仅靠旧因子和 quotes-v3 无法满足严格模式。
- 事件按 `<mode>/f0.parquet` 等分折，附 `fold,model_id,side,sigma_bp,model_sha256` 和训练、校准标签时间边界。逐股文件仅供机上消费。匿名 `f0.json` 按板块报样本、缺口、覆盖、耗时和事件 SHA。严格模式不读取预测期标签，故该期缺标签数为 null。相同命令重入以 `identity.json`、折回执与事件内容联合校验。仅事件已落盘而回执未发布的折可重算，签收后内容不符即停。

本机 `test_shards.py::test_signed_gate` 在内存替代原生对象读取，沿真实 CLI 解析、签收、训练和落盘路径运行。测试用合成日历和两板块 12 只虚拟证券，输出在 pytest 专属目录的 `test_signed_gate0/run/`。

## 单折内存与等价验收

`Source.panel` 按已签收的股日数预分配诊断特征，20 日波动率预热只占用代码和标签元数据。日期、时钟、成熟度及板块分组在窄表上处理，保持原始行位置作为唯一取行依据。严格模式保留事前名单左连接。

`compare_fold` 沿用同一排序键、样本摘要、组加权 Ridge 和 LightGBM 分箱。按列读取原始特征，只将入选行写入各自独立的列连续 float32 矩阵。复用 `decay_curve_engine._compute_core_med_sd_f32` 与 `_standardize_matrix_inplace_f32`，统计量来自训练折。验收逐行比较事件、时钟、波动率、状态和双目标分值，另核对训练、校准样本摘要。运行身份及派生模型签名绑定所用源码。

## 时钟资格与分段测量

`compare_fold` 和 `align_frozen` 共用正值时钟判据。实收和可用时刻均须有整数证据，且满足 `0 < 实收 <= 可用 <= 决策`。单侧缺失或非正哨兵保留意图并标记缺证，不进入训练、校准、可用预测或冻结配对。已知未来时刻和正值倒序仍触发面板校验。签收分片的 `Source._strict` 另核对固定解锁时刻。

函数复用评核：`scripts.single_day_benchmark.discover_current_cgroup` 定位当前进程的统一控制组。复用 `scripts.run_guarded` 的 `_read_optional_stat`、`_parse_cpu_stat`、`_counter_delta`，只采 CPU 计数器，缺项和回退记 null。原有 guard 与 `verify_guard_efficiency` 保留全程计量和裁决。它们没有折内调用边界，故在模型内增加可选分段记录，用 `threadpoolctl` 和 Arrow 查询实际配置，沿用本模块原子写入和摘要校验。

### 同参限流对照

`run_folds.main` 逐折串行运行。外层 `threadpool_limits` 覆盖折处理，内层 `compare_fold` 为独立调用设置相同预算，两层控制同一进程已有的 BLAS/OpenMP 库。Ridge 的 Gram、求解和预测可能动用 BLAS。LightGBM 分箱、训练、预测显式传入同一个线程数。二者依次调用，板块、模型和目标均无外层并行。Track A 设置 Arrow 计算池 2、I/O 池 4，日片解码和转 pandas 均用 `use_threads=False`。发布 Parquet 时可用 Arrow 池。残留工作线程自旋、不同库的池短时重叠均需实测，池上限不能直接相加推断同时活跃的线程数。

调度获准后，在相同机器、提交、签收源和环境下各跑一次。沿用单重锁、16 核、100G、无交换、峰值含 tmpfs 不超过 85 GiB、`resident_linear` 及原 guard 全程计时。固定 `SIRUI_EXTRACT_WORKERS=0 SIRUI_COMPUTE_WORKERS=1 SIRUI_WORKER_INTERNAL_THREADS=16` 后加载 `scripts/server-env.sh`，设置 `OMP_WAIT_POLICY=PASSIVE`。A、B 使用全新且互异的输出目录。以下分别作为两次 guard 的子命令。

```bash
args=(--mode diagnostic --gate-days 4 --gate-end 2024-09-30 --threads 16)
python -B -m research.t0_index_alpha.model.run_folds "${args[@]}" --output "$root/A"
python -B -m research.t0_index_alpha.model.run_folds "${args[@]}" --output "$root/B" --phase-trace
```

- 要求无复用，核对两个 `identity.json`、事件 SHA、各板块训练和校准摘要一致。B 的 `phases/diagnostic-*.json` 以 `fingerprint(report)` 签收，`report.summary` 与该次原始摘要相同，绑定 run_id、折回执及重入状态。每次重入另写一份，仅记校验阶段。
- `report.stages` 按调用顺序记录相邻边界的 `wall_ns`、进程 `process_cpu_ns` 和自身 cgroup v2 的 `cpu_stat` 增量，时间计数单位为微秒，周期为次数。每段开头读取已加载库上限和 Arrow 配置，LightGBM 列记录传入参数。无采样线程或等待。缺失计数、计数器回退或不可用池均以 null 表示，不能当作零。
- 比较两次 guard 的墙钟、CPU、峰值和限流占比。门槛仍为 `cpu_throttled_seconds / max(wall_seconds, 1) <= 0.10`。按阶段汇总 B 的限流增量，与 guard 全程差额单列，进程启动、计量初始化、独立回执落盘和退出均可能落在段外。若缺计数、范围不符、对照差异大或限流仅在开启记录时出现，不作归因。若完整记录下树训练段限流为零，即否定该次限流集中于树训练的解释。即使集中，也须另有实际并发证据才可判定线程池重叠。

## 四日历史预测与固定买先探针对账

### 函数复用评核

- 既有 `run_folds._fold` 可能触发拟合。只读已签收的 A 折，核对外部回执、版本、身份、日期集、模型签名和内容摘要，复用 `DevSealedCatalog.read_parquet_bytes` 的行组日期校验。固定四日恰好覆盖原始 f2 文件。没有逐事件 B0、D4b 签收，不用日历简键替换。
- 复用 factor 提交 `fd98625d0b896101d9e04edfeefd60a1fbe23fe5` 的 `prior_probes._pinned/_inputs/_rows/_quality/_publish`。先对前日名册与分数锁定排名，再打开独立签收的成交表。两表须耗尽全键流校验；限定深市买先与对应退出两帧，沪市时钟不进入本比较。逐档整数守恒、确认延迟、未平留仓、按原因汇总复用 `probe_costs.leg/prints/reconcile/aggregate` 及其合成夹具。整户收益接口不适用于互斥探针。
- 沿用 `track_a_factor_factory` 的向上取整规则，按日、板块、绝对或相对目标分别取前日名册和三臂有效预测交集。分数降序、代码升序。2% 头部、2% 至 5% 增量、前 5% 和全交集，另报同一目标下 T 对 R、TR 对 R、TR 对 T 的进入与挤出。分母不随成交变化。单进程顺序扫描压缩表，主要成本为解压与全键核验，内存按常驻预测与单日名册线性计。机上仅持久化匿名签收、排名摘要和分组对账，供主控验收。

### 复现与读数

在固定提交的独立检出下，将上述 factor 提交的 `research/t0_index_alpha` 放在 PYTHONPATH 首位供 `import factor`，随后依次放入模型仓根、`scripts` 及 `因子/algobench/src`。核对两个检出 SHA 和清洁状态，直接调用现有单锁 guard，子命令如下。重入使用完全相同的输出目录。

```sh
python -B -m research.t0_index_alpha.model.cached --output /tmp/wangly-t0ia-model-w7/output
```

`cached.predictions` 只接受 w6 A 的固定回执。四日 `frozen.json` 均落盘后才读取 w8 执行签收。重入重新验签和复算，逐日 `audit.json` 与 `summary.json` 不一致即停。只报告 09:35:05 深市历史机制。原标签为 09:35–09:36 到 11:00–11:30 报价窗，探针为决策后 3 至 6 秒的固定股数买入及 11:20 决策卖出。退出定义不同。344 列缺逐笔实收，前日名册仅假设盘前已知，沪市时钟异常隔离。禁止推导交易资格或账户收益。

`zero_declaration` 是名册未进入三臂交集的数量。每组 `not_submitted` 从完整板块名册扣除该组申请，另报 `not_opened`、`pending` 和余股。费用以千万分之一元计，成交额以分计，冲击已在成交额中。仅完整平仓的净额合计除以对应开仓额合计乘 10000 得 `conditional_bp`，无完整平仓时为空。减同日同板全交集的差值为 `conditional_minus_pool_bp`。各组是互斥模拟，不跨组累加。

## 四日买先留仓估值

### 函数复用评核

- 沿用 `cached.predictions/roster/freeze/lock_day` 与 factor 原版 `prior_probes._pinned/_publish`。按交接单的九个 SHA 核对独立原件，逐日重建四份冻结文件，凭原字节摘要放行。只读 `cached.read_trades` 复核成交，两端费用和完整平仓数值逐组与 `cached.amounts` 对账。原子重入拒绝签收漂移。
- capacity 提交 `1216348819b47cff2fa4cdf4fdad9faec81e55f8` 的 `close_pages.check_pages/RANGES` 校验页覆盖，`inventory._number/_tick` 校验原始收盘价整分。按 `_exchange_stock` 和换码生效日核对交易所身份。双码并存时保留原始排名和两条独立记录，错期代码不接收估值。另按删除错期行后的事前交集计算名单变化，不合并、不补价。
- `close_pages.read_partition` 前三日固定投影额外成交量和成交额。此处只取日、标识和收盘三列，独立 fetch 阶段使用 `algobench.anchors.l1_io.fetch_l1_day/read_l1_day_page` 的 XSHE 单日等值和范围分页、账户共享锁、窗口及行字节预算。四天限定，`commit_bytes` 原子签收分片和同批清单，valuation 只按外部 SHA 读。无跨机数据依赖。
- `probe_costs.reconcile` 的先进先出匹配成本用于部分平仓。已实现净额含匹配买款费用及全部实际卖费，未实现净额含余股实际买费。缺失收盘单列未定价股数、成本、费用和申请数，整组净额、净基点和每申请净元额置空。无实际开仓时基点留空。按目标和名单比较同日同板全池，汇总固定八格、末日两格及前三日六格，不删除空格。单进程按日解压复算，常驻预测面板，四日原价片仅供机上重入，匿名分组供主控复核。

### 固定入口与解释

在 wangly 的独立临时检出中，PYTHONPATH 包含上述固定 capacity、factor 包的父目录、仓根、scripts、因子/algobench/src、lv2_snapshot_workspace/src。用项目 guard 顺次运行，主进程单线程，获取期共享网关按 4 线程整页解析。

```sh
python -B -m research.t0_index_alpha.model.marked --fetch
python -B -m research.t0_index_alpha.model.marked --value "$manifest_sha256"
```

第二条命令的参数取自第一条输出的 reference_sha256。根目录固定为 `/tmp/wangly-t0ia-model-w8`，原价片在 `anchors/raw/reference`，每日冻结、反事实计数、估值和汇总在 `output`。重复执行先验签，缓存完整时不查询。

`net_bp` 按实际开仓额归一，`yuan_per_request` 的分母含未开申请。余股比例分别以买入股数、开仓笔数和事前申请数为分母。各 delta 字段是相对同日同板同目标全交集的差，八格偏离按总体标准差及逐格减均值报告。9 月 30 日与前三日另列。原标签窗口与 11:20 卖出定义不同，缺实收及盘前名单凭证。四日旧代码口径仅供隔离核账，不评价模型优劣。

### score-v1 深市四日早盘分数

| 函数 | 复用与边界 |
|---|---|
| base@9e8a3b99e 的 sources.Reader.footer、intervals、Reader.signed、PINS | 原 Reader.scores 和 gate.adapt 固定在另一组日期。沿用原网关先验全部行组开发期，再验原件摘要，Arrow 只投影本单四日的日期、代码和分数。validation 绑定 D4b。 |
| cached.predictions、roster、freeze、membership 和 marked.alias_check、valid_codes | 复核原折、名册和两代冻结摘要。保留全名册的缺分，按日期排除错期身份。仅取相对目标，不读取成交或收盘。 |
| 305adb265 的 prepare_scores.native、sim.cpp ranks、panel.hpp tails 与 base.gate.select | 有旧成分与前收签收的重合日按旧场内池复核原生 C++ 排序。四日另在有效分数名单核对全深市顺序和向上取整。日板共同池独立计算，不能从名册推断历史持仓。 |
| base.gate.immutable、scripts.t0_stage0_contracts.encode、factor.prior_probes._pinned | 只发布确定字节。重入按外部摘要复用四日旧分数投影，逐日验签，不访问网关。 |

09:35:05 是共同执行接口时刻。旧档仅有早盘通道，旧适配器标注 09:35:00，缺逐行实收、特征就绪、折与标签成熟证明。344 列原始输入缺逐股实收与可用证明。所有 ready_ns 留空，日片仅用于历史诊断。关 T 由账簿独立关闭交易，B0 仅作额外对照。


复验时将只读 base@9e8a3b99e、capacity@121634881、factor@fd98625d0 各自的
`research/t0_index_alpha` 加到 PYTHONPATH。沿用上节服务环境、单锁守护和单线程配置。
以下命令为守护内负载。首跑在独立目录执行，核对返回的 summary 摘要及其中 projection_sha256 后重入。

```bash
r=/tmp/wangly-t0ia-model-w9
python -B -m research.t0_index_alpha.model.scores --output "$r/output"
python -B -m research.t0_index_alpha.model.scores --output "$r/output" --projection-sha256 "$projection_sha256"
```

只外传 output/summary.json 和资源回执。逐股日片位于 output/YYYY-MM-DD.json。
paired 仅含 D 与 T 都有分数的代码，缺共同池为 null。native 按各臂自身的有限预测统计。
controls_on_common 在主比较交集内逐臂保留有分数的对照，all_five 给出全臂同时有分数的个数。

### 同一固定股数下的名单差额

| 复用入口 | 边界和补充 |
|---|---|
| scores.board_report、cached.roster、marked.valid_codes | 按 score-v1 复验日片、前日名册及 D/T 各段摘要，仅保留共同有分的代码。新组合 M 固定 D 头部，从 T 全序列排除该头部后按顺序取足新增。 |
| scores.publish、prior_probes._pinned | 四日全部入选和共同池一次冻结为私有文件。锁定后才可读固定成交及原价收盘。重入逐字节校验。 |
| cached.read_trades、probe_costs.reconcile、marked.load_closes | 只读原机成交签收和按日原价缓存。固定 09:35:05 买先申请 100 股，11:20 尝试卖出。未开不补位，未平不预支卖费。 |
| marked.mark、cached.amounts | 复用已实现、余股估值、完整平仓及两端整数费用。新增日板全池参照、换入换出差额和按已成交腿每股一分的额外压力，固定成交量及已发生费用。 |

本项只核对历史固定量差额。共同池定义及冻结时刻不依赖成交和估值。按日板以全池每元实际开仓净额乘本组实际开仓金额计算基准，另列等申请数基准。跨日、跨板先分格计算超额再相加。缺估值时相关净额及比较留空。未开仓的实际贡献为零。

固定上节签收版本和解释器，守护内运行 `python -B -m research.t0_index_alpha.model.paired`，重入原命令。
工作目录为 wangly 的 `/tmp/wangly-t0ia-model-w10`。locked.json 仅留原机，summary.json 为匿名回执。
days 按日期及 00、30 两板分组。periods 提供前三日、最后一天及四日合计。
每组 head、extension、top5 对应头部、纯新增及两段合计。差额以左侧减右侧，in 和 out 为各段各自的集合差。
金额后缀 cents、1e7、yuan 分别表示分、千万分之一元和元。净额归一分母为实际开仓金额，完整平仓单独列示。

### 深交所历史排序资格

| 入口 | 适用范围 |
|---|---|
| base@9e8a3b99e 的 Reader.footer、part、dev_groups | 延续 Reader.roster 的签收和列块范围，仅对本次四日相交的纯开发期行组投影 date、code、csi2000。Arrow 加四日谓词，校验 gate2 的 ETag 和页脚。 |
| 同版 Reader.daily、pool | 私有加载同版函数并绑定本单四日，保留月档验签、日期谓词、退市和正权重定义。只有 2024-09 档。 |
| 305adb265 的 sz_native/prepare_sz.stock_days、sim.cpp ranks、w1_three_engine/panel.hpp tail、prefund_plan.hpp | cashfive_grid 的 priority2_5_c3 走 morning/pre/sz，D4b 买分。前日正常标志和双通道共识关闭。先筛选后全深市排序，再按执行时旧股约束申请。codes.txt 按代码升序确定序号。 |
| base.gate.select、gate.immutable | 对每组重跑已验签的历史排名二进制，核单市场向上取整与并列处理。只用 W9 已签收日片按交易所原代码连接。固化四日投影供离线重入。 |

原 stock_days 要求累计因子为正。因子由 2024 年 5 月起的有效比例连乘，单月原始因子不能证明逐股累计值。沿用 gate2 正值谓词代理。未核实的实际库存及完整旧评分掩码不进入资格判断。历史替代增量留空。

依赖 base@9e8a3b99e 的 research/t0_index_alpha 加入 PYTHONPATH。服务环境单进程单线程，guard 单锁、16 核上限、100G、零交换。在独立检出根目录用下列守护内命令。第二次传入首次核对的 projection.json 外部摘要。

```bash
python -B -m research.t0_index_alpha.model.eligibility
python -B -m research.t0_index_alpha.model.eligibility --projection-sha256 "$pin"
```

wangly 的 /tmp/wangly-t0ia-model-w11 内 projection.json 和 orders.json 仅留原机。
summary.json 和 digests.json 只含计数、身份及摘要。D 为可从签收日片恢复的旧分参照，common_D 和 common_T 为同池对照。
head_sha256、top5_sha256 为有序六位代码字符串数组的 UTF-8 紧凑 JSON 摘要，无空格无换行。
order_sha256 为 gate2 的完整前 5% 代码按 LF 分隔且无尾换行的摘要。

### 累计复权因子与排序资格

| 复用函数 | 适用范围 |
|---|---|
| 305adb265 的 sz_native/prepare_sz.stock_days | 原函数固定 17 个月和风险、行业等数据。独立入口只保留从 2024 年 5 月起按代码日期排序的因子链。用原提交未改写的 stock_days 函数和隔离的合成依赖逐值差分。scripts/factor_candidates_tplusone 的直接前填不能还原首个有效比例的回退。 |
| 同版 day_project | 优先读取原 52 列二进制日片的代码轴、累计因子和参考价，逐日核原 key_sha 与列签收。prepare-audit.json 的跨日汇总不能替代四个独立签收。 |
| base.sources.Reader.footer、intervals、signed | 缺逐日原件时由主控另单选用原签收五月至九月月档，先核所有月界，再读已签收对象并仅投影深市必要列。 |
| eligibility.signed、picks、digests、publish | 重验原四日名单与排序，按有限正因子过滤后仍按深交所统一排名，仅输出差异与摘要。 |

cashfive_grid.priority2_5_c3 使用 morning/pre/sz、priority2，不开共识和 prior_normal。sim.cpp ranks 筛正权重、正参考价、正累计因子、未退市及有限分数。stage1a_ledger.cpp 的 positive 同时要求有限。
上市日期参与 executable，未进入该排名谓词。prefund_plan.hpp 在排名后用 old[i] × factor 核可用老股，因子为正不证明有库存。

同机复验在独立检出中加载 base@9e8a3b99e 的 research/t0_index_alpha 和仓库根。先核 W11 原机目录、签收件与单锁守护环境。守护内负载如下，输出目录须用独立绝对路径。

```bash
mod=research.t0_index_alpha.model.factor_check
python -B -m "$mod" --out "$out" --daily "$old_work" --daily-proof "$proof" --daily-pin "$proof_sha"
python -B -m "$mod" --out "$out" --verify "$result_sha"
```

首选原工作目录下的 codes.txt、joint-codes.txt 和 projection/YYYY-MM-DD.bin。独立验签的 JSON 包含 history、codes_sha256、days。days 按四日键保存原 day_project 的 day、rows、key_sha、column_sha，使用索引 0 和 2。保留原始目录只读，不可拿待验文件自行计算摘要充当签收。
若无逐日签收，在后续获授权的原机单独以 `python -B -m "$mod" --out "$out" --warmup` 启用五个已签收月档的只读路径。已提供的签收不符即停，禁止自动切换。两条路径各自产生 factor-check.json。相同参数重跑逐字节核验，--verify 只核验已有回执的外部摘要与身份。

复核测试需要本机 Git 对象 305adb265 和 base@9e8a3b99e 的导入路径。通过 scripts/run_windows_pytest.py 运行 test_factor_check.py。合成依赖为原函数固定的 17 个清单位置提供五个月数据和 12 个空表，不访问真实表。输入无穷值拒读，缺失值按原算法处理。stock_days_positive_check 记录当日原生产端正值条件，最终资格另按有限正值过滤。

run_cashfive_server.sh 钉住的 d4b.scores 整体散列不能单独证明四日有效掩码。须追加绑定旧母件的逐日 XSHE/morning 有序键、有限分数掩码、分值摘要和对照轴，另列日片外键、换码及缺分交集。不接受按位置拼接或用库存补分。

## 308 日折外预测预检与按日恢复

仅覆盖深市早盘买先。先验签同机材料，按日登记覆盖，保留原分数单位、日期和身份。这里不做选股、换码、收益计算或账户结算。日历独立于成交。没有有效分数的日子保留，缺一天文件即停。交易数在本模块为 null，账簿须按这份日历左接已签收的成交记录，单独确认零成交日。

| 复用位置 | 决定与边界 |
| --- | --- |
| `comparison.folds/_history`、`shards.Source.panel/_strict` | 425 日，87 日训练、30 日校准、22 日预测，14 次滚动。训练和校准分别剔除成熟日到达下一段的标签。签收的时钟日片、标签日片先验日期行组，标签另核成熟日期行组。 |
| `run_folds._events/_fold` | 沿用六组原预测和折断点。strict 仅表示输入按严格契约验过。两种输入均未记录逐模型历史预测完成时刻，输出统一保留 diagnostic_score_bp，prediction_completed_ns 和 score_bp 为空，usable 为假。模型内部拟合成功不产生交易资格。 |
| `scores.cache/archive`、`cached.predictions`、`base.sources.Reader` 的历史签收 | 复用 W9 投影结构、原 B0/D4b 签名、308 日历摘要及 W6 折回执。前两个模块限固定四日。新增 `oof._legacy/_events` 只接同机签收文件，逐折核验事件、模型签名和成熟上界，不调用训练或取数。原归档的 09:35 标记不能移作 09:35:05 就绪证明。 |
| `dev_catalog`、`shards.date_bounds`、`algobench.ml.artifacts.atomic_write_bytes` | 先查路径、行组日期再核原件 SHA，Parquet 下推请求日。先落原分数与事件，再原子发布按日回执。重入核日片 SHA 和签收身份，完整日不再解码原预测，未签收日可重建。 |

### 原机复验

仅在获租原机的锁定检出内执行。按项目规约确认单重锁、容量和 16 核 100G 零交换，峰值含 tmpfs 不超过 85 GiB。先独立验签 `$calendar` 所指的原 344 collection.json 和输入清单。下列 Bash 命令中 `$run` 为全新独立目录，`$source` 为同机原归档目录，含 validation.json 及两份 morning Parquet。优先使用已有全期投影时，把 `--archive "$source"` 整对替换为 `--cache "$projection" --cache-sha256 "$seal"`。两阶段使用相同来源类型。W9 projection 只有四日，不能充作全期清单。

```bash
export SIRUI_EXTRACT_WORKERS=0 SIRUI_COMPUTE_WORKERS=1 SIRUI_WORKER_INTERNAL_THREADS=16
source scripts/server-env.sh
export OMP_WAIT_POLICY=PASSIVE
guard=(python scripts/run_guarded.py --cpu-quota 1600% --memory-max 100G --memory-swap-max 0)
adapter=(python -m research.t0_index_alpha.model.oof --calendar "$calendar" --archive "$source")
"${guard[@]}" --name model-days-gate --manifest-out "$run/days-gate.guard.json" -- "${adapter[@]}" --fold-root "$gate_folds" --summary-sha256 "$gate_sha" --gate-end 2024-09-30 --output "$run/days-gate"
```

`$gate_folds` 指向含 identity.json、summary.json 和折文件的模式目录，`$gate_sha` 为独立签收的 summary.json SHA256。允许完整 308 日或恰好覆盖工程门的原折。若只验 B0、D4b，去掉两个折输入参数，回执明确 has_new_predictions=false。全期须先过同参工程门和独立审阅。以下全期命令重入时复用同一输出目录，guard 回执用不同的 `$attempt`。

```bash
"${guard[@]}" --name model-days-full --manifest-out "$run/days-$attempt.guard.json" -- "${adapter[@]}" --fold-root "$full_folds" --summary-sha256 "$full_sha" --full --output "$run/days-full"
```

输出中 `legacy/YYYY-MM-DD.json` 和可选的 `events/YYYY-MM-DD.parquet` 为机内原始分数和事件。根目录的同日 JSON 仅有计数、缺证标记和摘要，summary.json 登记全体日回执。只保留原始键，旧分数缺失不填零，按日身份和事前资格仍需下游独立名册证明。

### 缺少完整新预测时的计算预算

仅经主控确认原预测无法复用并另行调度时，按下列命令做计算门。完整预测将两个 gate 参数换成 `--full`，更换 guard 名称、回执和输出根目录。重入沿用原折目录。不得拼接四日预测代替完整折。

```bash
"${guard[@]}" --name model-fit-gate --manifest-out "$run/fit-gate.guard.json" -- python -m research.t0_index_alpha.model.run_folds --mode diagnostic --gate-days 4 --gate-end 2024-09-30 --threads 16 --output "$run/fit-gate"
python scripts/verify_guard_efficiency.py --guard-json "$run/fit-gate.guard.json" --workers 1 --threads-per-worker 16 --memory-scaling resident_linear --gate-memory-units 389683 --full-memory-units 398555 --projected-full-wall-seconds "$fit_seconds" --has-stage-checkpoint --watch-max-hours "$watch_hours" --out-json "$run/fit-efficiency.json"
python scripts/verify_guard_efficiency.py --guard-json "$run/days-gate.guard.json" --workers 1 --threads-per-worker 16 --memory-scaling resident_linear --gate-memory-units 4 --full-memory-units 308 --projected-full-wall-seconds "$days_seconds" --has-stage-checkpoint --watch-max-hours "$watch_hours" --out-json "$run/days-efficiency.json"
```

两个入口分别测量。拟合门使用锁定 344 列、单折不限行、历史 117 日。W6 脱敏回执记录门内 389683 行，最大折 398555 行，须先复核行数。拟合墙钟按一次启动、加载乘 (139+13×159)/157、逐折拟合乘面板与训练行数比的较大值后累加、发布按 879254/11339 比例计算。W6 两次旧版外推 321.68 和 318.32 秒，仅供排期。按日入口独立计时，保守按 308/4 倍外推墙钟和常驻内存，另核最大折行数及落盘空间。用当次实测填入 fit_seconds、days_seconds。超过三分钟交项目监听，watch_hours 至少为外推小时的两倍。合成测试和旧版结果均不能签发新版本准入。

目前还需独立的逐源实收与特征可用证据、逐模型预测完成时间、原 B0/D4b 训练及校准成熟上界、完整历史有效掩码和同日股票身份，以及严格目标的决策后成交与成熟凭证。已知 344 的解锁时点等于决策时点，不能据此假定推断耗时为零。

## 冻结预测日片的排序与覆盖核验

输入只认 W19 首次冻结、归档与同版逐日来源签收。输出只作历史诊断，不接交易或账户。
名册指原始 344 行键。八组分别按有限分数排名，另列共同有限分数交集。旧分数及其缺失状态可能带入当日成交筛选，故共同池不能证明事前可选。名单先按全日历逐日落盘签收，再读取报价及状态，缺标签不补位。按日、板块、模型和分段独立计数，固定分数降序、代码升序，向上取整。报价只算历史中价标签，09:35 起点早于决策 5 秒，原始输入实收与预测完成时间未知。冻结历史臂为月度训练，新臂为 22 日滚动，不能推断同折优势。

| 函数级评核 | 使用方式与验证 |
|---|---|
| oof._load、read_frame、shards.date_bounds、run_folds.fingerprint | 直接复用重复键拒绝、日期、原始字节和摘要校验。签收上界再收紧至单日，固定 W19 原件摘要。 |
| shards.Source._factors / _quotes、_day_table | 复用 344 列及有效报价条件。读者限制 W19 逐日锁定对象，另查成交状态和缺证集合，不进入训练。 |
| scores.order、cached.freeze | 原实现依赖四日外部模块或三臂专用结构。以等价稳定排序扩展为八臂、原生与共池两套名单，用原函数差分测试。 |
| track_a_factor_factory.compute_causal_stock_slot_sigma_bp | 使用同槽原函数对照，当前日及未来投毒。只用此前 20 日重建独立先验，首日另读必要的历史键及同版报价。 |
| t0_wave3_joint_oof.orchestrator.MARKET_REGIMES_308D | 复用六段体制，另列两个九月与全期。 |
| algobench.ml.artifacts.atomic_write_bytes | 逐日原子签收，独立目录重入只接受一致的身份、名单和产物。 |

单进程、单日 344 列和 20 日滚动历史，按日释放事件与原始矩阵。工程门与全期保持相同线程、无限行、streaming_bounded。预计主要开销为签收原件读取、日片解码及排序。原机保留逐日名单供独立复核，只回传匿名分组汇总和哈希。

在同机已验签 W19 原件上，使用同一守护配置分别执行以下命令。完整运行须先验收门测；恢复时重复同一命令，已签收日片只校验，不重新取原件。

```bash
python -B -m research.t0_index_alpha.model.frozen_rank --gate
python -B -m research.t0_index_alpha.model.frozen_rank --full
```

输出位于 `/tmp/wangly-t0ia-model-w20/{gate,full}`，`plans` 和 `results` 留在原机。汇总 `summary.json` 的 `data.groups` 依次按体制与板块（00、30 或 all）索引。native 表示各自有分数的股票，common 表示八组均有分数的股票。head、extension、top5 表示头 2%、2–5% 和全部前 5%。每个模型减 B 或 D 的 in/out/shared 分别为新入、被挤出和重叠；vs_native 是共同池相对本模型原生入选的变动。n、seen、missing 分别为原名单、有效标签和缺标签数量，observed_mean_bp 按有标签的股票日等权。两个 9 月属于额外切片，不与六个体制重复加总。

## 冻结替换与双端证据

只读 W20 已签收的每日原池和共同池头部、扩展名单。对 T_relative_bp、D4b、B0 两两求交及双向差集，保留各自申请数。日板固定，分体制与两个 9 月另报。缺证不补位，不计为执行失败。

| 入口 | 复用与边界 |
| --- | --- |
| frozen_rank.SignedReader、shards._day_table、oof._load | 先核 W20 锁和 W19 日清单。只投影已签收的 morning 报价日片，逐对象核版本、页尾、日期和摘要，核原键集。使用 W20 名单与结果摘要，不调用排序、训练或取行情入口。 |
| paired.settlements、settle、marked.mark、factor.probe_costs | 仅核 W9 签收与 W10 锁定名单，逐格验回已有 W10 结果。原机四日固定 100 股买先、11:20 尝试卖出，十档逐笔、费用及收盘估值沿用原签收。剔除错期别名的执行证据，保留申请缺口。 |
| evidence.cell、windows、gap、fixed | 每侧独立统计，同一证券日只配原始键。窗口假设与十档回放分开。缺任一执行记录或未平缺收盘则对应整组净额为空。 |
| frozen_rank.seal、strata | 逐日原子断点，绑定版本、日期、上游摘要。中断后原命令续缺日，损坏停机。按日释放报价和名单，只常驻固定四日探针及匿名汇总。 |

先在同机验证 W10 的三个依赖检出和本模块固定提交。沿用 W20 的单重锁 guard、1×16、亲和 0–14、100G、零交换和 streaming_bounded，单日不限行。以下为守护内负载，第一条重复核对无改写后方可执行第二条。

```bash
prior=/tmp/wangly-t0ia-model-w10
export PYTHONPATH="$prior/base-src/research/t0_index_alpha:$prior/capacity-src/research/t0_index_alpha:$prior/factor-src/research/t0_index_alpha:$PYTHONPATH"
python -B -m research.t0_index_alpha.model.evidence --gate
python -B -m research.t0_index_alpha.model.evidence --full
```

原机 /tmp/wangly-t0ia-model-w21 的 gate、full 各自签收 summary.json。data.daily 按日期和板块给出两池各段，window 数组依次对应 daily_parts、daily_fields。n 为全部名单，seen 为有有效标签数，no_long 记录整个入场窗无卖价，窗口内局部缺档无法逐笔辨认。unique_changes 是两种池、两个分段下 T 对两基准所有换入和挤出的去重并集。probe_keys 只表示固定探针记录覆盖。

窗口从 09:35 开始，早于决策 5 秒，退出窗为 11:00–11:30。均价可能包含涨跌停代填，不证明限价可成交、逐档深度或预测已就绪。设开平中价 x、y，入场卖一均价 a、退出买一均价 b，等开仓金额下将中价变动依次扣除入场价差 (y/x−y/a)、退出价差 (y−b)/a 及双端费率 0.00009+0.00059×b/a。各差额折算 bp。in_minus_out 按各侧可观察股日等权，complete 标记双方完整性。mid_bp 为中价假设下抵消替换差额所需的额外成本，residual_bp 为已扣窗口价差及费用后继续抵消差额所需的成本，每一万元对应同数元，负值表示需要节省的成本。均非收益估计。

probes 的金额单位随字段名标注，1e7 为千万分之一元。matched_gross_cents 是实际回放卖款减已配对买款，impact 是相对首档的扫单额外成本，已含在货款内。tick 为每腿每成交股另加一分、费率对应原费用不变。零开仓与未平按原因保留，no_fresh_book、same_r 仅描述回放缺帧，禁止推断真实未成交。固定探针没有独立委托限价或账户级可卖库存凭证。四日 W10 使用 W6 的 T 分值及前日名册，W20 使用 W19 折外分值，按键核对两版名单，不转移分值。

## 前日权重与冻结差异

使用 W20 签收的 308 日交易轴，逐日前移一格，首日对应 2024-06-28。固定使用 wangly 原仓 reports 下的五个区间表、首日种子及 12 个已签收单日字典。以原交易所后缀和原代码精确匹配，不换码，不归一，不补位。区间表与字典重合时核沪深同键及精度，取区间表一次。调仓代理、盘前发布、实际持仓和可卖量分别待验。四日旧名册只把原始成员标志映射至下一交易日，忽略模拟等权。

| 函数 | 复用决定 |
| --- | --- |
| audit_csi2000_zero_recovery.response_rows、capacity.day_source._legacy | 原读者目录与范围不同。沿用双摘要与 Git blob 验证，按 W16 清单在解压前核路径、生产脚本与日期端点，只解析指定开发区间。种子与区间说明件按原 CRLF 核摘要，压缩和明文原字节验签。 |
| capacity.coverage._weights | 原函数要求严格正值并分配量化尾差。这里保留零、空、无行和缺日凭证，Decimal 原值乘 97,000,000，仅按小数权重假设。 |
| evidence.partition、locked、frozen_rank.seal、strata | 仅读取 W20 排名锁，不读取分数。每个交易日冻结两板两池两段三类键和前日掩码，全部签收后读取 W20、W21 结果。 |
| exposure.measure、group_report | 复核中价逐键和 W21 组内总和。按侧分别保留原数、可观察数、权重状态、日均及候选名义金额。逐日等权差仅在双方有相应分母时计算，另列天数。 |

同 W21 环境、三个依赖版本及守护配置，设置 GIT_NO_LAZY_FETCH=1，禁止任何数据接口。四日门用 2024-07-01、08-08、09-12、09-26，锁定同样的区间表和字典，单进程、16 线程、无行上限、streaming_bounded。只常驻固定来源及有限汇总，名单与结果逐日读取。重复原命令核验断点，源件、掩码或结果签收异常即停止。

```bash
python -B -m research.t0_index_alpha.model.exposure --gate
python -B -m research.t0_index_alpha.model.exposure --full
```

原机 /tmp/wangly-t0ia-model-w22 下 gate、full 各自保存 masks、lock.json、cells 和 summary.json。明细不出机。data.daily 的 cells 按 parts、fields 顺序储存，needs 给出差异名单中正权重且缺同版探针的键集指纹。data.needs 为去重股日数，缺前日凭证另列。正权重只是下一步需核可卖股数的候选，名义金额为每个有凭证日原权重乘本金，跨日相加不可当作账户规模。

W20 的逐股板内相对中价加回该日板原池中价均值，按 W21 同键合计验证。W21 仅有日板、池、分段和方向内的窗口金额合计与 no_long 数量，不能把组均值赋给个股。在每一格内按原中价和缺档数计算可能的最小、最大贡献，允许缺档与缺标签重合。无卖一的整格、混合格、未见整窗缺卖一的格分别给出原分母下的净窗口差贡献。混合格整体不能归因于缺档股，局部代填及退出单侧缺档无法识别。positive_net_bp 只在全部已观察正权重子组能精确分离时赋值。不得将窗口假设、候选金额或未覆盖股日解释为实际成交、净收益或容量。
## 等额替换的窗口成本核对

| 复用入口 | 用法 |
| --- | --- |
| exposure.preflight、selections、evidence.locked | 按 W20 锁定的交易轴和名单逐日核 W22 掩码。沿用两板原始分区，汇总到同日同池同段后才配平。 |
| frozen_rank.seal、oof._load | 按日保存换入与挤出的原金额和缩小系数。名单和金额全锁后才打开报价。日断点绑定前件、版本及日对象，重入不覆盖。 |
| evidence.parents、quote_object、frozen_rank.SignedReader、shards._day_table | 只复用 W21 同一日键，先核日期、版本锁、页尾和整件摘要。四日门缓存留原机，整段仅补读缺片。 |
| evidence.windows、window_stats、frozen_rank.strata | 原价差与费率逐项回核 W21 两板三个集合。按原六体制、两年九月及剔除急涨段分报。新增按正权重名义元拆分的计算，复用 W22 股日数及中价额校核。 |

单进程 16 线程、无行上限、streaming_bounded，同一守护配置。四日门取 2024-07-01、08-08、09-12、2025-09-04，覆盖种子、区间和字典来源。重入复验和工程准入后再验有前日凭证的 109 日。

```bash
python -B -m research.t0_index_alpha.model.attribution --gate
python -B -m research.t0_index_alpha.model.attribution --full
```

每日逐股使用前日原始小数权重乘 9700 万元。raw 保留原两侧金额，matched 仅将较大侧同比缩小至较小侧，unused 是各侧未分配的名义金额。金额差为换入减挤出，窗口净差等于中价差扣入场、退出价差和双端费用各自的差额。每万元折算一亿元本金 1 bp。逐日双边可比要求两侧均有正金额且报价完整，缺项留空，另报覆盖。未获前日凭证的日期不自动填零。

原机 /tmp/wangly-t0ia-model-w23 的 gate、full 下保存日计划、金额锁、日结果和匿名 summary.json。逐股标记只留原机。no_long 表示入场整窗缺卖一。mixed 按 W21 原日板方向组含部分 no_long 定义，包含其中已识别的缺档股，与 no_long 不能相加。其他个股仍可能在部分时段发生涨跌停代填。首窗早于决策五秒，权重不证明可卖库存，窗口均价不证明成交。

## 三套完整名单与闲置现金

| 入口 | 复用决定 |
| --- | --- |
| exposure.preflight、evidence.locked、attribution.prepare | 先按 W20 的日期和两板完整排名验 W22 前日掩码，再逐项对照 W23 已锁的日计划。按三方七个不相交集合保留正、零、空和无行，禁止从差异名单推断共有权重。 |
| frozen_rank.seal、oof._load | 把每日原名义金额、两种分配比例、期初闲置现金先写入独立计划，锁全批摘要后才核价。日断点绑定计划与缓存版本。 |
| evidence.parents、quote_object、shards.date_bounds、_day_table | 只用签收清单及 W23 原机 cache 的日文件。校验日期行组、长度、摘要和代码轴，不调用带联网回退的 get_frame。 |
| evidence.windows、attribution.amounts、distribution、frozen_rank.strata | 沿用窗口公式、整窗缺档标签、日统计和预定义体制。增加三方完整资金对照和对 W23 的差额核算。 |

每个交易日独立，97,000,000 元乘前日小数权重，买费率 0.00009。own 对各名单分别取名义额和 3,000,000 / 1.00009 的较小值，equal 取三者中最小值。均只同比缩小，关 T 留存 300 万元，窗口增量为零。无前日凭证的日期留空。仅比较正权重部分，其他状态另列。连续金额不能证明可卖股数、整手申报或实际成交。

同 W23 依赖与四日门，单进程、16 线程、无行上限，逐日读写，内存模型 streaming_bounded。原机 /tmp/wangly-t0ia-model-w24 下 gate、full 分别运行同命令复验重入。

```bash
python -B -m research.t0_index_alpha.model.cash_windows --gate
python -B -m research.t0_index_alpha.model.cash_windows --full
```

head 与 top5 分别对整个前 2% 和前 5% 计价。increment 为后者减前者，等于新增段在新比例下的贡献加头部因比例变化的贡献。对照 W23 时先还原独有部分的差额，再加入共有部分按不同资金比例计价的差额。top5 对照基点为 W23 两段配平差之和，跨段共有股按完整名单重新划分。闲置现金不计利息。向量顺序见 fields，单位元，每万元折合一亿本金 1 bp。no_long 为其中入场整窗缺卖一的贡献，局部或退出缺档代填无法逐股识别。报价窗早于决策五秒，指数及整户结果均未知。

## 首个实收十档的固定量核证

| 函数 | 复用与约束 |
| --- | --- |
| cash_windows.book、frozen_rank.seal、evidence.locked | 只以 W24 原机前日正权重、共同池头部 own 计划计算三方金额。验 109 个逐日代码摘要与 5034 个并集股日。按 T 是否压缩及七种事前重合关系分层。 |
| exec@b70d39664 relay_page.cpp、doris::ResearchGateway、execution::Tape::arrival | 保留固定版本的网关、账户共享限流、43 列、单股范围和 4 MiB 内及 5 万行的单次读取上限。原程序只有 9 月一日下午，构建时验证源摘要，单独生成四个指定交易日两个整秒的窄入口，原树只读。D < E < R ≤ D+6 秒，R ≥ D+3 秒，因此事件页 [D,D+6 秒) 覆盖末端实收批次。 |
| exec.relay_probe.once、match、close_audit.sweep | 每页发起前持久标记，异常或摘要不符不重取。对可见十档逐层消耗，订单方向最远可见价只用作场景边界，缺独立限价、实际就绪和可卖旧股证据。按 W8 股数规则，不足一手的买入股数留存。 |
| cash_windows.cache、evidence.windows | 锁定样本后才接同键 W23 报价窗。窗价与固定量探针分开，未见有效入口或出口留未知。金额为分，费和扣费额为千万分之一元，额外每腿一跳按成交股数每股一分，费率沿用原成交。 |

2024-12-16、17、20、25 各日仅 TDB 和 T 独有两层，各取 T 分配最高者，平分按原代码升序。原机临时目录 /tmp/wangly-t0ia-model-w25，独立依赖 exec-src 固定 b70d3966419b0d2cc2e10767ee3c52f6fbd443b8。按 W24 运行环境将 exec-src/research/t0_index_alpha 放在 PYTHONPATH 首位。单重锁 16 核、100G、零 swap，单进程串行有界页。先运行构建和不查询的四日门，验计划和重入后方可传已签摘要；verify 仅离线。

```bash
bash research/t0_index_alpha/model/build_depth.sh
python -B -m research.t0_index_alpha.model.depth_probe gate
python -B -m research.t0_index_alpha.model.depth_probe run --admit-sha "$GATE_SHA"
python -B -m research.t0_index_alpha.model.depth_probe verify --admit-sha "$GATE_SHA"
```

plans、pages、details 及编译产物只留原机。只交付层级汇总、日期计数、摘要和守护回执。诊断用买先 100 股，09:35:05 和 11:20:00 各一页。16 页上限不因失败或缺帧增加。

## 四日事前报价与限价核证

| 入口 | 复用决定 |
| --- | --- |
| depth_probe.roster、select，frozen_rank.seal | 验 W24 四日 own 名单与 W25 逐日键和已选八键。各臂日内无重复，同一股日只读一次。 |
| doris_select、doris::ResearchGateway、exec relay_page.cpp 有界读取 | 锁定版 snapshot 强制 code_range，codes 在范围页仅作本地过滤。先用非连续合成代码验证无范围被拒及范围包含间隙。只准原八键单股各两页事前，禁止事后查询。 |
| exec.relay_probe.once、match，depth_probe.decode、pairing | 逐页绑定计划，预写一次性标记。事前按最后合规实收定限价。先锁全体事前记录，再只读 W25 原始事后页回放首帧，核固定量结果。每个独立臂只消耗一次可见深度。 |
| cash_windows.cache、evidence.windows | 对齐早五秒的原报价窗。名义金额、成交金额与完整平仓交集分列。不以窗口补缺或判优。 |

新增限价尝试独立登记。前六秒仅取 E 在 [D−6s,D) 且 E<R≤D 的最后实收，同刻多帧、无有效卖一或买一均不向前补。以各自 W24 已分配本金为上限，计买费后买单不超过其原含费预算。买入及卖出申报按 100 股向下，部分成交的余股保留。委托价等于相应事前对手最优价，只能核同帧相对价格约束。真实价格笼子、涨跌停板状态、信号就绪、库存与历史委托限价未证。数量单位股，价款为分，费用和条件净额为千万分之一元，窗口金额为元。额外一跳每股每腿一分，原费用固定。未平没有终值。

在 wangly 的独立目录 /tmp/wangly-t0ia-model-w26 下，锁定依赖沿用 W25 的 exec-src 和 depth_page。沿用 W25 解释器和导入路径，将业务仓切换为本版本，TMPDIR 指向本目录。下列命令分别在项目 guard 内运行。gate 和复验均不取数。独立验签通过后，check.json 绑定 gate_sha、queries=0、prior_only、reentry 和有序 plans 摘要。仅 prior 入口允许查询，每页一次。事前冻结后使用 offline 和 verify 读取已签收页，不重复取数。

```bash
bash research/t0_index_alpha/model/build_prior.sh
python -B -m research.t0_index_alpha.model.prior_limits gate
python -B -m research.t0_index_alpha.model.prior_limits prior --admit-sha "$GATE_SHA"
python -B -m research.t0_index_alpha.model.prior_limits offline --admit-sha "$GATE_SHA"
python -B -m research.t0_index_alpha.model.prior_limits verify --admit-sha "$GATE_SHA"
```

lock、pages、prior 与 details 仅留原机。分组金额按各臂单算。未核证的 201 股日只纳入分母和原窗口对账。limit_loss 是同量十档在移除限价时多看到的股数，depth_loss 是即使扫尽可见深度仍缺的股数，两项不重叠。未平股成本按该笔开仓均价含买费分摊。

### W27 四日范围页与事前限价复验

`range_limits` 继续 W26 的同一执行尝试。沿用 W26 工作环境，业务检出和 TMPDIR 切至 wangly 的 `/tmp/wangly-t0ia-model-w27`，使用 W25 的 exec-src 与 depth_page。入口直接复用 prior_limits.parents、latest、order、replay、collect 和 depth_probe.decode。原八键以原 32 页经过相同 Arrow 分组、时序与扫档函数，核对原订单、固定量及按手数回放。新增部分按 00 和 30 分区，旧键两侧独立调用 QueryPlan.for_research。snapshot.external_snapshot.external_gateway 绑定事件列，snapshot.io.load_table_code_range 使用共享账户守护和单路查询、4 线程 Arrow 整页解析。两时点同方向的六秒半开区间取并集，时点之间不读。返回页只记完整性计数、耗时和摘要，目标行、计划和订单限原机保存。

每阶段均在独立 guard 内执行。四日 gate 不取数，复验同一摘要后独立签收 check.json 的 gate_sha、queries、reentry、plans 和 gate.efficiency.json。pre1、post1 各取首日，分别审查首日实耗与总余量，再签发 pre-permit.json 和 post-permit.json，绑定 gate、pilot 文件摘要及 allowed。pre 固化全体 209 股日限价和申请股数后才允许 post1。每页先独占落启动凭证，无完整签收则停。已签收页重入核摘要，不再请求。核完只需运行 verify，缺页即停。

```bash
python -B -m research.t0_index_alpha.model.range_limits gate
python -B -m research.t0_index_alpha.model.range_limits pre1 --admit-sha "$GATE_SHA"
python -B -m research.t0_index_alpha.model.range_limits pre --admit-sha "$GATE_SHA"
python -B -m research.t0_index_alpha.model.range_limits post1 --admit-sha "$GATE_SHA"
python -B -m research.t0_index_alpha.model.range_limits post --admit-sha "$GATE_SHA"
python -B -m research.t0_index_alpha.model.range_limits verify --admit-sha "$GATE_SHA"
```

summary 按日、臂和七分层列示。request_fen 按事前买限价乘申请股数，reserved_1e7 含买费。fees_1e7 仅计已回放成交股，matched_yuan 含部分平仓按实卖股数分摊的含费成本，matched_tick_yuan 对已配对股数每腿额外一分。pending_cost_yuan 只含开仓成本，未平估值、信号就绪、真实可卖库存和原始委托均保留未知。全日条件回放不代表整户收益。

## 四个独立交易日的冻结回报导入

`sealed_import` 只在原机用 W27 的原始签收文件做条件账。复用
`prior_limits.parents` 核 W24 金额、W25 旧页及日键，`shards.date_bounds` 核日片页尾，
`frozen_rank.seal` 原子落盘。W26 的事前页和 W27 范围页分别验摘要，禁止重新生成成交。
`build` 依次调用 `entry`、`response`、`exit_plan`、`response`、`terminal`，
用整数和分数独立检查限价、费用和部分平仓成本。四天同时驻留，工程门和导出均用
1 个进程、1 个计算线程、resident_linear、4/4 天、全部 209 股日和 381 份申请。

在已核准的独立目录和同版 guard 环境中，首次运行前以排他方式把
`sealed_import.registration()` 的 JSON 保存为 `ROOT/registration.json`，登记代码、样本与依赖版本。
本机单测需要仓库中已签收的 join 和 ledger 提交对象。以下是原机 guard 子命令，
各步使用独立的守护记录。

```bash
module=research.t0_index_alpha.model.sealed_import
python -B -m "$module" gate
# gate.guard.json 经 scripts/verify_guard_efficiency.py 核验生成 gate.efficiency.json
python -B -m "$module" gate
python -B -m "$module" export --admit-sha "$gate_sha256"
python -B -m "$module" verify --admit-sha "$gate_sha256"
```

`gate_sha256` 取首次签收的 gate.json 文件摘要。重入只补未落盘阶段，已有文件必须完全相同。
`verify` 不补缺文件。证据清单在 daily/manifest.json，调用
`sealed_import.read_phase(绝对路径daily, 已签清单SHA256, 日期, 臂, 阶段)` 时仅打开清单与该文件。
臂 T、D、B 分别对应 T_relative_bp、D4b、B0，日内按交易所、代码、臂和日期绑定，阶段附前一文件摘要。
按以下顺序消费，禁止将后续报告放进事前构造器。

| 阶段 | 字段含义 |
|---|---|
| roster | 冻结的前日正权重、分组、名义元额。可卖老股和信号就绪未知 |
| entry_plan | 事前卖一、整手买入股数、含费预留、Intent 参数。缺价或零手保留行 |
| entry_report | 原决策后盘口的模拟结果，保留未开与缺证 |
| exit_plan | 仅在开仓确认后按整手和退出决策前买一生成卖出申请 |
| exit_report | 模拟卖出量、费用、限价及可见深度损失 |
| terminal | 按已平股数分摊成本，余股按原因拆分，未复权收盘和清算费用各自留空 |

时间为中国本地午夜起纳秒，盘口 e/r 为事件和实收，ack_ns 为实收加 50 毫秒的模拟确认。
限价和成交金额后缀 fen 表示分，数量为股，1e7 表示千万分之一元，账簿接口价格为元。
买卖费率为 0.00009 和 0.00059。价差正数表示不利，买侧为后减前，卖侧为前减后。
报告的 report_fields 仅供诊断，fill_ns 无独立证据。禁止把模拟确认写成成交时间，
或把事前报价的实收填作模型可用时间。正式账簿应拒绝缺证输入。

每日每臂从独立 300 万元现金出发，已平净额减余股含费成本等于已知现金变动。
打平所需总市值为买款含费减卖款扣费，仅适用于已知现金流。daily 下各日 missing.json
保存去重后的待估值键，需要同日、同市场、有版本签名及计量单位的人民币未复权收盘。
不连接非连续交易日，不构造实际账户或指数增量。

## 前日正权重池内的名额与资金对照

`inventory_rank` 在原机逐日读取冻结预测和前一交易日原表。只把已签收的 W22
完整表用于资格判断，子集掩码用于复核。首日用 2024-06-28 种子，之后按 308 日交易日历向前一格。
保留 199 个无权重凭证日。权重发布时刻、信号就绪时刻及可卖老股未证，八臂均为独立的历史窗口诊断。

复用 `exposure.sources/state/preflight` 核签收原表、代码空间和日期。
`frozen_rank.scores/freeze` 核 W19 六个分数与 B0、D4b，逐日复现 W20 的原生和八臂共同池全序。
`freeze_day` 锁定两板全序与正权重子序，`allocate` 按原始权重乘 9700 万元设置单股上限，
分别按 255 万和 300 万元独立分配。先冻结全部适用日期的申请，再用
`cash_windows.cache` 核验 W23 本地日片、`evidence.windows` 和 `attribution.amounts`
计量中价变化、买卖价差、双端费用与窗口净额。逐日复核 W24 对应的三臂分配及六项金额。

| 方法 | 事前名额与金额 |
|---|---|
| market2、market5 | 各板先按有效分数全序截前 2%、5%，再与正权重相交 |
| seats2、seats5 | 在各板正权重子序内按原市场名额取足，候选不足时取尽 |
| inside2、inside5 | 按各板正权重子序长度重新计算前 2%、5% 名额 |
| fill | 从 market2 出发，资金未满按各板原名次除以本板有效分数总数，从小到大合并尾部，同值按代码。末只受余额限制 |

名额向上取整。同一板、同一模型、同一全序，前缀相交保留 K 只时，子序前 K 只必为相同名单，
因为任何更靠前的合格元素也在前缀内。若改用原市场名额或重算百分比，K 可以改变。
买费计入预算，超限按比例缩小，不放大。各臂的原持股缩放、移出和新增对照 market2，
移出的金额按负号记录。相同投入用两臂较小的全日投入同比缩小，分板沿用全日系数。
两侧有缺价时保留已观察部分和缺失金额，严格净差为空。零名额日保留零增量，
无共同投入时同额差为空。关 T 窗口增量为零。窗口始点早 5 秒，缺档代填不证明成交。
不计被动红利。六个预定体制、前后各 154 日、月份和权重来源独立分组，不跨组相加。

原机 `ROOT/registration.json` 用 `registration()` 在首跑前排他写入，含完整轴、日键摘要、
排名签名、双预算与试验登记。以下为同一 16 核和 100 GiB 守护环境的子命令，单进程单计算线程。
按 resident_linear 以四日同参、无限行核 109 日预算。gate 重入复核只读，full 保留四日检查点。

```bash
module=research.t0_index_alpha.model.inventory_rank
python -B -m "$module" gate
python -B -m "$module" gate
# 以 verify_guard_efficiency.py 核验 gate.guard.json，生成 gate.efficiency.json
python -B -m "$module" full --admit-sha "$gate_sha256"
python -B -m "$module" verify --admit-sha "$gate_sha256"
```

`gate_sha256` 为 output/gate.json 文件摘要。交接入口
`read_allocation(output绝对路径, lock文件SHA256, 日期, 池, 臂, 预算, 方法)`
仅读取 output/lock.json 与其签收的 plans 日片。逐股金额留原机，核价另存 days，
独立汇总在 full.json。严格净额使用 net_per_day，缺测部分不填零。所有金额均为人民币元。

### W30 补仓成本与决策前净分

仅在原 model 工作树用已签脱敏回执复算。沿用 W29 的本机 Python 环境，仓库根目录执行。
登记文件、合成门和结果分别在模块 `.local/w30/` 的 `registration.json`、`gate.json` 和
`model-w30-receipt.json`。同版本重入校验字节一致性，禁止覆盖。

```powershell
$module = 'research.t0_index_alpha.model.cost_bridge'
foreach ($phase in 'register','gate','run','verify') {
    python -B -m $module $phase
    if ($LASTEXITCODE -ne 0) { break }
}
```

`per_observed_day_yuan` 按池、预算、预测臂分组。金额均为有证日均元，count 和 no_long
是日均股数目，utilization 含买费。before 为全板前 2% 与前日正权重交集，
after 为原序按余额补齐。added 是相减结果。两个板块共用一笔钱，配平系数按整日两板合计计算。
equal.net 是逐日配平差，scale_net 是未配平差减配平差。缺日及未知分项不填零。
W24 可还原三臂逐日原持资金。若该日原买入本金为 P，补满本金为 F，
配平后的原名单变化为 (P/F−1) 乘原向量。新增配平净额由 equal.net 扣去此项。
等本金下买费差为零，卖费差为净差乘 0.00059/0.99941。
要拆配平中价与两端价差，还需逐日新增三分项或其与 P/F 的乘积和。
W29 切片只含净额和本金，可还原双端费及扣价差后毛额。板块与分期没有交叉表。

`shards.Source.panel` 的诊断路径缺逐源实收，标签早 5 秒，历史 sigma 还需成熟凭证。
`comparison._predict` 对归一化预测加内折偏置再乘事前波动率，单位 bp。
344 列的列序签名无法证明各列实收。特征在决策时刻才解锁，留给推断和排序的保证时长为零。
同刻完成仅用于合成边界测试。不得从窗口标签、当天成交量、停牌或事后缺失推断资格。

`net_rank.signed_day` 接收原机 W29 已锁目录、日期、池、六臂之一、预算、方法、
同日毛分包、事前证据包及两份独立验签摘要。字段和单位见 `cost_bridge.synthetic`，
时间均为沪深当地午夜起纳秒，权重早于当日可用记 0。原生与共同池分别保留原席位，
同板按还原毛分减静态买卖一价差及双端费排序，平分按代码升序。
原席位缺证则留空，不能回收对应金额。净排序缩至原覆盖本金与新可投本金较小者。
独立弃单只比较绝对分大于估计成本的原席位，保留原金额。相对分无绝对截距，不作弃单。
`orders` 为逐键本金元，`equal_rank/equal_skip` 顺序为原覆盖、对照，空配对留未知。
所有逐键输出只留原机。旧臂仅做历史对照。无真实成交、库存或账户资格。

### W31 前一交易日成本对照与配平拆解

本机沿用 W30 环境。下列入口只读六份主控验签及所指脱敏回执，重复执行比对原字节。

```powershell
foreach ($p in 'register','gate','run','verify') {
    python -B -m research.t0_index_alpha.model.lag_run $p
    if ($LASTEXITCODE -ne 0) { break }
}
```

模块 `.local/w31/` 下 registration.json 锁定实载版本、日历、预算、试验与读者，
gate.json 为同参合成检查。model-w31-receipt.json 含日期可配对表、三臂逐日原名单
向量及配平变化、单日切片可还原的双侧费用。向量依次为中价差、入场价差、退出价差、
买费、卖费、净额，单位元。成本列正值表示扣减，差分允许负数。

原机阶段须另获机位，独立检出同一提交，使用 W29 环境及项目单锁 guard。
只需在独立目录放置本机脱敏 bundle.json，按主控验签的 bundle_sha256 传参。
在 guard 内执行以下模块命令，环境变量 ROOT 为获准的全新绝对目录，
PIN 为验签摘要，GATE 为两次 gate 一致的输出 SHA256。四日门与全段均为单进程单线程，
按日读取全部行，不设抽样上限。先核资源、耗时、重入和准入条件，长任务另审并托管监听。

```bash
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 ARROW_NUM_THREADS=1
mod=research.t0_index_alpha.model.lag_host
python -B -m "$mod" gate --root "$ROOT" --bundle-sha "$PIN"
python -B -m "$mod" gate --root "$ROOT" --bundle-sha "$PIN"
python -B -m "$mod" full --root "$ROOT" --bundle-sha "$PIN" --admit-sha "$GATE"
python -B -m "$mod" verify --root "$ROOT" --bundle-sha "$PIN" --admit-sha "$GATE"
```

- W29 的 output/lock.json、plans 和 days 依签收哈希逐日读取。原始前 2% 名单在补仓中保持原配置。
  设原本金 P、补满本金 Q，按整日两板共用比例 P/Q。原名单变化是原向量乘 (P/Q−1)，
  新增贡献是前后向量之差乘 P/Q。直接使用日文件的六项，逐日对账原配平净差与 W24，
  再核 W30 两板、整段和前后期均值。仅留存总价差无法唯一还原两端分项。
- 六个新臂沿用原生和共同池、255 万及 300 万预算。研究轨按完整日历严格取前一交易日，
  W19 当日诊断分减前日同股 W23 窗口双端价差与双端费用之和，单位 bp。
  剔除的是前日无效或 no_long 的成本观测，原席位缺证保留空位。局部代填仍未知。
  W30 共用分配核按板保留已覆盖名额，毛分与净分缩至当日较小本金。
  当日结果仅在意图落盘后核价。未配对或缺报价留空，整户盈亏未知。
- W19 严格路径要求特征在 09:35:05 解锁，W29 消费的是实收及预测完成均为空的诊断分。
  独立时钟检查允许实收和解锁均不晚于特征完成，随后依次预测、排序、决策，
  成本就绪不得晚于排序。时间均为决策日午夜起纳秒，前日已就绪可记 0。
  真正同刻符合非严格顺序，但无法证明零耗时。若需要非零余量，须另锁较晚决策并重取
  相应后续成交证据。原标尺保持不变。
- host/intent 保留原机逐键意图，host/day 存每日拆解与核价，host/full.json 为脱敏摘要及文件索引。
  `lag_host.read_orders(root, full_sha256, day)` 只读校验后意图，返回配对毛分及净分名义本金元、
  缺席、挤出与新增，未覆盖日为空。逐键材料留在原机。续跑 full 复用完成的日断点，
  verify 仅读冻结件。摘要冲突停止，缺同日分数或前日报价只限制对应日的成本排序。

### W32 等投入归因与严格前日覆盖

仅在 wangly 独立目录 `/tmp/wangly-t0ia-model-w32` 使用 W31 固定检出
`57e8fe0ffaad5245937ccd76edc914982bf64967` 和原 bundle。按 W31 的依赖与守护设置，
由 `lag_audit.py` 调用原 `lag_host.run`。它在核价函数返回时按板记录匿名金额，
每个日件与申请和汇总摘要绑定。已签结果只读复核，禁止重新启动取数或覆盖日件。

首次执行顺序如下，各步均在同一环境中经 run_guarded 运行。G、F、A 分别为独立核对后的
host/gate.json、host/full.json、anonymous.json.gz 的 SHA256。

```bash
python -B "$R/lag_audit.py" gate
python -B "$R/lag_audit.py" gate
# 核对四日重入、守护回执和容量后接续
python -B "$R/lag_audit.py" full --pin "$G"
python -B "$R/lag_audit.py" verify --pin "$G"
python -B "$R/lag_audit.py" report --pin "$F"
python -B "$R/lag_receipt.py" --full "$F" --anonymous "$A"
```

后两步仅消费签收日件与匿名汇总。分项顺序见 cost_fields 和 lag_fields，
denominators.json 的 fields 对应逐日分母。missing_date 表示缺紧邻前日的原申请数，
missing_prior 表示有前日档案但缺同股代理的申请数。无前日的日期不参加排序差额均值。
配平在两板合计层完成，板间可重新分配。仅作窗口成本诊断，真实就绪与账户净额未知。
下游用 `lag_host.read_orders(Path(R), F, day)` 在原机读取申请。

### W33 延后决策与配对毛净标签

`delay_trial.json` 锁定 W19 原 425 日轴、14 折边界、来源与实验。按换行分隔日期并保留末尾换行，
SHA256 与 W19 日历签收值一致。读取 W32 仅限匿名复核，窗口中价不进入新实验。
W19 的 344 列解锁时刻为 09:35:05，原窗口已在 09:35:00 开始。若预测需 1 ns，
原决策已过。旧版成交量、停牌或当日标签的缺失状态都不能确定开盘时的股票池。

#### 配对和单位

固定深市买先 100 股，假设 09:35:06 决策、11:20:00 退出。两腿均用决定前独立限价。
各腿只接收签收完整的单日事件 [D,D+6s)，要求 D<E<R 且 D+3s≤R≤D+6s。
按实收首批取十档，首批冲突或缺证留空，不向后择优。时间为日内纳秒，盘口价格为分，数量为股。
费用单位为千万分之一元。深市两板独立拟合，预测全市场后才接底仓。

以申请股数乘买入上限为共同分母。毛标签为首帧卖一买、退出首帧买一卖的价差。
净标签为实际扫档卖款减买款及买卖费（0.9、5.9 bp），冲击已含在扫档货款内。
明确限价零成交、且有完整时钟和成熟凭证时两标签均为零。部分开仓不足一手、未平、
缺退出及缺终值保留敞口和原因，两标签均缺。该配对识别毛到净的合并影响。
分开研究延迟本身须另备同域、原时点决策后真实双端基准。原 W19、W32 窗口不满足这一条件。

#### 接口与取证

- `delay_targets.fit_pair(rp, fold, stop, features, read_inputs, read_labels, source_sha256, collection=...)`
  接签收后的单日读者，stop 为日历右开下标。先用原 344 collection 原始字节经
  `feature_names` 锁定列序。无 collection 仅接受内建合成列名。来源摘要须绑定输入清单与标签版本。
  调用方在解码前验证清单、物理单日边界、哈希与全市场事前名册，禁止混期文件。
- `read_inputs(day)` 按事前名册提供 date、code、board、sigma_bp 与 344 列，
  source_received_ns 需覆盖所有来源最晚实收，feature_available_ns 不早于解锁；
  prediction_completed_ns 和 rank_ns 单独核查，须对应同一模型同一次计算。
  缺证不添时。不能用历史成交、当期是否有退出或预测是否成功回填名册。
- `read_labels(day)` 只读折内历史。按代码提供 entry、exit、mature_date、mature_ns。
  腿字段见 `delay_probe.receipt`，包括独立限价生效、原事件和实收。complete 与
  independent_receive 必须来自独立签收的完整性和双钟证明。合成夹具中的布尔值无业务证明力。
  原始逐源时钟和序列仍应留在上游。成熟日期必须在相应校准或测试边界前。
- 复用 `prior_limits.leg`、固定 exec 的 `relay_probe.match` 与 `sealed_import.response`，
  再由 `comparison.compare_fold` 同键同掩码共享标准化、岭回归和分箱。
  absolute_bp 和 relative_bp 仅作内部两个计算槽，输出明确改名 gross_top_bp 和 net_depth_bp。
  两者均以事前 sigma_bp 归一并还原。高分箱、额外特征、训练窗口变更和策略评价均独立另记。
- 下游只可读取 diagnostic_score_bp。新预测完成及排序时间保持空，usable=false，
  score_bp 为空。input_clock_status 仅核随输入提供的时钟，不能为新预测签发资格。
  空股票池保留日期及零计数。历史 20 与 471 两套试验基数独立继承，本次登记两种目标，各 R/T/TR 三臂。

#### 复现

本机使用独立树的既有 Python 环境。将 exec 固定提交
`d00a8e71ed164a7014342a51d74aae0c9651d2bf` 的 research/t0_index_alpha 放在 PYTHONPATH 首位，
或按 delay_trial.json 的 exec_files 在本机模块 .local/w33/deps/exec 下原样提取固定 Git 文件，
并将 .local/w33/deps 放在首位。其余依赖按 W31。下列命令中的 P 和 G 分别使用本次
预检与合成门输出的已核 SHA256。跨环境单独签收，禁止覆盖旧目录。

```bash
A=research.t0_index_alpha.model.delay_probe
python -B -m "$A" preflight --root "$R"
python -B -m "$A" synthetic --root "$R" --pin "$P"
python -B -m "$A" synthetic --root "$R" --pin "$G"
python -B -m "$A" verify --root "$R" --pin "$G"
python -B -m pytest research/t0_index_alpha/model/test_delay_targets.py -q -p no:cacheprovider
python -B -m research.t0_index_alpha.model.delay_joint --task "$TASK" --local research/t0_index_alpha/model/.local
```

原机取得独立机位授权后，可在同版本独立检出、项目环境和单重锁 guard 内运行
`python -B -m "$A" preflight --root "$R" --collection "$SIGNED_W19_COLLECTION"`。
只校验本地清单，不打开任何日片。其他三种调用仅执行合成门或复验。
实际首折至少需前 117 日合规历史名册、因子实收、事前波动率、双腿证据和成熟标签，
以及后 4 日事前输入。要验证这 4 日成交还需独立留存其推理、排序、库存与两端回放。
全期须另核全部日期、guard 和同版本盲审。1×16 核，resident_linear，无行数截断，
单折最大 139 日。109 日代理、99 日前档、四日退出档及投毒夹具均不能替代实测容量门。

联合回执中 rankhead 为覆盖变化加纯排序。若等权两股结果 +10 与 −10，只有前者有前档，
按相同较小本金缩放后原名单为 0，覆盖后的毛排名和净排名均为 +10。此时 rankhead 为 +10，
纯排序为 0。复核入口分别列出 elig_head 与 pure_head。
