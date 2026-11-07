# 因子候选表：第 18 轮（INSTABILITY 补充诊断；1b 输入投影与计算；第 4a、4c 批预注册草案）

**目标：** 两个 Codex 会话同时做，各自完成后汇报并停下。

- **会话一**（现有的「26.10.31 因子候选P1A材料准备」）：
  - A 部分：提交 PLAN 和审核意见；
  - B 部分：INSTABILITY 补充诊断，不重算、不改定义；
  - C 部分：1b 投影准备，以及在 wangly 窗口内的只读投影和传输；
  - D 部分：在 wenjie 上计算并验收 1b。
- **会话二**（现有的「26.11.03 因子候选第3批登记」）：
  - E 部分：第 4a、4c 批预注册草案，只起草，不冻结、不计算、不查 Doris。

**依据：**

- [`research/factor-candidates/README.md`](../research/factor-candidates/README.md)：已定规则，含 09:35 的信息截止和"以交易规则为基础"；
- [交易规则摘要](../docs/trading-rules.md)：涉及交易制度的内容以它为准，引用条款号；交易阶段和行情字段用规则原文的名称，规则没有命名的时段按时间写；
- [第 17 轮审核意见与用户决定](../research/factor-candidates/reviews/2026-11-05-round17-claude-review.md)：用户 2026-11-05 全部确认。下文"审核意见"指这份文件；
- 第 17 轮的[整合说明](../research/factor-candidates/reviews/2026-11-05-round17-integration.md)、[INSTABILITY 诊断](../research/factor-candidates/reviews/2026-11-05-batch3a-instability-diagnosis.md)、[1b 输入核对与停止记录](../research/factor-candidates/reviews/2026-11-05-batch1b-acceptance.md)、[剩余 13 族分批建议](../research/factor-candidates/reviews/2026-11-05-round17-remaining-families.md)及同名 JSON；
- [第 17 轮 PLAN](2026-11-05-factor-candidates-round17.md) 的 D 部分（1b 的范围、计算和验收，本轮照用）；
- 第 1 批的[预注册](factor_preregister_candidates_batch1_v1.yaml)和[计算 PLAN](2026-10-31-factor-candidates-batch1-compute.md)；第 3a 批的[预注册](factor_preregister_candidates_batch3a_v1.yaml)；
- 根目录 `AGENT.md`；[代码复用与计算效率规约](../docs/agents/compute-efficiency.md)；[服务器写入与产物生命周期准则](../docs/agents/storage-lifecycle.md)；[本地产物生命周期规约](../docs/agents/local-artifacts.md)。

**不在范围内：**

- 第 4 批的冻结和计算；第 4b、5a、5b、6 批；进模型；改正式因子引擎；
- 修改已冻结的预注册文件和已有的各 RUN_ID 输出；
- 重算 INSTABILITY、REVISION 任何一列，改它们的定义；
- 新的米筐下载；
- 模型线（B6）和其他会话正在运行的任务，包括它们在 wangly 上的 scope、检出、输出、队列和代码文件，例如 `scripts/prepare_szse344_model_inputs.py`；
- 修改 README 的规则和存储准则。

## 两个会话的分工

| | 会话一 | 会话二 |
|---|---|---|
| 部分 | A–D | E |
| 可以改的文件 | 本 PLAN 和第 17 轮审核意见（只提交，不改内容）；1b 五族（CROSSDAY、WITHDRAWAL、COMMONFLOW、SYNC、INDUSTRY-ALGOFLOW）的族文件；`OVERVIEW.md`（按下面的规则）；第 1 批计算 PLAN（只追加第 18 轮一节）；文件名带 `batch1b` 或 `batch3a` 的脚本和测试；`reviews/<执行日期>-batch3a-instability-diagnosis-r2.*`、`-batch1b-acceptance-r2.*`、`-round18-integration.*`；本机协调文件（见"wangly 窗口"） | `PLAN/factor_preregister_candidates_batch4a_draft.yaml`、`PLAN/factor_preregister_candidates_batch4c_draft.yaml`；`reviews/<执行日期>-batch4ac-preregister-draft.md`。不改族文件，不写脚本 |
| 服务器 | wenjie；wangly 只在窗口内做投影 | 不用服务器 |

- **OVERVIEW 规则：** 先 `git pull --ff-only`，再重新生成，只提交 OVERVIEW 和本会话的文件；推送冲突时重新拉取、重新生成，再提交。OVERVIEW 由族文件决定，不手工合并。本轮只有会话一改族文件。
- 会话二在 A 部分的 commit 推送以后再开始：`git log -- PLAN/2026-11-05-factor-candidates-round18.md` 能查到才开始，查不到就等。
- 两个会话都只暂存自己的路径（`git commit -- <路径>`）。跑 pytest 前确认没有别的 pytest 在跑，有就等。

## 用机规则

- 模型线占用 wangly，因子候选线的计算和 Doris 查询都在 wenjie（第 16 轮用户决定）。
- 唯一的例外是 C 部分的投影作业，只能在下面的"wangly 窗口"里做。
- 传到 wenjie 的文件放 `hdd-store/scratch/sirui/factor-candidates/round18-a/`，不放系统盘（总控 11-05 报 wenjie 系统盘只剩约 1.5 GiB）。逐个文件核对 SHA，记录来源路径、清单 SHA 和字节数。传输副本不是签收源，签收源仍是 wangly 上的原件。
- 传输合计超过 3 GiB 时先停下，报告需要的文件和大小，交审核。
- 交易日 08:50–09:35 不查询、不计算、不传输；09:35–15:00 两个账户的下载合计不超过 5 Mbit/s；收盘后和非交易日不限速。11-06（周五）是交易日。

## wangly 窗口（总控 11-05 17:10，审核意见第 3.2 节）

**B6 运行期间：**

- wangly 上不起任何 python 进程，也不用别的程序代替。B6 每 5 秒检查一次，scope 外的 python/mysql/lightgbm 进程会让它停机。
- 只能用 ssh 加 `ls`、`cat`、`stat` 查看进度和列清单。查看间隔不短于 10 分钟。

**开始前提，两条都满足才开始：**

1. 用户明确回复“wangly 可以用”。
2. 现场确认 B6/W5 的 scope、进程和定时器均已退出。控制根 `/home/wangly/.local/state/sirui/szse344-b6-stage1-20261105-01a1a9ba/` 仍须显示第一段完成（182/182 个单元或 `await_stage2_approval`）。

scope 已退出、但第一段没有完成（例如停在速度门或报错）：不开始，停在 C 部分汇报，等用户转达总控的意见。

**协调文件：** 本机 `D:/MG/_TaskRuntime/sirui/coordination/fc-round18-wangly-window.json`。总控和模型线会读这个文件。

- 开始投影前写入 `{"state": "running", "started": <北京时间>, "scope": <guard scope 名>, "account": "wangly"}`；
- 结束后确认本作业的 scope 已退出。wenjie 完整核验 C 输入后，清理本任务在 wangly 的临时目录及本机中转副本，写 `{"state": "done", "ended": <北京时间>, "reason": ...}`。中途停止或让路时保留已校验投影与本机中转副本，写 `{"state": "stopped", "ended": <北京时间>, "reason": ...}`，在 reason 记下保留位置供续传；
- 文件只写这几个字段，每次改写都原子替换。

**让路：** 模型线优先。投影期间如果 wangly 上出现第二段的 scope，或总控、用户要求让路，立即停下本作业的 guard scope，协调文件写 `stopped`，之后再续跑。作业要能续跑：每个源文件的投影单独写出并记 SHA，续跑时跳过已完成且 SHA 一致的文件。

## A 部分（会话一）：提交

1. **先提交并推送**本 PLAN 和第 17 轮审核意见，合为一个 commit。这两个文件都在工作区，未提交。

## B 部分（会话一）：INSTABILITY 补充诊断

按审核意见第 2.3 节。在 wenjie 上做，只诊断，不重算，不改定义。

1. **样本：**
   - 第 17 轮的 20 个股票日，原样沿用；
   - 另取两市各 5 个 INSTABILITY-01 **有值**的股票日作对照，从第 17 轮用过的四个诊断日里选，年份分布 2024、2025、2026 为 2/2/1，按日期、代码排序取第一个符合的。
   - 共 30 条单日、单代码的分页查询，窗口 [09:15:00,09:25:00]（含 09:25:00），复用第 17 轮的诊断入口。原始快照不落盘。
2. **逐个空档记录：** 相邻两帧间隔严格大于 15 秒的，记起止时刻、长度、是否与 [09:20,09:25) 有重叠、前后是否完全相同、不同的字段和数值。完整列表写进 JSON。"完全相同"的比较字段同第 17 轮。
3. **分网格内外统计：** 按市场，分别报告与 [09:20,09:25) 有重叠的空档、和完全在 [09:15,09:20) 的空档中，前后完全相同的比例。缺失样本和对照样本分开列。
4. **帧间隔分布：** 按市场、分 [09:15,09:20) 和 [09:20,09:25) 两段，统计全部相邻帧间隔的分布（各秒数的次数），并列出 30 个样本各自的间隔众数和最大间隔。
5. **报告**写进 `reviews/<执行日期>-batch3a-instability-diagnosis-r2.md` 和同名 JSON。只报事实，不提议改定义；改不改由下一轮审核决定。

## C 部分（会话一）：1b 输入投影

按审核意见第 3.3 节。

1. **准备（窗口开始前就做）：**
   - 写投影入口和测试，在本机用合成或已有小样本验证：逐文件完整 SHA 与签收清单比对；只取 6 列及主键；深市 `old__` 列名与原列名的映射取自签收 receipt，写进投影清单；每个源文件单独写出并记 SHA；能跳过已完成的文件续跑。
   - 在 wangly 上只用 `ls`、`stat`（以及读签收清单的 `cat`）列出投影清单：
     - 深市 683 日分片（原 601 日 old256 和新增 82 日）；
     - 1b 需要的 PIT 行业，以及有效股票集、交易日历中只在 wangly 上的部分；
     - 1b 验收要对照、只在 wangly 上的已签收批次面板（第 1a、1c、2 批、TPLUSONE、第 3a 批、第 3b 批中，wenjie 上没有 SHA 一致副本的）。
   - 估算投影后的总传输量。超过 3 GiB 就停在这里汇报。
2. **投影（窗口内）：** 满足"wangly 窗口"的开始前提后：
   - 写协调文件 `running`；
   - 在 wangly 用 `run_guarded` 起一个作业：1 核，内存上限 4 GiB，swap 0，墙钟不超过 30 分钟；用原生 S3 读取签收原件，输出写到检查过的 `/tmp/wangly-fc-round18-a-<标识>/`；
   - 对照面板和 PIT 行业不需要投影的，原样读出并核对 SHA；
   - 超过 30 分钟就停下，写协调文件 `stopped`，汇报已完成的文件数。
3. **传输：** 经本机中转到 wenjie 的 `round18-a/`，逐文件原生回读并核对 SHA。全部通过后按窗口规则清理，写协调文件 `done`。SSH 网关连续三次报错时停止并汇报，保留当前断点。
4. 记录：投影清单（源路径、源 SHA、列映射、输出 SHA、字节数）、作业的起止时间（北京时间）、guard 资源、传输耗时。

**11-06 恢复：** 先将本机已核验的 143 份文件传至 wenjie 并逐件原生回读。剩余 654 日补投影须等用户明确回复“wangly 可以用”，现场确认 B6/W5 的 scope、进程和定时器均已退出，再按原资源合同放行。同一投影入口只重建缺口，先完整校验每个签收源分片，再与 11-06 的 1b r2 JSON 中对应投影 SHA 比对。SHA 不同时按行和值核对并记录原因和可用证据。投影和传输期间继续为 W5 让路。两跳串行，交易时段合计不超过 5 Mbit/s，08:50–09:35 暂停。D 启动以前验收完整 C 清单。

补投影继续调用 `physical_inventory` 核对签收收据，`source_panel_frame` 经 `stage_verified` 校验宽表全 SHA，`project_frame` 和 `write_projected` 复用六列映射、压缩和逐值回读。缺口清单绑定已提交的 r2 JSON。上轮相同入口完成 683 日和 114 个原样文件用时 424 秒，峰值 1.71 GiB。本轮只读并重建缺失的 654 日，30 分钟硬上限照用。

wenjie `hdd-store/scratch/sirui/factor-candidates/round18-a/` 的 114 份原样文件共 1,416,171,719 字节，消费者为本轮 1b 和第 20 轮会话二的 4a、4c。第 1a 批月度输入和第 1c 批 RULESET-06 面板也在保留范围内。第 20 轮会话二的报告推送前保留这 114 份目标文件。报告推送后再核对其余消费者、运行引用和恢复义务，确认到期后按存储规约处置。

**11-07 网关恢复：** 用户授权自行修复并继续。本机中转复用 `source_pid`、`hash_file`、`Priority.pause/check` 和逐件收据，将 `source_files` 扩展为同一条 SSH 连接内逐件请求、定长接收、完整 SHA 后提交。已有 163 份先验 SHA 后跳过，634 份缺口从保留的补投影读取；不重建投影，不改签收源。源端只用同一 SSH 的 bash、stat、tail 读取已准备文件，每件开始前检查模型 scope，关闭输入后退出，不留监控或后台复制。这样将逐文件连接减少为一次，避免每件重新调用网关资产匹配；网关间歇错误的内部原因不作未验证推断。仍保留最多三次建连失败的停止门、交易窗口、串行两跳、3 GiB 总合同及模型让路。协议检查覆盖多件传输、已有文件跳过、部分文件恢复、长度和 SHA 错误及源端提前退出。wenjie 接收继续复用既有单连接 `target_files` 和原生回读入口，不新建下载或原始快照。

## D 部分（会话一）：1b 计算和验收

11-07 启动时，第 4a 批 9 列也已签收。对照复用 `Inputs.stage/frame` 的原生完整 SHA 和 `comparison_registry/correlation_inputs` 的日期广播与成对有效观测，额外绑定 4a 的冻结注册、已发布报告及原生 acceptance/COMPLETE SHA。其 683 日市场面板已在 wenjie，仅 63,683 字节，不增加 wangly 传输，不改变 C 原请求与签收源。扩展只补充对照元数据，不改 1b 定义或数值；对照身份加入 D 科学身份。验收覆盖原有批次和新增 4a，分类字符串仍不作任意数值编码。

照第 17 轮 PLAN 的 D 部分第 2–4 步执行，输入换成 C 部分传到 wenjie 的文件：

- 范围：2024-01-02 至 2026-10-30，683 日、两市，定义按第 1 批预注册，热身前的缺失记为结构性缺失；
- 先用一个季度试跑外推全期，外推不超过 6 小时就直接全期，超过就停下汇报；
- 输出到 `/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch1b/fc-batch1b-<执行日期>-r01/`；
- 验收沿用第 2 批：每列 10 个独立前缀复算；按年和市场的缺失率，结构性缺失单列；未来信息检查；1b 内及与全部已签收批次的 |r| > 0.95 的对；`market` 层每天同值。
- 验收通过的族状态改为 `computed`，按 OVERVIEW 规则重新生成。在第 1 批计算 PLAN 追加第 18 轮一节，写明输入改为投影副本。
- 计算可能跨过 11-06 08:50–09:35，guard 默认会冻结再续跑，不用另做处理。

报告写进 `reviews/<执行日期>-batch1b-acceptance-r2.md` 和同名 JSON。

## E 部分（会话二）：第 4a、4c 批预注册草案

按审核意见第 5 节。只起草，不冻结、不计算、不查 Doris、不传输、不改族文件。

1. **对象：**
   - 第 4a 批：BASIS-IM-001、BASIS-LEAD-002、MARKET-ABSORB-001；
   - 第 4c 批：GAP-REJECTION-001、VOL-LIMITROOM-001。
2. **草案内容**，格式照已冻结的预注册（例如 `factor_preregister_candidates_batch3a_v1.yaml`），文件名带 `_draft`，并在文件头写明"草案，未冻结"：
   - 每个变体分配 `variant_id`，写清计算形式、列数、分母、缺失和不适用的表达；
   - 族文件里已定的主量参数照抄，不改；
   - F 报告每族列出的"待定"项逐项给建议值，并写依据。依据只能是：交易规则条款；已签收批次的同类做法（写明是哪一批、哪个参数）；需要实测才能定的，写"待测"以及怎么测、测什么。不能不加说明地沿用 `history_z` 默认 60/40、其他批次的覆盖门等公共默认值；
   - 现有 schema 表达不了的（例如 VOL-LIMITROOM 无价格限制日的"不适用"），单独列出交审核，不新增可选值。
3. **输入核对**（只读仓库内记录和清单，不登服务器取数）：
   - 4a：wenjie 上的米筐分钟线原根和期货合约源，写出要用的清单 SHA、字段和覆盖日期；
   - 4c：竞价价、有效限制价、09:35 前最近有效报价或成交各来自哪里，在哪个账户，是否需要重新查 Doris；需要的话，按第 3a 批的实测记录估算查询规模和耗时。
4. **报告**写进 `reviews/<执行日期>-batch4ac-preregister-draft.md`：
   - 每族的建议值汇总表（参数、建议值、依据、是否待测）；
   - 需要用户决定的参数单列；
   - 输入核对结果和 4c 的取数估算。

## 运行约束

- 服务器计算和 Doris 查询只在 wenjie，wangly 只在窗口内跑 C 部分的投影，见"用机规则"和"wangly 窗口"。wenjie 不超过 16 核；开始前按账户合计核对，不碰其他任务的 scope。
- Doris 只发单日分页查询，走研究网关，用 wenjie 共享的 SQL 名额。
- 运行前按计算效率规约的正式运行前验收核对。**预检不通过就不启动。**
- 临时检出：`/tmp/wenjie-fc-round18-a-<标识>`，wangly 投影用 `/tmp/wangly-fc-round18-a-<标识>`，detached HEAD，版本为已推送的目标 SHA；本会话最后一次运行结束后按生命周期准则删除。
- 各部分验收后停下，不进模型。会话一守到本会话最后一份报告推送为止。等窗口期间按"wangly 窗口"的间隔查看；运行期间大约每分钟检查一次进程是否退出，异常立即诊断。

## 报告

- **会话一：**
  - `reviews/<执行日期>-batch3a-instability-diagnosis-r2.md` 和同名 JSON：B 部分；
  - `reviews/<执行日期>-batch1b-acceptance-r2.md` 和同名 JSON：C、D 部分；
  - `reviews/<执行日期>-round18-integration.md`：A–D 要点和链接、投影与传输清单、窗口起止、受阻事项。
- **会话二：**
  - `PLAN/factor_preregister_candidates_batch4a_draft.yaml`、`PLAN/factor_preregister_candidates_batch4c_draft.yaml`；
  - `reviews/<执行日期>-batch4ac-preregister-draft.md`。

## 停止条件（按工作项）

- B 部分需要超过 30 条查询：停在 B，报告已做的样本。
- wangly 的 B6 scope 退出、但第一段没有完成：停在 C，等用户转达。
- 投影后传输合计超过 3 GiB，或投影作业超过 30 分钟：停在 C，汇报。
- 让路：停下投影作业，写协调文件，等第二段那边结束后再续，不自行重启抢占。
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

- **会话一：** A；B 的代码；B 的报告；C 的代码；D 的验收（含 C 的记录）；整合说明。
- **会话二：** 两份草案 YAML 和草案报告，可合为一个 commit。

main 上有其他会话同时提交，只暂存本会话的路径，用 `git commit -- <路径>`。本机测试用 `scripts/run_windows_pytest.py`，每次运行前确认没有别的 pytest 在跑，检测到就等。服务器只运行已推送的 SHA。

## 汇报

**会话一：**

- 各 commit 的 SHA；
- B 部分：网格内外各自前后完全相同的比例（缺失样本和对照样本分开），两市帧间隔分布和各样本众数；
- C 部分：投影清单的文件数和字节数，窗口起止时间，作业资源，传输 SHA 核对结果，清理结果；
- D 部分：试跑外推和全期实际耗时；每列的缺失率（结构性缺失单列）、复算、未来信息检查、|r| > 0.95 的对；
- 各服务器运行的账户、起止时间（北京时间）、代码 SHA、输出路径和大小；
- 族目录各状态数量；受阻事项。

**会话二：**

- commit 的 SHA；
- 两批的变体数和列数；
- 建议值汇总表，以及需要用户决定的参数；
- 4c 的取数估算；受阻事项。
