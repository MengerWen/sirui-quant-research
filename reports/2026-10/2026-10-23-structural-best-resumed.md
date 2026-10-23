# 所选执行版的结构续算运行记录

2026-10-23 17:46 北京时间，wangly 正在运行结构全期续算。原正式根的 501 日日包、收据和输入收据身份与暂停快照一致；128 日已经通过本轮完整复用校验。校验进度不是重新计算进度，原 501 日结果仍保留。完成来源校验后从 2026-01-27 接续剩余 100 日，随后形成结构核心冻结包。本记录不表示 601 日或 F40 已完成。

实际执行提交为 `079b1a593d11250ea36b418ead997f2fbeccbaa8`，位于服务器规范检出的 main，工作区启动时清洁，GitHub 已包含该提交。取数、调度与数值实现采用所选 `5902a0a120c5ee12353b82163d603b0731d331b5`；339 个科学文件中，338 个保持该版本，来源校验器按显式兼容声明验证历史市场元数据，详见[历史回放来源核验](2026-10-23-historical-replay-provenance.md)。运行科学身份为 `a6384b717f72a018cc305e5bb53db1b9856def22ab35f1e47172dd3776adee8e`，绑定六核后的结构计算合同为 `0cf1e693d36bc2365efcc4b8ae4edee06fa41654514e6221facf4b272ac8d636`。

- 正式结果：`/home/wangly/hdd-store/outputs/sirui/corrected-replay-344-recalibration-20261020/structural-601-v7-r01`。
- 控制与恢复记录：`/home/wangly/.local/state/sirui/structural-best-continuation-20261023`，本次入口为 `run-origin-r02.json`，日志为 `formal-r02.log`。
- 热工作集：`/tmp/wangly-structural-best-continuation-20261023-r02`。共享 Numba 和字节码沿用原已准备目录，不清理其运行依赖。
- guard PID：`1061313`；scope：`guard-structural601-best-resume-r02-f7a44e54.scope`。
- Python：`/tmp/wangly-sirui-server-environment/ca84a8498b019bf0/venv/bin/python`。

现场确认 CPU 上限为 `1600000/100000`，即 16 核；memory.max 为 107,374,182,400 字节，swap 上限为 0。取数 4 解析线程、12 计算槽，纯计算 16 槽，分片门槛 500,000 行，日期并发 1。heavy_task、CPU 进展及交易窗口保护启用。来源校验时内存峰值约 453 MiB，内存事件均为 0；这不是新日期计算阶段的资源验收。历史所选 P75 的完整运行耗时为 62.535982 秒，含轻量采样、平均有效核约 11.11，不能作为剩余每个日期的耗时保证。

本地相关来源合同检查 8 项通过；服务器在默认环境下对下游 v7、频道闭合、范围页、分片和跨日期锁共 117 项检查通过。真实六核包的 601 日来源验证通过，六核文件 SHA 保持 `3a34afb0fc9303580e6b1a915539552093c316925e202f90b533b0ebe508dbac`。所选版已保存的 P75 支持、权重、覆盖、全部 F40 事实和两类 BBO 候选计数与完整参考一致。本轮没有重算该测速日。

结构容量沿用[本次准入](2026-10-23-structural-best-continuation-evidence/capacity-admission.json)：扫描摘要 264.64 GB，剩余结构新增包络 52.76 GB，包含扫描滞后、故障及其他控制余量后的保守峰值 429.34 GB，低于现场 500 GB 硬配额。扫描摘要不代表实时占用，未抵扣任何清理收益。

当前命令包含 `--stop-after-collection`，会完成结构核心冻结。F40 尚未启动，须在结构终态后按当前新参数核算阶段支持、episode 工作集及发布峰值，再执行阶段准入和四阶段计算。既有 `_prepared_day` 默认逐日持久保存 episode，不能直接把该默认行为当作原计划中 8 GiB 有界加工工作集已经落实；F40 放行前须按实际消费者和保留条件核对。当前任务没有创建自动监控，也没有启动因子生产、标签或模型训练。

本地提交、GitHub 推送、wangly 同步及结构业务启动均已分别确认。wenjie 只读核对为 main/`2a0dac94c750eed237207a6bc7d288a81d428130`，本任务未向该账户同步或启动业务。后续审计文档提交与运行代码提交分别记录；运行期间保持服务器检出，避免改变正在使用的版本。

原件见[启动现场](2026-10-23-structural-best-continuation-evidence/launch-confirmation-r02.json)、[执行命令和环境](2026-10-23-structural-best-continuation-evidence/run-origin-r02.json)、[真实六核准入](2026-10-23-structural-best-continuation-evidence/replay-preflight.json)和[Linux guard](2026-10-23-structural-best-continuation-evidence/replay-tests-guard.json)。
