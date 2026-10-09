# 深市分组定标：601 日计算启动记录

冻结的全部 601 个交易日已在 wangly 启动计算，范围为 2024-01-02 至 2026-06-30。服务器复用最终业务版本的两个金丝雀日，继续计算其余 599 天。启动证据记录的是运行中的状态，全期研究结果、封存和结果回传仍待完成。

金丝雀与 2026-08-31 归档的股票日数一致。2024-12-30 的序号日级中心为 19306.0，归档为 19306.5；其余已核对的时间、序号日级中心一致。这是两天的核对结果，全期差异将在完整面板上另行统计。

## 版本、进程与执行顺序

| 项目 | 已核对状态 |
|---|---|
| 科学计算版本 | `01c7e85b812f94605ccfca32a641f56ad6354008` |
| wangly 检出 | `/home/wangly/src/sirui-quant-research`；`main`；同业务版本；工作区清洁 |
| L2 launcher PID | `1877392`；guard PID `1877415`；L2 主进程 PID `1877451` |
| L2 guard scope | `guard-gc-remaining-01c7e85b-341c8c3c.scope`；已观察到 active/running |
| 本机流程控制器 | PID `49852`；发布版本 `1672bca331793714d4181676989a0baf2f70936a` |
| 本地与 GitHub | 业务版本、控制器及其检查已提交、推送并核对远端 SHA；本记录与启动证据另作一项提交 |
| wenjie | 只读核对为 `a562d49aeb2df255e193274ab29e4f5040c743bb`、`main`、工作区清洁；本任务未更新该账户 |

控制器在本机运行，每 40 秒通过短 SSH 读取 PID、CPU/RSS、日志、进度和可用的 guard 证据。服务器检出保留已通过金丝雀的业务版本，避免改变正在运行的依赖。控制器的发布版本与科学计算版本分别记录。

执行顺序为：601 天 L2 完成并通过回执、配置、计数与 guard 检查 → 前台 SSH 执行全部 t−1 米筐取数 → 核对返回日期及文件哈希 → 生成并检查全期面板 → guard 下执行全期分析。任何必要检查失败时，控制器停止后续启动并保存错误，不自动重试取数或调整日期、股票、方案和科学参数。分析结束后还须完成证据封存、回传与研究报告。

米筐授权由现有取数脚本从本机环境经 SSH 标准输入送入前台进程内存，不写入服务器环境文件或日志。后续衔接需要本机保持开机联网；L2 在服务器独立后台运行。

## 验证、预算与默认值

科学计算代码的 28 项相关测试已经通过；控制器另有 10 项检查通过，覆盖非零退出、错误版本、资源合同、OOM、错误 t−1、缺失 API 以及不完整分析回执。已用实际运行中的 L2 进程核对 SSH 监控和配置哈希读取。

研究者授权的阶段预算为 L2 9.015 小时、米筐 2 小时、分析 5 小时。对应机械外推分别为 5.272、1.780、4.771 小时，合计约 11.82 小时；米筐按初始化一次加逐日均值计算，分析将受 60,000 条训练上限约束的拟合单独计一次。这些数值是外推，全期实测尚未产生。普通日 50 秒、极端日 90 秒和 80 GiB 的试算要求已通过。

L2 提取 worker 2、计算 worker 16、队列 32、每流 parser 8、物化日上限 2、候选保留 `none`；分析及拟合 worker 16，BLAS/OMP 各 1。重任务保持 100G guard、`heavy_task` 锁、7200 秒空闲 watchdog、30 秒检查间隔与 CPU 进展观察。面板使用已经冻结的日线和 accepted L1 快照。

L2 科学配置哈希为 `988702569319ced1fac915a32fe100272e02e753d0f21d9d36d9dc8ce1f03b23`，其 YAML 文件 SHA-256 为 `bc6884dddebe15531fa7fe51158aafb92c287e66231d41ef032bfe792234393b`。601 日分析配置文件 SHA-256 为 `7aaf8b6ed4471ebecd104b91792bd12f55f9613059387f5300a3c1fd81bcaa43`。配置对象的科学哈希与文件字节哈希分别验收。日期文件 SHA-256 为 `1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1`。

## 输出与证据

`RUN_ROOT=/home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z`

`SCRATCH_ROOT=/home/wangly/hdd-store/scratch/sirui/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z`

| 内容 | 路径 |
|---|---|
| L2 launcher 与日志 | `RUN_ROOT/launcher-remaining.sh`、`launcher-remaining.log` |
| L2 正式日志 | `RUN_ROOT/performance/remaining-formal.log` |
| 实时进度 | `RUN_ROOT/progress.json` |
| 逐日性能 | `RUN_ROOT/performance/l2_stage.json` |
| L2 最终 guard | `RUN_ROOT/guard_manifest.json`；本阶段完成后由 launcher 写入，验收时核对 phase/name |
| 授权与计时门 | `RUN_ROOT/performance/execution_authorization.json`、`timing_gate.json` |
| 全期面板与分析 guard | `RUN_ROOT/performance/panel-full-guard.json`、`analysis-full-guard.json`；相应阶段完成后生成 |
| 业务结果和运行配置 | `RUN_ROOT/RESULT.json`、`run_manifest.json` |
| 本机控制器状态 | `.artifacts/2026-10-09-full601-controller-state.json` |
| 本机控制器日志 | `.artifacts/2026-10-09-full601-controller.log`、`2026-10-09-full601-controller-error.log` |

[启动证据](2026-10-09-grouped-calibration-601d-launch-evidence/)保存授权、计时门、运行配置、launcher、本机控制器状态快照、检查日志和哈希。运行中进度以服务器 `progress.json` 和本机状态文件为准，证据目录中的 JSON 是固定快照。计时与科学一致性证据见[计时报告](2026-10-09-grouped-calibration-601d-timing-review.md)。

当前 RUN_ROOT 未封存，没有全期正式结果链接。输出、scratch 和任务字节码缓存继续保留，不清理，也不跨账户同步结果。
