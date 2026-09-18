# 旧因子完整历史数据完成情况

截至 2026-09-17 11:22（北京时间），冻结日历中的 601 个交易日均已有完整因子面板、L2 可用性文件及完整每日审核收据，最终数据核对通过。此次补齐了剩余 108 日。数据完成与生产进程正常退出分开记录：原生产进程收尾被看门狗终止，独立的数据核对进程正常退出。

| 项目 | 结果 |
| --- | --- |
| 日期范围 | 2024-01-02 至 2026-06-30，601/601 日 |
| 股票日记录 | 1,719,612 条 |
| 因子列 | 284 个正式列、4 个诊断列 |
| 最终数据核对 | 通过，601 日均成功，无失败日期 |
| 冻结参数 | 沿用 R19，无重新定标 |
| 原生产进程退出码 | 124，`no_progress_watchdog` |
| 独立数据核对退出码 | 0，guard 正常，scope 已空 |
| 原生产进程内存峰值 | 75,032,219,648 bytes；无超限、OOM 或 swap |
| 独立核对耗时 | guard 墙钟 28.06 秒；不属于因子计算性能验收 |
| 独立核对内存峰值 | 848,805,888 bytes |

核对使用对象存储客户端直接读取发布内容。每个日期检查面板与收据的 SHA-256、冻结列集合、日期及股票覆盖、重复股票日键、数值范围、L2 可用性及其文件哈希、因子计算状态、完整逐单审核标记和投影质量检查。601 日的注册表、冻结 gate 和窗口合同一致。此次不重复计算因子，不重新执行已完成的详细 F40 匹配审核。

原生产进程在全部 108 日每日审核、发布及释放完成之后，因 600 秒无进展而退出，未生成本批运行的最终 `result.json`。原进程的具体收尾阻塞栈未采集到，不能据此认定其根因。数据核对证明全部已发布数据完整，并未将原生产 guard 的失败改为通过；`data_acceptance_passed=true`，`production_guard_passed=false`，完整生产执行验收的 `acceptance_passed` 保持 false。不宣称通过冷启动 300 秒性能门槛。

正式面板仍位于：

```text
/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/panel_win0930_0935/shards/
```

正式输出根下 `control-wenjie/latest-production-resume-handoff.json` 已更新为 `all_601_factor_data_complete`，指向 `control-wenjie/full601-completion-20260917-r16/completed-handoff.json`。交接、数据核对结果、每日文件身份及两个 guard 记录均已发布并逐字节回读确认。

本地证据在 [2026-09-17-old-factor-full-history-completion-evidence](./2026-09-17-old-factor-full-history-completion-evidence/)：

- `result.json`：完整日历数据核对结论。
- `daily_artifact_identities.json`：601 日文件路径、收据及数据哈希。
- `verification-guard.json`：独立核对的正常退出与资源证据。
- `production-guard.json`：原生产进程的异常收尾与资源证据。
- `completed-handoff.json`、`publication-proof.json`：完成交接及对象回读证明。
- `verify_frozen_daily_outputs.py`：实际执行的数据核对脚本。

本地证据与已发布对象的哈希一致。相关计算进程和 scope 已退出，服务器 checkout 干净。标签、IC、模型及评价未执行。

运行身份 SHA-256：`127594d97ba967278bf6419737eccf553237194d83a31a84e57f6006d0359915`。

R19 内容 SHA-256：`40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27`。

业务与核对代码 revision：`71b710ed8778e7939fb06b4b0888683ba9659c6f`。冻结原运行 revision：`2c5cc452098ca51ebe758eaf2d7205392ae91419`。
