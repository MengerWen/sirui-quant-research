# 2026-09-14 wenjie 指定存储清理证据

本目录对应 C01—C06、C11—C14 的清理结果。

- `wenjie-cleanup-20260914-EWm2l6.tar.gz`：完整服务器端回执目录，包括目标清单、删除响应、错误日志、删除后对象检查、全桶清单及写入探针。
- `authorized-plan-summary.json`：授权范围的对象数和字节数。
- `execution-result.json`：清理结果、清理后容量、并发外部变化及写入探针摘要。
- `post-delete-summary.json`：清理前后快照的机器汇总。
- `pre-delete-plan.sha256`：三个目标清单和计划摘要的 SHA-256。
- `evidence-files.sha256`：压缩包内各证据文件的 SHA-256。
- `archive.sha256`：完整压缩包的 SHA-256。

压缩包 SHA-256 应为 `40596d00716bd82d28c7148e2544e925766ee4a3c876519ce4f95b6bbfcc74f7`。

证据中的 `C13-C14.exit-code.txt` 为 143，因为逐对象方式处理 9,225 个对象后主动切换为同范围的三个前缀删除。最终核验显示三个前缀均为空，计划内对象残留为 0。
