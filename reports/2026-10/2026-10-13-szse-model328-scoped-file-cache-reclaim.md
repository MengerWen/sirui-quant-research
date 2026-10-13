# 2026-10-13 深市 328 列因子计算的文件缓存回收

截至北京时间 2026-10-13 17:28:09，`full-601d-20261012T1420Z` 已验收 167/601 日，正在计算 2024-09-03。全期计算仍在进行；2024-04-02 的 old 来源保留为待重试的局部缺口。

本次在任务自己的 cgroup 中回收了约 18.0683 GiB 未活跃文件缓存。五次回收调用合计用时 2.825 秒，之后资源检查通过，2024-09-02 的五个来源回执、COMMIT 和完整耗时记录已独立读回核验。

## 运行身份与内存依据

- 账户：wangly，UID 1007；scope：`guard-model328-production-a93fa425.scope`；主控制进程：3325047。
- 业务版本：`023b2bb288030c18ffa63586d3e14539e5a927f7`；运行身份 SHA-256：`8175a4c6a964a93744c0437c5052ecc158dd2975d6e2d210b878e0f8238ea023`。
- 固定资源约束：memory.max 100 GiB、CPU 16 核、memory.swap.max 0。操作逐次核对这些值、控制进程所属 cgroup、scope 属主和业务 HEAD。
- 回收前的 17:14:27 观测：scope 内存峰值 78.6568 GiB，inactive_file 38.8100 GiB，file_dirty 与 file_writeback 均为零。文件缓存增长已有直接证据；这些观测不足以认定 Python 内存泄漏。

## 回收与验收

通过该 scope 的 `memory.reclaim` 发起有界回收，参数为 `swappiness=0`。每次要求存在至少“本次目标加 4 GiB”的未活跃文件缓存余量，核对 scope 未冻结、执行时间在早盘限制窗口外，并保存完整前后计数器。该接口的作用范围与回收语义见 [Linux cgroup v2 文档](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html#memory)。

| 次数 | 请求 GiB | 文件缓存实测减少 GiB | 回收调用秒数 |
| --- | ---: | ---: | ---: |
| 1 | 2 | 2.0020 | 0.181 |
| 2 | 4 | 4.0020 | 0.620 |
| 3 | 4 | 4.0164 | 0.477 |
| 4 | 4 | 4.0203 | 0.829 |
| 5 | 4 | 4.0277 | 0.719 |

第一次回收的文件缓存和 scope 总内存均减少 2,149,580,800 字节，匿名内存变化为零。其余四次发生在业务继续计算时，匿名内存随计算增长；表中减少量来自逐次 file 计数器差值，原始记录同时保留主动回收页数、匿名内存与 CPU 计数器，不能将这段时间的总内存差值当作单独的回收效果。

五次调用均成功。每次回收后 high、max、oom、oom_kill 事件均为零，swap.current 为零，资源限额保持原值。历史 memory.peak 保留原计数：17:28:09 为 84,806,959,104 字节，约 79.0 GiB；当时 memory.current 为 58,710,421,504 字节，约 54.7 GiB。

2024-09-02 随后通过来源与合并验收，完整业务耗时为 382.6881 秒。独立对象回读核对了 old 256 列、cancel_buy 24 列、cancel_sell 24 列、depth 24 列、model328 328 列的运行身份、股票键、来源绑定及 COMMIT 哈希。耗时继续按 `record_only` 如实记录；本次操作不构成计算提速的对比实验。

## 持久证据

[核验清单](2026-10-13-szse-model328-scoped-file-cache-evidence/verification.json) 保存五个原始 JSON 的 SHA-256、字节数、对象位置以及回收后的运行观测。原始计数器记录同目录保存，均与服务器对象逐字节一致。

服务器证据目录：

`/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1420Z/factor-bank/resource-reclaims/`

该目录中的 `verification-20261013T172809.json` 与本地核验清单逐字节一致，SHA-256 为 `f874831b279cb1c760e41b160b49a628a925986a55501553546b6fa3ac5af389`。服务器的 `main`、完整业务 HEAD 和清洁工作区已再次核对。

业务运行继续使用已发布的 `023b2bb2`，科学输入、已验收结果和 601 日范围保持原身份。阶段性资源核验与最终全期验收分别记录。
