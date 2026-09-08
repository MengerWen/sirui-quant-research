# F40 归档缓存与正式定标续算

F40 事实和 episode 归档在完成哈希、解包或内容验证后，同步文件并通过 `POSIX_FADV_DONTNEED` 释放该文件的页缓存。归档仍持久保存，后续阶段完整读取并验证哈希。没有该接口的平台保持普通文件读取；Linux 上同步或缓存释放报错会使任务明确失败。

这项修改只管理已读归档的内存驻留，不改变 r07 数值实现、事实字节、候选、支持权重、分位数、匹配、依赖身份或原始 receipt。100 GiB 上限及 guard 的资源停止规则保持。

## 运行证据

R14：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-fea4994-r14`，业务 revision 为 `fea499443a86af51281226f5f8e1fc585c338690`。

2026-09-09 01:39:20（北京时间），guard 因 `memory_max_guard_cleanup` 停止任务。guard 返回 4，业务状态 137；验收构建器未执行，launcher 的 `acceptance_exit=99` 为未执行标记。没有 OOM，scope 的 `max` 事件增加 3，退出后 scope 为空。guard 实测 wall 为 25952.72510656342 秒，外层 wall 为 25953.841614323 秒，内存峰值为 107373121536 字节。

停止前的分项快照显示匿名内存 5176094720 字节，文件缓存 97660555264 字节，其中 inactive 文件缓存 92534116352 字节。停止后发现三个 F40 临时目录共 628906778 字节；它们不足以解释累计内存。依据为 R14 下 `monitoring/stage-memory-20260908T1724Z.json`、`guard_manifest.json` 和 `monitoring/failure-inventory-20260909.json`。

已完成 200 日采集（197 日新算、3 日复用）、200 日 episode 支持、200 日搜索门支持、61 日成本支持。单日采集与发布累计 17304.715458026156 秒，中位数 71.19507979229093 秒；episode 阶段 60.68153318762779 秒，搜索门阶段 7437.098902646452 秒。成本尺度、一次匹配、参数发布及正式验收仍未完成。

R14 封存时的 `evidence/hash_validation.txt` 共 4205 项，全部为 OK。续算目录复制结果数据并逐文件核对原 SHA256 清单，再由正式 resume 校验数学、参数依赖及输入身份。完整日包和已验证阶段保留原 receipt；未完成成本日重新计算，已经完整的成本日按 receipt 复用。

## 本地验证

归档读写回归覆盖事实字节保持、归档哈希、读完后的缓存释放调用、篡改拒绝和一次匹配阶段复用。新增回归在修复前因未释放缓存失败。修复后 F40、复用及 selected-date 调度共 19 项通过，使用本地 Python 3.13 和与服务器一致的 pandas 2.3.3。

Windows 回归校验 POSIX 调用的时序和文件内容，不能证明服务器内核实际回收量。缓存驻留的实际改善必须以续算 cgroup 资源记录和最终 guard 结果确认。

## 续算目录与状态

R15：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-bfc6aef-r15`；scratch 为 `/home/wenjie/hdd-store/scratch/sirui/frozen-parameters-200-bfc6aef-r15`，JIT 为 `/tmp/sirui-frozen-parameters-200-bfc6aef-r15/numba`。

部署业务 revision 为 `bfc6aef10368350e78471dcd7d2412e0c9a7f068`，部署时本地 HEAD、origin/main 和服务器 HEAD 一致。已确认 GitHub 认证、checkout clean、旧任务及其他 guard 退出。相对 R14 的源码变化仅为 F40 归档缓存处理，其他后续提交为报告和其他任务结果材料，不影响数值路径。

launcher PID 为 1531138，准备进程 PID 为 1522142。准备阶段复制并核验 3975 个结果文件，共 104729377787 字节；2026-09-09 02:06 检查已复制约 11.77 GB。launcher 等待 `reuse_copy_validation.json` 成功后再运行正式入口，等待上限 7200 秒。此时业务尚未开始，不把复制进度计为新增采集。

`prepare.sh`、`prepare.log`、`prepare_progress.json`、`reuse_copy_records.jsonl` 和 `reuse_copy_validation.json` 保存复制证据；launcher、业务日志、progress、guard、result 和最终验收均保存在 R15。R14 的原始封存清单保持，另用 `evidence/handoff_SHA256SUMS` 封存补充交接材料，6 项回验通过。

30 分钟心跳 ID `200` 已切换至 R15，并识别结果准备、正式续算和最终验收三个状态。准备失败或业务失败时保留证据并处理，不重复启动任务。

仍按用户授权的 200 日范围完成定标，60 秒前置门槛已由用户豁免。未增加业务默认值；不运行全时期完整因子计算。
