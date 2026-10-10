# 2026-10-10 深市单日全市场旧库不变性验收

**2026-06-30 深市全市场 2,894 个股票日、全部 2,220 个数值列严格相同，NaN 位置相同，差异为 0。** 其中含 1,932 个 `diag__` 审计列。参照与新面板的文件 SHA256 也完全相同：`ede059d87e4c6411fd76df2a6fa655d0547dce2cadd5531e1c25b3c1d180e4fc`。比较没有数值容差，也没有将整数转换为浮点数。逐列结果见 [columns.csv](2026-10-10-szse-old-bank-invariance-evidence/columns.csv)，差异表 [mismatches.csv](2026-10-10-szse-old-bank-invariance-evidence/mismatches.csv) 仅有表头。

## 输入与执行范围

运行在 wenjie 的 `main`，执行 SHA 为 `95a195e3f0ab7c7a637df413795c43fa9432f34a`，已包含每日自动时钟接入。只重跑 2026-06-30 深市旧库，没有沪市评分、标定、标签或全历史。wangly 未访问、未同步。

- 冻结参数：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json`；文件 SHA256 `d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc`，内容 SHA256 `40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27`。没有使用分组核尺度参数包。
- 注册表：`PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml`，SHA256 `4c11186ccf556a3a183da60f513defbd0f6a8cbdbb2864aabad8a9a5ef929c4b`。
- 参照面板：`/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/panel_win0930_0935/shards/date=2026-06-30.parquet`。
- 新面板：`/home/wenjie/hdd-store/outputs/sirui/szse-old-bank-invariance-20261010/full/panel_win0930_0935/shards/date=2026-06-30.parquet`。

启动前检查运行进程、guard 和干净的服务器 checkout，没有其他研究计算占用。2026-10-10 为周六；guard 保留交易日早盘冻结规则。使用 `heavy_task`、scope `memory.max=100G`、CPU 1600%、4 个解析线程与 12 个计算进程，计算队列 24、输入内存准入 80 GiB；完整命令见 [full-guard.json](2026-10-10-szse-old-bank-invariance-evidence/full-guard.json)。

取数沿正式 `QueryPlan.for_research` 入口，单日 code 区间、有界分页、09:35 排他截止。SQL 只取数；没有大 IN、SQL 聚合或排序。2,889 只有 L2 证据；000524、002729、002731、300214、300332 无 L2 证据，仍保留在 2,894 行输出中，其数值与 NaN 位置同样参与比较。

## 计时与资源

启动前复用上一轮两只股票的计时：000001 为 16,937 输入行、worker 8.936 秒、runner 29.957 秒；300750 为 65,135 行、worker 23.814 秒、runner 45.516 秒。结合已测全市场 512.803 秒及计算进程由 16 调整为 12，外推此次约 11–15 分钟。凭据见 [launch-estimate.json](2026-10-10-szse-old-bank-invariance-evidence/launch-estimate.json)，没有为外推额外重算。

实际 guard 从北京时间 **09:56:23 到 10:10:05**，共 **822.468 秒（13 分 42 秒）**；scope 820.703 秒，runner 816.636 秒，符合此次外推范围。峰值 **42,225,508,352 字节（39.326 GiB）**，swap、OOM 和 CPU throttling 均为 0，平均有效 CPU 8.72 核。此次超过 runner 原有 300 秒性能门槛，`runner_body_300s_pass=false`；数值不变性验收通过不表示该性能门槛通过。

| 阶段 | 实测秒 | 范围 |
|---|---:|---|
| runner 启动检查 | 3.442 | 参数、股票池及凭据 |
| 三表查询 drain | 23.970 | 含失败后重读 |
| 解析 | 8.916 | 本地 Arrow |
| 股票分组 | 19.496 | 本地分组 |
| 日内取数阶段 | 54.116 | 包含查询、解析、分组 |
| 日内计算阶段 | 577.071 | 12 个 worker 的阶段墙钟 |
| 日产物提交 | 122.882 | 含桶归并 115.556 秒与产物检查 |
| runner 计算后检查 | 12.810 | 面板及匹配凭据 |
| 严格逐值比较 | 1.155 | 比较 scope 2.667 秒、峰值 0.555 GiB |

上表包含嵌套阶段，不能逐项相加。全部阶段与逐股票摘要见 [timing-details.json](2026-10-10-szse-old-bank-invariance-evidence/timing-details.json)；取数成本及资源见 [performance-summary.json](2026-10-10-szse-old-bank-invariance-evidence/performance-summary.json)。三表共 **83 条 SQL**，返回 **32,748,414 行**、保留 **28,772,925 行**、丢弃并重读 **3,975,489 行**，传输 **2,238,377,134 字节**。完整页最大 925,753 行、62,209,488 字节，均低于单页上限。

## 比较与复现

`scripts/compare_raw_bank_exact.py` 先核对股票日键与数值列集合，再逐列比较数值和 NaN 位置。比较所有 6,424,680 个数值单元格，不以正式因子列数摘要代替实际 parquet 列集合。结果见 [comparison.json](2026-10-10-szse-old-bank-invariance-evidence/comparison.json)，运行回执见 [comparison-guard.json](2026-10-10-szse-old-bank-invariance-evidence/comparison-guard.json)。参照文件保持原样。

服务器证据根为 `/home/wenjie/hdd-store/outputs/sirui/szse-old-bank-invariance-20261010/`。入库为汇总、逐列比较、运行身份、查询回执、日志及资源证据；原始输入和面板留在公司服务器。证据逐文件哈希见 [SHA256SUMS](2026-10-10-szse-old-bank-invariance-evidence/SHA256SUMS)。本任务此前的代码及验收提交完整 SHA、标题见 [commits.json](2026-10-10-szse-old-bank-invariance-evidence/commits.json)。最终分数秒时钟版本的双端测试与同步见 [每日时钟验收](2026-10-10-sse-clock-runtime.md)。
