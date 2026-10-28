# 沪市 H2+H3 定参与全期墙钟速度门

目标是按 `PLAN/2026-10-26-factor-computation.md` 完成正式两遍协调入口，并使启动至运行包验收的 601 日外推活动墙钟不超过 43,200 秒。本轮只允许 wenjie 有界测速和回归，正式 601 日尚未获准启动。wangly 不访问。

## 函数级复用评核

编码前已阅读下列实现、调用方、配置、相关测试与原运行报告。

| 入口 | 决定、契约与已有证据 |
|---|---|
| `formal_sse_inputs.load_memory_day / iter_memory_days` | 直接复用三表单日范围页、账户 SQL 限额及 4 线程解析；原始行只驻留 RAM。H1 九表规范化行内容一致。下一日预取已有两槽 16 GiB 实现，是否开启由本轮全期外推决定。 |
| `factor_computation_sse_phases.read_day` | 复用 H1 的 601 日不可变投影、完整 SHA、缺失和排除状态；不补默认码。 |
| `run_sse_adapter_acceptance.channel_indices / build_public_input` | 复用六频道 Q_equity 和原生公开 v5 输入。正式每遍重建输入；不能复用 pilot 的跨遍输入和当日参数交接。 |
| `formal_sse_calibration.collect_kernels / collect_structural` | 复用已有五核候选、独立公开入场第六核、双 λ42、结构支持和紧凑 F40 事实。仅显式扩展 v3 范围绑定，旧默认保留供历史复现。单日已有全 2,296 股支持与 F40 逐位证据。 |
| `run_open5m_kernel_calibration_szse_history` 的收据身份、发布和恢复 | 复用原子持久发布、SHA 回读和完成日恢复约束。`Campaign` 本身固定 wangly、深市股票池及历史 P75 准入，不能直接作为沪市协调器；新增沪市编排连接既有计算函数。 |
| `calibrate_hierarchical_kernel_scales / bind_marketability` | 直接复用股票日→日期→全期中位数、m/ln2、空正支持失败；第一遍全期冻结后才进入第二遍。 |
| `merge_worker_payloads / _write_day_pack_arrow / _global_supports / _depth_statistics` | 复用日级股票等权、日期等权的精确右连续支持及深度分层回退。保存逐股支持身份作优化逐位参照；不另写分位数算法。 |
| `calibrate_open5m_f40_stages.calibrate_f40_stages` | 直接复用 episode→anchor→cost→match_1 全期依赖和精确归约；日包使用原 `f40_sources.json`/receipt 契约。 |
| `formal_structural_binding.resolve_stock_metadata / resolve_stock_structural_scales` | 复用每股票日来源与深度解析，覆盖完整时点股票池。既有深市运行包验证固定 XSHE/344 与深市回放，沪市需要独立 schema 和 v3 来源校验，不能伪装成深市包。 |
| `formal_production_audit.aggressive_censoring_counts / sum_censoring_counts` | 复用 D9 分子和节点口径、月度合并及 10% 停止门。D7 错误保留现场并阻止后续日期。 |
| `SharedCompute` | 保留公共 CPU/内存账本；开启跨日或解析重叠时，各同时阶段合计受 16 核约束。没有证据前不默认开启重叠。 |

已读 P75、独立第六核、H0/H1、提速及生产分片报告。82.006481 秒只覆盖已恢复原始热页、预编译及 Q 索引条件，第二遍复用同日输入，且额外 P05 收尾为 8.532027 秒。该记录不能用作本轮全期速度门。H1 单路取数三日 163.691086 秒，两遍外推约 18.218 小时；热认证日的 2/3 路收益不能代表冷取数。

## 测量与留存约束

先用所有 601 日已有参考材料的低成本代理分层，以历史 CPU 记录回测日数；不发 COUNT 或聚合 SQL。冷日期每档不同，以工作量匹配后的行/秒和逐 SQL 返回时间评估账户并发；从 2 开始，不足 10% 即取上一档。测速子集第二遍显式使用已签收工程尺度，仅作计时和逐位对照，不能发布为正式冻结参数。

测速独立根拟定为 `/home/wenjie/hdd-store/outputs/sirui/sse-h2-h3-speed-20261027/`；控制根 `/home/wenjie/.local/state/sirui/sse-h2-h3-speed-20261027/`；派生热暂存 `/tmp/wenjie-sse-h2-h3-speed-20261027/`。初始持久预算 8 GB、待签收峰值 8 GB、故障余量 64 GB；沿用 PLAN 第 5 节：最新账户摘要 + 摘要后已知写入 + 本阶段包络 + 8 GB + 64 GB ≤ 644,245,094,400 字节。控制预算 64 MiB，系统盘至少保留 3 GiB 加尚未写入控制预算，热派生 ≤16 GiB 并计入 guard。实际准入须在运行前更新。

保留基线、最终候选的支持/事实、科学收据及计时至正式配置确定，最长复查日 2026-11-09。每轮比较后释放没有消费者的加工热副本，保留可复建配方及删除凭证。准备与检查累计超过 1 小时或预计正式工期的十分之一时，按比例规约缩为最小等价检查；全部正式日签收和停止门不缩减。

## 冷取数和基线记录

601 日已有 L1 `num_trades` 日合计作为代理，总量 28,951,281,162；与 13 个认证日开盘原始行量的相关系数为 0.967524。尚不能将它称作 CPU 相关性，CPU 回测在完整两遍测速后单列。按 15%、52.5%、90% 分层选出 2024-02-22、2025-02-10、2026-06-10，避开已知认证和测速日。各层代理为 33,030,414、47,292,279、68,556,285；3 路的配对冷日期为 2024-04-24、2024-11-25、2026-06-04，代理相差均低于 0.08%。

| 账户 SQL 并发 | 首次读取行数 | 取数秒合计 | 行/秒 | 单条 SQL 平均返回秒 | 相对上一档 |
|---|---:|---:|---:|---:|---:|
| 2 | 37,403,528 | 104.018892 | 359,583.99 | 0.716024 | — |
| 3 | 38,237,885 | 73.379941 | 521,094.52 | 0.554169 | +44.9% |
| 4 | 43,111,973 | 84.307420 | 511,366.29 | 0.758153 | −1.87% |

4 路另用 2024-09-27、2025-12-18、2026-05-19 的首次读取。达到不足 10% 的停止条件，选 3 路，不测 5 路。只调用 `configure_account_sql`；冷读登记与各档预算、SQL 遥测保存在独立控制根。基线仍用 2 路，候选正式配置使用 3 路。

基线已完成两遍、F40 四阶段、全期归约和运行包 resolve 验收，guard 正常退出。逐日签收收据的活动墙钟与状态如下；日志中的收尾时间略长，不能混用。

| 日期 | H2 秒 / CPU 秒 | H3 秒 / CPU 秒 | 通过 / 阶段排除 / 无证据 / 错误 |
|---|---:|---:|---|
| 2024-02-22 | 62.926811 / 323.716033 | 60.307218 / 574.632391 | 2263 / 0 / 1 / 0 |
| 2025-02-10 | 66.486263 / 418.567083 | 73.009877 / 696.566727 | 2273 / 0 / 4 / 0 |
| 2026-06-10 | 81.426906 / 551.077292 | 98.576116 / 981.050883 | 2310 / 3 / 0 / 0 |

两遍状态一致，特殊通道正 gap 为 0，D9 月门通过。H2 前两日计算有效核为 15.13、15.09；计算并非单核瓶颈。原始行全程只在 RAM，没有沿用跨遍输入。

首版保守外推为 **65.407602 小时**：H2 41,000.33 秒、H3 55,888.24 秒，归约/F40/运行包后续 138,573.11 秒，固定收尾 5.69 秒。H3 已按首次冷取数吞吐修正，两遍不能沿用复读热日期的低耗时。两遍 CPU 下限合计 43,092.87 秒（11.970242 小时），此下限暂未包含 F40 CPU，不能据它放行。代理与实测 CPU 的相关系数 H2 0.999839、H3 0.993551；三日期逐一留出回测最大相对误差为 14.97%、16.76%。初版后续按日期数整体放大，包含池启动的保守重复估计；后续细分启动固定项与按日项。

F40 首日四阶段的工作进程历时合计仅 12.97、34.06、27.42、92.50 秒，日阶段墙钟却约 31.56、98.47（含准备）、35.91、48.47 秒。每 16 股同步发布远端进度导致接收端等待；后续将高频进度写到本地控制根，日/阶段科学收据和支持产物仍完整持久发布并回读。

## 首轮完整候选

各轮都使用三个登记日期、正式两遍入口和已签收工程六核，第二遍重新取数并重建输入。全期参数尚不存在，这些结果只用于计时和等价检查。

| 运行 | H2 外推秒 | H3 外推秒 | 归约、F40 与收尾外推秒 | 固定秒 | 合计小时 | 已计入的 CPU 下限小时 |
|---|---:|---:|---:|---:|---:|---:|
| `baseline-r01` | 41000.332 | 55888.243 | 138573.106 | 5.688 | 65.407602 | 11.970242，缺 F40 CPU |
| `overlap-r01` | 19248.247 | 30938.431 | 23053.872 | 3.870 | 20.345672 | 14.284943 |
| `cpu-fork-r01` | 18012.137 | 27336.021 | 22972.279 | 6.644 | **18.979745** | 12.936716 |

首轮候选的两遍稳态有效核分别为 14.6574、14.3770，CPU 外推为 275451.49、429116.26 秒；两遍冷取数各外推 13958.23 秒。串行残差分别为 4534.48、6992.56 秒，父入口逐日控制外推为 409.78、1046.05 秒，最长股票分别为 9.42、18.30 秒。合计离已计入的 CPU 下限还差 21818.63 秒。

第二轮候选的两遍稳态有效核为 14.1313、14.4860，CPU 外推为 240643.16、379233.39 秒；两遍冷取数仍各按 13958.23 秒计入。串行残差分别为 2950.41、6470.32 秒，父入口逐日控制外推为 947.34、1114.24 秒，最长股票分别为 8.92、17.23 秒。合计离已计入的 CPU 下限还差 21754.90 秒。H2 未做对应数值优化，其波动不计作 D9 的收益。

上述 CPU 下限计入逐日与 F40 CPU，尚未单列归约等其他 CPU；后续墙钟已整体计入。F40 和归约目前按日期数保守放大，固定启动项的细分还未用于这一版外推。两轮均未达到速度门，不能作为正式运行的准入。

逐位对照通过：6854 个股票日的输入多重集身份、状态、逐股支持与权重、支持身份、D9 与日汇总，F40 事实归档、四阶段每日支持数组与科学审计，各级归约、六核、八组参数、运行包科学字段和 resolve 覆盖。时间、运行路径、真实执行版本等来源字段各自验 SHA，不要求不同运行的来源字符串相同。两份完整对照见 [首轮对照](2026-10-27-sse-h2-h3-speed-evidence/overlap-r01-comparison.json)、[第二轮对照](2026-10-27-sse-h2-h3-speed-evidence/cpu-fork-r01-comparison.json)。外推分解见同目录的 `*-projection.json`。

F40 继承进程池的四阶段数组与默认进程池在最小实例上逐位一致。第二轮实测 F40 共 100.744971 秒、625.349298 CPU 秒；episode、anchor、cost、match_1 分别为 9.263、21.678、13.464、54.585 秒。四次启动墙钟合计 0.544560 秒，不能把进程池启动列为当前主要收益。match_1 的平均有效核约 6.73，后续按全日剖析再决定 SH5 的顺序。

## P75 锚点与引擎线交接

`c108f4cc112c8e00eceda270996ff3d28c295ff0` 上的实际 P75 锚点通过：2026-06-30 全部 2296 股五核逐股统计与原 P75 r01 一致，独立订单支持身份及实际 values/weights 字节与第六核研究 r01 一致。参考 summary SHA 分别为 `00eabff0733c5279e143bcdb45894ee0ef31a21bc381f794dbaa29529347b41c`、`4856863f8fdc851a7a3dea437b5868badbfb208f1796f9f098f092fa38eaf947`。

七股为 600584、600667、600206、600522、603986、600487、600707，包含当日最重股。1 worker、16 worker 和反向顺序的支持、F40 事实及 D9 计数逐位一致。正式入口另按全部 601 份第一遍收据选第 451 位 D8 日期，并在该日的第二遍调用同一确定性检查；本轮没有执行这个正式日期序列。

600584 的调用剖析位于服务器测速根 `anchor-r01/PROFILE.json`，对应 `ff6b23b484f750e52bac2f9c0582d6bd0f422432`：总 CPU 22.797 秒，公开输入构建 1.647 秒，结构采集 18.508 秒，D9 2.047 秒。结构采集内共享 BBO 窗口约 8.731 秒，候选批构建约 3.471 秒，零惩罚动作准备约 3.405 秒；这些项有嵌套，不能相加。

D9 保留实际使用的四个前态列后，在同股同参数剖析中降至约 0.505 秒，支持、变体、F40 事实和 D9 计数仍与签收参考一致。BBO 块长 65536、8192、1024 的结构采集分别为 18.302、20.910、18.650 秒，均逐位通过，未见稳定收益，保留 65536。剖析结果分别保存在服务器 `profile-b65536-r01/PROFILE.json`、`profile-b8192-r01/PROFILE.json`、`profile-b1024-r01/PROFILE.json`。这些是单股诊断，不是全期速度门。

`05cff938b99878be65e4f32ac7adcfe415ca5c4a` 提供时间桶参数，默认仍为 250 ms；250 ms、1 s、3.11 s 仅有合成竞争最大值与计数逐位核对，未做非默认时间桶的真实测速。该模块和后续 BBO、配对、响应工作从新计划生效起归引擎线，沪市线不再修改。没有尚未通过、留在工作区的 BBO 改动。

## 新计划执行状态

按 [两市场提速计划](../../PLAN/2026-10-27-factor-speedup.md) 执行。计划已以单文件提交 `a9fe7e5322bc25cf0681e7fc00ed2786488fac05` 推送，并核对 GitHub main。第 4.1 节的本线代码已在清洁提交点；其他工作线的工作区修改保留。

历史 13 日原始认证 CPU 回测的代理相关系数为 0.933426，三日期分层估计总 CPU 的误差为 +6.0787%；该任务含独立外部认证，不等同于定参代码。它支持本轮三层日数选择，正式 CPU 外推仍使用本轮实测。见 [历史 CPU 回测](2026-10-27-sse-h2-h3-speed-evidence/historical-cpu-backtest.json)。

2025-02-10 两遍全日函数剖析已完成并逐位通过，详见下节。SH1–SH4 和 SH5 的实施与实测见后文。SH2 已获得本次 SQL 的 summary，详细 profile 权限不足，按计划交用户找洪玮。结构改写按新计划第 2 节验收；本线改动继续逐位核对。本线先完成而引擎未就绪时，按第 8.3 条汇报中间门并等待；最终达标仍须完成引擎集成和 SH7。

首轮盘点的测速线持久材料为 3,643,053,248 字节、315 个对象；后续留存以文末实测为准。参考输出和收据保留供 SH6 集成对照。pytest 的 21 个已核实目录别名已移除，测试目录内容保留；科学产物未据名称清理。

恢复签收的第一遍时，保留原执行版本 `9411eed33aa39525f53c74f2cbb3d571540bf802`。后续对象读写适配通过 AST 核对，要求 H2 实际消费的函数不变；兼容证明单独签收，不能将旧日收据改称新版本重测。新执行收据额外记录实际版本和科学代码身份。

共享对象层新增 wenjie 规范前缀识别；F40 与归约在已登记的有界热目录中按 SHA 读取派生对象，解决 S3FS 对新对象返回 PermissionError 的问题。wangly 原分支保留。下一日重叠复用 `DayPipeline`、`SharedCompute` 和跨进程 `ResourceLedger`：两日原始输入合计至多 16 GiB，计算预留合计 64 GiB，解析、Q 索引、股票工作和发布共同计入 16 核。未修改深市专用入口。

## 2025-02-10 全日函数剖析（第 4.2 节）

正式配置为 16 个股票 worker、两日在途、账户 SQL 3 路；单日诊断只占一个日槽，分别完成 H2 与 H3。实际代码 `76aba2ab727b0eb268f237f9a6d74fd9dd791fb6`，配对原生开关关闭。每遍 2277 个股票日，2273 通过、4 无证据、0 错误；全部 16 个股票进程及 6 个 Q_equity 时钟进程均有函数记录。

采用逐进程累计 cProfile，计时器为 `time.thread_time`，按 self CPU 汇总；原生内部指令只能计到可见调用边界。Python 内建容器和类型操作归 Python 层，NumPy/pandas 的 C 调用归其内部类，不能把 `isinstance` 的开销误记为 Numba 收益。逐股记录文件写出、进程派发、解析线程及主入口未计入函数 self 合计，进程树 CPU 另列。剖析有额外开销，只用于排序，不用于全期外推。

| CPU 范围（秒） | H2 | H3 |
|---|---:|---:|
| 进程树实测 | 1041.252 | 1681.262 |
| 取数与客户端整理 | 30.724 | 22.812 |
| 股票进程实测 | 895.690 | 1541.999 |
| 函数 self 合计（股票及时钟） | 953.670 | 1584.093 |
| Q_equity 时钟 | 96.745 | 95.355 |
| 行序无关输入身份 | 152.391 | 151.751 |
| 公开输入构建 | 422.143 | 447.828 |
| 六核采集（含配对） | 183.850 | 0.000 |
| 结构采集（含配对） | 0.000 | 686.271 |
| D9 | 0.000 | 102.439 |
| 其他规范化、支持身份与股票编排 | 98.541 | 100.449 |

上表函数阶段互不重叠。配对流以 `produce_pair_candidate_stream` 为边界，包含枚举、门槛、派发及全部 sink/reducer 的 finish；H2 为 50.906 秒（函数 CPU 的 5.338%），H3 为 89.564 秒（5.654%），两遍合计 140.469 秒。它是采集阶段的子项，不能再与采集阶段相加。H3 的 `build_pairs` 为 324.72 秒，但内含上游 `build_impacts` 139.15 秒等依赖，不能整个归为候选流。P75 最重单股的 BBO 占比不能代表这个全日。

| 函数分类 self CPU（秒） | H2 | H3 |
|---|---:|---:|
| Python 层 | 245.164 | 493.957 |
| numpy/pandas 内部（含 Arrow） | 688.793 | 1049.476 |
| Numba / 其他原生调用 | 19.713 | 40.660 |

两遍与基线当天逐位核对通过：2274 / 20466 个实际支持数组的 values、weights、dtype 和 eligible 计数，逐股输入多重集身份、核统计、支持身份、F40 事实归档、D9 与科学收据均一致。只比较共同日期的日输出，不把单日子集归约冒充三日或全期参数核对。完整证据及前 50 个累计成本函数见 [函数汇总](2026-10-27-sse-h2-h3-speed-evidence/full-day-profile-summary-r02.json)，签名 `5be6db58e0c97054a6bacd2b7d628ab1b51470bbb400381e7d7ca5217b85968a`。

py-spy 0.4.2 位于独立热目录，没有修改运行环境锁文件；首次 native 采样以 139 退出，没有 guard OOM 或 watchdog 事件，也没有可用采样文件。有效 cProfile 两遍 guard 正常退出；剖析与分析在 1 小时预算内完成。所有结果只用于计时和逐位对照，未启动 601 日。

### H2：self CPU 前 50 个函数

| 排名 | 分类 | 函数（文件:行） | self CPU 秒 |
|---:|---|---|---:|
| 1 | Python | `<built-in method builtins.isinstance>` (`~:0`) | 46.633997 |
| 2 | numpy/pandas | `_take_nd_ndarray` (`pandas/core/array_algos/take.py:120`) | 30.864070 |
| 3 | numpy/pandas | `_str_map` (`pandas/core/strings/object_array.py:46`) | 23.120695 |
| 4 | Python | `<built-in method builtins.len>` (`~:0`) | 17.186337 |
| 5 | numpy/pandas | `<lambda>` (`pandas/core/strings/object_array.py:165`) | 13.129645 |
| 6 | numpy/pandas | `_merge_blocks` (`pandas/core/internals/managers.py:2295`) | 13.065760 |
| 7 | numpy/pandas | `sanitize_array` (`pandas/core/construction.py:517`) | 12.439513 |
| 8 | numpy/pandas | `factorize_array` (`pandas/core/algorithms.py:548`) | 11.761545 |
| 9 | numpy/pandas | `__init__` (`pandas/core/series.py:392`) | 11.326478 |
| 10 | numpy/pandas | `__iter__` (`pandas/core/arrays/datetimes.py:647`) | 11.119897 |
| 11 | numpy/pandas | `comp_method_OBJECT_ARRAY` (`pandas/core/ops/array_ops.py:113`) | 10.752952 |
| 12 | numpy/pandas | `_instancecheck` (`pandas/core/dtypes/generic.py:42`) | 10.674494 |
| 13 | numpy/pandas | `__finalize__` (`pandas/core/generic.py:6258`) | 10.106195 |
| 14 | numpy/pandas | `<lambda>` (`pandas/core/strings/object_array.py:439`) | 9.761169 |
| 15 | Python | `<built-in method builtins.getattr>` (`~:0`) | 9.752582 |
| 16 | numpy/pandas | `<method 'copy' of 'numpy.ndarray' objects>` (`~:0`) | 9.676028 |
| 17 | numpy/pandas | `_check` (`pandas/core/dtypes/generic.py:37`) | 9.618687 |
| 18 | Python | `<lambda>` (`因子/algobench/src/algobench/formal_sse_inputs.py:69`) | 9.376450 |
| 19 | numpy/pandas | `f` (`pandas/core/strings/object_array.py:305`) | 9.315194 |
| 20 | numpy/pandas | `<built-in method numpy.empty>` (`~:0`) | 8.829249 |
| 21 | Python | `<genexpr>` (`因子/algobench/src/algobench/formal_exactness.py:273`) | 8.067224 |
| 22 | numpy/pandas | `_isna_string_dtype` (`pandas/core/dtypes/missing.py:305`) | 7.796576 |
| 23 | numpy/pandas | `__setattr__` (`pandas/core/generic.py:6323`) | 7.615655 |
| 24 | numpy/pandas | `vstack` (`numpy/_core/shape_base.py:218`) | 7.447831 |
| 25 | Python | `_hashable_series` (`因子/algobench/src/algobench/formal_exactness.py:259`) | 7.320680 |
| 26 | Python | `<method 'startswith' of 'str' objects>` (`~:0`) | 6.940306 |
| 27 | numpy/pandas | `<lambda>` (`pandas/core/strings/accessor.py:1830`) | 6.835499 |
| 28 | numpy/pandas | `<method 'reduce' of 'numpy.ufunc' objects>` (`~:0`) | 6.789678 |
| 29 | numpy/pandas | `copy` (`pandas/core/internals/blocks.py:816`) | 6.755500 |
| 30 | numpy/pandas | `<method 'searchsorted' of 'numpy.ndarray' objects>` (`~:0`) | 6.662069 |
| 31 | Python | `<method 'split' of 'str' objects>` (`~:0`) | 6.492671 |
| 32 | Python | `<method 'upper' of 'str' objects>` (`~:0`) | 6.206524 |
| 33 | Python | `_deepcopy_dict` (`/usr/lib/python3.14/copy.py:198`) | 6.088534 |
| 34 | Python | `deepcopy` (`/usr/lib/python3.14/copy.py:110`) | 6.010360 |
| 35 | numpy/pandas | `<lambda>` (`pandas/core/strings/object_array.py:395`) | 5.651578 |
| 36 | Python | `build_public_input` (`因子/algobench/src/algobench/sse_public_adapter.py:83`) | 5.493937 |
| 37 | Python | `clean_lifecycle` (`因子/algobench/src/algobench/formal_lifecycle_accel.py:111`) | 5.493489 |
| 38 | Python | `_sufficient_fingerprint` (`scripts/run_open5m_kernel_calibration_szse_history.py:1408`) | 5.403053 |
| 39 | numpy/pandas | `<lambda>` (`pandas/core/strings/object_array.py:488`) | 5.211021 |
| 40 | Numba/原生 | `<built-in method gc.collect>` (`~:0`) | 5.148049 |
| 41 | numpy/pandas | `__init__` (`pandas/core/generic.py:281`) | 5.061704 |
| 42 | numpy/pandas | `<method 'take' of 'numpy.ndarray' objects>` (`~:0`) | 4.854558 |
| 43 | numpy/pandas | `construct_1d_object_array_from_listlike` (`pandas/core/dtypes/cast.py:1591`) | 4.457273 |
| 44 | Python | `build_certified_sse_prestate` (`因子/algobench/src/algobench/event_prestate_accel.py:349`) | 4.438165 |
| 45 | numpy/pandas | `iget` (`pandas/core/internals/managers.py:1031`) | 4.385001 |
| 46 | numpy/pandas | `map_array` (`pandas/core/algorithms.py:1667`) | 4.325718 |
| 47 | numpy/pandas | `_get_indexer` (`pandas/core/indexes/base.py:3962`) | 4.161493 |
| 48 | numpy/pandas | `<built-in method numpy._core._multiarray_umath._unique_hash>` (`~:0`) | 4.072740 |
| 49 | numpy/pandas | `__new__` (`pandas/core/indexes/base.py:475`) | 4.010627 |
| 50 | numpy/pandas | `take_nd` (`pandas/core/array_algos/take.py:59`) | 4.005492 |

### H3：self CPU 前 50 个函数

| 排名 | 分类 | 函数（文件:行） | self CPU 秒 |
|---:|---|---|---:|
| 1 | Python | `<built-in method builtins.isinstance>` (`~:0`) | 77.689839 |
| 2 | numpy/pandas | `_take_nd_ndarray` (`pandas/core/array_algos/take.py:120`) | 34.421578 |
| 3 | numpy/pandas | `_str_map` (`pandas/core/strings/object_array.py:46`) | 30.215377 |
| 4 | Python | `<built-in method builtins.len>` (`~:0`) | 26.117259 |
| 5 | numpy/pandas | `<lambda>` (`pandas/core/strings/object_array.py:439`) | 21.655724 |
| 6 | Python | `deepcopy` (`/usr/lib/python3.14/copy.py:110`) | 21.098854 |
| 7 | numpy/pandas | `sanitize_array` (`pandas/core/construction.py:517`) | 19.672653 |
| 8 | Python | `_deepcopy_dict` (`/usr/lib/python3.14/copy.py:198`) | 19.279383 |
| 9 | numpy/pandas | `_instancecheck` (`pandas/core/dtypes/generic.py:42`) | 18.727700 |
| 10 | numpy/pandas | `__init__` (`pandas/core/series.py:392`) | 17.941150 |
| 11 | numpy/pandas | `_check` (`pandas/core/dtypes/generic.py:37`) | 17.115282 |
| 12 | Python | `<built-in method builtins.getattr>` (`~:0`) | 16.499633 |
| 13 | numpy/pandas | `__finalize__` (`pandas/core/generic.py:6258`) | 16.299423 |
| 14 | Python | `iterencode` (`/usr/lib/python3.14/json/encoder.py:207`) | 16.265731 |
| 15 | numpy/pandas | `factorize_array` (`pandas/core/algorithms.py:548`) | 15.830344 |
| 16 | numpy/pandas | `__iter__` (`pandas/core/arrays/datetimes.py:647`) | 15.371623 |
| 17 | numpy/pandas | `<method 'copy' of 'numpy.ndarray' objects>` (`~:0`) | 15.176896 |
| 18 | numpy/pandas | `__setattr__` (`pandas/core/generic.py:6323`) | 13.701492 |
| 19 | Python | `<method 'upper' of 'str' objects>` (`~:0`) | 13.211922 |
| 20 | numpy/pandas | `_merge_blocks` (`pandas/core/internals/managers.py:2295`) | 11.763786 |
| 21 | Python | `build_market_impacts` (`因子/algobench/src/algobench/formal_impacts.py:118`) | 11.342459 |
| 22 | numpy/pandas | `<lambda>` (`pandas/core/strings/object_array.py:165`) | 11.309870 |
| 23 | numpy/pandas | `comp_method_OBJECT_ARRAY` (`pandas/core/ops/array_ops.py:113`) | 11.262302 |
| 24 | Python | `<genexpr>` (`因子/algobench/src/algobench/formal_impacts.py:283`) | 10.971914 |
| 25 | numpy/pandas | `<built-in method numpy.empty>` (`~:0`) | 10.921187 |
| 26 | numpy/pandas | `<lambda>` (`pandas/core/strings/object_array.py:488`) | 10.115008 |
| 27 | numpy/pandas | `<method 'reduce' of 'numpy.ufunc' objects>` (`~:0`) | 9.606471 |
| 28 | numpy/pandas | `f` (`pandas/core/strings/object_array.py:305`) | 9.371774 |
| 29 | Python | `<lambda>` (`因子/algobench/src/algobench/formal_sse_inputs.py:69`) | 9.235421 |
| 30 | Python | `raw_decode` (`/usr/lib/python3.14/json/decoder.py:351`) | 9.117969 |
| 31 | Numba/原生 | `<built-in method fromkeys>` (`~:0`) | 8.924337 |
| 32 | numpy/pandas | `<lambda>` (`pandas/core/strings/accessor.py:1830`) | 8.903043 |
| 33 | numpy/pandas | `iget` (`pandas/core/internals/managers.py:1031`) | 8.818581 |
| 34 | numpy/pandas | `_isna_string_dtype` (`pandas/core/dtypes/missing.py:305`) | 8.785243 |
| 35 | numpy/pandas | `<method 'searchsorted' of 'numpy.ndarray' objects>` (`~:0`) | 8.724927 |
| 36 | numpy/pandas | `__init__` (`pandas/core/generic.py:281`) | 8.549202 |
| 37 | Python | `build_aggressive_clusters` (`因子/algobench/src/algobench/formal_chains.py:412`) | 8.483637 |
| 38 | numpy/pandas | `copy` (`pandas/core/internals/blocks.py:816`) | 8.307887 |
| 39 | Python | `build_f16_priority_primitives` (`因子/algobench/src/algobench/formal_structural_calibration.py:146`) | 7.854331 |
| 40 | numpy/pandas | `to_numeric` (`pandas/core/tools/numeric.py:47`) | 7.790359 |
| 41 | Python | `<genexpr>` (`因子/algobench/src/algobench/formal_exactness.py:273`) | 7.786544 |
| 42 | Python | `stock_worker` (`scripts/run_sse_public340_calibration.py:338`) | 7.225427 |
| 43 | Python | `_hashable_series` (`因子/algobench/src/algobench/formal_exactness.py:259`) | 7.190211 |
| 44 | numpy/pandas | `__iter__` (`pandas/core/arrays/masked.py:333`) | 7.094560 |
| 45 | Numba/原生 | `<built-in method gc.collect>` (`~:0`) | 6.848956 |
| 46 | Python | `<method 'split' of 'str' objects>` (`~:0`) | 6.708300 |
| 47 | numpy/pandas | `__new__` (`pandas/core/indexes/base.py:475`) | 6.658114 |
| 48 | numpy/pandas | `__getitem__` (`pandas/core/frame.py:4073`) | 6.494953 |
| 49 | numpy/pandas | `apply` (`pandas/core/internals/managers.py:317`) | 6.468416 |
| 50 | numpy/pandas | `<lambda>` (`pandas/core/strings/object_array.py:395`) | 6.228122 |

## SH1–SH4 函数级复用评核

正式调用链为 `formal_sse_inputs.load_memory_day` → `context_plan` → `query_plan.load_raw_day` / `_iter_code_range_pages` → `snapshot.io.load_table_code_range` → `bounded_page_io.load_bounded_code_range` → `page_processing.group_code_page`。范围规划、账户 SQL 许可、整页解析、超预算二分及逐股交付继续复用这条链，不新增取数实现。最近的共享修改包括 `ac535c4a` 的重股范围优先级；新页形状必须仍覆盖全部互不重叠区块。`scheduler.py` 的剖析准备钩子归深市线，沪市不修改。

SH1 只移除 `_iter_code_range_pages` 的 512 代码宽度上限，并接入运行独享的上一完整日密度提示。既有 48 MiB / 80 万行自适应目标及 64 MiB / 100 万行硬预算、超限二分、页准入和账户许可继续生效。密度提示只保存每个代码区块的行数、字节数、代码数与日期；按查询字段、代码区块和时间窗口身份隔离，成功完整取数后更新，失败不更新。每个运行的元数据预计小于 64 KiB，不含原始行，纳入既有控制目录包络。

SH3 的现行正式路径已是稳定哈希分组：唯一代码用 `factorize(sort=False)` 归一化，再以哈希组索引选原始位置，组内不排序，最后仅排序股票键。10-09 报告所指的整页排序已不在这条路径中。优先保留此公共函数，通过当前路径计时及代码归一化碰撞、稀疏股票池、组内行序、dtype、超大整数测试核实；没有依据再新增同类分组器。SH1 的输入等价检查同时覆盖这一复用决定。

## SH1、SH3、SH4 冷日期实测

页形状代码为 `adefbf967e5a28b3578234e09c8ad90476c6c412`。三路使用 2024-05-27、2025-03-03、2025-09-01，与旧三路日期的全日 L1 成交笔数代理分别相差 0.337%、0.330%、0.429%；低、中、高三层均覆盖。四路另取 2024-05-21、2025-08-01、2024-11-08，与新三路对应代理相差 1.089%、0.181%、0.429%。均在取数前核对本任务冷日期登记及既有认证日期；不清共享缓存，不以两组日期的墙钟绝对值判并发。

| 页形状 / SQL 路数 | 实际保留行 | 行/秒 | SQL 数 | 单 SQL 返回秒 | 首字节秒 | 首字节后传输秒 |
|---|---:|---:|---:|---:|---:|---:|
| 原页形状 / 3 | 38,237,885 | 521,094.52 | 197 | 0.554169 | 见旧遥测 | 见旧遥测 |
| 新页形状 / 3 | 37,274,410 | 472,075.28 | 129 | 1.014422 | 0.394451 | 0.572668 |
| 新页形状 / 4 | 38,840,456 | 463,829.22 | 124 | 1.354491 | 0.370699 | 0.938226 |

返回、首字节、传输列均为逐 SQL 平均；返回计时还含进程收尾等，不能强行等于另两列之和。冷日期的服务端真实缓存状态尚无 profile 计数，表中“冷”只表示未被本任务及已知认证读取，不承诺其他用户没有读取。

新三路 SQL 数少 34.52%，但吞吐低 9.41%，未取得墙钟收益。三日行数/客户端 CPU 秒为 7,560,869 / 19.862251、12,443,480 / 25.031089、17,270,061 / 28.980322；CPU 合计 73.873662 秒。三表稳定分组墙钟合计分别为 10.947466、5.959304、6.215722 秒，包含并发重叠，不能将它们当作每日独占 CPU。SH3 继续复用现行哈希分组，没有声称一个未发生的分组改写收益。

新三路两个区块的初始代码宽度依次为 `[80,80]`、`[1370,2000]`、`[408,1883]`，后两日使用上一完整日密度。64 MiB / 100 万行硬限制持续生效；最大完整页为 967,036 行、61,939,535 字节。超预算尝试中断、二分后重新读取，三路共丢弃 20,771,555 条尝试行，已计入实际耗时和字节；这些尝试没有进入科学输入。跨块密度变化造成重读，是当前取数剩余开销之一。

四路相对三路吞吐 −1.7468%，未达到 10% 的上探条件，停止于 4 路，选 3 路；没有测试 5 路。已通过唯一账户入口恢复为 3。各档使用不同冷日期，未按热日墙钟挑选上限。证据见 [三路](2026-10-27-sse-h2-h3-speed-evidence/sql-grade-paging-v2-3.json)、[四路](2026-10-27-sse-h2-h3-speed-evidence/sql-grade-paging-v2-4.json)、[账户决定](2026-10-27-sse-h2-h3-speed-evidence/paging-v2-sql-decision.json)。共享网关的合成深市等价、页密度、失败不更新及哈希分组检查为 13 项通过；沪市输入与外推相关检查另有 12 项通过。新页形状的三日完整入口及全量科学对照正在执行，尚未据单独取数计时更新完整速度门。

## SH2：Doris profile，供与洪玮核查

实际服务为 `doris-4.0.6-rc02-1663f25c16f`。只对 2025-11-26 的正式第一张 order 范围页开启会话级 `enable_profile=true`、`profile_level=2`，没有修改全局设置。该日期首次登记取数，只有一条原始查询，无二分或复读；页内容只在内存。

```sql
SELECT seq, channel_no, code, qty, price, data_time, side, order_id, ord_type
FROM `order`
WHERE date = '2025-11-26'
  AND data_time < '2025-11-26 09:35:00'
  AND code >= '600000' AND code <= '600079';
```

Query ID：`c8ece756a7641a8-98694279e6a1a9d0`；执行时间为北京时间 2026-10-27 14:29:07–14:29:13。返回 266,197 行、16,899,388 TSV 字节，客户端全路径 5.618014 秒，SQL 首字节 3.299736 秒、其后传输 2.193878 秒，解析 0.071919 秒、分组 0.045396 秒。返回字节不等于服务端扫描或远端读取字节。

| 要核对的项目 | 当前证据 |
|---|---|
| 返回行数 | 266,197 |
| 扫描行数 / 返回比例 | 详细计数未取得 |
| key range / zone map 过滤行 | 详细计数未取得 |
| 远端读取字节 / 文件缓存命中 | 详细计数未取得 |
| data_time 是否有效跳过窗口外数据 | 尚不能判定 |

`SHOW QUERY PROFILE` 可以读取本次 summary；带 query 路径的形式在当前部署仍返回查询列表，不能冒充 operator tree。详细 `/api/profile/text?query_id=...` 接口返回 HTTP 200、业务码 401、`Unauthorized / Need auth information.`。现有 MySQL login path 认证可用于 SQL，没有把凭据导出或另设 HTTP 认证。需要洪玮从执行 FE 按上述 ID 导出完整 text profile，重点提供扫描/返回、key range、zone map、远端字节、缓存命中以及 data_time 的扫描过滤计数，再讨论 P6 中的 SQL 形状；本线没有实施 IN 列表、Flight SQL 或 rollup。

此处是详细 profile 访问受阻，单页取数与 summary 已成功；不据此停止独立优化。凭证见 [Doris 剖析摘要](2026-10-27-sse-h2-h3-speed-evidence/doris-profile-summary.json)。获取方式依据 [Doris 4.x Profile 指引](https://doris.apache.org/docs/4.x/query-acceleration/query-profile/) 和 [Profile API](https://doris.apache.org/docs/4.x/admin-manual/open-api/fe-http/query-profile-action/)；实际能力以本次调用为准。

## SH5 函数级复用评核

全日剖析的公开输入构建 CPU 为 H2 422.143 秒、H3 447.828 秒；其中 reconstruction 为 44.496 / 43.585 秒，prestate 为 91.257 / 107.953 秒，input_construction 为 276.934 / 286.805 秒。后者包含 lifecycle 78.511 / 79.722 秒及其他 DataFrame 装配，不能把嵌套项重复相加。

优先处理可保持原计算顺序的重复转换：`formal_sse_inputs.normalized_stock_rows` 的代码归一化可复用 `run_sse_adapter_acceptance.normalized_native_codes` 的唯一值字典实现，原函数体移入可复用模块，原入口保留导入；dtype 已相同的列不再转换，首排序键唯一时沿用同一稳定顺序而省掉其他排序键。`sse_channel_sequence.build_channel_index` 的代码转换须保留其自身 astype/缺失/补零语义，仅在唯一值上执行同一字符串链；不能借此改变 bytes 或缺失代码语义。int64 列省略等值转换，seq 唯一时省略等价的整行去重。回放与配对函数归其他工作线，不改。

F40 继续复用 `_matching_pool` 及同一个 16 worker 进程池；`day_concurrency=2` 只让两个日期向这个池送任务，anchor 保持现有单日调度。不为每个日期另开一套 16 worker。是否采用两日在途由后续完整实测决定，参数冻结和四阶段顺序保持不变。

`192f711ec3c9d4665fc4c0a6aacacf3455b9786a` 完整三日采用 F40 两日在途。与新页形状、F40 单日在途的 `221719b595f93225168a134876e7b952155f526b` 相比，完整边界外推由 20.924452 降至 17.786823 小时；这次同时包含字典归一化、省略等值转换和 F40 调度，不能把差值全归给其中一项。F40 实测 77.395005 秒、636.911778 CPU 秒，四次池启动合计 0.626121 秒；相同池同时接收两日任务，阶段墙钟小于单日在途的 92.721460 秒，CPU 略高。完整 18 项逐位对照通过，见 [对照](2026-10-27-sse-h2-h3-speed-evidence/normalize-r01-comparison.json)。

本线 H2/H3 定参路径不产生 P4 列出的四张生产审计表；实际保存的逐股校准支持、F40 事实和阶段审计继续作为测速样本参照。没有在本线重复改写归深市线或引擎线负责的生产审计模块。

`1fd714cee19a2759c019846a492f3386fc9dd3bc` 对新运行先核实结果前缀没有日检查点，之后省去每个日期对不存在收据的远端探测；已有运行仍逐日验证检查点身份和产物 SHA。H1 复用已签收字节账本，并核对 complete、catalog 的完整 SHA 和大小，逐日投影仍逐次验 SHA。该控制路径的 3 项最小检查通过，没有跳过正式恢复验证。

### 完整边界外推口径

`*-projection-v2.json` 从 guard 的业务启动计至 COMPLETE 发布和进程退出，扣除冻结。两遍 CPU 按 601 日代理总量 / 测速代理总量（194.461848）放大；依据稳态有效核、串行残差、逐日控制和填充/排空估算，冷取数按本轮实测吞吐应用于两遍。认证日和复读日期只用于逐位比较，不能把其热取数用于外推。

全期六核归约与 bind、各组归约、F40 四阶段、运行包构建和 resolve 按同一正式代码在三日子集执行，按 601/3 放大；F40 池启动只计一次。所有这些阶段的实测 CPU 均进入 16 核计算下限。加上完整 guard 中未包含在阶段计时的启动收尾，以及 30 次全量目录核对所需的额外分页预算。两份较早数值运行的最终容量尾项通过纯控制等价检查补测，原科学结果和运行版本保留；压缩版则在完整运行内直接计量。

D8 的一次确定性检查暂计入历史已签收的 100.466631 秒墙钟、174.806656 CPU 秒。它是中间门的时间预留；最终代码的全 P75 锚点和进程数/股票顺序验证仍须在 SH7 执行，不能据历史结果放行最终门。

## SH5：日级控制记录无损压缩与容量复核

物理盘点发现，H2 三日的 supports 约 8.68 MB，stocks JSON 约 50.99 MB，另有 receipt JSON 约 17.68 MB。全部保留字段按 PLAN 的“已写 + 余日均值 × 1.25”外推，原布局会超过 H2 的 5 GB 包络；旧的 artifact 字节合计还漏计了 receipt。这个问题必须在正式运行前处理。

`_write_day_pack_arrow` 已有 Zstd，直接复用。只将逐日 `stocks.json` 和 `receipt.json` 用 gzip 6 保存为 `.json.gz`，所有 JSON 字段保留，解压字节与原 durable_json 编码一致。运行身份显式登记 `daily_control_codec=gzip-v1`；日收据读取按身份选择格式，旧 JSON 结果继续可读。`ObjectPublication.read_json` 仅对 `.gz` 后缀增加解码，普通文件与深市现行原生读取分支保持原行为；存储 SHA 仍针对实际压缩字节。

已有三日元数据的 gzip 6 诊断：H2 stocks 合计约 6.37 MB、receipt 约 0.96 MB，新增压缩 CPU 合计约 0.45 秒。gzip 9 的体积再少约 0.72 MB，CPU 合计约 1.74 秒；先用已能满足包络的 gzip 6，最终选择仍以完整速度门为准。没有重新读取 Doris 或减少支持、权重、身份与科学收据。

容量盘点改为按实际对象前缀计入日收据、F40 加工缓存和全期文档，H1 已冻结投影按本账户实际留存字节计入 H2，且继续检查 1 GB 子预算。总体 5 GB / 320 GB 包络不变，前五日及后续周期性准入仍执行原公式。测速三日额外输出 601 日留存预估，不能替代正式前五日的复核。

最小检查 7 项通过，覆盖中文、超大整数、负零、压缩字节 SHA、普通/原生读取分支和新旧日收据格式；没有访问 wangly。共享对象模块修改前已核对最近提交和工作区，仅新增后缀解码。压缩代码的完整三日重测和全量逐位对照已完成，结果见下节。

## SH5 三日完整中间门

压缩版实际运行代码为 `1fd714cee19a2759c019846a492f3386fc9dd3bc`，分析和网关小样本代码为 `7630e0ac2ecf3897ac41fa11cd69fd7cdba71985`。配置为 16 核、100 GiB、swap 0、SQL 3 路、两日在途、F40 两日在途共享一个 16 worker 池，配对原生开关关闭。启动至运行包验收、COMPLETE 发布和退出共 431.397562 活动秒，峰值内存 17,824,739,328 字节；全程平均有效核 8.9404，稳态两遍另列。没有冻结时长。

下表三轮均按完整边界 v2 口径；前文 65.407602 / 20.345672 / 18.979745 小时保留为原始 v1 历史记录，不把旧口径下限冒充完整下限。

| 运行 | H2 秒 | H3 秒 | 全期后续秒 | 固定与检查预留秒 | 合计小时 | 完整 CPU 下限小时 |
|---|---:|---:|---:|---:|---:|---:|
| `paging-v2-r01` | 18504.322 | 34900.351 | 21681.070 | 242.284 | 20.924452 | 13.911367 |
| `normalize-r01` | 18065.125 | 27456.657 | 18398.902 | 111.877 | 17.786823 | 13.094751 |
| `codec-r02` | 17651.851 | 28355.178 | 17735.216 | 1297.285 | 18.066536 | 13.080060 |

最新中间门为 **18.066536 小时**，完整计算下限 **13.080060 小时**，差距 **17,951.314 秒（4.986476 小时）**，未达到 12 小时。相对上一轮 17.786823 小时增加 0.279714 小时；不能将压缩作为全期墙钟提速宣传。保留 gzip 6 是因为 H2 必须满足 5 GB 包络，所有字段仍完整保存。

| 分解 | H2 | H3 |
|---|---:|---:|
| CPU 外推秒 | 233909.933 | 392542.361 |
| 16 核计算下限秒 | 14619.371 | 24533.898 |
| 冷取数外推秒（被重叠部分不重复相加） | 15407.626 | 15407.626 |
| 串行残差秒 | 3431.065 | 6617.248 |
| 逐日控制墙钟外推秒 | 1582.912 | 1405.564 |
| 填充/排空秒 | 36.364 | 49.934 |
| 最重股票实测秒 | 9.153 | 18.852 |
| 稳态有效核 | 14.5897 | 14.5928 |
| 全期墙钟秒 | 17651.851 | 28355.178 |

各项包含重叠，不能把冷取数、CPU/16 与串行残差简单相加。日级控制计入归并、收据发布与检查；正式两遍都重取数、重建 Q_equity 和公开输入。最新代理与 CPU 的相关系数为 H2 0.993911、H3 0.988161，三日期逐一留出回测最大误差 17.85% / 11.51%。这些误差与历史 13 日的 +6.08% 总量回测一并保留，外推不是精确工期承诺。

全期后续 17,735.216 秒中：六核归约与 bind 为 96.658 秒，各组归约 2,843.273 秒，F40 四阶段 14,700.364 秒，运行包构建与 resolve 94.921 秒。F40 实测 73.769771 秒、619.144320 CPU 秒；episode / anchor / cost / match_1 分别为 5.481 / 18.764 / 12.292 / 35.877 秒，四次池启动合计 0.392208 秒。F40 仍是最大的后续项，其全期 CPU/16 下限约 7,746.2 秒。

固定与检查预留 1,297.285 秒包括启动收尾 15.282 秒、D8 一次 100.467 秒，以及周期性全量核对额外分页的 1,181.537 秒。额外分页以本轮一次容量全量核对的 5.987517 秒估算，较上一轮控制探针慢，放大为保守预留；并非又发生了 1,181 秒实际单次等待。正式 601 日按第 5 日、每 50 日及收尾核对，两遍合计保守计 600 个目录页。完整公式、原始 CPU 和各全期步骤见 [最新外推](2026-10-27-sse-h2-h3-speed-evidence/codec-r02-projection-v2.json)。

最新 18 项对照全部通过：H2 实际 6,849 个、H3 61,641 个支持数组，逐项比较 values、weights、dtype、shape 和 eligible；另核对逐股多重集身份、支持身份、F40 事实与四阶段支持/审计、逐日和全期归约、六核、八组参数、运行包科学内容、计数与 resolve 覆盖。6854 个股票日两遍状态均为 6846 通过、3 阶段排除、5 无证据、0 错误，特殊通道正 gap 为 0，D9 通过。边界翻转清单为空；本线改动全部使用逐位门，没有放宽到结构改写容差。对照签名 `1f80b4551a711b382cfea1c8f1a82dd56a2603ba195279b8d356d516c20c2602`，见 [逐位证据](2026-10-27-sse-h2-h3-speed-evidence/codec-r02-comparison.json)。

### 共享模块对深市的影响

取数改动仅调整页宽与密度提示，SQL 条件、返回字段、过滤、dtype 和稳定组内顺序不变。大于 512 代码的分支由合成深市稀疏股票池和本轮沪市真实大页共同覆盖；原共享网关仍使用稳定哈希分组。

在 wenjie 用 2026-06-30 的 000001、000002、000005 做最小真实网关核对：单代码固定页 9 条查询与三代码自适应合并页 3 条查询，三表保留 28,373 行，完整字段的行序无关身份、dtype、缺失掩码全部一致。合并页额外取到的 273 行池外记录在本地过滤；000005 两侧均无行。只保存摘要，没有原始行落盘，也没有把这个复读样本用作冷吞吐。见 [深市输入证据](2026-10-27-sse-h2-h3-speed-evidence/gateway-szse-comparison.json)，签名 `872907579ddf3b267427fb9d174c0513821236be4cec81d881c38d0dcb5660e9`。

共享 `ObjectPublication.read_json` 的 gzip 支持以最小检查验证普通及原生读取分支；深市现行普通 JSON 行为保持不变。未修改深市专用入口，未访问、同步或运行 wangly。回放、配对和评分的后续共享改动仍归原工作线，最终集成须在交付版本上重验。

## 留存、峰值与测速总量

压缩版三日 H2 物理日结果及全期元数据为 16,014,200 字节；H1 签收载荷加 catalog/complete 为 82,488,081 字节，低于其 1 GB 子预算。按 PLAN“已写 + 剩余日均值 × 1.25 + 固定投影”外推 H2 为 **4,088,707,114 字节**，低于 5 GB。H3 加工缓存尚在时为 1,076,644,523 字节，全期峰值预估 **269,340,571,504 字节**；释放后留存外推 **196,483,862,724 字节**，均低于 320 GB。三日预估只供准入准备，正式第 5 日及后续周期检查照常执行。

完整对照完成后，按逐对象 SHA、账户、绝对前缀、挂载边界和运行引用验证，分开执行删除与回读核对。五个已完成旧轮次共释放 30 个 F40 episode 缓存对象、1,454,872,971 字节；压缩版另释放 6 个、291,236,778 字节。原始 F40 事实、全部参照支持、收据、参数与计时保留，缓存可由原事实及冻结 episode 参数重建。没有未保存成果随缓存删除。见 [旧轮次凭证](2026-10-27-sse-h2-h3-speed-evidence/f40-cache-release-receipt.json)、[压缩版凭证](2026-10-27-sse-h2-h3-speed-evidence/codec-cache-release-receipt.json)。

44 个函数剖析文件已归档为 7,693,686 字节，完整 SHA `949ee10d5fcbf242aa8b92e24d2ff2161c00438f689bc034d8e47ab6ea1ab6ed`；回读验证后释放本地原件及重复包共 24,666,634 字节。归档保留供引擎线读取，见 [归档身份](2026-10-27-sse-h2-h3-speed-evidence/full-day-profile-archive.json)及 [热副本释放凭证](2026-10-27-sse-h2-h3-speed-evidence/profile-hot-release-receipt.json)。

最后容量盘点时独立测速根约 **5.65 GB**（5,652,435,994 字节、626 对象，随后只新增少量本节元数据）；各轮盘点最大已知留存约 6.30 GB，8 GB 包络未超限。热目录 63,218,354 字节、控制目录 3,403,789 字节；系统盘余量 3,989,008,384 字节，高于本次要求的 3,284,930,547 字节。账户摘要加已知写入、8 GB 测速包络、8 GB 待验收及 64 GB 故障余量的保守峰值为 229,145,327,364 字节，低于 644,245,094,400 字节硬限。见 [收尾容量凭证](2026-10-27-sse-h2-h3-speed-evidence/final-retention-capacity.json)。参照输出和科学收据仍保留至正式配置确定，最晚于 2026-11-09 复查；本线没有待删除的已验收 F40 episode 缓存。

截至 2026-10-27 16:13:38 北京时间，54 份本任务 guard 的活动墙钟合计 **4,923.524 秒（82.06 分钟）**，含 13 份非零退出记录，首尾跨度 **16,342.292 秒（4 小时 32 分钟）**。分项为完整/恢复定参运行 3,473.117 秒、独立冷 SQL 档位 339.595 秒、正确性与单股诊断 544.883 秒、全日剖析及分析 340.447 秒、准备/比较/存储检查 225.483 秒。合并于定参运行的旧 2 路基线取数没有重复计入独立 SQL 项。未计本机编辑、Git 和短元数据读取的人工周转时间，见 [guard 时间账本](2026-10-27-sse-h2-h3-speed-evidence/guard-timing-summary.json)。

全日剖析只做计划指定的一天，两遍及分析在 1 小时内完成。按总量复核，本轮使用三日已有参照，不扩成更多全日，不重复跑 4/8/16 worker 整日；纯容量控制改动用等价探针，未触发分支用最小检查。最终 P75 锚点与确定性检查留到引擎集成后的 SH7 做一次；这没有缩减正式 D8 日期检查。

## 当前状态与后续交付点

本线 SH1–SH5 已完成实施、相应有界实测及逐位验收；SH2 的详细扫描计数因权限不足已在独立章节记录，供用户向洪玮取证。账户 SQL 上限选定 3，日级两日在途和 F40 两日共享池继续保留。最新中间门 18.066536 小时未达标，完整 CPU 下限 13.080060 小时，仍须降低 CPU 与 F40 后续墙钟。

核对引擎报告时尚未提供 E5“集成就绪”，真实重股 E4 和最终逐股融合仍未完成。按 PLAN 第 8.3 条，在本线中间门和报告交付后停下等待。引擎 E5 交付后再做 SH6；SH7 必须在最终代码上完成三日完整速度门、2026-06-30 全 2296 股五核与独立订单支持锚点，以及含最重股的进程数/股票顺序逐位检查。前文旧代码 P75 锚点仍是已签收历史证据，不能称为最终代码验收。

| 状态 | 本轮核实结果 |
|---|---|
| 本机提交 | 沪市配置/协调入口与分项优化已分目的提交到 main；新计划首个提交仅含 PLAN 文件。数值中间门执行 SHA 为 `1fd714cee19a2759c019846a492f3386fc9dd3bc`；分析入口 SHA 为 `7630e0ac2ecf3897ac41fa11cd69fd7cdba71985`。 |
| GitHub 推送 | 上述提交均经 GitHub main 祖先核对；本报告和新增证据作为独立交付提交发布，最终 SHA 在交付消息中列出。 |
| wenjie 同步 | 数值运行前已同步并核实 `1fd714ce`；分析与深市网关小样本前同步并核实 `7630e0ac`，均先核对运行引用与干净 main。文档交付后再同步其提交。 |
| 服务器运行 | `codec-r02` 完整两遍、全期后续与运行包 resolve 正常退出；逐位比较、网关小样本及留存验收正常退出。仅有界运行，未启动正式 601 日。 |

主会话配置和原始 turn_context 已核实为 `gpt-6.1-sol / xhigh`；没有新增模型调用或子代理。wangly 未访问、未同步、未运行。本机其他工作线的未提交修改保留，未夹带进沪市提交。

## 2026-10-28：SH6 接入评核

E5 交付为 `f67d643d`，接入基线 `23b63e1f8cda4d0f984fea156f772faba2e10860`。会话读取接口对单轮内容连续返回超长错误；本节依据已提交 E5 报告和原始签收 JSON，不把会话标题当作交付证据。主会话配置与本轮原始 turn_context 均核实为 gpt-6.1-sol / xhigh。

函数级复用决定：`PairNativeExecution` / `pair_native_execution` 直接包住现有 `measured_stock_worker`，沿用股票间 SharedCompute 和 ResourceLedger；不改配对、回放、评分或共享比较器。`current_native_library().identity` 校验并登记源码、.so、ABI、编译参数及许可，写入运行身份和科学代码身份。日收据、归约、冻结、恢复、D7/D9 与运行包验收继续复用正式协调器。

先采用父股票 4 GiB 预约，其中原生总状态 2 GiB（根状态 512 MiB、每分区 64 MiB、收尾 512 MiB）、工作区 256 MiB；该总额覆盖所有同时分区，输入与其余 Python 状态使用剩余预约。原生线程只借同一账本的空闲 CPU，不与旧分片叠加；超限明确失败，不裁剪候选。F40 在已固定的 fork 池中继承同一开关，单线程组件继续受既有候选缓存与匹配内存保护，不另开股票线程池。实测后决定采用的线程配置。

先复用 E5 已通过的三只沪市 P75 重股和 1/4/8/16 线程组件证据；补一次市场入口最重股配置检查，再用既有测速三日完成 SH6 全链核对和速度门。不重复全日剖析或 SQL 冷档网格。三日原始行仍只驻留 RAM；第二遍继续用签收工程六核，仅计时和跨版本对照。

沿用独立测速根 8 GB 包络、16 GiB 热目录及 64 MiB 控制预算。现有留存约 5.65 GB，候选单轮预计额外约 1.1 GB（含 F40 阶段缓存），比较后及时释放可重建缓存；同时只保留一个新的待验收候选。启动前按最新账户摘要、实际任务目录与既定公式重新准入。正式 601 日仍未获授权；wangly 不访问、不更新、不运行。

### SH6 日内身份批量化评核

已签收全日剖析中，输入身份为 H2 152.391 / H3 151.751 self CPU 秒；其中包含大量逐股 pandas 调用。复用 `formal_exactness.frame_exactness_identities` 的列哈希共享和严格递增行位置投影：每表只规范化、排序和哈希一次，再按股票行位置输出原 v1 身份；不更换哈希、字段、dtype、缺失掩码或组内规范顺序。混合源 dtype 或代码归一化后分组不对应时，直接沿用原逐股入口。共享精确哈希模块不修改。

原始股票帧只作只读输入，批量规范表、列哈希和位置数组均在 RAM 中；返回后只保留不可还原行情的身份字典。父入口把该阶段计算预约由 2 GiB 提高到 8 GiB，仍在两日共享的 64 GiB 计算账本内；原始日槽合计 16 GiB 与 guard 100 GiB 不变。日收据单列批量身份墙钟和 CPU。

最小检查覆盖重复行、缺失值、大于 2^53 的序号及混合 dtype 的回退路径，并与原逐股身份逐位比较。正式三日候选同时用于判断 CPU 收益和完整输入身份一致性，未追加冷日期查询。原生 F40 匹配工作区为 1 GiB，沿用既有 48 GiB 匹配互斥保护；股票原生状态与 4 GiB 父预约不变。

### SH6 整表身份候选与比较诊断

`adcaae70` 上的 `sh6-batch-r01` 完成三日两遍、四阶段与运行包 resolve，活动墙钟 545.182 秒；外推 **18.387751 小时**，CPU/16 下限 **13.347069 小时**，差距 **5.040682 小时**。H2 / H3 分别外推 18,264.690 / 31,338.923 秒，两遍 CPU 为 251,355.955 / 393,903.159 秒，稳态有效核 14.119 / 14.211。冷取数两遍各预留 15,407.626 秒；串行残差 16,410.481 / 30,903.464 秒与 CPU、取数互有重叠，不能相加。后续归约与运行包合计 16,470.769 秒，其中 F40 13,762.919 秒；固定检查预留 121.523 秒。该候选没有改善全期墙钟。

其六个逐日结果与原生前一轮逐位一致，覆盖输入多重集身份、支持值与权重、逐股科学内容、计数及 F40 事实。跨 Python / 原生的完整比较尚未通过：137,187 项检查中 118,016 项逐位、19,171 项进入容差路径，已比较的浮点最大相对误差为 7.787116407412242e-16；`structural/parameter_groups` 的离散诊断仍待分类，不能据此宣布没有边界翻转。

比较器原先为一个离散差异展开整棵输入树，未完成的原子写入占用系统盘 3,940,548,608 字节并触及配额。经文件绝对路径、账户、文件系统、大小、修改时间、完整 SHA 和进程引用核对，仅删除这一残片；两个签收 COMPLETE 与全部数值结果保留。释放后系统盘已用 6,150,292 KiB，恢复约 3.94 GB。计划与凭证保存在测速根 `comparison-partial-release-plan.json` / `comparison-partial-release-receipt.json`。

诊断继续复用共用浮点比较器；类型、离散值和结构改为成对遍历，只记录实际差异路径与标量，超过 100 例明确标为未完整列出且不放行，发布前再检查 8 MiB 上限。此修改不改变数值判定；已有数值结果可直接重验，不重取行情、不重算定参。

整表规范表在父进程中串行处理，使高工作量日的准备阶段变慢。下一候选继续复用同一列哈希 API，将每表股票按代码分成最多 32 股或累计 131,072 行的小批次（单个重股不拆），三表各占一个 worker。父进程预约恢复 2 GiB，三表 worker 各 4 GiB / 1 CPU，均从既有账本扣除。最小检查增加跨批次边界与倒序股票字典；同一 v1 身份须逐位一致。

SH6 两轮参照仍须留存至正式配置确定，因此独立测速目录包络由 8 GB 调为 12 GB；这只是本任务留存准入，正式 H2 5 GB / H3 320 GB 子预算不变。系统盘继续只放有界控制与缓存，热目录 16 GiB、控制 64 MiB；账户准入仍使用实际摘要 + 已知写入 + 整个测速包络 + 8 GB 待验收 + 64 GB 故障余量。新一轮启动前重新盘点和校验公式。

### SH6 压缩分布与匹配身份验收

完整比较已将差异限制为：两项全期浮点支持哈希、lambda42 压缩段数 2,436,455 / 2,436,445、三日 F40 cost 压缩数组长度，以及 match_1 的混合浮点匹配哈希。三日两侧原始 F40 事实档案 SHA 及 cost / match 冻结参数逐位相同。

复用 `_matching_pool`、`local_f40_sources`、`read_f40_prepared_source`、`collect_f40_stage` 和两条实际 `match_f40_sources` 路径，从已有签收事实做有界核对：逐股 cost 分布用共用股票支持比较器，两侧日数组各自从已比较股票分布精确重建；选中匹配按 episode / replacement ID、序号、dtype 和行序逐位，浮点按共用列容差。重放得到的完整匹配旧哈希还须分别等于各自原签收审计，防止诊断另跑了不同配置。全期质量哈希和压缩段数也分别用已验证日支持重建，对照其原运行包。这些证明未通过时，不放行相应差异。

该检查只读取已留存事实，不查 Doris，不保存行情原始行或新增逐订单明细；沿用 16 worker、原 F40 48 GiB 图内存准入和 512 MiB 候选缓存。按总量复核，不再扩充日期、全日剖析或并行度网格。

### SH6 F40 日期调度评核

小批次三表候选在 `de11c70e` 上完整运行，活动墙钟 401.307 秒。完整外推约 16.62 小时、CPU/16 下限约 12.58 小时，仍未达标；冷取数参数与正式新页形状一致后再签最终数值。下一轮只测现有三日事实的 F40 调度，不重复两遍取数。

函数级复用：`stage_concurrency` 已支持分阶段覆盖，`_bounded_days` 和 `_matching_pool` 共享固定池，`ValidatedF40SourceCache` 已有 8 GiB 字节准入及使用中保护。增加三日在途、anchor 三日配置，归档日各留一个 CPU，anchor 池最多 13 个 worker，其他阶段仍为 16；内存、图准入与方法不变。原默认 anchor 单日与 15 worker 保持。对照直接复用已有 `benchmark_open5m_f40_resource_pipeline.compare_stage`，覆盖精确支持、计数、阶段身份及去掉进程计时后的逐股审计。其旧 CLI 只接受固定两日 SZSE R19 输入，不能用于本次沪市三日及原生构建身份，因此增加薄的沪市入口装配已有函数。

本轮本机测试的默认 pytest 临时根没有读取权限，改用本任务新建的独立临时根后，协调器 22 项通过、2 项平台跳过；调度最小检查 2 项通过。未改临时根权限或系统策略。

F40 逐股原生核对已通过：三日 6,846 股、5,995,422 条选中边身份一致，cost 分布最大相对误差 5.025553492014753e-16，两侧日数组均精确重建；证明签名 `0366a8d0a7c6f819135aba3d04af8c1be018fc7d56dfadcab53de597e103053a`。完整科学审计仍未过门：候选 best / second 浮点值的微小差异经相减后，在 gap 的最小分位统计上放大，最大相对误差 9.982926504945086e-11。没有放宽容差或跳过这些统计；该项还需修正诊断计算路径后重验。匹配选择本身已逐边通过，不能将浮点统计超限写成边界翻转。

F40 调度探针应从原运行首阶段的 `input_parameters` 启动，不能把末阶段冻结参数回填到第一阶段。入口已绑定首阶段原始参数，后续门限仍由四阶段依次冻结；探针的支持、计数、身份和科学审计须同时与原运行逐位一致，才能采用其速度。

### SH6 全期支持归约评核

H3 全期结构归约在最新三日占 12.173 秒（13.294 CPU 秒），外推墙钟 2,438.642 秒。`_global_support` 与 `right_continuous_quantiles` 的九个支持任务独立；`_global_supports` 能减少读次数，但同时留存多组全期数组，尚无全 601 日合计 16 GiB 准入证据，因此此轮采用原单组函数的进程并行，不改变归并或浮点顺序。

新沪市装配模块先逐日只读支持描述符，累计各任务的精确长度，按现有每项 48 字节归约公式，加最大解码批次的双份空间及每进程 512 MiB 计算准入；九项最多占九核，共享 72 GiB 账本。每项返回标量分位及质量收据后归还分配器空闲页，原 depth 后备层级步骤等池关闭后继续执行。小检查覆盖全日源长度、最大批次、缺失/重复支持，以及与原分位及质量函数逐位相同；真实三日仅单测此步骤，不重取行情。

此装配仅由沪市协调器调用。共享回放、取数、配对、SharedCompute 与深市入口均未修改；科学代码身份仍包含所有实际源文件。F40 调度扩展对既有单日 anchor 默认保留 15 worker，深市现行默认配置和计算结果不变；本轮三日在途的顺序变化已由沪市完整阶段支持/计数/身份/科学审计逐位验证。

九组归约的真实三日对照逐位通过：串行 9.309134 秒 / 10.532881 CPU 秒，并行 3.270258 秒 / 11.918640 CPU 秒，测量含元数据准入、池启动、读支持与归约，签名 `332a8b7df59930f648ef62f90ea407213195d293f1182112240f733cc0c1990a`。只返回原量化结果和质量收据，未改各日期、各股票的权重或顺序；按全期墙钟选择并行配置。

### SH6 不变范围身份的重复校验

全日剖析列出了 JSON decode / encode 的明显 CPU；函数调用链中 `collect_structural` 每股都调用 `scope_manifest(method_version=3)`，读取并验证同一份 1,968,208 字节范围清单，仅取其中不可变的内容 SHA。复用完整验证函数，新加进程内缓存只返回 SHA 字符串，不缓存或向调用方共享可变清单。运行检出在 guard 期间不可更新，校验缓存生命周期与既有科学代码身份缓存相同。方法版本和历史版本拒绝门仍由原函数执行。

本机诊断的 100 次调用 CPU 从 2.031250 秒降为 0.015625 秒，SHA 均为正式范围 `4137a50d…6666`；这只用于定位重复工作，不据此外推服务器收益。相应检查证明每进程只完整验证一次、拒绝未授权历史版本。下一次正式三日入口同时评估完整墙钟和逐位结果，保留冷取数实测系列 `paging-v2`。

### 待引擎线修正的科学审计项

在 `codec-r02` 对 `sh6-batch-r01` 的完整比较中，剩余超限字段为 `positive_candidate_margin_by_side[].episode.gap.quantiles.0.0` 与 `replacement_order.gap.quantiles.0.0` 等 gap 统计，跨日最大相对误差 9.982926504945086e-11；分数自身与逐条选中边已通过。原生 F40 候选权重来自 `formal_f40_candidates.native_candidate_blocks` / C++ `pair_f40_candidates`，旧路径使用 Numba 特征和 NumPy log/exp；微小差异经 best − second 相消后触发审计门。按文件归属，本线没有改上述候选或流式配对实现。需要引擎线交付能保持这部分科学审计门的实现，不能只忽略派生 gap 或放宽容差。完整失败记录、选中边证明和三日签收事实均保留，供其在现有事实上诊断，无需重取 Doris。

### SH6 三日在途候选

两日在途的稳态有效核仍为 H2 14.309 / H3 14.132，完整墙钟与 CPU/16 的差距为 4.041 小时。调度继续复用 `DayPipeline`、日进程入口、`StockExecutor` 和同一个 16 CPU / 64 GiB 计算账本，只把可配置在途数扩至三日。原始内存总额仍为 16 GiB，每日准入由总额除以在途数，三日各 5,726,623,061 字节；每日退出仍释放原始帧，两遍之间仍先做全期归约冻结。账户 SQL 上限保持 3，不叠加各日配额。

日所有者在协调线程启动前统一 fork；D7 停止事件仍作用于同一日池和后续派发。配置与每日日槽预算写入运行身份及管线收据。先等待当前两日配置完整通过，再用相同三日比较是否值得开启三日在途；不以核数或理论重叠直接宣称收益。深市调度与共享模块未改。

引擎复现清单已导出为 [逐例差异](2026-10-27-sse-h2-h3-speed-evidence/sh6-engine-margin-defect.json)，仅包含审计派生量，不含原始行情。6 个字段共 2,059 例，每例有日期、股票、方向、原始十六进制浮点和相对误差；签名 `d92320aad7b1e97ea5312ce999016305907e6ec35bbcc638a7f55e3bae4406f4`，绑定完整比较签名 `6688e844…586f` 与已通过的选中边证明。典型起点为 2024-02-22 / 600028 / B 的 episode gap 最小分位，旧新相对误差 1.526303103066417e-11。此项仍按缺陷保留，不签 SH6 完成。

两日在途新轮 `sh6-cache-r01` 在 `7960e58d` 上完整运行 393.005 秒，外推 **16.033746 小时**，CPU/16 下限 **12.480907 小时**，差距 **3.552839 小时**。H2 / H3 墙钟为 17,312.047 / 25,874.390 秒，CPU 为 241,512.291 / 348,783.801 秒，稳态有效核 14.298 / 13.809；冷取数各 15,407.626 秒。串行残差为 6,971.710 / 9,447.836 秒（与取数、计算互有重叠）。后续六核归约 146.260 秒、各组归约 1,499.913 秒、F40 12,717.142 秒、运行包 66.383 秒，固定检查 105.351 秒。新页冷吞吐使用 472,075.280 行/秒。

与 `sh6-batch-r02` 的完整 18 项逐位门通过，含两遍逐股输入多重集、全部支持值和权重、支持身份、F40 事实及四阶段支持/计数/科学审计、日/全期归约、六核、各组参数和运行包；签名 `8dfc3dfe689c5ee5802a1e10e171ce849e19e4adc37b973739b6d1668918de36`。这是本线优化相对同一原生配置的逐位证明，不能替代前述 Python / 原生科学审计缺陷的修复。

三日入口需公共 `DayPipeline` 接受三日窗口；首次有界启动在该配置检查处退出，未查询 Doris。核对最近共享提交后，仅扩展窗口枚举，不改派发、尾部通知、规范交付、停止或资源账本算法。新增检查证明首日长尾时三日窗口能填满、结果仍按日期交付，以及出错后不派发第四、第五日；包含既有单双日和 SharedCompute 的 12 项检查全部通过。深市默认仍为双日，其原路径和数值不变。

### SH6 已认证源帧的规范化复用

从已归档的同一份剖析重新汇总调用者，未再跑全日剖析。H2 的 `canonicalize_event_block` 累计 78.774 个剖析 CPU 秒，其中适配器 43.611、共享引擎 35.163；H3 对应 77.798、42.660、35.138。原范围校验累计为 H3 32.854 秒，与缓存路径的定位相符。调用者签名 `206e26d49d6908a589ef83f70c126fe36a855e7c9cffaab8f21c2b771b8bf0e9`；这些是带剖析器的 CPU 排名，未用于直接外推。

本线只处理沪市适配器一处：`reconstruct_sse_orders` 已认证整数列、时间、单频道、股票及单调原始序号。检查这些类型和值域后，复用既有 `CanonicalEventBlock`、`_window_position_arrays`、`classify_phase`、供应商方向规范函数与 `attach_numeric_events`，省去相同字符串和整数的再次转换。非对象字符串、长订单类型或其他未满足快路径合同的输入继续调用原完整规范化入口。源帧保持只读，缺失类别、phase、vendor 字段、事件位置及窗口掩码仍按原函数生成。

52 项适配器检查全部通过；新增对照覆盖完整输入、H2 投影、H3 投影、前后态、源帧不变，以及回退分支，均逐位含 dtype/索引/列序。此改动的服务器收益仍由正式三日入口实测决定。共享引擎的另一处规范化暂未修改，其文件归深市线；若需接入规范事件块，应由其扩展现有 FactorInput 接口。
