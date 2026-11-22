# 项目 Python 入口与调用关系

清单按实际所属仓库列出 3,649 个文件。根仓库只计思瑞投资子目录。研究仓库采用 `197f946a0`，根仓库采用 `616e99e13`，dashboard 采用 `f41d7018`。文件和符号数按该快照计算。迁移状态随已核验的后续提交更新。按上述版本的 Git 对象读取源码。27,586 个函数、异步函数和类另列出限定名称、源码行号及 notebook 代码单元序号，其中根仓库 1,411 个、研究仓库 25,454 个、dashboard 721 个。[逐符号索引（CSV，gzip）](2026-11-22-project-python-symbols.csv.gz)。逐文件路径和 Git blob 见[迁移清单](2026-11-22-project-python-migration-inventory.csv)。

| 仓库 | 跟踪的 Python 文件 | 有代码单元的 notebook |
| --- | ---: | ---: |
| 根仓库的思瑞项目目录 | 159 | 42 |
| sirui-quant-research | 2,523 | 761 |
| dashboard | 116 | 48 |

清单记录了 886 个带 `__main__` 的入口、1,035 个测试文件、851 个 notebook 和 877 个其余 Python 文件。Python 和 notebook 源码解析得到 11,292 条仓库内的文件间导入关系。脚本、shell、PowerShell、配置和 JS 等文件中还找到 1,590 条无歧义的 Python 文件名引用。CSV 分别给出数量和最多四个调用方示例。文件名引用也可能出现在注释或说明里。动态导入、跨仓库的运行时路径、顶层执行和外部调度仍需沿入口核实。10 份米筐示例保留来源待定，历史报告中的程序和 notebook 也保留在清单中。研究仓库还有一份未跟踪的 `reports/2026-11/2026-11-09-tradingagents-research-evidence/probe_overseas.py`，归属待核。

| 业务 | 已查到的实际入口与消费者 | 迁移状态 |
| --- | --- | --- |
| 取数与调度 | 两市使用 `snapshot.query_plan.QueryPlan.for_research`、`snapshot.io` 和按账户共享的 SQL 工位。正式运行还用 `scripts/run_guarded.py` 及交易窗口 helper。 | 有界取数、解析、分组、guard 启停和恢复仍有 Python 依赖。 |
| 沪市定参 | `run_sse_public340_calibration.py` 依次采集六核、冻结、采集结构支持、运行四阶段 F40、生成参数并校验 resolver。正式 D8 凭证按 601 个首遍收据的三表留存行数选出第 451 位，日期为 2024-10-29，共 15,196,719 行。 | 逐股统计、逐日和跨日分布归并、六核估计、频道时钟及稀疏 F40 指派已接入 C++。取行情、F40 调度、运行包交付与恢复仍依赖 Python。固定全部上游后，P75 阶段合计 202.795 秒，对照为 205.270 秒。历史 11 轮 guard 合计 79,489.567 秒，自然墙钟 98,475.339 秒，包含全期恢复，不作新旧对照分母。 |
| 深市定参 | 六核入口 `run_open5m_kernel_calibration_szse_history.py`、结构入口 `run_open5m_real_data_calibration.py`、分阶段 `calibrate_open5m_f40_stages.py`。六核 601 日五指标 P75 为 2026-04-22。Z2 单独重估 f31 和 λ42，使用其他冻结参数。 | 六核能直接用 C++ 校验并读取逐日 Parquet。含 P75 的三个连续日期共 8,666 条股日摘要，六核及各日中位数与原件一致。全流程、八组结构参数及两组重估都尚缺本次整链实测。 |
| 沪市因子生产 | `run_sse_public340_factor_production.py` 绑定沪市 340 源列、沪市行情时钟、已签参数和日级恢复。 | 正式 P75 全池已签收，2,266 股 × 340 列及四来源文件均与历史对照相同，`63dbe0a29` 的 guard 为 327.770 秒。新接入的原生稀疏 F40 和四来源合并另有版本，其整日性能须重测。 |
| 深市因子生产 | 正式 `run_corrected344_factor_production.sh` 调用 Python。N02-p1 的 `run_szse344_cpp_aux_day.py` 用原生 stock stream 计算，仍负责取数、拼接、对账和调用 `publish_experiment_panels`。 | `483dba941` 同版 P75 为 25.151、26.150 秒，极端日 149.412 秒。开盘五分钟合并结果及持久读取按原凭证核对。公共四来源合并已接入 C++，取数、调度、日签收仍有 Python。683 日为外推。 |
| 研究、训练、回测 | 根仓库的 algobench、clusterlob、factor_lab、lowlat，以及研究仓库的 `algobench.ml`、日内研究与台账脚本均保留独立路径。 | 待按各自数据、模型及账户合同迁移，历史源码和冻结结果保留。 |
| dashboard 发布与维护 | `npm run deploy` 经 `publish-site.ps1` 运行 `build.py --release`。`npm run workspace:audit` 运行已安装的 C++ 盘点程序。 | 文件盘点和本地盘点测试已迁移，发布构建仍需 Python。新闻日志与证据工具逐项见 CSV。 |

两市定参分别需要 P75、连续区间平均同时满足 8 秒和 15 倍。正式因子分别需要同版 P75 ≤10 秒、极端日 ≤60 秒。逐股票、日级归约、已签对象回放及旧版本外推只用于定位耗时。当前清单未将这些结果计为整链达标。

原始记录见[沪市 601 日累计收据](../2026-10/2026-10-29-sse-17e9a303-formal-calibration-evidence/cumulative-run-timing.json)、[深市六核 P75](../2026-10/2026-10-21-kernel-p75-60s.md)、[沪市正式因子三日](../2026-10/2026-10-31-sse-factor-production.md)、[深市 344 列五日对账](2026-11-20-szse344-cpp-rewrite-results.md)、[深市 N02-p1 接续证据](2026-11-22-szse344-n02-p1-continuation-evidence.json)。

本轮逐阶段收据见[沪市固定上游 P75](2026-11-22-sse-fixed-stage-calibration.md)、[沪市连续定参与下游](2026-11-22-sse-interval-calibration-and-factor-readback.md)、[沪深原生四来源合并](2026-11-22-native-factor-panel-merge.md)和[深市 N02-p1 同版压力验收](2026-11-22-szse344-n02-p1-optimization-validation.md)。
