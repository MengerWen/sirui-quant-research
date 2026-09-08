# F40 阶段内存与一次匹配续算

F40 各依赖阶段分别使用独立进程池。完成日级任务后关闭该阶段 worker，再执行跨日归约；取得参数后释放该阶段支持数组，仅将参数和 receipt 哈希传给后续阶段。正式入口支持显式设置 F40 worker 数和日并发数，数值必须为正。

本次续算采用 `--f40-workers 4 --f40-day-concurrency 1`，继续使用 100 GiB guard、heavy_task 锁、600 秒 watchdog、30 秒检查及 CPU 进度。最大可用 CPU 配额不变，降低实际 F40 并发；不改变 r07 采集实现及已采集的 200 日数据。

每只股票完成后保存 worker PID、wall time 和 Linux 进程累计 RSS 峰值。该峰值不是该股票独占内存；其他平台无法读取时为 null，不记为零。运行遥测与原有业务字段分开解释，候选、匹配哈希、支持、权重、分位数和参数依赖保持原合同。

## R15 运行证据

来源目录：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-bfc6aef-r15`。

业务 revision：`bfc6aef10368350e78471dcd7d2412e0c9a7f068`。R15 复制了 R14 的 3975 个文件，共 104729377787 字节，逐文件哈希通过，复制与核验耗时 1999.7079897066578 秒。

200 日日包全部通过正式复用验证，episode 和搜索门支持全部复用。成本尺度完成 200 日，其中 61 日沿用 R14 receipt；该阶段本轮 wall 为 2796.6796433273703 秒。一次匹配完成 65 日日级 receipt。

2026-09-09 03:53:07（北京时间）触及 100 GiB 上限，guard 以 `memory_max_guard_cleanup` 停止任务。业务状态 137，guard 返回 4，验收未执行。scope 的 max 事件增加 200，OOM 和 OOM kill 均为零，清理后 scope 为空。guard wall 为 4594.881394162774 秒，外层 wall 为 4597.695363795 秒，scope 内存峰值为 107374182400 字节。`evidence/hash_validation.txt` 的 4613 项全部通过。

这次停止发生在一次匹配阶段，不能仅凭前一轮归档缓存证据确定原因。重票同时运行、跨阶段内存保留和单票候选图规模均需结合续算资源记录判断。降低并发与阶段释放用于控制峰值，实际效果尚需业务运行验证；没有放宽 guard，也没有使用近似匹配或截断候选。

## 验证与复用

本地 F40、支持复用和 selected-date 调度共 19 项回归通过。阶段生命周期测试确认跨日归约开始前 worker 已退出，四个依赖阶段各自建立进程池；已有 receipt 再次加载得到相同定标结果。归档字节、篡改拒绝、精确匹配与成本支持差分回归通过。CLI `--help` 已确认新增资源参数。

数学合同和依赖身份未变，200 日日包、全部 episode/搜索门/成本支持以及 65 日完整匹配 receipt 可以在正式 resume 校验后复用，保留原来源。未完成匹配日重新计算，正式参数发布和最终验收仍未完成。不运行全时期完整因子计算。

## R16 执行身份

业务 revision 为 `6cbeb48adaf183658fe4a2eff564b2477f0ea83f`，部署时本地 HEAD、origin/main 和服务器 HEAD 一致。部署前 GitHub 认证通过，checkout clean，全部旧业务、guard、launcher 和准备进程均已退出；按 fetch、switch main、pull --ff-only 部署后确认精确 HEAD。

RUN_ROOT：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-6cbeb48-r16`。scratch：`/home/wenjie/hdd-store/scratch/sirui/frozen-parameters-200-6cbeb48-r16`。JIT：`/tmp/sirui-frozen-parameters-200-6cbeb48-r16/numba`。

准备 PID 为 2077003，launcher PID 为 2083634。准备阶段复制 R15 结果并逐文件回验原封存哈希；launcher 等待成功标记，核验 `passed` 后进入正式 resume。等待上限 7200 秒，准备失败不会进入业务。准备日志和进度为 `prepare.log`、`prepare_progress.json`，复制证明为 `reuse_copy_validation.json`，正式运行使用 `launcher.log`、`formal.log`、`progress.json`、`guard_manifest.json`、`result.json`。

心跳 `200` 已切换至 R16，继续每 30 分钟检查。当前正在准备结果数据，尚无 R16 正式业务验收结果；R14、R15 原始记录保留。
