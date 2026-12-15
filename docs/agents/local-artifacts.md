# Windows 本地产物入口

写入位置、验收与清理由 [存储生命周期规约](storage-lifecycle.md) 统一管辖。本页补充 Windows 测试、归档与本地 WSL2 构建清理入口。

- pytest 沿 [仓库 Windows 入口](../../AGENTS.md#windows-本地测试) 启动。把 `--basetemp` 指向存储规约规定的任务专属测试目录，运行前核对绝对路径、内容、归属与引用。解释器及锁文件身份一致时复用测试环境。隔离环境登记安装及恢复来源。
- 需保留原字节的选择性归档，使用 `scripts/local_artifact_archive.py` 的清单、校验和恢复入口。清单含绝对 `root`、`purpose`、相对 `files`，完整回读成员和 SHA-256，并实际恢复核验。归档恢复内容、相对路径及修改时间，ACL 和安装注册状态遵循各自契约。
- 归档恢复验收通过且原路径依赖已解除后，按[分级清理](storage-lifecycle.md#4-事后分级清理)用 `scripts/release_local_archive.ps1` 核对清单、清单 SHA-256 和预期根，按授权释放原件。独立执行普通 PowerShell 删除时使用 `-LiteralPath`。权限、占用或归属不明的条目保持现场并记录原因。

## 本地 WSL2 构建与测速自净

- 本地 WSL2 编译与测速使用 D 盘临时区在 WSL 中的挂载路径，例如 `/mnt/d/DevCache/tmp/sirui/<task>`；验收完成前移除任务自有临时目录并复核。结论及小体积回执写回 Q2 或 Q4。
- 清点 Linux 临时目录时先核对已注册发行版、进程引用和任务保留清单。发行版内有 `/usr/local/sbin/sirui-wsl-prune.sh` 时先执行其 dry-run。
- 回收 VHDX 物理空间按「Linux 内删除并复核 → `sync && fstrim -v /` → `wsl --shutdown` → 管理员 `diskpart compact vdisk`」顺序执行；主力镜像保持非 sparse，不在 `.wslconfig` 启用 WSLg（保留 `guiApplications=false`）。
