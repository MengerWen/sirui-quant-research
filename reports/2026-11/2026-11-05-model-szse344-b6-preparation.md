# SZSE344 B6：W1–W3 准备与离线预算

授权来源为本会话用户请求和 `PLAN/2026-11-05-model-szse344-b6.md`，基准 commit `819b57ee3e00f7b01ce3f68f454106dd0e59d104`。执行 W1–W3；W4、合同发布、选优、重训和模型 test 未获授权。配置和本会话 turn_context 均核对为 `gpt-6.1-sol / xhigh`。

## 开发前函数级复用评核

| 已读入口、调用链及测试 | 复用决定与边界 |
|---|---|
| `szse344_evaluation.CohortStopper` → `szse344_runtime.run_cohort` → `cohort_scheduler.run_cohort_queue`；`test_szse344_multih.py`、`test_measure_szse344_cohort_queue.py`、`test_cohort_evaluation_workers.py` | R0 默认行为、模型推进、归约顺序保持；D8 显式接入同一队列。U7 原库早期45组和终态15折的模型文本与预测一致；30单元全程14.403921有效核、40.928442模型轮次/秒是已测范围。 |
| `tracked_lanes`、`evaluate_checkpoint`、`checkpoint_summary`、`metrics` | 原样复用跟踪序列、选股与累计量；n 使用实际有限 OOF 日数，SE 优先从累计量还原样本方差。评价进程仍与原生模型共用16槽。 |
| `replay_szse344_stopping.StandardErrorStopper/standard_errors`；`test_replay_szse344_stopping.py` | 提取公共锚点状态机；V5 包装层保留104日及可还原性检查。生产支持实际 n、零均值与有效累计量；不用未来标准误。54单元逐项比较，删失语义不变。 |
| `szse344_search.tree_catalog/build_stage_manifest/validate_stage_manifest/summarize_development/training_units`；`test_szse344_multih.py` | 复用树身份、候选展开、配对和完整检查点审计。现行 v1 仍强制133方法、全树和15折，不能直接用于B6草案；B6草案单独登记63方法、分族树、五折及D8，保持未批准、未发布。 |
| `open5m_330_candidates.generate_pairwise_rows/legal_value_pairs/build_formal_candidates` | 原生成器固定学习率0.10后完整生成，不截取前若干树，不新增启发式覆盖算法。原候选展开要求133方法，先用原展开再按35+28过滤。深树只按合法轴上的参数偏序选择。 |
| `propose_szse344_search_design.progress_profile/scale_profile/profile_cpu/halving_work/run`；`test_propose_szse344_search_design.py` | 直接复用CPU阶段分解、行数与折数缩放和减半计量；新的预算入口替换方法、树、V4标签v2停止及V5节省，原B5函数保持可复算。原留一树误差中位40.4%、最大137.8%，不当置信区间。 |
| `summarize_szse344_cohort_costs.stopping_estimate/run` | 复用U7有效核与成本身份，不能照搬旧标签、旧105方法和旧树的停止比例。D15新增纯预算分配函数，不读收益、排名或test。 |

当前主要成本是原库逐轮训练和排序；不开展提速轮或新成本训练。W2只读已签收V4、V5、U7、B5。W1原库核对最多1800秒，开跑前必须确认独占窗口、运行引用及容量。

## 资源与产物登记

- 本机临时根：`D:/MG/_TaskRuntime/sirui/szse344-b6-20261105-01a1a9ba/`，独占本任务，预算256 MiB；消费者为针对性单元测试与报告整理。测试明确指定basetemp，验收后释放合成载荷，关键日志和身份进入本报告证据目录。
- Git保留源：本报告、日期证据目录、正式源码和测试。草案仅用于W4审批，`approved=false`，不写`user_confirmed=true`，不替换现行配置。
- wangly暂不新增训练、模型、缓存或S3写入。只读现场发现`fc-3a-r15-full-r01`运行，16核guard；等待占用结束及协调确认后才安排有界核对，不停止其他任务，不同步仍被引用的运行检出。
- 如获空闲窗口，控制材料预算16 MiB、热合成载荷256 MiB、S3新增0；容量与具体解释器在开跑前复核。Development正式空间只在W3列预算和待核项，不据此准入W4。
- 复查日期2026-11-12；保留消费者为D8审计、W4批准与复现。无临时分支、worktree或独立环境计划。

## 完成状态

### W1：停止器

公共D8与U7队列接线已实现；默认R0不变。原V5包装器调用同一个锚点状态机，继续严格验证104日；生产路径按实际OOF日数和样本累计量计算标准误，也处理零均值。

从wangly现有已发布代码只读回读V4结果、冻结清单、54份载荷和54份收据，逐份完整SHA核对，未调用LightGBM、训练或写S3。检查点曲线的本机有界副本为6,626,954字节，只供本次核对，唯一保留源仍为V4 S3签收对象。

`d8-equivalence.json`：R0的54个停止轮次及原因全部复现V4；D8的54个事件/删失状态全部复现V5 k=0.5，其中51个观察到耐心停止、3个保留原右删失，不宣称后者已有终局停止。当前生产计算的标准误和V5还原算法没有造成轮次或原因差异。纯曲线核对墙钟0.204秒、CPU0.203秒。

本机针对性测试19通过、1跳过，墙钟52.135秒；跳过的是本机缺LightGBM的原生测试，待wangly空闲补验。测试涵盖实际n、锚点误差、严格门槛、双指标与多序列耐心、保护A和U7进程评价接线。54条历史曲线的保护A只用于回放诊断，不当作B6实测占比。

W2与W3的验收证据及未验证范围在各阶段完成后登记。本报告不构成W4授权。
