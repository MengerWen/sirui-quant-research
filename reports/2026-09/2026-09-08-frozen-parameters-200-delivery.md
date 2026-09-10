# 2026-09-08 正式200日定标交付

2026-09-09 存储清理更新：已删除 268.49 GB 冗余结果及临时分片，R16 的完整成果和已验收参数来源保留。R12–R15、R17 不再是完整结果目录，R17 部分副本已清除。S3FS 写入复测通过，计算和心跳未恢复。续算前先阅读 [清理记录及当前来源](2026-09-09-calibration-storage-cleanup.md)。下文的运行路径和复制进度按各自记录时间理解。

当前状态：200 日采集、episode 门、搜索门和成本尺度已完成，一次匹配已有 79 日完整 receipt。R16 在重票匹配时触及 100 GiB 上限，由 guard 停止，无 OOM。R17 准备阶段遇到存储写入故障，匹配改动尚无真实运行结果。2026-09-09 已按用户要求暂停心跳 `200`，没有自动恢复任务；正式参数冻结和验收未完成。见 [阻塞诊断](2026-09-09-calibration-blockers-analysis.md)。

2026-09-09 07:10 检查：R17 准备与 launcher 已退出，输出 S3FS 写入实测返回 I/O error，正式业务未启动。当前等待存储恢复后重新核验部分复制文件，详见 [存储故障记录](2026-09-09-r17-storage-incident.md)。

当前部分准备目录为 `/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-43fb858-r17`，已部署 revision 为 `43fb8581084683c596ba0a90160ee2c770c5488e`。准备 PID 2640456 和 launcher PID 2647725 均已退出，正式业务未启动，不存在等待自动续算的存活 launcher。F40 配置为 4 个 worker、单日并发 1，100 GiB 上限不变。下文 R14 路径及启动身份保留为来源记录。

## 人工授权与范围

用户于2026-09-08明确授权：

> 完成了当前这轮优化（第7轮）之后就可以暂停了，不强制要求一定要把运行时间缩短到60s内，当前速度我已经能够接受了。现在请接续 […] 的任务，完成所有200天的定标任务

收到授权时r09已在部署启动流程中，完成该轮及全量业务差分后停止性能迭代。业务正确性、数学合同、输入范围、100G guard和全部正式验收要求继续适用。60秒门槛未通过，按本次人工授权不再作为200日运行前置条件；不存在“连续两次60秒通过”的记录。

本次交付包括完整授权200日支持、F40 episode门→搜索门→成本尺度→一次匹配→链长尺度、一次正式九组参数汇总、runtime_parameters.json及参数合规验收。通用六参数、F85、Z12沿用已验收来源。正常因子计算只加载冻结参数。全时期完整因子计算及300秒验收仍未授权执行。

## 业务基线与复用

正式采集采用用户明确选择的r07计算实现，基线revision为`cb2b22ace536f6a3dd6cc1ed1e0a9367b2e91b8b`，完整wall为97.612607346秒；guard退出0，17批13,987,883行支持值和权重与r01逐位一致，F40事实归档一致，无OOM、孤儿或存活子进程。各轮实测与局限见单日台账。

以此业务实现推进200日；后续仅补齐逐日子进程、发布、F40各完整依赖阶段、正式汇总与runtime发布的单调时钟遥测。阶段wall包含该阶段实际读取、缓存准备、归约和输出；并行日级累计时间单独统计，不与wall相加。

已验证并复用2024-01-03、2024-01-08（封存R12）和2026-04-22（r07）。启动前重新验证依赖身份与输入universe，复制结果数据到新RUN_ROOT并逐文件比较SHA256，保留原receipt、来源revision和完整事实。按日期计入一次，实际补算197日；其余同日基准包保留作等价证据。

固定授权清单SHA256：`1ec2a1bfb58b51d02d8b3a707dad761ff56c505201bd85d9abec5f7a0b0cbf39`。

六参数文件SHA256：`821ff7f2424f1bdaa52e7d4ffa3e75f8fff0dfe8b88c9034a898691a580791cd`。

F85/Z12来源的r29数值revision：`f983496e0f60ae4045495ee386692ae54a0fae06`。实现优化通过等价验证，不改变上述已验收支持来源。

## 执行和验收

业务revision：`fea499443a86af51281226f5f8e1fc585c338690`。启动时本地HEAD、origin/main和服务器HEAD一致。r07代码身份差异仅含两个调度入口的计时，证据为RUN_ROOT内的`r07_code_identity.json`和`r07_timing_diff.patch`；80项采集与回放回归通过，另26项调度、F40及绑定回归通过。

RUN_ROOT：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-fea4994-r14`。

scratch：`/home/wenjie/hdd-store/scratch/sirui/frozen-parameters-200-fea4994-r14`。launcher PID为1833819。任务内JIT目录为`/tmp/sirui-frozen-parameters-200-fea4994-r14/numba`。

人工授权保存在`approval.json`，三日复制及依赖核验保存在`reuse_validation.json`。正式progress、launcher/formal日志、guard、result及验收文件均写入RUN_ROOT。R13仅为未启动的准备目录，其状态明确记录为`not_launched`。

新建正式RUN_ROOT和scratch，100G/heavy_task/watchdog600秒/check30秒/真实progress/CPU progress；16核配额及现有worker、parser、队列配置保持。正式任务使用启动时为空的独立NUMBA_CACHE_DIR，随后同一200日任务的子进程可以复用该任务内编译缓存；全部实际编译和缓存读取均在业务计时内。OS及数据库缓存不可控。

所有源码修改、测试、commit和push在本地完成。部署前验证认证、checkout clean及上一轮进程退出，再fetch/switch main/pull --ff-only并检查精确revision。运行期间不部署，不修改正在使用的代码，不启动第二个重任务。

用户后续明确要求每半小时监控一次，已创建当前任务的30分钟心跳，ID为`200`；任务完成后继续验收，交付完成后暂停心跳。服务器guard的watchdog仍按30秒检查，未修改。2026-09-08 18:37（北京时间）检查已发布12/200日，其中3日复用、9日新算，正在采集2024-02-26，重试数为0。该状态只是运行进度，不能替代最终验收。

完成后核验200日覆盖、支持及权重、各阶段依赖、runtime注册规格和股票尺度回退、guard资源和进程退出、scratch及SHA256。只有正式验收通过后才更新formal-results的易读符号链接。当前没有新增未经批准的业务默认值。
