# 固定 16 路生产运行内存停止与恢复基线

## 当前状态

北京时间 2026-09-16 07:37:30，生产任务 `production-resume-fixed16-r08` 触及 110 GB 内存硬上限，guard 以 `memory_max_guard_cleanup` 停止业务并清理 scope。guard 命令返回码为 4，内部业务退出码为 137。该运行未完成全期 601 日生产验收。

业务版本为 `00fb79be38cd68adb6abfbae1335d045583a0653`，服务器工作树干净。CPU 配额保持 16 核，计算池 16 进程、每进程原生线程 1；日初允许 16 路，异步回调预留 0，110 GB 硬上限与 swap 0 均未修改。固定配置的三项线上并发和恢复验收、Windows 与 Linux 各 75 项测试结果见[配置验收记录](2026-09-15-fixed-sixteen-worker-production-acceptance.md)。配置验收不等于长期全期运行已经通过。

## 停止证据

- scope 内存峰值 `109999996928` 字节，为 110,000,000,000 字节按内核页面对齐后的上限。
- scope 内存事件增量：`max=195`、`oom=0`、`oom_kill=0`、`high=0`；swap 峰值 0。`high=0` 是 cgroup 事件，不证明软件派发保护从未暂停过计算。
- guard 记录 `killed_by_guard=true`、`scope_cleanup_by_guard=true`、`scope_empty_after_cleanup=true`；看门狗未触发超时。
- 现场复核 scope 已不活动，controller、guard、业务、forkserver 和原 16 个计算进程均不存在。`heavy_task.lock` 文件仍保留，非阻塞锁测试确认当前无持有者。

已确认的是内存硬上限事件导致 guard 停止。现有证据没有区分工作进程常驻对象、原生分配器保留内存、回调与日期输入重叠，或其他分配来源；不将其中任何一种直接写成已证实原因。本轮只核对持久证据，不人为复现 110 GB 越界，不修改源代码或启动新的计算。

guard 文件位于新控制目录的 `guard-evidence/algobench/reports/guard/business-rawbank-resume-production-resume-fixed16-r08_20260915T071824Z_5064c16585a94b0a8dbabaf51f766a41.json`，SHA-256 为 `2c3303e94e835b5cff0c475553d8f6069d5e379ecf8d48ec1f856b933d30a517`。

## 完成日期与恢复边界

北京时间 09:10，使用现有对象客户端逐日实读 489 个完成日期的 retention、明细释放和完整遥测释放收据，确认 v2 retention、完整订单验证、成功日提交及收据哈希绑定；再次实读全部 489 个正式面板并核对 SHA-256。完成数 489/601，最新完整日 2026-01-08，剩余 112 日。

其中 284 日为接续前的基线，面板和 retention 哈希全部未变；当前运行新增完成 205 日。原运行身份 SHA-256 仍为 `127594d97ba967278bf6419737eccf553237194d83a31a84e57f6006d0359915`。

2026-01-09 与 2026-01-12 均无 retention、明细释放、完整遥测释放收据及正式面板，不能因股票日志出现 `complete` 就计入完整日期。恢复应从未完成日期及有效检查点处理，全部 489 个正式完成日期复用，不重算。本轮未重启，未删除正式输出、日志、检查点或暂存证据。

恢复基线：`fixed16-memory-stop-verification-20260916.json`，SHA-256 为 `9c169fb428fdba464aa07d8ea9d4df0c55cfd0542487c4a9e814e526eeb37e20`。

## 证据位置与交接入口

正式输出根：`/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02`。

新控制目录：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-fixed16-r08`。

停止验证与 guard 清单均发布到正式输出根下的 `control-wenjie/production-resume-fixed16-r08/` 并实读校验。当前交接文件为该目录的 `production-fixed16-handoff-20260916-r01.json`，SHA-256 为 `7f67f8c24592a6e9ba509c623d8c4d49f4bd110c3baa6487823c01986972a8f6`，明确标记业务已停止、进程不活动、489 日完成及未重启。

公共入口 `control-wenjie/latest-production-resume-handoff.json` 已指向当前交接文件，实读 SHA-256 为 `668ffb9f10530cb46520b3d481f9ae415a4915d96e3b2651c6cba38de6ee5221`；原入口与历史交接文件保留。发布收据为新控制目录的 `fixed16-memory-stop-handoff-publication-20260916.json`。

## 会话监控覆盖

最近一条连续会话小时检查为 2026-09-15 21:30，确认当时完成 360 日。此后至 2026-09-16 09:06 本次现场核查之间没有新的会话小时检查记录，不能宣称这段时间已按小时监控；期间业务仍自行运行，最终由 guard 停止。未创建 heartbeat、cron 或定时监控任务。

恢复决策需要区分两件事：在原配置下重新启动断点计算，以及进一步排查并修复长期内存增长。后者尚未实现或验证；两者均不得降低计算并发、提高内存硬上限、启用 swap、修改冻结因子公式或重新定标。
