# 2026-10-26 Z0：深市 r05 停止与版本同步

Z0 已完成。2026-10-26 北京时间 12:03:30 核对 2025-05-08 的 `day_accepted` 和持久盘点收据后，停止 `guard-corrected344-production-48471488.scope`。12:03:32 scope 为 inactive/dead；后续复查确认 scope、冻结/解冻 timer 和 helper service 均不存在，guard 已退出，运行仓库没有进程参数、cwd、映射或打开文件引用。停止依据为实施计划 D1。

## 保留的生产状态

| 项目 | 已核对值 |
| --- | --- |
| 执行版本 | `5fe63b58b5b1652d4394b97fe504831686657f99` |
| 原运行身份文件 SHA-256 | `30d0b81a63428702e66d40cd50c272c9d1ad012aa55b4fcc636bb2440c840ef8` |
| 已签收范围 | 2024-01-02 至 2025-05-08，323 日 |
| 已签收留存计量 | 20,122,985,327 字节 |
| 末日盘点收据 SHA-256 | `3b6b129239eccafcc2f5e88f8762f4d4517c29827f6a74c29ae84a34db715d05` |
| 停止时未签收日期 | 2025-05-09 |
| 删除 | 0 文件、0 对象、0 字节 |

原结果根为 `/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/corrected344-production-20261024T1547Z/factor-bank`；控制根为 `/home/wangly/.local/state/sirui/corrected344-production-20261024T1547Z`。原 `progress.json` 和签收记录保持原样；实际停止状态由控制根新增的 `factor-computation-z0-stop.json`、`factor-computation-z0-final.json` 和本报告记录。

2025-05-09 已开始，按 Z0 要求直接停止。精确清单记录 12 个 S3 键（含目录标记和空失败日志），共 473,549 字节；该日任务 scratch 前缀没有对象，热目录保留 138 个文件、39,897,712 字节。清单见 [z0-final.json](2026-10-26-factor-computation-evidence/z0-final.json) 和 [z0-staging.json](2026-10-26-factor-computation-evidence/z0-staging.json)。这些材料继续保留，由 Z5 在其验收条件满足后处理。

末个已签收日的业务墙钟为 355.611736 秒、CPU 3313.442853 秒、平均有效核 9.317586；当时 scope 累计内存峰值 94,156,345,344 字节，swap 0、OOM 0。块读写计量不可用。指标来自 r05 的实际日级记录，不作为新范围的性能依据。本阶段没有新增 SQL 或因子计算。

外部停止 scope 后，旧 guard 终态如实记录退出码 4、`guard_infrastructure_error`，原错误为 `systemd-run exited before sentinel recorded the command status`。这份非成功终态保留；停止完成的证据来自独立 systemd 状态和完整进程引用检查。停止 helper 的命令返回 5，原因是两个 service 当时已经未加载；随后逐项检查确认 scope、两个 timer 和两个 service 全部为 `LoadState=not-found / ActiveState=inactive / SubState=dead`。

## 分发与保留

开始时，本机 `main`、GitHub `main` 和计划指定的 `claude/hopeful-brown-h58ro7` 都是 `07a82b5941a5e0672af0511627466cd0d4056a00`，快进前提已满足。停止并核对无引用后，wangly 从 `5fe63b58…`、wenjie 从 `4a04dcce…` 快进到该提交；两账户远端身份、main、清洁状态和三个指令文件哈希均已核对。

| 状态 | 结果 |
| --- | --- |
| 本地提交 | 业务基线 `07a82b5941a5e0672af0511627466cd0d4056a00` 已存在；本阶段报告与证据随独立提交交付 |
| GitHub 推送 | 业务基线已由 `git ls-remote` 核实；报告提交以 Git 历史为准 |
| 服务器同步 | 两账户均已同步上述业务基线，收据分别见 `wangly-sync.json`、`wenjie-sync.json` |
| 业务运行 | r05 已停止；Z1–Z5、H1–H5 的新业务运行均未启动 |

报告文档的交付提交以 Git 历史为准，收尾时另行核对 GitHub 与两账户的实际 HEAD。不将文档同步计为业务运行。原签收基线在 Z4 全部验收和 Z5 对照持久回读前继续保留；不创建新的正式结果索引。

主会话配置及原始 `turn_context` 均核实为 `gpt-6.1-sol / xhigh`；无子代理、辅助模型调用或翻译请求。修改仅涉及状态文档和运行证据，检查为内容、JSON、链接及分发身份核对。

依据：[实施计划](../../PLAN/2026-10-26-factor-computation.md)。机器证据：[本阶段目录](2026-10-26-factor-computation-evidence/)，主要入口为 `z0-stop.json`、`z0-final.json`、`z0-staging.json`、两账户同步前检查和同步收据、`model-verification.json`。
