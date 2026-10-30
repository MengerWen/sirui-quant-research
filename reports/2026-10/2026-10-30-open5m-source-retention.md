# Open5m 待审源码保留记录

状态：暂停待审。独有源码完整保留在本机归档中，主工作区使用已提交版本。恢复开发时先恢复到新的目录并审查差异，不直接覆盖正在使用的 main。

- 基准 commit：`a44b5ee98dcb6e9713313e5660967072f18768f3`。
- 保留内容：23 个已跟踪文件的工作区版本、5 个新增代码文件、1 份研究计划，共 29 个文件、562,292 字节。
- 归档目录：`D:/MG/_LocalArchives/sirui/2026-10-30-local-closeout/`。
- 归档：`open5m.zip`，166,517 字节；SHA-256：`f485bb9b8c44a435c4f3f2d8934862c1647a8354e2093de1c36d5255a9f06530`。
- 清单：`open5m-manifest.json`；SHA-256：`1740bc0f77eaa6f77f8e2a4a837861f38c2c0ac5b339839d40644a1fcdde1d02`。
- `open5m-identity.json` 保存基准 blob 身份；`open5m-working.patch` 保存相对基准的完整 Git 差异。原始换行与全部文件内容以归档对象为准。

验收：所有 Python 源码完成语法解析；归档全部对象完成 SHA-256 回读；29 个文件实际恢复并逐项核对内容。此处未验收研究契约、模型效果或服务器训练。

处置：确认源文件与归档一致后，23 个已跟踪文件恢复为基准版本；5 个新增代码文件及研究计划通过独立 PowerShell 清单入口移出工作区。归档与身份材料保留，不分发未验收源码。复查日期为 2026-11-30；复查不自动触发删除。

恢复示例，目标目录须不存在：

```powershell
python scripts/local_artifact_archive.py restore --manifest 'D:/MG/_LocalArchives/sirui/2026-10-30-local-closeout/open5m-manifest.json' --destination 'D:/MG/_LocalArchives/sirui/2026-10-30-local-closeout/open5m-review'
```

本次无服务器同步，无业务运行。
