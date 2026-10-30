# 因子候选表：第 0 轮建表与第 1 轮整合

**目标：** 按 [`research/factor-candidates/README.md`](../research/factor-candidates/README.md) 的规则把候选表搭起来（第 0 轮），再把第 1 轮外部研究（GPT 深度研究）的结果整合进表（第 1 轮）。两轮都只登记和描述，不计算因子。

**依据：** 用户 2026-10-28 至 10-30 的决定，记在 README 开头和各节；[数据清单](../research/factor-candidates/data-inventory-20261027.md)；根目录 `AGENT.md`；[代码复用与计算效率规约](../docs/agents/compute-efficiency.md)（只适用于本任务新写的校验和生成脚本）。

**不在范围内：**
- 计算任何因子、写预注册文件、训练模型；
- 服务器上的计算任务；正在运行的深市生产、深市补算、沪市定参、米筐全期取数四项任务的检出、输出和队列；
- 修改 README 里的规则。需要改时停下汇报。

## 第 0 轮：建表

1. **先提交并推送**本 PLAN、README 和数据清单，三者合为一个 commit。
2. **校验脚本** `scripts/validate_factor_candidates.py`：
   - 解析 `dimensions.yaml` 和 `families/*.yaml`，每个族文件的文件名必须等于 `family_id`；
   - 按 README 第 6 节检查各状态的必填字段，按第 3、4 节检查可选值；
   - ID 格式与唯一性；族的 `dimension_id` 必须存在；变体的族必须存在；
   - `route: A` 必须有 `a_question`，`route: B` 不能有；
   - `scope: market` 的 `computed_forms` 不能含 `cs_rank`、`industry_relative`；
   - `reviewed` 及之后的状态，最新一条 `review` 必须是 `pass`；
   - 出错时列出文件、字段和原因，返回非零退出码。
3. **总览脚本** `scripts/render_factor_candidates.py`，生成 `OVERVIEW.md`，内容：
   - 维度表：ID、名称、数据领域、涉及的问题、优先级、状态；
   - 覆盖矩阵：维度 × Q1–Q4、B，每格写族数量，空格要能一眼看出；
   - 族列表：按维度分组，列出状态、作用、作用层级、成本档；
   - 待审核清单：状态为 `specified`、还没有 `pass` 的族；
   - 出处抽查统计：`checked` 为 `yes`、`failed`、`no` 的数量。
   同一输入两次生成的结果逐字节相同。
4. **参照族**：把现有因子库导入为 `route: reference` 的族，按现有来源分组（例如旧因子库、cancel-phase、depth-match，以实际分组为准），每族写 `source_registry`、`columns`、`column_count`、`markets`。
   - 权威清单以正式计算实际使用的为准：深市为 T1/v8 冻结包（SHA-256 `5b608dd623287cce07666741b6d158230c8aa43b7323e48d77181dd6bc0c6aeb`）对应的 344 列，沪市为正式定参运行使用的 340 列配置。可参考 `因子/algobench/configs/formal_kernel_calibration_open5m_corrected_344_v1.yaml`、`formal_kernel_calibration_sse_public_340_v1.yaml` 及 `PLAN/2026-10-24-corrected344-production.md`。
   - 权威清单只在服务器上时，允许只读取列清单这类小文件，不运行计算。
   - 检查导入后的列数：深市合计 344，沪市合计 340。对不上就写明差异，不硬凑。
5. **种子条目**：把 README 第 9 节的示例写成 `families/FAM-BASIS-IM-001.yaml`，维度 `DIM-FUT-BASIS` 写进 `dimensions.yaml`，状态均为 `idea`。
6. **测试**：用合成 YAML 覆盖校验脚本的每一条规则（各有一个通过、一个不通过的例子），以及总览的确定性。本机用 `scripts/run_windows_pytest.py` 运行。
7. 在真实目录上运行校验和总览，通过后提交、推送。

**验收：** 校验在仓库目录上通过；`OVERVIEW.md` 已生成；参照族列数核对结果已写明；测试通过；commit 已推送到 GitHub main。

## 第 1 轮：整合外部研究

**输入：** 用户把 GPT 深度研究报告原文放进 `research/factor-candidates/sources/`，文件名形如 `2026-10-xx-gpt-round1.md`，原文不改。报告还没放进来时，本轮不开始。

1. **维度入表**：把报告里的每个维度写进 `dimensions.yaml`，状态为 `idea`。内容用报告原意，不自己补充判断；报告里没有的必填字段写"报告未给出"，并列进整合说明。和已有维度重复的合并，写明合并了哪些。
2. **数据核对**：每个维度的数据，先对照[数据清单](../research/factor-candidates/data-inventory-20261027.md)标 `per_inventory_1027`、`unavailable` 或 `to_check`。只对优先级为 `P0` 的维度中标 `to_check` 的数据做小查询：每项一次单日、单证券；Doris 按 `AGENT.md` 和 `QueryPlan` 规则执行，米筐只做最小调用。查完标 `verified` 或 `unavailable`，其余保持 `to_check`。
3. **出处抽查**：报告给了链接或 DOI 的，逐条检查能否访问、作者和标题是否一致，记录 `checked`。不能联网就全部记 `no`，在整合说明里写明。
4. **和现有因子的关系**：维度和现有参照族有重叠的（例如开盘 5 分钟 L2 的其他维度），在维度的 `open_questions` 里写明重叠在哪。
5. **覆盖矩阵**：生成总览，列出 Q1–Q4、B 中没有任何维度覆盖的格子。
6. **整合说明** `reviews/round1-integration.md`：新增和合并了哪些维度、哪些字段报告没给、数据核对结果、出处抽查结果、覆盖空白、需要审核的问题。
7. 校验通过后提交、推送。

**验收：** 报告中的维度全部入表或写明合并去向；校验通过；整合说明已写；commit 已推送。

### 第 1 轮补充：三份报告的合并规则（2026-10-30）

第 1 轮收到三份报告，索引见 [`sources/INDEX.md`](../research/factor-candidates/sources/INDEX.md)：`2026-10-30-round1-a.md`（70 个维度）、`2026-10-30-round1-b.docx`（35 个）、`2026-10-30-round1-c.docx`（23 个）。b、c 读同名 `.text.md` 文本副本，表格或图片有疑问时以 docx 原件为准。上面第 1 至 7 步照常执行，另按下列规则合并：

1. **先做对照表** `reviews/2026-10-30-round1-crosswalk.md`：三份报告的每个维度 ID 各占一行，写明归入哪个合并后的维度、是新建还是并入，以及理由。报告里的每个维度都必须出现在对照表里。
2. **合并的单位是信息类别**：数据来源和观测对象相同、只是机制的表述不同，合并为一个维度，各报告的机制要点都保留在 `mechanism` 里，并注明出自哪份报告；观测对象不同的分开，例如竞价价格和竞价未匹配量。拿不准的先分开，在整合说明里列为"可能可以合并"，由审核决定。
3. **ID**：沿用被采纳的报告 ID；多份报告 ID 不同时，取最能说明内容的一个，其余写进对照表。已有的 `DIM-FUT-BASIS` 保留，用户定的 `P0` 和理由不变，各报告的基差类维度并入它。
4. **报告出处**：每个维度在 `literature` 里为每份提到它的报告记一条：`{type: report, path: sources/<文件名>, section: <报告里的章节或维度 ID>, checked: "yes"}`。报告引用的文献也记入 `literature`，同一文献只记一条，按第 3 步抽查。
5. **优先级**：README 规定由用户决定，本轮先暂定。各报告的建议一致就照登；不一致时取多数，平票取较高的一档。`priority_reason` 写明"暂按报告建议（a：…，b：…，c：…），待用户确认"。用户已定的 `DIM-FUT-BASIS` 除外。
6. **涉及的问题（`routes`）**：取各报告的并集；报告之间有分歧的，在整合说明里列出。
7. **以我们的数据为准**：数据有没有，按[数据清单](../research/factor-candidates/data-inventory-20261027.md)和第 2 步的核对来判断，报告的说法只作参考；两者不一致的，在整合说明里列出。
8. **报告之间的事实分歧**：比如对交易制度、数据字段、文献结论的说法不一致，不自行裁决，两种说法都记下来，列进整合说明。各维度逻辑所依赖的 A 股制度说法（例如 09:20 后不能撤单、价格笼子、涨跌停规则），单独列一张表，注明出自哪份报告；能查到交易所官方规则的，附上链接。
9. **具体因子线索不入表**：报告里提到的具体因子或指标，本轮不建族条目，第 2 轮再用。
10. **出处抽查**数量多时，先查暂定为 P0 的维度。
11. **整合说明**除第 6 步列的内容外，还要有：各报告的维度数和合并后的维度数；需要用户决定优先级的维度表（列出三份报告各自的建议）；`routes` 分歧；事实分歧和制度说法表；可能可以合并的维度。
12. **提交范围**：`sources/` 下的全部文件（含约 4 MB 的 c 原件和 `INDEX.md`）、`dimensions.yaml`、`OVERVIEW.md`、`reviews/` 下的新文件，以及本 PLAN 的这一节。只提交这些路径。

## 停止条件（按工作项）

- 第 1 轮的报告还没放进 `sources/`：第 1 轮不开始，第 0 轮照常完成。
- 参照族的权威清单找不到或列数对不上：这一项写明情况，其余照常完成。
- 数据核对的小查询失败或没有权限：该项保持 `to_check`，不停。
- 出处抽查无法联网：全部记 `no`，不停。
- 自己新写的脚本崩溃或有缺陷：修好后继续。
- 需要修改 README 的规则：停下汇报。

## 汇报

每轮结束时回复：commit SHA、新增和修改的文件、校验和测试结果、参照族列数核对（第 0 轮）、整合说明的要点（第 1 轮）、未完成或受阻的事项。
