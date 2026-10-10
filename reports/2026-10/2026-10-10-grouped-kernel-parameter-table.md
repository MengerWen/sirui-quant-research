# 深市逐股票日核参数表

Task 1 已完成。601 个日期分片共 1,719,612 行，六个核的回退级别与原因计数均与封存参数包一致，每行 θ 均等于其实际使用的参数包单元值。

生成器读取参数包中三个模型的原始尺度系数、股票和市场分档边界及回退规则。等于边界时归入低档。输入面板只读取股票日键和所需特征，不重新训练模型、计算边界或估计核尺度。

| 验收项 | 两日试算 | 全期生成 |
|---|---:|---:|
| 日期数 | 2 | 601 |
| 股票日数 | 5,772 | 1,719,612 |
| 业务墙钟 | 3.87 秒 | 185.38 秒 |
| guard 墙钟 | 见 guard 证据 | 192.36 秒 |
| scope 峰值内存 | 1,252,433,920 字节 | 2,187,382,784 字节 |
| 分片总大小 | 见 manifest | 23,875,856 字节 |
| guard 退出码 | 0 | 0 |
| OOM / watchdog | 均未触发 | 均未触发 |

试算日期为 2026-01-13 和 2026-04-22。全期生成通过 30 分钟时限，610 个结果及证据文件经服务器回读校验。两阶段结果已封存。

| 核 | cell | market_only | stock_only | shared |
|---|---:|---:|---:|---:|
| wall | 1,719,449 | 163 | 0 | 0 |
| events | 1,716,428 | 3,184 | 0 | 0 |
| qty | 1,716,428 | 0 | 0 | 3,184 |
| price | 1,719,449 | 163 | 0 | 0 |
| bbo | 1,719,449 | 163 | 0 | 0 |
| marketability | 1,719,558 | 0 | 0 | 54 |

业务版本为 `b1e882531697d01710b7d7545d63082603d19768`。入口与日期合同修复版本为 `4032d522517ab29dbab4776bfd684d5f4ca917da`，相关 16 项测试通过；参数表生成的原始尺度预测、边界相等、缺失与空单元回退、单元值一致性、分片身份及输入损坏拒绝共 3 项测试通过。v1 的 200 日结构参数校验保持原有规则，601 日库存另作识别。

输入身份：

- 参数包：`34a71f477c1087471dab61c972866c359a3139c138033178f32e1f75b91ffcf5`。
- 预检面板：`1c1700c32d440c5c2b18387ac20143242254ae866bd3ae774759474a2b96ee9e`。
- 601 日清单：`1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1`。
- 全期参数表 manifest：`ee9d01e99e606e946c00f28e7bceef98a4efcee300ccfd3367310017b512d6f7`。

服务器结果根目录：

- 试算：`/home/wangly/hdd-store/outputs/sirui/published/grouped-kernel-parameter-table/canary-2d-b1e88253-20261010T0144Z`。
- 全期：`/home/wangly/hdd-store/outputs/sirui/published/grouped-kernel-parameter-table/full-601d-b1e88253-20261010T0145Z`。
- 正式入口：`/home/wangly/hdd-store/outputs/sirui/formal-results/grouped-kernel-parameter-table-szse-v1`，指向全期根目录的 `table/`。
- 每个根目录保存 `launcher.sh`、`launcher.log`、`formal.log`、guard 指针与实际 manifest、`progress.json`、`run_identity.json` 和 `evidence/SHA256SUMS`；参数表目录保存日期分片和 manifest。
- 持久 scratch：`/home/wangly/hdd-store/scratch/sirui/grouped-kernel-parameter-table/` 下同名运行目录。进度暂存为 `/tmp/wangly-old-factor-parameters-b1e88253-{canary,full}/progress.json`，位于 tmpfs，已回存持久结果。

本地仅回传 [汇总证据目录](2026-10-10-old-factor-recompute-preparation-evidence/)，未回传预检面板、参数表分片或因子值。

执行状态按验收时点记录：本地两项代码提交均已进入 main，GitHub 已包含目标版本，wangly 的 main 已同步到业务版本，两个业务运行均正常结束。报告编写时本地与 GitHub main 为 `b66176663f38fe1421e725666369b0ddd681c427`；wangly 仍为业务版本 `b1e88253`。wenjie 未因本阶段更新，也未接收参数表；其预检版本见 Task 0 证据。

执行默认值为：CPUQuota 1600%、数值库内部线程 1、memory.max 100G、heavy_task 锁、watchdog 300 秒及 30 秒检查间隔、默认交易时段冻结、业务时限 1800 秒、zstd parquet。没有读取 Doris，也没有启动结构重估或正式因子计算。Task 2–5 继续按原计划的绑定回归、测速和验收关卡执行。
