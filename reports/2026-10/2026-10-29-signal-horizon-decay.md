# 深市信号的持有周期、集中度与状态测量

尚未取得完整分钟线，峰值时点、q = 20%、10%、5% 的峰值每笔毛收益及超过 30bp 的格子均待实测，当前不能给出数值结论。本报告的每笔收益采用 PLAN 的 A = (L + S) / 2，可能与邹哥的口径不同。

## 研究合同与数据身份

- 执行 `PLAN/2026-10-29-signal-horizon-decay.md`，第 0、3、4 节保持既定定义；不查询 Doris，不训练模型，不重算因子。
- PLAN 独立提交：`f6e0e3c0395d67603b253cf8d2c7a40c3fee4d6f`；已推送并用 GitHub `refs/heads/main` 核对。
- 信号本机副本：`reports/2026-09/2026-09-21-index-universe-evidence/test_predictions.parquet`，13,588,509 字节；本次完整 SHA-256 核对为 `5011c1cad00b4eeb3f5cfac5157d043ff444bc80c19d3fec66cf875f170961ab`。
- 模型和推理强度：本次会话配置及原始 `turn_context` 均为 `gpt-6.1-sol / xhigh`。不调用模型生成译文。
- 分钟线 RUN_ID、manifest SHA、实际执行代码 SHA：执行后登记。

## 开发前函数级复用评核

评核先于本任务代码修改。已通读候选函数、直接调用链及相关测试，核对字段、边界、异常传播和持久化方式。旧回放、模型评估模块另有未提交修改，本任务不修改、不提交这些文件。

| 现有位置与入口 | 能覆盖的需求、契约与证据 | 限制与决定 |
|---|---|---|
| `anchors/rqdata_fetch.py::BatchManifest.run/record`、`BatchRecord` | 按批记录行数、主键重复、来源、schema、日期及完整 SHA；`test_rqdata_fetch.py` 覆盖缓存恢复、失败记录和刷新失败保留旧分片 | 既有 schema 只有日键，不能表示股票、指数及期货分钟时间；异常被记录而不抛出。扩展数据集 schema，复用清单；本任务调用方检查失败状态并停止依赖步骤 |
| 同文件 `_atomic_write_parquet`、`_sha256_file` | 临时文件后原子替换，完整分块 SHA；既有测试核对无 `.tmp` 残留及失败不覆盖旧文件 | 扩展可选压缩参数，默认行为保持不变；分钟线使用 zstd。每次完成后回读并核对行数及 SHA |
| 同文件 `_fetch_code_date_batches`、`_code_date_batch_key`、`_chunks`、`month_chunks` | 日期与证券有界分批，批键包含代码集合哈希；现有调用链为 `fetch_rqdata → fetch_daily_price/fetch_market_cap → BatchManifest.run` | 旧代码清洗只接受六位股票代码，不能用于 IC/IM 合约；分钟请求需逐日、每批额度与交易窗口检查。扩展独立分钟标准化和分钟批次入口，复用批键、清单、写入能力 |
| 同文件 `_load_rqdata_client`、`to_rq_code` | 无参初始化，不输出授权配置；深市证券代码转换已有测试 | 直接复用；不复用 Doris 或全数据集 preflight 入口 |
| 同文件 `fetch_daily_price/normalize_daily_price` | 不复权、停牌处理、日线收高低量额 | schema 不含 `open/prev_close`；原 `market_cap_3` 为总市值，不能替代流通市值。新增本任务参考数据 schema，先核对已有米筐缓存，按缺少的字段和覆盖取数 |
| 同文件 `normalize_instruments` | 股票上市、退市日期及交易所标准化 | 仅股票字段，不能表达股指期货到期与最后交易日。本任务用正式 Instrument 的 `maturity_date`、`de_listed_date`，限定中金所 IC/IM 且二者相同，再登记最后交易日；不按公历第三个周五自行推算，保留节假日顺延 |
| `formal/label_specs.py::audit_rqdata_vwap_units` | 成交额为元、成交量为股；范围容差为绝对 `1e-8` 加相对 `1e-4`。函数注释记录既有 4,186,515 行真实核验及成交额分位截断影响 | 日级函数强制要求复权开收盘及停牌字段，不能为分钟核验伪造这些字段。分钟核验沿用相同容差与单位规则，按真实 OHLC 检查并保留缺失/停牌明细 |
| `ml/open5m_330_data.py::window_trades/window_vwap/compute_day_labels/tradable_mask` | 半开时间窗、零成交无价格、先选股后做方向剔除；测试覆盖 VWAP、时间边界和涨跌停 | 输入是逐笔 `price × volume`，不能对 OHLC 伪造逐笔；旧函数重新生成可交易标记，本任务使用信号原有标记。新增分钟 VWAP 与出场价格表，继承半开窗和先排序后剔除规则 |
| `ml/open5m_330_evaluation.py::select_quantile_group/_leg/long_short_day` | `ceil(qN)`、多空符号和逐日统计 | 旧函数扩展所有边界同分，且 `_leg` 以选中数为分母包含未成交预算；与本次代码破同分、剔除后取均值不同。保留旧行为；在可复用 `signal_horizon` 模块实现本次合同 |
| 同文件 `average_rank/daily_rankic/summarize_returns` | Spearman 平均秩、有限值过滤、样本标准差；现有测试有手算 IC | 旧汇总输出年化 Sharpe，PLAN 要 t 值及正收益日占比；常数收益在旧 IC 路径抛错。本任务采用 scipy 平均秩，常数截面记 IC 缺失并计数，补齐按天等权汇总 |
| `reports/2026-09/2026-09-21-index-universe-evidence/analyze_universes.py::picked/leg/main`、`supplement.py::main` | 确认旧预测来源、标记语义与月度等权计算；脚本保留原始模型日指标对照 | 同分扩展、未成交现金预算及成本/库存折算不属于本次定义；只作原始证据，不导入研究脚本或其成本假设 |
| `scripts/result_transfer_contract.py::publish/verify/_scan_tree/_parallel_hashes` | 全文件和目录集合、字节、SHA、producer/host/revision/run-id；拒绝链接、特殊文件、写入中变化；已有篡改、缺失、多余文件及 provenance 测试 | 方向本身无关，直接复用；部署时带上 `formal_artifact_retirement` 和 `durable_control` 的实际依赖，不依赖服务器运行检出版本 |
| `scripts/transfer_wangly_result.py::transfer/_verification_arguments/_start_server/_download_to_target`、`start_wangly_result_server.sh`、`serve_wangly_result.py::serve` | 一次性 token、SPKI pin、内网单条 tar 流、已验证目标重新全量验证、失败关闭 | 账户、内网 IP、producer/host 写死为 wangly → wenjie。扩展方向参数并保留默认调用；反向传输查实际来源 hostname。接收端合同走独立 lib 部署，wangly 只做接收与合同核验 |
| `scripts/run_guarded.py`、`scripts/server-env.sh` | 现有 scope 内存控制、早盘冻结、CPU/IO 和退出凭证；锁文件对应默认环境 | 直接复用。任务限定单进程、8 GiB、nice 19、ionice c3；所有米筐网络调用另查交易日 08:50–15:00 禁下载窗口 |
| `scripts/run_wenjie_with_rqdata.py::main` | 现有本机授权通过 SSH stdin 送至远端进程，既有代码隐藏供应商原始诊断，不落凭据文件 | 原入口固定使用运行检出及另一任务的临时目录，不能用于本任务。扩展显式 checkout、字节码和 guard 路径参数，保留默认调用；测试验证凭据不进命令参数或回执，且本任务路径与既有任务分开 |
| `formal_sse_calibration_records.py::cleaned`、`durable_control.py::durable_json` | numpy 标量转换、非有限浮点转 JSON null，控制文件 fsync 后逐字节回读 | 直接复用；三日合成完整流程覆盖常数序列产生的缺失 t 值及全部结果提交 |
| `build_research_report.py::main`、`build_open5m_depth_match_report.py::save/plot_scatter/build_report` | 已有 Agg 静态图、中文字体、紧凑表格及保存后检查方式；本机 matplotlib 3.10.9、微软雅黑可用 | 前者耦合指数选择与成本情景，后者耦合深度匹配注册表、回归及 HTML，不能直接调用来画本任务曲线。沿用标准绘图和表格方式，新增只读取汇总结果的报告渲染脚本，不重算收益或引入成交、成本假设 |

本机基线：`scripts/run_windows_pytest.py` 执行 `test_rqdata_fetch.py` 和 `test_result_transfer_contract.py`，37 通过、2 因 Windows 无符号链接权限跳过，pytest 3.59 秒，入口端到端 5.58 秒。证据：同名 `-evidence/reuse-baseline-r01.log` 及 JSON。该结果只证明既有合成回归，不代表分钟线实测性能。

本机实现验收：五个测试文件共 77 通过、2 跳过，pytest 8.34 秒，入口端到端 10.55 秒；授权入口另有 2 项测试通过。三日完整合成流程包含全部出场时点、集中度、状态与个股分组，并通过独立 K3 逐股对照；真实数据 K1–K4 仍须分别执行。取数、评估、传输分别提交为 `0ca6d5011bb479eb4858a1fbce6cdd2f6ce83aeb`、`f1295e6cf4f7c58e3fafaf20556dcb5e55e082ca`、`c4b5f52f1e282dbfcee4063efcc5a92397841c77`，均已推送。

米筐字段核对依据：[通用行情接口](https://www.ricequant.com/doc/rqdata/python/generic-api)、[主力合约接口](https://www.ricequant.com/doc/rqdata/python/futures-mod)、[流通 A 股市值因子定义](https://www.ricequant.com/doc/rqdata/cli/manual)、[第一根分钟线包含开盘集合竞价的说明](https://rqdatad-us2.ricequant.com/doc/quant/pt)。首日观测和 K2 另行记录。

IC、IM 的最后交易日与交割日一致，以供应商到期日及退市日一致性核对，并使用实际自然日间隔；规则依据为中金所 [IC 交易细则第九条](https://www.cffex.com.cn/u/cms/www/202003/27165856gzzt.pdf) 和 [IM 交易细则第九条](https://www.cffex.com.cn/u/cms/www/202207/182020307zry.pdf)。

## 实现与资源安排

先完成取数、评估和双向传输代码及合成回归，再分发已推送版本。取数按股票日分片，一次读取一个日期，保存 6 个行情字段、真实证券身份及分钟时间；公共配置、版本、代码/日期表哈希、调用参数、额度前后值写在 manifest，不按股票重复。

分析按日读取，批量构建出场价格后释放分钟载荷，长期保存出场价格表、逐日指标及必要审计摘要。分组在同一股票池的截面内完成；超额收益的市场基准始终是当天完整股票池同一时点均值，不改成子组均值。缺少进场价格先计数再剔除；出场回退只使用当日更早的真实成交收盘价，禁止跨日或向后取价。

本任务明确限制单进程；因此不执行 4/8/16 核并发比较。记录单进程 CPU 秒、墙钟、吞吐及 guard 峰值内存，网络、解析、计算、压缩和写入分别计时，不设速度门。第一天实测前不把几 GB 的粗估当容量上限，不启动全期下载。

## 存储与生命周期

| 材料 | 消费者与保留条件 | 预算与当前状态 |
|---|---|---|
| wenjie `published/rqdata-1m/<RUN_ID>` | 本次测量、后续新预测及滚动窗口；被替代或研究结束时到期，最迟 2026-12-31 复查；删除须重新消耗额度 | 全期量、单日临时双份与重试峰值待一天实测；数据不落系统盘 |
| wangly `imported/wenjie/rqdata-1m/<RUN_ID>` | wangly 后续研究；与来源同生命周期 | 完整副本为用户既定选择；合同未通过的残片保留并标明不可用 |
| wenjie `signal-horizon-decay/<RUN_ID>` | 新信号复用出场价、复核全部指标与 guard 证据 | 预计几十 MB，实际量及回读后登记 |
| 两端 `/tmp/<账户>-signal-horizon-<标识>` | 已发布代码的隔离检出；结束后核对无运行引用和未保存成果再清理 | 创建前分别核对文件系统、属主、容量与个人 quota；不修改 `/home/<账户>/src/sirui-quant-research` |
| 仓库报告及 `-evidence` | 用户及长期审计 | 控制在约 5 MB，只保留汇总与必要的小型证据 |

两账户的系统盘、S3 当次占用、热暂存和提速线待写入预算待服务器预检登记；历史清单不作当前容量事实。不扫描整个 S3 桶、不改提速线输出或队列。

2026-10-29 00:44–00:49 北京时间的只读预检：wenjie 系统盘占用 6,184,668 KiB / 10,000,000 KiB，余量 3,906,899,968 字节；wangly 为 6,585,684 KiB / 10,000,000 KiB，余量 3,496,259,584 字节。`/tmp` 为 tmpfs，共享可用量分别为 394,568,581,120 和 186,632,802,304 字节；`quota` 无法读取该 tmpfs 设备配额，另核对账户 memory.max 均为 137,438,953,472 字节，memory.current 分别约 16.3 GB、44.0 GB。两端临时检出约 30.6 MB，属主正确、detached HEAD、工作区清洁，SHA 均为 `c4b5f52f1e282dbfcee4063efcc5a92397841c77`。

S3 自有账户摘要：wenjie 155,080,567,160 字节、硬配额 644,245,094,400 字节；wangly 277,511,904,104 字节、硬配额 500,000,000,000 字节。摘要没有覆盖水位，不等同于实时占用。并行任务预算引用当前 PLAN：wenjie H2/H3/H5 分别 5/320/60 GB，待验收 8 GB、故障余量 64 GB；wangly Z3 采用其已登记的保守基数 438,388,839,695 字节，加 20 GiB 包络、8 GB 待验收和 20 GB 故障余量，已登记峰值 487,863,676,175 字节。本任务首日按有界试取安排，完整数据的新增及迁移峰值须在首日实测后再核对。未读取或修改提速线输出与队列。

授权入口现场：wenjie 非交互 SSH 未设置 `RQDATAC_CONF/RQDATAC2_CONF`，无参初始化返回 `ValueError: username/password/addr or uri expected`；这次没有取得额度或行情。当前本机运行环境已有 `RQDATAC_CONF`，后续使用既有 stdin 授权入口，仅在目标进程内存设置，未复制到服务器文件或 wangly。解释器为 `/tmp/wenjie-sirui-server-environment/ca84a8498b019bf0/venv/bin/python`，`rqdatac==3.5.3.1`；wenjie 信号原件完整 SHA 与登记值一致，无需上传副本。

首日已完成：2025-10-09，687,840 行、8,323,868 字节，SHA `263646ad18e6ba3a2d031c7a1652b37b19619acc5d06e8b157c309913c3f010a`；12 次行情调用，额度净增 10,428,296 字节，结束时已用 12,725,785 / 10,737,418,240 字节。数据阶段墙钟 46.803 秒、CPU 3.388 秒；完整 guard 61.696 秒、CPU 6.562 秒，平均有效核 0.106、峰值内存 838,909,952 字节，无冻结、无 OOM，退出码 0。首尾时间戳为 09:31、15:00；按供应商结束时间标记解释，09:36 对应 `[09:35,09:36)`，首根含开盘集合竞价的语义另有官方说明支持。全期 K2 仍保留两种对齐对照。

按首日外推，176 天股票分片约 1,465,000,768 字节、额度约 1,835,380,096 字节；仅作当前预算估计，不作全期实测。完整数据含日线、指数、期货、清单预留 8 GiB，另留 50 MiB 单日提交峰值；wenjie 再给引擎线预留 8 GiB 的执行余量，不把它称为引擎线实测包络。连同上述并行任务和故障余量，wenjie 保守峰值为 629,312,865,144 字节，低于 644,245,094,400；wangly 为 496,506,039,567 字节，低于 500,000,000,000。实际新增须按阶段复核。取数是单连接串行网络阶段，首日 256 股一批的内存远低于 8 GiB；后续可将日内请求批扩大至 2,901 股，复用原分片与身份合同，减少往返，不改数值定义。此执行参数已有合成分批测试。

缓存检查见 `-evidence/reference-cache-summary.json`：provider-neutral 日线及复权价格来自 DorisL1；旧米筐日线只到 2023-12-29，且没有所需开盘价、昨收字段，没有可直接复用的本次米筐参考数据。不查询 Doris，按所需字段、范围下载日线与流通市值。

wangly 接收能力已部署至 `/home/wangly/lib/sirui-result-transfer/releases/signal-horizon-c4b5f52f1e28`，共 49,721 字节，`current` 指向此版本。源码来自已发布 commit，代码逐文件比较一致，合同 `--help` 与 shell 语法检查通过；此步骤只部署代码，没有接收分钟线或运行研究计算。

wenjie 业务运行（北京时间）：初始化检查为 2026-10-29 00:49:59–00:50:08；首日试取为 00:54:22–00:55:24。原始 guard 身份与资源摘要见 `-evidence/preflight-and-pilot.json`。

## 检查与运行状态

| 项目 | 当前状态 |
|---|---|
| 取数一天试取、额度、时间戳含义 | 首日已完成，详见上文；全期取数待继续 |
| K1 分钟完整性与单位 | 待执行 |
| K2 两种对齐与 L2 标签差异 | 待执行；差异仅报告 |
| K3 三天独立逐股重算 | 待执行 |
| K4 wangly 合同和 `_IMPORT_VERIFIED` | 待执行 |
| 本地提交 / GitHub 推送 | PLAN、取数、评估、传输及本机验收均已提交推送；实际完成状态以本报告末次登记为准 |
| wenjie / wangly 临时检出 SHA | wenjie 取数使用 `36a6765f48d5fbedca6e7b2ac3366b8b80906faa`；wangly 部署使用 `c4b5f52f1e282dbfcee4063efcc5a92397841c77`，均为 detached HEAD |
| 两账户服务器运行起止（北京时间） | 首日试取已完成，全期取数运行中；wangly 尚未接收数据 |
| 临时检出清理 | 取数、分析和传输完成后核对引用与未保存成果，再清理 |

市场状态分档阈值使用整个测试期，只用于描述；本次分组格子较多，不根据其中最高值形成交易结论。旧预测基于旧回放和已观察的测试期，仅用于选周期近似。
