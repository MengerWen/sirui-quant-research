# 因子候选表：第 6 轮（落实 P1a 审核、四项小核对、1c 批变体）

**目标：** 分三部分，完成后汇报并停下。
- A 部分：把 P1a 审核意见和用户决定写进族文件，18 个族推进到 `reviewed`；
- B 部分：四项小核对：静默期委托、分钟线两端是否含竞价成交、15:00 之后的快照、A 股最小报价单位；
- C 部分：登记 1c 批 8 个族的变体。

**依据：**
- [`research/factor-candidates/README.md`](../research/factor-candidates/README.md)：已定规则；
- [P1a 审核意见与用户决定](../research/factor-candidates/reviews/2026-11-02-p1a-claude-review.md)：用户 2026-11-02 全部确认；
- [P1a 整合说明](../research/factor-candidates/reviews/2026-11-02-p1a-integration.md)、[对照表](../research/factor-candidates/reviews/2026-11-02-p1a-crosswalk.md)、[数据核对](../research/factor-candidates/reviews/2026-11-02-p1a-data-checks.md)；
- [第 3 轮审核意见](../research/factor-candidates/reviews/2026-10-31-round3-claude-review.md)第 2.1 节：变体的通用规则；
- [第 3 轮 PLAN](2026-10-31-factor-candidates-round3.md) C 部分：变体的字段和登记方法；
- 根目录 `AGENT.md`：服务器、Doris 和下载规则；
- [代码复用与计算效率规约](../docs/agents/compute-efficiency.md)：适用于本任务新写的脚本和数据查询。

**不在范围内：**
- 写预注册、计算因子、训练模型；
- 米筐下载。审核意见第 4.2 节的期指合约数据由米筐全期取数任务按它的 PLAN 第 10 节执行，本任务只读已有数据；
- 1a 的运行、代码和 `batch1a` 相关文件；已冻结的 1a、1b 预注册；
- 其他会话正在运行的任务（沪市生产与补算、米筐全期取数等），包括它们的检出、输出和队列；
- 修改 README 的规则。本轮只提交 Claude 已写好的一条（A 部分第 2 步）。

## A 部分：写入 P1a 审核决定

1. **先提交并推送**本 PLAN 和审核意见 `reviews/2026-11-02-p1a-claude-review.md`，合为一个 commit。下文"P1a 审核 commit"指这个 commit 的 SHA。
2. **README 规则和校验**：README 第 4 节 `computed_forms` 一行已由 Claude 补上"`scope: industry` 不能用 `industry_relative`"（在工作区，未提交）。在 `scripts/validate_factor_candidates.py` 里照 `market` 那条加上这条校验，补一个测试，和 README 一起提交推送。
3. **统一规则**，按审核意见第 2 节：
   - `role`、`direction` 按第 2.2 节的表填写；另一份报告的用途或方向写进 `direction.note`；
   - 控制类族按第 2.3 节记 A 路线，`a_question` 至少含 Q4，原有的 Q2、Q3 保留；报告 b 的"B、无直接关系"写进 note；
   - FAM-LIQCOMMON-INDUSTRY-002 的 `computed_forms` 删去 `industry_relative`；
   - 改动的字段末尾注明"（P1a 审核修改，用户 2026-11-02 确认）"，改前原文记进整合说明。
4. **逐族修改**，按审核意见第 3 节和第 4.1、4.3–4.5、4.7 节：
   - 主定义按审核意见改写；
   - 审核意见列为变体、但本轮不登记的（不属于 1c 批的族），写进该族的 `computed_forms_note`，注明"变体候选，第 N 批登记"；
   - FAM-TPLUSONE-GAINMASS-001、FAM-CLOSE-CONCENTRATION-001：主定义的数据来源改为米筐全期取数的 T−1 全天 1 分钟线，`cost` 改为 C1；全天逐笔版写成变体候选；
   - FAM-CLOSEAUC-RESID-002：主量改为"15:00 撮合后快照上的最后可见残余"，`cost` 改为 C2；按订单重建的最终残余写成第 4 批的变体候选；
   - FAM-TICK-DISCRETENESS-001：主量写成"100 ÷ 有效参考前收"；"规则版本映射"的数据项按 B 部分第 4 项的结论处理；
   - FAM-STYLE-EXPOSURE-001：改为 A / Q4，保持 `idea`；
   - FAM-LIMIT-CAGE-003：保持 `idea`，注明放第 4 批；
   - 报告 b 写错的 DOI，按第 4.7 节在对应族的 `sources` note 里写明正确编号，原报告不改。
5. **四项已有族补充**，按审核意见第 3 节第 6 条：在 FAM-BASIS-LEAD-002、FAM-INDUSTRY-ALGOFLOW-001、FAM-INDUSTRY-LEADLAG-001、FAM-PREV-LIMIT-001 的 `computed_forms_note` 里各加一条"P1a 补充，变体候选"，写明来源提案 ID 和一句话内容。不改这些族的 `variants` 和其他字段，不动 1a、1b 预注册文件。
6. **数据元数据**：
   - TPLUSONE、CLOSE-CONCENTRATION 的分钟线数据项按米筐全期取数 PLAN 的范围填，状态按 B 部分第 2 项的结论填；
   - FUT-EXPIRYCLOCK、FUT-OIMIGRATION、FUT-CURVESTATE 加上数据项"米筐期指全部挂牌合约日线；当月、下月合约 1 分钟线（米筐全期取数 PLAN 第 10 节，未下载）"，状态 `to_check`。
7. **审核记录和状态**：给 20 个新族各加一条 `review`：
   - 字段：`round: p1a`、`reviewer: Claude`、`date: "2026-11-02"`、`commit: <P1a 审核 commit>`；
   - 18 个族 `verdict: pass`；FAM-STYLE-EXPOSURE-001、FAM-LIMIT-CAGE-003 为 `verdict: revise`；
   - `comments`：照抄审核意见第 6 节该族的结论，加上"要改的"一列所指各条的一句话摘要；
   - 18 个族的 `status` 改为 `reviewed`。改完后字段不齐的，保持原状态，列进整合说明。
8. **校验与提交**：校验通过，重新生成 `OVERVIEW.md`。测试按 `AGENTS.md` 用 `scripts/run_windows_pytest.py` 跑 `scripts/tests/test_factor_candidates.py`。测试里写死了族数或状态数的，改成新数字，并在 commit 里写明原因。全部通过后提交推送。

## B 部分：四项小核对

只做单日、单证券的小查询，读服务器上已有的米筐分钟线，不新下载。规则：
- Doris 按 `AGENT.md` 和 `QueryPlan` 的规则执行；交易日 08:50–09:35 不发查询；
- 米筐分钟线只读已有数据集：深市可用 `rq1m-szse-signal-20261029-r01`，深沪都可用全期取数已签收的日期（`rq1m-full-20261031-r01`，2024-01-02 至 2026-07-21）；
- 不在服务器上运行计算；用当时有余量的账户，不影响 1a 和沪市生产。

1. **静默期委托**（审核意见第 4.6 节）。深沪各 2 只股票、1 天，读 09:15–09:31 的委托、成交、撤单：
   - 深市按通道序号、沪市按沪市生产已重建的通道序号排序；
   - 看最后一笔开盘竞价成交和第一笔连续竞价事件之间有没有委托，这些委托的时间戳是什么；
   - 结论：能识别 09:25 撮合后到 09:30 之间提交的委托，就写明识别规则，建议登记 FAM-AUCCARRY-SILENT-001；识别不了，建议 `parked`，写明原因。本轮不新建族文件，交审核。
2. **分钟线两端**（审核意见第 4.1 节）。深沪各 2 只股票、2 天，用米筐 1 分钟线和同日 Doris 逐笔成交对照：
   - 标为 09:31 的线：成交量等于"09:25 竞价成交 + [09:30, 09:31) 连续竞价成交"，还是只等于后者；
   - 标为 14:58、14:59 的线是否没有成交；标为 15:00 的线的成交量、成交额是否等于收盘竞价撮合（15:00 及以后的成交记录）；
   - 结论决定 TPLUSONE、CLOSE-CONCENTRATION 的分钟线公式能不能用；能用的，对应数据项改为 `verified`，范围写明"核对样本"。
3. **15:00 之后的快照**（审核意见第 3 节第 5 条）。深沪各 2 只股票、1 天，其中 1 只当天收盘封涨停或跌停。读 14:59:50 至 15:05 的官方快照：
   - 收盘撮合之后有没有快照帧；该帧的最新价是否等于收盘价，累计成交量是否等于全天成交量，买一、卖一是否不交叉；
   - 封板股票的买一（或卖一）价是否等于涨停（或跌停）价，挂单量是多少；
   - 结论：FAM-CLOSEAUC-RESID-002 的"最后可见残余"取哪一帧、哪几个字段。
4. **最小报价单位**（审核意见第 4.3 节）。查沪深交易所现行交易规则的原文，确认 A 股申报价格最小变动单位为 0.01 元，以及 2024-01 以来有没有变化。记下规则名称、条款号和链接。不查数据库。
5. 结果写进 `reviews/<执行日期>-round6-checks.md`，凭证写进同名 JSON。对应族的 `data` 状态按结果更新；查询失败或没有权限的保持 `to_check`。提交推送。

## C 部分：1c 批变体

范围是审核意见第 5 节的 1c 批：
- FAM-FLOAT-SUPPLY-001
- FAM-TICK-DISCRETENESS-001
- FAM-REGIME-RULESET-001
- FAM-REGIME-LISTINGAGE-001
- FAM-REGIME-REOPEN-001
- FAM-FUT-EXPIRYCLOCK-001
- FAM-FUT-OIMIGRATION-001（只登记日线口径）
- FAM-FUT-CURVESTATE-001（只登记日线口径）

步骤：

1. **登记方法**同第 3 轮 PLAN C 部分第 1–4 步：只登记族文件里已写出的变体，写在 `variants` 列表里，字段相同；原文没给数值的参数列进待定参数表，不自己定。
2. **通用规则直接写进每个变体的 `definition`**，按第 3 轮审核意见第 2.1 节：历史窗口 20 日、至少 15 个有效日；`ts_zscore_own_history` 用 60 个观测、至少 40 个；正的规模量先取对数；`change_vs_prev_day` 只在族的逻辑写到逐日变化时登记；同一主量已有自身历史标准化的，不再登记 `vs_prior_window`。
3. **`cs_rank` 不单独登记**，模型预处理已按日做截面标准化。`market` 层的族只登记 `raw`、`ts_zscore_own_history`，以及逻辑写到的逐日变化。
4. **类别变量**：交易规则类别、上市阶段分段、停复牌状态这类量，`definition` 写明"类别变量，按原生类别输入，不做截面标准化"，在变体表里单列。模型 PLAN 需要为它们另开一条预处理路径，和市场层因子的时间序列标准化同理，写进整合说明。
5. **自由流通口径**（FLOAT-SUPPLY）：登记，数据状态记 `to_check`，注明要先核对米筐 `get_shares` 自由流通股本的历史口径是否按当时可知。
6. **变体表** `reviews/<执行日期>-round6-batch1c-variants.md`：
   - 每族的变体数，`market` 层的变体数；
   - 类别变量清单；
   - 待定参数表；
   - 每个变体要用的数据，以及现在是否就绪（Doris L1 日线、股本、ST、涨跌停价已有；期指合约日线等米筐第 10 节下载）。
7. 校验通过，重新生成 `OVERVIEW.md`，提交推送。变体登记后交 Claude 审核；审核通过后再写预注册和计算 PLAN，不在本轮做。

## 整合说明

`reviews/<执行日期>-round6-integration.md`，写：
- A 部分：统一规则落实前后对照、逐族修改的前后对照、仍缺字段的族、状态变化；
- B、C 部分的要点和指向各自文件的链接；
- 类别变量对模型预处理的要求；
- 受阻事项。

## 停止条件（按工作项）

- 审核意见没有覆盖的冲突：停在那一族，列进整合说明，其余照常。
- 数据核对的查询失败或没有权限：该项保持 `to_check`，其余照常。
- 读通道序号需要改研究网关或沪市生产代码：停在这一项，写明要改什么，其余照常。
- 原文没给的参数：列进待定参数表，不自己定。
- 需要新增 README 没有的字段或可选值：停在这一项，列进整合说明，不改 README。`computed_forms_note` 和变体的字段不算新增。
- 自己新写的脚本崩溃或有缺陷：修好后继续。

## 提交

按 `AGENTS.md` 的提交规则，每项完整改动单独提交、推送：A 部分第 1 步、第 2 步各一个 commit，A 部分其余、B、C 各自单独提交。main 上有其他会话同时提交，只暂存本任务的路径，用 `git commit -- <路径>`。

## 汇报

- 各 commit 的 SHA；
- A 部分：族目录总数，`reviewed` 的数量，仍是 `idea` 的族和原因，改动要点；
- B 部分：四项逐项结论；
- C 部分：变体数（其中 `market` 层、类别变量各多少）、待定参数；
- 受阻事项。
