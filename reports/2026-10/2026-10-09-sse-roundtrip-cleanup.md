# 2026-10-09 沪市往返实验副本清理

wenjie 的实验副本和 18 个运行暂存目录已删除。R0–R8 九个输出目录全部保留在 hdd-store，逐项核对 `progress.json.phase=complete`、`result.json.passed=true`。

删除白名单为 `/home/wenjie/.cache/sse-adapter-roundtrip-20261008`、九个 `/home/wenjie/.cache/sirui-f40/sse-roundtrip-<变体>-2026-06-30` 和九个 `/tmp/sirui-sse-roundtrip-<变体>-2026-06-30`。删除前后均核对绝对路径、属主、符号链接和文件系统；运行目录都为空，实验副本内容清单未变。Git 目录因只读 Git 操作创建、移除锁文件而改变目录时间，文件清单和文件内容未改变。

实验副本实际分配 300,298,240 字节；加上九个系统盘空目录，共释放 300,335,104 字节（286.42 MiB）。`quota -w` 的系统盘占用从 5,897,088 KiB 降到 5,603,792 KiB，减少 293,296 KiB，与逐目录分配值一致。`/tmp` 九个空目录分配为 0 字节。配额命令同时提示两个已失效的 tmpfs 挂载，系统盘 `/dev/sdi2` 配额记录有效。

持久材料位于 `/home/wenjie/hdd-store/outputs/sirui/sse-adapter-roundtrip-20261008/run-logs/`：所有副本根文件、`attempt1-invalid/`、日志、配置、JSONL、对比 CSV 和历史 SQL 均保留；历史 `channel_density_*.sql` 仅作审计证据，不能按当前查询规则再次执行。101 个归档文件生成 `SHA256SUMS` 并逐文件回读验证。

`run-logs/experiment-archive-20261009/` 保存源码包、包含 `--all` 和显式 `HEAD` 的 Git bundle、完整源码成员清单和恢复说明。bundle 校验通过，实际恢复检出并核对 `HEAD=9b32837fa3f7fb6f2fa707b76fd56f3b1bd90b56` 与源码树。五个 `a562d49a..HEAD` 实验提交用 `git format-patch` 导出，经本机中转存入 [experiment-patches/](2026-10-08-sse-adapter-roundtrip-evidence/experiment-patches/)。`formal_panel.patch` 已替换为实际应用的 `formal_panel.applied.diff`。

进程检查覆盖同账户普通进程的 cwd、命令行、打开文件和映射，未发现目标引用。systemd 用户管理器、sd-pam 和 SSH 会话的 cwd 因内核权限不可读取，命令行及其可检查的子进程已核对，明确记录为系统进程权限例外；没有把这些信息写成完整读取成功。删除前再次检查，未发现普通进程引用，也未中断其他任务。

详细回执为 [cleanup-receipt.json](2026-10-08-sse-adapter-roundtrip-evidence/experiment-patches/cleanup-receipt.json)。完整逐文件删除前清单留在服务器归档内的同名回执。本次未访问 wangly，未查询 Doris，未启动训练、全历史计算或结构标定。
