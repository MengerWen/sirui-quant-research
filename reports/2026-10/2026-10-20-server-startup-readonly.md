# 服务器 Python 启动只读诊断

2026-10-20，Asia/Shanghai。检查账户：`wenjie`、`wangly`。

默认虚拟环境的启动阻塞已定位到 S3FS 上 `site-packages` 的目录枚举。阻塞发生在 Python 的 site 初始化阶段，尚未进入 `-c` 指定的探针正文，也未导入项目业务模块。此次只定位原因，没有修复挂载或环境。

| 检查项 | 两个账户的结果 |
| --- | --- |
| 服务器研究代码 | `main`，`377b2b40b7717e7bb635e5ef9b9efcb799cbec8a`，工作区干净 |
| 代码位置 | `/home/<account>/src/sirui-quant-research`，ext4 |
| 既有环境 | `/home/<account>/hdd-store/.venvs/sirui`，`fuse.s3fs` |
| 环境解释器加 `-I -S -B` | 可以进入探针正文并返回 |
| 环境解释器正常启动 | 未进入探针正文；进程处于 D 状态，等待点为 `request_wait_answer` |
| 系统调用 | 读取系统标准库正常；打开环境的 `lib/python3.14/site-packages` 后，`getdents64(3, ...)` 未返回 |
| 探针收尾 | 超时退出码 137；随后按账户核对进程，探针及其跟踪进程均已退出 |

系统调用证据在[只读探针记录](2026-10-20-server-startup-readonly-evidence.json)。该记录保存原始输出与 SHA-256，便于核对路径和阻塞位置。

这些结果支持“默认 venv 的 site 初始化被 S3FS 目录访问阻塞”，还不能区分对象存储服务、网络、FUSE 客户端或目录元数据问题。没有足够证据将故障归因于项目计算代码。

项目已有部分启动器使用基础 Python 和经过身份核对的热依赖目录，例如 `scripts/continue_szse_model328_factor_recompute.sh`。它们的依赖读取路径不同，本次默认环境诊断不能替代这些入口的实际验收。

后续如需恢复默认环境，应先检查现有 S3FS 挂载和对象存储目录访问。是否需要调整环境或挂载，应依据那一轮证据决定。此次没有重新挂载、安装依赖、修改服务、改变存储位置、同步代码、查询 Doris 或启动业务计算。
