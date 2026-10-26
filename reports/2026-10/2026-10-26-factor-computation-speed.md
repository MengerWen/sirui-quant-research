# 2026-10-26 两市场取数与调度提速

本任务只执行有界样本，不启动 Z3、Z4、H2–H5 全期计算，不修改 Z2 r03、结构运行包构造或 Z4 存储准入公式。基点为 `17bb11d1be582d8b9958f5990bce7735233b4fc9`。主会话原始记录为用户允许的 `gpt-6-astra / xhigh`。

## 开发前函数复用评核

| 入口 | 已有能力、证据及限制 | 决定 |
|---|---|---|
| `snapshot.bounded_page_io.query_slot/_read_one/load_bounded_code_range` | 账户独占 flock；单日、100 万行/64 MiB、120 秒、二分、交易窗口、类型及稳定行序已有回归。H1 三日 163.691 秒，约 0.4–0.7 有效核。 | 保留读取、分页和解析合同，扩展固定账户锁为共享上限；配置跨进程共同读取，旧独占客户端继续互斥。查询级计时复用 `Budget.install`。 |
| `snapshot.query_plan._iter_code_range_pages/load_raw_day` | 自适应页宽、按股票输出、两页准入、错误传递和完整 telemetry 已存在；每页三表串行，不能消化 SQL 并发额度。 | 复用既有页预算和分组，实现至多两页在途、并发有界查询、按原股票顺序交付。账户上限为唯一 SQL 准入依据。 |
| `formal_sse_inputs.load_memory_day/stock_row_identity`、`verify_factor_computation_sse_inputs.compare_table` | H1 三日九表已按认证 dtype、稳定全字段排序、逐股精确身份签收；原始行只驻留内存。 | 复用同一内容身份，逐档对照 H1 SHA，分别计取数和核验成本；预取也只持有内存。 |
| `run_corrected344_factor_production`、`ReceiptStore`、`ProductionAuditJournal` | 四来源、日签收、D4/D9、留存清理与 HEAD 盘点已具备；v3 run/CLI 尚未接齐。r05 加权 8.656 核，P95 460.615 秒，重日 13,494 秒。 | 接完 v3 后扩展日际调度；原逐股算法、种子与归约不变；每日日签收和月门独立。不得改变 `capacity()` 的账目公式。 |
| kernel campaign/history runner、`calibration_compute_executor` | 已有日收据、恢复、进程池与 Numba 预热；沪市数值采集复用 P75 验收入口。 | 扩展公共日级调度接口，保持支持身份和收据校验。Q 索引继续绑定源 SHA、日期、频道、截止和 payload SHA。 |

## 检查与保存范围

SQL 从 1 开始逐档增加；每档完整核对三个认证日的九表 SHA。三日取数总墙钟相对前一档提速不足 10% 时停止，选择前一档。仅保留查询计时、内容身份、资源和比较结果，不保存新取数的原始行。

生产比较用 2–3 个连续交易日并包含既有偏重日；同一生产配置比较顺序与重叠调度的全部 344 列。定参框架用短区间比较支持与收据。按本次明确要求省去 4/8/16 核矩阵，确定性只在有界样本证明一次。

证据保留供后续 Z3 和两市场协调入口验收；报告及小型机器证据放本仓库 `reports/2026-10/2026-10-26-factor-speed-evidence/`。服务器新增控制预算 32 MiB、持久性能证据预算 64 MiB；原始行仅内存，生产样本的结果与热派生额度须在运行前按实际样本单独核算。复查日 2026-11-09。当前尚无新性能签收结论。
