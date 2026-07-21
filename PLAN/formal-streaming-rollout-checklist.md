# Formal streaming rollout checklist

更新时间：2026-07-21

## 当前结论

《2026-07-21 正式工件控制面与零全量落盘提速实施计划》任务 1–12 的本地实现已完成，并保留 `full / store / v2` 安全回滚路径。服务器闸门 B/C/D/E 均为 `PENDING_SERVER`；没有原始服务器 JSON/Markdown 时不是发布 PASS，也不允许扩展到四日或 20 日。

本地 shadow 只证明合成/reference 等价，不能替代 `000725`、`300803`、`002503`、`300773`、冻结基线 p50 股票、完整 `2020-01-02`、四日和 20 日服务器闸门。默认值不得在这些证据和相关人员批准前切换。

## 实施记录

| 范围 | revision | 本地结论 |
| --- | --- | --- |
| 冻结基线与连续执行规则 | `e7ec862`, `7421c6d` | 完成 |
| generation 失败基线与双基线报告 | 本实施任务 1 | 已冻结 `7878bea` 的 15,378 文件失败口径；报告分别输出旧基线与 generation 基线 gate |
| 写盘 telemetry/基准 | `dc8ea71`, `25a2d03` | 完成 |
| generation commit 与阶段持久化 | `d35da88`–`295d5eb` | 完成 |
| 有界评分 cache 与 pair stream | `1264641`, `70e47a9`, `ca2f79e` | 完成；多 sink finish 失败先于发布 |
| 校准充分统计 | `b86f542` | 合成 shadow PASS；正式 P2 待执行 |
| 在线评分 reducer | `5639a6d`, `4d4a334` | 64-spec 合成 store/shadow/stream PASS；含 13 类变换签名的在线归约，stream 不回读 pair Parquet；正式 P3 待执行 |
| 2026-07-21 日级控制面任务 1–6 | `283709e`–`897e3c9` | 本地实现与定向回归完成；保持 `full/store/v2` 默认 |
| 闸门 B 测量工具 | 本实施任务 7 | `stock-v1/stock-v2/day-v2`、三次重复、中位数、文件/字节/控制面操作/互斥阶段已实现；`PENDING_SERVER` |
| 可选 Parquet sink 与流式 shadow | `99ad136`–`575cb54` | 本地 reference/P1/P2/P3 闸门完成；正式五股和全日证据待服务器 |
| 日级 bucket 归并与内存有界 | `b46f407`–`b8f19c4` | 零全量 pair Parquet 的 `sufficient/stream/compacted-day-v2` 本地回归完成 |
| 发布基准矩阵与 Gate D/E | 本实施任务 12 | 三配置×三次 raw repeat、中位数、双基线、P1/P2/P3、审批 ID、孤儿/raw-L2 审计已编码；`PENDING_SERVER` |

### 闸门 B 服务器待办

- 状态：`PENDING_SERVER`，未声称性能 PASS。
- 固定股票：`000725,300803,002503,300773,<冻结基线 p50 股票>`。
- 固定模式：`--train-artifact-mode full --pair-scoring-mode store`。
- 每只股票对三种 layout 各运行 `--repeat 3`，每次使用全新 output root。
- 通过条件：逻辑证据全等；`day-v2 files < stock-v1 files`；控制面 worker-s 中位数下降至少 80%；五股 wall 中位数下降至少 15%。
- 五股通过后才允许运行完整 `2020-01-02`；任一项失败停止，不调整 worker 数量。

### 闸门 C（P2/P3 shadow）服务器待办

- 状态：`PENDING_SERVER`；本地合成/reference 等价测试已通过，不代替服务器批准。
- 固定股票：`000725,300803,002503,300773,<冻结基线 p50 股票>`；`shadow/shadow/day-v2`，每次使用全新 output root，重复 3 次。
- 五股全部 P2/P3 PASS 后才可运行完整 `2020-01-02`。每股必须报告 candidate rolling fingerprint、selected-row fingerprint 和 reducer-output fingerprint。
- 正式 shadow 不得回读每股全量 pair Parquet；持久化 reader 只在独立合成 reference 和五股抽检中验证。
- 训练工件默认仍为 `full/store`。日级 manifest 明确记录 `train_artifact_approval_status=explicit_nondefault_pending_default_approval`；未获得相关人员批准前不得改成默认 `sufficient/stream`。
- 批准后必须显式传入 `--train-artifact-approval-id <immutable-record-id>`；config hash、day fingerprint、day manifest 和基准摘要都必须记录该 ID。空 ID 的非默认模式只能是 pending。

### 闸门 D/E 服务器待办

- 状态：`PENDING_SERVER`。固定矩阵为 `full/store/day-v2`、`shadow/shadow/day-v2`、`sufficient/stream/compacted-day-v2`，每种恰好 3 次，保留 9 份 raw JSON 和中位数。
- 九次 candidate fingerprint 必须一致；full/shadow P1、shadow P2/P3、审批 ID、孤儿可见性和 raw-L2 未落盘审计必须全部 PASS。
- Gate D：`sufficient/stream/compacted-day-v2` 三次中位数必须同时满足 wall ≤900s、peak ≤18 GiB、files ≤256/day、bytes ≤0.50 GiB/day、728 日投影 ≤400 GiB；9 次均须 zero swap/OOM/throttling。
- Gate D PASS 后才运行四日；四日必须先用 `--inject-worker-failure-code` 证明失败 generation 不可见，再去掉注入并 `--resume` 完成。四日 PASS 后才运行 20 日并重算日间活动量分布、p95 输出和磁盘投影。

## 发布硬门

- [ ] 已获得训练持久化工件模式的相关人员批准
- [ ] shadow 校准等价性 PASS（五只代表股票和完整 `2020-01-02`）
- [ ] shadow 评分等价性 PASS（五只代表股票和完整 `2020-01-02`）
- [x] 旧版 reader 兼容性 PASS（本地 v1/v2 与 generation reader 回归）
- [ ] 单日性能闸门 PASS
- [ ] 三配置×三次矩阵和最终 Gate D PASS
- [ ] 四日性能/resume 闸门 PASS
- [ ] 20 日存储/文件数量投影 PASS
- [ ] cgroup 内存/swap guard PASS
- [ ] 原始 L2 未持久化审计 PASS
- [x] 已记录回滚参数

任何未勾选硬门都表示“不得全量发布”，不得改写为推断通过。

## 本地完整验证记录

- 实施 revision：`4d4a334` 及其前置任务提交（本检查表证据更新提交前）。
- `full/store` engine config hash：`8dbb8f7c9c8defc44e725d8dc88c738ba70dfe7dcc43aeb3e46d4eabd3b6896d`。
- `full/shadow` engine config hash：`4a8d73b1ec351d80c78e74e4b19eafce006735fdf5040818cde60179bed1b1f9`。
- `python -m pytest lv2_snapshot_workspace/tests -m "not slow" --basetemp .pytest_tmp/lv2_full_task12_final -q`：`70 passed in 9.26s`。
- `python -m pytest 因子/algobench/tests -m "not slow" -q`：`529 passed, 7 skipped, 1 deselected in 117.04s`。
- 合计：`599 passed, 7 skipped, 1 slow deselected`。
- 任务 12 基准/面板/引擎定向回归：`55 passed, 1 skipped in 25.19s`；日级 manifest 的离线 2×2 stage-2/idio 端到端回归：`1 passed in 25.50s`。
- 多 sink 延迟发布跟进后，pair stream/calibration/reducer 定向回归：`14 passed in 2.05s`。
- 变换签名在线归约定向验证：store/shadow/stream 逐位等价，并在 monkeypatch 禁用 `PairCandidateStore.iter_record_batches` 时验证 stream 全流程仍通过；完整 algobench 回归已覆盖该用例。

PLAN 原始的双目录单命令在默认 pytest 导入模式下会因两个目录均存在 `test_server_paths.py` 而收集冲突；`--import-mode=importlib` 又与 algobench 测试的同级 helper 导入不兼容。因此按目录独立执行了完全相同的非 slow 范围。lv2 首次独立执行还遇到系统 `%TEMP%/pytest-of-19927` 权限错误，改用仓库内显式 `--basetemp` 后全部通过。这些是收集/临时目录问题，不记为业务测试 PASS 前的失败断言。

## 服务器证据包要求

每个证据包必须包含：

- revision、`git status --short`、完整命令行、日期和 universe hash；
- engine/config/registry hash；
- `train_artifact_mode`、`pair_scoring_mode`、`pair_storage_schema`、artifact commit schema；
- candidate hash、逻辑 fingerprint、行数/funnel、每撤单选择行数和 shadow 差异；
- 写入子阶段、校准/评分 reducer、cache retained bytes 和 top-20 股票；
- wall/CPU/peak memory/swap/throttling/pressure、物理字节数和文件数量；
- orphan generation 可见性、注入 worker 失败后的 resume，以及原始 L2 未落盘审计；
- 相对冻结基线的绝对值、delta、ratio 和独立 gate 布尔值。

## 模式与回滚

安全默认及回滚参数：

```text
--train-artifact-mode full
--pair-scoring-mode store
--pair-storage-schema v2
```

校准验证：`--train-artifact-mode shadow`。评分验证：`--pair-scoring-mode shadow`。在约定保留期结束前不得删除 v1/v2 reader、全量 store 路径或 store-based scorer。

若 shadow、性能、内存、resume、存储或审计任一项失败：停止后续范围，保留失败 output root 和证据，切回上述三个参数；不得删除失败 generation、覆盖旧 manifest 或通过扩大内存上限掩盖问题。

## 旧计划条件任务判定（与本计划任务 12 区分）

| 任务 | 进入条件 | 当前判定 |
| --- | --- | --- |
| 12 / pair v3 | P2 后相关人员仍要求持久化全部已接受边 | 未触发：没有批准/要求记录 |
| 13 / typed lifecycle | 新 profile 显示 lifecycle/event conversion/prestate ≥ 剩余计算墙钟 15% | 未触发：没有任务 5–11 后正式 profile |
| 14 / 多日提取流水化 | 单日 ≤15 分钟、物化日峰值 ≤2、提取占比 ≥35% | 未触发：没有合格单日证据 |

重新评估时必须附原始 JSON/Markdown、revision、config hash 和完整命令；不能只提供口头结论。
