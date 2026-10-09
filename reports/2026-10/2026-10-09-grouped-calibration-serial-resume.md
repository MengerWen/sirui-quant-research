# 601 日分组定标预检：串行恢复运行

北京时间 2026-10-09 10:28:14 的检查确认，wangly 已恢复计算，完成日期从暂停时的 **180/601** 增至 **183/601**。本次按“全部 L2 验收 → 米筐全量取数 → 面板 → 全期分析”依次执行；当前阶段为 L2。完整分析、最终封存与结果报告仍待后续阶段完成。

## 执行版本与科学版本

| 项目 | 已核对状态 |
|---|---|
| 已验收科学版本 | `01c7e85b812f94605ccfca32a641f56ad6354008` |
| 执行程序版本 | `53bb0b4099eeeb38d901a65918e597dd504047df`，本地提交并推送完成 |
| wangly 检出 | `/home/wangly/src/sirui-quant-research`，`main`，执行程序版本，工作区清洁 |
| 科学源码一致性 | 13 个源码、配置及基线文件/目录的 Git 对象逐项相等 |
| wenjie 检出 | `main`、`a562d49aeb2df255e193274ab29e4f5040c743bb`、工作区清洁；本次只更新 wangly |

执行程序增加完成日期验收与跳过逻辑，并把执行检出和科学版本分别记录。核对范围包括 L2 引擎、algobench/lowlat/snapshot 源码、全部 algobench 配置、日线面板、米筐取数、分析、guard、服务器环境入口及归档基线。科学文件或目录的 Git 对象变化时，程序拒绝使用原科学版本继续计算。[源码身份核对](2026-10-09-grouped-calibration-serial-resume-evidence/execution-identity.json)

## 日期恢复与保存位置

完成日期复用前，核对日期、科学版本、配置身份、候选保留策略、回执 SHA-256 和两份汇总 Parquet 的 SHA-256。180 天均已通过核验；恢复后再次比较，暂停前 180 条计时记录与当前记录逐项相等。[日期验收](2026-10-09-grouped-calibration-serial-resume-evidence/resume-validation.json)、[恢复运行观察](2026-10-09-grouped-calibration-serial-resume-evidence/resume-observation.json)

未完成的 2024-09-26 在本任务的新热目录内重算。原临时目录及暂停材料保留，完成日期的持久结果继续复用。

- 结果根：`/home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z`
- 持久 scratch：`/home/wangly/hdd-store/scratch/sirui/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z`
- 当前热目录：`/tmp/wangly-gc-serial-resume-20261009T022624Z-hot/aa8c2f051c51e3016b46a4d7`
- 原临时目录：`/tmp/sirui-open5m-kernel-calibration/aa8c2f051c51e3016b46a4d7`
- 恢复快照：结果根下 `performance/serial-resume-20261009T022624Z/`

恢复授权、热目录用途和原临时目录均记入运行清单。暂停回执、已有计时、日志与 guard 材料按哈希保存，热目录和持久 scratch 继续作为恢复材料保留。[暂停回执](2026-10-09-grouped-calibration-serial-resume-evidence/PAUSED-before-resume.json)、[恢复授权](2026-10-09-grouped-calibration-serial-resume-evidence/RESUMED.json)、[运行清单快照](2026-10-09-grouped-calibration-serial-resume-evidence/run-manifest-at-resume.json)

## 串行接续与资源

本地接续控制器 PID 为 **10616**，服务器 launcher PID 为 **2649718**。控制器等待本次 L2 guard 成功退出，再核验完整 601 日回执、计数、唯一键和冻结输入；随后前台米筐进程初始化一次并查询全部 601 个 t−1。取数验收通过后，面板和分析依次在 `heavy_task` guard 下执行。[启动记录](2026-10-09-grouped-calibration-serial-resume-evidence/launch.json)、[控制器状态快照](2026-10-09-grouped-calibration-serial-resume-evidence/controller-state-at-resume.json)

| 参数 | 沿用值 |
|---|---:|
| 提取 worker / 计算 worker | 2 / 16 |
| 计算队列深度 / parser threads | 32 / 8 |
| 同时物化日期上限 | 2 |
| 账户 CPU 配额 | 16 核 |
| guard 内存上限 | 100G |
| watchdog 超时 / 检查间隔 | 7200 / 30 秒 |
| 本地接续检查间隔 | 40 秒 |

阶段串行执行；单阶段内部继续使用已验收的并行参数。日期范围、科学配置、候选门、训练样本上限及分组和评价定义沿用原值。既有授权计时预算为 L2 32,454 秒、米筐 7,200 秒、分析 18,000 秒，属于计时验收依据。

10:28:14 的 scope 内存峰值为 9,609,461,760 字节，约 8.95 GiB；观察到的 `oom`、`oom_kill`、`high`、`max` 均为 0。该观察只代表恢复运行初期。[资源与进度快照](2026-10-09-grouped-calibration-serial-resume-evidence/resume-observation.json)

## 验证与交付状态

Windows 隔离测试入口完成 **18 项测试**，覆盖已完成日期复用、原计时保留、回执/结果/配置损坏阻断、科学源码身份核对、guard 与米筐日期验收，以及 L2 guard 失败时阻止米筐启动。[测试退出证据](2026-10-09-grouped-calibration-serial-resume-evidence/tests-result.json)、[测试日志](2026-10-09-grouped-calibration-serial-resume-evidence/tests.log)

此目录保存固定的恢复运行快照，并以 [SHA256SUMS](2026-10-09-grouped-calibration-serial-resume-evidence/SHA256SUMS) 核对完整性。实际 `RUN_ROOT` 仍在写入，完整计算、最终验收、封存、正式结果索引和全期结果报告尚未完成。
