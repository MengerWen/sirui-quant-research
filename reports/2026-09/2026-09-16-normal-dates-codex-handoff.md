# 其余108日的16核计算交接

本任务用于在三个重度日期单独完成后，计算其余 108 个日期。正式输出、R19 参数、日历和因子合同沿用原运行；不重新定标，不计算标签、IC、模型或评价。

## 开始前检查

先读取正式输出根 `control-wenjie/latest-production-resume-handoff.json` 及其指向的交接文件，核对读回文件 SHA-256。只有交接文件明确允许 `other_dates_start_permitted=true`，且以下条件都成立，才启动这 108 日：

- `/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-heavy-three-r12/production_status.json` 的业务阶段正常退出。
- 同目录 `execution-records/result.json` 为 `passed=true`，处理或复用的日期恰好为 `2026-01-13`、`2026-01-15`、`2026-01-23`。
- 解析同目录 `business_guard.path` 指向的 guard JSON：退出码为 0，无 guard 或看门狗错误，scope 已空；三天的日面板和完整每日审核已通过。
- 没有仍在运行的业务进程，`heavy_task` 锁可用。原冻结 checkout 与当前业务 checkout 均干净，当前代码通过原运行的兼容恢复检查。

如果三天仍在运行，先等待其完成；不要启动另一个计算或绕过账户锁。

## 日期、资源与恢复入口

剩余普通日期清单：`/home/wenjie/.cache/sirui-f40/heavy-three-dates-20260916-r01/ordinary_dates.json`，111 日扫描中去除上述三个日期，恰好 108 日。文件 SHA-256：`5ecc9442d1348dc90fab21f47bdead6860155db55f9bac9c9f03eea511c91c9b`。2026-01-12 仍在清单内，不能将它的未完成审核视为正式完成。

冻结日期资源计划：`/home/wenjie/.cache/sirui-f40/day-resource-policy-20260916-r02/policy/day_resource_policy.json`，SHA-256：`0dd8d93039f45f7fa350562e530c645aa6a01439d802188088c9fb3d58b05de7`。这 108 日的活跃计算上限均为 16，原生线程每进程 1，CPU 配额 1600%；保留静态日预算、实时账号余量、生产 guard、审核及账户锁。

已部署业务代码 revision：`71b710ed8778e7939fb06b4b0888683ba9659c6f`；入口为 `/home/wenjie/src/sirui-quant-research/scripts/resume_open5m_raw_bank.py`。恢复时创建新的独立 ext4 控制目录，通过 `--execution-dates-file` 传入这份 108 日清单、`--day-resource-policy` 传入冻结资源计划，使用 `--stage production` 和原清理验收材料。入口会复制并冻结清单，设置独立运行记录和 CPU 配额，保留完整 601 日的原业务身份。若使用较新 revision，先验证其修改属于允许的兼容恢复范围；不得在运行中的 checkout 上更新代码。

正式输出根：`/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02`。

原清理验收：上述根下 `control-wenjie/storage-cleanup-acceptance-20260915-r01/acceptance.json`，作为 `--cleanup-acceptance` 参数。

原运行身份 SHA-256：`127594d97ba967278bf6419737eccf553237194d83a31a84e57f6006d0359915`。R19 内容 SHA-256：`40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27`。

完成 108 日后，应按完整 601 日历做最终日面板、可用性、列、重复键、哈希和每日审核核对。单个日期子集的成功结果只证明该子集完成，不能当作全部 601 日验收。
