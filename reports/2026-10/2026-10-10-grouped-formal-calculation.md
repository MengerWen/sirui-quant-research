# 深市全期结构定标与就绪试算

执行账户：wangly。授权日期：2026-10-10。

## 范围与运行合同

601 日结构观测采集、F40 跨日阶段、七组结构参数重估、正式 v2 参数发布，随后计算 2026-04-22 与 2026-01-13 两个就绪试算日。研究者已确认，本任务止于两日就绪试算。

采用最佳实测业务来源 `702325e9a8fae6a8762ddc8ac31149324d68742f`。采集、发布、F40 及对应测试的八个相关文件与该来源逐文件一致；正式计算通过新的 main 提交分发。日采集使用 14 个计算进程、单日期调度、单解析线程、28 项队列；F40 使用 12 个共享进程，anchor 日期顺序，其余阶段最多两日并行。

日期范围为 2024-01-02 至 2026-06-30，共 601 个交易日；日期文件 SHA-256 为 `1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1`。股票日参数表 manifest SHA-256 为 `ee9d01e99e606e946c00f28e7bceef98a4efcee300ccfd3367310017b512d6f7`；参数包 SHA-256 为 `34a71f477c1087471dab61c972866c359a3139c138033178f32e1f75b91ffcf5`。

六组依赖核尺度的结构参数及 f85 在 601 日上重估，z12、λ_RV 沿用经哈希验证的 R19 参数。就绪试算的差异同时包含新核、六组结构参数和 f85 的变化。

研究者明确授权全期计算，因此不再由既有 15 小时外推关卡阻止启动。账户限制保持 16 核、100G guard、heavy_task 锁、600 秒看门狗和默认交易窗口冻结。每个日期只尝试一次，失败退出并保留证据。进度在当前聊天内每隔二十分钟检查，不创建定时监控、heartbeat 或 automation。

## 启动前验证

80 项 Windows 回归通过，覆盖采集、发布、恢复、F40 事实归档和支持比较。相关代码与最佳实测来源一致，Git diff 格式检查通过。原有其他任务的未提交修改保持不变。

[启动脚本](2026-10-10-grouped-formal-calculation-evidence/launcher.sh) 顺序执行全期定标、v2 合同校验、两个就绪试算日；阶段失败时立即退出。结果、运行身份、guard、launcher 和调度证据保留在服务器，原始数据不回传。

Linux 同范围的 80 项回归通过。已核对本地依赖缓存的 7,884 个带 RECORD 哈希文件、参数表 manifest，以及两个试算日的报价证据。R19 输入文件 SHA-256 为 `d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc`，内容身份为 `40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27`。

## 运行状态

2026-10-10 21:24:10（北京时间）启动。业务 revision 为 `3efd51f8b62ad304a797ae20cb9ce2b84251228e`，launcher PID 为 `2906049`。启动后已核对 guard 与业务进程存活。

- 定标结果根目录：`/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/full-601d-20261010T1330Z/calibration`。
- 启动与资源证据：上述目录的父目录，含 `launcher.sh`、`launcher.log`、`launch_identity.json`、`guard_manifest.path`、`formal.log` 和 `preflight/`。
- 热目录：`/tmp/wangly-grouped-formal-full-601d-20261010T1330Z`，进度文件为 `progress/structural.json`。
- 就绪试算：`/home/wangly/hdd-store/outputs/sirui/published/old-factor-readiness-grouped-v1/full-601d-20261010T1330Z`。

本地代码已提交，GitHub main 已核验包含业务 revision，wangly 已同步且检出清洁，业务已启动。wenjie 本次只读核对为 main `3b29e0c6f6a7445ef555848344352b11b3c9b57d`；本任务使用 wangly。

2026-10-11 11:13:25（北京时间），601 日观测全部完整发布，最近完成日期为 2026-06-30。日采集从启动至累计清单完成耗时约 13 小时 49 分钟；日观测包累计 11,391,162,074 字节，此数不包含 F40 事实归档和其他运行证据。11:27 检查时已进入跨日初始化，尚未发布 F40 阶段结果。guard 峰值内存 33.98 GiB，scope 的 OOM、OOM kill、memory max 增量均为零，累计 CPU 配额节流为 17.576 毫秒。

F40 的 episode 和 anchor 阶段均已完成全部 601 日，阶段耗时分别为 775.04 秒和 14,447.03 秒。2026-10-11 15:35（北京时间）检查时，cost 已启动 44 个日期；进行中的阶段以已启动日期和股票进度记录，全部完成以阶段耗时回执确认。峰值内存仍为 33.98 GiB，没有 OOM 或内存超限。

检查时间、日期进度和 cgroup 证据保存在本地 `monitor-*.json` 中。当前仍需完成 F40 后续阶段、结构参数合并及两日就绪试算。

完整计算结果、耗时及峰值内存以最终验收为准。
