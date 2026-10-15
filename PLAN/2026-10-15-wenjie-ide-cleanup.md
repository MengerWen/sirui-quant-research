# 2026-10-15 wenjie IDE 存储清理

范围为存储排查报告的 C01—C07。保留最新 Server 及一个回退版本、当前扩展、全部用户状态、研究材料、运行环境、CLI 和源码。使用逐文件身份与哈希清单，保存旧 Server 的运行记录，删除前重新检查进程引用，删除后验收配额及保留项。

|已有能力|复用决定与依据|
|---|---|
|`cleanup_calibration_storage.no_references`|直接复用命令、cwd、映射、fd 与不可读登录角色检查，明确 `login_user='wenjie'`；现场检查已通过|
|`cleanup_calibration_storage.digest`、`write_json`|复用流式 SHA-256 与审计写入；S3 记录另做回读，不使用 SQLite 或锁|
|`cleanup_wangly_model328_storage.remove_ide`|沿用保留版本、完整清单、删除前再核对、删除收据的验收方式；其固定 wangly 目标不覆盖本任务的七个路径|
|历史 `cleanup_worker.py`|逐项文件身份比对可参考；历史目标数与账户检查不适用于本任务，进程检查统一使用公共函数|

本任务入口固定七个绝对目标。计划记录目标的 inode、大小、分配块、时间、链接及 SHA-256；拒绝其他属主、跨设备、目录链接、特殊文件和多重普通文件硬链接。删除采用原生命令的 `--one-file-system`，只传核对后的单个绝对路径。

旧 Server 的 `log.txt`、`pid.txt` 保存至新的 S3 审计目录，回读整个包和成员哈希后方可删除。当前 VSIX 与已安装载荷逐成员比对，package.json 只允许安装器 `__metadata` 差异。新版及回退 Server 的 node、当前 Codex CLI 做有界版本检查，不调用模型。

代码只在本地 main 修改、检查、提交、推送；确认 GitHub 包含 commit 后，在 wenjie 无运行引用、工作区清洁的 main 快进同步。Windows 检查清单变化及载荷核验；Linux 检查真实删除边界和保留文件。采集主要是有界 IO，不启动 SQL、训练、GPU 或业务重算，无需占满 16 核。

执行计划、日志恢复包、逐项收据和保留项核对保存到 `/home/wenjie/hdd-store/outputs/sirui/system-disk-cleanup/<唯一目录>`，本地保存审计摘要。清理研究缓存及 tmp 中的研究材料不在本次删除白名单内。
