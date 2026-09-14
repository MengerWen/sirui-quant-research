# 旧因子存储清理配额恢复交接

> 当前状态已更新：用户要求在 `2024-04-08` 完成后暂停。运行进程已退出，下一日期为 `2024-04-09`。接续请先读取 [暂停封存报告](2026-09-14-old-factor-pause-and-resource-storage-replan.md) 和 [16 核与 tmp/S3FS 方案](../../PLAN/2026-09-14-old-factor-16core-tmp-s3fs-replan.md)。下文为恢复批次启动时的历史记录。

## 结论

历史清理在原批次完成 48/219 个交易日后，于 `2024-03-18` 写本地 outbox 时退出。根分区仍有约 307 GB 可用、inode 使用率约 3%；真正的限制是 wenjie 在 ext4 `/dev/sdi2` 上的用户字节配额：退出后为 `9,999,996 / 10,000,000` blocks。guard 记录业务退出码 1、`termination_reason=command_nonzero_exit`、`killed_by_guard=false`，watchdog 未触发。

原 48 日进度、失败状态、日志和 guard 证据均保留。清理了 `2024-03-18` 未被旧提交引用的写入残留，并释放无进程引用、可重新下载的旧 VS Code Server 安装后，1 MiB 本地写入—fsync—回读—删除探针通过。恢复批次已经从 `2024-03-18` 接续，连续完成 `2024-03-18`、`2024-03-19`，并进入 `2024-03-20`。按计划满足断点一的有限监控条件后结束主动监控，后台继续处理剩余日期。

对象存储仍拒绝收据发布，因此新完成日期均明确为 `publication_pending=true`，没有提前释放完整遥测或兼容因子块，也没有启动正式因子生产、标签、IC/Rank IC 或模型任务。

## 失败证据与配额

- 原状态：`background-47b554c1-status-r01.json`，`status=failed`、`current_date=2024-03-18`、48 日完成、48 日待发布。
- 原 guard 指针：`background-47b554c1-guard-r01.path`。
- 原 guard manifest：`storage-cleanup-background-47b554c1-r01_20260914T050728Z_f38949393ffc42f586f8d91408ae75d7.json`。
- 原 guard：退出码 1，业务非零退出；guard 未杀进程，watchdog 未触发，scope 峰值 24,049,532,928 字节。
- 文件系统：outbox 位于 ext4 `/dev/sdi2`，根分区约 438 GB、已用约 110 GB、可用约 307 GB；不是整盘容量耗尽。
- inode：约 29,204,480 个 inode 中使用 655,554 个，约 3%；不是 inode 配额耗尽。
- 用户配额：处理前 `9,999,996 / 10,000,000` blocks；处理后 `7,853,972 / 10,000,000` blocks；恢复两日后的有限监控快照为 `7,863,636 / 10,000,000` blocks。
- 实时故障探针：8 KiB 写入稳定返回 `errno=122 EDQUOT`；释放空间后的 1 MiB 写入、fsync、回读和删除全部成功。

配额恢复收据：

```text
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/2026-09-14-disk-quota-recovery-r01.json
```

## 2024-03-18 残留处理

失败时该日 outbox 为：

```text
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/audit-retention-outbox/380dc80e429e3a8cf3e3
```

旧 `local_commit.json` 仍只指向 `retention.json`，提交 SHA-256 为 `671cc2ccf176a7edda387a5e3de65090b9b2a0235f73d26038552578d6e506b2`；当时不存在 `retention.v2.json`。失败前已落盘的 13 个 `quality_v1__*.parquet` 均不在旧 v1 收据的 `retained_files` 中，合计 4,716,413 字节；逐文件 SHA-256 已写入配额恢复收据。只删除了这 13 个未提交文件，保留旧提交、`distribution_counts.parquet`、`manifest.json.gz` 和全部生产数据。

恢复后该日已经形成并回读新的原子提交：

```text
local_commit.json  SHA-256 861b186b75d0134301392f8b8afeac9609b170490c3122d91968b89cc00d7c0f
retention.v2.json SHA-256 dff1832b0c1bfadc49289e01123f9752dbf876938cadfd7295af6b5dcc5ac33f
```

目录内无 `.tmp` 残留。因子面板 SHA-256 为 `3d471b2cfb3d2ecd447f0feed1c55bf2cf36d0af035bd23ca1947dc756357cd4`；L2 可用性 manifest/parquet SHA-256 分别为 `d25e6b6eaa40764e49443fcee015901199d2da3f7e285b1411d522ea340b4de9`、`07144988612d18aae811f1c96e556940d3de4c0e545cbd94c4ab51ac8605d3fc`，与恢复 inventory 一致。

## 安全释放的可重建缓存

删除前再次确认三个目录均属于 wenjie、不是符号链接、解析后仍位于 `/home/wenjie/.vscode-server/cli/servers`，并且 wenjie 的进程 argv、可执行文件、工作目录和打开文件描述符都没有引用它们。删除的是：

```text
Stable-08d4889f9ec4a1685d257b9b95de036c8e1ce1e5
Stable-520fb30b2d3d324b4cb2342f6e88e2cd93751de1
Stable-a44adf7f53e00964ab890f9f8758a334f1fc15bc
```

三棵缓存中的普通文件逻辑大小合计 2,160,686,013 字节。保留 2026-09-09 的两个最新 Stable 安装、全部扩展、用户配置、workspace storage 和正在运行的两个 agent-host。源代码检出、Python 运行时、清理控制文件、F40 缓存及生产输出均未触碰。缓存释放量与历史因子清理释放量分开记账。

## 恢复批次

- 代码与部署提交：`47b554c153993ce4eaa78473304f4c38d1eabccb`，服务器工作检出干净；本次没有修改业务代码。
- 启动时间：2026-09-14 15:07:01（服务器本地时间）。
- launcher/guard PID：`4007516`，`PPID=1`。
- systemd scope：`guard-storage-cleanup-background-47b554c1-resume-r02-4aa4cd69.scope`。
- invocation ID：`3378442b4f834a619223ff266e1a1394`。
- 范围：`2024-03-18..2024-11-28`，171 日；复用原 outbox，不重算前 48 日。
- 资源：100G memory max、swap 0、`heavy_task`、600 秒 watchdog、原生线程均为 1、日内验证 workers=4。
- 有限监控快照：恢复批次 2/171 日完成，`2024-03-20` 正在实际处理；连同旧批次共 50/219 日完成，剩余 169 日。
- `2024-03-18` 用时 98.484259 秒，释放旧归档 1,859,947 字节。
- `2024-03-19` 用时 139.241840 秒，释放旧归档 1,859,927 字节；因子与 L2 可用性保护哈希一致。
- outbox 快照：773,108,090 字节。
- scope 快照：active/running，`TasksCurrent=5`，`MemoryPeak=17,268,109,312` 字节。

恢复批次关键路径：

```text
状态      /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-resume-r02-status.json
运行日志  /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-resume-r02.log
启动日志  /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-resume-r02-launcher.log
PID       /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-resume-r02-launcher.pid
恢复说明  /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-resume-r02-recovery.json
inventory /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-resume-r02-inventory.json
guard指针 /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-resume-r02-guard.path
锁        /home/wenjie/src/sirui-quant-research/.local-output/scratch/locks/heavy_task.lock
```

恢复 inventory 有 171 日，SHA-256 为 `779795cb753d888661a9898e6bcd20c3fff5a769aca112782b09308e677a9b73`。任务 8 使用的清理前 219 日基线仍为：

```text
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/retention-inventory-r02.json
SHA-256 ea9832dd7116a7830b2447849528a700e294d96683740357a8a293c980f8b731
```

guard 指针只在进程退出后提交；运行期间不存在是预期状态。

## 已释放量与待发布

截至有限监控快照，历史因子清理的可对账实际释放量为 1,592 个文件、4,847,818,747 字节：断点一前 canary 为 1,545 个文件、4,760,461,184 字节；原后台后续 45 个旧归档为 83,637,689 字节；恢复批次前两日 2 个旧归档为 3,719,874 字节。该数值不包含本次另行释放的 VS Code Server 缓存，也不把仍保留的遥测和因子块算成已释放。

旧批次 48 日和恢复批次前两日合计 50 日均为待发布。对象发布成功并回读以前，控制器不会释放这些日期的完整遥测和兼容因子块。清理后验收尚未通过。

## 用户手工检查

不需要频繁轮询。用户发现后台完成或中断后，新会话先读取本文、原断点一交接及下列文件：

```bash
ps -o pid,ppid,lstart,etime,stat,cmd -p 4007516
cat /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-resume-r02-status.json
tail -n 100 /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-resume-r02.log
cat /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-resume-r02-guard.path
quota -v
du -sb /home/wenjie/.cache/sirui-f40/history-recovery-20260913/audit-retention-outbox
```

进程消失时须结合 guard manifest、业务退出码、最终状态、171 日恢复状态和原 48 日状态，不能只看旧 `running` 字段或 PID。后台完成后继续执行计划任务 8 的九项清理后验收；对象存储写入—回读—删除探针和全部待发布清零以前，不得进入任务 9。本文没有创建自动化，也没有注册清理完成后自动启动生产的动作。
