# 因子候选表：第 5 轮（定稿第一批，运行 1a）

**目标：** 完成第 4 轮剩下的定稿工作，按审核意见改好第一批计算 PLAN，做两项开算前小核对，然后在服务器上运行 1a（33 个只用日线的变体），出验收报告后停下。

**依据：**
- [`research/factor-candidates/README.md`](../research/factor-candidates/README.md)：已定规则；
- [第 4 轮审核意见与用户决定](../research/factor-candidates/reviews/2026-10-31-round4-claude-review.md)：用户 2026-10-31 全部确认，包括 1a 的运行授权；
- [第 3 轮审核意见](../research/factor-candidates/reviews/2026-10-31-round3-claude-review.md)（含 49/13 的更正）；
- [第 4 轮 PLAN](2026-10-31-factor-candidates-round4.md) 的 A3–A7 和 C 部分；
- [第 4 轮整合说明](../research/factor-candidates/reviews/2026-10-31-round4-integration.md)、[小核对结果](../research/factor-candidates/reviews/2026-10-31-round4-checks.md)、[复用凭证](../research/factor-candidates/reviews/2026-10-31-round4-compute-reuse.json)；
- [第一批计算 PLAN 草稿](2026-10-31-factor-candidates-batch1-compute.md)；
- 根目录 `AGENT.md`；[代码复用与计算效率规约](../docs/agents/compute-efficiency.md)；[服务器写入与产物生命周期准则](../docs/agents/storage-lifecycle.md)。

**不在范围内：**
- 1b 的 16 个变体（等两市因子库都交付）；第 2–4 批；训练模型；
- 修改正式因子引擎；
- 修改 README 的规则；需要时停下汇报；
- 其他会话正在运行或排队的任务：深市 344 生产与补算、沪市 340 正式生产与补算，包括它们的运行检出、输出、scope 和队列；
- 同时进行的三项任务改动的文件：
  - 米筐全期取数独占米筐取数代码（`MinuteDataset`、`market_minutes`、`window_check` 及其测试）。本任务需要改这些代码的，等它提交后再改；只读调用不受限；
  - 模型代码改造独占 `因子/algobench/src/algobench/ml/`、`scripts/*intraday_ml*` 和 `scripts/_open5m_330_common.py`；
  - P1 族研究在 B 部分之前只写 `research/factor-candidates/reviews/<日期>-p1a-inputs/`。本任务独占 `families/`、`dimensions.yaml` 和 `OVERVIEW.md` 的修改，直到本轮 A 部分推送。

## A 部分：定稿

1. **先提交并推送**下列文件，合为一个 commit：
   - 本 PLAN；
   - `research/factor-candidates/reviews/2026-10-31-round3-claude-review.md`（49/13 的更正）；
   - `research/factor-candidates/reviews/2026-10-31-round4-claude-review.md`；
   - `docs/prompts/2026-10-30-factor-candidates-gpt-round1.md`（第 1 轮 GPT prompt，之前漏提交）。

   下文"第 4 轮审核 commit"指这个 commit 的 SHA。
2. **完成第 4 轮 PLAN 的 A3–A7**，数量门按 49 个变体、13 个 `market` 层。
3. **写入第 4 轮审核意见第 3 节**：
   - 三个竞价族：快照数据项改为 `verified`，范围写"撮合前各帧的字段格式（一档为虚拟价和虚拟匹配量，二档为未匹配量；二档两侧为零记未匹配量为零）"。
   - FAM-AUCTION-IMBALANCE-001：主量名称和 `definition` 写明用末帧，叫"撮合前最后可见状态"，不当作最终清算状态。变体候选里加一条：末帧未匹配量除以最终匹配量（最终匹配量取 09:25 竞价成交的合计）。竞价族的变体到第 3 批再正式登记，这里只写进族文件的说明。末帧与最终价不一致这件事记进整合说明，不新建族。
   - FAM-ETF-ARB-002：`status: parked`，`status_reason` 写"公司快照库无 IOPV 字段，申赎清单不可得（用户 2026-10-31）"。
   - FAM-EVENT-AGE-001、FAM-EVENT-CONGESTION-001：公告数据项改为 `verified`，范围写"按交易日计年龄，以入库时间早于 09:35 为可用条件"。
4. **审核记录**：
   - A3–A7 里按第 4 轮 PLAN 写的审核记录，`commit` 照第 4 轮 PLAN 的写法，填第 3 轮审核意见所在的 commit `e7c51cc4`；
   - 本轮第 3 步改动的族，另加一条 `round: 4`、`reviewer: Claude`、`date: "2026-10-31"` 的记录，`commit` 填上面的第 4 轮审核 commit。
5. **校验与提交**：校验通过，重新生成 `OVERVIEW.md`；按 `AGENTS.md` 用 `scripts/run_windows_pytest.py` 跑 `scripts/tests/test_factor_candidates.py`；全部通过后提交推送。

## B 部分：预注册和计算 PLAN

1. **预注册** `PLAN/factor_preregister_candidates_batch1_v1.yaml`：按第 4 轮 PLAN 的 C1 和计算 PLAN 草稿第 1 节写，数量门 49/13。每条记录加 `batch: 1a` 或 `1b`，1a 33 个、1b 16 个，按第 4 轮审核意见第 4.1 节的表。族文件的 `preregistration` 指向这个文件。
2. **改计算 PLAN** `PLAN/2026-10-31-factor-candidates-batch1-compute.md`，按第 4 轮审核意见第 4 节：
   - 分 1a、1b 两批；本 PLAN 只授权 1a；
   - 1a 从热身期起点算到最近一个完整交易日，不停在 2026-06-30。截止日以 Doris 日线和米筐参考数据的实际覆盖为准，写进 manifest；
   - 股票池每天按两市因子库的同一规则确定，2026-06-30 以后同样按这条规则；
   - 两处输入简化：沪深 300 跳空用指数日线开盘价；申万一级行业用 D−1 之前最近一个月末的分类，只用历史分类，不用最新分类回填；
   - 检查按第 4.4 节收缩：不做速度门、多配置测速、恢复场景矩阵、每日 S3 发布和日收据；按阶段可重跑；
   - 删掉草稿里所有"50/14"和"第 50 个变体"的说法。
3. 提交推送。

## C 部分：开算前的两项小核对

规则同第 4 轮 B 部分：Doris 按 `AGENT.md` 和 `QueryPlan` 的规则，每条查询一个交易日；米筐只做最小调用；交易日 08:50–09:35 不发查询。

1. **成交笔数口径**：每个市场 3 个股票日，对比日线的成交笔数和 L2 逐笔成交的笔数（全天）。对不上的，写明差在哪里（是否含竞价成交、撤单等），GRAIN 族里用到成交笔数的变体在定义里注明口径。
2. **指数日线开盘价**：沪深 300 抽 3 个交易日，核对日线开盘价等于 09:30 那根 1 分钟线的开盘价。对不上的，VAR-MARKET-GAP-001-04 停下，不进 1a，其余照常。

结果写进 `reviews/<执行日期>-round5-checks.md`，凭证写进同名 JSON，提交推送。

## D 部分：运行 1a

**用户授权（2026-10-31）：**
- 只算 1a 的 33 个变体；
- 只发单日的 Doris L1 查询；米筐只取申万行业的月末快照和指数日线；
- 一个账户，不超过 16 核；
- 交易日 08:50–09:35 不查询、不计算；
- 算完出验收报告后停下，不算 1b，不进模型。

**账户和时间：**
- 默认用 wangly，在深市 344 生产和深市补算都结束以后开始。
- 另一台确有余量、不影响正在运行的任务时，可以提前在那台运行。先读该账户的进程、CPU、内存和 Doris SQL 名额占用，写明依据。
- Doris 查询使用账户共享的 SQL 名额，不另设名额。
- 米筐授权只在 wenjie。行业和指数日线优先复用已有的数据集（例如 10-29 周期测量和后续核对用过的行业数据）。确需新取的，在 wenjie 上取，数量很小；和米筐全期取数共用每天的额度和单连接约定，不和它同时连接。取到的数据经已有的 wenjie → wangly 传输合同传过去。

**运行检出：** 运行副本有任务依赖时不更新它。用 `/tmp/<账户>-fc-batch1a-<标识>` 下的 detached HEAD 临时检出，版本为已推送的目标 SHA，结束后清理。

**步骤：**
1. 运行前按计算效率规约的正式运行前验收核对；这批计算量小，按规约里"预计剩余正式计算在 30 分钟以内"的条款处理，记录全程，不做速度门。
2. 先跑一个月的数据，核对输出列数、`market` 层每天同值、缺失率是否在预期之内，再跑全区间。
3. 输出写到 `/home/<账户>/hdd-store/outputs/sirui/factor-candidates/batch1a/<RUN_ID>/`：每个市场一个 Parquet 文件（或按年分片），一个共用的 `market` 表，一个 manifest。manifest 写代码 SHA、预注册文件 SHA、输入数据身份、截止日、股票池规则。
4. **验收**，按第 4 轮审核意见第 4.4 节：
   1. 抽样人工复算：每族 10 个股票日，含停牌、新股、涨跌停各至少 1 个；
   2. 逐列缺失率，按年和市场分开；
   3. 未来信息检查：把 T 日 09:35 以后才有的字段（T 日收盘、最高、最低、成交量等）改成随机数，T 日输出不变；
   4. 同族变体两两相关，超过 0.95 的列出，附建议留哪个，交审核，不自己删；
   5. `market` 层列每天对所有股票同值。
5. 验收报告写进 `research/factor-candidates/reviews/<执行日期>-batch1a-acceptance.md`，凭证写进同名 JSON，提交推送。族状态先不改，等审核。
6. 临时检出和临时文件按生命周期准则清理。

## 停止条件（按工作项）

- A 部分变体数和 49/13 对不上：停在 A，列出差异；B、C 照常。
- C 部分某项核对不通过：按 C 部分各条的写法处理，其余照常。
- 1a 运行前验收不通过，或者账户容量、内存准入不通过：不运行，写明原因。
- 运行中出现非预期的缺失或报错：停在当前阶段，保留已有输出，写明原因；不扩大范围重试。
- 需要新增 README 没有的字段或可选值：停在这一项，列进整合说明，不改 README。
- 自己新写的代码崩溃或有缺陷：修好后继续。

## 提交

按 `AGENTS.md` 的提交规则，A、B、C、D 各自单独提交、推送。main 上有其他会话同时提交，只暂存本任务的路径，用 `git commit -- <路径>`。服务器只运行已推送的 SHA。

## 汇报

- 各 commit 的 SHA；
- A：族目录总数、各状态数量、变体逐族核对结果；
- B：预注册的记录数（1a/1b）、计算 PLAN 改了什么；
- C：两项核对的结论；
- D：账户、起止时间（北京时间）、代码 SHA、截止日、输出路径和大小、验收结果，以及相关超过 0.95 的变体对；
- 受阻事项和清理结果。
