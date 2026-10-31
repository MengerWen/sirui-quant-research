# 因子候选表：第 4 轮（定稿第一批变体，写预注册和计算 PLAN）

**目标：** 分三部分，完成后汇报并停下，不开始计算。
- A 部分：按第 3 轮审核意见改变体和族文件，补齐元数据，状态推进到 `reviewed`；
- B 部分：做开算前的几项小核对；
- C 部分：写第一批的预注册文件和计算 PLAN 草稿，交 Claude 审核。

**依据：**
- [`research/factor-candidates/README.md`](../research/factor-candidates/README.md)：已定规则；
- [第 3 轮审核意见与用户决定](../research/factor-candidates/reviews/2026-10-31-round3-claude-review.md)：用户 2026-10-31 全部确认；
- [第 3 轮整合说明](../research/factor-candidates/reviews/2026-10-31-round3-integration.md)、[可行性核查](../research/factor-candidates/reviews/2026-10-31-round3-feasibility.md)、[第一批变体](../research/factor-candidates/reviews/2026-10-31-round3-batch1-variants.md)；
- 根目录 `AGENT.md`：服务器、Doris 和下载规则；
- [代码复用与计算效率规约](../docs/agents/compute-efficiency.md)、[服务器写入与产物生命周期准则](../docs/agents/storage-lifecycle.md)：C 部分的计算 PLAN 按这两份写。

**不在范围内：**
- 计算因子；在服务器上运行计算；
- 修改正式因子引擎（第 4 批的引擎任务另立 PLAN）；
- 其他会话正在运行的任务（深市生产与补算、沪市定参、米筐全期取数等），包括它们的检出、输出和队列；
- 修改 README 的规则。需要时停下汇报。

## A 部分：写入第 3 轮审核决定

1. **先提交并推送**本 PLAN 和审核意见 `reviews/2026-10-31-round3-claude-review.md`，两者合为一个 commit。下文"第 3 轮审核 commit"指这个 commit 的 SHA。
2. **改变体**，按审核意见第 2 节：
   - 按第 2.2 节的表逐项写入参数；第 2.1 节的通用规则写进每个相关变体的 `definition`，不只写"见规则"。
   - 删除的变体保留在 `variants` 列表里，加 `dropped_reason`，写明对应编号和理由，例如"P19：零方向剔除后是 COMMONFLOW-03 绝对值的确定函数"。ID 不复用。预注册只收未删除的变体。
   - 合并的两组：VAR-PREV-PATH-001-06、-07 合成收盘位置一个变体，用 -06 的 ID，-07 记删除；VOL-STATE 删除 -04，只留 -05。
   - 改完后核对：每族未删除的变体数和审核意见第 2.2 节末尾的表一致，合计 50 个，其中 `market` 层 14 个。对不上的停下，列出差异。
3. **主定义调整**，按审核意见第 3 节。改动的段落末尾注明"（第 3 轮审核修改，用户 2026-10-31 确认）"，改前原文记进整合说明。
   - FAM-AUCTION-IMBALANCE-001：主量用撮合前最后一帧快照，一档为虚拟参考价和虚拟匹配量，二档为未匹配量；"最终清算时刻"的版本写成变体候选，注明等字段合同。
   - FAM-EVENT-AGE-001：按交易日计信息年龄，只有入库时间 `create_tm` 早于当天 09:35 的公告才算可用；分钟级年龄的数据项改为 `unavailable`。
   - FAM-EVENT-CONGESTION-001：可用条件同上。
   - FAM-ETF-PRESSURE-001、FAM-ETF-LEAD-001、FAM-ETF-ARB-002：权重用跟踪指数的 `index_weights`，D 在 M 月时只用 M−2 月末或更早的最新一条；ETF 到指数的映射用米筐当前映射，只用 2024 年以前上市的主要宽基和行业 ETF。"主要"的具体名单留到第 3 批计算 PLAN 再定，在族文件里注明。
   - FAM-BASIS-IM-001：写入换月规则：主力合约（`rule=0, rank=1`）距最后交易日不足 5 个交易日时，改用下一合约。
4. **MKTOPEN-REGIME**，按审核意见第 4 节第 1 条：
   - 全部并入 FAM-MARKET-GAP-001，`a_question` 取并集；
   - 报告 b 的文字按"报告b："保留；
   - 在 MARKET-GAP 里注明"开盘 5 分钟共同收益"是 FAM-MARKET-ABSORB-001 的主量，不重复计算；
   - 删除 MKTOPEN-REGIME 的文件，对照表写明去向。
5. **补齐派生数据的元数据**，按审核意见第 4 节第 2 条：
   - 已有因子值：频率为每日 09:35 截断；`history_from` 和 `coverage` 按两市因子库各自的清单或 manifest 填；`point_in_time: true`；
   - 米筐分钟线：按米筐全期取数 PLAN 的范围填，没签收的记 `to_check`；
   - 行业映射：按 10-29 周期测量里行业中性化所用的来源填。

   每项注明依据的文件。仍有缺项的，列进整合说明，该族保持 `idea`。
6. **审核记录和状态**：
   - 字段齐全的族（含原来 12 个 `idea` 族），按第 2 轮已有的 pass 记录，`status` 改为 `reviewed`。
   - FAM-BASIS-IM-001 加一条审核记录：`round: 3`、`reviewer: Claude`、`date: "2026-10-31"`、`verdict: pass`、`comments: 用户 2026-10-31 确认的三点修改和换月规则已写入`、`commit: <第 3 轮审核 commit>`，状态改为 `reviewed`。
7. **校验与提交**：校验通过，重新生成 `OVERVIEW.md`。测试按 `AGENTS.md` 用 `scripts/run_windows_pytest.py` 跑 `scripts/tests/test_factor_candidates.py`。测试里写死了族数的，改成新数字，并在 commit 里写明原因。全部通过后提交推送。

## B 部分：开算前的小核对

查询规则同第 3 轮：Doris 按 `AGENT.md` 和 `QueryPlan` 的规则执行，每条查询一个交易日；米筐只做最小调用；交易日 08:50–09:35 不发查询；不在服务器上运行计算。

1. **竞价字段的扩大样本**：每个市场 5 只股票、3 个交易日。股票覆盖主板和创业板或科创板，含一只当天涨跌停开盘的；交易日避开第 3 轮已查过的 2026-06-30。逐样本核对：
   - 撮合前各帧是否都是一档同价同量、二档只有一侧有量；
   - 末帧虚拟价是否等于 09:25 竞价成交价，以及日线开盘价。

   有不符的样本，写明情况，相关数据项保持 `to_check`。全部相符的，FAM-AUCTION-IMBALANCE-001、FAM-AUCTION-INSTABILITY-001、FAM-AUCTION-REVISION-001 的快照数据项改为 `verified`，注明只签收撮合前各帧的这一映射。
2. **公告入库延迟**：取 3 个财报季交易日，例如 4 月底、8 月底、10 月底各一天。对当天发布的公告（`info_date` 等于这一天），统计 `create_tm` 早于下一交易日 09:35 的比例，按公告类型分开，财报单列。调用量以覆盖至少 300 只股票为限，不做全历史。
3. **IOPV**：先读网关或表结构代码里 `l2.snapshot` 及历史快照表的列定义；代码里没有的，执行一次不扫数据的表结构查询。找参考净值一类的字段（IOPV、NAV、参考净值等）。找到的，按第 3 轮的路径查一只 ETF 一天 09:30–09:35 的值和更新频率；找不到的，写明查了哪些表和列，FAM-ETF-ARB-002 的 IOPV 数据项改为 `unavailable`，在汇报里提出转 `parked` 的建议，由用户决定。
4. 结果写进 `reviews/<执行日期>-round4-checks.md`，凭证写进同名 JSON，对应数据项的状态同步改好，提交推送。

## C 部分：第一批的预注册和计算 PLAN

范围是 A 部分定稿后、未删除的 50 个变体。

1. **预注册文件** `PLAN/factor_preregister_candidates_batch1_v1.yaml`：
   - 格式参照现有的 `PLAN/factor_preregister_*.yaml` 和 `因子/algobench/src/algobench/formal/preregister.py`；新格式只在现有格式装不下时增加，并写明原因；
   - 每个变体写：变体 ID、族 ID、输出列名（深沪分开）、`definition` 原文、输入数据及其版本、最晚时刻、缺失规则、`scope`；
   - 族文件的 `preregistration` 字段指向这个文件。状态不改成 `computed`。
2. **计算 PLAN 草稿** `PLAN/<执行日期>-factor-candidates-batch1-compute.md`，按代码复用与计算效率规约和服务器写入与产物生命周期准则写：
   - 函数级复用清单：日线、流通股本、涨跌停价、行业映射、已有因子值各从哪里读，现有哪些函数能直接用；
   - 计算区间：和两市因子库相同，并说明热身期。例如 ADV20 的自身历史标准化要 80 个左右交易日的前置日线；用已有因子值的变体在因子库起点之前没有数据，写明前多少天会缺失；
   - 数据缺口：哪些输入现在还没就绪；
   - 资源和存储：在哪个账户、多少核、预计耗时、输出写到哪里、多大；
   - 验收：
     - 抽样人工复算；
     - 每列缺失率；
     - 未来信息检查（T 日只读 09:35 前已形成的数据）；
     - 同族变体两两相关系数，超过 0.95 的按 README 只留一个，列出建议留哪个；
     - `market` 层列每天全市场是否同一个值。
   - 运行授权：写明这一步要用户另外授权，PLAN 本身不构成授权。
3. 提交推送。计算 PLAN 交 Claude 审核，审核和用户授权之后才运行。

## 整合说明

`reviews/<执行日期>-round4-integration.md`，写：
- A 部分：变体逐族核对表、主定义的前后对照、状态计数、仍缺字段的族；
- B、C 部分的要点和指向各自文件的链接；
- 受阻事项。

## 停止条件（按工作项）

- 变体数和审核表对不上：停在 A 第 2 步，列出差异，B 部分照常。
- 数据核对的查询失败或没有权限：该项保持 `to_check`，其余照常。
- 读表结构需要改研究网关：停在这一项，写明要改什么，其余照常。
- 预注册的现有格式装不下：写明缺什么，按最小增量补，不改现有预注册文件。
- 计算 PLAN 里有需要用户决定的事项，例如账户、是否要新取数据：列为待定，不自己定。
- 需要新增 README 没有的字段或可选值：停在这一项，列进整合说明，不改 README。`dropped_reason` 按 A 第 2 步使用，不算新增 README 字段。
- 自己新写的脚本崩溃或有缺陷：修好后继续。

## 提交

按 `AGENTS.md` 的提交规则，A、B、C 三部分各自单独提交、推送。main 上有其他会话同时提交，只暂存本任务的路径，用 `git commit -- <路径>`。

## 汇报

- 各 commit 的 SHA；
- A 部分：族目录的总数、`reviewed` 的数量、仍是 `idea` 的族和原因、变体逐族核对结果；
- B 部分：逐项结论，以及 ETF-ARB 是否建议 `parked`；
- C 部分：预注册文件和计算 PLAN 的路径，计算 PLAN 里的待定事项；
- 受阻事项。
