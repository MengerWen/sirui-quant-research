# 沪深因子面板的 C++ 合并入口

研究仓库的 `merge_factor_panels` 从四份有 SHA-256 凭证的来源 Parquet 生成合并面板。沪市 340 列、深市 344 列和早期的 328 列均由各自的冻结特征清单决定列名及顺序。沪深正式生产和深市 N02 发布程序均调用公共函数 `merge_factor_sources`，安装原生程序后，该函数用 C++ 完成文件读入、校验、拼表和写 Parquet。取行情、签收四个来源、对象发布、复核日收据仍分别走现有入口。

在研究仓库根目录执行 `make -C 因子/algobench/native parquet`。构建需要 Arrow C++、Parquet、OpenSSL 及带 Snappy 的 Parquet 库。Linux 独立运行方式如下。

```sh
.local-output/native/bin/merge_factor_panels < day-manifest.json > factors.parquet
```

清单包含 `date`、按正式次序排列的 `codes`、已签收并要求全行缺失的 `gap_codes`、冻结顺序的 `model_columns` 以及 `sources`。四个来源名分别为 `old`、`depth`、`cancel_buy` 和 `cancel_sell`。每个来源提供本地 `path`、原对象 `sha256` 和按源文件顺序排列的 `features`。每项特征含 `original_column` 和 `model_column`。原生程序先校验所有输入和结果，再向标准输出写 Parquet。正式调用使用独立暂存目录及文件替换。退出码 3 表示历史类型需用既有转换器；强制 `SIRUI_FACTOR_MERGE_ENGINE=native` 时明确报告该情况。普通正式 float64 面板全部使用原生路径。

### 已签全池回放

| 输入 | 日期 | 股票 × 因子 | 原生四轮墙钟 | Python 四轮墙钟 |
|---|---|---:|---:|---:|
| 沪市正式候选的四个来源，与独立历史面板对照 | 2024-10-29 | 2,266 × 340 | 0.120–0.173 秒 | 0.125–0.136 秒 |
| 深市 N02 版本 `483dba941` 的 P75 首次出版四来源 | 2026-03-19 | 2,884 × 344 | 0.143–0.176 秒 | 0.140–0.158 秒 |

每个来源的日凭证和文件均从持久对象重新获取并核验 SHA。Windows 本机对已制备的派生面板交替执行两种合并，四轮均与已签面板逐股、逐列一致，核对了数据类型、有效浮点位及空值掩码。原生序列化生成不同的 Parquet 文件摘要，已单独记录。仅保留 Windows 系统目录的 PATH 时，独立可执行文件也生成相同的原生输出摘要。该表计入本机读盘、摘要、列验证、合并、序列化以及原生进程启动；服务端取数、传输、发布和签收耗时另计。两种实现的耗时相近。[逐轮结果与来源摘要](2026-11-22-native-calibration-stock-support-evidence/two-market-native-panel-merge.json)
