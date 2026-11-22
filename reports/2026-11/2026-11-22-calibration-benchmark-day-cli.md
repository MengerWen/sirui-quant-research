# 定参 P75 选日入口

在研究仓库根目录执行：

```sh
make -C 因子/algobench/native
.local-output/native/bin/select_open5m_calibration_benchmark_day \
  --metadata dates.json --output benchmark_day_selection.json
```

输入沿用五指标选日器的日期数组或含 `dates` 数组的 JSON。正式元数据使用非空日期字符串、`metadata_complete: true`，以及 `stock_count`、`l1_events`、`orders`、`trades`、`raw_bytes` 五个非负有限负载。每列用并列项的平均秩除以日期数，逐日取五列均值，选距 0.75 最近的日期，等距取更早者。输出沿用原字段和日期顺序，完整写盘后替换目标文件。可执行文件仅使用 C++ 运行库；旧脚本入口在该程序已构建时也会调用它。参考函数 `select_benchmark_day` 保留用于独立对账。

Windows 可在 x64 Visual Studio 开发者终端使用 `cl /std:c++17 /EHsc /O2 /utf-8 /fp:strict` 编译同名源文件。将生成的 exe 放在 `.local-output/native/bin` 后可直接调用。

源码复核了原 `select_benchmark_day` 的平均秩、按列累加次序、日期平局规则及 `_atomic_write` 的替换边界。原选择器的自动化测试使用内存行；本次 Windows 可执行文件另在 1、4、13、601、683、3,001 行的独立生成输入上与冻结算法逐字节比较。六种错误输入都保住了原目标文件。该命令处理取数前已收集的轻量元数据；运行耗时不计入定参或因子生产成绩。沪市沿用其正式 D8 收据排序，深市 N02-p1 沿用冻结的 2026-03-19。
