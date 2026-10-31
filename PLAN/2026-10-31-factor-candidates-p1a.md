# 因子候选表：P1 第一批维度的因子族

**目标：** 为 12 个 P1 维度登记因子族，做法同第 2 轮（P0 维度）。分两部分：
- A 部分：给 GPT 准备材料，做完汇报并停下；
- B 部分：GPT 报告放进 `sources/` 以后，整合成族文件，交 Claude 审核。

**依据：**
- [`research/factor-candidates/README.md`](../research/factor-candidates/README.md)：已定规则；
- 用户 2026-10-31 同意先做和 P0 共用数据的 P1 维度。名单由 Claude 按[第 1 轮审核意见](../research/factor-candidates/reviews/2026-10-30-round1-claude-review.md)整理：第 1 轮从 P0 降到 P1 的 17 个维度里，去掉和现有因子重叠多的 3 个（LOB-DEPTH、LOB-RESILIENCE、CANCEL-SUPPLY）和缺数据的 2 个（ETF-PREMIUM、ETF-CREATION），剩下 12 个；
- [第 2 轮 PLAN](2026-10-30-factor-candidates-round2.md)：A、B 两部分的做法，本 PLAN 没写到的细节照它执行；
- [第 2 轮审核意见](../research/factor-candidates/reviews/2026-10-31-round2-claude-review.md)：族的合并标准；
- [数据清单](../research/factor-candidates/data-inventory-20261027.md)，以及第 2–4 轮的数据核对结果；
- 根目录 `AGENT.md`。

**这一批的 12 个维度：**

| 维度 ID | 名称 | 备注 |
|---|---|---|
| DIM-AUCTION-CARRY | 竞价需求向连续交易的承接 | 跟 AUCTION-DEMAND |
| DIM-MARKET-BREADTH | 市场宽度、涨跌停扩散与板块分化 | 跟 MARKET-OPEN |
| DIM-LIQUIDITY-COMMON | 市场和行业流动性的共同变化 | 跟 MARKET-OPEN |
| DIM-FUT-LEAD | 期现同步方向与领先滞后状态 | 已有 FAM-BASIS-LEAD-002，只补充逻辑不同的族 |
| DIM-FUT-TERM | 期货期限结构、到期与移仓状态 | 跟 FUT-BASIS |
| DIM-LEADER-OPEN | 事前定义龙头的开盘与信息传播 | 跟 INDUSTRY-FLOW |
| DIM-TPLUSONE-INVENTORY | T+1 下的可卖库存与隔日释放压力 | 跟 PREV-ACTIVITY |
| DIM-HIST-TRDSIZE | 历史收盘集合竞价异动 | 跟 PREV-ACTIVITY |
| DIM-FLOAT-CAPACITY | 流通规模、可交易供给与价格离散度 | 日线控制类 |
| DIM-STYLE-STATE | 市值、价值、成长、动量等风格状态 | 日线控制类 |
| DIM-TRADING-REGIME | 板块、ST、上市年龄、停复牌与规则版本 | 日线控制类 |
| DIM-PRICE-LIMIT | 涨跌停距离、封板历史与供需截断 | 已有 FAM-VOL-LIMITROOM-001、FAM-PREV-LIMIT-001，只补充逻辑不同的族 |

**不在范围内：**
- 登记变体、写预注册、计算因子、训练模型；服务器上的计算；
- 修改 README 的规则，或改动 GPT 报告里的逻辑判断；需要时停下汇报；
- 同时进行的其他任务改动的文件：因子候选第 5 轮独占 `families/`、`dimensions.yaml`、`OVERVIEW.md` 的修改，直到它的 A 部分推送；米筐全期取数和模型代码改造的文件；深市、沪市生产与补算的检出、输出和队列。

## A 部分：给 GPT 准备材料

本部分只读已提交的内容，不改 `families/`、`dimensions.yaml`、`OVERVIEW.md`。第 5 轮可能正在同一个工作目录里改这些文件，所以读族文件和维度表时，用 `git show <commit>:<路径>` 读 `origin/main` 上最新已提交的版本，不读工作区，并在材料里写明 commit。

1. **先提交并推送**本 PLAN 和 `docs/prompts/2026-10-31-factor-candidates-gpt-p1a.md`，合为一个 commit。
2. **材料**放在 `research/factor-candidates/reviews/<执行日期>-p1a-inputs/`：
   - `p1a-dimensions.md`：
     - 开头一节"数据说明"：数据清单的要点；第 2–4 轮核对过的结论（竞价成交和竞价快照的取法、米筐 1 分钟线的时间标签和 09:35 最晚能用的线、公告入库时间、IOPV 没有、指数权重按月、申万行业）；米筐全期取数的范围（深沪股票、6 个指数、IF/IH/IC/IM 主力合约的 1 分钟线）；Doris 的日线、股本、复权、涨跌停价。每条注明出处文件。
     - 之后按维度列 12 个维度的登记内容：名称、各报告的作用机制、`routes`（注明"报告的说法"）、数据各项及状态、待解决的问题。只转写，不加判断。
   - `p1a-report-leads.md`：第 1 轮三份报告对这 12 个维度提过的具体因子或指标线索，按维度分组原文摘录，每条注明报告和章节。重复的保留，标出重复。
   - `existing-families.md`：现有的全部非参照族，每族写 ID、维度、名称、`route` 和 `a_question`、`role`、`scope`、`observation` 原文、`computed_forms`、状态；第一批已登记的变体，写变体 ID 和一句话定义。用途是让 GPT 不重复提出已有的族。
   - 现有因子的说明直接复用第 2 轮的 `reviews/2026-10-30-round2-inputs/existing-factors.md` 和沪市附录，不重新生成，在 `p1a-dimensions.md` 开头写明这两个文件的路径。
   - 每个文件写明生成依据的 commit，报告文件大小。单个文件超过约 200 KB 时，按维度拆分，不截断。
3. 提交推送，汇报后停下。

**A 部分验收：** 三份新材料已生成，内容只转写不判断，commit 已推送。

## B 部分：整合 GPT 报告

**开始条件，三项都满足才开始：**
- 报告已经放进 `research/factor-candidates/sources/`，文件名形如 `<日期>-p1a-<编号>.md`，`sources/INDEX.md` 已更新；
- 因子候选第 5 轮的 A 部分已推送到 main；
- 开始前先拉取最新的 main。工作区里如有其他会话未提交的 `families/`、`dimensions.yaml`、`OVERVIEW.md` 改动，等它们提交后再开始。

步骤按第 2 轮 PLAN 的 B 部分第 1–10 步执行，文件名里的 `round2` 换成 `p1a`。另加三条：
1. **合并标准**按第 2 轮审核意见：同一个量只是带不带正负号、换了个分母或窗口，算同一族的变体；方向只用于事后诊断，不作为分开登记的理由。
2. **和已有族查重**：每个新族先和 `existing-families.md` 里的族比。观测对象和机制相同的，不新建族，把报告的要点作为补充写进整合说明，交审核决定是否并入已有族。
3. **覆盖**：只登记这 12 个维度的族。报告顺带提出其他维度的族，记进整合说明，不登记。

**B 部分验收：** 报告里的族全部入表或写明去向；校验通过；整合说明已写；commit 已推送。之后由 Claude 审核。

## 停止条件（按工作项）

- GPT 报告还没放进 `sources/`，或者第 5 轮 A 部分还没推送：B 部分不开始，A 部分照常完成。
- 报告内容需要新增 README 没有的字段或可选值：停在该族，列进整合说明，不改 README。
- 数据核对需要查询：只按第 2 轮 PLAN 第 4 步的规则做单日、单证券的小查询；交易日 08:50–09:35 不发查询。
- 自己新写的脚本崩溃或有缺陷：修好后继续。

## 提交

按 `AGENTS.md` 的提交规则，每项完整改动单独提交、推送。main 上有其他会话同时提交，只暂存本任务的路径，用 `git commit -- <路径>`。

## 汇报

- A 部分：commit SHA、三份材料的路径和大小、受阻事项。
- B 部分：commit SHA、各维度的族数量、和已有族重复的情况、整合说明的要点、受阻事项。
