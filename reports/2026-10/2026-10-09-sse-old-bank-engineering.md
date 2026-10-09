**2026-10-09 沪市旧库工程接入与验收边界**

沪市三张原始表可在正式消费入口转换为 `sse-visible-v1`，沿用深市语义的旧库代码。消息时钟按通道、按时段校正，默认 1 秒，可配置。B 类 9 列保留并接受 R8 的已测偏差；dm03、dm04、f91 不在沪市实现。工程在 wenjie 通过 Linux 合成验收及两个深市股票日的逐值验收。沪市启动检查因缺少独立结构参数在取数前停止，真实沪市评分与标定均未启动。

**入口与语义**

| 位置 | 正式行为 |
|---|---|
| `formal_panel.prepare_formal_input` / `_consume` | 仅将原生沪市股票日转换一次；适配器输出允许 6 前缀进入正式面板，深市原始表与对象保持原样 |
| `snapshot.order_semantics` / `snapshot.events` | 三张表使用 `attrs[order_flow_semantics]=sse-visible-v1`，保持正式字段和类型；事件同时携带同名列，跨事件规范化、窗口拆分、进程传输和 parquet 保留语义 |
| `event_prestate` / `event_prestate_accel` | 适配器输出按原始进场语义重放，允许加速；原生沪市仍使用残量挂单语义和原有安全回退 |
| `formal_lifecycle` / `exchange_observability` | 原始委托要求识别语义标记；生命周期输出保留标记，原生沪市仍走重建与可观测性检查 |
| `formal_reference` / 单窗及多窗正式入口 | 股票池显式选择 XSHE/XSHG；默认深市范围不变。指定沪市时强制研究分页，禁止消费 09:35 以后数据和未经接受的标签契约 |
| `formal_structural_binding` / `run_open5m_raw_bank` | 沪市取数前检查独立 XSHG 元数据、九组结构参数和核标定；缺少时明确报错，禁止 XSHE/global 回退 |
| `formal_engine` / `formal_window_states_v2` | 适配器语义下不发布 f91 的成交价格集中度；B 类 9 列正常保留 |

源字段为 `FORMAL_L2_COLUMNS_BY_TABLE`，不含 `received_time`。整数标识与数量为 int64，代码、方向、委托类型为 pandas string，价格为 float64，时间为 datetime。原生沪市 cancel-phase、depth-match 的 `reconstruct_sse_orders` 路径保持有效；这两个库的原生识别检查及深市结构标定入口不扩大到适配器语义。

**时钟与取数**

`sse_clock.channel_rates` 按通道合并三表的 `(data_time, seq)` 观测，同一时刻取最大序号，在线性累计序号曲线上计算分段消息流速。序号差包含同通道其他股票的消息；不以抽样股票的消息条数替代通道流速。深市参考为抽样通道流速的中位数，沪市各通道使用独立的参考/目标比值，4 号通道不与其他通道混合。

无有效覆盖或无正流速的分段使用该通道的窗口平均比值，并在凭据中记录 `fallback_buckets`、`covered_seconds`。默认段宽 1 秒，`build_sse_clock_profiles.py --bucket-seconds` 可配置。R1–R8 的依据及 B 类逐列相关见 [往返报告](2026-10-08-sse-adapter-roundtrip.md)；1 秒不是 B 类全部达标的保证。

时钟估计和适配器都先截断 09:35 及以后的原始记录，再验证和消费消息负载。取数使用 `QueryPlan.for_research` / `snapshot.io`：单日、按 code 范围分页、三表串行账户锁、4 线程解析。时钟只取 seq/channel_no/code/data_time；因子诊断只取正式三表字段。SQL 不聚合；时钟估计在 Python 中完成。本轮未新增沪市/深市时钟取数。

报价校验通过 `--quote-tick-validation-root` 复用既有完整正式校验。缓存加载器核对校验 payload 哈希、日期、状态、源面板哈希和完整股票范围，再证明诊断子集在范围内；计数保留源范围并明确标记 `counters_scope`。运行不触发历史 L1 查询。缺少凭据时拒绝评分，不降低校验要求。

**验证**

Windows 使用 `scripts/run_windows_pytest.py`：150 passed、7 skipped。跳过项依赖本机未安装的 Numba。wenjie 使用正式运行环境 Python 3.14.4 补验，187 项全部通过，包含加速前态、完整适配旧库、原生沪市重建、深市结构绑定及 forkserver 启动；耗时 35.13 秒。日志：[windows-regression.log](2026-10-09-sse-old-bank-engineering-evidence/windows-regression.log)。合成测试覆盖标记传递、两种语义、深市对象与重放结果不变、分通道/分时段流速、因果截断、分页入口和参数拒绝回退。

**服务器验收**

执行代码为 `7d958bd722c83db37d6bf95147c8fb8636f9432d`，规范检出 `/home/wenjie/src/sirui-quant-research`，通过 GitHub main 快进同步，运行引用检查和同步回执见 [server-sync-7d958bd7.json](2026-10-09-sse-old-bank-engineering-evidence/server-sync-7d958bd7.json)。仅访问 wenjie；wangly 未访问、未同步、未运行。

持久目录：`/home/wenjie/hdd-store/outputs/sirui/sse-old-bank-engineering-20261009/`。实际阶段均在北京时间 19:13–19:20 执行，未接近 08:50–09:35。guard memory.max 100G；测试及诊断 CPUQuota 1200%，比较及预检 200%。股票内线程 1，提取进程 1、计算进程 2、解析线程 4、队列 2、发布线程 2。scope 内存峰值：Linux 测试 0.80 GiB，000001 4.37 GiB，300750 4.34 GiB，均无 swap、无 OOM。

| 股票日 | 因子列逐值相同 | 最大绝对差 | SQL 次数 | order/trade/cancel 行数 | runner / guard 墙钟秒 |
|---|---:|---:|---:|---|---|
| 000001 / 2026-06-30 | 288 / 288 | 0 | 3 | 11302 / 3240 / 2395 | 29.957 / 32.341 |
| 300750 / 2026-06-30 | 288 / 288 | 0 | 3 | 39944 / 16646 / 8545 | 45.516 / 47.728 |

288 列覆盖全部正式因子输出，包括 258 个模型列。正式全市场面板有 2,220 个数值列，另有 1,932 个 `diag__` 审计列，当前诊断入口不发布这些列。逐值比较对因子输出使用严格 `==` 并单独核对 NaN，未使用数值容差，也未重新计算全市场。参照为任务指定的正式面板。

六条 SQL 均单日、code 区间分页、09:35 排他截止、三表串行；每页 4 线程解析，没有丢弃页或重复取数。实际最多 39,944 行，返回字节、drain、parse、grouping 和查询次数在 [diagnostic-verification.json](2026-10-09-sse-old-bank-engineering-evidence/diagnostic-verification.json) 中逐条保留。R0 已有报价校验 payload（哈希 `1af922cc76022be79a0c6c315b49376adddb3b1553def246b61e56f42fe03a5d`）和源面板通过哈希、范围核对后用于两个诊断子集，未重新发出 L1 查询。

沪市预检使用 `--diagnostic-stock 600000 --preflight-only`，在 `validate_sse_runtime → resolve_stock_structural_scales → resolve_stock_metadata` 抛出 `SSEStructuralCalibrationRequired`。缺少 XSHG stock_metadata 和下列全部九组参数。程序在加载时钟、构建运行目录、启动 scheduler、发 SQL 之前退出；guard 退出码 1 是参数拒绝的预期结果。日志：[sse-preflight.log](2026-10-09-sse-old-bank-engineering-evidence/sse-preflight.log)。没有借用深市参数，也没有做真实沪市数据冒烟或结构标定。

Linux 日志：[linux-tests.log](2026-10-09-sse-old-bank-engineering-evidence/linux-tests.log)。深市业务日志：[000001.log](2026-10-09-sse-old-bank-engineering-evidence/000001.log)、[300750.log](2026-10-09-sse-old-bank-engineering-evidence/300750.log)。逐列结果：[szse-exact-comparison.csv](2026-10-09-sse-old-bank-engineering-evidence/szse-exact-comparison.csv)。13 个服务器日志/回执与本机文件 SHA256 完全一致，见 [server-evidence-sha256.json](2026-10-09-sse-old-bank-engineering-evidence/server-evidence-sha256.json)。诊断生成的四个空暂存根目录已检查引用、属主和链接后移除，见 [diagnostic-temp-cleanup.json](2026-10-09-sse-old-bank-engineering-evidence/diagnostic-temp-cleanup.json)；结果、日志、guard 和冻结参数保留。

**后续标定需要的材料**

冻结参数 `frozen-parameters-200-b086eab-r19` 的 `stock_metadata` 只有深市，分组使用 XSHE。`resolve_stock_structural_scales` 对沪市要求 XSHG 股票元数据及每组 `calibrated_exchanges` 含 XSHG；这只说明适用范围，参数仍须通过现有数值、覆盖和 provenance 校验。

需要独立准备九组：f16_priority_scales、f31_bottleneck_threshold、f40_matching_gates、lambda40、lambda42、f85_depth_scale、lambda_RV、z12_depth_scales、p03_depletion_scale。f85 需沪市交易所/板块/流动性分组与样本质量；z12 需每股及 bid/ask 分组尺度；lambda_RV 和 p03 需沪市自身观测。另需独立 XSHG 核标定、冻结日期/样本/窗口/时钟配置、输入及代码哈希，以及沪市报价最小单位的正式校验与 L1 范围。现有 XSHE 执行契约和报价证据不自动扩展为 XSHG 证据。不得用深市参数填充，亦不得只添加适用范围字段冒充完成标定。
