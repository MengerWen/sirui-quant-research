# 因子候选表：第 15 轮（TPLUSONE 计算；第 3a 批钟图、提速与计算；ETF-PRESSURE 补齐；EVENT 两族重算）

**目标：** 两个 Codex 会话同时做，各自完成后汇报并停下。

- **会话一**（现有的「26.10.31 因子候选P1A材料准备」）：
  - A 部分：提交 PLAN 和审核意见；
  - B 部分：容量清单分页参数；
  - C 部分：TPLUSONE 计算；
  - D 部分：第 3a 批钟图重测；
  - E 部分：第 3a 批提速、回归、速度门和全期计算，验收后停下。
- **会话二**（现有的「26.11.03 因子候选第3批登记」）：
  - F 部分：ETF-PRESSURE 诊断 06-30 并补齐；
  - G 部分：EVENT 两族补分类规则后重算。

**依据：**

- [`research/factor-candidates/README.md`](../research/factor-candidates/README.md)：已定规则，含 09:35 的信息截止和"以交易规则为基础"；
- [交易规则摘要](../docs/trading-rules.md)：涉及交易制度的内容以它为准，引用条款号；交易阶段和行情字段用规则原文的名称，规则没有命名的时段按时间写；
- [第 14 轮审核意见与用户决定](../research/factor-candidates/reviews/2026-11-05-round14-claude-review.md)：用户 2026-11-05 全部确认。下文"审核意见"指这份文件；
- [第 14 轮 PLAN](2026-11-04-factor-candidates-round14.md)：本轮 C、D、E 部分沿用它的 B、C、D 部分，下文"第 14 轮 PLAN"指这份文件；
- 第 14 轮的[整合说明](../research/factor-candidates/reviews/2026-11-04-round14-integration.md)、[TPLUSONE 核对](../research/factor-candidates/reviews/2026-11-04-batch2-tplusone-acceptance-r2.md)、[第 3a 批报告](../research/factor-candidates/reviews/2026-11-04-batch3a-acceptance-r2.md)、[第 3b 批核对](../research/factor-candidates/reviews/2026-11-04-round14-batch3b-checks.md)、[第 3b 批验收](../research/factor-candidates/reviews/2026-11-04-batch3b-acceptance.md)及同名 JSON；
- 第 3b 批的[预注册](factor_preregister_candidates_batch3b_v1.yaml)和[计算 PLAN](2026-11-04-factor-candidates-batch3b-compute.md)；
- 根目录 `AGENT.md`；[代码复用与计算效率规约](../docs/agents/compute-efficiency.md)；[服务器写入与产物生命周期准则](../docs/agents/storage-lifecycle.md)；[本地产物生命周期规约](../docs/agents/local-artifacts.md)。

**不在范围内：**

- 1b（等沪市因子库 683 日）；第 4 批；进模型；改正式因子引擎；
- 修改已冻结的预注册文件和已有的各 RUN_ID 输出；
- 新的米筐下载；
- 其他会话正在运行的任务（模型线 V4、沪市续算等），包括它们的检出、输出、队列和代码文件，例如 `scripts/prepare_szse344_model_inputs.py`；
- 修改 README 的规则和存储准则。

## 两个会话的分工

| | 会话一 | 会话二 |
|---|---|---|
| 部分 | A–E | F、G |
| 可以改的文件 | 本 PLAN 和第 14 轮审核意见（只提交，不改内容）；`scripts/run_factor_candidates_batch2.py` 的 `capacity_admission`；`FAM-TPLUSONE-GAINMASS-001` 和第 3a 批 7 族的族文件；`OVERVIEW.md`（按下面的规则）；第 3a 批计算 PLAN（只追加第 15 轮一节）；本会话的脚本和测试；`reviews/<执行日期>-batch2-tplusone-acceptance-r3.*`、`-batch3a-acceptance-r3.*`、`-round15-integration.*` | `FAM-ETF-PRESSURE-001`、`FAM-EVENT-AGE-001`、`FAM-EVENT-CONGESTION-001` 的族文件；`OVERVIEW.md`（按下面的规则）；第 3b 批补充预注册；第 3b 批计算 PLAN（只追加第 15 轮一节）；文件名带 `batch3b` 的脚本和测试；`reviews/<执行日期>-batch3b-acceptance-r2.*` |
| 服务器 | 见"运行约束" | 见"运行约束" |

- **OVERVIEW 规则：** 两个会话都可以重新生成 `OVERVIEW.md`。先 `git pull --ff-only`，再重新生成，只提交 OVERVIEW 和本会话的文件；推送冲突时重新拉取、重新生成，再提交。OVERVIEW 由族文件决定，不手工合并。
- 会话二在 A 部分的 commit 推送以后再开始：`git log -- PLAN/2026-11-05-factor-candidates-round15.md` 能查到才开始，查不到就等。
- 会话二的容量准入可以继续用 `610cb649` 的写法；B 部分推送后，改用 `capacity_admission` 的新参数，不必再临时替换。
- 两个会话都只暂存自己的路径（`git commit -- <路径>`）。跑 pytest 前确认没有别的 pytest 在跑，有就等。
- 服务器资源按账户合计核对：两个会话和其他任务加起来，一个账户不超过 16 核；Doris 用账户共享的 SQL 名额。

## A 部分（会话一）：提交

1. **先提交并推送**本 PLAN 和第 14 轮审核意见，合为一个 commit。这两个文件都在工作区，未提交。

## B 部分（会话一）：容量清单分页参数

按审核意见第 3 节。

1. 给 `scripts/run_factor_candidates_batch2.py` 的 `capacity_admission` 加一个关键字参数 `listing_page_size`，默认 16。函数内部在本次调用范围内把对象清单的每页条数设为这个值，做法同 `610cb649`，调用结束后恢复。
2. 不改 `scripts/prepare_szse344_model_inputs.py`，它属于模型线；其他调用方不受影响。
3. 加一个测试：确认参数传到了清单调用，调用结束后原函数恢复。提交推送。

## C 部分（会话一）：TPLUSONE 计算

按审核意见第 2 节。

1. 第 14 轮 PLAN B 部分第 4 步的核对标准改为"相差不超过 1 分算一致"。复用第 14 轮已签收的核对结果，不重新核对：221 例全部一致，按这个标准不触发停止。
2. 定义和补充预注册 `factor_preregister_candidates_batch2_round14_v1.yaml` 不改。
3. 计算和验收按第 14 轮 PLAN B 部分第 5 步。输出沿用 `fc-batch2-tplusone-20261104-r01/`，用新的 attempt，不覆盖已有对象。验收通过后族状态改为 `computed`，按 OVERVIEW 规则重新生成。

## D 部分（会话一）：第 3a 批钟图

按第 14 轮 PLAN C 部分执行，内容不变：10 个日期市场，不超过 20 条 LIMIT 小查询，写新版钟图，取数时遇到空窗先重测。容量准入用 B 部分的新参数。

## E 部分（会话一）：第 3a 批提速与计算

**用户授权：** 第 13 轮审核意见第 6 节第 3、8 项，第 14 轮审核意见第 6 节第 2、3 项。

按第 14 轮 PLAN D 部分执行，内容和门槛不变：

1. 三项候选优化逐项实测；
2. 4 个旧日期逐位一致；
3. 新的 5 日速度门，含 T−1 收盘后时窗；
4. 外推端到端全期墙钟不超过 12 小时，就直接全期计算并验收。

## F 部分（会话二）：ETF-PRESSURE 补齐

按审核意见第 4.1 节。

1. **诊断 2026-06-30：** 在计算账户发不超过 3 条单日查询，不带时间条件、带 LIMIT，查 510050 和另一只沪市 ETF 当天的逐笔成交。报告有没有行、`source_time_basis`、`run_id` 和事件时刻的口径；如有偏移，和第 3a 批钟图的做法对照。
2. **按诊断结果处理：**
   - **时间口径不同：** 按已验证的偏移换算时窗后取数，偏移的取样证据写进报告。
   - **当天确实没有 ETF 成交：** 该 ETF 当日记缺失，含该 ETF 的股票当日缺失，处理方式与 P07 方向覆盖低于 95% 相同。
   - **都不是：** 停在 PRESSURE，交审核。
3. **记录规则。** 第 2 步的处理写进族文件 `computed_forms_note`，标"（第 14 轮审核，用户 2026-11-05 确认）"，并写进第 3b 批计算 PLAN 的第 15 轮一节。定义不变，不改预注册。
4. **继续取数：** 06-30 和 07-08 至 10-30 共 76 天。
   - 再遇到"整窗无行"的 ETF 日，按第 2 步的规则记缺失，不停下，逐日记录。
   - 全期整窗无行的 ETF 日超过 ETF 日总数的 5% 时，停下汇报。
   - 2026-07-13、07-14 两天方向字段为空，按 P07 记缺失，单独列出，不计入这 5%。
   - 已签收的 688 天日度原料直接复用。
5. **验收**沿用第 14 轮 PLAN F 部分第 6 步，另报：逐日整窗无行的 ETF 日数，以及方向覆盖低于 95% 的 ETF 日数。通过后族状态改为 `computed`。

## G 部分（会话二）：EVENT 两族重算

按审核意见第 4.2 节。

1. **分布：** 先按市场、年份、`info_type`、`category` 报告第 14 轮 14,950 条分类未知行的分布，以及 268 条矛盾行的分布。
2. **官方文档：** 查米筐官方文档有没有 `category` 码表或 `info_type` 取值说明。有就按文档识别，写明出处。
3. **没有码表时**，`info_type` 为空或无法识别的行，只按标题和报告期判定：
   - 标题是本公司的定期报告或业绩预告、业绩快报；
   - 报告期能从标题确定；
   - 不含已有的排除词，不是非发行人报告。

   `info_type` 与标题矛盾的仍然排除。
4. **族文件和预注册：** 把第 2 或第 3 步的规则写进 AGE-01、CONGESTION-01、CONGESTION-02 的 `definition`，标"（第 14 轮审核，用户 2026-11-05 确认）"。写补充预注册 `PLAN/factor_preregister_candidates_batch3b_round15_v1.yaml`：
   - `replaces_registry` 指向 `factor_preregister_candidates_batch3b_v1.yaml` 并记 SHA；
   - 只替换这 3 个变体 ID；
   - 用公共读取器回读。
5. **重算：** 用 wangly 已签收的公告源，不新下载。输出用新的 attempt；第 14 轮已签收的 AGE-01、CONGESTION-01 保留，在结果清单里标为被本轮版本替代。
6. **验收**沿用第 14 轮 PLAN F 部分第 6 步，另报：
   - 两市的缺失率和"无合格事件"的比例；
   - 用文档码表或标题判定的行数；
   - 新旧两版 AGE-01、CONGESTION-01 的相关系数。

   CONGESTION-02 重算后仍全缺失的，交审核。通过后族状态改为 `computed`。

## 运行约束

- **计算账户：** 模型线 V4 从 2026-11-05 00:32 起在 wangly 上占用 16 核，硬上限 10 小时。本轮所有服务器计算和 Doris 查询，等 V4 释放 wangly 后再做；开始前核对 V4 的 scope 已退出，并确认模型线已发出释放通知。
  - 总控确认 wenjie 可用的，也可以在 wenjie 上跑。确认由用户在会话里转告，并写明哪几项可以用 wenjie。
  - 在 wenjie 上运行的，要遵守总控给的内存余量，不碰沪市线的 scope。
- 资源按账户合计，一个账户不超过 16 核；交易日 08:50–09:35 不查询、不计算、不下载。
- Doris 只发单日分页查询，走研究网关，用账户共享的 SQL 名额。
- 运行前按计算效率规约的正式运行前验收核对。**预检不通过就不启动。**
- 每个会话各用一份临时检出：`/tmp/<账户>-fc-round15-<a 或 f>-<标识>`，detached HEAD，版本为已推送的目标 SHA；本会话最后一次运行结束后按生命周期准则删除，不同时留两份。
- 各部分验收后停下，不进模型。会话守到本会话最后一份报告推送为止；运行期间大约每分钟检查一次进程是否退出，异常立即诊断。

## 报告

- **会话一：**
  - `reviews/<执行日期>-batch2-tplusone-acceptance-r3.md` 和同名 JSON：C 部分；
  - `reviews/<执行日期>-batch3a-acceptance-r3.md` 和同名 JSON：D、E 部分；
  - `reviews/<执行日期>-round15-integration.md`：A–E 要点和链接、各批状态、受阻事项。
- **会话二：** `reviews/<执行日期>-batch3b-acceptance-r2.md` 和同名 JSON：F、G 部分。

## 停止条件（按工作项）

- 第 14 轮 PLAN 中 C、D 部分的停止条件照旧适用于本轮 D、E 部分。
- F 部分 06-30 诊断结果既不是时间口径不同，也不是确实没有成交：停在 PRESSURE，交审核。
- F 部分整窗无行的 ETF 日超过 5%：停在 PRESSURE。
- G 部分重算后 CONGESTION-02 仍全缺失：该列不签收，交审核。
- 验收某一列不通过：该列不签收，族状态保持 `reviewed`，其余列照常。
- 交易规则和审核意见的某一项冲突：以交易规则为准，停在该项，列出条款，交审核。
- 审核意见没有覆盖的冲突、原文没给的参数：停在那一族或列进待定参数表，不自己定。
- 运行前验收或容量准入不通过：不运行，写明原因。
- 运行中出现非预期的缺失或报错：停在当前阶段，保留已有输出，写明原因；不扩大范围重试。
- 需要新增 README 没有的字段或可选值：停在这一项，列进报告，不改 README。
- 自己新写的代码崩溃或有缺陷：修好后继续。

## 提交

按 `AGENTS.md` 的提交规则，每项完整改动单独提交、推送。

- **会话一：** A；B；C 的代码；C 的验收；D；E 的代码；E 的验收；整合说明。
- **会话二：** F 的诊断和规则记录；F 的代码；G 的族文件和补充预注册；G 的代码；验收报告。

main 上有其他会话同时提交，只暂存本会话的路径，用 `git commit -- <路径>`。本机测试用 `scripts/run_windows_pytest.py`，每次运行前确认没有别的 pytest 在跑，检测到就等。服务器只运行已推送的 SHA。

## 汇报

**会话一：**

- 各 commit 的 SHA；
- B 部分的改动和测试；
- C 部分：
  - 每列的缺失率、复算和未来信息检查结果；
  - 09:35 线成交量为 0 的占比，k ≠ 1 的股票日数；
  - |r| > 0.95 的对；
- D 部分：10 个日期市场的当前偏移，新版钟图的 SHA；
- E 部分：
  - 三项优化各自的实测；
  - 4 天回归结果；
  - 速度门的 5 个日期、各项实测和全期外推，是否进入全期，全期实际耗时；
  - 每列的缺失率、复算、未来信息检查、开盘价核对、CLOSEAUC 合格末帧通过率、|r| > 0.95 的对；
- 各服务器运行的账户、起止时间（北京时间）、代码 SHA、输出路径和大小；
- 族目录各状态数量；受阻事项。

**会话二：**

- 各 commit 的 SHA；
- F 部分：
  - 06-30 的诊断结果和处理；
  - 逐日整窗无行和方向覆盖不足的 ETF 日数；
  - 3 列的缺失率、复算、未来信息检查、|r| > 0.95 的对；
- G 部分：
  - 分类未知行和矛盾行的分布；
  - 用了文档码表还是标题判定，各多少行；
  - 3 列的缺失率（分两市）、复算、未来信息检查；
  - 新旧版本的相关系数；
- 各服务器运行的账户、起止时间（北京时间）、代码 SHA、输出路径和大小；
- 族目录各状态数量；受阻事项。
