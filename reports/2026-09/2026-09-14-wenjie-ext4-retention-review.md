# 2026-09-14 wenjie ext4 用户配额清理审阅

实测起点为北京时间 2026-09-14 22:19:42。本次仅审阅，没有删除服务器文件或重启程序。

wenjie 的 ext4 配额使用量为 7,362,928 KiB，即 **7,539,638,272 字节（7.540 GB）**；限额为 10,000,000 KiB，即 **10.240 GB**；尚余 **2.700 GB**。`du -x` 统计 `/home/wenjie` 的实际分配块为 7,539,634,176 字节，与配额相差 4 KiB。本次重点范围已覆盖配额用量，未将 S3FS 或 `/tmp` tmpfs 算入。

本报告 GB、MB 使用十进制；候选体积使用 ext4 分配块，预计净释放量还需扣除保留的少量记录，并在执行时复测。

## 当前空间分布

| 本地目录 | 分配空间 GB | 内容 |
|---|---:|---|
| `/home/wenjie/.vscode-server` | 3.747 | VS Code 服务端、扩展、安装包和工作状态 |
| `/home/wenjie/src` | 1.938 | 主仓库、七个附加工作区、LightGBM 源码和构建依赖 |
| `/home/wenjie/.cache` | 1.108 | 其中正在使用的 Python 运行环境占 1.004 GB |
| `/home/wenjie/sirui-fixed-history-runs` | 0.421 | notebook 输入副本、归档与运行记录 |
| `/home/wenjie/.codex` | 0.114 | 插件临时仓库、会话数据库等 |
| `/home/wenjie/sirui-interval-runs` | 0.096 | notebook 副本与运行记录 |
| `/home/wenjie/.gitdirs` | 0.059 | Git 仓库元数据 |
| `/home/wenjie/.local` | 0.049 | 本地工具 |

## 优先候选：约 1.431 GB

这些对象没有在本次进程检查中被引用。删除前仍需复查，并满足表中留存条件。

| 编号 | 精确位置 | 分配字节 | 判断 |
|---|---|---:|---|
| E01 | `/home/wenjie/.vscode-server/cli/servers/Stable-88e44fa0e00b08f7758b4f6d05632e4fd5e4df6f` | 736,710,656 | 当前未使用的 VS Code 服务端版本。当前连接实际使用 `Stable-645f29cc3176500b4b5762ba887cf2a7f0ffdf2c`。今后相应版本客户端连接时可能需要重新下载。 |
| E02 | `/home/wenjie/.vscode-server/data/CachedExtensionVSIXs` | 251,150,336 | 插件安装包缓存，主要是一份约 250 MB 的 Codex 插件安装包；已安装扩展位于另一目录。 |
| E03 | `/home/wenjie/src/LightGBM-v4.7.0-complete.tar` | 265,371,648 | 已解包的源码归档。5,400 个普通文件逐项比对，5,392 个 SHA-256 相同，无缺失；其余 8 个仅为 Git 索引文件。保存这 8 个历史索引及归档清单后可删除大包，保留源码目录。 |
| E04 | 下表四份 `formal_notebooks.tar.gz` | 169,025,536 | 每份 167 个文件均与旁边已解压 notebook 的 SHA-256 相同，共 668 次比对，无缺失、无差异。可删压缩副本，保留已解压输入与运行记录。 |
| E05 | `/home/wenjie/.cache/uv`、`/home/wenjie/.cache/pip` | 8,900,608 | 7,294,976 + 1,605,632 字节的小型安装缓存。与此前已清理的 `hdd-store/.cache/uv` 位于不同存储。 |
| 合计 | 不重叠 | **1,431,158,784** | 保留记录会略微减少净释放量。 |

E03 中不同的 8 个 Git 索引正文合计 524,527 字节。归档不等同于逐字节重复文件，不能省略这一保留条件。源码工作区当前有子模块状态变化和未跟踪的 `build-cuda-v2/`，不建议顺带删除源码目录。

E04 的四个完整路径：

```text
/home/wenjie/sirui-fixed-history-runs/open3m_fixed_history_20250102_20260731_20260804T093315Z_a429f9f9_5952f3e4/notebooks-cache/formal_notebooks.tar.gz
/home/wenjie/sirui-fixed-history-runs/open3m_fixed_history_20260105_latest_20260802T171303Z_a429f9f9_aec963cc/notebooks-cache/formal_notebooks.tar.gz
/home/wenjie/sirui-fixed-history-runs/open3m_fixed_history_20260105_latest_20260803T032516Z_a429f9f9_38d65485/notebooks-cache/formal_notebooks.tar.gz
/home/wenjie/sirui-interval-runs/open3m_interval_20260330_20260716_20260731T063604Z_a429f9f9_9fa7ed90/notebooks-cache/formal_notebooks.tar.gz
```

对应分配字节依次为 51,978,240、39,358,464、41,185,280、36,503,552。归档成员路径以 `notebooks/` 开头，比较时去掉该前缀，与归档同级的已解压目录匹配。

## 先切换插件版本，再释放约 0.576 GB

`/home/wenjie/.vscode-server/extensions/.obsolete` 已将以下两项标记为过期：

- `openai.chatgpt-26.818.31338-linux-x64`：573,550,592 字节。
- `ms-ceintl.vscode-language-pack-zh-hans-1.131.2026072717`：2,441,216 字节。

但进程 **356821** 仍从旧 Codex 扩展的 `bin/linux-x86_64/codex` 运行。扩展登记文件已经指向新版 `26.908.40401`，形成“新版安装完成、当前会话仍运行旧版”的状态。

应在适合结束当前 VS Code 扩展会话时重新加载窗口，确认 Codex 实际转到新版且旧进程退出，再清理过期版本。未执行重载或停止进程。不能直接删除旧版，也不能因为新版暂未运行就删除已登记的新版。

两项合计 **575,991,808 字节**。与优先候选合计约 **2.007 GB**，可使当前 2.700 GB 配额余量提高到约 **4.708 GB**，再扣除新留存记录及其他任务写入。

## 七个旧 Git 工作区：约 0.476 GB，留好版本身份后可整理

这些工作区共享主仓库 `/home/wenjie/src/sirui-quant-research/.git`，不是七份完全独立的 Git 历史。只读 Git 检查均没有已跟踪文件修改或普通未跟踪文件，本次没有进程引用这些路径。

| `/home/wenjie/src/` 下的目录 | HEAD | 分配字节 |
|---|---|---:|
| `sirui-raw-bank-production-2c5cc452` | `2c5cc452` | 123,281,408 |
| `sirui-raw-bank-production-c67c5524` | `c67c5524` | 110,903,296 |
| `sirui-quant-research-calibration-d4ab0ca` | `e99a0aca` | 57,802,752 |
| `sirui-quant-research-merge-handles` | `e18dbf8e` | 50,753,536 |
| `sirui-quant-research-merge-speed` | `fe06d4e2` | 50,618,368 |
| `sirui-quant-research-perf-v2` | `845baf32` | 48,119,808 |
| `sirui-quant-research-archive-open3m-derived-20260806` | `e66e7460` | 34,074,624 |
| 合计 | | **475,553,792** |

忽略文件主要是 Python/JIT 缓存与 pytest 临时产物；`perf-v2` 还包含四份资源守护记录，需先保留。正式删除前应记录完整提交号并用持久引用保住可恢复版本，同时确认启动脚本或任务没有待用的旧绝对路径；通过 Git 工作区管理移除，不删除主仓库的共享 `.git`。

此项完成后，前三组累计原目录候选约 **2.483 GB**，配额余量的算术基数可提高到约 **5.183 GB**。未验证所有历史启动入口，因此这 0.476 GB 是有条件候选。

## 其他可整理项及应保留项

- `/home/wenjie/.vscode-server/data/agent-host/sdk-cache`：320,032,768 字节，为 Claude agent SDK 缓存，未发现其二进制被本次进程映射。使用对应代理时可能重新获取；应在代理会话结束后按产品缓存机制处理，未验证重下载路径，不计入主候选。
- `/home/wenjie/.codex/.tmp/plugins`：92,180,480 字节，是带 Git 元数据的插件目录。名称带 `.tmp` 不足以证明无用；确认插件管理器可重建且没有正在安装后再整理，保留会话数据库、插件配置和实际安装记录。
- `/home/wenjie/.cache/sirui-cleanup-20260910`：83,636,224 字节，含两份合计约 61.19 MB 的未压缩对象清单，以及日志归档和删除回执。适合压缩或迁出一份持久备份后回读，再释放本地副本；不建议直接清空唯一审计证据。
- `/home/wenjie/src/LightGBM-v4.7.0`：357,167,104 字节，发现子模块状态变化及构建目录，保留待查。不能因归档 E03 可退役而把源码一起删除。
- `/home/wenjie/src/nccl-local`：236,576,768 字节，应保留。读取本地 CUDA LightGBM 库的 ELF 动态依赖，确认需要 `libnccl.so.2`，且 RUNPATH 明确为 `/home/wenjie/src/nccl-local/lib`。
- `/home/wenjie/src/lightgbm-cuda-overlay`、`lightgbm-cuda-wheel-stage`：约 43.84 MB，属于 CUDA 运行库与打包副本，保留至逐项确认实际用途。
- `/home/wenjie/.cache/sirui-f40/python-runtime-cp314-20260911-r02`：1,004,441,600 字节，当前资源守护、清理与计算进程实际加载该环境的 Python、Numba、NumPy 等库，应保留。
- `/home/wenjie/src/sirui-quant-research`：359,882,752 字节，当前工作目录和运行脚本来源，保留。
- `.gitdirs`、`.ssh`、`.mc`、`.vscode-server/data/User`、Codex 会话数据库：涉及仓库恢复、连接配置或工作记录，本次不列为普通缓存。

此前约 0.832 GB 的待发布 outbox 在本次检查时已缩至约 0.578 MB，其父目录 `history-recovery-20260913` 约 0.750 MB。这里只记录大小变化；未据此宣称全部收据已完成发布，也不将旧占用继续计算为可释放空间。

本次使用 `du -x`、用户配额、Git 只读状态、用户进程的命令路径/工作目录/文件描述符/映射、归档内容 SHA-256 和 ELF 动态依赖核对候选。目录名、较早日期、Git 状态干净或当前没有打开，均不单独作为立即删除的充分条件。
