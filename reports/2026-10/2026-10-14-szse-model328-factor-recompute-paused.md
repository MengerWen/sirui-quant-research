# 2026-10-14 深市 328 列因子计算暂停记录

北京时间 2026-10-14 09:41:39，已按用户要求停止 `full-601d-20261012T1420Z` 的计算 scope。09:44:48 复查确认业务进程、guard、续跑入口及对应交易窗口定时器均已退出。任务状态为 **paused**，保留 **271/601 个已验收交易日**，其余 330 日待完成。

## 暂停断点

| 项目 | 核验结果 |
| --- | --- |
| 运行账户 | wangly，UID 1007 |
| 业务 main 版本 | `023b2bb288030c18ffa63586d3e14539e5a927f7`；暂停后工作区清洁 |
| 续跑入口版本 | `aaaa00d404d1151948186f17f47031a502fc50e7` |
| 运行身份 SHA-256 | `8175a4c6a964a93744c0437c5052ecc158dd2975d6e2d210b878e0f8238ea023` |
| 已有尝试 | production-r01、production-r02；没有启动 production-r03 |
| 最近完成日期 | 2025-02-14，完整业务耗时 392.85701952409 秒 |
| 当前未完成日期 | 2025-02-17；old 来源留下 computed 状态和热 COMMIT，对象 COMMIT 未成功回读，其他三个来源及整日合并均无热 COMMIT |
| 已知局部缺口 | 2024-04-02 old 来源的对象暂存回读失败；保留为待处理项 |
| 全期验收 | 未执行完成，无 `_SUCCESS`，未封存或切换正式入口 |

271 日来自控制器已验收日及完整计时记录。本次另外从对象存储独立读回了 2025-02-14 的 old、cancel_buy、cancel_sell、depth 和 model328 五份回执、五个 COMMIT 及完整计时，核对运行身份、列数、来源绑定和回执哈希。没有在暂停检查中重新读取全部 271 日面板。

2025-02-17 的热状态不能作为来源可复用的充分证据。后续需重新验证持久 COMMIT、回执和制品，再决定复用或补算；该日未计入 271 日。

## 停止核验

停止操作只针对 `guard-model328-production-a93fa425.scope`：先通过其 `cgroup.kill` 终止计算负载，再停用对应 freeze/thaw 两个 timer 和两个 helper service。09:41:39 scope 已消失，四个 timer/service 的 ActiveState 均为 inactive。停止命令的 systemctl 返回 5；最终状态以上述逐项核验为准。

09:44:48 再次检查：主进程 3325047、sentinel 3325041、续跑入口 3324998 及记录中的 helper/worker PID 均不存在；当前账户中没有匹配本次运行的进程，model328 scope/timer 列表为空。续跑入口退出文件保存 production 阶段 exit_code 1。此次退出由用户要求暂停触发，不认定为科学计算错误。

guard 于 09:41:43 保存最终 manifest，退出码 4，原始原因是 `systemd-run exited before sentinel recorded the command status`，分类为 `guard_infrastructure_error`。这是计算 scope 被外部停止后的实际记录。原 manifest 保持原样；其中结束资源值为 unavailable，不能解释为零或全尝试资源验收通过。被中断的 production-r02 没有完成 `result.json` 和 `resource_history.json`。

停止前最近一份 live snapshot 与 2025-02-14 回执记录 scope 峰值 92,392,148,992 字节，约 86.05 GiB；memory.max 为 100 GiB，CPU 配额 16 核，swap 为零，high/max/oom/oom_kill 均为零，sock_throttled 为 760。这些是已有观测，不能替代缺失的尝试结束资源记录。

## 已保存的性能依据

最近三个完成日期 2025-02-12、02-13、02-14 分别耗时 395.1261、403.1607、392.8570 秒，仍按 `record_only` 如实保存超过 300 秒的结果。

既有阶段观测保存在因子库的 `runtime-phase-observations-20261013T214154.json`，本次重新核对对象字节数 22,944、SHA-256 `4a8e8d77546da14812f29b9f2202c7393e6ad2dd1069d9ca309bea34595f7684`。其中：

- 2024-10-10 整日耗时 1963.3009 秒。股票 300059 耗时 1563.726 秒，其中共享准备 1357.669 秒、scorer 169.526 秒、聚合 28.193 秒；当时短时 CPU 观测显示单个 worker 持续计算，其余 worker 已空闲。
- 另一次发布观测中，控制器等待 `mc pipe` 上传来源 manifest，2.001 秒内 scope 仅增加 0.032301 CPU 秒。

共享准备同时包含 F40 与 BBO，现有证据尚未细分两者耗时；上传等待也只证明该观测时段的状态。下一步优化应细分这些阶段、对重股票做精确对照，再验证完整 328 列、NaN 位置及必要科学审计等价。当前没有实施新的计算优化或重新启动生产。

## 当日交易窗口

helper 记录 08:50:00.767294 冻结、09:35:00.752190 解冻，间隔约 2699.985 秒。两次相隔 104.44 秒的冻结观测 CPU 计数相同；09:37:58 scope 已为 frozen 0，CPU 计数继续增长。该例行窗口已经正常结束，随后执行的是本次用户要求的暂停。

[冻结 CPU 观测](2026-10-14-szse-model328-trading-window-evidence/frozen-cpu-observation.json) 与 [暂停证据](2026-10-14-szse-model328-factor-recompute-pause-evidence/pause.json) 一并保存。不能将 104.44 秒采样扩写为对完整 45 分钟持续采样。

## 保存位置与恢复条件

持久运行根目录：

`/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1420Z`

热恢复材料：

`/tmp/wangly-szse-model328-full-601d-20261012T1420Z`

持久 scratch：

`/home/wangly/hdd-store/scratch/sirui/szse-model328-factor-bank/full-601d-20261012T1420Z`

上述结果、中间材料及原始 guard 记录均保留。热目录不能作为长期唯一恢复来源。暂停元数据已发布到运行根目录的 `factor-bank/pause-evidence/20261014T014137Z.json`，并通过对象接口逐字节回读核验：50150 字节，SHA-256 `e2fe545a57efd5ec8c863bda7e09c5033f61f8cdfac8d2edad81423387a9c49d`，与本地 pause.json 一致。[发布核验](2026-10-14-szse-model328-factor-recompute-pause-evidence/publication.json) 保存对象位置和回读结果。

后续优化须保留原业务身份、参数、模型列映射和性能计时边界。恢复前重新核验已验收来源，并处理被中断尝试缺失结束记录、2025-02-17 未完成发布及 2024-04-02 局部失败。新代码通过等价性和相关性能检查后，按新的执行身份续跑；恢复生产需用户明确要求。

本次仅新增暂停报告、元数据并更新计划状态；本地 main 的其他任务修改继续保留。服务器业务检出保持上述 023b2bb2，文档提交、GitHub 推送和服务器同步分别核对。
