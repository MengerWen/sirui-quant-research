# 开发工具、诊断与提交护栏工作流

双端工具已零污染隔离部署（Windows：`D:\DevEnv\Tools`；双服务器：`~/.local/bin`，非登录 SSH 调用请使用绝对路径）。本页按场景给出唯一首选入口，CPU 混合栈与 `run_guarded.py` 热诊断详见 [C++ 迁移规约](cpp-migration.md#chronon-混合栈剖析与线上热诊断)。

## 场景触发路由

| 场景 | 首选命令 |
| --- | --- |
| Parquet / 原生 MinIO 秒查与对账（省 Token 紧凑表） | `sirui-duckdb schema\|inspect\|diff <uri>` 或 `sirui-duckdb query "<sql>"` |
| 提交前代码架构防呆（自动由本地 `pre-commit` 触发） | `python scripts/check_guardrails.py --staged`（或 `--all`） |
| C++ 编译加速（短命分支跨 `/tmp` 复用 `.o`） | `source scripts/server-env.sh` 自动启用 `sccache`；查/停：`sirui-dev sccache-stats\|sccache-stop` |
| C++ 越界 / 未定义行为 / 竞态检查 | `sirui-dev sanitize <src.cpp> [--tsan] [-- <args...>]` |
| 纯 C++ 二进制峰值内存剖析（自动 `addr2line` 反混淆） | `sirui-dev tcmalloc -- <cpp_bin> [args...]` |
| 混合期 Python + `.so` 峰值内存火焰图 | `sirui-dev mem [--follow-fork] -- <cmd...>` |
| 16 核多进程粗粒度空窗时间轴（Perfetto JSON） | `sirui-dev trace [--min-duration 1ms] -- <cmd...>` |
| 0% CPU 假死现场免 `ptrace` 急救 | `sirui-dev hang <pid>`（guarded 任务再接 `chronon-aid inspect --pid <pid>`） |
| 工具健康检查与 `ext4` 配额水位 | `sirui-dev doctor` |

## 四条硬红线

1. **DuckDB 2.0.1 内存库勿加 `-readonly`**：无状态查 Parquet 直接用 `sirui-duckdb query`（默认 `-agent`）；仅打开持久化 `.duckdb` 文件时加 `--db <file> --readonly`。服务器已锁死 `threads=4`、`memory_limit=8GB`、`autoinstall_known_extensions=false`，查 S3 走 `~/.mc/config.json` 环回 `127.0.0.1:9000` 临时凭据，不隔着 S3FS 扫大 Parquet。
2. **禁止在 Linux 敲 `sg`**：服务器系统自带 `/usr/bin/sg`（切组命令），双端脚本与代理指令一律写完整命令名 `ast-grep`。
3. **诊断工具严禁混入正式长任务计时轮**：`memray` / `viztracer` 属于进程内插桩或分配器劫持，只用于独立有界诊断样本，并固定 `--min-duration 1ms` 以上；产物落 `/tmp/${USER}-diag-*`，用完立即删除。
4. **提交门禁仅阻断真红线**：`check_guardrails.py` 阻断 `reports/` 机器转储、`ast-grep` `error`（`shell=True`、对 `hdd-store` 递归遍历/删除、新增 `LIMIT ... OFFSET`）及 `ruff` 致命错误（`E9,F63,F7,F82`）；存量 `pyarrow`+`fork` 等仅作 `warning`。紧急绕过设 `SIRUI_SKIP_GUARDRAILS=1`。

## 编译缓存控制

`scripts/server-env.sh` 在检测到 `~/.local/bin/sccache` 时自动导出 `CMAKE_CXX_COMPILER_LAUNCHER` 与 `CMAKE_C_COMPILER_LAUNCHER`（缓存默认 `/tmp/${USER}-sccache`，上限 `512M`；本机 Windows 缓存为 `D:\DevCache\sirui\sccache`，上限 `2G`）。临时关闭设 `SIRUI_USE_SCCACHE=0`。
