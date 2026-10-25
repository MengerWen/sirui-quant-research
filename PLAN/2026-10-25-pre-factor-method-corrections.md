# 因子计算前方法修正实施计划

**目标：** 在进入因子计算（含定参）之前，按[方法判定](../decisions/2026-10-25-pre-factor-method-decisions.md)完成两项代码修正，并在服务器上做有界验收：
1. 特殊/可成交通道的价格相似度改用 θ_mkt；
2. f26/f27 改为 v2。

本计划交付的是经过验收的方法和代码。

2026-10-26 执行状态：代码及新登记已提供；G3 未通过，按下文停止条件收尾，尚未全部验收。结果和未完成项见[验收报告](../reports/2026-10/2026-10-26-pre-factor-method-checks.md)。

**不在本计划范围内：** 沪市全期定参及其输入准备、深市补算、任何正式因子生产、收益/IC 评价。这些另立计划。

**执行：**
- 按 `AGENTS.md`：在本机主仓库 main 上修改；每项完整改动通过检查后立即提交、推送；核对 GitHub SHA 后同步 wenjie。
- 服务器运行只在 wenjie 进行，新增 Doris 查询为 0。
- wangly 正在运行的 corrected344 生产不同步、不中断。

开始前，先把分支 `claude/hopeful-brown-h58ro7` 上已推送的提交合入 main，保留 main 的独立提交：`50d61e1`、`fd1af40`、`0b5556d`，以及本计划和方法判定的提交。

## T1 特殊通道价格相似度（代码）

1. **向量与流式打分端**（`formal_pairing.py` 约 2279 行的价格相似度、`formal_pair_reducers.py` 约 2929 行）：特殊通道的相似度改为 `positive_exponential_decay_array(special_marketability_tick_gap, theta=θ_mkt)`，市价单和 V 单取 1。凡计算价格相似度的投影列，都加入 `special_marketability_tick_gap`。
2. **标量路径：** `formal_candidate_gates.evaluate_price_gate` 已返回 `marketability_tick_gap`；对应的标量打分同样改用 gap/θ_mkt。标量、向量、流式三条路径必须逐行一致。
3. **身份：** 价格相似度缓存键、`_score_view_signature`、`_score_view_signature_arrays`、`formal_scoring_workspace.pair_score_key` 都要纳入 θ_mkt。在运行身份中登记实现合同 `special_lane_similarity_theta_mkt_v1`，保证修正前的结果按原身份隔离。
4. **保持不变：** 门控与接受集合；`replacement_marketability` 的计算与审计字段；公式登记 ID。
5. **测试：**
   - 深市已知答案：gap=2、θ_mkt=2.8853900817779268 时 S_p=0.5；
   - 市价单、V 单 S_p=1；
   - 大 gap 下溢后仍是最小正数，门控结果不变；
   - 三条路径逐行一致；
   - 沪市公开输入用例：特殊通道正 gap 计数为 0，打分与修正前逐位一致；
   - 缓存：θ_mkt 改变后不命中旧缓存。

## T2 f26/f27 v2（代码与登记）

1. **拆分统计正文：** 把 `formal_chains._cluster_aggressive_rows` 拆成两部分：v1 的分段，以及接受"显式成员列表 + 匹配边时间质量"的公共统计正文。v1 改为调用这一正文后，现有测试与 10/25 证据必须逐位不变。
2. **实现 v2：** 按方法判定第 3 节实现分段：
   - 候选连接、边分；
   - `match_candidate_edges(mode="mutual_best")`，列映射写入代码注释和测试；
   - 路径链、固定 3.11 秒观察期限。
   新增 `AGGRESSIVE_CLUSTER_SCHEMA_VERSION` 的 v2 值，v1 只能显式选择。`formal_scoring_workspace.cluster_cache_key` 纳入簇 schema 版本，v1 与 v2 不得命中同一缓存。
3. **观察期限：** 新增一种固定期限的登记方式：期限直接取 3.11 秒，不经 θ 推导，锚点为 `cluster_end_ts`，判定复用 `factor_observability`。
4. **登记：**
   - 在两个市场的正式登记表中，把 f26/f27 的 v1 条目替换为 v2，命名按方法判定第 3 节；
   - 列名沿用各登记表已有的 score_v2 惯例（参照 f03、f30、f40 的 v2 条目），新旧列名不得相同；
   - 生成两市场新版本的正式范围文件（深市在 `open5m_corrected_344_scope_v1.json` 基础上出 v2，沪市在 public v5 范围基础上出新版本），列数不变；
   - 旧范围文件和旧登记保持原样。
5. **测试：**
   - 已知答案链；
   - mutual_best 一对一：入度、出度都不超过 1；
   - 数量门边界：`10·|Δq|==min` 接受，多 1 股拒绝；
   - Δt 边界：等于 3.11 秒接受，多 1 纳秒拒绝，Δt=0 接受；
   - q 非正时不建连接；
   - 观察边界：锚点比 09:35:00−3.11 秒早 1 纳秒时可观察，恰为等号或晚 1 纳秒时不可观察；
   - 追加或改写截止后的消息，v2 结果不变；
   - 打乱输入顺序、改变批次，结果不变；
   - v1 在现有夹具上逐位不变。

## T3 服务器有界验收（wenjie，新增 Doris 查询为 0）

**准备：**
- 同步前按 `AGENT.md` 检查检出状态和运行引用；记录本机提交、GitHub 推送、服务器同步、业务运行四项状态。
- **修正前版本：** 本节"修正前"指 T1 改动提交之前的 main 提交，精确 SHA 写入报告。
- **沪市输入：** 共享认证热页 `/tmp/wenjie-sse-calibration-60s-20261025`，时钟缓存 `/tmp/wenjie-sse-calibration-speed-profile/clocks`。若已退役，按 P75 报告记载的认证恢复入口恢复，并核对页 SHA。
- **深市输入：** `/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013/raw/XSHE` 中的 2024-07-01、2024-10-08 整市场原始页，先核对来源身份。
- **样本：** 10/25 冻结的 cohort（`cohort.json`，SHA `1f8e798bf0cbb1ed0e3274787925642ca832f5b5ade2f61615fc1ad5cd4492a5`），即沪市 3 个日期共 72 股日、深市 2 个日期共 16 股日（S、Q 两条消息轴）。
- **参数：**
  - 沪市取 `sse_marketability_f26_research_v1.json` 的 r14 工程尺度，只用于方法验收；
  - 深市取 601 日冻结六核（文件 SHA `3a34afb0fc9303580e6b1a915539552093c316925e202f90b533b0ebe508dbac`）及 corrected344 运行包（`7e086abb8abf3f33a1e97228c8cc9e6ba115e9a9c5a0de2fcfa6ab604d59dd25`）；
  - 定义常数沿用配置 SHA `b93fca07449219a7f92c252baf2e19a476b69a861ccf731673a3d145820cf25f`。
- **入口：** 复用 `scripts/research_sse_marketability_f26.py` 及其输入路径，新增 `cluster-v2` 和 `special-lane` 两个阶段，并新建配置版本 `sse_marketability_f26_research_v2.json`。来源、零查询和冻结 cohort 不变。cluster-v2 与完整 344 列评分限沪市 72 股日、深市 16 股日；T3b 的候选及匹配影响统计另限所列两个深市日期的整市场。各阶段分别测试拒绝越出自身范围。

### T3a 沪市回归（T1）

- 在 72 股日上运行候选生成：特殊通道正 gap 计数必须为 0；
- 在 tiny 五股（600000、600584、600667、688615、688981，2026-06-30）上，修正后与 `tiny-r01` 的全部支持身份一致。
- 若计数不为 0：如实记录涉及的边；支持只允许在这些边上有差异，其余必须逐位一致。

### T3b 深市影响记录（T1）

- 两个日期的整市场：修正前后分别统计特殊通道正 gap 边数，边分改变的边数，以及 local-best、mutual_best、global1to1 赢家改变的股票数和边数。
- 16 股日上用 corrected344 的评分入口，修正前后各算 344 列，输出发生变化的列清单，每列给出最大绝对差和受影响股票日数。
- 这份清单是后续深市补算计划的输入，本计划不据此安排补算。

### T3c f26/f27 v2（T2），在 cohort 上分别计算 v1 和 v2

**验收门（全部必须通过）：**

| 门 | 要求 | 不通过时 |
|---|---|---|
| G1 v1 复现 | 节点数、簇数、原资格、扩展资格，以及 f26/f27 原资格聚合值，与 10/25 `closeout.json` 完全一致：沪市 238,235 / 421 / 523,787 / 536,478；深市 Q 47,712 / 149 / 127,584 / 129,535 | 属实现错误，修复后重跑 |
| G2 v2 不变量 | 入度、出度都不超过 1；链是按 `aggressive_first_seq` 排序的路径；股票顺序反转、1 个与 16 个 worker 三种情况结果逐位一致（cohort 已含最重股） | 属实现错误，修复后重跑 |
| G3 局部性 | 沪市 Q、深市 Q、深市 S 各自满足：右删失主动节点占比不超过 10%，且右删失的正 f26 计数分子占比不超过 10%（v1 分别为 96.9% 和 93.5% 的节点占比） | 停止并报告，不得调整定义或阈值；由用户修订方法判定 |

10% 的依据：在 300 秒窗口里，均匀到达时末尾 3.11 秒约占 1%；留 10 倍余量给延伸到尾部的真实切片链。超过这个比例，说明链仍在跨窗连通。

**必须报告、不作为门的诊断：**
- 按板块和市场给出链长、跨度分布，链内 std(log q)；
- 数量置换空模型：每个股票日 × 方向做 20 次，种子取 `sha256(f"{date}|{code}|{side}|{k}")` 前 8 字节；比较真实数据与空模型均值在两方面的差异：处在长度≥2 的链中的节点占比、正 f26 计数分子；
- θ_wall、θ_events、θ_qty 各 ±5% 扰动下匹配边的变化和秩相关；
- v1 与 v2 股票日因子值的秩相关。

**资源与存储：**
- guard 设为 16 核、100G、swap 0，开启交易时段冻结（交易日 08:50–09:35），使用 `heavy_task` 锁。
- 结果根目录为 `/home/wenjie/hdd-store/outputs/sirui/pre-factor-method-checks-<YYYYMMDD>/`，上限：持久 1 GiB、诊断 128 MiB、热暂存 4 GiB（计入 scope 内存）、系统盘控制记录 32 MiB。
- 启动前读取 `quota -w`：低于 2 GiB 时停止，并先处理占用来源。
- 启动前核对 wenjie 的 S3 当前占用和配额、其他活动任务待写量、系统盘余量，以及热暂存文件系统。预算包含新旧结果共存、待验收分片、发布回读和失败恢复峰值；实际读数与准入结论记入实施记录。
- 自有热暂存在完整回读后按 `docs/agents/storage-lifecycle.md` 清理；保留材料的最迟复查日为交付后 14 天。

## T4 交付

1. 报告 `reports/2026-10/<日期>-pre-factor-method-checks.md`，附机器证据目录，内容包括：
   - T3a、T3b、T3c 的全部结果；
   - G1–G3 的判定；
   - 修正前后两个代码的精确 SHA；
   - 逐阶段的墙钟、CPU 秒、有效核数、峰值内存，以及存储实际占用与清理记录。
2. G1–G3 全部通过后，在方法判定文件末尾追加"已实施"状态：写明实现提交和验收报告链接。
3. 分别报告本机提交、GitHub 推送、wenjie 同步、业务运行四项状态；wangly 的检出版本照实记录。
