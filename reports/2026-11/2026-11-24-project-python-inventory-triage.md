# D3 存量 Python 与 Notebook 清单审计

原清单 3,659 条文件记录已完成归类，`requires review` 剩余 **0 条**。其中 **572 条现役迁移**、**158 条冻结对照**、**2,929 条历史封存**。每条现役记录有唯一阶段编号，每条冻结对照有对应的 C++ 轨道。

## 审计范围

- 原表的 3,598 条待审记录分别归入现役 521 条、冻结 148 条、封存 2,929 条。另有 61 条原进度为自然语言说明，其中现役 51 条、冻结 10 条、封存 0 条。两种原始终态标签 `migrated-cpp`、`not-applicable` 的实有记录都是 0 条。
- 记录单位是仓库和仓库内相对路径。一条 CSV 数据对应一个文件，跨仓同名文件各计一次。Python 行数含注释及空行，Notebook 行数只计代码单元源码。原清单的仓库、路径、Git blob、角色、代码单元数、导入和引用字段均原样保留。
- `migration_status` 写入统一状态，`migration_phase` 给出现役的迁移阶段与冻结对照的归属轨道，`triage_reason` 记录裁定依据，`prior_migration_status` 保留原进度说明。

| 仓库代码 | 盘点源提交 | 入口复核提交 | 原路径内容未变 | 原路径内容有变化 | 原路径缺失 |
| --- | --- | --- | --- | --- | --- |
| research | `c389dc0e43dd4114f4104076f4acfda647a3fc62` | `f9a2335dadce1fccc28468ba7ad60ab28b92233a` | 3151 | 141 | 0 |
| project | `b99730757af9397e788477067ff9ee18a6f67e54` | `bd704e01d2fc93bbb41699226dd86fe25587a2ff` | 202 | 0 | 0 |
| dashboard | `74122915935677615d4285fc8be72f960e612aed` | `fcfac725b3bba5aa1d40455c57b362292b6050eb` | 161 | 4 | 0 |

源提交用于核对原清单的身份和代码行数。入口复核使用各仓库的已提交版本，包含此切片基线里的正常入口。根仓只核对思瑞项目子目录。复核版本新增的 Python 文件可以提供依赖证据，原清单的分母仍是 2026-11-22 盘点范围。

## 按仓库统计

| 仓库 | 记录／文件 | Python | Notebook | 现役 | 冻结 | 封存 | 待审 | Python 源码行 | Notebook 代码行 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| research | 3292 | 2531 | 761 | 490 | 126 | 2676 | 0 | 621,960 | 34,610 |
| project | 202 | 160 | 42 | 67 | 11 | 124 | 0 | 29,141 | 2,978 |
| dashboard | 165 | 117 | 48 | 15 | 21 | 129 | 0 | 21,164 | 576 |
| 合计 | 3659 | 2808 | 851 | 572 | 158 | 2929 | 0 | 672,265 | 38,164 |

## 按目录统计

目录分组互斥，三个仓库的分组分别加总回仓库表。末列只统计现役记录，冻结对照的轨道另见阶段表。

| 仓库 | 目录 | 记录／文件 | 现役 | 冻结 | 封存 | Python 源码行 | Notebook 代码行 | 现役阶段与数量 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| research | `docs/assets` | 1 | 0 | 0 | 1 | 337 | 0 | — |
| research | `lv2_snapshot_workspace/notebooks` | 6 | 0 | 0 | 6 | 0 | 286 | — |
| research | `lv2_snapshot_workspace/src` | 36 | 36 | 0 | 0 | 11,579 | 0 | A1 11、A2 1、A3 1、C3 23 |
| research | `lv2_snapshot_workspace/tests` | 17 | 0 | 9 | 8 | 4,627 | 0 | — |
| research | `reports/2026-09` | 106 | 0 | 0 | 106 | 5,799 | 288 | — |
| research | `reports/2026-10` | 49 | 0 | 0 | 49 | 4,660 | 0 | — |
| research | `reports/2026-11` | 2 | 0 | 0 | 2 | 150 | 0 | — |
| research | `scripts` | 883 | 116 | 9 | 758 | 237,697 | 0 | A1 1、A2 11、A3 9、B1 7、B2 22、B3 21、B4 2、C1 18、C2 25 |
| research | `scripts/tests` | 351 | 0 | 28 | 323 | 37,004 | 0 | — |
| research | `因子/algobench/algobench` | 1 | 1 | 0 | 0 | 9 | 0 | C3 1 |
| research | `因子/algobench/notebooks` | 2 | 0 | 0 | 2 | 0 | 1,459 | — |
| research | `因子/algobench/research` | 727 | 0 | 0 | 727 | 1,375 | 32,161 | — |
| research | `因子/algobench/scripts` | 3 | 0 | 0 | 3 | 1,912 | 0 | — |
| research | `因子/algobench/src` | 454 | 286 | 0 | 168 | 184,870 | 0 | A2 47、B1 88、B2 20、B3 43、B4 15、C1 52、C2 9、C3 12 |
| research | `因子/algobench/tests` | 573 | 0 | 72 | 501 | 121,616 | 0 | — |
| research | `因子/clusterlob/src` | 17 | 17 | 0 | 0 | 2,958 | 0 | C3 17 |
| research | `因子/clusterlob/tests` | 15 | 0 | 4 | 11 | 582 | 0 | — |
| research | `因子/factor_lab` | 1 | 1 | 0 | 0 | 8 | 0 | C3 1 |
| research | `因子/factor_lab/factor_lab` | 1 | 1 | 0 | 0 | 7 | 0 | C3 1 |
| research | `因子/factor_lab/notebooks` | 2 | 0 | 0 | 2 | 0 | 76 | — |
| research | `因子/factor_lab/src` | 16 | 15 | 0 | 1 | 1,651 | 0 | C3 15 |
| research | `因子/factor_lab/tests` | 6 | 0 | 3 | 3 | 304 | 0 | — |
| research | `因子/lowlat/notebooks` | 3 | 0 | 0 | 3 | 0 | 340 | — |
| research | `因子/lowlat/src` | 18 | 17 | 0 | 1 | 4,110 | 0 | C3 17 |
| research | `因子/lowlat/tests` | 2 | 0 | 1 | 1 | 705 | 0 | — |
| project | `lv2_snapshot_workspace/notebooks` | 6 | 0 | 0 | 6 | 0 | 532 | — |
| project | `lv2_snapshot_workspace/src` | 10 | 1 | 0 | 9 | 2,187 | 0 | D2 1 |
| project | `lv2_snapshot_workspace/tests` | 1 | 0 | 0 | 1 | 366 | 0 | — |
| project | `因子/algobench/algobench` | 1 | 1 | 0 | 0 | 9 | 0 | D2 1 |
| project | `因子/algobench/notebooks` | 2 | 0 | 0 | 2 | 0 | 1,459 | — |
| project | `因子/algobench/research` | 31 | 0 | 0 | 31 | 569 | 565 | — |
| project | `因子/algobench/scripts` | 2 | 0 | 0 | 2 | 1,791 | 0 | — |
| project | `因子/algobench/src` | 42 | 14 | 0 | 28 | 10,893 | 0 | D2 14 |
| project | `因子/algobench/tests` | 19 | 0 | 3 | 16 | 2,851 | 0 | — |
| project | `因子/clusterlob/src` | 17 | 17 | 0 | 0 | 2,904 | 0 | D2 17 |
| project | `因子/clusterlob/tests` | 13 | 0 | 4 | 9 | 527 | 0 | — |
| project | `因子/factor_lab` | 1 | 1 | 0 | 0 | 8 | 0 | D2 1 |
| project | `因子/factor_lab/factor_lab` | 1 | 1 | 0 | 0 | 7 | 0 | D2 1 |
| project | `因子/factor_lab/notebooks` | 2 | 0 | 0 | 2 | 0 | 76 | — |
| project | `因子/factor_lab/src` | 16 | 15 | 0 | 1 | 1,624 | 0 | D2 15 |
| project | `因子/factor_lab/tests` | 5 | 0 | 3 | 2 | 193 | 0 | — |
| project | `因子/lowlat/notebooks` | 3 | 0 | 0 | 3 | 0 | 342 | — |
| project | `因子/lowlat/src` | 18 | 17 | 0 | 1 | 3,891 | 0 | D2 17 |
| project | `因子/lowlat/tests` | 1 | 0 | 1 | 0 | 597 | 0 | — |
| project | `米筐Ricequant` | 11 | 0 | 0 | 11 | 724 | 4 | — |
| dashboard | `artifacts` | 6 | 0 | 0 | 6 | 794 | 0 | — |
| dashboard | `content/assets` | 50 | 0 | 0 | 50 | 284 | 576 | — |
| dashboard | `design-demos` | 17 | 0 | 0 | 17 | 1,711 | 0 | — |
| dashboard | `scripts` | 39 | 14 | 1 | 24 | 8,539 | 0 | D1 14 |
| dashboard | `tests` | 31 | 0 | 20 | 11 | 2,575 | 0 | — |
| dashboard | `tools` | 21 | 0 | 0 | 21 | 6,151 | 0 | — |
| dashboard | `仓库顶层` | 1 | 1 | 0 | 0 | 1,110 | 0 | D1 1 |

## 总纲衔接

| 阶段 | 负责范围 | 现役文件 | 现役 Python 行 | 冻结对照文件 | 主要入口或目标 |
| --- | --- | --- | --- | --- | --- |
| A1 | Doris 取数、查询准入、流式页管 | 12 | 6,154 | 11 | `snapshot/io.py` |
| A2 | 对象发布、持久读回、收据与存储生命周期 | 59 | 12,841 | 11 | `algobench/artifact_io.py` |
| A3 | 资源护栏、交易窗口及运行环境接入 | 10 | 3,698 | 10 | `scripts/run_guarded.py` |
| B1 | 沪市正式因子与频道时钟 | 95 | 56,706 | 16 | `scripts/run_sse_public340_factor_production.py` |
| B2 | 深市正式 344 列、原生入口适配和恢复 | 42 | 13,358 | 3 | `scripts/run_szse344_cpp_aux_day.py` |
| B3 | 两市定参、支持归约、F40 阶段和参数包 | 64 | 40,285 | 21 | `scripts/run_sse_public340_calibration.py` |
| B4 | 两市共享盘口、候选、BBO/F40 和评分归约 | 17 | 5,097 | 22 | `opening_cpp` |
| C1 | 日内 ML 特征、训练、PIT 评估和月度重拟合 | 70 | 29,141 | 13 | `scripts/run_intraday_ml_open5m_330_study.py` |
| C2 | 成交回放、持仓成本和 N04 台账 | 34 | 9,817 | 5 | `scripts/run_intraday_n04_ledger.py` |
| C3 | 研究包 CLI、回放与共享研究库 | 87 | 18,949 | 14 | `研究包 CLI` |
| D1 | 看板构建发布、渲染和日志来源工作流 | 15 | 3,389 | 21 | `build.py --release` |
| D2 | 根仓在用入口与研究子仓兼容接入 | 67 | 12,849 | 11 | `根仓 CLI 和兼容入口` |

A1 至 D2 的数量按主责计一次。A1、A2、A3 的通用网关、发布与护栏归公共底座。沪深适配分别归 B1 和 B2，校准生命周期归 B3，两市共通计算归 B4。C1 和 C2 按正式消费者的训练或台账职责分工，C3 负责研究子仓通用工具，D2 负责根仓当前工具与兼容入口。D1 同时覆盖常规发布和仍在用的日志资料登记。迁移后按总纲的无 Python 正常入口和正确性验收门更新状态。

## 分类判据

1. **现役迁移。** 从总纲、包 README 与命令注册、仓库规约、发布脚本、签收和恢复记录登记入口。在已提交版本上解析仓内 Python 导入、相对导入、指定导出的方法、函数与可解析脚本路径，再补查 Python 动态注册、入口脚本常量、Shell、PowerShell 和 npm 配置。记录直达依据或依赖链中的调用方。分支并存时按文档标明的在役分支取证，如 algobench 的 attention 子命令与旧检测、归因和融合子命令。原生库已连接且入口仍需 Python 时仍归现役。
2. **冻结对照。** 选择有明确 C++ 轨道的独立参考程序、同输入比较或业务契约测试。以原表 Git blob 为冻结身份，在单独的回归环境按只读参考使用，保留接口、数据边界、数值、顺序和收据约定。正式流程仍调用的核验逻辑是现役，如 N04 独立审核器。旧 Python P75 选日器已有独立 C++ 命令及字节对照，因此保留参考函数和契约测试。
3. **历史封存。** 按报告证据目录、Notebook、固定研究批次、设计稿、外部示例、已被替代的实现及旧测试处理。对未进入现役调用链也无明确 C++ 对照用途的脚本，保留原 Git 对象和既有报告引用，停止迁移及日常维护。仅用于历史证据定位的文件名、源码清单的哈希绑定和测试内部引用均不足以证明现役业务调用。

文件用途可能混合。正式链从 `benchmark_corrected344_factors.py` 取正式运行函数，从 `release_factor_computation_h0.py` 取容量接口，从 `cleanup_precheck_prediction_exports.py` 取对象回读客户端，按当前被消费的能力登记迁移责任。其余试验、清理命令仍按原任务条件保存。根仓 `snapshot` 导入转发至研究子仓，其同名旧实现的封存保留原始口径。

## 抽样复核

| 仓库 | 文件 | 裁定 | 阶段 | 复核依据 |
| --- | --- | --- | --- | --- |
| research | `lv2_snapshot_workspace/src/snapshot/query_plan.py` | active-migrate | A1 | AGENT.md 登记的 QueryPlan 网关，生产取数继续调用。 |
| research | `lv2_snapshot_workspace/tests/test_native_query_sql.py` | frozen-oracle | A1 | 同一查询规格送 C++ 和 Python 参考，比较投影与谓词。 |
| research | `因子/algobench/src/algobench/artifact_io.py` | active-migrate | A2 | ObjectPublication 负责完整回读及发布，仍从 Python 维护脚本复用对象客户端。 |
| research | `scripts/run_guarded.py` | active-migrate | A3 | 按 AGENT.md 的入口调度重任务，启动 sentinel、施加资源限制和执行交易窗口控制。 |
| research | `scripts/run_sse_public340_factor_production.py` | active-migrate | B1 | 正式 340 列入口控制频道时钟、按股票评分、来源发布和收据。 |
| research | `scripts/run_szse344_cpp_aux_day.py` | active-migrate | B2 | szse344_cpp 仍由它读取原始页、核对顺序、固化检查点并发布。 |
| research | `scripts/tests/test_szse344_cpp_comparison.py` | frozen-oracle | B2 | 独立对照行情输入身份、切段传输与逐列输出。 |
| research | `scripts/run_sse_public340_calibration.py` | active-migrate | B3 | 沪市两遍输入、六核、结构估计、F40 和续跑按此调度。 |
| research | `scripts/run_open5m_kernel_calibration_szse_history.py` | active-migrate | B3 | 深市逐日六核采集、完成标记、区间归约及参数冻结仍经此入口。 |
| research | `scripts/select_open5m_calibration_benchmark_day.py` | frozen-oracle | B3 | 独立 C++ 命令已有字节对账，旧文件中的平均秩和同分取早保留作基准。 |
| research | `因子/algobench/src/algobench/formal_f40_candidates.py` | active-migrate | B4 | 保留两市共用候选排序、特征生成及权重边界的迁移职责。 |
| research | `因子/algobench/tests/test_calibration_assignment_native.py` | frozen-oracle | B4 | 借用 CSR 与向量候选顺序同冻结参考核对。 |
| research | `scripts/build_intraday_ml_open5m_330_inputs.py` | active-migrate | C1 | 构造训练的封存面板、逐日完成标记和清单，正式输入合同覆盖该命令。 |
| research | `scripts/run_intraday_ml_open5m_330_study.py` | active-migrate | C1 | 显式调用开发、审核、逐月测试重拟合和最终校验命令。 |
| research | `scripts/run_intraday_n04_ledger.py` | active-migrate | C2 | 离线及实时输入的回放、持仓现金记账和独立验收均走此入口。 |
| research | `scripts/tests/test_intraday_n04_ledger.py` | frozen-oracle | C2 | 固定委托、资金限制与 R02 成交对照可用于 C++ 验收。 |
| research | `因子/factor_lab/src/factor_lab/factors/ofi.py` | active-migrate | C3 | 综合研究入口通过注册表选取 OFI_L1，Python 适配器仍负责默认入口。 |
| dashboard | `build.py` | active-migrate | D1 | package.json 的 deploy 通过 publish-site.ps1 执行 build.py --release。 |
| dashboard | `scripts/workspace_inventory.py` | frozen-oracle | D1 | 工作区盘点常规入口走 C++，原 Python 规则留给独立对照。 |
| dashboard | `scripts/build_journal_source_register.py` | archived-legacy | — | 固定 10 月 21 日重建目录的旧生成器，现行登记按 README 运行 npm run journal:register。 |
| dashboard | `tests/test_model_report_20260918.py` | archived-legacy | — | 回归固定日期的研究交付，归档以供原报告复现。 |
| dashboard | `content/assets/depth-match-2026-09-07/evidence/notebooks/dm01_exact_buy.ipynb` | archived-legacy | — | 固定报告的代码单元和原始证据。 |
| project | `lv2_snapshot_workspace/src/snapshot/__init__.py` | active-migrate | D2 | 实际把 __path__ 改指向研究仓，保留兼容导入入口的交付责任。 |
| project | `lv2_snapshot_workspace/src/snapshot/orderbook.py` | archived-legacy | — | 根仓同名旧实现由兼容包重定向取代，复现旧盘口口径时读取原 Git 对象。 |
| project | `因子/factor_lab/src/factor_lab/native_ofi.py` | active-migrate | D2 | 按仓内相对路径动态加载研究仓 OFI adapter。 |
| project | `米筐Ricequant/examples/buy_and_hold.py` | archived-legacy | — | API 示例，没有根仓现役调用，示例来源沿用原总表的证据限制。 |

## 核验与交接

- 核对 3,659 个原始路径和 Git blob，逐一解析 2,808 份 Python 文件并核对 851 份 Notebook 的代码单元数。
- 重读 CSV 并对照基线，核验 15 列、行数、键与顺序、原字段、引号转义、状态取值、说明完整性和阶段编号。目录、仓库和迁移阶段统计均从逐文件清单归约。
- 本次据已提交源码做静态审计和边界抽查。动态构造的命令及跨仓加载已有显式检查项，现场尚未登记的外部调用可随可核验证据修订分类。冻结与封存是清单裁定，原文件仍由各仓库 Git 保存。
- D3 分支 `t3/d3-inventory-triage`，基线 `f9a2335dadce1fccc28468ba7ad60ab28b92233a`。最终提交 SHA 与 `git diff --numstat f9a2335dadce1fccc28468ba7ad60ab28b92233a..HEAD` 随提交后回执交接。

## 依据

- [项目 C++ 迁移总纲第 4 节](../../PLAN/2026-11-24-project-wide-cpp-migration-master-plan.md#4-各阶段详细范围复用关系与验收门)
- [原盘点的范围与现役入口记录](2026-11-22-project-python-migration.md) · [逐文件迁移清单](2026-11-22-project-python-migration-inventory.csv)
- [统一 C++ 迁移规约](../../docs/agents/cpp-migration.md) · [定参 P75 C++ 选日凭证](2026-11-22-calibration-benchmark-day-cli.md)
