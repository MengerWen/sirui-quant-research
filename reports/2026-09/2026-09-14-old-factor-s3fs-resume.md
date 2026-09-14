# 旧因子任务：S3FS 恢复与 16 核实施进度

## 执行边界

2026-09-14 已收到恢复推进的授权。任务按“恢复依据迁移 → 已完成结果发布 → 资源比较 → 清理 canary 与接续 → 清理验收 → 生产完整日验证”的依赖顺序执行。清理、资源测试和正式生产共用 `heavy_task`，不同时启动独立重型计算。标签、IC 和模型训练不在本次范围。

此前已完成的顺序进度为 `2024-04-08`，下一迁移日期为 `2024-04-09`。68 份 v2、72 份 v1 和 79 日完整明细的恢复依据均保留。68 份 v2 的发布不能计作新完成 68 日全量审计。

## 存储迁移

对象存储写入、回读、删除探针通过。发布使用 `mc` 对象 API；S3FS 显示容量不作为桶配额证明。

恢复目录 `/home/wenjie/.cache/sirui-f40/history-recovery-20260913` 的 2,052 个文件、859,779,375 字节已完成上传、远端 SHA-256 回读、解包和逐文件校验，再逐文件释放 ext4 原件。未删除 Python 运行时、源码或因子权威面板。

完整恢复快照的对象视图路径：

```text
/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/control/storage-migration-20260914/recovery/e7d906d8d0554ccdb32b2ec644affcfc/commit.json
```

快照内 `files.tar` 为恢复载体，`commit.json` 绑定每个文件的相对路径、字节数和 SHA-256，`source_release.json` 为 ext4 释放收据。另有仅含 outbox 的独立快照：`control/storage-migration-20260914/outbox/193a4035f0b545a2867203a32128674e/commit.json`，对应 1,920 文件、832,008,012 字节。

guard 实测如下；两次均退出 0、swap 峰值 0、CPU 配额 `1600%`，未向 ext4 写入工作数据。

| 快照 | 完整耗时 | cgroup 内存峰值 | I/O 写入字节 |
| --- | ---: | ---: | ---: |
| outbox 独立快照 | 51.064 秒 | 3,351,756,800 | 0 |
| 完整恢复目录与源文件释放 | 41.050 秒 | 3,054,223,360 | 0 |

上述内存包含实际 tmpfs 分配，不以 `/tmp` 挂载总空闲量代替配额探测。历史文件已能从 S3FS 恢复，运行不依赖原 ext4 outbox。

## 已实现的运行合同

- 清理控制器接受 tmpfs，但禁止 tmpfs 配合 `--allow-pending-publication`。远端统计、日提交和回读未成功时，不释放源明细。
- 原 v1 归档保留到整个 outbox 远端提交成功；日期准备可并行，主进程按日期顺序提交及释放，整批准备用途中失败不释放后序日。
- 支持 1–16 个审计 worker、1–16 个准备进程以及每进程 1–4 个原生线程，乘积不能超过 16；以 92 GiB 为准入上限，每个准备进程预留 4 GiB，tmp outbox 上限 16 GiB。
- inventory 使用可配置的 1–16 路 I/O，并逐日更新扫描状态。统计发布使用 8 路 I/O；这是实施配置，尚未证明为最快配置。
- 每日统计使用内容绑定的独立 generation；最后发布日提交。控制状态采用不可变对象和校验指针。全量遥测及因子块的删除意图先持久化，tmpfs 丢失后可由远端意图恢复。
- `--stop-request` 在日边界停止新提交，最终状态为 `paused_by_user`。停止时不依赖冻结进程抢占边界。
- 生产入口的日内审计 worker 可配置；计算配置最终选型及生产完整日验收尚未完成。

## 测试与资源比较

业务代码部署为 `e41ed560`；Windows、Linux 均通过 53 项定向测试，覆盖旧收据迁移、对象拒写、不可变统计消费、tmpfs 丢失恢复、源文件保护、并行 inventory、并发预算和完整日只读准备。新增故障测试复现并覆盖了“对象端已提交而 FUSE 缓存仍报告不存在”的情况，以及把请求失败误当作对象不存在的风险。

提交、回读、删除及日提交引用优先使用对象 API。源面板与可用性仍按原 SHA-256 保护；不修改或重挂载共享 S3FS。已完成 v2 结果发布只扫描持有本地有效 v2 提交的日期，并复用精简日提交，不重复解析整份遥测 JSON。

资源比较工具 `scripts/benchmark_old_factor_resources.py` 对相同真实完整日期比较 `4×1`、`8×1`、`12×1`、`16×1`、`8×2`、`4×4`，每组重复三次。迁移和完整订单审计分别测试，逐项比较股票保护身份、订单计数及全部保留统计的精确哈希。记录实际 CPU 秒、有效核数、限流时间、抽样内存和 tmp 峰值。

该工具明确标记 `measurement_scope=complete-day-preparation`、`full_business_acceptance=false`，不删除源明细。它用于筛选候选配置，不替代包含上传、回读、删除、复核的完整业务验收，也不据此自动恢复正式生产。

## 当前任务入口

- 已完成结果发布：`/tmp/sirui-old-factor-20260914-publish-r03/`，S3FS 控制证据为生产根下 `control/storage-publish-20260914-r03/`。工作 outbox 为 `/tmp/sirui-old-factor-20260914-publish-r01/outbox/`。
- 已迁移 outbox 的只读恢复副本：`/tmp/sirui-old-factor-20260914-snapshot-r01/outbox/193a4035f0b545a2867203a32128674e/restored/`。
- 完整恢复目录副本：`/tmp/sirui-old-factor-20260914-snapshot-r02/recovery/e7d906d8d0554ccdb32b2ec644affcfc/restored/`。

正式接续不复用旧控制文件中已经失效的 ext4 日志、outbox、状态绝对路径。原参数内容、生产输出根、219 日保护基线和剩余日期范围保持不变。

完整恢复快照提交的 SHA-256 为 `359aaf946ef795d0760e09f2e2ca924d662bcff9311b91e55eb78b9477502079`。tmpfs 丢失后，可使用 `scripts/checkpoint_old_factor_storage.py --restore-commit <上述 S3FS commit.json 路径> --expected-commit-sha256 <上述哈希> --work <新的 /tmp 目录> --object-publication-mount /home/wenjie/hdd-store --object-publication-prefix quota/wenjie` 独立恢复，无须原 ext4 文件。

本次发布清单的 68 日、204 个保护文件已与原 219 日基线逐项比较，SHA-256 差异为 0。这是本次发布范围的检查，不替代任务 8 的全 219 日最终验收。

## 一次性接续队列

操作脚本为 `2026-09-14-storage-resume-evidence/2026-09-14-resume-queue.py`，绑定服务器业务提交 `e41ed560`。队列接管当前发布任务的最终退出证明，成功后依次：

1. 完成 `2024-01-02` 已发布提交的释放收据与 outbox 收尾。该日已存在远端日提交，不能当作新的完整订单审计。
2. 迁移旧因子工作目录，逐文件完成远端回读和恢复校验后释放 ext4 副本；排除 Python 运行时、其他历史清理任务和当前参数输入。
3. 比较 16 个完整旧迁移日（`2024-04-09` 至 `2024-04-30`）的六组 worker/native 配置，各重复三次；其中包含原清单中遥测最大的剩余迁移日 `2024-04-17`。
4. 对仍有完整明细的 `2024-08-01` 和 `2024-10-09` 做同样的只读准备比较。`2024-10-09` 在原明细清单中最大，候选释放范围为 2,681,575,690 字节。

队列每阶段检查部署提交和干净检出，失败则停止后续阶段；不会启动未完成日期的正式清理或生产。资源比较结束状态为 `awaiting_full_business_validation`，之后仍须验证入选配置的完整业务耗时、运行清理 canary、完成原计划任务 7/8，再进入生产验证。

队列是本次任务的一次性进程编排，不创建 Codex heartbeat。不要在队列运行时更新服务器业务检出。

## 启动确认与人工接续

2026-09-14 18:37（北京时间）的状态快照：发布 guard PID 为 `1774530`，队列 PID 为 `1895519`，两者均存活。当前发布批次已完成 25 日，最后完成 `2024-02-06`，正在处理 `2024-02-07`。本批次处理其余 67 份 v2 发布，`2024-01-02` 由下一阶段单独收尾；68 份既有结果均在队列范围内。

队列本地控制目录为 `/tmp/sirui-old-factor-20260914-resume-queue-r01/`。远端控制根为生产输出根下 `control/resume-queue-20260914-r01/`；读取 `queue.commit.json` 后按其路径与 SHA-256 校验不可变 `queue.json`。启动脚本 SHA-256 为 `f34b7cddf4ae687465b438cdc2ff82aa8839589f9c05e84a2644af1d3701c8e7`，脚本和启动收据已存入该远端根的 `launcher/<SHA-256>/`。

如需暂停，在当前发布目录创建 `STOP`，同时在队列控制目录创建 `STOP`：前者要求发布器在日边界停止，后者阻止队列启动下一阶段。只设置队列的停止文件不会中断它正在接管的发布器。暂停后须核对最终 guard、日提交和队列状态，不能仅凭 PID 消失判断成功。

本次结束主动监控后，后台队列继续运行。用户手工接续时，先读取远端队列状态和各阶段 guard：失败则保留现场并排障；若为 `awaiting_full_business_validation`，则对入选配置补齐完整业务与 I/O 并发验证，再运行清理 canary 和剩余日期清理。72 份 v1 迁移、79 日完整审计及全 219 日最终保护文件验收尚未完成；正式生产、标签、IC 与模型均未启动。

执行采用 Code、executing-plans、brainstorming、diagnosing-bugs 的实现、计划和故障验证流程；面向人的说明按 shuorenhua 规则整理。
