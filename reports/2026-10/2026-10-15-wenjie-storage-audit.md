# 2026-10-15 wenjie 存储占用与可清理项排查

本文保留清理前的审计快照。C01—C07 已全部清理，实际释放 3.232 GiB、配额使用率降至 57.34%；当前结果见 [清理验收报告](2026-10-15-wenjie-ide-cleanup.md)。

现场核对时间：北京时间 2026-10-15 18:00—18:07。对象为 SSH 别名 `sirui-server-wenjie` 登录的 `wenjie` 账户，UID 1005。本次完成占用、版本、文件一致性、运行引用、硬链接和保留条件检查，未执行删除、归档、安装、源码同步或业务计算。

**当前压力来自个人 ext4 配额：已用 91.23%，剩余 856.59 MiB。已核对的首批清理候选共 7 个精确目标，可释放 3,470,196,736 字节（3.232 GiB）。** 保留最新 VS Code Server、一个回退版本及当前扩展后，预计配额使用率降至 57.34%，剩余约 4.068 GiB。所有释放量均为候选估算，本次实际删除量为零。

各类存储的现场状态如下。GiB = 2³⁰ 字节，MiB = 2²⁰ 字节。

| 存储 | 现场读数 | 判断 |
| --- | --- | --- |
| wenjie 系统盘个人配额 | 9,122,848 / 10,000,000 KiB，即 8.700 / 9.537 GiB | 已用 91.23%；低于项目要求的至少 3 GiB 日常余量 |
| 整块系统盘 `/dev/sdi2` | 使用率 33%，可用约 282 GiB | 整盘尚有空间，个人配额仍会单独限制写入 |
| 共享 `/cache-data` | 使用率 37% | 本次未发现容量逼近上限 |
| MinIO 底层八块数据盘 | 各使用约 31% | 仅核对 df，不进入或清理底层数据目录 |
| wenjie 的 hdd-store 桶 | 141,187,139,841 字节，约 131.491 GiB；hard quota 600 GiB | 后台账户摘要为 21.92%，尚余约 468.509 GiB |
| 共享 `/tmp` | tmpfs，使用约 26.064 GiB，使用率 7% | 属于内存文件系统，清理它不释放 ext4 配额 |
| 系统盘 / tmp inode | 分别使用 3% / 25% | 当前未发现 inode 耗尽 |

hdd-store 的 S3FS `df` 显示 64 PiB、已用 0，不能据此判断实际容量。本表采用同一 wenjie 身份的只读账户摘要；该摘要可能有后台统计延迟，本次没有通过写入对象测试可用性，也没有读取其他账户的数据。

主目录的实际分配量为 9,309,057,024 字节（8.670 GiB），主要分布如下。表中父目录互不重叠。

| 目录 | 实际占用 | 主要内容 |
| --- | ---: | --- |
| `/home/wenjie/.vscode-server` | 6.202 GiB | 五版 Server、两版 Codex 扩展、VSIX 安装包、用户状态和 SDK |
| `/home/wenjie/src` | 1.208 GiB | 当前研究仓库、LightGBM 源码与构建结果、NCCL、构建工具 |
| `/home/wenjie/.cache` | 0.966 GiB | 其中约 0.937 GiB 是完整 Python 运行环境 |
| `/home/wenjie/.codex` | 0.120 GiB | 状态、技能、插件副本等 |
| `/home/wenjie/.gitdirs` | 0.119 GiB | 仍登记历史 worktree 的公共 Git 对象库 |
| `/home/wenjie/.local` | 0.046 GiB | 主要为已有可执行工具 |

个人配额比可见主目录多 32,739,328 字节。其中 32,735,232 字节来自 PID 77858 仍映射的已删除 VS Code CLI，可通过 `/proc/77858/exe` 的分配块直接确认；另有 4,096 字节差额未定位，不计入可释放量。该 CLI 退出后才可能释放映射占用，涉及连接生命周期，本次没有停止它。

建议首批处理下表中的 7 个目标。它们均属于 wenjie，位于同一 ext4 文件系统；普通文件链接数均为 1。18:01:24 与 18:06:06 两次清单逐条比较，目标内的路径、类型、大小、分配块、属主、链接数、mtime、inode 和符号链接目标均未变化。

| 编号 | 对象 | 可释放 MiB | 核对依据与影响 |
| --- | --- | ---: | --- |
| C01 | VS Code Server 1.140.0 | 639.64 | 完整旧版安装；LRU 排在后面；未发现运行引用。旧客户端以后再连可能重新下载 |
| C02 | VS Code Server 1.141.0 | 670.27 | 同上；保留更近的 1.141.2 作为回退 |
| C03 | VS Code Server 1.141.1 | 670.29 | 同上 |
| C04 | Codex 扩展 26.1002.51308 | 970.05 | `.obsolete` 明确标记停用，扩展注册表已使用 26.1007.21434；未发现运行引用 |
| C05 | Codex Audio 扩展 26.1002.51308 | 4.50 | 同上；保留当前 26.1007.21434 |
| C06 | 当前 Codex 扩展的 VSIX 安装包 | 352.91 | 19,584 个载荷文件中 19,583 个 SHA-256 一致；package.json 仅多安装器 __metadata，内容等价 |
| C07 | 当前 Codex Audio 的 VSIX 安装包 | 1.76 | 22 个载荷文件中 21 个 SHA-256 一致；package.json 同样仅有安装器元数据差别 |
| **合计** | **7 个目标，无路径重叠** | **3,309.44** | **3.232 GiB，未执行删除** |

精确目标为：

```text
C01 /home/wenjie/.vscode-server/cli/servers/Stable-07f806f999227108933c2e30515b26eecc1fda74
C02 /home/wenjie/.vscode-server/cli/servers/Stable-2a59476c9bfcb90b3ddc372c36762471b7dfad1c
C03 /home/wenjie/.vscode-server/cli/servers/Stable-7baac39ec3ca969dab74ac12c097f6a486e46593
C04 /home/wenjie/.vscode-server/extensions/openai.chatgpt-26.1002.51308-linux-x64
C05 /home/wenjie/.vscode-server/extensions/openai.codex-audio-26.1002.51308
C06 /home/wenjie/.vscode-server/data/CachedExtensionVSIXs/openai.chatgpt-26.1007.21434-linux-x64
C07 /home/wenjie/.vscode-server/data/CachedExtensionVSIXs/openai.codex-audio-26.1007.21434
```

保留 Server 1.142.0（628.32 MiB）和 1.141.2（670.33 MiB），对应目录分别为 `Stable-6d62b1d5dace93a33b3a6d3eca1317bd5e15bcb1`、`Stable-16507d91be0dc1ce4f94c04d4d0430210b8685d9`。五个现存 Server 都有 node、package.json 和 bin/code-server，本次未发现需要按失败安装处理的 staging 目录。

C06、C07 只清理安装包，保留已安装扩展；重新安装时可能需要再下载。它们的载荷比对没有内容差异、没有重复 ZIP 成员名；已安装目录额外包含安装器生成的 `.vsixmanifest`。安装包 SHA-256 和逐类核对结果保存在证据中。安装缓存 `.trash` 中另有约 1.11 MiB 签名包，未计入首批候选。

本次进程检查除进程名称外，还检查了命令参数、cwd、exe、映射和打开文件。公共 `no_references` 检查对上述 Server、旧扩展及整个 CachedExtensionVSIXs 返回通过。可见常驻用户进程主要为两个 VS Code CLI 和用户服务，本次没有看到业务 Python 计算。检查结果只适用于现场时刻，执行删除前仍需重查，防止新的编辑器连接重新使用旧版本。

以下材料应保留，或先完成专门的恢复核验后再讨论清理：

| 对象 | 当前占用 | 判断与条件 |
| --- | ---: | --- |
| `.cache/sirui-f40/python-runtime-cp314-20260911-r02` | 958.97 MiB | pyvenv.cfg 确认是 CPython 3.14.4 环境，包含 pyarrow、numba、llvmlite 等；不能整目录当缓存删除 |
| `src/LightGBM-v4.7.0` | 340.62 MiB | 当前 git status 有修改的子模块和未跟踪 build-cuda-v2，须保留源码、构建结果及未保存成果 |
| `src/nccl-local` | 225.62 MiB | 当前 lib_lightgbm.so 的 NEEDED 包含 libnccl.so.2，RUNPATH 指向此目录 |
| `src/lightgbm-cuda-overlay`、wheel-stage、build-wheels 和构建工具 | 合计约 218 MiB | 属于定制构建和运行材料；本次未完成脱离这些路径的恢复验收，不计入可清理量 |
| `src/sirui-quant-research` | 452.32 MiB | 当前规范 main 运行副本，工作区清洁；保留 |
| `.gitdirs/sirui-quant-research.git` | 122.13 MiB | 仍登记两个 hdd-store 历史 worktree 和 detached HEAD；需保存全部 refs、HEAD 和工作区后依仓库流程处理 |
| `.vscode-server/data/agent-host/sdk-cache` | 305.21 MiB | SDK 运行材料；本次未证明可脱离该目录恢复 |
| `.vscode-server/data/User`、`.codex`、配置、密钥和凭据 | 见完整清单 | 保存会话、索引、状态或认证材料，不整目录删除 |
| pip、uv、小型研究缓存和旧日志 | 收益较小 | 安装缓存与研究材料分别核对；日志和研究证据需先归档回读，不能按目录名批量删除 |

当前研究运行副本为 `/home/wenjie/src/sirui-quant-research`，main 的 HEAD 为 `761d7cc9504096cc9096a5ece7f690ac5fea6461`。历史公共 Git 库仍登记 `/home/wenjie/hdd-store/sirui-quant-research-a4f9d35` 和 `/home/wenjie/hdd-store/sirui-quant-research-zero-pair`。本次只读登记信息，没有声称这些 S3 历史检出已完成内容归档或可删除。

`/tmp` 的 wenjie 顶层路径合计约 20.045 GiB，主要对象如下。表内数字去除了同一目录内的硬链接重复；没有将这些空间并入系统盘候选释放量。

| 对象 | 实际分配量 | 可清理判断 |
| --- | ---: | --- |
| `/tmp/wenjie-sse-original-v2-20261013` | 18.335 GiB，219,234 个普通文件 | 现存清理标记明确保留原始输入、模型、最终输出、逐股收据、独有样本和终态证明。本轮不能整目录清理；需要逐文件验证持久来源或先归档回读 |
| `/tmp/sirui-memory-real-diagnostic-20260916-r02` | 792.61 MiB | 4,752 个 Parquet 路径仅对应 216 个 inode，硬链接都在目录内；用途为派生日桶诊断。未核对持久替代物，需先归档或验证可重建 |
| `/tmp/wenjie-sse-sequence-audit-deps` | 571.36 MiB | 是当天任务的 Python 依赖环境；runtime_cache.json 记录了来源环境差异和官方 wheel 核验，暂保留 |
| `/tmp/wenjie-sse-sequence-audit-pycache` | 46.41 MiB | 内容为 1,604 个 pyc；当前无进程引用，可在确认任务结束、对应源码保留后清理，收益仅影响 tmpfs |
| `/tmp/wenjie-sse-sequence-audit-numba` | 6.77 MiB | 内容为 85 个 nbc 和 63 个 nbi；同上，后续运行需要重新编译 |
| 其他测试缓存、诊断和进度目录 | 见 tmp-and-quota.txt | 本次未对每项完成终态和恢复证明，不按“tmp”或日期直接删除 |

内存诊断目录的逐路径逻辑大小合计约 18.27 GB，但实际只占 831,111,168 字节。把每个路径的大小相加会严重高估释放量。本次核对了 inode、链接数及目录内链接数量，确认没有该目录之外的硬链接；这只解决空间计数，不能替代数据保留判断。

hdd-store 当前约 131.491 GiB，占用主要在 outputs（后台摘要约 134.924 GB）和 .venvs（约 5.702 GB）。本次仅做桶摘要及 outputs/sirui、scratch/sirui 的浅层发现，没有递归扫描整个桶，也没有把名称含 benchmark、scratch、cache 或旧日期的目录直接列为可删。正式结果、代码归档、系统盘归档和环境继续保留；这些对象即使另行清理，也不会增加 ext4 的个人配额余量。

首批执行时，应仅使用 C01—C07 的绝对路径白名单，重新核对属主、文件系统、符号链接、清单及进程引用。按“旧 Server → obsolete 扩展 → 已核验 VSIX”的顺序逐项处理，每项记录实际结果，最后重读 quota，检查保留 Server、当前扩展、用户状态及规范运行仓库。不要使用整个 .vscode-server、.cache、src 或 hdd-store 作为删除目标。当前无需通过清理研究数据来达到至少 3 GiB 的系统盘余量。

采集方法复用了已有能力，未新增业务计算实现：

| 能力 | 复用与验证 |
| --- | --- |
| 既有 collect_inventory.py 的 visit | 原样通过 SSH stdin 执行两次。按 lstat、不跨设备、不跟随符号链接、按 inode 去重并限定 UID 计数；每次约 1.5—1.8 秒，142,936 条记录，无目录读取错误 |
| 既有 collect_process_references.py | 原样采集可访问的进程引用；对不可读的用户管理、PAM 和登录进程，另用公共 no_references 的角色核对规则处理 |
| cleanup_calibration_storage.no_references | 使用服务器已部署版本，login_user 明确设为 wenjie；候选与重点 tmp 目录均通过当前引用检查 |
| cleanup_wangly_s3.Objects.account / request | 复用现有签名和只读账户请求，限定 wenjie 桶及本账户既有认证；没有调用删除入口或输出认证字段 |
| VSIX、tmp 有界元数据补查 | 比对 ZIP 成员 SHA-256、安装器元数据、inode 与链接数，补足通用目录统计无法判断的内容一致性和硬链接计数 |

这些检查以目录元数据和有界文件校验为主，使用低优先级串行探针；未发 SQL、训练、重放或启动 GPU 工作。两次主目录占用一致，候选清单完全一致；完整主目录元数据差异仅涉及 LightGBM Git 元数据目录的 mtime，已单独保留差异记录，不把全目录声称为完全未变。

证据目录为 [2026-10-15-wenjie-storage-audit-evidence](2026-10-15-wenjie-storage-audit-evidence/)：

- `inventory.json.gz`、`inventory-final.json.gz`：完整本地文件元数据；明确跳过 hdd-store 挂载。
- `candidate-summary.json`、`stability-check.json`、`candidate-references.json`：精确候选、空间、稳定性和进程引用。
- `details.json`、`vsix-verification.json`：Server 版本、扩展注册与 obsolete 记录、安装包载荷核验。
- `s3-account.json`、`physical-filesystems.txt`、`final-state.txt`：桶配额、物理盘、个人配额、运行仓库和进程状态。
- `tmp-inventory-summary.json`、`tmp-retention.txt`、`tmp-dependency-cache.json`：tmp 实际占用、原任务保留标记和依赖环境登记。
- `audit-methods.json`、`SHA256SUMS`：采集入口、补充探针和证据哈希。

主会话配置及本轮运行记录均核对为 `gpt-6.1-sol / xhigh`；没有启动子代理或额外 Codex 模型调用。本次交付为排查报告与证据，未提交、推送或同步代码。
