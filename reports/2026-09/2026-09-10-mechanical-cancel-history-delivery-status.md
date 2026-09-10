# 机械撤单全历史计算及交付进度

601/601 日日级计算、跨日汇总和模型计算全部完成，当前阶段为独立验收、研究汇报与封存。没有未完成的日级计算任务，不应重复启动全历史计算。

## 已确认

- 日期：2024-01-02 至 2026-06-30，共 601 日；118 日复用，483 日在恢复运行中计算。
- 恢复运行业务版本：`5c17a7db6b54f008f6c1b3299c38e829b0788167`；复用来源版本：`8e448a69d12ca0e4b23b2dba27903c70b5bdd8df`。
- guard 在 2026-09-10 09:23:38 UTC（北京时间 17:23:38）退出，退出码 0，无 guard 错误、OOM 或看门狗触发；scope 已 inactive。
- 恢复运行总耗时 21,818.567 秒（约 6 小时 4 分），包含复用校验、483 日计算及汇总；不包括原运行已完成 118 日所用时间。
- 跨日汇总及模型阶段耗时 645.298 秒；本次 guard 峰值内存 33.343 GiB，内存上限 100G。
- `history_completion.json` 状态为 complete；运行目录状态为 `BUSINESS_EXITED_PENDING_VERIFICATION`，尚未封存。

重新读取四个汇总文件、核对完成标记中的 SHA-256，结果均一致：

| 产物 | 行数 | 字节数 |
|---|---:|---:|
| daily_return_diagnostics.parquet | 12,996,024 | 943,606,488 |
| period_summary.parquet | 3,027,360 | 83,341,025 |
| model_daily.parquet | 913,296 | 21,149,467 |
| model_period_summary.parquet | 61,056 | 1,553,785 |

以上证明计算完成及汇总文件一致，不等于全部研究问题已经验收。

## 待完成

1. 对 601 日日包完成独立业务验收，检查公式、覆盖、重采样参考、盘口和收益恒等式，以及跨日汇总和模型训练测试边界。
2. 将 118 个复用日纳入可独立归档的完整证据，保留真实执行版本和来源，不能只封存 483 个新日包。
3. 根据真实统计形成计划要求的研究判断，区分测量精度、行为时段变化与跨日收益稳定性。
4. 核验最终产物、进程终态及临时路径归属；封存、回验、登记正式结果入口并交付本地报告。未要求向 wenjie 同步。

## 持续监控

全历史独立日包验收已启动，验收版本为 `06e9389e680cd9512770f76b49fc3adecb005452`，脚本为 `scripts/audit_cancel_phase_prescreen_history.py`。本地及 Linux 各 26 项测试通过；最近检查 8/601 日日包通过，仍在运行。每个日包复核输入身份、文件哈希、72 列对照、分块守恒、重采样键与概率、RV、收益分解及显式订单副本/盘口参考。复用日的完整文件复制到恢复根目录 `reused_days/`，原来源不改写。

验收使用 2 个进程、100G guard、heavy_task 锁及 900 秒看门狗。当前启动器 PID 为 1999647，scope 为 `guard-mechanical-history-acceptance-r02-06e9389e-7e4758e6.scope`；当前尝试以 `acceptance/current_attempt.json` 为准，日志及 guard 清单位于 `acceptance/attempts/r02/`，热进度为 `/tmp/sirui-mechanical-history-acceptance-r02-zplnu_ys/progress.json`。

分块文件只保存 Buy、Sell，验收时由两侧计数和分母合并后核对 Total。首轮验收因未按这个存储合同处理 Total 而退出，其日志保存在 `acceptance/attempts/r01/`。它属于验收程序错误，不能据此判定历史业务结果错误。修正后的真实日包已通过该检查。

用户要求持续监控至全部任务完成。本任务心跳 `601` 已启用，每 10 分钟接续检查并处理上述未完成工作；状态无实质变化时不重复通知，发现失败或完成阶段时报告。全部验收、报告和封存交付后暂停心跳。

恢复运行根目录：

`/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-5c17a7db6b54-20260910T031937Z`

复用来源根目录：

`/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-8e448a69d12c-20260910T012642Z`

完整日期清单位于恢复根目录 `output/completed_days.json`；汇总与完成标记位于 `output/`；保护器终态为 `guard_manifest.json`。日级日志和原中断证据继续保留。热进度中的 `completed_days=600` 是最后一个子任务完成前的快照，最终覆盖应以已校验的 601 日完成清单和历史完成标记为准。
