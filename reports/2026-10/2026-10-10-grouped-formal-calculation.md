# 深市全期结构定标与 v2 参数发布

执行账户：wangly。授权日期：2026-10-10。

## 范围与运行合同

601 日结构观测采集、F40 跨日阶段、七组结构参数重估、正式 v2 参数发布。研究者于 2026-10-11 授权对剩余 cost、精确匹配、参数合并及发布进行优化，并取消两日就绪试算；本任务止于 v2 参数发布，不包括 601 日正式因子库重算。

采集和前序 F40 阶段采用最佳实测业务来源 `702325e9a8fae6a8762ddc8ac31149324d68742f`，首次启动时采集、发布、F40 及对应测试的八个相关文件与该来源逐文件一致，业务版本为 main `3efd51f8b62ad304a797ae20cb9ce2b84251228e`。剩余阶段以优化版本 `0c468105d805a572b0667a7da16ac9831b28fe5e` 续跑。日采集使用 14 个计算进程、单日期调度、单解析线程、28 项队列；F40 使用 12 个共享进程，anchor 日期顺序，其余阶段最多两日并行。

日期范围为 2024-01-02 至 2026-06-30，共 601 个交易日；日期文件 SHA-256 为 `1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1`。股票日参数表 manifest SHA-256 为 `ee9d01e99e606e946c00f28e7bceef98a4efcee300ccfd3367310017b512d6f7`；参数包 SHA-256 为 `34a71f477c1087471dab61c972866c359a3139c138033178f32e1f75b91ffcf5`。

六组依赖核尺度的结构参数及 f85 在 601 日上重估，z12、λ_RV 沿用经哈希验证的 R19 参数。

研究者明确授权全期计算，因此不再由既有 15 小时外推关卡阻止启动。账户限制保持 16 核、100G guard、heavy_task 锁、600 秒看门狗和默认交易窗口冻结。每个日期只尝试一次，失败退出并保留证据。当前聊天持续检查热目录进度和 guard，运行时约每 30 秒读取一次，阶段变化、完成或异常时汇报；不创建定时监控、heartbeat 或 automation。

## 启动前验证

80 项 Windows 回归通过，覆盖采集、发布、恢复、F40 事实归档和支持比较。相关代码与最佳实测来源一致，Git diff 格式检查通过。原有其他任务的未提交修改保持不变。

[启动脚本](2026-10-10-grouped-formal-calculation-evidence/launcher.sh) 保存实际启动时的完整命令与阶段退出合同。其启动器已停止，两日就绪试算未执行；正式续跑使用专用结构定参入口，从已有成果完成剩余阶段。结果、运行身份、guard、launcher 和调度证据保留在服务器，原始数据不回传。

Linux 同范围的 80 项回归通过。已核对本地依赖缓存的 7,884 个带 RECORD 哈希文件、参数表 manifest，以及两个试算日的报价证据。R19 输入文件 SHA-256 为 `d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc`，内容身份为 `40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27`。

## 运行状态

2026-10-10 21:24:10（北京时间）启动。业务 revision 为 `3efd51f8b62ad304a797ae20cb9ce2b84251228e`，launcher PID 为 `2906049`。启动后已核对 guard 与业务进程存活。

- 定标结果根目录：`/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/full-601d-20261010T1330Z/calibration`。
- 启动与资源证据：上述目录的父目录，含 `launcher.sh`、`launcher.log`、`launch_identity.json`、`guard_manifest.path`、`formal.log` 和 `preflight/`。
- 热目录：`/tmp/wangly-grouped-formal-full-601d-20261010T1330Z`，进度文件为 `progress/structural.json`。
- 已取消的就绪试算路径（未执行）：`/home/wangly/hdd-store/outputs/sirui/published/old-factor-readiness-grouped-v1/full-601d-20261010T1330Z`。

本地代码已提交，GitHub main 已核验包含业务 revision，wangly 已同步且检出清洁，业务已启动。wenjie 本次只读核对为 main `3b29e0c6f6a7445ef555848344352b11b3c9b57d`；本任务使用 wangly。

2026-10-11 11:13:25（北京时间），601 日观测全部完整发布，最近完成日期为 2026-06-30。日采集从启动至累计清单完成耗时约 13 小时 49 分钟；日观测包累计 11,391,162,074 字节，此数不包含 F40 事实归档和其他运行证据。11:27 检查时已进入跨日初始化，尚未发布 F40 阶段结果。guard 峰值内存 33.98 GiB，scope 的 OOM、OOM kill、memory max 增量均为零，累计 CPU 配额节流为 17.576 毫秒。

F40 的 episode 和 anchor 阶段均已完成全部 601 日，阶段耗时分别为 775.04 秒和 14,447.03 秒。2026-10-11 15:35（北京时间）检查时，cost 已启动 44 个日期；进行中的阶段以已启动日期和股票进度记录，全部完成以阶段耗时回执确认。峰值内存仍为 33.98 GiB，没有 OOM 或内存超限。

2026-10-11 16:33:50（北京时间），计算与原启动器按剩余阶段优化任务暂停，cgroup 已核验 `frozen=1`。cost 股票进度停在 2025-03-07，输出目录已建立至 2025-03-11；这些已启动日期不等于全部完成日期。暂停记录绑定运行身份、scope、PID 和已有成果根目录，保存在服务器及本地证据目录。

16:38:47，原 guard 收到 SIGTERM 并结束，manifest 的退出码为 143、终止原因为 `guard_signal`。原 launcher 的退出码 0 不代表结构定参完成；暂停成果由后续运行按内容校验后复用。已保存[原 guard 结束证据](2026-10-10-grouped-formal-calculation-evidence/guard-manifest-stopped-20261011T083847Z.json)。

17:28:36，正式结构定参以业务 revision `0c468105d805a572b0667a7da16ac9831b28fe5e` 续跑。新旧真实样本的 cost 支持值、精确匹配身份和参数合并保持一致，验收范围与性能限制见[后续阶段优化报告](2026-10-11-f40-remaining-stage-optimization.md)。复用范围为 601 日日观测、episode、anchor 和已发布的 283 日 cost，最后已发布 cost 日期为 2025-03-07；剩余 318 日 cost、全期精确匹配、参数合并及正式 v2 发布仍需完成。两日就绪试算入口已移除。

- 续跑根目录：`/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/full-601d-remaining-20261011T0927Z`。
- 续跑热目录：`/tmp/wangly-structural-resume-full-601d-remaining-20261011T0927Z`。
- 运行身份为 `resume_identity.json`，launcher PID 为 `3002067`；运行日志为 `formal.log`。

17:39:51 的会话检查核对服务器 main 与续跑业务版本一致，launcher 存活；已完成日包验证 224/601 日，未启动新日采集。新 guard 为 `guard-structural-resume-full-601d-remaining-20261011T0927Z-9d688411.scope`，100G 内存上限、1600% CPU 配额、`frozen=0`，当时没有 OOM、内存超限或 CPU 配额节流。会话监控已切换到续跑根目录。

17:56:30，601 日观测包全部通过复用校验。18:20 检查确认 episode、anchor 各 601 日及 cost 283 日完成内容校验后复用；续跑 episode、anchor 的读取、校验及归约耗时分别为 214.88 秒和 403.07 秒，不属于重新计算前序事实。18:40 检查时 cost 已访问 450 个日期，最新股票进度为 2025-11-11、2,864/2,870 只股票。访问日期数包含已复用日期，不等于全部完成日期数。新运行峰值内存约 41.2 GiB，scope 无 OOM、内存超限或 CPU 配额节流。

19:11:55，续跑在 cost 全期精确分位数归并时退出，`result.json` 与 launcher 退出码均为 1。完整支持归并按每项 48 字节核算，触发 72 GiB 数组准入预算；guard 终止原因为 `command_nonzero_exit`，没有 OOM、内存超限、CPU 节流或看门狗触发。该运行峰值内存 45.75 GiB，guard 耗时 6,198.15 秒。失败证据为 [guard manifest](2026-10-10-grouped-formal-calculation-evidence/guard-manifest-failed-20261011T111155Z.json)、[launcher 回执](2026-10-10-grouped-formal-calculation-evidence/launcher-exit-failed-20261011T111155Z.json) 和 [定标结果](2026-10-10-grouped-formal-calculation-evidence/result-failed-20261011T111155Z.json)。

19:50 的逐日回执核对确认 cost 已完成全部 601 日：原运行 283 日、续跑新增 318 日，最后日期为 2026-06-30，共 1,714,613 个有事实的股票日、1,923,225,611 个合格 λ40 观测。此核对确认回执身份和数量，不替代续跑时支持文件、股票审计文件的实际哈希校验。详见 [601 日 cost 回执清单](2026-10-10-grouped-formal-calculation-evidence/cost-full-period-receipt-audit.json)。已有日观测、episode、anchor 和 cost 成果保留；相同版本不直接重试。剩余工作为 cost 精确归约、全期匹配、结构参数合并及正式 v2 发布。

20:09，精确归约和多来源复用修复完成验证后，以版本 `dba0d3a01b1548e81fc247c7560d3c40896a3fe3` 启动 `full-601d-exact-20261011T1209Z`，launcher PID 为 `3240091`。Linux 86 项精确归约检查、53 项复用及发布相关检查通过；三个完整真实日期支持和 601 路算法压力分区的五个分位边界与既有实现逐位一致，详见 [精确归约验收](2026-10-11-f40-exact-quantile-reduction.md)。新运行复用原日观测及两个运行的已完成 F40 成果，100G guard、1600% CPU 配额、看门狗和交易窗口保护保持生效。

20:33:10，601 日观测全部通过复用校验，原包累计 11,391,162,074 字节。20:45 检查时 episode 的 601 日支持已通过内容校验并完成归约，该阶段耗时 342.56 秒；anchor 已完成 450 日复用校验。此耗时包含读取、内容校验和归约，不是重算 episode 事实。新 guard 峰值约 4.86 GiB，未发现 OOM、内存超限或 CPU 配额节流。

20:47 检查确认 anchor 的 601 日支持全部校验复用并完成归约，阶段耗时 456.93 秒。20:55 确认两个来源的 cost 共 601 日支持全部通过身份、支持文件与股票审计文件哈希校验并复用，随后开始三遍精确归约。实际输入为 1,757,292,808 个支持值、26.19 GiB 数组，输入加临时数组的准入预算检查通过；20:59 仍在第 1 遍，CPU 持续推进，guard 峰值约 30.92 GiB，OOM、内存超限及 CPU 配额节流仍为零。cost 分位数、全期匹配、合并与发布尚未完成。

21:07 检查确认 cost 全期精确归约完成，读取、内容校验、进程池结束及归约合计 1,185.02 秒。进入匹配后大支持数组已释放，内存从约 30 GiB 回落。21:12 已发布 6/601 日完整匹配回执，正在处理 2024-01-11。匹配完成数按实际回执统计，当前股票进度不代表该日期已经完成。guard 峰值仍约 30.92 GiB，无 OOM、内存超限或 CPU 配额节流；全期匹配、参数合并及 v2 发布仍待完成。

22:02:29 检查确认精确匹配已完成 200/601 日，最近完成日期为 2024-11-01，正在处理 2024-11-05。服务器保持业务版本 `dba0d3a01b1548e81fc247c7560d3c40896a3fe3`，launcher 与 guard 存活；当前内存约 19.56 GiB，累计峰值 30.92 GiB，OOM、内存超限及 CPU 配额节流均为零。已完成数按真实完整回执统计，不按输出目录或股票进度推断；全期匹配、参数合并和 v2 发布尚未完成。

22:54:01 检查确认精确匹配已完成 300/601 日，最近完成日期为 2025-04-01，正在处理 2025-04-03。服务器仍为计算版本 `dba0d3a0`，launcher 与 guard 存活；当前内存约 18.29 GiB，峰值约 33.79 GiB，OOM、内存超限及 CPU 配额节流均为零。前序 episode、anchor、cost 的 601 日复用及精确归约均已完成；剩余匹配、参数合并及 v2 发布继续执行。

23:22:00 检查确认精确匹配已完成 400/601 日，最近完成日期为 2025-08-26，正在处理 2025-08-28。服务器保持计算版本 `dba0d3a0`，launcher 与 guard 存活；当前内存约 19.12 GiB，峰值约 33.79 GiB，OOM、内存超限及 CPU 配额节流均为零。剩余 201 日匹配、跨日匹配归约、参数合并及 v2 发布继续执行。

检查时间、日期进度和 cgroup 证据保存在本地 `monitor-*.json` 中。当前聊天持续检查正在执行的计算，阶段变化、完成或异常时汇报。

完整计算结果、耗时及峰值内存以最终验收为准。
