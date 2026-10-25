# 沪市独立第六核与 f26/f27 观察资格研究

本阶段只用于工程和方法研究。正式 601 日定参、正式因子生产、收益/IC 读取及新增 Doris 查询均不在范围内。

## 实施合同与函数级复用

第六核使用 `sse-public-entry-marketability-v1`：对公开挂出且初始主动成交量为零的订单，在首个公开动作前采一次对手盘口距离。买卖合池；零距离计数但不进入正支持；合法单侧盘口缺失与质量错误分别处理。采用股票日、日期、全期三级精确中位数，尺度为正中位数除以 ln(2)。旧 BBO 绑定通过显式参考方法读取。

| 入口 | 已核对的合同、证据及成本 | 实施决定 |
| --- | --- | --- |
| `sse_public_adapter.build_public_input`、`sse_visible_input.substitute_public_input` | 完整、kernel 和 structural 投影均已有 `visible_has_add`、`visible_initial_quantity`、公开价及首动作前态。`test_sse_public_adapter.py` 覆盖公开字段及宽整数 ID；r14 通过 2,296 股整日验收 | 直接复用，不重做取数或回放；采样读取订单前态，不读取逐笔子事件 |
| `formal_sse_calibration.collect_kernels`、`_StreamingCalibrationSummarySink` | 五核按候选边采集，summary 含精确正中位数、正/零/缺失计数；现接口不能表达每订单一次的总体 | 保留候选 sink；独立订单 collector 输出同型标量 summary，按有类型的来源合同合并 |
| `formal_calibration_quantiles.reduce_stock_day`、`calibrate_hierarchical_kernel_scales` | 前者保存精确支持频数；后者对各级可定义正中位数作 `np.median`，合法空股日/日期不造值，全空失败 | 直接复用支持和三级估计，新增订单来源类型，不伪造 special 候选列 |
| `formal_sse_calibration.bind_marketability`、`collect_structural` | 原实现由第五核赋值并强制相等；`test_formal_sse_calibration.py` 保留历史合同参考 | 新入口要求六个显式正尺度及独立来源，旧五核绑定必须显式选择参考方法；结构 consumer 接受不同 θ |
| `verify_sse_calibration_pilot.collect_stock`、驻留调度、`publish_bundle`、`verify_closeout` | 两遍复用同次输入和 32 GiB 候选预算，双 λ42 独立归约、F40 四阶段、完整持久回读；r14 完整命令 82.434587 秒 | 扩展现有入口和支持库存；新订单采样为 O(订单数)，不新增候选枚举 |

## 接手证据

本地 `main` 和 GitHub `main` 起始版本均为 `b23e48984e3cc752759142a10e5d715ff135996c`。相对已整日验收的 `785c5f94bc7598b5e9ea1692ebbc7de3d3370ea9`，业务改动仅为 `formal_pairing._candidate_record_batch` 在全通过时复用数组切片；科学门控与采样合同未变。该改动仍需本任务 Linux 验收。

r14 `summary.json` 已通过 wenjie 既有对象接口完整读取，SHA-256 为 `1a512eae586a478714a445591b39381a22ef0a4cc3b914f5beb9c8a898894269`，与计划一致。S3FS 父目录显示 root:root、0750，不能据此宣称挂载可读；对象接口读取成功不涉及权限变更。

wenjie 常规检出为 `main / 7e75cd6dc38e59723f095b11928228751f7adec1`，工作区无未提交内容；独立旧检出仍为 `785c5f94…`，本任务不更新或清理它。首次进程检查未见业务计算；`systemd --user` 和 `sd-pam` 的 `/proc` 读取受限，仍需在同步前完成引用核查。现存 ignored 运行记录保留。

2026-10-25 用户明确允许本任务继续，不以系统盘约 2.73 GiB 配额余量阻断；本任务不改变配额、权限或清理其他任务。结果增量仍受计划的 1 GiB 上限约束，正式全期新增为 0。

## 验收状态

独立采样、互斥分解、宽整数身份、买卖镜像、三种报价单位、截止边界、候选度数不变性、完整/快投影一致、六字段来源及三级精确归约的 Windows 定向测试为 30 项通过、4 项跳过。跳过项需要 Numba/Linux 验收，不计为通过。原始日志在 `.artifacts/sse-marketability-f26-20261025/task1-r01.log`。

目前尚未产生本任务工程尺度、P75 签收或 f26/f27 研究结论。

Linux 在提交 `1917c20e` 上的定向回归为 34 项全部通过，包含 Windows 跳过的候选交接和双变体路径。guard 为 `sse-method-kernels-r01_20261025T073448Z_dbdfb23ec876494780bea7190da95e8e.json`。消费者与 BBO 边界的 Windows 回归为 279 项通过、4 项跳过；报价单位、运行 θ、px/act、编码/参考和缓存切换均有既有用例。

P75 入口显式选择 `public-entry-v1` 或 `bbo-reference-v1`；默认使用独立方法。独立支持加入原 NPZ 库存及逐股 SHA 回读。旧 r14 仅用于同源调度 CPU 权重和兼容对照，不要求新配置 hash 与旧配置相同。原始认证热页可通过独立 `source-hot` 只读复用，新增事实及恢复暂存位于本任务自己的 hot 目录。

## 有界研究的公共能力

样本编排复用 `read_sse_tables / stage_day / read_projection`、`load_raw` 和完整频道构造；固定每板块十个事件量分层位置及最重两股，先按认证阶段排除，再补同层股票。深市每日期最多八股，覆盖两板块、重股和 300187。冻结 manifest 后才能采样或评分；不调用带 R19 初始化及完整因子评分的旧 `prepare_cached_day / diagnose_sse_clock_tail` 主程序。

f26/f27 复用 `build_aggressive_clusters` 的正式节点与统计、两个正式 scorer、`factor_observability` 及 `AggregationContext.reduce_aligned`。完整输入一次构造后在内存复用；定参投影缺少的子事件不能当作空主动簇。新版研究证书独立于默认 mask，证明失败保持 unknown。对应实现和原语测试分别位于 `test_formal_chains.py / test_formal_chain_scorers.py / test_formal_aggregation.py`。

两个市场的核来源及全部被 f26/f27 消费的定义常数在 `sse_marketability_f26_research_v1.json` 中显式列出；每次运行同时签源码与配置 SHA。深市最新运行包通过 wangly 对象接口完整读取，文件 SHA 与计划的 `7e086abb…` 一致；没有沿用旧 R19 数值。
