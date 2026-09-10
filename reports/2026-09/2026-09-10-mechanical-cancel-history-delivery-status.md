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

## 已完成的独立验收与研究

601 日日包验收通过，含 118 个完整归档的复用日及 41,445 次订单副本参考比较。跨日复核覆盖 3,027,360 行因子期间汇总和 61,056 行模型期间汇总，用时 109.191 秒；模型数值参考覆盖 5,088 组预处理参数和 480 组独立拟合，用时 325.064 秒；研究附表汇总用时 112.207 秒。

真实结论、四张图和原 72 列年度表见[全历史研究报告](2026-09-11-mechanical-cancel-report-bundle/2026-09-11-mechanical-cancel-prescreen-research.md)。目前正在最终封存和逐文件回验，尚未以 `_SUCCESS` 和回验收据确认全部交付。

## 持续跟进

按用户要求，在当前会话内持续处理并汇报；定时心跳 `601` 保持暂停，不设定时监控。日验收结束后曾发生后续工作未启动的执行缺口，详情见[交付延迟诊断](2026-09-11-mechanical-cancel-delivery-delay-diagnosis.md)。完成标记和进度字段不能替代实际启动及终态证据。

恢复运行根目录：

`/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-5c17a7db6b54-20260910T031937Z`

复用来源根目录：

`/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-8e448a69d12c-20260910T012642Z`

完整日期清单位于恢复根目录 `output/completed_days.json`；汇总与完成标记位于 `output/`；保护器终态为 `guard_manifest.json`。日级日志和原中断证据继续保留。热进度中的 `completed_days=600` 是最后一个子任务完成前的快照，最终覆盖应以已校验的 601 日完成清单和历史完成标记为准。
