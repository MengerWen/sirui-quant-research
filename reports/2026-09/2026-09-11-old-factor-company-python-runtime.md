# 公司服务器正式评分 Python 运行环境

正式 CPU 评分使用公司服务器上的已校验依赖副本：

`/home/wenjie/.cache/sirui-f40/python-runtime-cp314-20260911-r02`

原环境为 `/home/wenjie/hdd-store/.venvs/sirui`，位于 S3FS。副本位于 `/dev/sdi2` 的 ext4，复制并校验现有 CPU 依赖，未安装或升级包；排除 Torch、NVIDIA、Triton、CUDA 发行包及字节码缓存。原环境保留，用于明确需要 GPU 的独立探针。

复制收据为 `/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/python-runtime-stage-r02/result.json`。共 22,270 个文件，4 KiB 向上取整的文件容量估计为 943,177,728 字节；逐文件清单身份为 `5a48ad07ff1ce19cf118edf10173a8568e01e77f25e9648eb09aaa6595f5de29`。rsync 内容复核无差异，保留发行包版本与原环境逐项一致，解释器为 Python 3.14.4。

该磁盘实行账号配额。复制前剩余 1,567,051,776 字节，预检要求复制后至少留下 300 MiB；复制后观察到剩余 597,580 KiB。文件系统整体空闲不能代替账号配额。首次完整环境复制触发配额，审计保留在 `python-runtime-stage-r01`；仅清除了该次未完成副本，原环境及因子产物未改动。

复制受 heavy_task、100 GiB 和原 watchdog 保护：guard 253.6763 秒、CPU 6.0865 秒、内存峰值 2,018,758,656 字节，无 swap、OOM 或 guard 触发。该一次性复制耗时单独记录，不算因子业务耗时。

`55289d4708ee414a77c9cb5218ad95d597378fa9` 在该副本上的公司 Linux 回归为 534 passed、无跳过，pytest 46.37 秒，外层 49.7939 秒。证据在 `old-factor-bank/linux-tests-55289d47.log`、同名 JSON 及 guard 目录。正式启动将收据、实际解释器、prefix 和版本写入身份；运行设置 `PYTHONDONTWRITEBYTECODE=1`，每轮 JIT 与评分中间文件仍使用公司 `/tmp`，由业务 100 GiB guard 约束。该环境验证不等于整库 300 秒验收。
