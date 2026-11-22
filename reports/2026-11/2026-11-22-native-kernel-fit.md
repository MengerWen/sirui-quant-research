# 沪深六核参数的跨日估计

`fit_open5m_kernel_scales` 从已经算好的逐股逐日中位数与观测计数估计核参数。对每个核，先取当日所有有定义股票的正中位数，再对有定义日期等权取中位数，最后除以 ln(2)。估计保留有效股票日、有效日期、正值、零和缺失的计数。任一核在整个区间都没有有效值时，整次估计失败。各市场的配置给出核名、源列与订单类型；全池取数和单股距离计算由各市场上游完成。

从研究仓库运行 `make -C 因子/algobench/native` 后，可直接调用 `.local-output/native/bin/fit_open5m_kernel_scales`。程序从标准输入逐行读 JSON，标准输出返回一次完整归约。第一行给出递增且唯一的交易日、核名及其源列和类型。后续每行依次给出日期、规范化股票代码和按核名排序的数组；数组依次为逐股中位数、正值数、零值数、缺失数。缺失中位数写为 `null`。以下是一项核、两个交易日的最小算例，正式调用传入相应市场的完整配置。

```jsonl
{"dates":["2024-01-02","2024-01-03"],"scale_contract":{"theta_wall_seconds":["wall_seconds","all"]}}
["2024-01-02","600000",[2.0,10,1,0]]
["2024-01-02","600001",[4.0,8,0,0]]
["2024-01-03","600000",[7.0,9,0,2]]
```

两天的中位数分别为 3 和 7，跨日中位数为 5，正值计数为 27。结果的 `date_medians` 与 `scales` 分别记录逐日统计和最终估计。

沪市 `Calibration.freeze_kernels`、深市 `build_open5m_kernel_calibration_result` 及研究调用均复用 `calibrate_hierarchical_kernel_scales`。安装后该入口自动调用 C++。旧入口继续负责解析各市场的正式配置、规范化日期和代码、构造冻结包及发布。凡使用原生估计，科学代码凭证记录二进制、C++ 源码及 JSON 解析器的 SHA-256。可在新进程指定 `SIRUI_KERNEL_FIT_ENGINE=python` 使用冻结算法，或指定 `native` 要求已安装的估计器。`SIRUI_KERNEL_FIT_BINARY` 可指向独立构建的可执行文件。

独立回归核对沪深各自配置的全参数包指纹、逐日数值、列序及缺失值。Windows 测试共 55 项通过。该环节从逐股摘要开始计量，整日取数、结构估计、F40 与正式因子运行分别计量。

## 直接读取每日 Parquet

安装 Arrow C++、Parquet 和 OpenSSL 开发库后，运行 `make -C 因子/algobench/native parquet`。独立程序 `.local-output/native/bin/fit_open5m_kernel_parquet --parquet-manifest manifest.json` 可直接从已签收的逐日摘要运行，输入路径也可用 `-` 从标准输入提供清单。编译参数可用 `PARQUET_CFLAGS`、`PARQUET_LIBS` 指向已有的 C++ SDK。程序运行需要对应动态库。Windows 的 Unicode 清单路径和摘要路径受支持。

清单含 `dates`、`scale_contract` 和 `summaries`。前两项与上面的命令行合同相同。每个日期的 `summaries` 项给出 `date`、`path`、`bytes`、`sha256`、`stock_days`。长度、哈希、行数来自该日期的完成凭证。程序逐日检查完整文件字节，从已验哈希的同一缓冲区只解码股票、日期和每项核的四个数值字段。日期覆盖、重复股票、缺失计数和跨日中位数复用同一拟合器。

深市正式冻结入口 `build_open5m_kernel_calibration_result.build_calibration_result` 在安装此程序且输入为紧凑逐日摘要时自动使用它。现有入口继续校验日期收据、候选保留策略和完整股票池，负责冻结包的发布与回读。旧单股布局保留原读取路径。对象存储的紧凑日期文件先由原生对象客户端核对并暂存，暂存量为本次归约选中日期的压缩文件总量，读取结束即释放。相同源码下的独立文字输入、Parquet 输入和原 Python 实现可逐日比较。同名二进制或源码身份不符会拒绝运行。

Windows 使用 2026-04-21 至 04-23 的 8,666 个深市股票日作了三次配对。口径为读已暂存的同一组 Parquet、核对文件指纹、解码及完成六核拟合。C++ 用时 59.1–66.0 毫秒，原算法配合 Python 解码用时 170.3–214.9 毫秒。全部六核、计数和三日中位数一致，日统计同时命中 601 日历史交付。正式服务器的从行情取数到交付时限须另行验收。
