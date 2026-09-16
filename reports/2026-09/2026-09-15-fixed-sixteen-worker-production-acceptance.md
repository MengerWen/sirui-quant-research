# 固定 16 路生产计算验收

当前生产状态见[2026-09-16 内存停止与恢复基线](2026-09-16-fixed16-production-memory-stop.md)：配置验收已通过，长任务在完成 489/601 日后触及内存硬上限停止，尚未完成全期生产验收。

## 计算配置

生产入口固定 CPU 配额 16 核、计算进程 16、每进程原生线程 1。每个日期的初始派发上限为 16，日终回调异步执行并与下一日计算重叠，CPU 预留为 0。计算队列深度 24、物化日期上限 2、下一日预取深度 2。提取、发布和日内审计各 8 路，均不从计算并发中扣除预留。

内存硬上限为 110,000,000,000 字节，内核按页对齐后 `memory.max=109999996928`；`memory.swap.max=0`。保留计算估算预算 80 GiB、每输入行估算 20,000 字节，以及实际内存 88/80 GiB 暂停和恢复新派发的保护。固定 16 路是派发上限和计算池配置，不覆盖内存保护，也不保证任意 I/O 或短任务阶段均占满 16 核。

冻结因子公式、R19 参数、日期范围和输出身份均未改变；未启动标签、IC、Rank IC 或模型计算。

## 自动化测试

- Windows：71 项调度、生产入口、CLI、恢复身份和保留回归通过；4 项正式面板恢复测试通过。日志为本地 `2026-09-15-fixed16-regression.log` 和 `2026-09-15-fixed16-panel-resume.log`，均使用仓库规定的隔离 Windows 入口运行。
- Linux：最终提交 `00fb79be38cd68adb6abfbae1335d045583a0653` 的相同 75 项通过。测试单独使用 1 核、4 GiB、swap 0 的 guard，不占用生产账户锁；峰值内存 574,398,464 字节，内存事件均为 0，退出码 0。
- 并发测试要求每日期的 16 个消费者全部启动后才允许任何一个完成；另一个用例要求首日日终回调保持执行，直到次日 16 个消费者全部启动。同步和异步用例均通过。
- 正式恢复测试确认已完成日期没有新的计算计划，完成面板 SHA-256 不变；中断后只计算未完成日期。

Linux guard：`/home/wenjie/.cache/sirui-f40/fixed16-validation-20260915-r02/guard-evidence/algobench/reports/guard/fixed16-linux-validation-r02_20260915T071157Z_f0ebba7e6a264f93b5cebf4af303540d.json`。

## 日期边界与复用基线

2026-09-15 15:17:11（北京时间），确认 2025-03-10 完整订单校验、正式日提交、对象发布、明细释放和完整遥测释放全部完成，`publication_pending=false`，再向旧 guard 发送 SIGTERM。该日面板实读 SHA-256 为 `a637ec773505758566233d1c306fa69a9f0381d3f6ebf1ccc3d8085135152d78`，与 retention 收据一致。

旧 controller、guard、业务和 forkserver 均已退出，旧 scope 不再活动、cgroup 无业务子进程，账户 `heavy_task` 锁已释放。旧 guard 退出码 143，原因为日期边界的有意停止，不是资源错误。所有正式结果和旧控制证据保留。

284 个完成日期逐一核对 v2 retention、完整订单验证、成功日提交、明细和遥测释放，并实读全部完成面板验证 SHA-256。最新完成日 2025-03-10，剩余 317/601 日。面板集合基线 SHA-256：`23efa12f54588519baba0b5617d761d9cef2bb3c9c6fddc6112da2c19afd4c4e`；原运行身份 SHA-256：`127594d97ba967278bf6419737eccf553237194d83a31a84e57f6006d0359915`。

基线和日期边界收据位于旧控制目录 `/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-adaptive16-r07/` 的 `fixed16-completed-date-baseline-20260915.json`、`fixed16-date-boundary-20260915.json`。

## 当前运行

- 服务器 checkout：`/home/wenjie/src/sirui-quant-research`，由干净工作树 fast-forward 到上述已验证提交。
- 正式输出根：`/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02`。
- 新控制目录：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-fixed16-r08`。
- controller PID 2470565、guard PID 2470668、业务 PID 2470676、forkserver PID 2505717。
- scope：`guard-business-rawbank-resume-production-resume-fixed16-r08-c9bda5d3.scope`。
- 实际 `cpu.max=1600000 100000`，内存硬上限及 swap 如上；启动身份确认 `compute_workers=16`、`compute_ramp_initial_workers=16`、`worker_internal_threads=1`、`overlap_day_callbacks=true`、`day_callback_cpu_tokens=0`。

## 在线首批与恢复验证

2025-03-11 首个任务于 2026-09-15 15:44:04.702759 开始，第一个任务于 15:44:17.934900 完成。在首个任务完成前已有 16 个任务开始，时间线活跃任务峰值为 16。cgroup 中有 16 个计算工作进程，逐进程确认 NUMBA、OMP、OpenBLAS、MKL、NumExpr、VECLIB、BLIS 原生线程环境变量均为 1。15 秒计算阶段的 cgroup 有效 CPU 为 15.9555 核，CPU 配额保持 16 核。

恢复后再次实读全部 284 个完成面板，面板 SHA-256、retention 收据 SHA-256 和原运行身份均与基线一致；没有向这些完成日期派发任何股票任务。首个新派发日期为 2025-03-11。controller 启动至首次派发约 1,540.56 秒，这是本次恢复启动的单次等待，不是单日计算耗时。

上述证据位于新控制目录的 `fixed16-online-first-batch-20260915.json`、`fixed16-compute-cpu-sample-20260915.json` 和 `fixed16-resume-reuse-verification-20260915.json`。

## 在线回调重叠验证

2025-03-11 的股票任务于 15:47:26.383 全部完成，日终回调于 15:52:10.973 完成完整遥测释放。在此期间，2025-03-12 于 15:47:42.663 已有 16 个计算任务同时活跃；次日第一个任务完成前同样已启动 16 个任务，工作进程沿用首日的同一组 16 个 PID。

通过对象客户端直接读取并校验首日 v2 retention、全部保留统计、面板和 L2 保护文件，确认完整订单验证、成功日提交和释放完成。首日面板 2,856 行、288 个正式因子列，面板 SHA-256 为 `11f4098d1ce9eec104af06b04eced58e35c2948ff5593f089e9c8ca2a803665b`。回调 CPU 预留为 0，异步开关为 true。证据为新控制目录的 `fixed16-online-callback-overlap-20260915.json`。

固定 16 路配置的实现、自动化回归和三项线上验收均已通过。2026-09-15 16:07 的快照确认正式完成 287/601 日，最新完整日 2025-03-13，2025-03-17 正在计算；当前内存 36,445,196,288 字节，峰值 49,483,300,864 字节，swap 0，内存事件均为 0，服务器工作树干净。

## 持久交接证据

日期边界、284 日复用基线、首批并发、恢复复用、回调重叠和 CPU 采样证据均已发布到正式输出根下的 `control-wenjie/production-resume-fixed16-r08/`，逐文件实读 SHA-256 校验通过。

当前交接文件为该目录的 `production-fixed16-handoff-20260915-r01.json`，SHA-256 为 `991f7c39c1eb18828ec3b403ca411529c7c0491dd70bff428a7bd3a71608694a`。公共入口 `control-wenjie/latest-production-resume-handoff.json` 已指向该文件，入口实读 SHA-256 为 `d80d02f999bfa5478cc43ebe8248592ae0427a11539fabd1e4095bd3652270c1`；原入口已保留。发布校验收据为新控制目录的 `fixed16-handoff-publication-20260915.json`。

监控保留在当前会话，每小时检查一次，不创建 heartbeat、cron 或定时监控任务。601 日完整生产验收以全期日回执及最终 guard 结果为准。
