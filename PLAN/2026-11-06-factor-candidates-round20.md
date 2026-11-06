# 因子候选表：第 20 轮（第 4a、4c 批第一步冻结与计算；INSTABILITY 重算）

**目标：** 会话二（「26.11.03 因子候选第3批登记」）冻结第 4a、4c 批的第一步和 INSTABILITY 补充预注册，在 wenjie 计算并验收 4a，再做 4c 的合并快照取数与计算（含 INSTABILITY 重算）。各部分验收后汇报并停下，不进模型。

会话一（「26.10.31 因子候选P1A材料准备」）按 11-06 下午的提示词续跑第 18 轮 C、D，不在本 PLAN 内。

**依据：**

- [第 19 轮审核意见与用户决定](../research/factor-candidates/reviews/2026-11-06-round19-claude-review.md)：用户 2026-11-06 全部确认。下文"审核意见"指这份文件；
- [第 18 轮审核意见](../research/factor-candidates/reviews/2026-11-05-round18-claude-review.md)第 3、4 节；
- 第 19 轮的[草案与输入核对报告](../research/factor-candidates/reviews/2026-11-05-batch4ac-preregister-draft-r2.md)及同名 JSON；[4a 草案](factor_preregister_candidates_batch4a_draft.yaml)、[4c 草案](factor_preregister_candidates_batch4c_draft.yaml)、[INSTABILITY 补充草案](factor_preregister_candidates_batch3a_round19_draft.yaml)；
- 第 3a 批的[预注册](factor_preregister_candidates_batch3a_v1.yaml)、[计算 PLAN](2026-11-04-factor-candidates-batch3a-compute.md)和[最终签收记录](../research/factor-candidates/reviews/2026-11-05-batch3a-acceptance-r3.md)（取数、时钟映射和速度门的做法）；
- [第 2 批计算 PLAN](2026-11-03-factor-candidates-batch2-compute.md)（验收标准）；
- 会话一的 [1b 输入清单](../research/factor-candidates/reviews/2026-11-06-batch1b-acceptance-r2.json)：`projection.signed_request.copy_files` 列出 114 份原样文件的源路径和 SHA；
- [`research/factor-candidates/README.md`](../research/factor-candidates/README.md)；[交易规则摘要](../docs/trading-rules.md)，引用条款号；
- 根目录 `AGENT.md`；[代码复用与计算效率规约](../docs/agents/compute-efficiency.md)；[服务器写入与产物生命周期准则](../docs/agents/storage-lifecycle.md)；[本地产物生命周期规约](../docs/agents/local-artifacts.md)。

**不在范围内：**

- 第二步的记录（BASIS-IM-02；BASIS-LEAD 05–16；MARKET-ABSORB-04；GAP-REJECTION 02、04、06；VOL-LIMITROOM 逐笔版 01–02）的实测和计算；
- 第 4b、5a、5b、6 批；进模型；改正式因子引擎；
- 除本轮补充预注册外，修改已冻结的预注册和已签收的各 RUN_ID 输出；
- 新的米筐下载；wangly 上的任何操作；
- 会话一和模型线的文件、scope、检出和输出；
- 修改 README 的规则和存储准则。

## 文件分工

| | 会话二（本 PLAN） | 会话一（第 18 轮 C、D） |
|---|---|---|
| 可以改的文件 | 本 PLAN 和第 19 轮审核意见（只提交，不改内容）；新建 `PLAN/factor_preregister_candidates_batch4a_v1.yaml`、`…batch4c_v1.yaml`、`…batch3a_round19_v1.yaml`；三份 `_draft` 的文件头注释；新建 `PLAN/2026-11-06-factor-candidates-batch4-compute.md`；BASIS-IM、BASIS-LEAD、MARKET-ABSORB、GAP-REJECTION、VOL-LIMITROOM、AUCTION-INSTABILITY 六族的族文件（只在验收后改状态和记录）；`OVERVIEW.md`（按下面的规则）；文件名带 `batch4` 的脚本和测试；`reviews/<执行日期>-batch4a-acceptance.*`、`-batch4c-acceptance.*`、`-round20-integration.md` | 1b 五族的族文件、`OVERVIEW.md`（按同一规则）、`batch1b` 脚本和测试、第 18 轮报告 |
| 服务器 | 只用 wenjie | wangly 补投影；wenjie 计算 1b |
| wenjie `hdd-store/scratch/sirui/factor-candidates/round18-a/` | 只读 | 写入和核对；第 20 轮会话二报告推送前不删 |

- **OVERVIEW 规则：** 两个会话都可能改族文件。先 `git pull --ff-only`，再重新生成，只提交 OVERVIEW 和本会话的族文件；推送冲突时重新拉取、重新生成，再提交。OVERVIEW 由族文件决定，不手工合并。
- 两个会话都只暂存自己的路径（`git commit -- <路径>`）。跑 pytest 前确认没有别的 pytest 在跑，有就等。

## A 部分：提交

1. 先把本 PLAN 和第 19 轮审核意见合为一个 commit 提交并推送。两个文件都在工作区，未提交。

## B 部分：冻结第一步

按审核意见第 3 节。三份文件都用 `mutation_policy: versioned_frozen_contract`，`review_commit` 填 A 部分的 commit，依据写"第 19 轮审核 <节号>，用户 2026-11-06 确认"。

1. **`PLAN/factor_preregister_candidates_batch4a_v1.yaml`**，9 个变体：BASIS-IM 01、03；BASIS-LEAD 01–04；MARKET-ABSORB 01–03。
   - BASIS-LEAD 01–04 的选约写成已定：沿用 BASIS-IM 规则（审核意见 3.1）；2026-10-30 之后的交易日按 `lv2_snapshot_workspace/src/trading_holidays.json` 往后数。
   - BASIS-LEAD 的指数起点为 09:31 标签 open，定义里注明"指数起点未能与官方日线 open 核对"及 3.3 节的依据。
2. **`PLAN/factor_preregister_candidates_batch4c_v1.yaml`**，5 个变体：GAP-REJECTION 01、03、05；VOL-LIMITROOM 分钟版两列。
   - 分钟版用新的 variant_id，按草案编号续排；定义写明价格取 09:35 标签分钟 close、该分钟 volume>0、供应商约在边界前 3 秒切分，并写入 V1 价差（中位数 11 bp，99% 分位 58 bp，最大 167 bp）。
   - 无价格限制日记缺失，与数据不足的区分由 `VAR-REGIME-RULESET-001-06` 给出（第 18 轮审核 4.3）。
3. **`PLAN/factor_preregister_candidates_batch3a_round19_v1.yaml`**：由草案冻结，写入 I1–I4（审核意见 3.5）。
4. 三份 `_draft` 的文件头注明第一步已冻结为哪份 v1，第二步的记录留在草案里，状态不变。
5. 用已有的注册表读取器回读三份 v1，核对 ID 唯一、列名、记录数和来源 SHA。

## C 部分：计算 PLAN 和代码

1. 写代码前先写 `PLAN/2026-11-06-factor-candidates-batch4-compute.md`，按计算效率规约做开发前评核：函数级复用清单、资源设计、容量（系统盘、S3、热暂存分别算，含 4c 日量对象）、断点恢复和监控。优先复用第 2 批（分钟端点、市场归约、`history_z`）、第 3a 批（快照取数、时钟映射、竞价有效性、网格）和第 19 轮核对入口（期货选约、只读验签器）。
2. 写代码和测试，在本机用合成或小样本验证。脚本和测试文件名带 `batch4`。

## D 部分：4a 计算和验收（wenjie）

1. **输入：**
   - 米筐联合分钟源（股票、四个指数、四个品种）和期货合约源，均为 wenjie 原根；
   - 第 1a 批的月度输入和交易日历，读 `round18-a/` 里会话一传来的副本。读取前按会话一 1b 输入清单的 `copy_files` 逐文件核对 SHA；文件还没到或 SHA 不符，就等，间隔不短于 10 分钟，不从 wangly 取。
2. **范围：** 2024-01-02 至 2026-10-30，683 日，两市广播。不取热身，历史 z 不足 40 个有效值之前的缺失记为结构性缺失。
3. **计算：** 先用一个季度试跑外推全期，外推不超过 6 小时就直接全期，超过就停下汇报。输出到 `/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch4a/fc-batch4a-<执行日期>-r01/`。
4. **验收**沿用第 2 批：
   - 每列 10 个独立前缀复算；
   - 逐列缺失率，按年，结构性缺失单列；
   - 未来信息检查：改动 T 日 09:35:00 及以后的分钟数据和 T 日之后的全部数据，所有列不变；
   - 4a 内及与已签收市场层列的 |r| > 0.95 的对。对照面板读 wenjie 已有的和 `round18-a/` 里的签收副本，按 SHA 核对；
   - `market` 层每天同值；
   - MARKET-ABSORB 报告有效数 n、合格池 N 和 n/N 的分布。
5. 验收通过的族状态改为 `computed`，按 OVERVIEW 规则重新生成。

## E 部分：4c 合并取数、计算和验收（wenjie）

1. **快照取数**，按审核意见 3.6：
   - 683 个正式日取 [09:15,09:30) 和 [09:34:45,09:35)；81 个热身日（自 2023-08-31 起）只取 [09:15,09:25)；共 764 个来源日；
   - 单日、按 code 区间分页，走研究网关，用 wenjie 共享的 SQL 名额；时钟按第 3a 批的 `source_time_basis` 和 `run_id` 映射；
   - 原始快照不落盘；日量归约对象写到 hdd-store，供恢复和验收使用。
2. **速度门：** 照第 3a 批的做法，先跑首批计时，外推取数加计算的全期墙钟。不超过 12 小时就直接全期，超过就停下汇报。
3. **计算：**
   - GAP-REJECTION 01、03、05：竞价确认价和 09:35 前最后有效双边盘口来自快照，参考昨收来自第 1a 批输入；
   - VOL-LIMITROOM 分钟版两列：米筐 09:35 标签分钟线加第 1a 批 `limit_up`、`limit_down`，不查 Doris；
   - INSTABILITY 01–05：按 `batch3a_round19_v1` 重算，历史分母和标准化也用新规则从热身日重建，不混入旧规则的签收序列；原第 3a 批签收值保留不动。
   - 输出到 `/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch4c/fc-batch4c-<执行日期>-r01/`；INSTABILITY 的值放在其中单独的目录，清单引用 `batch3a_round19_v1`。
4. **验收**同 D 部分第 4 步（股票层列不做 `market` 层同值检查），另加：
   - GAP 缺失按原因分开计数：无竞价成交、参考价无效、单边锁死、盘口陈旧超过 15 秒；
   - VOL 无价格限制日的缺失数，与 `RULESET-06` 的"不设涨跌幅限制"类别逐股票日核对；
   - INSTABILITY 新旧两版的逐列缺失率（按年和市场）、新旧列的相关系数，以及网格内最长空档的分布（I4）。
5. 验收通过的族状态改为 `computed`，按 OVERVIEW 规则重新生成。AUCTION-INSTABILITY 族保持 `computed`，在族文件里记新版本的注册表和 RUN_ID。
6. **日量归约对象：** 验收后保留，不按生命周期自动退役，等下一轮审核决定。报告写明字节数和位置（第 3a 批全期日量对象退役后，INSTABILITY 改定义只能重新取数）。

## 运行约束

- 只用 wenjie，不登 wangly。会话一的 1b 计算设计为 16 核 scope，可能同时要用 wenjie。每个作业开始前按账户合计核对 CPU 和内存，加上本作业超过 16 核或 100 GiB 就等，间隔不短于 10 分钟，不抢占。
- D、E 都要等 `round18-a/` 的输入核对通过。E 的快照取数不依赖这些输入，可以先开始。
- Doris 只发单日分页查询，走研究网关，单条结果约一百万行以内，不用 `LIMIT … OFFSET`。
- 交易日 08:50–09:35 不查询、不计算，guard 默认冻结再续跑。11-07、11-08 是周末，11-09（周一）是交易日。
- 运行前按计算效率规约的正式运行前验收核对，容量按存储规约核对。**预检不通过就不启动。**
- 临时检出 `/tmp/wenjie-fc-round20-<标识>`，detached HEAD，版本为已推送的目标 SHA；本会话最后一次运行结束后按生命周期准则删除。
- SSH 网关连续 3 次报错就停在当前阶段，保留已有输出，汇报，不换方式重试。

## 停止条件（按工作项）

- D 外推超过 6 小时：停在 D。E 外推超过 12 小时：停在 E。
- `round18-a/` 的输入缺失或 SHA 不符：停在依赖它的那一项，不从 wangly 取。
- 验收某一列不通过：该列不签收，族状态保持 `reviewed`，其余列照常。
- 交易规则和审核意见的某一项冲突：以交易规则为准，停在该项，列出条款，交审核。
- 审核意见没有覆盖的冲突、原文没给的参数：停在那一族，列进报告，不自己定。
- 需要新增 README 没有的字段或可选值：停在这一项，列进报告，不改 README。
- 运行前验收或容量准入不通过：不运行，写明原因。
- 运行中出现非预期的缺失或报错：停在当前阶段，保留已有输出，写明原因，不扩大范围重试。
- 自己新写的代码崩溃或有缺陷：修好后继续。

## 提交

按 `AGENTS.md` 的提交规则，每项完整改动单独提交、推送：A；B 的三份 v1 和草案头注释；计算 PLAN；代码和测试；4a 验收（报告、族文件、OVERVIEW）；4c 验收（同上）；整合说明。main 上有其他会话同时提交，只暂存本会话的路径。本机测试用 `scripts/run_windows_pytest.py`。服务器只运行已推送的 SHA。

## 报告和汇报

报告写进 `reviews/<执行日期>-batch4a-acceptance.md`、`-batch4c-acceptance.md` 及同名 JSON，和 `reviews/<执行日期>-round20-integration.md`。整合说明里写明 INSTABILITY 新版本与原签收值的关系，供模型线参考。汇报：

- 各 commit 的 SHA；
- 三份 v1 的变体数和列数；
- 4a、4c 的试跑外推和全期实际耗时，速度门结果；
- 每列的缺失率（结构性缺失单列）、复算、未来信息检查、|r| > 0.95 的对；
- GAP 缺失的原因分解；VOL 与 RULESET-06 的核对；INSTABILITY 新旧缺失率、相关系数和最长空档分布；ABSORB 的 n/N 分布；
- 4c 的查询次数、读取行数和字节、取数墙钟；日量归约对象的位置和字节数；
- 各服务器运行的账户、起止时间（北京时间）、代码 SHA、输出路径和大小；
- 族目录各状态数量；受阻事项。
