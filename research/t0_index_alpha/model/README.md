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
