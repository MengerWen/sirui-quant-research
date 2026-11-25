# E1 双机用户态 C++ 工具链验收

验收日期为 2026-11-25（北京时间）。涉及 `wenjie@dataserver-1` 和 `wangly@dataserver-2`。两台均为 Ubuntu 26.04 LTS amd64，原生编译器为 GCC 15.2.0。正常运行副本和临时验收源码使用同一个 Git 提交 `a1775aa0947f2be23dea61edf311e5b397ee72e3`。

## 代码与资源

| 账户 | 同步前的运行副本 HEAD | 快进后的 `main` |
| --- | --- | --- |
| wenjie | `df42fd096b34700b70d5f36f6469209e4c0bfb38` | `a1775aa0947f2be23dea61edf311e5b397ee72e3` |
| wangly | `f84378776de8903faaa7f43f5dc00a4c7dcb1cec` | `a1775aa0947f2be23dea61edf311e5b397ee72e3` |

通过各仓现有 GitHub transport 核对远端 `main`。对两账户检查工作区、ignored 文件、worktree、子模块，以及进程的命令行、工作目录、映射和文件描述符。使用 `git merge --ff-only <SHA>`，复核分支、工作区和三份代理入口文档。验收从同一提交归档所需的源码和固定夹具到各自的 `/tmp/<账户>-e1-smoke/source`。

编译和离线测试在项目 `run_guarded.py` 管理的账户 scope 内串行运行。两个 scope 的 `cpu.max` 都为 `400000 100000`，`memory.max` 为 8 GiB，`memory.swap.max` 为 0。CMake 与 Ninja 每次构建均使用 `--parallel 4`。测试输入仅为仓库自带的固定夹具及其冻结依赖，未启动历史因子计算、训练或正式发布。

## 安装与依赖

- 两台都从已配置的 Ubuntu 镜像串行下载 22 个锁定版本的包，使用 `apt-get download` 与 `dpkg-deb -x` 在用户态展开。包版本清单的 SHA-256 均为 `04f8312cefd280aa1d637efdb150be636c2830834ac2e53c2819bd242dcb0788`。包含 CMake 4.2.3、Ninja 1.13.2、pkgconf 2.5.1、Oracle MySQL 8.4.13 开发包及 `libmysqlclient.so.24`。为两市驱动和 CMake 补了 LibArchive 开发包与运行库、JsonCpp 和 RHash 运行库。
- 七个 `pkgconf --variable=prefix` 检查均指向各账户的 `$HOME/src/sirui-cpp-sysroot/usr`，覆盖 `mysqlclient`、`libcurl`、`libxml-2.0`、`openssl`、`zlib`、`libzstd`、`libarchive`。环境入口是 `source "$HOME/src/sirui-cpp-sysroot/env.sh"`。从 CMake 调用处传入 `-DSIRUI_ARROW_ROOT="$SIRUI_ARROW_ROOT"`、`-DDORIS_ARROW_SDK="$DORIS_ARROW_SDK"` 和 `-DCMAKE_BUILD_RPATH="$SIRUI_CPP_BUILD_RPATH"`。
- Debian 将 `opensslconf.h` 和 `configuration.h` 装在 multiarch include 下。sysroot 在通用 OpenSSL include 下补相对软链，两账户均以 GCC 实测可以展开 `<openssl/evp.h>`。两账户的 `env.sh` 字节一致。检查未发现悬空软链或遗留静态库。
- Arrow 和 Parquet 均为服务器锁定的 pyarrow 25.0.0，两个账户的动态库字节一致。无版本库名和对应 SONAME 通过软链指向现有热环境。wangly 也直接链接 wheel 的头文件。wenjie 的热环境缺头文件，脚本从其持久 wheel 逐文件按 `RECORD` 校验，补齐 457 个头文件到系统盘的 sysroot，再由 `arrow-sdk/include` 链接。两台现有 Python 环境不需要改动。热环境重建时仍需使用同一锁对应的位置。
- 按路径排序后计算的全套 Arrow/Parquet 头文件 SHA-256 清单摘要，两台均为 `4293d470f63cc64bb0f60c56ff6fa507488c2fc7e2d88b7d722725a12eafe452`。`libarrow.so.2500` 的 SHA-256 为 `b51944563a2dca6280fdf575cb3ae07be528802d312806e553f9c748b0a38406`，`libparquet.so.2500` 为 `5ced45a4a4e7ed023ca70cf4b2544f82afe4b0fcf3da90b5f65b0916a00f99c5`。
- 两台用本交付脚本分别复跑一次。已有安装经过包清单、Arrow 链接和动态依赖验证，大小保持一致，复跑无需下载。

## GCC 15 构建和无 Python 验收

基线的 `std::string == const nlohmann::json` 在 GCC 15 默认配置下编译失败，最小复现确认 `-DJSON_HAS_THREE_WAY_COMPARISON=0` 可恢复可用的比较重载。构建时在 CMake 的 `CMAKE_CXX_FLAGS` 传入该宏。沪市原生探针另加 `-Wno-error=deprecated-declarations`，让 GCC 15 的 `std::filesystem::u8path` 弃用诊断保留为警告。两项都作用于临时构建，验收使用的 C++ 源码和仓库 CMake 文件保持原样。curl 由 CMake `FindCURL` 模块从 sysroot 定位。

两台都从 `env -i` 审计 ELF 依赖，`ldd` 使用系统工具路径且未传 `LD_LIBRARY_PATH`。表中二进制均无 `libpython`、无 `not found`。测试从 `env -i PATH=/nonexistent` 执行。部分 CTest 调用为本地 CMake 工具设置了 sysroot 库路径。A2 的文件后端、A3 的直接自测、A1 MySQL helper 以及 B2 子进程验证不使用该库搜索变量。

| 目标 | 原生构建与离线证据 |
| --- | --- |
| A1 Doris | 构建 `doris_stream`、`doris-stream`、`doris_stream_mysql`。启用 `DORIS_STREAM_BUILD_LIVE=ON`，helper 的 `ldd` 实际解析到本账户 sysroot 的 Oracle `libmysqlclient.so.24`。2 项冻结计划与 CLI 合同通过。空 PATH 下 helper 无参数时以状态 1 拒绝参数，在连接前退出。 |
| A2 对象发布 | 构建 `sirui_object_publication`、`sirui_object_publish`、`merge_factor_panels`。文件后端 `put → verify → stage` 均返回 34 字节，SHA-256 为 `c9303e9caa4c51ee87dcca96c5d7c42f62d1049dc109037ed3ae08561883bbab`，回读逐字节相等。合并器返回 Arrow 25.0.0 和同一源码指纹，两市测试均实际使用合并器。完整 S3 模拟合同失败，原因见下文。 |
| A3 资源守护 | 构建 `sirui_guard`。直接 `self-test` 和 CTest 的 `native-contract` 均通过，覆盖命令、资源限制、日历、收据、锁和暂停计时。 |
| B2 深市 | 构建 `szse344_driver` 和 `szse344_page_probe`。探针复用仓库已有 GCC 编译配方和冻结的 PocketFFT、SVML、SciPy LSAP、NumPy OpenBLAS 输入。`szse344-offline-chain` 及真实 Track S 探针支路通过，股票身份、因子面板和审计与冻结参考一致。CTest 用时 wenjie 0.94 秒、wangly 1.44 秒。 |
| B1 沪市 | 构建 `sse340_driver` 和 `sse340_page_probe`。启用 `SSE340_BUILD_DRIVER` 和合同夹具，使用冻结的同组数学依赖。两台各通过 7 项合同，覆盖阶段 2a–2d、阶段 3 流式和离线、阶段 4a 流程，CTest 用时 wenjie 10.42 秒、wangly 18.89 秒。 |

两台的 `object_publication_end_to_end` 都在首个本机 S3 模拟 PUT 失败。诊断读取了 libcurl 8.18.0 的错误缓冲，返回 `Cannot use sigv4 authentication with path-as-is flag`。冻结源码的 S3 请求同时设置 `CURLOPT_AWS_SIGV4` 和 `CURLOPT_PATH_AS_IS`。文件后端冒烟及两市驱动的文件后端回放有独立结果，S3 合同仍待通过。

## Doris 元数据

北京时间 17:03:58 在 wenjie 使用现有 Oracle MySQL 客户端与 `--login-path=l2` 顺序执行三个 `DESCRIBE`，返回列定义。

| 表 | 字段与实际类型 |
| --- | --- |
| 三张表共有 | `date DATE`、`code CHAR(6)`、`data_time DATETIME(3)`、`channel_no INT`、`seq LARGEINT`、`qty BIGINT`、`received_time DATETIME(6)`、`side CHAR(1)`、`source_sha256 CHAR(64)`。仅 `side` 可空。 |
| `l2.order` 独有及计价字段 | `price DECIMAL(18,4) NOT NULL`、`order_id LARGEINT NOT NULL`、`ord_type CHAR(1)` 可空。 |
| `l2.trade` 独有及计价字段 | `price DECIMAL(18,4) NOT NULL`、`bid_id LARGEINT NOT NULL`、`ask_id LARGEINT NOT NULL`。 |
| `l2.cancel` | 另有 `order_id LARGEINT NOT NULL`。该表没有 `price` 列。 |

## 配额与清理

两台 `quota -w` 的 `/dev/sdi2` 均显示软硬配额 10,000,000 KiB（约 9.54 GiB）。该命令同时产生 tmpfs 的 `Cannot stat()` 提示，以下配额只取 ext4 的有效行，热暂存的占用用 `du` 独立核对。

| 账户 | 同步和安装前已用 KiB | 已同步、安装前已用 KiB | 清理后已用 KiB | 清理后剩余 GiB | 保留 sysroot 实际分配字节 |
| --- | ---: | ---: | ---: | ---: | ---: |
| wenjie | 8,112,064 | 8,120,080 | 8,215,900 | 1.70 | 98,111,488（93.57 MiB） |
| wangly | 6,654,596 | 6,655,660 | 6,745,820 | 3.10 | 92,327,936（88.05 MiB） |

- 安装前按每账户最多 180 MiB 的 ext4 额外占用和 1 GiB 保留余量准入。两台解包、裁剪前分别测得 125,759,488 B（wenjie）和 125,751,296 B（wangly）。每台下载缓存占用 29,990,912 B，位于 tmpfs，安装后已删除。sysroot 最终低于 180 MiB，文件的逻辑大小分别是 82,622,440 B 和 77,970,497 B（含目录及软链条目）。
- 检查无进程引用后删除各自的 `/tmp/<账户>-e1-smoke`，复核路径缺失。wenjie 释放 272,941,056 B tmpfs 分配量，含 3,677 个普通文件、264,311,033 B 普通文件逻辑字节。wangly 释放 272,789,504 B tmpfs 分配量，含 3,666 个普通文件、264,192,237 B 逻辑字节。最终配额读数分别取自 17:26:16 和 17:23:32。这些 tmpfs 释放量与个人 ext4 配额分开计量。
- 本地删除 4 个临时文件，共 20,768 B 逻辑字节。服务器保留 `$HOME/src/sirui-cpp-sysroot` 给后续构建使用，验收证据保留于本报告。S3 新增写入为零。尚未通过的验收为 A2 模拟 S3 签名请求。
- 安装脚本与报告提交于本地 `t3/e1-server-cpp-sysroot`，GitHub 推送未执行。两台正常运行副本已同步到 GitHub 原有的 `a1775aa09`。交付改动中 `.cpp/.hpp` 和 `.py` 都为 +0/-0。
