# 沪市因子续算暂停交接

## 最新暂停：2026-11-04 17:26，17:29收据复核

用户明确要求暂停当前运算并继续审视效率。执行会话 `01a1a57a-2eb9-7cd1-8a91-68079ee820c0` 已原地冻结 r25，停止其外层 guard 与唯一 r26 接续控制器；17:26和17:29两次独立2秒核对均确认CPU不增长。没有设置自动恢复，必须等用户再次明确恢复。第一次CPU稳定性断言未通过时，freeze和SIGSTOP已经执行；后续复核确认保持暂停，未解冻或重启。

| 当前对象 | 身份 | 已核对状态 |
| --- | --- | --- |
| 来源scope | `guard-sse683-bbo-compiled-last-side-tk25-5003a8bc.scope` | freeze=1、frozen=1 |
| 来源guard | PID2688803，start_ticks959197581 | T |
| 来源worker | PID2688850，start_ticks959197725 | 随scope冻结，构图亲和性0/1/2/3 |
| 唯一接续r26 | PID2697545，start_ticks959204190 | T，原阶段waiting_for_bbo_side |

当前来源控制根是 `takeover-01a19ff8/r25`，后续控制根是 `r26`。评分main仍为 `154e2b8fa949deb7b25ce78373b2e8dfc1c05ce6`，实际操作helper为 `94dde42f9367ea69445aa122e00cc85aec9500e7`，接续helper为 `16c77c2d119cbe93e2ad15cab7950d7392fcab1f`。直接工具会话分别为94183、76245；SSH和持久记录可独立接管，不依赖工具会话编号。

最后完整日志为14,606,829对、540,048,970图边、响应累计617.505秒。整个scope累计CPU997.487855秒，内存84,555,001,856字节、峰值84,588,011,520字节，当前scope max/OOM/OOM-kill均为0。未完成侧仍只有RAM副本；主机重启、进程退出或销毁scope会丢失该部分。保留的正式覆盖仍为682/683日、1,557,907股票日，唯一整日缺口2026-07-27。已有F40及三个完整BBO侧保持有效。

原生暂停收据：`/home/wenjie/.local/state/sirui/sse-latest-20261103-01a19eb6/execution-01a1a57a/user-pause-20261104T172903.json`；本地副本为[暂停收据](2026-11-04-sse-tail-execution-evidence/user-pause-1729.json)。[当前执行身份](2026-11-04-sse-tail-execution-evidence/paused-execution-state.json)、[执行计划](../../PLAN/2026-11-04-sse-tail-control-and-execution.md)同步记录暂停。

用户恢复后，先重新核对上述UID、tick、完整argv、scope及资源，不凭本表直接发信号。沿原暂停恢复顺序，在 `r25/last-side/` 保存真实operator-resume收据，保持scope冻结先恢复guard，确认冻结观察正常，再解冻scope，最后恢复r26。构图完成后，新helper会关闭事件worker并自动恢复原CPU集合，实际小股对照已验证。最终collection配方仍引用此前的暂停状态文件，执行前须把其中控制根由历史r24核对为当前r26，不按旧路径派发。

r23/r24已在17:08计划切换中退役，旧未签收RAM图已释放，不能恢复旧PID。其18,549,071对日志属于旧版本，不能算作本轮完成。旧CPU、峰值、退出及停止接口原件保留在本轮证据目录；原生三侧/F40已再次回读。当前版本虽在真实首批获得约2.7倍响应提速，正式运行仍主要使用约一核，重复候选展开与整体工期问题未解决，不将局部验收写成效率目标完成。

供后续效率复核的22,293,709字节派生首批夹具继续保留于服务器 `campaign4/tail-diagnostic-01a1a57a/first-batch.npz`；当前helper、JIT及冻结进程依赖均保留。Windows测试载荷位于 `D:/MG/_TaskRuntime/sirui/sse-tail-01a1a57a/`，任务暂停期间尚未清理，2026-11-09复查。没有新建定时监控、浏览器操作或子代理。

以下记录属于较早的暂停现场，不代表当前控制根或PID。

## 最新暂停：2026-11-04 15:02

本会话 `01a1a541-05b6-75c0-8302-5f9c4ba1bd85` 按用户授权于14:46原地恢复r23与r24，保留原RAM图，未重启或更换评分/操作版本。用户随后要求再次暂停，以继续详尽分析；15:02:31+08:00已确认同一scope冻结，guard3170903和接续3175736均为T，2秒CPU增量为0。未设置自动恢复，须等待用户再次明确继续。

完整覆盖仍为81/82个新增日、187386股票日，唯一缺口2026-07-27。最后已记录批次为18549071对、569340638图边；当前未签收侧仍仅在RAM中，主机重启、进程退出或销毁scope会丢失这部分进度。当前scope内存84871917568字节，新增max/OOM/OOM-kill为0。日志response_seconds=4727.74082650803包含在途批次内的人工冻结时间，不能直接当作纯计算耗时。

14:47:43对当前进程及线程实施了可回退的CPU亲和性调整，限定0/1/2/3，逻辑event_workers仍为16，原图、数值规则和参数不变。当前暂停现场保留该亲和性；恢复后的构图结束进入matching时，应恢复affinity.json所记全部原亲和性。此次未切换新代码，未产生整侧重启重算。

外部栈采样失败已由只读探针定位：kernel.yama.ptrace_scope=1，process_vm_readv读取已核实ELF中的PyRuntime地址返回EPERM；没有改变内核权限或调试策略。32MiB独立memfd的MADV_COLLAPSE探针返回EINVAL、全部页首字节保持1，没有修改生产映射或系统配置，探针内存已随进程退出释放。实际主耗时函数仍未闭合，不将内存页线索写成已确认根因。

新暂停收据服务器原件为 `takeover-01a19ff8/user-pause-20261104T150231-01a1a541.json`，优先于下文14:19暂停快照。四份原始证据及其完整字节SHA保存在 [本轮证据清单](2026-11-04-sse-tail-takeover-evidence/manifest.json)。当前评分main仍为154e2b8，r23操作版e8059a28、r24接续版16c77c2均保持原样。未创建定时监控、后台采样服务、工作树或测试环境；本地新增仅为1MiB预算内的小型正式证据，没有待清理的本轮测试载荷。


用户于 2026-11-04 要求暂停全部当前任务，稍后交给新会话继续。服务器在 **14:19:58 +08:00** 完成暂停核对；未设置自动恢复。新会话先等待用户明确要求继续，再进行恢复或新计算。

## 已保存的结果与缺口

- 因子库截止 **2026-10-30**；**2026-11-02 已移出队列，不计算**。已有结果保留。
- 历史 601 日、1,370,521 股票日保留；本轮新增已签收 **81/82 日、187,386 股票日**。新增中包含 7 月 13、14 日恢复的 4,614 股票日和正常队列 79 日的 182,772 股票日。
- 唯一缺失整日为 **2026-07-27，2,309 股票日**。当前瓶颈是该日 **688825，规格 1、S 侧、own-BBO**。最后日志为 11,841,395 对、510,620,517 条完整图边、响应累计 2,253.355 秒；冻结可能发生在下一批执行途中，这些数字是最后已记录批次。
- 688825 的完整 F40 与三个完整 BBO 侧已持久化，当前不完整侧保留在冻结进程内。**没有当前侧的持久化部分断点**；主机重启、进程退出或销毁 scope 会丢失这部分 RAM。已签收日、F40 和三个完整侧不受影响。
- 全部完成后的目标为 **683 日、340 列、1,560,216 股票日**。统一 collection、正式入口和全库最终报告尚未完成。

暂停原始收据：[user-pause.json](2026-11-04-sse-latest-factor-library-evidence/user-pause.json)。服务器原件：

```text
/home/wenjie/.local/state/sirui/sse-latest-20261103-01a19eb6/takeover-01a19ff8/user-pause-20261104/pause.json
```

## 暂停现场

| 对象 | 身份 | 暂停状态 |
|---|---|---|
| 来源 scope | guard-sse683-bbo-grid-last-side-tk23-dc0697a6.scope | cgroup.freeze=1，frozen=1；2 秒 CPU 增量为 0 |
| 来源外层 guard | PID 3170903，start_ticks 957915047 | SIGSTOP，State=T；watchdog 一并停止 |
| 来源计算 worker | PID 3170918，start_ticks 957915142 | 随整个 scope 冻结，RAM 保留 |
| 后续控制器 r24 | PID 3175736，start_ticks 957918879 | SIGSTOP，State=T；不会派发整股或整日 |

来源控制根为 `takeover-01a19ff8/r23`，后续控制根为 `takeover-01a19ff8/r24`。完整 argv、UID 和启动 tick 均在各自 `launch.json` 及暂停收据中。直接工具会话来源为 37362，后续控制器为 78138；新会话可以通过 SSH 和持久日志接管，不依赖这些工具会话编号。

本任务所有新 guard 的交易暂停选项为 `off`。本次为用户要求的人工暂停，不能记作交易窗口冻结。没有创建定时监控或自动恢复任务。冻结保留约 79 GiB 内存和原 heavy-task 锁，不能把它当作已释放容量。

## 恢复时先做的核对

1. 仅在用户明确要求继续后，通过 `sirui-server-wenjie` 核对上述 PID、UID、启动 tick、完整 argv、scope 冻结状态和内存仍在。不要根据旧 PID 数字直接发信号。
2. 核对当前账户和个人磁盘余量；不重新扫描全部已签收面板。保持 16 CPU、账户 128 GiB、正式 guard 100 GiB、swap 0；不要改账户或系统权限。
3. 为防人工暂停时间被计入 watchdog 空等，恢复前在 **r23/last-side/** 新建一个带真实时间、用户恢复授权及暂停收据引用的 `operator-resume-<timestamp>.json`。这是一次真实人工恢复记录，不是周期性假进度。该目录是现有 watchdog 的观察路径。
4. 保持来源 scope 冻结，先向已核对的 guard 3170903 发 SIGCONT，等待它进入冻结观察循环，确认 scope 仍 frozen=1、guard 存活。实际服务器 `run_guarded.py` 在每轮 watchdog 检查前调用 `set_frozen(_is_scope_frozen(scope))`；原始源码片段已随暂停证据保存。
5. 再执行 `systemctl --user thaw guard-sse683-bbo-grid-last-side-tk23-dc0697a6.scope` 并核对 frozen=0，最后向已核对的 r24 控制器 3175736 发 SIGCONT。不要另启动一套整股或整日控制器。
6. 确认新 CPU 活动、原日志继续和内存事件增量，记录人工暂停结束时间。若选择新的执行版本，先完成其必要验收并明确当前在途图的处置；不能把 RAM 现场当成可供新进程加载的恢复文件。

原始日志：`r23/guards/last-side.log`；完整检查：`r23/manual-checks/20261104T141106.json`。14:11 检查为约 1.32 个有效核、scope 84,817,498,112 字节、峰值 84,829,454,336 字节，r23 与账户新基线的 max/OOM/OOM-kill 增量均为 0。此前 r13 在 10:12 确实有一次 100 GiB 触顶，不得把整个任务写成零 OOM。

## 运行版本与已保存代码

- 服务器评分工作区仍是清洁 `main/154e2b8fa949deb7b25ce78373b2e8dfc1c05ce6`。有任务依赖它，**不要直接拉取最新 main 覆盖**。
- 冻结来源实际操作版本为 **e8059a2872cc2ed6b4802828cf55bb2a31a8178d**，从 GitHub 对象分发到 `published-helpers/<SHA>/`。当前完整图使用 memfd 和同 PID exec 匹配路径。
- r24 接续实际 helper 为 **16c77c2d119cbe93e2ad15cab7950d7392fcab1f**。它按 pidfd 等待 r23，正常成功且四侧原生回读后，才运行原完整单股入口并强制 `--require-bbo-reuse`，再完成 7 月 27 日及月度、80 日最终签收。F40 与四侧复用；先前未持久化的非 BBO 规范扫描仍需补算。
- 新保存的 **6a8439f371dd8e4fe2e6b7881496d7a8896dedf3** 提供候选批边界执行控制与首批 cProfile。Windows **35 passed、4 skipped，8.66 秒**；**尚未做 Linux、真实股票日或正式生产验收，未分发给冻结的 r23**。不要把它写成已运行版本。
- 该新版本只接受 `event_workers` 和 `range_index_enabled` 两个执行字段，不允许改变科学参数或突破启动时 worker 准入。`--profile-first-bbo-batch` 只分析首批。例：`{"event_workers":1,"range_index_enabled":false}` 写入新版本控制根的 `bbo-execution.json` 后，在批边界应用。**r23 的 e8059a28 不读取这个文件，不能热更新它。**
- 新版本的 bundle 核对新增 `sse_bbo_runtime_control.py`，分发时必须包含它。代码已提交并推送，当前运行版本保持原样。

直接网格版本的正确性已完成 32 项 Linux 检查与真实 600000/2026-07-28、10,585 行、340 列逐位对照；值 SHA 为 `6dafeba29b74a802aafc7591aa5c9cdbd498709f84019efea21e111952ac612a`。但真实大股首批为 195.639 秒，原单路同批为 119.018 秒，**速度门未通过**。小图或合成图提速不能代表这只大股。证据见 [server-direct-grid-qualification.json](2026-11-04-sse-latest-factor-library-evidence/server-direct-grid-qualification.json) 和 [windows-direct-grid-benchmark.json](2026-11-04-sse-latest-factor-library-evidence/windows-direct-grid-benchmark.json)。

外部诊断没有成功采样：`sys.remote_exec` 报 PyRuntime 地址定位失败，目标与调用解释器均为 Python 3.14.4；`perf` 被内核 `perf_event_paranoid=4` 拒绝。没有改内核权限、调试策略或账户限制。原件为 `r23/stack-sample-request.json` 与 `r23/last-side/diagnostics/perf-request.json`。

可供后续定位的实测事实：五个 memfd 数值映射均为 4 KiB 页，`ShmemPmdMapped=0`，系统 shmem THP 为 `never`。另一个独立、32 MiB 的匿名 NumPy 探针调用本机 UAPI 的 `MADV_COLLAPSE=25` 返回 0，处理后对应映射 `AnonHugePages=30720 kB`，数据仍全为 1；没有修改系统配置或当前计算的映射。**这只是内存布局方向的线索，未证明是大股主因，也未实现 heap 模式或做大股验收。** 按当前已投影 1,998,636,630 格和 72,462 事件，保留 32 GiB 来源、释放 8 字节序号格、按 int32 CSR 全覆盖估算为 102,611,947,368 字节；这是待核对的算术方案，不能替代完整峰值验收。

## 持久恢复点与收尾入口

```text
ROOT    /home/wenjie/.local/state/sirui/sse-latest-20261103-01a19eb6
PERSIST /home/wenjie/hdd-store/outputs/sirui/sse-latest-20261103-01a19eb6
GEN     PERSIST/generation2
BANK    GEN/A/factor-bank
HOT     /tmp/wenjie-sse-latest-20261103-01a19eb6/campaign4
INPUT   PERSIST/inputs/INPUTS_COMPLETE-resolved.json
```

F40 原生完成凭证为 `r13/stock-20260727-688825-exact-r13/exclusive/complete.json`，匹配 311,084 条；缓存键 `82d8f6ff84c33e74f639c33549b735e27f765dea8d64b24f3d0c055bb7819bcc`，Parquet SHA `dd9c8fd10aeafff3b42fc70a22f667c584f2d611e98edfbb249d6675e75678dc`，热根 `HOT/stock-20260727-688825-exact-r13-matching/matches`。不要打印该 complete 文件的全量计数直方图，按标量字段读取。

三个 BBO 完整侧的凭证为 `takeover-01a19ff8/r14/three-bbo-side-checkpoints.json`，原生根 `GEN/bbo-side-checkpoints`，完整来源身份为 `52232f4b982a06d570ee479c7799e58b25761c13fe5dfaf4ef42afc78e8bab80`：

| 侧 | cache key | 图边数 |
|---|---|---:|
| 0/B | cde9ece4fc5994203efb5a6e4b489ee2e2eca3584f09435848bca580824a215a | 64,789,921 |
| 0/S | 05b5c221cd066ca533dc3feda0f8bc0118d303dfd3bff334338bd20cb0fdffc1 | 125,501,826 |
| 1/B | 5356d423709cfc8b0844ca2ade52a934142594f223ac798832eec99d4a72ade2 | 4,924,266 |

正常 80 日最终验收目标是 `GEN/final-acceptance.json`、185,081 股票日。全部通过后复用 `scripts/build_factor_result_collection.py`，保留旧 601 日联合验收和两日恢复验收，发布 `PERSIST/collections/2026-10-30/collection.json`，逐份证书去重汇总至 683 日、340 列、1,560,216 股票日。不要为了汇总重读或复制 601 日面板。准备中的 recipe 和完整状态已保存在 [paused-handoff-state.json](2026-11-04-sse-latest-factor-library-evidence/paused-handoff-state.json)，**尚未执行**；其控制根目前是 r24，若后续换控制器须先更新身份与路径。

本地清理已完成的记录保留在 PLAN。最近六个 direct-grid 测试/探针根已普通释放 30 文件、204,343 逻辑字节及 24 目录，结果 JSON 和日志已另存。新 runtime-control 夹具及 cache 仍保留在 `D:/MG/_TaskRuntime/sirui/sse-bbo-runtime-control-01a19ff8` 和 `sse-bbo-runtime-control-cache-01a19ff8`，各预算 64 MiB，复查日 2026-11-09；暂停后未继续清理或计算。

服务器 `direct-production-equivalence/jit` 仍由冻结来源使用，保持。早期只读夹具按 PLAN 保留，未强制删除。退役 fa4 源码 `/tmp/wenjie-sse-latest-20261103-01a19eb6/direction-production-source` 仍保留、约 446 MB，未完成归档；它位于 tmpfs，不能当作个人系统盘回收。旧归档程序含错误设备判断且没有实际恢复全部 ignored 文件，**不要直接执行**。日后按 AGENT.md 重新核对、完整归档及实际恢复后处理。

新会话继续遵守项目 AGENT.md、计算效率和存储规约；全部可控 Codex 调用使用 `gpt-6.1-sol / xhigh`。没有用户新增授权时，不开子代理、不创建定时监控、不操纵浏览器或桌面。当前状态是**已暂停，目标未完成**。
