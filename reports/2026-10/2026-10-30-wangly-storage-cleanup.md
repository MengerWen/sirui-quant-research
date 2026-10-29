# wangly 存储清理结果

已按授权完成归档运行副本的清理。S3 候选正在完成摘要、退役凭证和旧读取入口验收，本节仅记录已经核实的实际结果。

| 存储 | 实际处理 | 删除前分配字节 | 保留能力 |
| --- | --- | ---: | --- |
| 个人 ext4 | `/home/wangly/src/sirui-quant-research-v16-retained-20261029` | 1,125,953,536 | v16 源码、ignored 材料、全部 refs 和 HEAD 已在 S3 归档，实际恢复检出通过 |
| tmpfs | `/tmp/wangly-szse-v6-migration-20261029` | 2,657,902,592 | 迁移的压缩包、回读副本、bundle 和恢复检出属于上述归档的临时副本 |

北京时间 2026-10-30 00:15:22 确认两个路径均不存在。删除前重新完整核对 12,022 个源码及保留材料条目的 SHA 和链接身份；S3 的 `runtime.tar.zst` 与 `migration-manifest.json` 完整回读哈希通过，bundle 验证及恢复检出 SHA 相同。再次比较当前完整清单、属主、设备、链接和运行引用后，使用 Linux 普通递归删除，逐步检查退出码及路径缺失，没有使用强制删除。

系统盘配额从本次首读 6,111,648 KiB 降至 5,022,752 KiB，净减少 1,115,029,504 字节；同时存在其他任务写入及本次凭证新增，因此配额净变化与目标分配量分别记录。末次个人配额余量为 5,096,701,952 字节。tmpfs 的 2.658 GB 不计为系统盘或 S3 收益。

当前 `/home/wangly/src/sirui-quant-research`、Python 环境、T1/v8 参数、601 日来源、B/C/D 签收、r05 对照及新正式结果 `corrected344-v3-production-20261029T160636Z` 均保留。本次没有更新主运行检出、启动或停止业务任务。

归档正文为 `outputs/sirui/code-archives/2026-10-29/szse-v6-production/runtime.tar.zst`，SHA-256 为 `8e0998b5fe6aa778a23b7b1cd928660e4b288415504c6b42e786b1c06698bafc`。完整清理回执同时保存在服务器 `/home/wangly/.local/state/sirui/storage-cleanup-20261030/runtime-release-receipt.json` 与[本地证据](2026-10-30-wangly-storage-cleanup-evidence/runtime-release-receipt.json)。
