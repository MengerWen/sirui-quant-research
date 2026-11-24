# 对象发布与日级收据

A2 提供静态库 `sirui_object_publication`、CLI `sirui_object_publish`，以及按本仓库源码指纹构建的 `merge_factor_panels`。三个组件的执行链都使用原生库。构建依赖 C++17/20、libcurl（含 SigV4 支持）、OpenSSL Crypto、libxml2、zlib 和 Arrow/Parquet C++。

## 构建和验收

```sh
mkdir -p .local-build/tmp
export TMPDIR="$PWD/.local-build/tmp" TMP="$PWD/.local-build/tmp" TEMP="$PWD/.local-build/tmp"
cmake -S 因子/algobench/native/object_publication -B .local-build -DCMAKE_BUILD_TYPE=Release
cmake --build .local-build --parallel 2
ctest --test-dir .local-build -V
ldd .local-build/sirui_object_publish
ldd .local-build/merge_factor_panels
```

默认通过 `pkg-config` 找 Arrow 和 Parquet。已有原生 Arrow 发行目录时，可传 `-DSIRUI_ARROW_ROOT=/path/to/arrow`。`SIRUI_TEST_PATH` 默认为空，测试会确认 PATH 里没有 Python。Linux 可用 `SIRUI_TEST_RUNTIME_DIRS` 单独指定 `LD_LIBRARY_PATH`。冻结文件使用 Arrow/Parquet 24.0.0 生成，复核整份 Parquet 字节时使用同版本。

Windows 验收使用本机已有的 MSVC 19.29 x64、CMake 3.20、libcurl 8.5.0、OpenSSL 3.5.7 和 Arrow/Parquet 24.0.0。从仓库根目录执行，`$sdk` 和 `$arrow` 按本机安装位置设置。`SIRUI_TEST_PATH` 只放原生 DLL 目录，其中 `pyarrow.libs` 提供该版本打包的 C++ 运行库。用 `dumpbin /dependents` 递归核对 CLI、合并器、测试程序及第三方 DLL 的导入表。

```powershell
$sdk = 'D:/miniconda/Library'
$arrow = 'D:/miniconda/Lib/site-packages/pyarrow'
$build = Join-Path (Get-Location).Path '.local-build'
$temp = Join-Path $build 'tmp'
New-Item -ItemType Directory -Path $temp -Force | Out-Null
$env:TMP = $env:TEMP = $env:TMPDIR = $temp
cmake -S 因子/algobench/native/object_publication -B $build -G 'Visual Studio 16 2019' -A x64 `
  "-DCMAKE_PREFIX_PATH=$sdk" "-DSIRUI_ARROW_ROOT=$arrow" "-DCURL_INCLUDE_DIR=$sdk/include" `
  "-DCURL_LIBRARY=$sdk/lib/libcurl.lib" "-DLIBXML2_INCLUDE_DIR=$sdk/include" `
  "-DSIRUI_TEST_PATH=$arrow;$arrow.libs;$sdk/bin"
cmake --build $build --config Release --parallel 3
ctest --test-dir $build -C Release -V
```

`tests/frozen` 是小型合成样本的唯一保留源。`oracle.json` 记录冻结的 Python commit、Pandas/Arrow 版本、运行身份和每个资产的 SHA-256。四份两列面板、三行股票池和原生合并结果由该提交的 `publish_source` 和 `merge_factor_sources` 生成，原生合并器按原 Python 入口的 `native` 模式调用。Windows 原始收据保留旧入口的绝对路径拼写。POSIX 版由同一 Python 序列化程序替换绝对根，并沿引用关系重算 SHA-256。测试还对照 `durable_control.durable_json` 的原字节。

端到端测试在 C++ HTTP 桩执行独立 SigV4 校验，覆盖单 PUT、分片 PUT、创建条件、空对象、同长度损坏、嵌在 HTTP 200 的分片上传错误、中断恢复、四来源合并和完成计时。每次运行在构建目录创建独立暂存，正常退出时释放。测试使用合成数据与本机回环端口。冻结样本随源码保存，构建目录和日志随任务工作树保留到合入后统一清理。

## 接入

| 使用方 | 入口 |
| --- | --- |
| B1-4A、B3 独立面板或参数包 | `publication.hpp` 提供 `s3_store`、`file_store`、`publish_file`、`verify` 和 `stage_verified`。`receipt_store.hpp` 接收 `{"publication_sources":{"source-name":["column"]}}`，用于签收自己的面板、审计和清单。 |
| B2 四来源面板 | `panel.hpp` 提供 `publish_source` 和 `merge_factor_sources`。传原 `features` 清单、交易日有序股票池、科学验收和实际资源观测。合并读取四份签收并绑定其 SHA-256。 |
| 日级完成与恢复 | `ReceiptStore::accept` 全量核对载荷，先发布并回读收据，再以创建条件原子发布并回读 `COMMIT.json`。`load` 只读已提交结果。`recover` 核对提交、补写丢失的尝试凭证，或重验中断时已发布的收据并补写 `COMMIT.json`。延迟计时用 `finish_day` 完成。 |

C++ 调用方用 CMake `add_subdirectory` 接入并链接 `sirui_object_publication`。持久产物用业务结果根下的键，`artifact_root` 保存旧收据中的绝对路径语义，`key_prefix` 指定对应的存储端目录。S3 用 path-style HTTP(S)。`S3Options` 接收账户凭据、region 和可选的临时凭据令牌。跨进程重跑时沿用同一运行身份和持久路径。各来源的可变进度和计时由单一业务调度者写入。载荷、原始收据和 COMMIT 允许多进程重试同一内容，并拒绝同键异内容。

### CLI

调用 `sirui_object_publish COMMAND [REQUEST.json]`。省略文件名时从标准输入读 UTF-8 JSON。标准输出返回 UTF-8 JSON。错误返回退出码 1；`load` 对未完成的日返回 JSON `null`。S3 CLI 从 `AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY` 和可选 `AWS_SESSION_TOKEN` 取凭据。

存储配置置于 `store`。文件桩用 `{"backend":"file","root":"/path/to/store"}`；S3 用 `{"backend":"s3","endpoint":"https://s3.example","bucket":"results","region":"us-east-1"}`。S3 可指定 `ca_bundle`、`single_put_max_bytes`、`part_bytes`、`connect_timeout_seconds`、`stall_timeout_seconds`。收据命令另需 `artifact_root`、可选 `key_prefix`、`identity` 和 `manifest`。

| 命令 | 操作参数 |
| --- | --- |
| `put` | `key`、`source_file`；可选 `sha256`、`bytes` 固定输入身份，默认创建条件。只有需要覆盖可变键时传 `replace: true`。 |
| `verify` / `stage` | `key`、`sha256`、可选 `bytes`；`stage` 还需全新的 `destination` 和 `maximum_bytes`。 |
| `state` | `date`、`source`、`attempt`、`status` 和可选 `detail`。状态支持 `pending`、`running`、`computed`、`failed`。 |
| `accept` | `receipt`，沿用原日期、来源、列、股票池摘要、验收字段和逐产物路径与摘要。新调用方提供 `bytes` 可一并核对长度。 |
| `load` / `recover` | `date`、`source`。`recover` 返回 `missing`、`in_progress`、`timing_pending` 或 `accepted`。 |
| `publish-source` | `date`、`source`、`attempt`、`panel`、`audit`、`rows`、`acceptance`、`telemetry`、`scope_resource_observation`。首次签收和断点恢复都返回 `status`、`accepted` 和 `last_state`。 |
| `merge-day` | `date`、`attempt`、`codes`、`scratch_root`、`business_wall_seconds`、`scope_resource_observation`、可选 `merger` 和 `gap_registry`（`path`、`sha256`）。默认查找 CLI 同目录的合并器，提交后等待完成计时。传 `defer_completion_timing: false` 可使用已封账的时间。 |
| `finish-day` | `date`、`start_active_seconds`、`finish_active_seconds`、`complete_business_timing`、可选 `finalization_pending`。时间差必须有限且为正。 |
| `durable-json` | `path`、`document`。本地原子替换、同步后独立读取并逐字节核对。 |

## 复用与适用边界

- `merge_factor_panels.cpp::merge/read_source/normalized_factor` 原样构建，继续验证四份来源、源 SHA-256、股票顺序、列名、无穷值及缺失行，按原协议输出 Parquet。沿用原生入口的 64 MiB 单来源上限、兼容的字符串列和 double 因子列，以及写入 pandas schema 元数据的要求。非标准类型由合并器退出码 3 拒绝。数值统计和 `SourcePublication` 接收的科学验收由调用方负责。
- `artifact_io.py::publish_file` 与 `ObjectPublication::stage_verified` 的先完整回读、再判定成功语义保留。对经典 S3 路径新增独立 HEAD 长度校验和 ETag 版本绑定。数据按流分块，multipart 顺序写入。进程内失败时尝试取消自有上传，进程被杀后已验收日和已完成对象可复用，未完成的 S3 上传会话须由现有桶生命周期回收。
- `formal_factor_run_schedule.py::ReceiptStore` 的 `receipt.json`、`COMMIT.json`、attempt 状态和日完成时钟保留原形。创建条件保护已签收对象；恢复时先核对完整字节再补写缺失凭证。Python 的 archive、retention 摘要解析和生产清理调度仍由原入口管理。需要读取已迁移、已摘要或已到期的老载荷时，先由调用方解析到有效且可按原 SHA-256 回读的保留源。
- `durable_control.py::durable_bytes` 的同文件系统原子发布、同步及逐字节回读在本地文件后端实现。`append_jsonl.cpp::sirui_jsonl_append` 是追加接口，A2 的提交标记需要创建条件和原子发布。`exact_object_hash.cpp::exact_object_hashes` 使用 Python 对象 ABI 和另一种哈希格式，字节 SHA-256 使用合并器也依赖的 OpenSSL。
