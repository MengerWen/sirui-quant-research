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
