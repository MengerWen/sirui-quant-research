# 因子候选表：第 17 轮（CLOSEAUC 去列；INSTABILITY 诊断；1b 计算；PRESSURE-03 缺失分解；剩余族分组）

**目标：** 两个 Codex 会话同时做，各自完成后汇报并停下。

- **会话一**（现有的「26.10.31 因子候选P1A材料准备」）：
  - A 部分：提交 PLAN 和审核意见；
  - B 部分：CLOSEAUC-04、-06 写 `dropped_reason`；
  - C 部分：INSTABILITY 系列缺失诊断，不重算；
  - D 部分：1b 输入核对、计算和验收。
- **会话二**（现有的「26.11.03 因子候选第3批登记」）：
  - E 部分：PRESSURE-03 缺失原因分解；
  - F 部分：剩下 13 个 `reviewed` 族的分组报告，不计算。

**依据：**

- [`research/factor-candidates/README.md`](../research/factor-candidates/README.md)：已定规则，含 09:35 的信息截止和"以交易规则为基础"；
- [交易规则摘要](../docs/trading-rules.md)：涉及交易制度的内容以它为准，引用条款号；交易阶段和行情字段用规则原文的名称，规则没有命名的时段按时间写；
- [第 16 轮审核意见与用户决定](../research/factor-candidates/reviews/2026-11-05-round16-claude-review.md)：用户 2026-11-05 全部确认，并另定用机规则。下文"审核意见"指这份文件；
- 第 15 轮的[整合说明](../research/factor-candidates/reviews/2026-11-05-round15-integration.md)、[第 3a 批验收](../research/factor-candidates/reviews/2026-11-05-batch3a-acceptance-r3.md)，第 16 轮的[第 3b 批验收 r3](../research/factor-candidates/reviews/2026-11-05-batch3b-acceptance-r3.md)及同名 JSON；
- 第 1 批的[预注册](factor_preregister_candidates_batch1_v1.yaml)和[计算 PLAN](2026-10-31-factor-candidates-batch1-compute.md)；第 3a 批的[预注册](factor_preregister_candidates_batch3a_v1.yaml)；
- 根目录 `AGENT.md`；[代码复用与计算效率规约](../docs/agents/compute-efficiency.md)；[服务器写入与产物生命周期准则](../docs/agents/storage-lifecycle.md)；[本地产物生命周期规约](../docs/agents/local-artifacts.md)。

**不在范围内：**

- 第 4 批的登记和计算；进模型；改正式因子引擎；
- 修改已冻结的预注册文件和已有的各 RUN_ID 输出；
- 重算 INSTABILITY、REVISION、PRESSURE 任何一列；
- 新的米筐下载；
- 模型线（B6）和其他会话正在运行的任务，包括它们在 wangly 上的 scope、检出、输出、队列和代码文件，例如 `scripts/prepare_szse344_model_inputs.py`；
- 修改 README 的规则和存储准则。

## 两个会话的分工

| | 会话一 | 会话二 |
|---|---|---|
| 部分 | A–D | E、F |
| 可以改的文件 | 本 PLAN 和第 16 轮审核意见（只提交，不改内容）；`FAM-CLOSEAUC-RESID-002` 和 1b 五族（CROWD-COMMONFLOW、CROWD-SYNC、CROWD-WITHDRAWAL、EXEC-CROSSDAY、INDUSTRY-ALGOFLOW）的族文件；`OVERVIEW.md`（按下面的规则）；第 1 批计算 PLAN（只追加第 17 轮一节）；文件名带 `batch1b` 或 `batch3a` 的脚本和测试；`reviews/<执行日期>-batch3a-instability-diagnosis.*`、`-batch1b-acceptance.*`、`-round17-integration.*` | 文件名带 `batch3b` 的脚本和测试；`reviews/<执行日期>-batch3b-pressure03-missing.*`、`-round17-remaining-families.md`。不改族文件 |
| 服务器 | wenjie | wenjie |

- **OVERVIEW 规则：** 先 `git pull --ff-only`，再重新生成，只提交 OVERVIEW 和本会话的文件；推送冲突时重新拉取、重新生成，再提交。OVERVIEW 由族文件决定，不手工合并。本轮只有会话一改族文件。
- 会话二在 A 部分的 commit 推送以后再开始：`git log -- PLAN/2026-11-05-factor-candidates-round17.md` 能查到才开始，查不到就等。
- 两个会话都只暂存自己的路径（`git commit -- <路径>`）。跑 pytest 前确认没有别的 pytest 在跑，有就等。

## 用机规则（第 16 轮审核，用户 2026-11-05 确认）

- 模型线现在用 wangly。本轮所有计算和 Doris 查询都在 wenjie 上做，不在 wangly 上启动 scope 或计算。
- 只在 wangly 上签收的输入，经本机中转传到 wenjie：
  - 在 wangly 上只做只读的清单核对和文件读取，不做抽取、合并等计算；
  - 传到 wenjie 的 `hdd-store/scratch/sirui/factor-candidates/round17-<a 或 e>/`，不放系统盘；
  - 逐个文件核对 SHA，记录来源路径、清单 SHA 和字节数；
  - 交易日 09:35–15:00 两个账户的下载合计不超过 5 Mbit/s，两个会话的传输加在一起算；收盘后不限速；
  - 用完按生命周期准则写明清理时点。传输副本不是签收源，签收源仍是 wangly 上的原件。
- 两个会话的传输合计超过 3 GiB 时先停下，报告需要的文件和大小，交审核。服务器出口只有 10M，3 GiB 经本机中转大约要 1 小时以上。
- 总控 11-05 15:58 确认 wenjie 上没有别的线排队。模型线 B6 第一段定在 wangly，要求 wangly 上没有其他计算；只读拷贝不算计算，但 S3FS 读取会和 B6 装载输入抢 IO。所以从 wangly 取文件要先列好清单、一次性传完，不留长时间运行的拷贝进程，也不在 wangly 上留监控。

## A 部分（会话一）：提交

1. **先提交并推送**本 PLAN 和第 16 轮审核意见，合为一个 commit。这两个文件都在工作区，未提交。

## B 部分（会话一）：CLOSEAUC 去列

按审核意见第 2.2 节。

1. `VAR-CLOSEAUC-RESID-002-04`、`-06` 在族文件写 `dropped_reason`：与 -01 的 r 分别为 0.99999996 和 1.0（-06 在其 2.2% 有值的股票日上），门槛 r ≥ 0.9999，标"（第 16 轮审核，用户 2026-11-05 确认）"。
2. 预注册和已签收的值不动，做法同 LISTINGAGE-02。
3. 其余 8 对高相关（IMBALANCE 01/05、INSTABILITY 01/02、REVISION 01/02、BREADTH-CONSTRAINT 03/08 和 04/09、LIQUIDITY-COMMON 01/02、PRESSURE 01/02）不动，在整合说明里列一张表给模型线。

## C 部分（会话一）：INSTABILITY 诊断

按审核意见第 2.1 节。只诊断，不重算，不改定义。

1. **缺失原因分解：** 按市场、年份统计 INSTABILITY-01 各缺失原因的股票日数：覆盖低于 80%、中间缺口超过 15 秒、历史分母为 0 或历史不足。INSTABILITY-05 另报尾段有效点少于 10 个的股票日数。
   - 先查已签收的结果和原生凭证有没有逐股原因。有就直接统计，所需文件按用机规则传到 wenjie。
   - 没有就只在第 2 步的样本里统计，报告里写明。
2. **样本核对：**
   - 两市各取 10 个因"中间缺口超过 15 秒"缺失的股票日，分散在 2024、2025、2026 三年。选样所需的签收值按用机规则传到 wenjie。
   - 每个股票日在 wenjie 发一条单日、单代码的分页查询，取 [09:15:00,09:25:00] 的快照，查询总数不超过 20 条。原始快照不落盘。
   - 对每个超过 15 秒的空档，比较空档前后两帧的参考价格、匹配量、未匹配量和买卖档位，看是否完全相同。快照字段名用规则原文：沪 5.2.1 的集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量，深 5.2.1 的集合竞价参考价、匹配量、未匹配量。
3. **报告**写进 `reviews/<执行日期>-batch3a-instability-diagnosis.md` 和同名 JSON：
   - 原因分解表；
   - 两市各自空档前后完全相同的比例；
   - 不同的例子，列出不同的字段和数值。

## D 部分（会话一）：1b

按审核意见第 4 节。

1. **输入核对：**
   - 找到两市因子库 683 日的签收位置和清单，记录路径、清单 SHA、覆盖日期和 f54_algo_union_strength、f126_algo_shock_withdrawal、f133_directional_taker_net 的买卖侧列名。
   - INDUSTRY-ALGOFLOW 需要的 PIT 行业映射、COMMONFLOW 等需要的有效股票集和交易日历，沿用第 1a 批已签收的输入。
   - 只在 wangly 上的文件按用机规则传到 wenjie。先报所需文件清单和总字节数，超过第"用机规则"一节的 3 GiB 停下。
2. **范围：** 正式期 2024-01-02 至 2026-10-30，683 日、两市。定义按第 1 批预注册，不改。因子库没有热身期，按定义的最早有效日（CROSSDAY 五日均值第 6 日、叠加标准化第 46 日，COMMONFLOW、SYNC、行业标准化第 41 日，WITHDRAWAL 的 20 个有效日、至少 10 日分位规则）之前的缺失记为结构性缺失，不往前回填，不缩短窗口。把这一点追加进第 1 批计算 PLAN 的第 17 轮一节，写明原计划的"601 日"改为 683 日、定义不变。
3. **计算：** 在 wenjie 上计算 16 列。先用一个季度试跑外推全期，外推不超过 6 小时就直接全期，超过就停下汇报。输出到 `/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch1b/fc-batch1b-<执行日期>-r01/`。
4. **验收**沿用第 2 批：
   - 每列 10 个独立前缀复算；
   - 逐列缺失率，按年和市场，结构性缺失单列；
   - 未来信息检查：改动 T 日 09:35:00 及以后的因子库值和 T 日之后的全部数据，所有列不变；
   - 1b 内及与第 1a、1c、2 批、TPLUSONE、第 3a 批、第 3b 批已签收列的 |r| > 0.95 的对。对照列按用机规则传到 wenjie，计入 3 GiB；
   - `market` 层每天同值。

   验收通过的族状态改为 `computed`，按 OVERVIEW 规则重新生成。

## E 部分（会话二）：PRESSURE-03 缺失分解

按审核意见第 3.1 节。不重算。

1. 所需的 PRESSURE 签收值和输入按用机规则传到 wenjie。
2. 按市场、年份统计 PRESSURE-03 各缺失原因的股票日数：主量缺失、历史有效数不足、历史标准差为 0。
3. 另报：历史标准差为 0 的股票日里，当日不在任何覆盖 ETF 的跟踪指数里的比例；与 ETF-LEAD 结构性缺失的股票日重合的比例。
4. 报告写进 `reviews/<执行日期>-batch3b-pressure03-missing.md` 和同名 JSON。

## F 部分（会话二）：剩余族分组报告

按审核意见第 5 节。只写报告，不计算，不发 Doris 查询，不调米筐，不改族文件。

1. 对象是这 13 个 `reviewed` 族：AUCTION-WITHDRAWAL-001、XDAY-RETENTION-002、EXEC-LOAD-001、EXEC-PACE-001、BASIS-IM-001、BASIS-LEAD-002、INDUSTRY-LEADLAG-001、MARKET-ABSORB-001、GAP-REJECTION-001、VOL-LIMITROOM-001、RESPONSE-REFILL-001、RESPONSE-RETENTION-001、RESPONSE-SLOPE-001。
2. 每族写：
   - 族文件里的主量和已登记的变体；
   - 数据来源，以及项目里是否已有已签收的输入；
   - 是否依赖正式引擎的逐单证据或前缀证据接口（第 3 轮核对过：引擎有逐单联合证据和成交到主动方的链接，但事件时间留存、同步起点、可比成熟度需要前缀证据接口）；
   - 能复用的已有代码，函数级列出；
   - 建议的批次和大致工作量。
3. 最后给一张分批建议表，写明每批的前提条件。原文没有的参数列为待定，不自己定。
4. 报告写进 `reviews/<执行日期>-round17-remaining-families.md`。

## 运行约束

- 所有服务器计算和 Doris 查询都在 wenjie，见"用机规则"。两个会话合计，wenjie 不超过 16 核；开始前按账户合计核对，不碰其他任务的 scope。
- 交易日 08:50–09:35 不查询、不计算、不下载；09:35–15:00 两个账户的下载合计不超过 5 Mbit/s。
- Doris 只发单日分页查询，走研究网关，用 wenjie 共享的 SQL 名额。
- 运行前按计算效率规约的正式运行前验收核对。**预检不通过就不启动。**
- 每个会话各用一份临时检出：`/tmp/wenjie-fc-round17-<a 或 e>-<标识>`，detached HEAD，版本为已推送的目标 SHA；本会话最后一次运行结束后按生命周期准则删除。wenjie 系统盘只剩约 1.6 GiB，输出和传输副本都放 hdd-store。
- 各部分验收后停下，不进模型。会话守到本会话最后一份报告推送为止；运行期间大约每分钟检查一次进程是否退出，异常立即诊断。

## 报告

- **会话一：**
  - `reviews/<执行日期>-batch3a-instability-diagnosis.md` 和同名 JSON：C 部分；
  - `reviews/<执行日期>-batch1b-acceptance.md` 和同名 JSON：D 部分；
  - `reviews/<执行日期>-round17-integration.md`：A–D 要点和链接、高相关对照表、传输清单、受阻事项。
- **会话二：**
  - `reviews/<执行日期>-batch3b-pressure03-missing.md` 和同名 JSON：E 部分；
  - `reviews/<执行日期>-round17-remaining-families.md`：F 部分。

## 停止条件（按工作项）

- 传输合计超过 3 GiB：停在需要传输的那一项，交审核。
- C 部分需要超过 20 条查询：停在 C，报告已做的样本。
- D 部分两市因子库不足 683 日，或缺 f54/f126/f133 任一买卖侧列：停在 D，交审核。
- D 部分外推超过 6 小时：停在 D。
- 验收某一列不通过：该列不签收，族状态保持 `reviewed`，其余列照常。
- 交易规则和审核意见的某一项冲突：以交易规则为准，停在该项，列出条款，交审核。
- 审核意见没有覆盖的冲突、原文没给的参数：停在那一族或列进待定参数表，不自己定。
- 运行前验收或容量准入不通过：不运行，写明原因。
- 运行中出现非预期的缺失或报错：停在当前阶段，保留已有输出，写明原因；不扩大范围重试。
- 需要新增 README 没有的字段或可选值：停在这一项，列进报告，不改 README。
- 自己新写的代码崩溃或有缺陷：修好后继续。

## 提交

按 `AGENTS.md` 的提交规则，每项完整改动单独提交、推送。

- **会话一：** A；B；C 的代码；C 的报告；D 的代码；D 的验收；整合说明。
- **会话二：** E 的代码；E 的报告；F 的报告。

main 上有其他会话同时提交，只暂存本会话的路径，用 `git commit -- <路径>`。本机测试用 `scripts/run_windows_pytest.py`，每次运行前确认没有别的 pytest 在跑，检测到就等。服务器只运行已推送的 SHA。

## 汇报

**会话一：**

- 各 commit 的 SHA；
- B 部分的改动；
- C 部分：原因分解表，两市空档前后完全相同的比例，不同的例子；
- D 部分：
  - 两市因子库的位置、清单 SHA 和覆盖日期；
  - 试跑外推和全期实际耗时；
  - 每列的缺失率（结构性缺失单列）、复算、未来信息检查、|r| > 0.95 的对；
- 传输清单：文件数、字节数、来源和目标路径、SHA 核对结果、清理时点；
- 各服务器运行的账户、起止时间（北京时间）、代码 SHA、输出路径和大小；
- 族目录各状态数量；受阻事项。

**会话二：**

- 各 commit 的 SHA；
- E 部分：原因分解表，以及与覆盖指数、ETF-LEAD 结构性缺失的重合比例；
- F 部分：分批建议表；
- 传输清单；各服务器运行的账户、起止时间、代码 SHA；受阻事项。
