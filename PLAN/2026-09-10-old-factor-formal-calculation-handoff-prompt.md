请接续旧因子正式计算任务，完成既定合同下的整库单日验收、必要优化、601 日正式因子计算，以及规定的收益与形状评价和最终交付。先核实当前代码与产物，再执行剩余工作。

本次授权覆盖上述完整任务：常规代码修改、相关测试、本地 commit/push、精确 revision 部署、单日验证，以及验收通过后的全期运行，无需逐轮重新询问。历史任务中“本任务不启动全时期因子计算”的限制属于当时的定标任务；本任务的范围以这份 prompt 为准。数学合同、数据范围和资源硬上限仍按引用文件执行，需要改变这些要求时提交具体证据。

一、工作位置

本地项目根目录：
D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资

实际 Git 仓库（以下文件路径均相对此目录）：
D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\sirui-quant-research

旧文件中的 D:\MG\！Internship\26 Summer\❗思瑞投资 路径属于搬迁前位置，请使用上述当前路径。先读取适用的 AGENTS.md 和 CONTEXT.md，保留现有未提交修改与其他任务文件。

SSH：sirui-server
服务器 checkout：/home/wenjie/src/sirui-quant-research
输出根目录：/home/wenjie/hdd-store/outputs/sirui
scratch 根目录：/home/wenjie/hdd-store/scratch/sirui
正式结果索引：/home/wenjie/hdd-store/outputs/sirui/formal-results
本地热文件根目录：/home/wenjie/.cache/sirui-f40

二、必须读取的文件

按下面的职责读取，已有明确要求直接执行，不再复述成一份重复规范。

1. reports/2026-08/2026-08-28-旧因子修改idea.md
   最终因子定义、保留和删除范围、派生输出及全期评价要求。
2. decisions/2026-09-08-old-factor-bank-execution-contract.md
   已决定的数学合同、单位、参数依赖、日期范围及实施口径。
3. reports/2026-09/2026-09-10-f40-scoring-continuity.md
   当前 F40 评分接入、并发、缓存、恢复与部署状态的交付记录。
4. reports/2026-09/2026-09-10-f40-continuity-evidence/verification.json
   配合同目录 linux-tests.log 核实最终源码与 Linux 回归证据。
5. PLAN/2026-09-07-old-factor-bank-implementation-and-300s-gate.md
   用作剩余实施、完整单日计时和最终验收清单。其计划接口、资源初值和未更新的任务状态不能当作当前实现；先对照代码及第 3、4 项，复用已经完成的工作。
6. PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml
   从实际注册表展开并核验完整输出清单。
7. scripts/run_open5m_raw_bank.py
   当前正式整库入口，复用其 run_formal_windows 调度链。先核对实际 CLI、配置加载、日期选择、结果和恢复合同。
8. 因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml
   结合实际 loader 核对评价窗口与标签合同；配置文件名不能代替正式日期清单。
9. reports/2026-09/2026-09-10-calibration-storage-cleanup.md
   已清理暂存的范围、审计归档位置及保留来源；历史 scratch 路径不能直接用作恢复入口。

其他依赖文件沿上述文件和源码引用继续读取。PLAN 中计划新增的脚本不能未经检查就当作现有入口；如验收或评价仍有缺口，在现有实现上补齐。

三、历史会话引用

必须通过 read_thread 读取以下两项 Codex 任务，hostId 均为 local；必要时沿 cursor 读取更早轮次。标题只是检索线索，不能代替会话内容。

- 26.9.9 polish旧因子定标
  threadId：01a0840e-a4ce-74a2-8296-2178c196fd1d
  thread://01a0840e-a4ce-74a2-8296-2178c196fd1d?hostId=local
  重点读取 200 日 R19 完成验收、旧因子全期可行性、F40 评分接入和并发控制的相关轮次，以及用户关于执行连续性和监控频率的要求。
- 26.9.8 旧因子定标
  threadId：01a0801c-79f5-7d20-8d75-86e5281c0c5f
  thread://01a0801c-79f5-7d20-8d75-86e5281c0c5f?hostId=local
  读取源码部署、资源保护、证据保存及数学兼容性复用要求；其中 R16/R17 停止状态已被后续 R19 验收更新。

历史诊断背景，遇到相关疑问时再读：
- ChatGPT「200日定标进度娱乐主管」
  conversationId：6aa0c7ed-40cc-83e9-bc7c-65b1f392bc4b
  chatgpt-conversation://6aa0c7ed-40cc-83e9-bc7c-65b1f392bc4b
  使用 read_thread(threadId=conversationId, turnLimit=10)。该会话解释早期阻塞，不能作为当前未完成状态的依据。

四、已完成的交接基线

200 日正式定标已完成。直接使用以下 R19 目录，并读取其中 runtime_parameters.json、final_acceptance.json、parameter_conformance.json、business_correctness.json、determinism_check.json 和运行身份/guard 证据：

/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19

runtime 内容哈希：
40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27

这是校验器使用的内容身份，不要未经核对就当作文件字节 SHA-256。评分只加载冻结参数；纯实现优化依据实际数学依赖判断兼容性，不因 revision 不同而整套重新定标。其他来源 bundle、200 日清单与血缘沿 runtime 和验收文件查找。

当前任务计算的是合同规定的 601 个交易日，范围为 2024-01-02 至 2026-06-30；以正式清单为准，不能用 200 日定标清单代替。交接时注册表展开为 284 个正式列、4 个诊断列，实际应重新展开检查，不能把 69 个规格或 63 个 consensus 成员当作面板列数。

F40 评分已经接入共用的流式精确匹配、共享评分工作区、大图互斥和可校验匹配缓存。最终验证源码为：
e2bad2fa824f71f89d14d0a3da17e1bcad3abd52

该源码已部署，Linux 相关回归 120 项通过、无跳过。交付文档提交为 a08b9cd47a8e6a4abcb888d83968ad3efd70ad91。以上是已验证基线；启动本任务时重新检查本地、origin/main、服务器 HEAD 和现有进程，检查后续差异，不自动回退，也不把新 HEAD 直接视为已验收版本。

R19 没有保存完整匹配边，首次评分仍需完成订单级匹配；其匹配摘要不能当作评分缓存。后续昂贵匹配缓存的引用、验证和恢复按连续性交付文件执行。

尚未完成：完整整库单日评分实测、压力日资源验收、整库 300 秒验收及 601 日正式评分。定标的约 31.196 GiB 峰值和单元测试通过，都不能替代这些实测。

五、从这里继续

先核对冻结参数、注册表、当前 CLI、全期日期、服务器可用资源、存储容量及既有结果，明确剩余工作，然后直接实施。完整单日与压力日按 PLAN 的业务范围、计时边界、正确性和最终复验要求执行；当前资源初值采用连续性交付文件中的配置，不能照搬旧 PLAN 的 16 worker 初值。

在保持合同的前提下，依据端到端证据优化至满足运行要求，并留出资源余量。300 秒是完整单日性能验收目标，不是杀进程时限；超时而业务仍正常推进时让它完成、保留证据并继续优化。不能以子集、缓存跳算或缺少必要输出通过验收。若仍有未通过项，写清具体差额和阻塞，不自行降低口径。

验收通过后，继续完成 601 日面板及 idea/PLAN 规定的收益、形状、覆盖与最终报告，无需再等待一轮启动批准。计算与评价分别记录真实耗时，使用当前已有的参数绑定、数据回放、评分、按日恢复、标签与评价代码；仅补齐真实缺口。全期输出应可追溯到日期、输入、参数、注册表、代码和来源产物，并完成相应完整性验收与正式结果索引。

保持 100 GiB guard、重任务互斥与既有 watchdog。先检查实际文件系统及余量：hdd-store 为远程挂载，/tmp 是 tmpfs；高频锁、索引和热文件使用经核实的本地磁盘目录。部署与运行约束沿历史任务执行，避免影响共享 checkout 上正在运行的其他任务。

我只要求每 20 分钟检查一次长任务进度；不要创建或启用 Codex 定时监控、heartbeat 或 automation。业务内部安全 guard 的检查周期保持其安全配置。

最终交付完整因子及评价结果的位置、日期和列覆盖、正确性/性能/资源验收、运行与来源身份、复用情况及尚存限制。按项目规范保存可追溯的报告和证据，不以“已启动”或“局部通过”作为任务完成。
