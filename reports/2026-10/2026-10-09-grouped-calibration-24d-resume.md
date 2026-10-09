# 深市 601 日分组定标预检：剩余 24 天启动记录

北京时间 2026-10-09 15:27:31，wangly 从已验收的 577/601 天恢复 L2。15:28:37 的快照确认 launcher、guard scope 和本机控制器正在运行，完成数仍为 577；runner 正在复核已有结果。后续依次执行全部 L2 验收、米筐全量取数、面板和全期分析。完整结果验收、封存与结果回传尚未完成。

## 版本和输入验收

- 科学版本：`01c7e85b812f94605ccfca32a641f56ad6354008`。
- 执行版本：`8040e8b7d35fa9aa95956944c4f00407abd30251`。
- 本地和 wangly 均为研究仓库的 `main`；wangly 工作区清洁，GitHub `main` 包含执行版本。本地已有其他任务的修改保留，本次没有修改科学源码、配置或计算口径。
- 服务器重新执行 `require_execution_checkout`，通过。身份证明的 `data_access_changes` 仅有 `snapshot/io.py`、`snapshot/query_plan.py`、`snapshot/scheduler.py`、L2 历史 runner 和面板脚本五项；函数级例外分别限于查询计划和输入提取。
- 577 份回执的日期、科学版本、配置身份、保留策略、回执哈希和两份汇总哈希全部通过；汇总表的股票日数、唯一键、日期和计数守恒全部通过，合计 1,650,180 股票日。最后完成日为 2026-05-26，剩余日期为 2026-05-27 至 2026-06-30 的 24 个交易日。
- 冻结日期列表、预检配置、日线文件和 instruments/calendar 文件的哈希均通过。
- 新旧原始行核对结果根：`/home/wangly/hdd-store/outputs/sirui/doris-query-shapes-20261009T071158Z/`。`RESULT.json` 对 2025-04-02、2024-12-30 的 order、trade、cancel 均报告 `identical=true`，总结果 `all_tables_identical=true`；结果文件哈希已记入恢复授权。

[预检证据](2026-10-09-grouped-calibration-24d-resume-evidence/preflight.json)保存完整身份证明、577 天回执清单和逐行对比结果。

## 半成品、日志与恢复材料

2026-05-27 没有正式完成回执、股票日汇总或日级中心。旧热目录存在当天 stock-day completion、summary 和 candidate fragment 材料，保留原处；本次使用全新的空热目录，整天重算，避免复用半成品。

| 对象 | 位置 |
|---|---|
| 结果根 | `/home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z` |
| 持久 scratch | `/home/wangly/hdd-store/scratch/sirui/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z` |
| reference root | `/home/wangly/hdd-store/outputs/sirui/algobench` |
| 本次历史快照 | 结果根下 `performance/szse601-resume-20261009T072728Z/` |
| 新热目录基路径 | `/tmp/wangly-gc-szse601-resume-20261009T072728Z-hot` |
| 旧半成品热目录 | `/tmp/wangly-gc-serial-resume-20261009T022624Z-hot/aa8c2f051c51e3016b46a4d7` |

暂停前的 PAUSED、RESUMED、清单、计时、progress、科学身份、L2 运行清单、查询遥测、launcher、guard pointer 和实际 guard 回执均先复制并核对 SHA-256。旧 `remaining-formal.log` 在核对副本后移入本次历史目录，原日志不被覆盖。新查询遥测的起始字节、行号和前缀哈希记入 RESUMED，后续统计只使用本次新增的 24 天，排除暂停当天旧查询。

## 启动命令和资源

L2 业务入口为 `run_grouped_calibration_precheck_l2.py --resume --phase remaining --revision 01c7e85b812f94605ccfca32a641f56ad6354008 --checkout-revision 8040e8b7d35fa9aa95956944c4f00407abd30251 --parser-threads 8`，三个根目录使用上表路径。

资源沿用：100G guard、`heavy_task` 锁、watchdog 7200 秒/30 秒、CPU progress；extract/compute worker 2/16，队列深度 32，物化日期上限 2，账户 CPU 配额 16。启动前确认无旧计算进程、锁空闲、旧 scope inactive/dead；Python 3.14.4 和依赖检查通过。15:28:37 的新 scope 峰值约 17.1 GiB，OOM、OOM kill、high、max 事件均为 0，该观察只代表恢复初期。

launcher PID：4183244。本机 `continue_grouped_calibration_precheck.py` PID：39484，显式传入相同科学版本和执行版本，每 40 秒核对。面板阶段使用已验收的 `inputs/daily_bar`，命令不带 `--extract`。米筐仍经 SSH 标准输入进入前台进程内存；不保存授权内容。

本次所有 Doris 业务查询使用单日日期、09:30–09:35 时间窗和每页 300 只股票的 code 区间分页，单条串行查询，不使用大 IN、日期范围或库内排序。

## 时间估算和停止条件

启动前保存的保守估算为剩余 L2 30 分钟、米筐 2 小时、面板 30 分钟、分析 5 小时，预计北京时间 23:27 前完成计算；这不是实测完成时间。各阶段启动前继续复核结束时间，避开北京时间 08:50–09:35。既有研究者授权验收预算保持 L2 32,454 秒、米筐 7,200 秒、分析 18,000 秒。

版本身份、回执、哈希、计数、guard 或 OOM 检查失败即停止、保存证据，不自动重试。用户要求暂停时先 SIGKILL 服务器计算进程组和 guard scope，确认停止后再结束本机控制器并记录暂停。wenjie 不在本任务范围内。

## 取数效率对照

暂停前 `performance/l2_stage.json` 的 2026 年样本为 92 天；重新计算得 business call 中位数 38.701 秒、p10 33.889 秒、p90 44.918 秒。用户给定对照为 38.8/33.9/44.5 秒，后续报告同时列明给定值与本次复核值，并说明统计口径。本次 24 天的逐日 business call 和三张表的 query_count、first_row_seconds、elapsed_seconds 将在 L2 完成后汇总。

[启动记录](2026-10-09-grouped-calibration-24d-resume-evidence/launch.json)、[初始快照](2026-10-09-grouped-calibration-24d-resume-evidence/initial-snapshot.json)和 [SHA256SUMS](2026-10-09-grouped-calibration-24d-resume-evidence/SHA256SUMS)保存本次启动时的固定证据。
