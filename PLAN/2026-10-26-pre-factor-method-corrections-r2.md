# 因子计算前方法修正实施计划（r2）

**目标：** 完成[原计划](2026-10-25-pre-factor-method-corrections.md)尚未完成的验收，并按 [f26/f27 相邻 v2 决定](../decisions/2026-10-26-f26-f27-adjacent-v2.md)替换已否决的 mutual_best 版本。交付经过验收的方法和代码。

**不在本计划范围内：** 沪市全期定参及其输入准备、深市补算、任何正式因子生产、收益/IC 评价。

**起点：** main `324e653d166fec2500814b4581ef0ea7e66e57a7`。先合入本计划与新决定的提交。

**实施状态：R1–R4 已完成。** G1、G2、G3 全部通过，采用固定 3.11 秒、严格右边界的右删失观察。221 项服务器回归通过；特殊通道两日整市场、16 股日 344 列、tiny 五股支持及存储收尾均已验收。结果、版本和凭证见 [r2 验收报告](../reports/2026-10/2026-10-26-pre-factor-method-checks-r2.md)。

**执行：**
- 按 `AGENTS.md`：在本机主仓库 main 上修改；每项完整改动通过检查后立即提交、推送；核对 GitHub SHA 后同步 wenjie。
- 服务器运行只在 wenjie 进行，新增 Doris 查询为 0。
- wangly 正在运行的 corrected344 生产不同步、不中断。

## 已有结果（沿用，不重做）

- T1 特殊通道相似度已实现：`ff4add54`、`f2af82a8`；wenjie 测试 213 项通过。
- `cluster-v2` 入口、冻结 v2 配置（SHA `c84f22e2777007440e560da8b32787af2aef880b767c1f256430ffceff147b46`）和 G1 结果见 [10/26 报告](../reports/2026-10/2026-10-26-pre-factor-method-checks.md)。
- mutual_best 版本已否决，不再运行；10/26 的数据作为对照写入本次报告即可。

## R1 第六核参数必须显式传入（代码）

现有 `score_candidate_components`、`iter_scored_pair_frames` 的参数，以及 `PairScoreSignature.from_parameters`、`pair_score_key` 中的 `getattr`，都给 `theta_marketability_ticks` 默认 1.0。上游 `ScoreParameters` 也默认 1.0，`ScoreParameters.from_mapping` 缺字段时回退到 θ_price 或 1.0。漏传时仍可生成带新合同身份的分数；仅改下游接口不足以识别这一情况。

1. 消除隐式 `1.0` 回退；用 `None` 等明确的未提供标记区分漏传与显式的合法值 1.0。签名和缓存键保持同一缺值语义，不在不消费价格的路径提前强制转换缺值。
   覆盖 `ScoreParameters` 的直接构造与 `from_mapping`：缺字段不能提前转换为看似显式的尺度；适用的价格消费入口应能识别缺值。不消费第六核的因子仍可使用相应参数对象。
2. 当 `include_price=True` 且批次含特殊通道边时，未显式提供有限正值的 θ_mkt 直接报错。`include_price=False` 时不要求。
3. 测试：未传 θ_mkt 且有特殊通道边时报错，覆盖直接调用、`ScoreParameters` 构造和 `from_mapping` 三条来源；显式传入 1.0 是合法输入；`include_price=False` 时不报错；现有消费调用点全部显式传入，原有回归不变。

## R2 f26/f27 相邻 v2（代码与登记）

1. **实现分段：** 在 `formal_chains.py` 新增 `_adjacent_sized_aggressive_groups`，按决定第 2 节实现排序、连接条件、链和时间质量，复用 `_aggressive_cluster_statistics`。保留 `_adjacent_aggressive_groups`（v1）和 `_mutual_aggressive_groups`（已否决，仅供复现），二者行为不变。
2. **版本选择：**
   - 用显式映射表 `AGGRESSIVE_CLUSTER_SCHEMA_BY_SPECIFICATION` 替换 `aggressive_cluster_schema(params)` 的 matching 推断，按决定第 2 节第 8 条映射，未知 ID 报错；
   - 把 `specification_id` 从登记规格传到 `_aggressive_cluster_artifact` 和 `aggressive_observation_spec`；
   - 新增 schema 常量 `aggressive_cluster_v2_adjacent`；
   - `formal_scoring_workspace.cluster_cache_key` 纳入 schema，三个版本不得命中同一缓存。
3. **观察：** `aggressive_observation_spec` 对 `aggressive_cluster_v2_adjacent` 使用固定 3.11 秒、严格边界，与现有 v2 实现相同。
4. **登记与范围：**
   - 由 `scripts/build_pre_factor_method_registrations.py` 生成 `PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml`：以 v5 的 f26/f27 v1 条目为模板，按决定第 2 节第 7 条改写 `record_id`、`specification_id`、`formal_column`、`params_set_id`、`matching`、`score_version`，短别名不变；
   - 生成 `open5m_corrected_344_scope_v3.json`（344 列）和 `sse_public_340_scope_v3.json`（340 列）；
   - `formal_corrected344_manifest.CURRENT_METHOD_SCOPE`、`CURRENT_METHOD_REGISTRY`，以及 `formal_sse_calibration.py` 第 45 行附近写死的 `sse_public_340_scope_v2.json` 路径，改指 v3/v7；
   - v6 登记和两份 v2 范围保留，供复现时显式加载；
   - 在 `formal_corrected344_manifest`、`formal_feature_scope` 和沪市范围加载处，对 v6 登记与 v2 范围的正式用途报错，报错信息写明"已否决：2026-10-26 G3"。
5. **测试：**
   - 跳过禁止：i、k 同尺寸，中间夹一个不同尺寸的同侧节点 j 时，i→k 不连接；
   - Δt 边界：等于 3.11 秒连接，多 1 纳秒断开；Δt=0 连接，Δt<0 断开；
   - 数量门：`10·|Δq|==min` 连接，多 1 股断开；q 非正时断开；
   - 另一侧的节点不打断本侧的相邻关系；
   - 链是极大连续段，每个节点至多一条入边、一条出边；
   - 观察：锚点比 09:35:00−3.11 秒早 1 纳秒时可观察，等于或更晚时不可观察；
   - 追加或改写截止后的消息，结果不变；打乱输入顺序、改变批次，结果不变；
   - v1 与 mutual_best 版本在现有夹具和 10/26 证据上逐位不变；
   - 映射表：未知 `specification_id` 报错；
   - v6/v2 范围用于正式用途时报错。

## R3 服务器有界验收（wenjie，新增 Doris 查询为 0）

**准备：**
- 沿用原计划 T3 的输入、样本和参数：
  - 冻结 cohort SHA `1f8e798bf0cbb1ed0e3274787925642ca832f5b5ade2f61615fc1ad5cd4492a5`；
  - 沪市 r14 工程尺度；深市 601 日冻结六核（文件 SHA `3a34afb0fc9303580e6b1a915539552093c316925e202f90b533b0ebe508dbac`）和运行包（`7e086abb8abf3f33a1e97228c8cc9e6ba115e9a9c5a0de2fcfa6ab604d59dd25`）；
  - 定义常数配置 SHA `b93fca07449219a7f92c252baf2e19a476b69a861ccf731673a3d145820cf25f`。
- 新建配置 `sse_marketability_f26_research_v3.json`：在 v2 配置基础上增加 `cluster-adjacent` 和 `special-lane` 两个阶段。各阶段的范围上限沿用原计划 T3：cluster 与 344 列评分限沪市 72 股日、深市 16 股日；T3b 的候选与匹配统计另限两个深市日期的整市场。超出范围时测试报错。
- **输入：**
  - 沪市：共享认证热页 `/tmp/wenjie-sse-calibration-60s-20261025`，时钟缓存 `/tmp/wenjie-sse-calibration-speed-profile/clocks`；
  - 深市：`/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013/raw/XSHE` 的 2024-07-01、2024-10-08；
  - 启动前核对页 SHA 与来源身份。已退役的热页按 10/26 报告记录的恢复清单恢复，并核对 SHA。
- **"修正前/修正后"：** T1 的"修正前"为 `68d8b8febbba91c28d66c9aff2ca68ddb7bba8ed`；"修正后"为本计划 R1、R2 完成后的 main 提交，精确 SHA 写入报告。R3a/R3b 两侧显式使用相同的历史 v5 登记、深市 `open5m_corrected_344_scope_v1.json` 及对应沪市历史公开范围；f26/f27 均选 v1，其他定义、候选、参数、输入和聚合保持一致，仅特殊通道价格相似度按 T1 改变。R2 的相邻簇影响在 R3c 单独比较，不混入 T1 的 344 列影响清单。

### R3a 沪市特殊通道回归（T1）

- 72 股日候选生成中，特殊通道正 gap 边数必须为 0。
- tiny 五股（600000、600584、600667、688615、688981，2026-06-30）：修正后与 `tiny-r01` 的全部支持身份一致。
- 若正 gap 边数不为 0：如实列出这些边；支持只允许在这些边上有差异，其余必须逐位一致。

### R3b 深市特殊通道影响记录（T1）

- 两个日期的整市场，分别统计修正前后：
  - 特殊通道正 gap 边数；
  - 边分改变的边数；
  - local-best、mutual_best、global1to1 三种匹配下赢家改变的股票数和边数。
- 16 股日：用 corrected344 的评分入口，修正前后各算 344 列，列出发生变化的列，每列给出最大绝对差和受影响股票日数。
- 这份清单供后续深市补算计划使用，本计划不据此安排补算。

### R3c f26/f27 相邻 v2

在 cohort 上计算 v1 和相邻 v2。验收门：

| 门 | 要求 |
|---|---|
| G1 v1 复现 | 与 10/25 `closeout.json` 和 10/26 G1 完全一致：沪市 238,235 / 421 / 523,787 / 536,478；深市 Q、S 均为 47,712 / 149 / 127,584 / 129,535 |
| G2 不变量 | 每条连接都在同侧紧邻的两个节点之间；每个节点至多一条入边、一条出边；股票顺序反转、1 个与 16 个 worker 三种情况结果逐位一致（cohort 已含最重股） |
| G3 局部性 | 沪市 Q、深市 Q、深市 S 各自满足：右删失主动节点占比不超过 10%，且右删失的正 f26 计数分子占比不超过 10% |

**处置：** 严格按[决定](../decisions/2026-10-26-f26-f27-adjacent-v2.md)第 3 节执行。
- G1 或 G2 不通过：修复后重跑。
- G3 不通过：改为窗口截断观察。在 `aggressive_observation_spec` 中，对相邻 v2 返回"窗口内全部可观察"；在 `params_set26c/27c` 与 v3 范围中登记 `observation=window_truncated_0935`；补充对应测试；重跑 G1、G2；报告中同时列出 G3 原值。之后不再修改连接规则或阈值。

**必须报告、不作为门的诊断：**
- 按市场和板块：链长和链跨度（秒）的分布，给出 P50/P90/P99/最大值；链内 std(log q)；
- 按股票日节点数四分位：长度≥2 的链中节点占比；实际连接率与"独立尺寸"期望连接率。对每个通过时间门的相邻同侧位置 i→j，在同股票日同侧除 i 以外的节点中，计算满足正整数条件及 `10·|q−q_i|≤min(q_i,q)` 的比例 p_i；复用正式整数门，不用不等价的 `q_i ±10%`。q_i 无效时 p_i=0，同侧不足两个节点时不形成候选。期望边数为这些 p_i 的和；期望连接率和实际连接率分别用期望边数、实际连接数除以通过时间门的相邻位置数，分母为 0 时报告缺失。分位组按上述边数和位置数合并归约。此基准只检验固定数量总体下的独立尺寸假设，不做随机置换，不进入因子；
- 相邻 v2、v1、已否决的 mutual_best 版本（取 10/26 数据）三者的正 f26 计数分子合计，以及股票日因子值之间的秩相关。

**资源与存储：**
- guard 设为 16 核、100G、swap 0，开启交易时段冻结（交易日 08:50–09:35），使用 `heavy_task` 锁。
- 结果根目录为 `/home/wenjie/hdd-store/outputs/sirui/pre-factor-method-checks-<YYYYMMDD>/`，上限：持久 1 GiB、诊断 128 MiB、热暂存 4 GiB（计入 scope 内存）、系统盘控制记录 32 MiB。
- 按阶段和尝试使用独立子目录，不覆盖 10/26 证据。保留材料供 R4 复核及后续深市补算计划读取，原始输入继续引用认证来源；诊断 128 MiB 包含在持久 1 GiB 内，发布回读临时双份另计峰值。
- 启动前读取 `quota -w`，低于 2 GiB 时停止并核实占用来源；按生命周期准则核对日常 3 GiB 余量及新增峰值。若只有 2–3 GiB，记录缺口，仅做预算内有界核验，不据此启动长期写入。分别记录系统盘、S3 和热暂存的当前占用、配额、同账户其他活动任务待写量，以及本轮新旧结果共存、失败恢复、待验收分片和发布双份峰值；S3 采用有时间与范围的账户摘要，不用合成 `df`。核对 tmpfs 及共享热页与本轮暂存的合计内存。
- 编码前在既有函数级复用评核表中补齐相邻分段、schema 映射、正式用途禁用和验收入口的决定，引用已有性能与边界证据；未覆盖的差异用最小等价检查验证。
- 自有热暂存在完整回读后按 `docs/agents/storage-lifecycle.md` 清理；保留材料的最迟复查日为交付后 14 天。

## R4 交付

1. 报告 `reports/2026-10/<日期>-pre-factor-method-checks-r2.md`，附机器证据目录，内容包括：
   - R1–R3 全部结果，G1–G3 的判定与处置；
   - 修正前后的精确 SHA；
   - 逐阶段的墙钟、CPU 秒、有效核数、吞吐、scope 峰值内存、读写及等待；包含输入、计算、持久发布、完整回读和收尾的端到端耗时；存储与清理记录。
2. 全部门通过（或按 G3 处置完成）后，在 [2026-10-26 决定](../decisions/2026-10-26-f26-f27-adjacent-v2.md)末尾追加"已实施"：写明实现提交、所用观察口径和报告链接。在 [2026-10-25 判定](../decisions/2026-10-25-pre-factor-method-decisions.md)第 6 节更新 T1 的实施状态。
3. 分别报告本机提交、GitHub 推送、wenjie 同步、业务运行四项状态；wangly 的检出版本照实记录。
