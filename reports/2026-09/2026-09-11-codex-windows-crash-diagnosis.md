# 2026-09-11 Codex Windows 崩溃排查

已确认仓库 ML 调度器存在 Windows 信号误用：用于检查子进程存活的 `os.kill(pid, 0)` 会进入 `CTRL_C_EVENT` 发送路径。安全回归测试已到达并拦截该调用；修复后的测试通过。这是 9 月 10 日两次共享后端退出的高可信触发候选。原始日志没有记录控制事件发送者，尚不能把历史两次退出都认定为已完成因果复现。

两次事故中，Codex 的共享 `app-server` 退出后均出现 `fatal_error_broadcasted`，这解释了其他任务为什么一起中断。单个计算子进程退出本应由其父进程处理；这里需要同时处理业务代码的信号误用和测试进程的控制台隔离。

**现场证据**

下列时间均为北京时间；原始 Codex 日志使用 UTC。

| 证据 | 实测内容 | 能支持的判断 |
|---|---|---|
| 共享后端退出 | 2026-09-10 18:38:07.039、18:40:44.047；退出码均为 `3221225786 / 0xC000013A` | 后端被控制事件终止的状态；不能据此认定用户按了 Ctrl+C |
| 故障广播 | 两次退出紧接 `fatal_error_broadcasted` | 共享后端故障影响了多个任务 |
| 本地测试日志 | 两份文件均为 162 字节，均停在 61%，SHA256 完全相同 | 同一批测试与后端退出高度关联；没有具体失败测试节点 |
| 日志末次写入 | 18:37:55.718、18:40:33.203，分别早于后端退出约 11 秒 | 时间顺序与测试期间触发相符 |
| Windows 应用事件 | 18:41 的 Codex `MoAppHang`，以及更晚版本的其他卡死记录 | 确实还存在窗口无响应现象；不能把所有卡死自动归为同一原因 |
| 系统事件 | 18:30–18:45 范围内未查到 2004 资源耗尽或 4101 显示驱动恢复事件 | 本次未取得 OOM 或显卡驱动故障的直接证据 |

中断日志的 SHA256 为 `392DAE6FEDC9524014B1FDE7307D4CB0D213AAED85BEF159A4AFB395D980A0D3`。原始退出行、文件元数据和 Windows 事件摘录保存在同目录的 `2026-09-11-codex-crash-evidence/`。

**信号误用的位置与机制**

`因子/algobench/src/algobench/ml/resource_scheduler.py` 在工作进程写入 PID、Future 尚未完成时轮询其存活状态。该路径原先调用 `os.kill(pid, 0)`。C3.3 的宽范围 pytest 选择条件包含 `resource_scheduler`，因而也会运行这些 ML 调度器测试，不能仅从批次名称把问题归到 C3.3 数值计算内核。

本机 Python 为 3.13.7。CPython 的 Windows 分支将信号值 0、1 分别按控制台事件处理，调用 `GenerateConsoleCtrlEvent`，而不是执行 Unix 的零信号存活探测。Microsoft 文档也说明 `CTRL_C_EVENT` 的值为 0，且它不能作为可靠的单个进程定向信号。因此，传入子进程 PID 并不构成只影响该进程的保证。控制事件实际能否波及 Codex，还取决于当时的控制台连接和进程组状态；历史日志没有保存这一完整现场。

依据：[CPython Windows os.kill 实现](https://github.com/python/cpython/blob/3.13/Modules/posixmodule.c)、[Python os.kill 文档](https://docs.python.org/3/library/os.html#os.kill)、[Microsoft GenerateConsoleCtrlEvent 文档](https://learn.microsoft.com/en-us/windows/console/generateconsolectrlevent)。

安全复现采用真实调度器和一个短时工作进程，在操作系统调用前替换 `os.kill` 为断言。旧调用路径触发 `AssertionError: process liveness must not send os.kill(pid=55228, sig=0)`，结果为 `1 failed in 19.31s`。该实验证明危险调用实际可达，没有向 Codex 共用控制台发送事件，也没有故意重现整应用崩溃。

**修复与隔离措施**

- 调度器使用 `psutil.pid_exists(pid)` 查询存活状态，保留子进程消失后的宽限期、资源租约释放和失败上报。
- `scripts/seal_c33_run.py` 的 launcher PID 检查采用相同查询。它是静态检查发现的另一处风险点，没有证据表明它参与了两次历史事故。
- 新增 `scripts/run_windows_pytest.py`，以 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` 启动独立测试进程。启动时通过 `GetConsoleProcessList` 确认控制台仅含本次 pytest 进程，再开始收集测试。当前 Windows 实测提供的是独立隐藏控制台。
- 入口限制原生计算线程数，在 pytest 主进程审计并拒绝 `os.kill` 控制事件调用。超时清理仅针对本次启动进程及其后代，记录 PID、命令、墙钟用时、退出码与超时标记。
- 仓库 `AGENTS.md` 要求 Windows pytest 使用这一入口，按明确文件或测试节点运行，一次只执行一批会大量创建进程或线程的本地测试。

这些措施隔离本入口启动的测试，不会修改 Codex 安装文件、全局信号处理器或其他任务的进程。通过其他入口启动的任务不自动获得该隔离。

**验证结果**

| 范围 | 结果 | 证据文件 |
|---|---|---|
| ML 调度器完整测试文件 | 16 passed，4 skipped；84.44 秒 | `scheduler-tests.txt` |
| C3.3 launcher 存活查询 | 1 passed；1.68 秒 | `seal-liveness.txt` |
| 隔离入口异常退出及超时 | 2 passed；6.30 秒 | `isolation-tests.txt` |

4 项跳过涉及 Windows 不支持的跨进程内核锁功能。隔离入口测试中，一个 pytest 进程主动以 37 退出，另一个超过 5 秒时限；外层均正确保存结果并继续运行。三个验证批次的外层退出码均为 0。Codex Desktop 后端始终为 PID 31236，创建时间保持在 2026-09-11 09:30:48，测试结束时未发现当前日志新增后端退出记录。

这些测试的用时不是 C3.3 单日计算验收时间，不用于判断其 60 秒性能门槛。修复已提交为 `a9ef4e04`，并随业务版本 `93169777` 部署至 wangly。该版本的 Linux 联合回归为 178 项通过，包含调度器和 C3.3 测试。

**结论边界与后续使用**

已修复的是可达的 Windows 业务代码缺陷，并验证了异常退出和超时在新增测试入口下不会结束外层进程。共享后端的产品级容错没有被修改；当前证据不能承诺所有 Codex 卡死都已消失，也不足以断言“并行任务数量过多”是原因。

后续本地测试使用仓库规定的隔离入口。若仍发生应用级退出，应按新的时间戳核对后端退出码及隔离回执，确认是否来自本入口之外的进程。无需用清空会话、删除应用数据或重跑危险宽范围批次来验证。

C3.3 已按后续执行授权启动完整单日基线 `c33-20260911-v2-baseline-r01`，运行于独立 Linux guard scope。基线保留完整股票池和六模块，尚未完成最终验收。2024–2026Q2 全时间计算仍未启动；单日达标后须等待人工审核。工程优化与当前验证范围见同目录 `2026-09-11-c33-v2-optimization-inventory.md`。
