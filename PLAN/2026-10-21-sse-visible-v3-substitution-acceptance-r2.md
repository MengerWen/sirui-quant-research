# 沪市可见 v3 正确性验收 r2

目标：按 W1–W9 验收输入替换版，数据日 2026-06-30；仅 wenjie，显式深市 v6，冻结 R19，不设速度门，不做 IC、标签、模型、沪市生产或定参。主计算直接使用主工作目录 main，不修改 replay/ 和 event_prestate*.py。独立 DM 诊断使用 detached worktree，隔离运行中主计算的代码引用；诊断结束保存证据后清理。模型运行记录已核实为 gpt-6.1-sol / xhigh。

## 函数级复用评核

| 入口 | 契约、证据与限制 | 决定 |
| --- | --- | --- |
| run_sse_visible_v3_acceptance.prepare / server_inputs.load_raw | 认证清单与全部读取分片 SHA256；全市场三表父进程读取、fork 共享；原入口禁止 SQL | 原样复用 W1–W8；W9 独立进程使用查询网关 |
| run_sse_visible_substitution.stock_inputs | 固定 v6 ReplayPlan、频道闭合、公开事实、历史基线；302132 已知缺引用须单列 | 复用；只把明确的数据合同拒绝归为不可用，其余错误修复 |
| run_sse_visible_substitution_acceptance.native_worker / visible_worker | 完整引擎、相位、DM、订单 union 充分统计；旧入口扰动复用了 DM | 扩展现有入口，扰动后实际重新投影归约全部 20 个 DM 列 |
| depth_projection / project_depth_match_events / aggregate_depth_match | 原生和公开投影使用同一公共 DM 实现；历史四个停用 DM 参考另有签收 | 复用；五股正式 344 列包含这四列，单列核对旧签收 |
| compare_union / PairReducerSink.finish / evidence_sink | 内存内订单对齐、分支贡献、相关充分统计；不保存订单分数 | 复用并补齐排除六成员的赢家分母 |
| formal_impacts._queue_dilution_arrays / _queue_dilution | 默认全部申报量；公开选项扣除初始成交量且要求挂单；默认定义不得改 | 只在验收进程临时替换冲击函数，使用原生字段和原生价格，单独重算 W7；不改共享默认定义 |
| summarize_sse_visible_v3.column_statistics | 缺失、相对差、最大值代码、截面秩相关已有测试；旧汇总输入结构不同 | 复用统计函数，新增 r2 汇总适配，不复制统计公式 |
| encoded_response_actions / _build_response_action_table_reference | 初始成交用于主动性评分；目标报价修复要求有显示挂单，两种资格不同 | 分别保留主动性和显示资格；覆盖部分成交挂单及纯成交的两条实际动作准备路径，原生选项不变 |
| continue_sse_substitution_acceptance.canonical_identity | 持久 JSON 将序列保存为数组，运行元数据可能使用 tuple；两者不改变科学字段值或次序 | 只规范元数据表示，复用全部取数、引擎、调度、分片及验收逻辑；缓存、参数、科学源和环境身份逐项核对 |
| QueryPlan.for_research / snapshot.io | 单日、code 范围、所需列、页预算、账户锁和静默时段 | W9 最多 30 条实际 SQL（失败亦计数），只保存小型诊断汇总，不导出原始逐笔 |
| audit_sse_substitution_dm_case.audit_case / verify_sse_substitution_dm_domain | 原生 DM 包含零成交无显示订单，公开经济域剔除；000620 实测少 22 个订单，统一域后 16 列逐位相同 | 复用原投影和归约，独立重算所有订单域不同或类别不一致股票；保留原生未调整值，单列原始一致性与规格经济域一致性，不修改深市默认定义，不重复已签收的主引擎计算 |

## 执行与检查

1. 核实引用会话、操作规约、模型记录、工作区和服务器依赖；五股默认 344 列对 1bc8b4ed 的历史参考逐位核对。
2. 扩展验收入口：严格数据合同拒绝名单、时段与引用计数；实际 DM 双扰动；W7 冲击分类与原生残量对照。相关测试在 wenjie guard 内运行。
3. 先重核 300577 的 52 列，再覆盖旧 v3 28 股和 30 股类别对照。按规格归因或修正。共享代码有变化时，在最终候选重新核对五股。
4. 全市场 16 进程、重股优先：三次主引擎；px/act 各两次扰动；W7 原生只改冲击的一次敏感性重算。各阶段 CPU 与墙钟分别记录，不把附加运行计为三次主运行。
5. W9 先读认证缓存和已有 601 日签收，再做单日定向 Doris 诊断；无法定因时保留排除项及疑点，不中止其余验收。
6. 汇总全部逐列、板块/方向、分支、union、W7、耗时；更新 CSV。提交前 fetch 并快进 main，只暂存本任务文件；推送后核验 GitHub，再检查 wenjie 无运行引用后快进。

## 产物预算与生命周期

唯一运行目录：/home/wenjie/hdd-store/outputs/sirui/sse-visible-substitution-acceptance-r2-20261021。读取方为本轮汇总与验收报告；最终向量、逐股计时、异常、汇总、guard 身份和测试日志预计不超过 64 MiB，累计写入峰值上限 256 MiB。JSON 无损压缩；分批持久化，内存内保存订单、候选边和 W7 事件分类，完成股票后释放。认证原始缓存不复制、不修改。W9 诊断只保存小型汇总和 4 个缺引用事件的必要诊断字段，原始三表不导出。

启动现场：个人系统盘 quota 10,000,000 KiB，已用 6,556,660 KiB，余量约 3.28 GiB；/tmp 为 tmpfs，351 GiB 可用，仍计入 100G guard。无其他 wenjie 业务进程。S3 实时配额尚未取得，先限于本轮有界 256 MiB；不根据 df 合成容量启动长期写入。环境沿用已验收的 /tmp/wenjie-sirui-server-environment/ca84a8498b019bf0/venv。结果与证据持久回读后，重复检查点与本任务临时材料按精确路径清理；保留来源、参数、正式向量与可复核摘要，最长复查日期 2026-11-21。

停止条件仅为：五股默认不一致无法消除；需要改受保护模块；认证缓存清单或分片哈希失败。单股合同拒绝从所有分母排除；代码错误修好继续；慢和 W9 不能定因均不停止。

交付范围：2,889 股尝试、2,888 股可用；五股默认 344 与 30 股 86 逐位通过；全部源列真实双扰动通过。8 股原始 DM 差异由 16 股独立经济订单域复核归因，原始比较值保留，未改深市默认定义。W9 实际 21 条查询，不能确定上游还是入库漏记，不补造数据。规范回执及 46 分片、35 交付文件在清理后重新核对；诊断 worktree 和过期重复产物已清理，结果保留量约 61.3 MiB，详见 r2 报告与 closeout.json。
