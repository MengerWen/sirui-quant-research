# 机械撤单全历史预检恢复

## 原因与修复

历史任务在 2024-07-02 更新进度时出现 `FileNotFoundError`。主线程发布 `point_and_market_tables`，收益诊断线程发布 `return_compute_seconds`，两个调用者共用 `progress.json.tmp`。其中一个调用者完成原子替换后，另一个调用者找不到该临时文件。

进度写入使用同目录、每次独占的临时文件，关闭写入句柄后原子替换目标；异常时清理本次临时文件。并发写入不会相互移动对方的临时文件，读者只能读取完整 JSON。

修复版本：`5c17a7db6b54f008f6c1b3299c38e829b0788167`，已提交、推送，并在 wangly 通过 Git 快进部署。启动时服务器工作区干净。本地其他文件的已有修改保持原样。

计算公式、股票池、601 日清单、三种块长各 128 次重采样及资源合同保持不变。日级计算仍使用独立业务进程。

## 已有结果与恢复边界

原任务在 2026-09-10 02:56:10 UTC 退出，guard 记录 `command_nonzero_exit`、退出码 1；未触发看门狗，scope 和账户的 OOM、内存上限事件增量均为 0。内存峰值为 18,241,548,288 字节。

已有 118 个完整日，范围为 2024-01-02 至 2024-07-01。失败日 2024-07-02 不进入复用清单。原运行目录、失败日志和部分日输出保留。

`--reuse-history` 将复用来源绑定到批准记录中的路径和版本。每个完整日重新校验当前输入、合同、股票池、原业务版本、成功退出状态、正确性标记及全部输出哈希，再从持久日包重建新的跨日汇总投影。恢复过程不使用原任务中断时的临时汇总文件。完整日不重算；第一未完成日在新的输出和临时目录中执行。

完成清单记录每个日期的实际 `run_root`、`revision` 和 `reused` 状态。已复用日包仍保存在原运行目录，后续归档、验收与封存必须保留这些来源，不能只归档新运行目录就宣称包含全部日级证据。

## 验证

- 本地相关测试：60 项通过，包括并发发布、失败写入清理、完整日复用、来源身份不匹配、缺失或损坏产物、失败退出、日期缺口及控制器从第一未完成日启动。
- Linux / Python 3.14.4 恢复专项测试：13 项通过。
- Linux 并发压力验证：4 个写入线程共发布 1,000 次，读者检查 482 次，全部为完整 JSON；耗时 0.063 秒，临时文件残留为 0。
- 2026-09-10 03:26:02 UTC 实测：118 日全部通过复用校验；原失败日 2024-07-02 已完成，2,848 只股票，业务退出码 0，完整业务耗时 40.88697369489819 秒，正确性标记通过，全部输出哈希通过。此时完成 119/601 日，2024-07-03 正在运行，scope 为 active。该历史日耗时不作为冻结基准日 2026-06-30 的性能验收结果。
- 原 guard 清单、启动计时、118 日完成清单、批准记录及失败日日志的 SHA-256 均未改变。实测记录见同目录 `2026-09-10-mechanical-cancel-history-recovery.json`。
- 实际恢复进度以新运行目录的 `output/completed_days.json` 和热目录中的 `progress.json` 为准。全历史尚未完成验收或封存。

## 运行记录

原运行根目录：

`/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-8e448a69d12c-20260910T012642Z`

恢复运行根目录：

`/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-5c17a7db6b54-20260910T031937Z`

恢复热目录：

`/tmp/sirui-mechanical-cancel-history-20240102-20260630-5c17a7db6b54-20260910T031937Z-kwd3VKE6`

恢复 scratch：

`/home/wangly/hdd-store/scratch/sirui/mechanical-cancel-prescreen/history-20240102-20260630-5c17a7db6b54-20260910T031937Z`

启动器 PID：776250。保护 scope：`guard-history-20240102-20260630-5c17a7db6b54-20260910T031937Z-ae2c9d6f.scope`。14 个工作进程、队列 28、每进程单线程、100G 内存上限、重任务互斥锁与 900 秒看门狗继续启用。

恢复根目录中的 `history_approval.json` 引用初始全历史授权和本次修复指令；`recovery_source.json` 保存原任务关键证据哈希；`concurrent_progress_verification.json` 保存并发压力验证结果。具体命令见 `launcher.sh`，日志为 `launcher.log`、`formal.log`，日级日志为 `output/runs/<date>/business.log`。
