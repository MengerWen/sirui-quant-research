# 全历史机械撤单预检启动记录

2026-09-10 已按用户指令“按照当前版本代码，开始全时间范围任务的预检”启动。

- 业务 revision：`8e448a69d12ca0e4b23b2dba27903c70b5bdd8df`。服务器通过 Git 快进同步，启动时工作区干净；业务代码与单日验收版本 `2c7fb65a030cc6db2ccc5270f49dc291b174cd61` 一致。
- 范围：2024-01-02 至 2026-06-30，共 601 个交易日；2024/2025/2026 分别为 242/243/116 日。
- 输入检查：601 日所需因子、诊断、标签及完成标记文件齐全。每个交易日在计算前继续执行输入身份和哈希校验。
- 资源：14 个工作进程，队列 28，单进程线程数 1，内存上限 100G；heavy_task 锁、900 秒看门狗及 CPU 进度检查启用。
- 配置 SHA-256：`d022b28474b95de933bd94cafe61dccf6d550a54323a890fa177ed956c79b172`。
- 启动进程 PID：433994；guard PID：434008。
- scope：`guard-history-20240102-20260630-8e448a69d12c-20260910T012642Z-204f63f1.scope`，检查时 active，MemoryMax=107374182400。

## 路径

服务器：`sirui-server-wangly`。

运行根目录：`/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-8e448a69d12c-20260910T012642Z`

批准记录、输入清单及启动命令分别位于运行根目录的 `history_approval.json`、`history_input_inventory.json`、`launcher.sh`；日志为 `launcher.log`、`formal.log`。日级完成清单为 `output/completed_days.json`，逐日输出为 `output/runs/<date>/`。

Scratch：`/home/wangly/hdd-store/scratch/sirui/mechanical-cancel-prescreen/history-20240102-20260630-8e448a69d12c-20260910T012642Z`

热进度与跨日汇总投影：`/tmp/sirui-mechanical-cancel-history-20240102-20260630-8e448a69d12c-20260910T012642Z-XkdnV29e`

## 启动验证

首日 2024-01-02 已写入完成清单，覆盖 2,839 只股票，完整业务耗时 27.246150949969888 秒；进入清单前已检查业务正确性标记及输出文件哈希。全历史控制器仍在运行。这是启动状态记录，不是 601 日完成或研究结论验收。

全历史控制器使用 `--mode history --business`，由 guard 计时并保护；每个交易日仍通过独立进程外包装器记录完整业务耗时。全历史完成后还需检查汇总和封存，当前未封存、未同步至 wenjie。原单日封存结果保持不变。本地已有无关修改未更改；本次启动未修改业务代码。
