# 沪深四格 GNU/Linux 编译选项

现有 CMake 入口可直接使用 `-DSIRUI_BUILD_POLISH=OFF` 回到各项目原本的编译选项。统一档默认使用 `-march=x86-64 -mtune=generic`。C++ 编译和链接均锁定 `-fno-fast-math -ffp-contract=off`，LTO 也使用相同的浮点选项。代码库原有的 SVML 汇编和 CPU 特性检查仍由各业务入口管理。

| CMake 入口 | 原有 Release 编译与链接 |
| --- | --- |
| `experiments/sse340_cpp` | 页核心显式 `-O3 -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off -march=x86-64 -mtune=generic`。驱动另用 `-Wpedantic`，链接 Parquet、LibArchive、Doris、发布和 guard。页核心链接 Arrow、冻结 OpenBLAS、OpenSSL 和固定 SVML 对象。 |
| `experiments/szse344_cpp` | 既有生产页核心探针使用 C++20、`-O3 -fPIC -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off -march=x86-64 -mtune=generic -pthread`。新 CMake 入口构建同样的五个 Track S 生产宏、冻结数学输入、原生页核心和探针，链接时检查未定义符号。 |
| `experiments/szse344_cpp_driver` | 驱动和静态驱动核心为 `-Wall -Wextra -Wpedantic -fno-fast-math -ffp-contract=off`。驱动通过现有协议子进程或动态库使用 Track S。 |
| `native/sse_calibration_cpp` | C++20 Release，核心和计算测试已设严格浮点参数。复用沪市页核心、Doris、发布和 guard。 |
| `native/szse_calibration_cpp` | C++20 Release，静态核心使用严格浮点参数。流水线启用 `SZSE_CALIBRATION_TRACK_S`，加入冻结 PocketFFT 和 OpenBLAS。 |
| `native/opening_cpp` | `-O3 -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off`，链接冻结 OpenBLAS 和线程库。 |
| `native/object_publication` | Release 按编译器默认优化，合并程序已有严格浮点选项。使用 Arrow、Parquet、CURL、OpenSSL、LibXml2 和 Zlib。 |
| `lv2_snapshot_workspace/native/doris_stream` | C++20 Release，使用 Arrow、OpenSSL 和线程库，`LIVE=ON` 额外链接 pkg-config 提供的 MySQL 客户端。 |

## 本地构建与复跑

`build_pgo_polish.sh` 使用机器已有的 Arrow、PocketFFT、SVML、SciPy LSAP 和 OpenBLAS。输出目录须为当前检出外的全新目录。脚本生成构建和 CTest 日志、Stage 4B 参考库摘要和 ELF 审计。正式工作负载使用现有的入口和输入签名。

```bash
source /opt/sirui-dev/env.sh
export SIRUI_POLISH_BASELINE_SOURCE=/absolute/source/archive-of-97b9493b1
SIRUI_POLISH_JOBS=2 SIRUI_POLISH_LTO_JOBS=2 \
  bash 因子/algobench/scripts/build_pgo_polish.sh /srv/builds/w7-3-new pgo-lto -DCMAKE_BUILD_RPATH="$SIRUI_ARROW_ROOT;${OPENBLAS_LIBRARY%/*}"
```

普通 Linux Git 检出若已持有 `97b9493b1f95c1420e97330d5c5e129ad08130d5` 的完整对象，脚本可就地归档该提交。Windows 链接工作树在 WSL 下可用预先归档的源码，也可用 `SIRUI_POLISH_BASELINE_LIBRARY` 指向同编译器从该源码独立构建的库。分离的 GCC 工具链还应通过 CMake 配置提供对应编译器、运行时搜索路径及系统 SDK。

- `default` 单阶段构建并运行现有离线测试。`off` 用于同输入对照。
- `pgo-lto` 启用 `-flto=auto` 和 `-fno-semantic-interposition`。`SIRUI_POLISH_LTO_JOBS` 可按内存预算限制 LTO 工位。
- `pgo-lto` 在相同构建路径先用 `-fprofile-generate` 编译并跑离线 CTest，再用 `-fprofile-use -fprofile-correction -fprofile-partial-training` 重编。两阶段维持同一编译器、架构和 LIVE 配置。原子计数开销最高的 Stage 4B 和沪市图预算压力回归留到产物验收阶段，冻结面板、定参夹具和两市驱动离线链参与训练。未执行的翻译单元保留缺 profile 诊断，profile 的 CFG 或计数不匹配会终止构建。
- 消融可直接用 CMake 的 `SIRUI_BUILD_POLISH_LTO` 和 `SIRUI_BUILD_POLISH_ISA`。后者的 `tune-native` 保留 x86-64 指令集并使用本机调优，`v3` 和 `native` 会提高最低 CPU 要求。发布脚本固定使用 `generic`，其他架构档需经目标机和逐位验收后再部署。
- CTest 从空环境和 `PATH=/nonexistent` 启动。发行脚本只使用仓库自带的离线、回环和固定数值夹具。全量沪市 Stage 4B 对照由各自独立库提供。跨编译档比较还需核对 Track S 冻结面板和百万行逐订单 IPC。

## 真机环境

在已有 E1 用户态 sysroot 的 GCC 15.2、Arrow 25、Oracle 客户端环境里，先加载其 `env.sh`。冻结数学路径使用同一台机器上已验签的版本。下例的 guard 与现有账户锁、交易窗口及收据约定一致。真实环境的活动窗口和内存额度仍由 guard 管理。

```bash
source "$HOME/src/sirui-cpp-sysroot/env.sh"
export ARROW_INCLUDE="$SIRUI_ARROW_ROOT/include"
export ARROW_LIBRARY="$SIRUI_ARROW_ROOT/lib/libarrow.so"
export DORIS_STREAM_BUILD_LIVE=ON
export SIRUI_POLISH_JOBS=4 SIRUI_POLISH_LTO_JOBS=4
export POCKETFFT_SOURCE SVML_SOURCE OPENBLAS_LIBRARY SCIPY_LSAP_SOURCE
export SIRUI_OUTPUT_ROOT=/tmp/"$USER"-w7-3-guard-receipts
/absolute/bin/sirui_guard run --name w7-3-pgo \
  --cpu-quota 1600% --memory-max 100G --memory-swap-max 0 \
  --manifest-out /absolute/run/w7-3-pgo.pointer --log /absolute/run/w7-3-pgo.log \
  --watchdog-cpu-progress -- /bin/bash "$PWD/因子/algobench/scripts/build_pgo_polish.sh" \
  /tmp/"$USER"-w7-3-pgo pgo-lto "-DCMAKE_BUILD_RPATH=$SIRUI_CPP_BUILD_RPATH;${OPENBLAS_LIBRARY%/*}"
```

`LIVE=ON` 会在两个阶段都链接 MySQL 传输层。训练入口仍限离线 CTest。产物验收使用清空库搜索环境后的 `ldd -r`，并检查 `libpython`、缺少依赖和未解析符号。

## WSL 离线验收

在 Debian 12 / WSL2 中使用 GCC 12.2.0 与 GCC 15.2.0、Arrow 25 和冻结数学依赖。每个档位都使用同编译器从 `97b9493b1f95c1420e97330d5c5e129ad08130d5` 独立重建的沪市 Stage 4B 参考库。构建和测试运行在仅有回环接口的网络命名空间，`DORIS_STREAM_BUILD_LIVE=OFF`。WSL GCC 15 使用本地 Conda 工具链和 Debian 系统 SDK 路径，冻结文件中的 GCC 15 弃用诊断保留为警告。LTO 本地限 2 个工位。收窄训练夹具后复用了插桩构建树，旧计数单独保留，重新训练再完成最终构建。

| 检查 | GCC 12.2 默认 | GCC 15.2 默认 | GCC 12.2 PGO+LTO | GCC 15.2 PGO+LTO |
| --- | ---: | ---: | ---: | ---: |
| 沪市因子 CTest，含 Stage 4B `all` | 13/13 | 13/13 | 13/13 | 13/13 |
| 沪市定参 CTest，含嵌套因子合同 | 14/14 | 14/14 | 14/14 | 14/14 |
| 深市 Track S 冻结套件 | 28/28 | 28/28 | 28/28 | 28/28 |
| 百万行逐订单 IPC，1、4、16 工位 | 3/3 | 3/3 | 3/3 | 3/3 |
| 深市因子驱动 / 深市定参 / Doris | 3/3 · 3/3 · 4/4 | 3/3 · 3/3 · 4/4 | 3/3 · 3/3 · 4/4 | 3/3 · 3/3 · 4/4 |
| Opening / Object Publication | 1/1 · 1/1 | 1/1 · 1/1 | 1/1 · 1/1 | 1/1 · 1/1 |
| `ldd -r` 动态 ELF，含 16 个 CMake 探针 | 78/78 | 78/78 | 78/78 | 78/78 |

Stage 4B 对称与非对称全评分分别核对 522,776 和 2,331,356 个浮点字段，三档工位均为 0 ULP。深市每次逐订单 IPC 含 345,699,440 字节，SHA-256 均为 `79d0fa5d9a040ff587d2950752fe0078b50f7bf053f0696b1f528eca5ccab51d`。两版 GCC 的优化器查询均确认 associative、reciprocal、unsafe math 关闭，FP contraction 为 `off`。

真机 Oracle `libmysqlclient.so.24`、账户 guard scope 与第三方分配器的现场行为尚未验证。当前 WSL 环境只有 MariaDB 客户端和 glibc 分配器。

## 固定核消融

每格使用同一离线夹具。沪市因子重复 64 次冲击响应压力夹具，沪市定参使用单日 F40 图预算夹具，深市因子使用 24 股离线页回放，深市定参使用 2,200 单的密集 BBO 夹具。用 `taskset` 固定到 CPU 30、24/26/28/30、或 0 至 30 的偶数 CPU，分别对应 1、4、16 个物理核。每组按 ABBA 运行，取两次墙钟中位数。所有组内和跨工位的输出摘要一致。

每格按 1 / 4 / 16 工位列出墙钟缩短率，正值表示耗时下降。† 表示同组两次基线墙钟之差达到其中位数的 25%。120 组中有 28 组达到该阈值，最高 80.1%。同机负载和重复次数限制了对小幅增益的判断。

| GCC | 业务格 | A · 本机调优 | B · LTO | C · 在 LTO 上增加 PGO | B+C · PGO+LTO | D · glibc 两个 arena |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 12.2 | 沪市 340 因子 | +1.3% / +2.5% / -8.0% | +4.3% / +1.4% / +2.3% | +5.7% / -0.5% / +3.4% | +8.8% / -10.3%† / +13.0% | -0.2% / +13.6% / +0.4% |
| 12.2 | 沪市定参 | +10.5% / +9.7% / -1.6% | -5.6% / -1.0% / -13.9% | +6.0% / -5.7% / +0.8% | +10.7% / +29.0%† / -8.5%† | -7.7%† / -2.6%† / -25.6%† |
| 12.2 | 深市 344 因子 | +18.5%† / +4.8% / +6.9% | -0.8% / -8.1% / -3.5% | +29.2% / +13.2% / +9.0% | +50.7% / +17.7%† / -69.5% | -44.8% / +12.9%† / +1.7% |
| 12.2 | 深市定参 | -4.8%† / -26.5% / -1.9% | -16.9% / -14.3% / -20.1% | +21.7% / +20.7% / +23.6% | -4.5% / -3.4% / -1.0% | +17.0%† / -15.0%† / -13.6%† |
| 15.2 | 沪市 340 因子 | -5.6%† / +0.6% / +3.9% | +10.1%† / +2.0% / -2.6% | +1.5% / -1.3% / -2.8% | +1.6%† / 0.0%† / -28.9%† | +2.1% / +14.5% / +4.5% |
| 15.2 | 沪市定参 | +1.3% / -4.5% / +10.6% | +3.1% / -2.5% / -3.0% | +18.1%† / -4.7% / +0.6% | -5.8%† / -1.0%† / +30.9%† | -22.3% / -7.9% / -185.5% |
| 15.2 | 深市 344 因子 | +13.6% / +11.2% / +4.7% | +21.2%† / +3.2% / +6.1%† | +22.6% / -33.0%† / +2.9% | +13.0% / +0.8% / +7.3% | +3.6% / -13.8%† / +30.7% |
| 15.2 | 深市定参 | +7.4% / +0.5% / -6.8% | -3.6% / -27.5%† / +14.3% | +10.6% / +9.0% / -30.2% | +6.0% / -16.7% / -17.5% | +5.7%† / -5.2% / -0.7% |

A、B、B+C 的基线是 generic 默认档。C 使用相同的 LTO 和 ISA，比较 profile 的增量。D 用同一默认二进制对照 glibc 默认配置与 `MALLOC_ARENA_MAX=2`。本地缺少可加载的 jemalloc、mimalloc 和 tcmalloc。

深市因子的其他 ISA 消融也对齐了输出摘要。

| GCC | ISA | 1 / 4 / 16 工位 |
| --- | --- | ---: |
| 12.2 | `v3` | +13.7% / -2.2% / -22.3% |
| 12.2 | `native` | +7.6%† / -36.1% / -10.6% |
| 15.2 | `v3` | +9.2% / -11.8%† / -2.3%† |
| 15.2 | `native` | +16.9% / +13.6% / 0.0% |

各档的墙钟变化随编译器、负载和工位而异。默认构建保留 generic 与 glibc 默认分配。PGO+LTO 作为单独构建档保留。
