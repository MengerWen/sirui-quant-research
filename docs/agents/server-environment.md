# 服务器默认 Python 环境

启动服务器 Python、部署依赖或排查环境故障时，使用本说明。公司资源、交易窗口、源码分发与持久化仍执行根 `AGENT.md`。

## 默认入口

在 `/home/<账户>/src/sirui-quant-research` 执行 `source scripts/server-env.sh`。未显式设置 `SIRUI_VENV` 时，入口调用 `prepare_server_environment.py --ensure`，选择当前锁文件对应的本地 venv，再激活。`python`、`python -m pip` 及包的命令入口使用同一环境。

本地目录由 `prepare_server_environment.default_root()` 统一计算，身份绑定 `requirements/server-py314.lock` 的 SHA-256。持久包来源仍在 `/home/<账户>/hdd-store/.venvs/sirui`；默认 Python 从本地文件系统启动，避免 site 初始化枚举 S3FS 的环境目录。

既有 shell 若还保留旧默认值，先执行 `deactivate`（仅在函数存在时），再 `unset SIRUI_VENV`，然后重新 source。显式设置的其他 `SIRUI_VENV` 沿用操作者选择；设为空表示使用基础解释器，不激活项目环境。审计历史 S3 环境时使用显式路径，并为启动探针设超时。

## 构建与复核

默认构建读取完整锁文件，复用公共 RECORD 验证与对象传输。每个包文件的源字节和本地字节均按安装记录核对；只复制已确认的环境对象，不枚举整个桶。五个项目按当前规范检出做可编辑安装，命令入口从安装元数据生成。

来源文件损坏时，保留带包名、路径、错误类型和锁文件身份的完整核验回执。已确认的 packaging、tabulate、fastjsonschema 小包可从既定清华镜像恢复：每个 wheel 不超过 1 MiB，累计不超过 16 MiB；pip 引导复用已部署 uv，版本取现有 pip 的明确版本号。读取错误、缓存损坏、未登记的大包或锁文件变化均停止。一次 ensure 最多进行一轮完整核验和一轮已确认小包恢复，原 S3 来源保持原样。

验收包含 `python -m pip check`、`audit_server_environment.py` 的依赖导入、五个可编辑项目、torch CPU 小样本，以及完整包记录。成功后提交 `COMPLETE.json`，绑定锁文件、包核验、环境审计和命令入口清单的内容哈希。热启动检查完成凭证；正式计算仍须记录其实际解释器、包版本和来源身份。

`/tmp` 环境可重建，系统重启后若热目录丢失，默认入口按同一合同重新建立。它是有持久来源的运行组件，有正在运行的解释器、映射或后续任务依赖时继续保留。它不是原 20 包、2 GiB 的 model328 依赖缓存，两种凭证按各自读取接口使用。

## 空间与运行边界

每账户环境热空间上限 8 GiB；构建在 16 核、32 GiB、swap 0 的 guard 内，保留交易窗口冻结机制。包复制最多 16 路，原结构定参缓存的默认并发仍为 4。每次构建有独立日志、guard 清单和损坏回执，失败后复用已核验字节。

环境与计算工作集共同计入账户预算：业务 guard 上限仍为 100 GiB；环境最多 8 GiB，另给解释器之外的进程和账户开销留余量。个人 ext4 至少保留 3 GiB。S3 来源、热环境和个人系统盘分别计量。

部署环境只建立依赖与启动能力，不启动 SQL、因子、定参或模型任务。环境正常也不能替代参数来源、科学合同、输入覆盖及全期存储准入。
