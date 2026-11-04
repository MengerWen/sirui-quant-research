# 因子候选表：第 14 轮（TPLUSONE 补算；第 3a 批修钟图、提速与计算；第 3b 批和公告两族）

**目标：** 两个 Codex 会话同时做，各自完成后汇报并停下。

- **会话一**（现有的「26.10.31 因子候选P1A材料准备」）：
  - A 部分：提交 PLAN 和审核意见；
  - B 部分：TPLUSONE 按前收盘价调整价格，补算 5 列；
  - C 部分：第 3a 批重测 10 个偏移日期市场的钟图；
  - D 部分：第 3a 批提速、等价回归、新的 5 日速度门，外推不超过 12 小时就直接全期计算，验收后停下。
- **会话二**（现有的「26.11.03 因子候选第3批登记」）：F 部分，第 3b 批（ETF 两族）和公告两族：核对、米筐下载、登记、预注册，外推不超过 6 小时就直接计算，验收后停下。

**依据：**

- [`research/factor-candidates/README.md`](../research/factor-candidates/README.md)：已定规则，含 09:35 的信息截止和"以交易规则为基础"；
- [交易规则摘要](../docs/trading-rules.md)：涉及交易制度的内容以它为准，引用条款号；交易阶段和行情字段用规则原文的名称，规则没有命名的时段按时间写；ETF 规则见第 12 节；
- [第 13 轮审核意见与用户决定](../research/factor-candidates/reviews/2026-11-04-round13-claude-review.md)：用户 2026-11-04 全部确认。下文"审核意见"指这份文件；
- 第 13 轮的[整合说明](../research/factor-candidates/reviews/2026-11-04-round13-integration.md)、[TPLUSONE 核对](../research/factor-candidates/reviews/2026-11-04-batch2-tplusone-acceptance.md)、[第 3a 批验收](../research/factor-candidates/reviews/2026-11-04-batch3a-acceptance.md)、[第 3b 批 ETF 核对](../research/factor-candidates/reviews/2026-11-04-round13-batch3b-etf.md)及同名 JSON；
- 第 3a 批的[预注册](factor_preregister_candidates_batch3a_v1.yaml)和[计算 PLAN](2026-11-04-factor-candidates-batch3a-compute.md)；TPLUSONE 的[补充预注册](factor_preregister_candidates_batch2_round13_v1.yaml)；
- 第 12 轮 C 部分的分钟线前缀检验：[`2026-11-03-round12-checks.md`](../research/factor-candidates/reviews/2026-11-03-round12-checks.md)和 `scripts/check_factor_candidates_round12.py`；
- 米筐下载与跨账户导入的已有做法：[`2026-10-30-rqdata-minute-full-history.md`](2026-10-30-rqdata-minute-full-history.md)、`scripts/run_rqdata_minute_full_history.py`、`scripts/run_wenjie_with_rqdata.py`、`scripts/result_transfer_contract.py`；
- 根目录 `AGENT.md`；[代码复用与计算效率规约](../docs/agents/compute-efficiency.md)，特别是"正式运行前验收"和"速度门：全期墙钟"两节；[服务器写入与产物生命周期准则](../docs/agents/storage-lifecycle.md)；[本地产物生命周期规约](../docs/agents/local-artifacts.md)。

**不在范围内：**

- 1b（等沪市因子库 683 日）；第 4 批（含 ETF-PRESSURE-04/05/06）；进模型；改正式因子引擎；
- 修改已冻结的预注册文件和已有的各 RUN_ID 输出；
- 股票分钟线的新下载；
- 其他会话正在运行的任务（沪市续算、模型测速等），包括它们的检出、输出和队列；沪市续算的失败状态归沪市线处理，本轮不碰；
- 修改 README 的规则和存储准则；
- 在 wenjie 计算或查询 Doris。

## 两个会话的分工

| | 会话一 | 会话二 |
|---|---|---|
| 部分 | A–D | F |
| 可以改的文件 | 本 PLAN 和第 13 轮审核意见（只提交，不改内容）；`FAM-TPLUSONE-GAINMASS-001` 和第 3a 批 7 族的族文件；`OVERVIEW.md`（按下面的规则）；TPLUSONE 新的补充预注册；第 3a 批计算 PLAN（只追加第 14 轮一节）；本会话的脚本和测试；`reviews/<执行日期>-batch2-tplusone-acceptance-r2.*`、`-batch3a-acceptance-r2.*`、`-round14-integration.*` | `FAM-ETF-PRESSURE-001`、`FAM-ETF-LEAD-001`、`FAM-EVENT-AGE-001`、`FAM-EVENT-CONGESTION-001` 的族文件；`OVERVIEW.md`（按下面的规则）；`docs/trading-rules.md`；第 3b 批预注册和计算 PLAN；本会话的脚本和测试（文件名带 `batch3b`）；`reviews/<执行日期>-batch3b-acceptance.*`、`-round14-batch3b-*` |
| 服务器 | wangly | wangly；wenjie 只做米筐调用，见 F 部分第 2 步 |

- **OVERVIEW 规则：** 两个会话都会改族文件，都可以重新生成 `OVERVIEW.md`。先 `git pull --ff-only`，再重新生成，只提交 OVERVIEW 和本会话的文件；推送冲突时重新拉取、重新生成，再提交。OVERVIEW 由族文件决定，不手工合并。
- 会话二在 A 部分的 commit 推送以后再开始：`git log -- PLAN/2026-11-04-factor-candidates-round14.md` 能查到才开始，查不到就等。
- 两个会话都只暂存自己的路径（`git commit -- <路径>`）。跑 pytest 前确认没有别的 pytest 在跑，有就等。
- 服务器资源按账户合计核对：两个会话和其他任务加起来，一个账户不超过 16 核；Doris 用账户共享的 SQL 名额。

## A 部分（会话一）：提交

1. **先提交并推送**本 PLAN 和第 13 轮审核意见，合为一个 commit。这两个文件都在工作区，未提交。

## B 部分（会话一）：TPLUSONE 补算

按审核意见第 2 节。

1. **族文件。** `FAM-TPLUSONE-GAINMASS-001.yaml` 的 `logic.observation` 和 5 个变体的 `definition` 中写公司行动的地方，改成下面的原文：

   > 公司行动只调整价格：T−1各分钟成本价乘以k＝T日有效前收盘价÷T−1收盘价。除权除息日即时行情显示的前收盘价为除权（息）参考价（沪4.3.2，深4.4.2、5.2.3），非除权除息日k＝1。参考价公式中现金红利是减项，对不等于收盘价的成本价乘k是近似。股数不调整：-01、-04的分子分母都是T−1的股数。（第13轮审核，用户2026-11-04确认）

   -05 的分母另改为：

   > 分母为T−1的流通股本（1a/1c签收的circulation_a截至T−1的值），与T−1成交股数同一单位。（第13轮审核，用户2026-11-04确认）

   加一条 `round: 13`、`verdict: pass` 的 `review` 记录。
2. **补充预注册** `PLAN/factor_preregister_candidates_batch2_round14_v1.yaml`：
   - 写法照 `factor_preregister_candidates_batch2_round13_v1.yaml`；
   - `replaces_registry` 指向 round13_v1 并记它的 SHA-256；
   - `replacement_policy` 写明只替换 TPLUSONE 的 5 个变体 ID，第 2 批其余 25 列照 v1 不变；
   - `definition` 和族文件逐字相同，用公共 `load_preregister_document` 回读。
3. **输入：** 用 1a 签收的当日有效 `prev_close`、`close`、`ex_cum_factor` 和 1a/1c 签收的 `circulation_a`，绑定 SHA。
4. **核对**，先于计算：
   - 非除权除息日 T 日 `prev_close` 等于 T−1 `close` 的股票日比例；
   - 除权除息日 k 与 `ex_cum_factor` 相邻比值是否一致，到 0.01 元取整误差为止。

   不一致的逐例列出，不设容差。不一致超过除权除息日的 1% 就停在 TPLUSONE，交审核。
5. **计算和验收**按第 13 轮 PLAN B 部分第 4、5 步：
   - 输出到新的 `fc-batch2-tplusone-<执行日期>-r01/`，若第 13 轮已用掉这个名字，改用 `-r02`；
   - 另报 09:35 线成交量为 0 的占比，以及 k ≠ 1 的股票日数。

   验收通过后族状态改为 `computed`。

## C 部分（会话一）：第 3a 批钟图

按审核意见第 3.1 节。

1. **重测钟图。** 两市各 5 个日期（2026-10-22、10-23、10-28、10-29、10-30），共 10 个日期市场。每个日期市场、每个入库身份发一条不带时间条件的单日、单代码 LIMIT 小查询，复用 `run_factor_candidates_gap.verify_page_clocks` 的取样和 `audit_factor_candidates_gap_coverage.clock_offset`，**合计不超过 20 条**。
2. **新版钟图。** 偏移变了的，写一版新的钟图，按日期、`source_time_basis`、`run_id` 记当前偏移和取样证据，放在第 3a 批输出根下，记 SHA。旧钟图保留不改。
   - 同一身份在同一天出现两种偏移、偏移不是 0 或 8 小时，或取样为空：停在这个日期市场，交审核。
3. **取数时的保护。** 某个日期市场里，已知身份的整窗为空，而当天股票池不为空的，先对这个日期市场重测一次钟图，不直接当作空页。重测和原钟图一致仍为空的，停下汇报。这一条写进第 3a 批计算 PLAN 的第 14 轮一节。
4. 1a 在这些日期的已签收结果不受影响，不重算。

## D 部分（会话一）：第 3a 批提速与计算

**用户授权（2026-11-04）：** 第 13 轮审核意见第 6 节第 3 项和第 8 项，第 3a 批三项候选优化逐项实测，4 个旧日期逐位一致后做新的 5 日速度门，外推不超过 12 小时就直接全期计算。范围只是 `factor_preregister_candidates_batch3a_v1.yaml` 的 39 列，定义不变。

1. **三项候选优化**，审核意见第 3.2 节，逐项实测，留下有效的：
   - 页面归约移出取数进程，放进有界进程池；SQL 仍用账户共享的 2 个名额，进程数按内存准入定；
   - 归约改成批量 NumPy 运算；
   - 日量写入和回读按批提交。

   每项写明改动前后的有效核、每日墙钟和 CPU 秒。
2. **等价回归：** 第 13 轮完成的 4 天（2024-08-13、2025-03-18、2025-08-26、2026-01-14），新代码的日度中间量必须与已签收的逐位一致，不一致的不进入后续步骤。
3. **新的 5 日速度门**，按计算效率规约"速度门：全期墙钟"一节：
   - 另选 5 个没取过这些时窗的交易日，按已签收日线成交额分层，含 1 个偏移日期（10-22、10-28、10-29、10-30 之一）；
   - 这次包括 T−1 收盘后 [15:00,15:05) 时窗，并跑完列计算；
   - 外推端到端全期墙钟，包括取数、归约、列计算、验收、发布和收尾，分别写出取数、计算下限、串行开销和长尾。
   - **不超过 12 小时：** 直接全期计算。**超过：** 停下，写明卡在哪一项，不开始全期。
4. **全期计算和验收：** 输出根、阶段和验收项目按第 13 轮 PLAN E 部分第 3–5 步。速度门和回归日期的已签收结果，代码和配置不变的直接复用。CLOSEAUC 在 2023 年热身日和 2024-01-02 缺失，是定义决定的（审核意见第 3.3 节），验收报告写明，不当作异常。
5. 验收通过的族状态改为 `computed`，填 `measured_max_abs_corr`，按 OVERVIEW 规则重新生成。

## F 部分（会话二）：第 3b 批和公告两族

**用户授权（2026-11-04）：** 第 13 轮审核意见第 6 节第 4–8 项。范围是 ETF-PRESSURE-01–03、ETF-LEAD-01–03、EVENT-AGE-01、EVENT-CONGESTION-01/02，共 9 列。

1. **深市 ETF**（审核意见第 4.1 节），在 wangly 发单日 Doris 查询，**不超过 4 条**：159915 和 159919 各在 L2 委托表和逐笔成交表查 1 天（2026-07-03）。
   - 找到：ETF-PRESSURE 用 10 只；
   - 找不到：ETF-PRESSURE 去掉 159915，用 9 只沪市 ETF，报告写明创业板的覆盖缺口。

   ETF-LEAD 用米筐分钟线，不受这一步影响，仍用 10 只。
2. **米筐**，在 wenjie。
   - **前提：** 开始前要有总控确认 wenjie 可用。确认由用户在本会话里转告；没有收到确认的，不调用米筐，先做不依赖米筐的步骤，并在报告里写明。
   - **调用内容**，都按 `AGENT.md` 的下载时段和限速执行：
     1. ETF 到指数的当前映射和 10 个跟踪指数 2023-06-30 的 `index_weights`，11 次；
     2. 公告字段核对，5 次，每次 1 天、几只股票，核对新版全部返回字段和事件身份；
     3. 10 个跟踪指数从 2023-06 到 2026-08 的逐月末 `index_weights`，约 390 次；
     4. 10 只 ETF 的 1 分钟线，2023-12-01 至 2026-10-30。股票分钟线从 2024-01-02 起才有，这一段起点足够算 ETF 选择需要的前 20 日；
     5. 公告全期数据：先用 1 个月估算行数和字节数。外推全期不超过 2 GiB 才下载，超过就停下汇报。回看起点在计算 PLAN 里定，至少覆盖 2023-08-31 前最近一次定期报告。
   - **导入：** 结果经本机中转到 wangly，复用已有的签收导入做法，核对 SHA 后才使用。wenjie 上不计算，也不查 Doris。
3. **ETF 分钟线切分核对**（审核意见第 4.2 节）：用 510300 在 2026-07-03 的全天逐笔成交，在 wangly 发 1 条 Doris 查询，按第 12 轮 C 部分的前缀检验方法，核 09:31–09:35 和 14:5x 边界。不通过就停在 ETF-LEAD，其余照常。
4. **登记**，写进 4 个族文件，各加 `round: 13`、`verdict: pass` 的 `review` 记录：
   - **ETF-PRESSURE-01–03：** 照第 13 轮报告 JSON 的草稿，P07 已写入，ETF 名单按第 1 步。
   - **ETF-LEAD-01–03：** 按审核意见第 4.2 节改写：
     - ETF 和成分股都用米筐 1 分钟线；
     - 收益为 09:31 线 close 到 09:35 线 close；
     - 两根端点线都要有成交；成分股端点线没有成交的，从覆盖权重里去掉，95% 权重覆盖不变；
     - ETF 选择用前 20 日 09:31–09:35 五根线的成交额。

     标"（第 13 轮审核，用户 2026-11-04 确认）"。
   - **EVENT-AGE-01、EVENT-CONGESTION-01/02：** 照第 13 轮报告 JSON 的日期精度草稿。已知限制写进 `data` 的 `note`："米筐接口没有 as-of 版本，同一公告的历史记录可能被改写；只用 create_tm 早于 T 日 09:35 的记录（第 13 轮审核，用户 2026-11-04 确认）"。清理 `computed_forms_note` 里残留的分钟首发和前日 15:00 文字。

   用 `scripts/validate_factor_candidates.py` 校验，按 OVERVIEW 规则重新生成，提交推送。
5. **预注册和计算 PLAN：**
   - **预注册** `PLAN/factor_preregister_candidates_batch3b_v1.yaml`：格式沿用第 3a 批，收录第 4 步登记的列，`definition` 和族文件逐字相同，去重合同按草稿写入。
   - **计算 PLAN** `PLAN/<执行日期>-factor-candidates-batch3b-compute.md`：
     - 函数级复用清单；
     - 日期：764 个，含 81 个热身日；
     - 输入及 SHA：Doris ETF 逐笔成交 [09:30,09:35)、米筐 ETF 和股票分钟线、逐月 `index_weights`、公告、1a/1c 签收的股票池、ADV 和行业；
     - 持久保存的中间量、容量和清理时点；
     - 速度外推。
6. **计算：** 外推端到端不超过 6 小时，就在 wangly 直接计算；超过就停下汇报。输出到 `/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch3b/fc-batch3b-<执行日期>-r01/`。
   - **验收**沿用第 2 批：
     - 每列 10 个独立前缀复算；
     - 逐列缺失率，按年和市场；
     - 未来信息检查：改动 09:35:00 及以后的成交、09:36 及以后的分钟线、create_tm 不早于 T 日 09:35 的公告、T 日之后的全部数据，所有列不变；
     - 第 3b 批内及与第 2 批、第 3a 批已签收列的 |r| > 0.95 的对；
     - `market` 层每天同值。
   - 验收通过的族状态改为 `computed`，按 OVERVIEW 规则重新生成。

## 运行约束

- 会话一的服务器运行只在 wangly。会话二在 wangly 发 F 部分的 Doris 查询和计算；在 wenjie 只做第 2 步的米筐调用。
- 资源按账户合计，一个账户不超过 16 核；交易日 08:50–09:35 不查询、不计算、不下载；09:35–15:00 两个账户的下载合计不超过 5 Mbit/s。
- Doris 只发单日分页查询，走研究网关，用账户共享的 SQL 名额。
- 运行前按计算效率规约的正式运行前验收核对。**预检不通过就不启动。** 开始前核对 wangly 上正在运行的任务，模型线的独占测量正在进行的，等它结束。
- 每个会话各用一份临时检出：`/tmp/wangly-fc-round14-<a 或 f>-<标识>`，detached HEAD，版本为已推送的目标 SHA；本会话最后一次运行结束后按生命周期准则删除，不同时留两份。
- 各部分验收后停下，不进模型。会话守到本会话最后一份报告推送为止；运行期间大约每分钟检查一次进程是否退出，异常立即诊断。

## 报告

- **会话一：**
  - `reviews/<执行日期>-batch2-tplusone-acceptance-r2.md` 和同名 JSON：B 部分；
  - `reviews/<执行日期>-batch3a-acceptance-r2.md` 和同名 JSON：C、D 部分，含钟图重测、优化实测、回归、速度门和全期验收；
  - `reviews/<执行日期>-round14-integration.md`：A–D 要点和链接、各批状态、受阻事项。
- **会话二：**
  - `reviews/<执行日期>-round14-batch3b-checks.md` 和同名 JSON：第 1–3 步的核对和米筐下载；
  - `reviews/<执行日期>-batch3b-acceptance.md` 和同名 JSON：第 6 步。

## 停止条件（按工作项）

- B 部分第 4 步不一致超过除权除息日的 1%：停在 TPLUSONE，交审核。
- C 部分偏移不唯一、不是 0 或 8 小时，或取样为空：停在该日期市场，交审核。
- D 部分新代码在 4 个旧日期上不逐位一致：不进入速度门，交审核。
- D 部分速度门外推超过 12 小时：停在速度门之后，不开始全期。
- F 部分没有收到总控确认：不调用米筐，其余照常，写明未做的部分。
- F 部分 ETF 分钟线切分核对不通过：停在 ETF-LEAD，其余照常。
- F 部分公告全期外推超过 2 GiB：不下载，停在公告两族，其余照常。
- F 部分计算外推超过 6 小时：停在计算之前。
- 验收某一列不通过：该列不签收，族状态保持 `reviewed`，其余列照常。
- 交易规则和审核意见的某一项冲突：以交易规则为准，停在该项，列出条款，交审核。
- 审核意见没有覆盖的冲突、原文没给的参数：停在那一族或列进待定参数表，不自己定。
- 运行前验收或容量准入不通过：不运行，写明原因。
- 运行中出现非预期的缺失或报错：停在当前阶段，保留已有输出，写明原因；不扩大范围重试。
- 需要新增 README 没有的字段或可选值：停在这一项，列进报告，不改 README。
- 自己新写的代码崩溃或有缺陷：修好后继续。

## 提交

按 `AGENTS.md` 的提交规则，每项完整改动单独提交、推送。

- **会话一：** A；B 的族文件和补充预注册；B 的代码；B 的验收；C；D 的代码；D 的验收；整合说明。
- **会话二：** F 的核对代码；F 的核对报告；F 的族文件；F 的预注册和计算 PLAN；F 的计算代码；F 的验收。

main 上有其他会话同时提交，只暂存本会话的路径，用 `git commit -- <路径>`。本机测试用 `scripts/run_windows_pytest.py`，每次运行前确认没有别的 pytest 在跑，检测到就等。服务器只运行已推送的 SHA。

## 汇报

**会话一：**

- 各 commit 的 SHA；
- B 部分：
  - 第 4 步的两项核对结果；
  - 每列的缺失率、复算和未来信息检查结果；
  - 09:35 线成交量为 0 的占比，k ≠ 1 的股票日数；
  - |r| > 0.95 的对；
- C 部分：10 个日期市场的当前偏移，新版钟图的 SHA；
- D 部分：
  - 三项优化各自的实测；
  - 4 天回归结果；
  - 速度门的 5 个日期、各项实测和全期外推，是否进入全期，全期实际耗时；
  - 每列的缺失率、复算、未来信息检查、开盘价核对、CLOSEAUC 合格末帧通过率、|r| > 0.95 的对；
- 各服务器运行的账户、起止时间（北京时间）、代码 SHA、输出路径和大小；
- 族目录各状态数量；受阻事项。

**会话二：**

- 各 commit 的 SHA；
- 深市 ETF 的查询结果，ETF-PRESSURE 用了几只；
- 总控确认的时间；米筐各项调用的次数、时间、下载量，导入 wangly 的 SHA；
- ETF 分钟线切分核对结果；
- 登记的 9 列，预注册和计算 PLAN 的要点，速度外推；
- 是否计算；每列的缺失率、复算、未来信息检查、|r| > 0.95 的对；
- 各服务器运行的账户、起止时间（北京时间）、代码 SHA、输出路径和大小；
- 族目录各状态数量；受阻事项。
