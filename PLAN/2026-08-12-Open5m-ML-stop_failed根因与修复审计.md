# Open5m ML `stop_failed` 根因与修复审计

审计日期：2026-08-12
审计基线：`9789249742b8bf8fc16b1cefe6951eac7a7ea0e0`
失败研究：`open5m_total127_v1_20260811T144757Z_3cfa4c88`

## 结论

2026-08-11 的 Task 15 canary 正确发现了 8 个实现失败，但随后把这些 PLAN 范围内可修复的实现缺陷错误归类为不可修复的 `stop_failed`。PLAN 第 3.2 节要求这类问题先进入 `repair_and_recheck`；“修改代码会产生新 revision”不构成不可修复的方法学冲突。

旧研究、旧 review 和终止证据保持不可变。修复必须通过新的 review 以 `supersedes_review_sha256` 链接旧 review；代码修订后不得在旧 study 中伪装为同 revision 重跑，而应建立显式链接到旧失败研究的全新独立 study identity。

## 一、直接触发错误：Task 15 launcher canary

原始证据：

- `CANARY_RESULT.json`：8 个 mandatory checks 全部失败；
- `TASK_15_STEP_REVIEW.json`：verdict=`stop_failed`；
- `STUDY_MANIFEST.json`：失败 canary 已登记且 `eligible_as_parent=false`。

8 个直接失败及代码位置：

1. `bwrap_capability_isolation_present=false`：`scripts/render_intraday_ml_launcher.py` 没有调用 `/usr/bin/bwrap`，Development 进程没有能力隔离。
2. `study_manifest_hash_at_stage_start=false`：renderer CLI 和 launcher 都没有 `STUDY_MANIFEST_SHA256`，也未验证 manifest 内容中的 study identity。
3. `environment_manifest_hash_at_stage_start=false`：没有 `ENVIRONMENT_MANIFEST_SHA256`，没有执行 runtime `SHA256SUMS` 或环境 manifest 校验。
4. `source_review_hash_at_stage_start=false`：没有 `SOURCE_REVIEW` path/hash/sidecar 验证。
5. `parent_artifact_hashes_at_stage_start=false`：没有 typed parent-artifact 列表，也未从 study manifest 做路径/hash 对账。
6. `automatic_review_hash_at_stage_start=false`：没有上一阶段 `STEP_REVIEW` path/hash/verdict gate。
7. `freeze_renderer_argv_accepted=false`：renderer 对所有 stage 无条件追加 `--config/--output-root/--scratch-root`，而 freeze CLI 要求 `--freeze-payload/--review/--output-root`。其他 PBO/final/result/validate stage 也存在同类参数不匹配。
8. `development_formal_candidate_execution=false`：`scripts/run_intraday_ml_development.py` 默认输出 `status=implementation_canary`、空 `candidates` 和空 `development_oof`，没有正式候选执行。

## 二、未被原 canary 完整揭示的系统性缺口

### Task 13 orchestration 没有真正实现

- Development runner 没有加载 dataset、nested folds、权重、typed candidate table，也没有调用任何模型 fit/predict 函数。
- `freeze_intraday_ml_design.py` 接受任意外部 freeze payload；没有从 manifest-declared OOF/selector/PBO/diagnostics 自动构造 freeze。
- `generate_intraday_ml_final_predictions.py` 只对调用者传入的现成 prediction 文件做 seal；没有 Bridge fit，也没有对 frozen pipelines 生成 Final X predictions。
- `evaluate_intraday_ml_final_test.py` 接受调用者传入的 `daily-rankic` 文件；没有从 sealed predictions 与首次打开的 Final labels计算结果，能力边界可被绕过。
- PBO/freeze/final/result/validate scripts 都不从唯一 `STUDY_MANIFEST.json` 解析 active parents，违反 manifest-only parent resolution。
- stage scripts 不写 PLAN 规定的原子 progress schema，watchdog 即使启动也没有可信业务进度。

### Study publication 不完整

- `register_terminated_run` 只更新 manifest，没有同步 append `registry.jsonl`；没有 Parquet/Markdown snapshots。
- correction/supersede 没有参数与冲突消解路径；active artifact role 一旦存在只能报错。
- `build_intraday_ml_result.py` 只检查已登记 runs 是否全为 complete，不检查 17 stages、candidate/fold/date/model coverage，也不拒绝缺失强制 stage。
- `validate_intraday_ml_outputs.py` 只校验 artifact 文件 hash，不校验业务 schema、coverage、review chain、registry continuity 和 capability access 时序。

### 数据 gate 不完整

- dataset build 只要求 `PREFLIGHT_PROPOSAL.json` 文件存在，没有调用 `validate_source_review` 验证最终 `SOURCE_REVIEW.json/.sha256`。
- launcher 缺失 bwrap 时，进程仍可从 host source root 直接访问 Bridge/Final labels；Python 内的 `read_development_label_day` 不是操作系统级 capability boundary。

### Task 13/14 review 为什么误报 `advance`

- orchestration 测试只验证了单个 helper：CAS manifest、手工 prediction seal、手工 daily RankIC evaluation、字符串中存在 guard 参数。
- launcher 测试没有断言 required runtime identities、bwrap capability matrix 或 17 个 stage CLI 的可执行性。
- 所谓 220-date E2E 只在内存合成数据上手工调用 raw Ridge helper；没有执行正式 CLI，更不是“全 pipeline E2E”。
- review schema 校验只能证明 JSON 字段合法；不能证明 acceptance check 的文字陈述为真。Task 13 的 `guarded_launcher=pass` 因而是证据不足的假阳性。

## 三、错误分类本身的根因

旧 Task 15 review 写道：`requires new code revision; unique study immutable revision forbids in-place repair or second study`。前半句正确，后半句是错误推论：

- 不得在旧 study 内改变 exact revision，也不得覆盖旧失败证据；
- 但 PLAN 第 3.2 节明确允许授权范围内修复并重新审查；
- implementation revision 的改变不是 protocol/methodology 的改变；
- 因此应保留旧 study 为失败尝试，在修复 commit 上创建新的、显式记录 `supersedes_failed_study_id` 的独立 study，再从 canary 开始。

真正允许 `stop_failed` 的条件应是：修复需要改变冻结方法合同，或在完成代码修复与真实环境复检后仍存在无法在 PLAN 范围内闭合的 binary/ABI/resource/capability 障碍。

## 四、修复顺序与验收

1. 新增失败重现测试：17-stage typed argv、所有 required-at-stage-start identities、bwrap mounts、hash/review gate、progress schema、正式 runner 禁止空候选/空 OOF。
2. 修 renderer：从 checked-in stage table 生成 stage-specific token argv；拒绝 null；逐一验证 revision/study/environment/source/review/parents；通过 bwrap 执行 capability matrix。
3. 修 dataset/source gate 与 manifest parent resolver；stage CLI 只能读取声明父工件。
4. 实现真实 Development execution engine、candidate coverage、nested OOF、selector、diagnostics、PBO、freeze、Bridge fit、Final predictions/evaluation。
5. 将 manifest 与 registry 更新合并到同一 study lock，并生成 snapshots、superseding correction 和业务 validator。
6. 运行新增/受影响/全量测试；旧 Task 13 review 不覆盖，以新的 `repair_and_recheck`/`advance` review 串联。
7. commit/push/deploy exact repair revision；新 study canary 全部 mandatory checks pass 后才继续正式 batches。

## 五、当前状态

当前判定是 `repair_and_recheck`，不是新的 `stop_failed`。旧失败研究及其 hashes 保留；Task 16 尚未具备执行条件。

## 六、修复实施中追加发现（2026-08-12）

- Sparse Group Lasso 曾把 `lambda_max_fraction` 直接作为 absolute normalized lambda；现按每个 training fold 的 weighted SGL KKT 零解阈值计算 lambda-max 后乘 fraction。
- AdaBoost/HistGBRT/LightGBM/XGBoost checkpoint 曾各自重新拟合；现按 base-config/H/seed 分组，只做最大轮数 fit（HistGBRT 使用同一 warm-start estimator 并 snapshot）。
- 旧 result validator 比较 result-build 前后两个不同版本的 mutable study-manifest hash，成功流程必然失败；现改为 append-only manifest prefix、registered result hash 和 parent run chain 验证。
- attribution 每日固定最多 128 stocks，不能沿用正式 OOF `minimum_count=1000`；现仅在 attribution sample metric 内使用 sample-specific minimum，正式 OOF/Final gate 保持不变。
- weighted correlation distance 理论对称但浮点运算非逐位对称；现显式对称化后再交给 strict `squareform`。
- `B=10000`、有限样本修正 `(1+count)/(B+1)`、127 项 BY 的最小可能 q 约为 0.0686，因此 frozen `q=0.05` 合同在数学上不会产生 discovery；实现保留该预注册事实，不篡改 B 或 p-value 公式。

## 七、服务器全模型 smoke 补充诊断（2026-08-12）

- 初次服务器依赖下载的本地 SSH 等待被终止后，两个远端 pip 子进程仍在运行。根因是终止等待 cell 不会自动向 SSH 远端子进程转发退出。已按 PID 先 `TERM`、后检查并兜底 `KILL`，确认无残留进程；默认源产生的目录不用于最终验证。
- 后续 LightGBM/XGBoost 仅从清华镜像安装到新的隔离目录 `boosters-tsinghua`，并使用 `--no-deps` 防止覆盖基准环境的 NumPy/SciPy。
- 全模型 smoke 原固定选择 LightGBM `L01`；其 `min_data_in_leaf=2000` 大于微型数据每个合法二叉划分所能提供的样本数，必然无法达到 200 轮。
- 首次修正候选 `L02` 仍失败，因为 `bagging_fraction=0.7` 后每轮约 941 行，小于两个 500 行叶节点所需的 1000 行。最终改用冻结表中的 `L04`（`min_data_in_leaf=500, bagging_fraction=1.0`）；XGBoost smoke 使用 `X02`（`min_child_weight=100`）。正式候选表、适配器和研究协议均未改变。
- 服务器真实 fit/predict 结果：LightGBM 4.7.0 与 XGBoost 3.4.0 均在 127 特征、1344 行、200 轮、单线程条件下通过，证据写入独立 smoke root 的 `SERVER_BOOSTER_SMOKE.json`。
