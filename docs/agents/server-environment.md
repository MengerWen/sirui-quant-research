# 服务器默认 Python 环境

启动服务器 Python、部署依赖或排查环境故障时，使用本说明。公司资源、交易窗口、源码分发与持久化仍执行根 `AGENT.md`。

## 默认入口

在 `/home/<账户>/src/sirui-quant-research` 执行 `source scripts/server-env.sh`。未显式设置 `SIRUI_VENV` 时，入口调用 `prepare_server_environment.py --ensure`，选择当前锁文件对应的本地 venv，再激活。`python`、`python -m pip` 及包的命令入口使用同一环境。

本地目录由 `prepare_server_environment.default_root()` 统一计算，身份绑定 `requirements/server-py314.lock` 的 SHA-256。持久包来源仍在 `/home/<账户>/hdd-store/.venvs/sirui`；默认 Python 从本地文件系统启动，避免 site 初始化枚举 S3FS 的环境目录。

既有 shell 若还保留旧默认值，先执行 `deactivate`（仅在函数存在时），再 `unset SIRUI_VENV`，然后重新 source。显式设置的其他 `SIRUI_VENV` 沿用操作者选择；设为空表示使用基础解释器，不激活项目环境。审计历史 S3 环境时使用显式路径，并为启动探针设超时。

## 构建与复核

默认构建读取完整锁文件，复用公共 RECORD 验证与对象传输。每个包文件的源字节和本地字节均按安装记录核对；只复制已确认的环境对象，不枚举整个桶。五个项目按当前规范检出做可编辑安装，命令入口从安装元数据生成。

来源文件损坏时，保留带包名、路径、错误类型和锁文件身份的完整核验回执。`prepare_server_environment.SMALL_WHEEL_REPAIRS` 中已登记的小包可从既定清华镜像恢复：每个 wheel 不超过 1 MiB，累计不超过 16 MiB；pip 引导复用已部署 uv，版本取现有 pip 的明确版本号。恢复凭证绑定锁定版本、wheel 和安装记录哈希，重复核验继续读取同一恢复来源。读取错误、缓存损坏、未登记的大包或锁文件变化均停止。一次 ensure 最多进行一轮完整核验和一轮已确认小包恢复，原 S3 来源保持原样。

验收包含 `python -m pip check`、`audit_server_environment.py` 的依赖导入、五个可编辑项目、torch CPU 小样本，以及完整包记录。成功后提交 `COMPLETE.json`，绑定锁文件、包核验、环境审计、激活脚本、命令入口和包恢复来源清单的内容哈希。解释器已存在但激活脚本缺失时，复用标准库 venv 补齐启动文件，保留已安装包；未取得完整凭证的环境不能作为默认值。热启动检查完成凭证；正式计算仍须记录其实际解释器、包版本和来源身份。

重建时若 pip 的 editable 构建子进程入口缺失，按持久来源明确的 pip 版本与 RECORD 恢复其文件，逐文件核对 SHA-256；已有缓存字节不符时停止。恢复上限64MiB，来源版本和核验结果分别记录于环境根的 `pip-source.lock`、`pip-runtime-cache.json`，不改持久环境。

`/tmp` 环境可重建，系统重启后若热目录丢失，默认入口按同一合同重新建立。它是有持久来源的运行组件，有正在运行的解释器、映射或后续任务依赖时继续保留。它不是原 20 包、2 GiB 的 model328 依赖缓存，两种凭证按各自读取接口使用。

## 安装、关键变量与凭据

获准首次部署或更新 requirements/pyproject 后，在对应服务器运行副本执行 `bash scripts/install-server-environment.sh`。安装器只允许 `https://pypi.tuna.tsinghua.edu.cn/simple`，以进程锁串行修改统一环境，安装 `requirements/server-py314.lock` 后重新 editable 安装五个仓库子项目，并输出环境和 import/CPU smoke 证据。禁止在 smoke、stage launcher 或模型代码中临时 `pip install`。

Python 3.14 的清华 PyPI `torch` Linux wheel 是 CUDA 13 build，并声明 CUDA 用户态依赖；统一环境可以具备 CUDA 能力。2026-10-19 时 Open5m ML 方法合同仍固定 CPU、单模型单线程。是否启用 GPU 必须在计算资源配置阶段单独决定，不得因 `torch.cuda.is_available()` 为真而自动切换。

`scripts/server-env.sh` 设置的关键变量：

- `SIRUI_REPO_ROOT`：自动解析为当前仓库根目录。
- `SIRUI_DB_LOGIN_PATH=l2`：MySQL 客户端登录配置；其中应包含 Doris 端口 `9030`。
- `SIRUI_DB_NAME=l2`：Doris 数据库。
- `SIRUI_OUTPUT_ROOT`：默认 `$HOME/hdd-store/outputs/sirui`，保存持久结果与运行证据。
- `SIRUI_SCRATCH_ROOT`：默认 `$HOME/hdd-store/scratch/sirui`，保存有恢复用途的持久中间数据。

账户配额、程序内存预算与 guard 限额含义不同；并发应按该账户所有任务的实际占用设计，不能按整机资源设置。

真实凭据由 `mysql_config_editor` 维护在服务器用户目录的登录配置中，不写入 Git。`RQDATAC_CONF` 同样只从仓库外、权限为 `600` 的文件载入。服务器尚未建立 `l2` 登录项时，由本人在服务器终端交互式设置（主机名和密码不要写入脚本或聊天记录）：

```bash
mysql_config_editor set --login-path=l2 --host='<Doris 主机>' --user='<只读用户>' --port=9030 --password
```

## 空间与运行边界

每账户环境热空间上限 8 GiB；构建在 16 核、32 GiB、swap 0 的 guard 内，保留交易窗口冻结机制。包复制最多 16 路，原结构定参缓存的默认并发仍为 4。每次构建有独立日志、guard 清单和损坏回执，失败后复用已核验字节。

环境与计算工作集共同计入账户预算：业务 guard 上限仍为 100 GiB；环境最多 8 GiB，另给解释器之外的进程和账户开销留余量。个人 ext4 至少保留 1 GiB，环境展开与安装峰值另行预留。S3 来源、热环境和个人系统盘分别计量。

部署环境只建立依赖与启动能力，不启动 SQL、因子、定参或模型任务。环境正常也不能替代参数来源、科学合同、输入覆盖及全期存储准入。

## 常见运行暗礁与隔离核验

1. **`COMPLETE` 不等于环境健康**：`scripts/server-env.sh` 正常激活的 `COMPLETE` 快路径仅查脚本与解释器存在，`/tmp` 老化可能导致包载荷静默缺失。正式任务启动前须用绝对路径解释器加 `-B` 实测 `import pyarrow, pyarrow.parquet, numpy`。
2. **`run_guarded.py` 输出根与共享锁路径分离**：`--manifest-out` 仅写指针，guard 回执默认落盘至正式仓 `.local-output/`（ext4 上）；要求 ext4 零净增的任务调用 `run_guarded.py` 时须显式设置 `SIRUI_OUTPUT_ROOT=/tmp/<任务热区>/guard-output`，同时**保留账户默认 `SIRUI_SCRATCH_ROOT`**，防止共享 `heavy_task` 互斥锁（位于 `SIRUI_SCRATCH_ROOT/locks/`）与账户共享锁错位（`SIRUI_GUARD_LOCK_ROOT` 无效）。
3. **Partial clone 远端只读查 Git 防写 ext4**：服务器正式检出采用 `blob:none` partial clone，远端执行 `git show` / `git cat-file` 等命令会触发按需 promisor fetch 并向 `.git/objects/pack/` 写入 ext4。查历史代码优先在本地主仓执行；必须在远端只读查 Git 时强制加 `GIT_NO_LAZY_FETCH=1`。
4. **双机 `hdd-store` S3FS 权限与 MinIO 跨桶隔离**：S3FS 挂载视图对部分历史目录返回 `Permission denied` 不代表 S3 对象缺失，改走本账户原生 S3 只读入口（boto3/仓库 S3 工具）核验；`wenjie` 与 `wangly` 跨桶原生 MinIO 凭据隔离，跨账户数据任务须分别核对本桶可达性，不默认跨桶直读。
5. **四重反查不完整即保留原位**：执行 `storage_lifecycle_cli` 四重反查时若 `formal-results` 因历史断链或权限返回 `complete=false`，未获专门授权处理索引前维持候选目录原位，不得跳过反查强移或删除。
