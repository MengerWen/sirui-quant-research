# 开发工具、诊断与提交护栏工作流

双端工具已零污染隔离部署（Windows：`D:\DevEnv\Tools`；双服务器：`~/.local/bin`，非登录 SSH 调用请使用绝对路径）。本页按场景给出唯一首选入口，CPU 混合栈与 `run_guarded.py` 热诊断详见 [C++ 迁移规约](cpp-migration.md#chronon-混合栈剖析与线上热诊断)。

## 场景触发路由

| 场景 | 首选命令 |
| --- | --- |
| 速度门失败自动诊断桥（核数/内核态/外推内存 `> 85 GiB`） | `python scripts/verify_guard_efficiency.py --guard-json <guard.json> [--target-wall-seconds <s>] [--memory-scaling streaming_bounded\|resident_linear] [--gate-memory-units <n> --full-memory-units <N>] [--second-gate-memory-bytes <B> --second-gate-memory-units <n2>]`（墙钟达标时效率项转入 `advisories`；`pure_cpp` 推荐 `chronon-aid --native-only`） |
| Parquet / 原生 MinIO 秒查与对账（省 Token 紧凑表） | `sirui-duckdb schema\|inspect\|diff <uri>` 或 `sirui-duckdb query "<sql>"` |
| 提交前 Python + C++ 防呆（自动由本地 `pre-commit` 触发） | `python scripts/check_guardrails.py --staged`（或 `--all`） |
| C++ 越界 / 未定义行为 / 竞态检查（通用旗标注入 + ELF 符号反假绿） | `sirui-dev sanitize [--tsan] [--cmake-arg -D...] <cmake_dir\|src.cpp> [-- <ctest_args...>]` |
| 纯 C++ 二进制峰值内存剖析（自动 `addr2line` 反混淆） | `sirui-dev tcmalloc -- <cpp_bin> [args...]` |
| 混合期 Python + `.so` 峰值内存火焰图（支持透传锁环境 `"$PY"`） | `sirui-dev mem [--follow-fork] -- "$PY" script.py [args...]` |
| 0% CPU 假死现场免 `ptrace` 急救 | `sirui-dev hang <pid>`（guarded 任务再接 `chronon-aid inspect --pid <pid>`） |
| C++ 编译加速（本机固定目录；服务器仅限同目录重复编译） | Windows 默认经 `CMAKE_CXX_COMPILER_LAUNCHER` 启用；服务器按需显式设 `SIRUI_USE_SCCACHE=1` 后 `source scripts/server-env.sh` |
| 工具健康检查与 `ext4` 配额水位 | `sirui-dev doctor` |

## 四条硬红线

1. **DuckDB 2.0.1 内存库勿加 `-readonly`**：无状态查 Parquet 直接用 `sirui-duckdb query`（默认 `-agent`）；仅打开持久化 `.duckdb` 文件时加 `--db <file> --readonly`。服务器已锁死 `threads=4`、`memory_limit=8GB`、`autoinstall_known_extensions=false`，查 S3 走 `~/.mc/config.json` 环回 `127.0.0.1:9000` 临时凭据，不隔着 S3FS 扫大 Parquet。
2. **禁止在 Linux 敲 `sg`**：服务器系统自带 `/usr/bin/sg`（切组命令），双端脚本与代理指令一律写完整命令名 `ast-grep`。
3. **诊断工具严禁混入正式长任务计时轮**：`memray` 属于进程内分配器劫持，只用于独立有界诊断样本；产物落 `/tmp/${USER}-diag-*`，用完立即删除。`VizTracer`、`Hyperfine`、`Scalene` 仅作冷备工具，不进入常规自动化主流程。
4. **提交门禁覆盖 Python + C++ 真红线且零误拦合理模式**：`check_guardrails.py` 阻断 `reports/` 机器转储、`ast-grep` Python/C++ `error`（`shell=True`、对 `hdd-store` 递归遍历/删除、新增 `LIMIT ... OFFSET`、字典/argparse/环境变量/关键字超 16 核与 `n_jobs=-1`、`ProcessPoolExecutor(max_workers>=17|-1)`、`research/` 跨模块 `fork`/`Pool`、`scripts/` 本次新增 `fork`/`Pool`、C++ `omp_set_num_threads >= 17` 与 `system()`/`std::system()`）及 `ruff` 致命错误（`E9,F63,F7,F82`）；`ThreadPoolExecutor` I/O 池、`nav/unit/norm` 归一化小容差、`scripts/_mp_safety.py` 单线程校验 `fork` 封装均显式豁免，历史 `scripts/` 存量 `pyarrow`+`fork` 仅作 `warning`。紧急绕过设 `SIRUI_SKIP_GUARDRAILS=1`。

## 编译缓存与 Sanitizer 预设控制

本机 Windows 通过用户环境变量 `CMAKE_CXX_COMPILER_LAUNCHER` 与 `CMAKE_C_COMPILER_LAUNCHER` 指向 `D:\DevEnv\Tools\sccache.exe`（缓存 `D:\DevCache\sirui\sccache`，上限 `2G`）。服务器 `sccache` 跨不同 `/tmp/${USER}-<task>` 路径命中率为 `0%`，故 `scripts/server-env.sh` 默认关闭；仅在同一检出目录反复编译时显式设 `SIRUI_USE_SCCACHE=1`（缓存 `/tmp/${USER}-sccache`，上限 `512M`）。`sirui-dev sanitize` 同时注入 `-DSIRUI_BUILD_POLISH_SANITIZE=asan|tsan` 与通用 `CMAKE_{CXX,C,EXE_LINKER,SHARED_LINKER}_FLAGS`（覆盖未引入 `SiruiBuildPolish.cmake` 的工程），并在执行 `ctest` 前用 `readelf -d/-s` 核验至少一个 ELF 产物已链接 `libasan`/`__asan_init` 或 `libtsan`/`__tsan_init`，未检测到则 fail-closed 退出码 `2`；CMake 常规构建仍默认通过 `SiruiBuildPolish.cmake` 的 `SIRUI_BUILD_POLISH_DEBUG_LINE=ON` 附 `-g1`。
