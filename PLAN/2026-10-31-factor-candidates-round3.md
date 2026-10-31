# 因子候选表：第 3 轮（写入审核决定、可行性核查、第一批变体）

**目标：** 分三部分，完成后汇报并停下。
- A 部分：把第 2 轮审核意见和用户决定写进族文件，族数从 48 合并到 34；
- B 部分：核查最大的几项依赖：逐单识别结果、IOPV、ETF 指数权重、竞价字段语义、公告首发时间；
- C 部分：登记第一批族的变体。

**依据：**
- [`research/factor-candidates/README.md`](../research/factor-candidates/README.md)：已定规则；
- [第 2 轮审核意见与用户决定](../research/factor-candidates/reviews/2026-10-31-round2-claude-review.md)：用户 2026-10-31 全部确认；
- [第 2 轮整合说明](../research/factor-candidates/reviews/2026-10-31-round2-integration.md)和[对照表](../research/factor-candidates/reviews/2026-10-31-round2-crosswalk.md)；
- [数据清单](../research/factor-candidates/data-inventory-20261027.md)、[第 2 轮 A 部分数据核对](../research/factor-candidates/reviews/2026-10-30-round2-data-checks.md)；
- 根目录 `AGENT.md`：服务器、Doris 和下载规则；
- [代码复用与计算效率规约](../docs/agents/compute-efficiency.md)：适用于本任务新写的脚本和数据查询。

**不在范围内：**
- 计算因子、写预注册文件、训练模型；
- 服务器上的计算任务；
- 其他会话正在运行的任务（深市生产与补算、沪市定参、米筐全期取数等），包括它们的检出、输出和队列；
- 修改 README 的规则。需要时停下汇报。

## A 部分：写入审核决定

1. **先提交并推送**本 PLAN 和审核意见 `reviews/2026-10-31-round2-claude-review.md`，两者合为一个 commit。下文"审核 commit"指这个 commit 的 SHA。
2. **合并 14 组**，按审核意见第 2 节的表。每组：
   - 被并入族的六段逻辑逐段写进保留族，格式同 FAM-ACTIVITY-CAPACITY-001：每段写成"报告a：……报告b：……"。保留族原来只有一份报告的，原文前补上报告标记。
   - `a_question`、`computed_forms`、`data`、`sources`、`overlap.nearest_existing` 取并集；`availability.inputs` 合并去重。
   - `direction` 按审核表的"合并后的 `direction`"一列填写，两种假说写进 `direction.note`。
   - `cost` 按保留族的主定义填写；并入的变体需要更高成本的，写进整合说明。
   - 删除被并入的族文件。对照表加一列"第 3 轮去向"，逐行写明。
   - 两组特殊情况：
     - FAM-AUCPRICE-STABILITY-001 拆开并入：反复、翻转、离散度的部分并入 FAM-AUCTION-INSTABILITY-001；单向漂移和最终价偏离晚段指示价的部分并入 FAM-AUCTION-REVISION-001。
     - FAM-MKTOPEN-REGIME-001：隔夜跳空的部分并入 FAM-MARKET-GAP-001，开盘 5 分钟共同收益和跳空回补比例并入 FAM-MARKET-ABSORB-001。上涨家数占比不并入，原文记进整合说明，留给下一轮写 DIM-MARKET-BREADTH 的族时用。
   - 某一组合并时发现审核表没有覆盖的冲突，例如两份报告对同一输入的截止时刻写法不同：停在这一组，列进整合说明，其余照常。
3. **改归维度**，按审核意见第 3 节：
   - FAM-BASIS-LEAD-002 → DIM-FUT-LEAD；
   - FAM-VOL-LIMITROOM-001、FAM-PREV-LIMIT-001 → DIM-PRICE-LIMIT。
   族 ID 不变。
4. **主定义调整**，按审核意见第 4.6 节和第 5 节。改动的段落末尾注明"（第 2 轮审核修改，用户 2026-10-31 确认）"，改前原文记进整合说明。
   - FAM-MARKET-GAP-001：主量改为 T-1 已确定的沪深 A 股名单里，各股机械调整后开盘跳空的等权截面中位数，用日线开盘价和有效参考昨收，单位 bp；指数跳空改为变体。成本 C0。
   - FAM-GAP-STATE-001：数据来源改为日线开盘价，成本改为 C0。
   - FAM-XDAY-RETENTION-002：历史留存率按买向、卖向分别计算，不按"与今日方向相同"筛选；输入为已有因子值、日线和分钟线价格，成本改为 C1。
   - FAM-INDUSTRY-LEADLAG-001：主定义用报告 a 的固定同业篮子；报告 b 按当日相对收益选龙头的做法改为变体。
5. **既有族 FAM-BASIS-IM-001**，按审核意见第 4.7 节修改：
   - `logic.mechanism` 改为："量化中性产品用 IM 空头对冲。贴水加深、快速走阔时，已有空头按市值计是盈利的，但新开对冲和移仓的成本上升，中性产品的对冲成本变高、承压，可能被动减仓。"
   - `logic.observation` 改为用实际持有的主力合约计算，主力规则沿用米筐全期取数 PLAN（`rule=0, rank=1`），不用连续合约拼接。临近到期的换月规则：报告 a 给了具体天数的，照原文写；没给的，写明"换月天数待定"，列进整合说明，不自己定。
   - `direction`、`falsifier`、`priority` 和邹哥的口述出处不变；`sources` 补上报告 a。
6. **补齐 `data` 元数据**：缺 `frequency`、`history_from`、`coverage`、`point_in_time` 的，按数据清单和第 2 轮 A 部分的核对结果补齐，每项注明依据。清单和核对结果都没有覆盖的，不填占位值，该族保持 `idea`，列进整合说明。
7. **审核记录和状态**：给 34 个族各加一条 `review`：
   - 字段：`round: 2`、`reviewer: Claude`、`date: "2026-10-31"`、`verdict: pass`、`commit: <审核 commit>`；
   - `comments`：照抄审核意见第 5 节该族的"结论"和"意见"两列；
   - 字段齐全、达到 `specified` 要求的族，`status` 改为 `reviewed`；仍缺字段的保持原状态，列进整合说明。
8. **校验与提交**：校验通过，重新生成 `OVERVIEW.md`。测试按 `AGENTS.md` 用 `scripts/run_windows_pytest.py` 跑 `scripts/tests/test_factor_candidates.py`。测试里写死了族数的，改成新数字，并在 commit 里写明原因。全部通过后提交推送。

## B 部分：可行性核查

只读代码，只做单日、单证券的小查询。查询规则：
- Doris 按 `AGENT.md` 和 `QueryPlan` 的规则执行；米筐只做最小调用；
- 交易日 08:50–09:35 不发查询；
- 不在服务器上运行计算。

1. **逐单识别结果**（审核意见第 4.1 节）。读深市、沪市正式因子引擎的代码，入口从 `因子/algobench/src/algobench/formal_engine.py`、`因子/algobench/src/algobench/formal/` 和两份正式清单 `因子/algobench/configs/open5m_corrected_344_scope_v3.json`、`sse_public_340_scope_v3.json` 开始。回答：
   1. 引擎内部有没有逐订单的 union 证据，例如 f54 计算前的逐单值；在哪个函数、什么数据结构里；
   2. 成交能不能关联到主动方订单，并拿到成交金额和时间戳；
   3. 识别证据怎样随时间成熟：同一订单在 09:3x 时的证据，是否要用到它之后的子单；09:35 截断时，越晚的订单证据越少，这个偏差在代码里有没有处理；
   4. 在同一次计算里加新的因子函数，能不能拿到上面这些信息；需要改哪些模块；按代码结构估计每个交易日新增的计算量，不实际运行。

   然后对审核意见第 4.1 节列的每个族，给出结论：可以写进引擎、需要另开一遍计算、或者算不了，并写明理由。读代码时不改动其他会话正在使用的检出。
2. **IOPV**：沿用第 2 轮 A 部分验证过的 `external_gateway(history=False)` 路径，查一个交易日、深沪各一只主要 ETF 的官方快照：有没有 IOPV（参考净值）字段；09:30–09:35 有没有值；更新频率多少。需要改研究网关的，停在这一项，写明要改什么。
3. **ETF 跟踪指数的历史权重**（审核意见第 4.4 节）。米筐只做最小调用：
   1. 用什么接口把 ETF 对应到跟踪指数；
   2. 米筐取数 PLAN 的六个指数，再加一个行业类 ETF 的跟踪指数，`index_weights` 最早从哪天有数据、多久更新一次、生效日期怎样表示，能不能按时点取。
4. **沪市竞价成交**：第 2 轮 A 部分在 600000 的 09:25:00–09:25:01 窗口没有查到成交。同一只股票、同一天，把窗口放宽到 09:15–09:30，看沪市竞价成交的时间戳和成交类型字段实际怎样记录，再和日线开盘价对照。
5. **竞价字段语义**：深沪各一只股票、一天，读 09:15–09:25 的官方快照。写明以下几项各在哪个字段、什么口径：虚拟参考价、虚拟匹配量、未匹配量及其方向；最终虚拟价是否等于 09:25 的竞价成交价。
6. **公告首次公开时间**：沿用第 1 轮核对公告数据时的数据源，写明：
   - 除入库时间 `create_tm` 外，有没有首次公开时间或发布时间字段；
   - 字段精确到日还是到分钟；
   - 取一个财报季的交易日，统计公告时间的分布，例如前一日 15:00 以后、当日 09:35 以前各有多少条。
7. 结果写进 `reviews/<执行日期>-round3-feasibility.md`，凭证写进同名 JSON。对应族的 `data` 状态按结果改为 `verified` 或 `unavailable`；查询失败或没有权限的保持 `to_check`。提交推送。

## C 部分：第一批变体

范围是审核意见第 6 节的第 1 批：
- FAM-ACTIVITY-CAPACITY-001
- FAM-ACTIVITY-ATTENTION-001
- FAM-ACTIVITY-GRAIN-001
- FAM-PREV-PATH-001（日线部分）
- FAM-PREV-LIMIT-001
- FAM-GAP-STATE-001
- FAM-MARKET-GAP-001
- FAM-VOL-STATE-001（历史部分）
- FAM-EXEC-CROSSDAY-001
- FAM-CROWD-WITHDRAWAL-001
- 审核意见第 4.2 节的三个低成本变体，分别属于 FAM-CROWD-COMMONFLOW-001、FAM-CROWD-SYNC-001、FAM-INDUSTRY-ALGOFLOW-001

步骤：

1. **只登记族文件里已经写出的变体**：主定义，加上族文件或原报告明确列出的窗口、买卖方向、分母和标准化方式，不新增。每个变体注明依据族文件或报告的哪一句。
2. **每个变体写在族文件的 `variants` 列表里**，字段：
   - `variant_id`：按 README 第 2 节的格式；
   - `family_id`；
   - `definition`：一句话写清量、窗口、买卖方向、分母，例如"T-1 换手率除以 T-21 至 T-2 的 20 日平均换手率，停牌日剔除，有效日少于 15 天时缺失"；
   - `inputs`：逐项写最晚用到的时刻；
   - `computed_form`：取 README 第 4 节的可选值；
   - `columns_sz`、`columns_sse`：深市、沪市各要用到的现有因子列，只有用到现有列的变体才写；
   - `basis`：依据的原文位置。
3. **标准化方式的处理**：
   - 模型预处理已经按日做截面标准化，`cs_rank` 不单独登记成变体；
   - `industry_relative`、`ts_zscore_own_history`、`vs_prior_window`、`change_vs_prev_day` 是预处理做不了的，族文件列了的照登。
4. **原文没给出具体数值的，不自己定**：例如"过去若干交易日""历史标准化"没写窗口长度。这类参数列进"待定参数"表，写明出处和可选值（原文给过候选的照抄），交审核。
5. **三个低成本变体用现有列**：
   - FAM-CROWD-COMMONFLOW-001：全市场 f54 买侧减卖侧的等权均值；f133 方向主动净额的等权均值；买向股票数减卖向股票数，除以有效股票数；
   - FAM-CROWD-SYNC-001：方向同号的股票占比；截面集中度。集中度的具体算法原文没给的，列为待定参数；
   - FAM-INDUSTRY-ALGOFLOW-001：剔除本股后，行业内 f54 买卖差的等权均值，减行业外的等权均值。行业用 T-1 已生效的申万一级。

   深市、沪市的列名分别写全，取自 `reviews/2026-10-30-round2-inputs/existing-factors*.md`。"方向"怎样从现有列确定，例如买侧值是否大于卖侧值，写成明确规则。
6. **变体表** `reviews/<执行日期>-round3-batch1-variants.md`：
   - 每族的变体数和合计列数，深沪分开；
   - 待定参数表；
   - 每个变体要用的数据，以及这些数据现在是否已就绪（日线、已有因子值）。
7. 校验通过，重新生成 `OVERVIEW.md`，提交推送。变体登记后交 Claude 审核；审核通过后再写预注册文件和计算 PLAN，不在本轮做。

## 整合说明

`reviews/<执行日期>-round3-integration.md`，写：
- A 部分：合并结果、改归和主定义修改的前后对照、仍缺字段的族、换月天数等待定事项；
- B、C 部分的要点和指向各自文件的链接；
- 受阻事项。

## 停止条件（按工作项）

- 合并遇到审核表没有覆盖的冲突：停在那一组，其余照常。
- 数据核对的查询失败或没有权限：该项保持 `to_check`，其余照常。
- 复用快照入口需要改研究网关：停在这一项，写明要改什么，其余照常。
- 读代码得不出结论的问题：写明哪里不确定、要怎样才能确定，不为此运行引擎。
- 原文没给的参数：列进待定参数表，不自己定。
- 需要新增 README 没有的字段或可选值：停在这一项，列进整合说明，不改 README。变体的字段按 C 部分第 2 步，不算新增 README 字段。
- 自己新写的脚本崩溃或有缺陷：修好后继续。

## 提交

按 `AGENTS.md` 的提交规则，A、B、C 三部分各自单独提交、推送。main 上有其他会话同时提交，只暂存本任务的路径，用 `git commit -- <路径>`。

## 汇报

- 各 commit 的 SHA；
- A 部分：族目录的总数，`reviewed` 的数量，仍是 `idea` 的族和原因，待定事项；
- B 部分：逐项结论，特别是第 4.1 节各族能不能写进引擎；
- C 部分：变体数、列数、待定参数；
- 受阻事项。
