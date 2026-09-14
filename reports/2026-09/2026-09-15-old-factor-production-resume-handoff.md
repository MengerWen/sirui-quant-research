# 旧因子正式生产恢复交接

## 结论

历史 219 个完成日期的迁移、完整审计、紧凑保留和清理后验收已通过。正式生产已在服务器提交 `ac61ff47d5804f627b1e500d667ad394c46dfc2d` 上恢复，冻结配置为 8 个计算进程、每进程 1 个原生线程、8 核 CPU 配额、110 GB 内存硬上限和 swap 0。计算中间文件位于本次运行独占的 `/tmp` 目录，正式面板、L2 可用性、紧凑统计、提交和释放收据位于原 S3FS 生产根。

有限监控已经确认三个连续新交易日完整闭合，第四个交易日进入真实股票级计算。交接后后台继续运行，没有创建 Codex heartbeat、定时任务或其他自动监控。标签、IC、Rank IC 和模型计算尚未启动。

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

两日均无 swap、OOM 或 memory.max 事件。300 秒是性能目标，不是正确性停止线；普通日未达到 300 秒，因此不能写成性能门通过。压力日业务计算提交为 `b5627d7d`，此后到生产提交 `ac61ff47` 的改动限于恢复、验收、控制面和测试，正式因子计算逻辑不变。

## 当前后台任务

- 输出根：`/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02`
- 控制目录：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-8x1-110gb-r03`
- controller PID：`690654`；guard PID：`690833`；业务 PID：`691003`
- controller 日志：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-8x1-110gb-r03-controller.log`
- 业务日志：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-8x1-110gb-r03/business.log`
- 状态：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-8x1-110gb-r03/status.json`
- guard 指针：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-8x1-110gb-r03/business_guard.path`；完整 guard 清单在业务最终退出后生成。
- 锁：`/home/wenjie/src/sirui-quant-research/.local-output/scratch/locks/heavy_task.lock`

实际参数为提取、计算、发布和日内审计各 8 个 worker，队列深度 24，原生线程 1，物化日期上限 1，计算估算预算 80 GiB，每输入行估算 20,000 字节，输出策略 `production_compact_v1`。scratch、local-hot、spool、audit-retention-outbox、Numba、进度和遥测运行目录均在 `/tmp/sirui-old-factor-resume-production-resume-8x1-110gb-r03/`；正式结果使用 `/home/wenjie/hdd-store` 的 `fuse.s3fs` 挂载和对象前缀 `quota/wenjie`。

封存时 cgroup 的 `memory.peak` 为 39,959,666,688 字节，`memory.max` 为 109,999,996,928 字节，swap 上限为 0；`max`、`oom`、`oom_kill` 和 `oom_group_kill` 计数均为 0。CPU 配额为 `800000 100000`。

## 新日期验收

| 日期 | 面板行数 | 可用股票 | 无证据股票 | 正式因子列 | 全订单校验 | 紧凑文件 | 面板 SHA-256 |
| --- | ---: | ---: | ---: | ---: | --- | ---: | --- |
| 2024-11-29 | 2,843 | 2,838 | 5 | 288 | 通过 | 21 | `56c15c15f3dc318b14b303f6f9549c4ee538035a07a97bf8e9d25420e970db6b` |
| 2024-12-02 | 2,843 | 2,836 | 7 | 288 | 通过 | 21 | `bbd6f8ba522321f6ea1fac921c196733af99f442406f5d70056abe0cf50eef54` |
| 2024-12-03 | 2,843 | 2,836 | 7 | 288 | 通过 | 21 | `0ba0ae1df696899a905d62eadad4c88bb30ee9262fbfafcf4d03e7c6e83675fb` |

三日 retention schema 均为 `raw-bank-verified-daily-retention-v2`，`verification_workers=8`，面板实读哈希与收据一致，完整遥测已释放，`publication_pending=false`。2024-11-29 的明细释放回执为 257 个文件、1,378,446,059 字节，完整遥测释放 133,778,179 字节；2024-12-02 分别为 257 个文件、1,544,627,836 字节和 134,287,477 字节；2024-12-03 分别为 257 个文件、1,479,303,718 字节和 133,166,803 字节。

2024-11-29 另有一个 2026-09-13 中断留下、未被正式 retention 引用的 S3FS generation `4c478553088f`。其 256 个文件逐一与当前完整审计组件哈希匹配后删除，共释放 1,276,175,762 字节；目标已确认不存在。删除回执为 `/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/control-wenjie/production-resume-8x1-110gb-r03/orphan-generation-release-2024-11-29.json`，SHA-256 为 `20f7f09418f7abb1fd9912af8b794b0ce24af033f33a96e8efecec4f655dfea8`。

封存时共有 222 个日级释放回执，即原 219 日加三个新日。最新完整日为 `2024-12-03`；`2024-12-04` 已有 26 只股票完成，属于正在处理日，不能计入完成数。

## 封存和接续

权威封存文件：

- 本地控制副本：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-8x1-110gb-r03/production-resume-handoff-20260915-r02.json`
- S3FS 副本：`/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/control-wenjie/production-resume-8x1-110gb-r03/production-resume-handoff-20260915-r02.json`
- 两份回读一致，SHA-256 为 `4edeca1ba5e88b0b6ec358f16a03ba50aeea5a9f90d167a4b8ecd253b5c4cae6`。
- `latest-production-resume-handoff.json` 是指向上述封存的可校验指针，SHA-256 为 `0880da9f19cf58efe434a7556c998795a011b81fffb693471f76a05df3ac0a89`。

手工检查：

```bash
ps -p 690654,690833,691003 -o pid,ppid,stat,lstart,etime,cmd
tail -n 80 /home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-8x1-110gb-r03/business.log
cat /home/wenjie/.cache/sirui-f40/history-recovery-20260913/production-resume-8x1-110gb-r03/status.json
```

用户发现全期业务完成或中断后，应先核对实际退出码、最终 guard 清单、最终状态、601 个正式日提交和释放回执，再进入全期因子验收或断点排障。进程消失、旧状态仍写 `running` 或单个面板存在都不能单独证明完成。后续标签、IC、Rank IC 和模型任务须在全期因子验收通过后另行启动。
