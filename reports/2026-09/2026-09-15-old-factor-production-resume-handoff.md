# 旧因子正式生产恢复交接

当前运行与配置验收入口：[固定 16 路生产计算验收](2026-09-15-fixed-sixteen-worker-production-acceptance.md)。当前控制目录为 `production-resume-fixed16-r08`，服务器业务提交为 `00fb79be38cd68adb6abfbae1335d045583a0653`。下文保留 r03 封存时的运行与验收证据。

## 结论

历史 219 个完成日期的迁移、完整审计、紧凑保留和清理后验收已通过。正式生产已在服务器提交 `2626f415aeff98053623e0eafa01d6c87917e36f` 上恢复，配置为一个跨日期复用的持久化计算池，最多 16 个计算进程、每进程 1 个原生线程、16 核 CPU 配额、110 GB 内存硬上限和 swap 0。计算从 8 路逐步爬升到 16 路，实际内存达到 88 GiB 时停止新派发，回落到 80 GiB 后恢复。计算中间文件位于本次运行独占的 `/tmp` 目录，正式面板、L2 可用性、紧凑统计、提交和释放收据位于原 S3FS 生产根。

有限监控已经确认 `2025-01-08`、`2025-01-09`、`2025-01-10`、`2025-01-13` 连续四个交易日完整闭合，`2025-01-14` 的股票级计算已经完成并等待日终回执。本次封存时共有 250/601 个交易日正式完成，剩余 351 日。交接后后台继续运行，没有创建 Codex heartbeat、定时任务或其他自动监控。标签、IC、Rank IC 和模型计算尚未启动。

## 清理后验收

- 原 219 日全部为 v2 retention、完整订单验证和保护文件复核通过；134 日由旧收据迁移，85 日执行完整明细审计。
- 219 份面板保护集合共 1,894,213,469 字节，逻辑 SHA-256 为 `e28af81da9f54303ec1a60885b1c7746bd7cb6292bc4cb2d6b1958fe136d185c`；L2 保护文件共 4,465,737 字节。
- retention 集合 SHA-256 为 `19670d0d8f89e4f0cd123a79b7e62eb7d738eecb5a6fa15e53763df7dff4eb86`；原运行身份 SHA-256 为 `127594d97ba967278bf6419737eccf553237194d83a31a84e57f6006d0359915`。
- 共释放订单明细 103,150,622,228 字节、完整遥测 28,752,702,122 字节、兼容因子块 1,575,080,447 字节，直接对象检查无残留。
- 清理验收文件为 `/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/control-wenjie/storage-cleanup-acceptance-20260915-r01/acceptance.json`，SHA-256 为 `a2a79d8304e58ce396ece408a4f34820acda70531871f444c3f6d9f80d5ff0a6`。4096 字节对象写入、回读和删除探针通过。

详细清理结果见 [清理验收报告](2026-09-15-old-factor-cleanup-acceptance.md)。

## 启动前验证

Windows 相关回归 43 项通过；Linux 在 8 核、110 GB guard 下同样 43 项通过。Linux guard 证据为 `/tmp/sirui-old-factor-20260915-final-linux-r04/guard-evidence/algobench/reports/guard/old-factor-final-linux-r04_20260914T192654Z_211f34e6a05d40648eeb2c64078f4861.json`。

两个完整股票全集验证日均通过业务正确性、正式发布、紧凑审计和释放：

| 日期 | 类型 | 完整业务耗时 | 内存峰值 | 因子面板 SHA-256 |
| --- | --- | ---: | ---: | --- |
| 2026-04-22 | 普通日 | 602.452255 秒 | 28,556,488,704 字节 | `0ebebc3c40cc32fc0ba1ff16858436eb7ff40ac3ec522f35f107f20ca6584883` |
| 2026-01-13 | 压力日 | 1,095.268740 秒 | 67,893,080,064 字节 | `1f351d0ca0b0de3ca0970cf707fb8dd689cc7c15360c0ad82e5d92744c98e0c6` |

两日均无 swap、OOM 或 memory.max 事件。300 秒是性能目标，不是正确性停止线；普通日未达到 300 秒，因此不能写成性能门通过。压力日业务计算提交为 `b5627d7d`；当前提交在冻结公式与 R19 参数不变的前提下调整了恢复、跨日期调度、资源保护、验收和控制面。

跨日期调度和资源保护的 Windows 组合回归为 68 项通过；日终 CPU 预留收紧后的两个相关测试文件为 29 项通过，Linux 精确参数与恢复身份测试为 2 项通过。正式运行中，纯计算段 15 秒有效 CPU 为 15.950–15.980 核，30 秒样本为 15.865 核。日终回调与次日计算重叠时，将固定预留从 8 个 CPU token 收紧到 1 个后，30 秒有效 CPU 从 8.621 核提高到 14.242–15.102 核；封存时精确 cgroup 峰值内存为 47,420,715,008 字节，`high`、`max`、`oom` 和 `oom_kill` 均为 0。

## 当前后台任务

- 输出根：`/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02`
- 控制目录：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-adaptive16-r07`
- controller PID：`329363`；guard PID：`331339`；业务 PID：`331347`；forkserver PID：`357604`
- controller 日志：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-adaptive16-r07-controller.log`
- 业务日志：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-adaptive16-r07/business.log`
- 状态：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-adaptive16-r07/production_status.json`
- guard 指针：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-adaptive16-r07/business_guard.path`；完整 guard 清单在业务最终退出后生成。
- 锁：`/home/wenjie/src/sirui-quant-research/.local-output/scratch/locks/heavy_task.lock`

实际参数为提取 8、计算上限 16、发布 8、日内审计 8，计算队列深度 24，初始计算并发 8，原生线程 1，物化日期上限 2，下一日有界预取深度 2，日终回调 CPU 预留 1，计算估算预算 80 GiB，每输入行估算 20,000 字节，实际内存暂停/恢复水位 88/80 GiB，输出策略 `production_compact_v1`。scratch、local-hot、spool、audit-retention-outbox、Numba、进度和遥测运行目录均在 `/tmp/sirui-old-factor-resume-production-resume-adaptive16-r07/`；正式结果使用 `/home/wenjie/hdd-store` 的 `fuse.s3fs` 挂载和对象前缀 `quota/wenjie`。

封存时精确 cgroup 的 `memory.peak` 为 47,420,715,008 字节，`memory.max` 为 109,999,996,928 字节，swap 上限为 0；`high`、`max`、`oom`、`oom_kill` 和 `oom_group_kill` 计数均为 0。CPU 配额为 `1600000 100000`。

## 新日期验收

| 日期 | 面板行数 | 可用股票 | 无证据股票 | 正式因子列 | 全订单校验 | 紧凑文件 | 面板 SHA-256 |
| --- | ---: | ---: | ---: | ---: | --- | ---: | --- |
| 2024-11-29 | 2,843 | 2,838 | 5 | 288 | 通过 | 21 | `56c15c15f3dc318b14b303f6f9549c4ee538035a07a97bf8e9d25420e970db6b` |
| 2024-12-02 | 2,843 | 2,836 | 7 | 288 | 通过 | 21 | `bbd6f8ba522321f6ea1fac921c196733af99f442406f5d70056abe0cf50eef54` |
| 2024-12-03 | 2,843 | 2,836 | 7 | 288 | 通过 | 21 | `0ba0ae1df696899a905d62eadad4c88bb30ee9262fbfafcf4d03e7c6e83675fb` |
| 2025-01-08 | 2,849 | 2,839 | 10 | 288 | 通过 | 21 | `e2b1a72aa756be8a4db31d8a126975f889bcf199c4aadf1341506aa46c05e1b5` |
| 2025-01-09 | 2,849 | 2,840 | 9 | 288 | 通过 | 21 | `07ea5bd7623cbdc5e5b0e3f09cd465df96e2fdde8e49d3c5855e3a46370323eb` |
| 2025-01-10 | 2,850 | 2,840 | 10 | 288 | 通过 | 21 | `dfeb16516ac53c93fea0c4fd34b2d21240735bf001f6a91118713d5616f59eb1` |
| 2025-01-13 | 2,850 | 2,841 | 9 | 288 | 通过 | 21 | `f6429eca552e293ef5672ede4a6a430135a35b31089804fdbe68e0ff36b04a28` |

三日 retention schema 均为 `raw-bank-verified-daily-retention-v2`，`verification_workers=8`，面板实读哈希与收据一致，完整遥测已释放，`publication_pending=false`。2024-11-29 的明细释放回执为 257 个文件、1,378,446,059 字节，完整遥测释放 133,778,179 字节；2024-12-02 分别为 257 个文件、1,544,627,836 字节和 134,287,477 字节；2024-12-03 分别为 257 个文件、1,479,303,718 字节和 133,166,803 字节。

2024-11-29 另有一个 2026-09-13 中断留下、未被正式 retention 引用的 S3FS generation `4c478553088f`。其 256 个文件逐一与当前完整审计组件哈希匹配后删除，共释放 1,276,175,762 字节；目标已确认不存在。删除回执为 `/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/control-wenjie/production-resume-8x1-110gb-r03/orphan-generation-release-2024-11-29.json`，SHA-256 为 `20f7f09418f7abb1fd9912af8b794b0ce24af033f33a96e8efecec4f655dfea8`。

截至本次封存共有 250 个正式完成日，最新完整日为 `2025-01-13`。`2025-01-14` 的 2,843 个可用股票计算已经完成，但在日终回执出现前不计入完成数。

## 封存和接续

本次交接以本报告和以下机器可读封存为权威入口。后台任务继续运行，控制状态、业务日志和 guard 指针均在 ext4 持久化控制目录；大体量中间文件位于 `/tmp`，正式日结果和收据位于 S3FS。

- ext4 控制副本：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-adaptive16-r07/production-resume-handoff-20260915-r03.json`
- S3FS 副本：`/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/control-wenjie/production-resume-adaptive16-r07/production-resume-handoff-20260915-r03.json`
- 两份回读一致，SHA-256 为 `45c244fad720a54d16e093794f8d90d2b78f2433945cecb92fde956f5b47c0cb`。
- S3FS 最新指针：`/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/control-wenjie/latest-production-resume-handoff.json`，SHA-256 为 `ba65e2e5e8c7873bc18463563f7b3cd5c138e8988197c6107a0a1f6acfcf39f0`。

手工检查：

```bash
ps -p 329363,331339,331347,357604 -o pid,ppid,stat,lstart,etime,cmd
tail -n 80 /home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-adaptive16-r07/business.log
cat /home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-adaptive16-r07/production_status.json
```

用户发现全期业务完成或中断后，应先核对实际退出码、最终 guard 清单、最终状态、601 个正式日提交和释放回执，再进入全期因子验收或断点排障。进程消失、旧状态仍写 `running` 或单个面板存在都不能单独证明完成。后续标签、IC、Rank IC 和模型任务须在全期因子验收通过后另行启动。
