# 因子候选表：第 19 轮（第 4a、4c 批草案更新；INSTABILITY 补充预注册草案；M2、L1、V1 核对）

**目标：** 会话二（「26.11.03 因子候选第3批登记」）把第 18 轮审核的决定写进草案，起草 INSTABILITY 补充预注册，并在 wenjie 做三项有界核对。完成后汇报并停下，不冻结，不计算因子。

会话一（「26.10.31 因子候选P1A材料准备」）按 11-05 晚的提示词继续第 18 轮 C、D，不在本 PLAN 内。

**依据：**

- [第 18 轮审核意见与用户决定](../research/factor-candidates/reviews/2026-11-05-round18-claude-review.md)：用户 2026-11-05 全部确认。下文"审核意见"指这份文件；
- [第 4a、4c 批草案报告](../research/factor-candidates/reviews/2026-11-05-batch4ac-preregister-draft.md)、[4a 草案](factor_preregister_candidates_batch4a_draft.yaml)、[4c 草案](factor_preregister_candidates_batch4c_draft.yaml)；
- [INSTABILITY 补充诊断](../research/factor-candidates/reviews/2026-11-05-batch3a-instability-diagnosis-r2.md)及同名 JSON；第 3a 批的[预注册](factor_preregister_candidates_batch3a_v1.yaml)和[最终签收记录](../research/factor-candidates/reviews/2026-11-05-batch3a-acceptance-r3.md)；
- 改定义的先例：[第 2 批第 13 轮补充预注册](factor_preregister_candidates_batch2_round13_v1.yaml)；
- [`research/factor-candidates/README.md`](../research/factor-candidates/README.md)；[交易规则摘要](../docs/trading-rules.md)，引用条款号；
- 根目录 `AGENT.md`；[代码复用与计算效率规约](../docs/agents/compute-efficiency.md)；[服务器写入与产物生命周期准则](../docs/agents/storage-lifecycle.md)；[本地产物生命周期规约](../docs/agents/local-artifacts.md)。

**不在范围内：**

- 冻结任何预注册；计算任何因子列；重算 INSTABILITY；
- 第 4b、5a、5b、6 批；第二步的列（ABSORB 04；GAP 02、04、06；LEAD 05–16）的实测；
- 新的米筐下载；wangly 上的任何操作；
- 修改已冻结的预注册、族文件、OVERVIEW、README 和存储准则；
- 会话一和模型线的文件、scope、检出和输出。

## 文件分工

| | 会话二（本 PLAN） | 会话一（第 18 轮 C、D） |
|---|---|---|
| 可以改的文件 | 本 PLAN 和第 18 轮审核意见（只提交，不改内容）；两份 4a/4c `_draft` YAML；新建 `PLAN/factor_preregister_candidates_batch3a_round19_draft.yaml`；文件名带 `batch4` 的核对脚本和测试；`reviews/<执行日期>-batch4ac-preregister-draft-r2.md` 和同名 JSON | 1b 五族的族文件、OVERVIEW、`batch1b` 脚本和测试、`PLAN/factor_preregister_candidates_batch1b_round18_v1.yaml`、第 18 轮的 `-r2` 报告和整合说明 |
| 服务器 | 只用 wenjie | wangly 窗口内投影；wenjie 计算 1b |

两个会话都只暂存自己的路径（`git commit -- <路径>`）。跑 pytest 前确认没有别的 pytest 在跑，有就等。

## A 部分：提交

1. 先把本 PLAN 和第 18 轮审核意见合为一个 commit 提交并推送。两个文件都在工作区，未提交。

## B 部分：更新草案（不用服务器）

按审核意见第 3、4 节。

1. **两份 4a/4c 草案：**
   - 文件头注释写明分两步冻结，列出每一步的变体（审核意见第 4.2 节）。不新增 schema 字段；第二步的记录保留，在 `basis` 里注明"暂缓，第二步"。
   - BASIS-IM 01–03 写入 M1 口径：(F−S)/S，正值为升水；年化 ×365/剩余自然日，剩余自然日为最后交易日减 T 日的自然日数；单位 %。依据写"第 18 轮审核 4.3，用户 2026-11-05 确认"。
   - VOL-LIMITROOM 01–02：missing_rules 写明"无价格限制日记缺失，与数据不足的区分由 `VAR-REGIME-RULESET-001-06` 的限制类别给出"；来源写 09:35 标签分钟线 close 且该分钟 volume>0，并注明"以 V1 通过为前提"。
   - 草案报告里"是否待测"为"否"的建议值，按草案写成确定值，依据后注明"第 18 轮审核接受"。
   - BASIS-LEAD 01–04 的选约暂写"候选：沿用 BASIS-IM 规则，待 M2 核对后审核"，不写成已定。
2. **INSTABILITY 补充预注册草案** `PLAN/factor_preregister_candidates_batch3a_round19_draft.yaml`，按 `batch2_round13_v1` 的格式：
   - `replaces_registry` 指向 `factor_preregister_candidates_batch3a_v1.yaml` 并记 SHA；只替换 `VAR-AUCTION-INSTABILITY-001-01` 至 `-05` 五个同 ID 变体，列名不变，其余列沿用原注册表。
   - 定义改为：网格点取它之前最近一帧的参考价，去掉 15 秒鲜度门和"中间缺口 >15 秒"缺失条件；保留覆盖门和历史分母条件。依据写 r2 诊断的数字和审核意见第 3 节，标"（第 18 轮审核，用户 2026-11-05 确认）"。
   - 下列细节原文没有给出，各写一个建议和理由，单列为审核项，不自己定：
     - 09:20:00 的首个网格点能否沿用 09:20 前的帧，最早到哪一刻；
     - 改为沿用后，"覆盖 <80%"怎么计；
     - -05 尾段"有效点"的含义；
     - 是否需要长空档上限防数据中断（建议本轮不设，重算时报告网格内最长空档的分布）。
   - 文件头写"草案，未冻结；与第 4c 批一起冻结"。
3. **4c 合并取数估算：** GAP-REJECTION 和 INSTABILITY 重算合成一次快照取数。写出合并后的窗口、来源日数（含 INSTABILITY 的历史分母和标准化所需的热身日），并以第 3a 批签收取数（764 个来源日、28,901 次查询、取数墙钟 15,381 秒）为参照，重新估算查询规模和耗时。只估算，不取数。

## C 部分：M2、L1、V1 核对（wenjie）

写代码前按计算效率规约做开发前评核，形成函数级复用清单。优先复用 `SignedMinutes.frame`、`FuturesContracts.source_day`、`anchors.rqdata_futures_contracts.immutable_json`、`QueryPlan.for_research`、`snapshot.io` 网关和 `run_guarded`。脚本和测试文件名带 `batch4`。

1. **M2（四个品种的选约）：** 用 wenjie 上已签收的期货合约源和米筐联合分钟源，品种为 IH、IF、IC、IM。
   - 可知时点：逐日列出 rule=0、rank=1 的主力。对每个切换日 T，用合约源里截至 T−1 收盘的日线持仓量、成交量，判断这次切换能否在 T 日开盘前确定。复现不了的切换点逐个列出。
   - 按"距最后交易日不足 5 个交易日改下一合约"得出 683 日的选定合约。
   - 按年、按品种报告覆盖：选定合约的 09:35 标签 close、同合约 T−1 close、对应指数（000016、000300、000905、000852）的 09:35 标签 close 和 T−1 close、剩余自然日；缺失逐项写原因。
2. **L1（09:30 起点价）：** 对四个品种的选定合约和四个指数，逐日比较 09:31 标签分钟 open 与当日开盘价（取已有源里的日线 open）。按年报告相同、不同的天数，不同的列出数值。确认 09:35 标签线存在。日线 open 只在 wangly 或缺失的，报告缺口，不传输、不下载。
3. **V1（VOL 分钟来源）：** 日期用第 3a 批门控的五日：2024-08-14、2025-10-23、2025-09-01、2026-06-22、2026-10-28，两市共 10 个市场日。
   - Doris `l2.trade` 取 [09:34:00,09:35:00]（含 09:35:00，用来判断分钟线是否包含截止时刻的成交）。单日、按 code 区间分页，走研究网关，用 wenjie 共享的 SQL 名额。只用成交记录，深市撤单回报不算成交；逐笔事件时刻按已核的时钟身份处理，不套用快照偏移。原始逐笔不落盘。
   - 每个股票日分四类：分钟 volume>0 且有逐笔成交；volume>0 但无逐笔；volume=0 但有逐笔；两者都无。
   - 第一类比较分钟 close 与 [09:34:00,09:35:00) 内最后一笔成交价，并核对分钟 volume 与窗口内成交量合计是否相等；列出 09:35:00 整点成交是否计入分钟线。不一致的逐个写进 JSON，报告里按原因汇总。不设自动通过线，由审核决定。
   - 同时记录每个市场日的查询次数、扫描行数和字节、返回载荷、墙钟，供 V1 不通过时估算逐笔方案。

## 运行约束

- 只用 wenjie，不登 wangly。每个作业用 `run_guarded`，不超过 2 核、8 GiB、swap 0、墙钟 60 分钟。开始前按账户合计核对 CPU 和内存：会话一的 1b 计算可能同时在 wenjie 运行，加上本作业超过 16 核或 100 GiB 时就等，不抢占。
- V1 合计不超过 200 条查询，单条结果约一百万行以内。M2、L1 只读已签收源，不查 Doris。
- 交易日 08:50–09:35 不查询、不计算；11-06（周五）是交易日。
- 运行前按计算效率规约的正式运行前验收核对，预检不通过不启动。
- 临时检出 `/tmp/wenjie-fc-round19-<标识>`，detached HEAD，版本为已推送的目标 SHA；本会话最后一次运行结束后按生命周期准则删除。
- 输出到 `/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch4/fc-batch4-checks-<执行日期>-r01/`，只存核对结果 JSON 和运行凭证，不存原始分钟线和逐笔。

## 停止条件（按工作项）

- V1 需要超过 200 条查询：停在 V1，报告已完成的市场日。
- M2 有切换点不能用 T−1 数据复现：不另选规则，逐个列出，该品种停在 M2，其他品种继续。
- L1 的 open 与日开盘价大面积不同：不另选起点，列出差异，停在 L1。
- 需要的源只在 wangly 或不存在：报告缺口，不传输，停在该项。
- 交易规则和审核意见的某一项冲突：以交易规则为准，停在该项，列出条款，交审核。
- 审核意见没有覆盖的冲突、原文没给的参数：列进审核项，不自己定。
- 需要新增 README 没有的字段或可选值：停在该项，列进报告。
- 运行中出现非预期的缺失或报错：停在当前项，保留已有输出，写明原因，不扩大范围重试。
- 自己新写的代码崩溃或有缺陷：修好后继续。

## 提交

按 `AGENTS.md` 的提交规则，每项完整改动单独提交、推送：A；B 的三份 YAML；C 的脚本和测试；C 的报告。main 上有其他会话同时提交，只暂存本会话的路径。本机测试用 `scripts/run_windows_pytest.py`。服务器只运行已推送的 SHA。

## 报告和汇报

报告写进 `reviews/<执行日期>-batch4ac-preregister-draft-r2.md` 和同名 JSON。汇报：

- 各 commit 的 SHA；
- 两批第一步、第二步各自的变体数和列数，本轮改了哪些记录；
- INSTABILITY 补充预注册草案的审核项及各自的建议；
- 4c 合并取数的窗口、来源日数和估算；
- M2：每个品种的切换点数、能用 T−1 复现的个数，以及按年的覆盖和缺失原因；
- L1：每个序列按年相同、不同的天数；
- V1：每个市场日四类的股票日数、第一类价格相同的比例、成交量核对结果、09:35:00 整点成交的处理，以及查询资源；
- 服务器运行的账户、起止时间（北京时间）、代码 SHA、输出路径和大小；
- 受阻事项。
