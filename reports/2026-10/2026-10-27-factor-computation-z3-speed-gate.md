# 深市 Z3 与 Z4 全期速度门

本线已完成 SZ1–SZ8 接入，原生默认关闭、边界未签收。最新完成回读的上下文与缓存统计联合候选按 R4 完整日周期外推为 **50.986 小时**，含样本 QA 的保守上界 **78.670 小时**，CPU/16 为 **35.690 小时**；当前较好点为同股计划复用轮的 **50.642 小时**，仍超过 32 小时；同口径 r09 为 58.328 / 70.404 / 37.402 小时。候选优化、最终 SHA 的 Z3 B/C/D 重签和最终速度门继续执行。本任务没有启动 Z4 全期或 Z5，没有同步或运行 wenjie。

## R4 完整周期复算

归档 `speed-sz1-sz7-r09` 未重跑。以同一采样定义的“来源日首次准入到下一日首次准入”为完整周期：2026-03-19 的 8908965.306204 至 2026-06-15 的 8909311.306453，346.000249 秒内 scope CPU 增加 4063.833977 秒，**11.745176 核**。首日作为填充排除；末日没有下一日准入标记，连同末尾排空排除。周期保留交接期的取数、资源等待、上一日签收与 QA。这里是一个完整中间周期，不把 30 秒分段估算的约 12.4/13.1 核当作同一测量边界；也不只选 CPU 高的区段。

旧“满在途”394.426 秒/9.634 核只作历史诊断。使用相同权重、来源 CPU、冷取数、历史尾部和库存证据重算：点估计 68.482→**58.328 小时**，普通日流水线 50.544、极端历史日 3.748、普通历史尾部 3.664、首次库存 0.282、周期核对 0.0824、全局库存 0.0043 小时，启动收尾 12.624 秒；冷 SQL 双槽下限 4.923、串行回调及释放 4.622 小时均为嵌套项。CPU/16 37.402 小时不变，点估计距它 20.926 小时。上界 70.404 小时仍受含 QA 的规范签收间隔上界 62.620 小时支配，不能称作纯生产串行开销。旧 JSON 保留，修订另存 [R4 证据](2026-10-27-szse-speed-gate-evidence/speed-sz1-sz7-r09-r4-projection.json)，复算入口 [project_day_cycles.py](2026-10-27-szse-speed-gate-evidence/project_day_cycles.py)。

## P75 高调用次数函数的调用链

从原 31 份 pstats 读取并逐份核对原摘要登记的字节数与 SHA；11.1 指定的 11 个函数均唯一定位，完整直接调用者、调用次数及 self/cumulative CPU 见 [调用边证据](2026-10-27-szse-speed-gate-evidence/p75-hot-callers-r4-r03.json)。此次仅分析归档，没有重新执行全日剖析。

| 函数 | 总调用次数 | 累计剖析 CPU 秒 | 主要直接调用者 |
|---|---:|---:|---|
| isinstance | 1,943,869,600 | 895.025 | pandas sanitize_array；_frontloaded_vectors；_event_dicts |
| len | 1,253,641,858 | 319.649 | YAML emitter；namedtuple _make；_hashable_numeric_sequences |
| dict.get | 606,989,318 | 159.728 | formal_scorers.py:3635 生成器；_build_event_axis；评分入口 |
| str.upper | 472,776,680 | 98.008 | object_array.py:439 字符串 lambda 421,391,200 次 |
| math.isfinite | 468,525,110 | 90.916 | formal_primitives._finite；_build_event_axis；评分生成器 |
| object_array.py:439 lambda | 421,391,200 | 246.525 | pandas _str_map_str_or_object / _str_map |
| formal_exactness.py:273 生成器 | 905,910,180 | 207.762 | _hashable_series |
| datetimes.py:647 迭代器 | 255,406,181 | 194.729 | ReplayPlan.from_tables；Index.tolist；pandas should_cache |
| deepcopy | 214,667,410 | 223.422 | 递归字典复制；pandas __finalize__ 9,004,653 次 |
| namedtuple _make | 139,131,227 | 190.242 | ReplayPlan.from_tables 85,348,716 次；build_aggressive_clusters；build_cancel_primitives |
| Series.__init__ | 8,797,534 | 732.143 | pandas _isna、_construct_result、to_numeric、to_datetime |

累计 CPU 包含插桩开销且彼此嵌套，不能相加，也不能按 12,003/4,150 直接等比还原。库包装函数汇总了不同上层操作，pstats 不能把共享 wrapper 的整段累计时间精确分回每个字符串操作；证据中的有限间接项目入口只用于定位候选。当前代码已保留 SZ7 的 _frontloaded_vectors 快路和已解析日期的禁缓存入口，旧剖析的这两项不再按原成本领取收益。

先对剩余逐元素字符串和身份归一开销做有界组件对照。`formal_sse_inputs.normalized_native_codes` 已使用 factorize，但其规则只覆盖代码解码与去后缀，不能直接用于大小写、空白和缺失语义；`dictionary_string_column_hashes` 只输出身份哈希，不能代替值转换。拟增加通用 `formal_text.normalized_text`，只对调用方已完成 astype 的字符串列做唯一值 strip/upper，再恢复原行轴和 dtype。对象空值保留原 pandas 路径，避免混淆 None、NaN、pd.NA；Unicode 仍由原 pandas/Python 规则转换，不改科学规则。先以现有表达式做差分及 CPU 对照，有收益后才进入三日实测。身份归一复用原 _hashable_series/_canonical_cell 合同，候选仅将类型判别从逐元素生成器改为 C 层 map/set，混合类型与非标准字符串继续原分支。

## 修订后的候选实测

`speed-text-r01` 在 `a2b460bb9672530ceefd049ffea8d229dc208882`、原 v5、两日在途、Python 配对路径运行测速三日，全部 344 列、dtype、缺失、浮点位、四类订单审计、计数与科学收据均逐位通过。完整活动墙钟 1197.654 秒、scope CPU 12293.274 秒、完整日周期 11.124630 核、峰值 61,140,103,168 字节。来源 CPU 依次为 2538.742 / 3828.290 / 4740.495 秒，相对 r09 增加 4.17% / 2.94% / 2.79%。完整周期外推 **62.795 小时**，上界 78.068，CPU/16 **38.579 小时**；点估计距 CPU/16 为 24.216 小时。相比同口径 r09 的 58.328 小时没有收益，**不采用这份执行代码作为最终配置**。对象存储等待也有变化，外推差额不能全部归因于字符串处理。[完整回读](2026-10-27-szse-speed-gate-evidence/speed-text-r01-readback.json)、[完整周期外推](2026-10-27-szse-speed-gate-evidence/speed-text-r01-r4-projection.json)。

组件对照说明适用范围不能只按百万行选：百万行 object / Python string 的 strip+upper CPU 约 0.178 / 0.184→0.0625 / 0.0531 秒；Arrow string 已有编译快路，为 0.0188→0.0219 秒。256 行字典化约慢 1.4–3.1 倍，1000 行 object 仍约慢 10%。因此下一份候选只对至少 4096 行的 object/Python string 使用字典化，Arrow 和小列继续复用原 pandas 路径。类型判别的百万元素独立对照为 0.0781→0.0156 CPU 秒；它与字符串改动联合测速，不分摊全期收益。

元数据复制候选直接复用 `pd.DataFrame(frame, copy=False)` 的原列视图，只在身份函数收到非空 attrs 时使用。v1 身份本来只读取列、dtype、缺失和行序，不读取 attrs；源表的属性及列数据不变。300 个新帧、每帧 2000 行的身份组件对照为 0.6094→0.2031 CPU 秒，哈希相同；反复读取同一已缓存帧不作为这个候选的测量。相关本机回归 148 项通过。共享身份函数也供沪市使用，值协议保持 v1，并在服务器补沪市最小回归。

`speed-text-r02` 在 `35a8d8ad367aa53ba5699a6be0deba1b2acc2edb` 联合测试小列/Arrow 回退和身份视图，资源仍为 v5、两日在途、Python 配对。三日完整逐位比较及 E1 面板比较通过，边界翻转为零。活动墙钟 1219.717 秒、scope CPU 12771.478 秒、峰值 61,066,272,768 字节；中间完整周期 376.159 秒、4452.905 CPU 秒，**11.837824 核**。来源 CPU 为 2545.263 / 4097.674 / 4931.408 秒。外推 **61.885 小时**，上界 77.293，CPU/16 **40.001 小时**，与 r09 相比仍没有整轮收益，不能作为最终配置签收，也不能给联合候选分摊单项全期收益。[完整回读](2026-10-27-szse-speed-gate-evidence/speed-text-r02-readback.json)、[外推](2026-10-27-szse-speed-gate-evidence/speed-text-r02-r4-projection.json)。分解为普通日流水线 53.663、极端历史日 3.748、普通尾部 3.706、首次库存 0.326、周期核对 0.348、全局库存上界 0.090 小时，启动收尾 14.556 秒；SQL 双槽 4.864、串行回调及释放 4.924 小时是嵌套项。未改动的预状态、评分和聚合阶段也普遍增加 CPU，尚无现场证据把差额全部归因于本候选。

列式回放候选为 `02367bd8cd7f901f258dfbd2d6fe2b154d92202c`，复用原分类、诊断、价格证明和行记录语义，减少未被消费的 namedtuple/Timestamp 物化；原映射读取与修改仍可用。20,000 个合成限价订单的建计划、校验及片段准备从约 0.425–0.441 秒降到 0.283–0.316 秒，结果相同；本机 21 项契约测试通过。wangly 已在无运行引用、干净 main 上同步该提交，Linux 207 项回归通过。`speed-columnar-r01` 的相同三日均逐位通过，E1 面板比较通过且边界翻转为零。活动墙钟 1087.568 秒、scope CPU 11750.409 秒；相对 r09 分别减少约 1.16% / 1.64%。中间完整周期为 340.512 秒、3996.103 CPU 秒，**11.735589 核**，交接利用率没有改善。来源 CPU 为 2424.614 / 3651.666 / 4505.762 秒。R4 外推 **57.925 小时**、上界 **69.902 小时**，CPU/16 **36.928 小时**，差距 20.997 小时；普通日流水线 49.940、极端历史日 3.748、普通尾部 3.660、首次库存 0.277、周期核对 0.189、全局库存上界 0.107 小时，启动收尾 12.841 秒；SQL 双槽 4.701、串行回调及释放 4.608 小时是嵌套项。guard 峰值 62,901,432,320 字节，swap 0，OOM/配额事件为零。此轮保留列式实现继续评估，未达到最终速度门。[完整回读](2026-10-27-szse-speed-gate-evidence/speed-columnar-r01-readback.json)、[R4 外推](2026-10-27-szse-speed-gate-evidence/speed-columnar-r01-r4-projection.json)、[提交、同步、入口 SHA、guard 及 Linux 回归证据](2026-10-27-szse-speed-gate-evidence/speed-columnar-r01-provenance.json)。

提前准入候选为 `81bb89ea2b0a30a9fb8b14d1912cbdea87368e9e`、资源 v6。它只把下一日取数的通知移到本日取数结束、首批股票已提交之后，仍走 SharedCompute、原账户 SQL 网关、两日在途和原规范签收。原配置默认关闭。本机 32 项调度与路由检查通过，wangly 已同步干净 main，Linux 66 项通过。三日全部逐位通过，E1 面板比较通过且边界翻转为零。活动墙钟 1136.399 秒、scope CPU 11897.708 秒、峰值 63,278,645,248 字节；来源 CPU 为 2464.484 / 3698.374 / 4547.919 秒。中间完整日周期 502.812 秒、6497.928 CPU 秒，**12.923177 核**，相对列式回放轮增加约 10.1%；该周期保留全部交接等待。第三日在前两日签收前已开始计算。R4 外推 **54.787 小时**、上界 **79.672 小时**，CPU/16 **37.412 小时**，差距 17.375 小时。分解为普通日流水线 45.950、极端历史日 3.748、普通尾部 4.176、首次库存 0.355、周期核对 0.323、全局库存上界 0.231 小时，启动收尾 14.087 秒；SQL 双槽 4.808、串行回调及释放 5.659 小时是嵌套项。两轮均读取 67,952,062 行；包含比较、签收与释放的三日吞吐为 59,795.98 行/秒，列式回放轮为 62,480.74 行/秒。R4 点估计的改善来自完整周期利用率，CPU 没有下降，含 QA 的签收间隔上界增加；暂沿用 v6 继续后续候选验证，尚未达到最终速度门。[完整回读](2026-10-27-szse-speed-gate-evidence/speed-early-extract-r01-readback.json)、[R4 外推](2026-10-27-szse-speed-gate-evidence/speed-early-extract-r01-r4-projection.json)、[同步、入口 SHA、guard 与 Linux 回归证据](2026-10-27-szse-speed-gate-evidence/speed-early-extract-r01-provenance.json)。

同股队列计划复用为 `ec3d321e` 加 `7669de179c62c36e2ffd23693c9ac55026605c20`，仅用本次 artifact builder 的回调传递已验证计划，减少市场冲击消费者的重复构造。末尾缺少保留后继序号、截止或投影来源绑定不符时，仍走原分类入口，保持队列标记。51 项本机计划与完整市场冲击契约测试通过；wangly 已同步该 SHA，Linux 89 项通过。v6 三日完整逐位比较及 E1 面板比较通过，边界翻转为零。活动墙钟 **1128.201 秒**、scope CPU **11637.247 秒**、峰值 **64,507,293,696 字节**；来源 CPU 为 2391.973 / 3639.732 / 4430.775 秒。中间完整日周期 450.273 秒、6258.647 CPU 秒，**13.899662 核**。R4 外推 **50.642 小时**、上界 **81.116 小时**，CPU/16 **36.618 小时**，差距 14.023 小时。分解为普通日流水线 41.808、极端历史日 3.748、普通尾部 4.588、首次库存 0.311、周期核对 0.082、全局库存上界 0.100 小时，启动收尾 17.569 秒；SQL 双槽 4.395、串行回调及释放 3.916 小时是嵌套项。相对提前准入轮，scope CPU 减少约 2.19%，活动墙钟减少约 0.72%；保留这份代码继续后续候选验证，尚未达到最终速度门。[完整回读](2026-10-27-szse-speed-gate-evidence/speed-queue-reuse-r01-readback.json)、[R4 外推](2026-10-27-szse-speed-gate-evidence/speed-queue-reuse-r01-r4-projection.json)、[执行 SHA、历史提交树文件 SHA、guard 与 Linux 回归证据](2026-10-27-szse-speed-gate-evidence/speed-queue-reuse-r01-provenance.json)。

短数值序列身份候选为 `02feea21c6c67308e1de623ed5fea5ab34ee7301`，复用既有 v1 数值序列编码，仅接入普通 list/tuple、整列同为 Python int 或 float、宽度不超过 20 的有界块；其余类型仍走原规范化。114 项本机身份测试通过。本机 32,768 行、两列、每种模式 16 次的完整身份组件对照，原路径 CPU 每次 0.1504 / 0.1602 秒，候选 0.1387 / 0.1406 秒，值和缺失哈希相同。wangly 已同步该 SHA，Linux 135 项通过；Numba 与已安装 pandas 的 v1 哈希合同已核对，服务器同一组件为 **0.10057 / 0.10033→0.02085 / 0.02055 CPU 秒**，哈希相同。v6 三日均逐位通过，E1 面板比较通过且边界翻转为零。活动墙钟 1177.756 秒、scope CPU 11612.255 秒、峰值 60,825,468,928 字节，swap 0。来源 CPU 为 2416.218 / 3613.260 / 4399.074 秒；中间完整周期 383.827 秒、5298.495 CPU 秒，**13.804390 核**。R4 外推 **50.880 小时**、上界 **101.303 小时**，CPU/16 **36.660 小时**，差距 14.220 小时。分解为普通日流水线 42.145、极端历史日 3.748、普通尾部 4.547、首次库存 0.243、周期核对 0.095、全局库存上界 0.097 小时，启动收尾 13.556 秒；SQL 双槽 4.211、串行回调及释放 3.593 小时为嵌套项。与同股计划复用轮相比，整轮 CPU 减少约 0.21%，完整周期利用率略降；组件收益明确，整段外推未改善，不能据此计为全期提速。此 SHA 同时包含共享 SQL 预取改动，不把联合变化全部归因于身份函数。[完整回读](2026-10-27-szse-speed-gate-evidence/speed-sequence-r01-readback.json)、[R4 外推](2026-10-27-szse-speed-gate-evidence/speed-sequence-r01-r4-projection.json)、[运行 SHA、入口文件、guard 与 Linux 回归](2026-10-27-szse-speed-gate-evidence/speed-sequence-r01-provenance.json)。[本机组件](2026-10-27-szse-speed-gate-evidence/plain-sequence-component-r01.json)、[Linux 组件](2026-10-27-szse-speed-gate-evidence/plain-sequence-component-linux-r01.json)。

上下文冲击归并为 `6ed3e9ae9a12fc751cbea9ec8cd98ce906be8563`。当前单股剖析的 `build_order_context_matrix` 为 0.05985 插桩墙钟秒，其中事件轴 0.02919 秒。用相同有序轴上的 searchsorted / maximum.at 归并有限正冲击，保留分数位置截断、重复最大值及缺失合同；16 组组件逐位相同，正式边界测试包含空轴、大于 2**53 的精确位置及 int64 两端。32,768 个轴位置、65,536 条冲击、每组 16 次，原路径每次 0.03027 / 0.02930 CPU 秒，候选 0.004883 / 0.004883 秒。本机上下文、v2、窗口、事件轴、版本对照与 proxy bank 共 37 项通过；已提交、推送，并在 `0cecae20` 与缓存统计联合验收，整轮结果见下文。[组件证据](2026-10-27-szse-speed-gate-evidence/context-jump-component-r01.json)。

缓存内存统计为 `0cecae2054f6693f7d20942c9f2eca6d6cf900d8`，只对带 attrs 的 DataFrame 使用不传播属性的原列视图，再执行原 deep memory_usage；统计值仍包括同一索引与列，不计 attrs。当前单股该统计占 0.04601 插桩墙钟秒。300 个帧、每帧 2000 行与 3000 个元数据元素的组件中，原路径 0.5469 / 0.5625 CPU 秒，候选 0.1250 / 0.1406 秒，统计同为 34,839,600 字节。8 组组件和本机 6 项缓存回归通过，正式测试另覆盖三种索引与三种列类型，并确认不复制源属性。已提交、推送，并在同一 SHA 与上下文归并联合测速，不分摊单项全期收益。[组件证据](2026-10-27-szse-speed-gate-evidence/retained-metadata-component-r01.json)。

上下文与缓存统计联合轮 `speed-context-r01` 在干净 main / `0cecae2054f6693f7d20942c9f2eca6d6cf900d8`、v6 执行，Linux 46 项通过；三日均逐位通过，E1 面板比较通过且边界翻转为零。活动墙钟 **1145.952 秒**、scope CPU **11365.637 秒**、峰值 **64,343,105,536 字节**、swap 0；较序列身份轮分别减少约 2.70% / 2.12%。来源 CPU 为 2343.072 / 3511.344 / 4333.947 秒；中间完整周期 451.422 秒、6050.064 CPU 秒，**13.402229 核**。R4 外推 **50.986 小时**、上界 **78.670 小时**，CPU/16 **35.690 小时**，差距 15.296 小时。分解为普通日流水线 42.252、极端历史日 3.748、普通尾部 4.374、首次库存 0.507、周期核对 0.096、全局库存上界 0.0046 小时，启动收尾 13.138 秒；SQL 双槽 5.093、串行回调及释放 4.909 小时是嵌套项。计算和端到端墙钟有所减少，完整日周期利用率下降，点估计未改善；保留计算候选继续后续评估，尚不作最终配置签收。[完整回读](2026-10-27-szse-speed-gate-evidence/speed-context-r01-readback.json)、[R4 外推](2026-10-27-szse-speed-gate-evidence/speed-context-r01-r4-projection.json)、[执行 SHA、入口 SHA、guard 与 Linux 回归](2026-10-27-szse-speed-gate-evidence/speed-context-r01-provenance.json)。

F51 时间核为 `29c5cc89bf659256c5d10602ae9ba9cc2486d5e5`。至少 128 条边、绑定本股本日的原生整数与时间列，复用既有精确批量时间核；其他类型、日期、少量边及原生配对执行继续标量入口。保留标量默认时间边界、NaT 缺失和整数序号精度。包含列定位的 512 边组件、每种模式 64 次，原路径每次 0.010254 CPU 秒，候选 0.001465 秒，位型相同；本机没有 numba。12 项批量与完整 F51 对照通过，相关响应回归 17 项通过。响应缓存签名同时按既有可选字段合同保留 None，单独提交为 `9764afd8b610af309fe956f7e4d24afdff216ca9`。两项均已推送，尚未同步或进行三日验收，不计全期收益。[组件证据](2026-10-27-szse-speed-gate-evidence/f51-urgency-adapter-component-r02.json)。

响应获胜摘要列数组候选为 `a1ab3b2af86c01ffad20ef0b4f26508b2b5d106a`，只减少按组逐列的 pandas 包装，十二列统计继续调用原 `value_summary`，独立核对和评分公式保持完整。原生数值列复用组内位置与 groupby 索引顺序，扩展及其他类型保留列入口；分组包括类别、缺失键、空表和重复行索引。新旧组件摘要序列化相同，一万行十二列的 CPU 每次 **0.037109→0.021484 秒**，两遍相同。本机摘要、原响应审计和沪市最小回归共 **91 项通过**。已提交、推送，尚未同步或做三日验收，不计全期收益。[正式适配器组件](2026-10-27-szse-speed-gate-evidence/response-summary-arrays-component-r01.json)。

稀疏事件行候选分别为主动簇 `c375e52eba807b4ed94baa753f7f7269e9602262` 和撤单原语 `d7c06a939825b0f8e401c2be47f9f65e522fd03b`。它们先排除不贡献本类子事件的订单，再复用原排序、分组、时间和数量计算；异常输入、缺失计数和四类撤单评分合同保留。两万订单、2858 个非空订单的正式函数对照中，主动簇 CPU **0.08333 / 0.08854→0.06250 / 0.05729 秒**，完整节点及簇身份相同；撤单原语 **0.03125→0.01563 / 0.01172 秒**，全部字段相同。本机主动簇及沪市最小检查 67 项通过，撤单及沪市最小检查 55 项通过。已分别提交、推送，尚未同步或三日验收；联合测速不分摊单项全期收益。[主动簇组件](2026-10-27-szse-speed-gate-evidence/sparse-aggressive-component-r02.json)、[撤单组件](2026-10-27-szse-speed-gate-evidence/sparse-cancel-component-r02.json)。

数值标量入口只做组件评核，未改生产代码：复用 `_optional_signed`、`_optional_non_negative` 的转换与回退合同，106 个原生/缺失/混合类型及异常结果对照通过。各 1,048,576 次调用的 CPU 秒，Python float 为 0.265625→0.203125、NumPy float64 为 0.250000→0.171875、NumPy int64 为 0.281250→0.171875。单次差额约 0.06–0.11 微秒，当前优先处理交接与重复计划；这项组件收益不外推成已获得的全期收益，也不为它另开整轮测速。

额外诊断复用现有单股正式消费者和 cProfile，`000001 / 2026-03-19` 使用当前 matrix 模式，未新增全日剖析。2.023 秒插桩墙钟中，ReplayPlan.from_tables 两次合计 0.205、身份函数合计 0.219、配对流 0.204 秒；这些是嵌套诊断，不能加进速度门。已有 `project_source_tables=True` 的五千订单组件对照保持核心字段与计划身份相同，但三次计时接近 1/64 秒的 CPU 分辨率，暂不据此采用；优先处理当前更明确的身份与调度开销。

本轮空间检查：账户摘要 277,511,904,104 字节，准入仍使用有证据的保守量 438,388,839,695 字节，计划峰值 487,863,676,175<500,000,000,000；控制 42,649,175、热暂存 304,096,091 字节，系统盘余量 3,499,290,624 字节。候选明细已按原逐位比较与释放流程处理，面板、摘要、收据、计时保留。剖析中间的大型间接调用边导出为可重建材料：经原 pstats、现存完整直接边、文件 SHA 与无引用核对后，本机及 wangly 各移除一个 47,029,327 字节临时副本，缺失均已确认；保留的有界完整直接边及有限间接入口为 2,080,587 字节。

已完成三轮的六个标准输出日志按逐文件 SHA、inode、属主和终态核对后归档，原始日志合计 6,713,460 字节、分配 6,746,112 字节；归档包 716,748 字节，SHA `b9885caa9ef35e13f2572027c77b1364c93c4bf9bda5d86cc76f119ff1e4abb1`。S3 全字节回读、八个成员的内容与权限恢复均通过，独立删除后六个路径全部缺失；运行结果、CPU 采样、pstats、Linux 回归和恢复输入保留。控制区复查为 53,354,390 字节、热目录 335,978,425 字节，系统盘余量 3,461,419,008 字节，仍在原包络内。[归档和恢复清单](2026-10-27-szse-speed-gate-evidence/closed-round-log-archive-r01-manifest.json)、[释放与回读凭证](2026-10-27-szse-speed-gate-evidence/closed-round-log-archive-r01-release.json)。

## 版本、输入与执行边界

本轮 `speed-sz1-sz7-r09` 使用 wangly/main `d67d7fcb0b31f16102dd55d16299d5f35362185e`、资源 [v5](../../因子/algobench/configs/szse_model328_resources_speed_v5.json)，资源文件 SHA `3dba7fc3a43fc58d931a50a29d777e5249148a94c84d0cc9debb7e7b80316ff8`。固定 16 核、guard 100G、swap 0；16 个计算 worker、4 个解析线程、内部线程 1、80 GiB 共享流式预算、两日在途和最多四个未签收来源日；解析、发布、审计与签收共用 SharedCompute。发布 16、审计 12，流式目标 512 MiB、64 桶，热暂存上限 8 GiB。资源开关启用整股矩阵、内存审计摘要、主/深度共享回放和逐日来源 CPU；配对引擎、股内配对分片关闭。重股按 L1 工作量动态排序，覆盖历史日期优先项，不按日期固定执行规则。

T1 运行包为 `/home/wangly/hdd-store/outputs/sirui/szse-t1-structural-20261026/structural-601-v8/runtime_parameters.json`，SHA `5b608dd623287cce07666741b6d158230c8aa43b7323e48d77181dd6bc0c6aeb`。解释器 `/tmp/wangly-sirui-server-environment/ca84a8498b019bf0/venv/bin/python`，锁文件 SHA `ca84a8498b019bf0d0553f536c9e98cd8f40ad626b9f48f7d52014e5bc3c1a44`，没有修改运行锁文件。所有重任务使用 heavy_task、1600% CPU 和 08:50–09:35 交易冻结；活动墙钟扣除已确认冻结。

同步前检查 main、远端、工作区、ignored 材料和 worktree，并核对账户进程的命令、cwd、映射、fd 和导入环境。没有依赖被更新检出的在途任务；受保护的 PID 531847 / 531849 本轮仍核实为同一 wangly 的 systemd --user 及其 sd-pam 子进程；没有把任意不可读进程放行。引擎线 `/tmp/wangly-pair-engine-20261027` 未改动。共享 main 其他任务的未提交文件未暂存。

## Z3 不变量与最终重签

`76216bb7` 的 B/C/D r03 三条不变量全部通过：A→B 在 2,290 个零正 gap 股票日比较 344 列；B→C 在 2,884 股票日比较 198 个门控列；C→D 在 2,884 股票日比较 188 个门控列，违规数均为 0。A 是原 r08 已签收结果，只读使用。594 只正 gap 股票、9,382 条边的计数证据保留。[完整比较](2026-10-27-szse-speed-gate-evidence/z3-r03-comparison.json)。

已签收的 D r04 样本为 `/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/szse-z3-speed-20261027/z3-d-r04/complete_process_sample.json`，SHA `b95589a192e28eaec18331c1669e8ca82d50378c7f8e4b9fdfdfd9c6eef62982`，对应 `f4137cb1` 和默认 v1（16 核、100G，12→16 worker、4 解析、8 桶、16 发布、12 审计、8 GiB 热暂存）。它用于本轮参照，**不是优化后最终 Z3-D**。本轮 P75 与原基线逐位相同，原基线已与 D r04 逐位比较；最终 B/C/D 必须在最终 SHA 和资源配置上重跑，不再等待 E5；Z4 启动器须绑定那份新 D 及其资源，不能沿用旧样本放行。

## 选日、代理与外推方法

使用 r05 的 307 个签收记录、冻结 601 日日包清单和 Z2 同日输入记录。2024-12-30 从普通日模型排除，单独计历史长尾，不重跑整日。其余 306 日的包体积/CPU Pearson 为 0.945399，输入行数/CPU 为 0.950070，包体积/行数为 0.991658。

按 18、24 MiB 分三层，占全期 301 / 241 / 59 日，选择 2024-03-20、2026-03-19、2026-06-15，代理字节为 14,342,754 / 21,216,946 / 26,828,586，原始行数为 13,498,640 / 24,219,485 / 30,233,937。队列覆盖高层且含 Z3-D 日期。历史每层一日、种子 17 重采样 5,000 次，总 CPU 绝对误差 P50/P90/P95 为 3.20% / 7.72% / 9.29%；五层 P95 约 6.06%，按总量复核采用最小三日。回测误差不是全期保证区间。[选择审计](2026-10-27-szse-speed-gate-evidence/workload-selection-audit.json)。

测速实际走 Doris，原始行只驻内存。各日期均取本轮与基线首次冷查询的较慢值；P75 再纳入最初 B 的查询记录。重测的暖态结果不会抹掉冷取数成本。重叠 CPU 不能按日期签收间隔归属：消费者以 process CPU 计量，scope 剩余项保守外推。仅扣除能明确归属的比较主线程 CPU 227.522 秒，其他 QA 残量保留；点估计按来源 CPU 比例分配残量，上界归给最大分层权重。签收间隔只用于包含源等待、合并、回读和比较的串行墙钟上界。

普通日流水线取 CPU/满在途有效核、SQL/2、串行服务项中的最大值；上界另纳入规范签收间隔上界。再加启动、极端日、普通长尾、首次库存、周期性完整复核和全局库存。极端项来自 r05 的 001391 / 2024-12-30：单股 13,358.197 秒、全日 13,494.078 秒，CPU 17,188.579 秒。其余长尾按历史 `max(最慢股票秒−日CPU/有效核,0)` 分层外推。没有把尚未测出的跨日或新引擎长尾收益写进模型。[复算程序](2026-10-27-szse-speed-gate-evidence/project_baseline_wall_clock.py)。

## 基线与本轮分解

| 指标 | 原基线 r02 | 干净提交点 cpu-r01 | 本轮 r09 |
|---|---:|---:|---:|
| 全期点估计（小时） | 64.909 | 72.965 | 68.482 |
| 本轮保守上界（小时） | — | — | 72.123 |
| CPU/16 模型值（小时） | 37.996 | 39.167 | 37.402 |
| 点估计离 CPU/16 差距（小时） | 26.913 | 33.798 | 31.081 |
| 三日活动墙钟（秒） | 980.652 | 1,261.482 | 1100.326 |
| 三日 scope CPU（秒） | 11,854.791 | 12,203.684 | 11946.373 |
| 全程有效核 | 12.089 | 9.674 | 10.857 |
| 满在途有效核 | 12.135 | 9.719 | 9.634 |

基线没有跨版本独立比较，后两轮包含；本轮又明确分离了部分 QA CPU，不能把外推差直接当成纯业务收益。本轮 CPU/16 值仍含样本专用完整明细和未归属 QA，作为保守样本策略的诊断值，不能称普通 598 个摘要日的实测物理下限。最终 SZ9 应继续使用明确的计时边界。

r08→r09 的来源 CPU 减少 1.824%，scope CPU 减少约 1.69%；活动墙钟增加 2.614 秒，满在途有效核由 10.129 降到 9.634，旧口径点估计由 66.975 升到 68.482 小时。此次不宣称整轮加速。该段为历史比较；当前有效核及外推采用上文 R4 完整周期，后续按第 11.3 条继续处理最大剩余项。

本轮分项（小时）：普通日流水线 61.623、上界 65.263；极端历史日 3.748；其余长尾空等 2.739；首次日库存 0.282；周期性全量复核 0.0824；全局库存上界 0.0043；启动收尾 12.624 秒。取数供给 9.847、双 SQL 下限 4.923、串行回调及释放 4.622、规范签收间隔上界 62.620 为嵌套服务项，不重复相加。完整复核仍按每 50 日和末日执行，共 4,501 个日期核对。

本轮 guard 完整活动墙钟 1104.546 秒、CPU 11949.946 秒、峰值 62,223,441,920 字节、swap 0，无 OOM/配额事件。满在途区间 394.426 秒；三日总输入 67,952,062 行，端到端 61,756 行/秒。10 秒 CPU 观测窗口最高 15.997 核，说明重计算区段实际使用了 16 核预算；全程有效核下降见上表。独立比较 260.224 秒已含在本轮活动墙钟内。[本轮回读](2026-10-27-szse-speed-gate-evidence/speed-sz1-sz7-r09-readback.json)、[外推与来源 SHA](2026-10-27-szse-speed-gate-evidence/speed-sz1-sz7-r09-projection.json)。r08 的完整结果为 66.975 / 上界 70.461 小时，其回放尚未实际复用，记录保留且不称 SZ3 完成。

## SZ1–SZ7 实施与复用

| 项目 | 实施与复用决定 | 本轮证据 |
|---|---|---|
| SZ1 | `CanonicalFactorPipeline` 复用 DayPipeline/DayResult，来源收集与规范签收分开；共用 SharedCompute，16 worker、两日在途、动态重股排序。后续日期越过阻塞长尾有确定性小测试，不复算极端整日。 | 三日连续队列、资源历史和输入/输出逐位比较。 |
| SZ2 | 文件 SHA 缓存复用原 manifest/registry/runtime 验证；命中仍检查全部实际依赖，worker 预载同一冻结窗口。`_cached_engine` 限四个实例，逐出后重建。 | 同大小/mtime 改写、依赖变化拒用；五键逐出完整科学等价；每日 worker 启动/回收统计。 |
| SZ3 | 复用唯一 `_compiled_replay`、ReplayPlan、原生前态和检查点，单股弱引用缓存、只读数组和事件轴/选项绑定；主来源后注册深度，失败仍独立回放。 | 下表实际复用及第二次回放为 0，344 列/深度逐位相同；沪市最小检查通过。 |
| SZ4 | 复用 `frame_exactness_identity` 和规范列身份，缓存可见投影的同一列，哈希协议和输出值保持。 | 三日输入按无行序多重集合核对；原始行序哈希只诊断，值/类型/缺失变化拒用。 |
| SZ5 | 复用四类 `prepare_raw_bank_audit` 与现行科学检查，在内存形成计数和摘要；普通日留 summary，三个样本留 both 并完整回读。 | 计数、摘要指纹和四表结论一致；签名摘要、库存与续跑检查通过。 |
| SZ6 | `ScorerMatrix.from_outputs` 在一股共用 69 个成员轴，一次部分索引对齐，整矩阵缺失/删失统计；机制分组归约、赢家计数和用途共用贡献矩阵，保留列求和顺序。f26/f27 簇和 f28 CSR 链评分进入 Numba 整股矩阵；沿用原公式、簇/链和投影，Python 补偿求和保持浮点位。响应族生产者留给引擎线。 | 每股对齐 69→1；完整 344 列和四审计逐位；E1 面板各列最大相对误差 0。 |
| SZ7 | 成员投影只读 id/order_ids，避免未使用的 datetime/表列转换；`_frontloaded_vectors` 复用原统计，常见容器快速判别且保留通用分支。 | 三日逐位，极端长链/并列/缺失的最小组件检查通过。 |

按总量复核，没有为七项分别重取三日或分摊联合收益。可归因的整轮结果为上表各次全期外推；单项已有组件计时仅作定位，不能换算成独立全期收益。SZ3 的装配修复前后另有同配置整轮 r08/r09，直接比较见本报告。共享 `artifact_io` 只加可选跨进程发布读锁/引用扫描写锁，所有原 no_references 的命令、fd、maps、cwd、exe 检查保留；沪市未设此环境项时保持原调用，并通过对象读写最小回归。

主要实现提交：SZ1 `4060a66a`；SZ2 `e9562fdd`、`cb04c200`、`d56b082a`；SZ3 `58fc7c0f`、`d67d7fcb`；SZ4 `b0c451af`；SZ5 `5251b95a`；SZ6 `a9110002`、`401873f0`、`5724cd22`、`83f3bf21`、`c5423970`；SZ7 `52582c83`。发布引用协调为 `9defac97`、`8b0bb129`。均已进入 main 并推送，末次三日使用 d67d7fcb，未启用后续 E3 原生引擎。

| 日期 | 面板行数 | 来源 CPU 秒 | 新建 worker | 深度复用股票 | 深度新增回放 |
|---|---:|---:|---:|---:|---:|
| 2024-03-20 | 2844 | 2,437.121 | 16 | 2841 | 0 |
| 2026-03-19 | 2884 | 3,719.027 | 0 | 2878 | 0 |
| 2026-06-15 | 2893 | 4,611.722 | 0 | 2882 | 0 |

共享数组仅绑定当前股票，消费即清空，实际最大留存字节分别为 27455116, 34020128, 54359440。原生第二次 ReplayPlan 构造也均为 0。每日回收尝试/实际回收为 2841/2, 2878/34, 2882/70。Linux 注册与沪市最小回归 104 项通过，缓存、资源、发布/清理和矩阵组件记录保留在本目录；扩大旧回归的 34 个失败在 `153f2d13` 原函数上复现为同一节点集合，未计作通过。[注册检查](2026-10-27-szse-speed-gate-evidence/shared-depth-registration-unit.json)、[已有失败审计](2026-10-27-szse-speed-gate-evidence/shared-depth-unit-r09.json)。

## 等价、审计与边界清单

三日均完整比较 344 列及日期/代码，覆盖 dtype、缺失、IEEE 浮点位、四类派生审计、计数和科学收据。调度、缓存、转换保持逐位；SZ6 虽允许第 2 节容差，本轮也逐位通过。另复用引擎线 E1 比较三日面板，各列最大相对误差为 0，超限、离散差异和边界翻转清单均为空。四类审计已由更严格的逐位比较验收，比较完成后释放载荷，不为 E1 重建明细。普通 summary 路径以最小等价检查覆盖，不额外取非样本日期。

四类顺序为 raw_consensus_orders / f63_scale_comparison / response_template_winners / f40_matching_edges：

| 日期 | 四类行数 | 内存/持久摘要绑定 SHA |
|---|---|---|
| 2024-03-20 | 32,200,145 / 6,440,029 / 14,730,076 / 1,800,359 | `04250c49571e43011fc07b3d171216e5d406a7635273d45d3b2f737aaf622908` |
| 2026-03-19 | 57,382,350 / 11,476,470 / 33,231,136 / 3,527,548 | `de5a509cc7c143b3b9725f40c3ff2daa3cafeebe29c21961563d02272a0f6c2a` |
| 2026-06-15 | 73,943,405 / 14,788,681 / 46,244,681 / 4,758,292 | `4bdccdfde5dbdefff5350f657036cf85916b5a21d8324f2ca295c3f0e45cd3fa` |

规范科学收据两侧 SHA 分别相同：

- 2024-03-20：`02f907d0419d0e742e37ccb5aa74b6c51604c88d1bd1fe1ffd90c3ebffb34166`。
- 2026-03-19：`1177b7c7512062197184ac7e66a6e543974416ff1c1441cf10380041fd83b623`。
- 2026-06-15：`8383f17462d640f58a40efc3f037e697ba170e2e7ce36950eb7952c503e34ce1`。

摘要只在自身完整回读和科学凭证一致时从跨版本新增组件中规范化，不忽略原四表差异。输入身份按无行序多重集合比较，Doris 原始表内行序不作为不变量。既有 nullable 大整数哈希的精度限制未改协议；E1 的整数 buffer 补充身份和逐值比较用于结构验收，实际本轮仍全部严格通过。

## 测速成本与留存

结果独立根 `/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/szse-z3-speed-20261027`，正式 Z4 仍重算全部日期。本轮签名日清单共 219 个对象、637,412,271 字节；四类可重建载荷在比较通过、移除保留标记及完整引用/身份核对后释放。参照面板、摘要、收据、计时和基线完整明细保留到 Z4 配置确定，2026-11-09 复查。

两个指定任务前缀完整原生盘点共 3272 个对象、17,523,472,873 字节，含基线、异常队列和旧 B 根。不能把旧账户摘要差额当成释放；本次以逐对象清单计量。持久包络 20 GiB、未签收峰值 8 GB、故障余量 20 GB，按 `max(账户摘要, Z2保守438,388,839,695)+20GiB+8GB+20GB=487,863,676,175<500GB` 准入。控制 36,076,183 字节、热目录 168,596,725 字节，上限分别 64 MiB、8 GiB；系统盘余量仍至少 3 GiB。没有删除未签收异常成果。[完整盘点汇总](2026-10-27-szse-speed-gate-evidence/task-storage-inventory-r04-summary.json)。

收尾已处理 r04/P75 当时因运行引用而保留的、比较通过的订单明细：现有释放入口核对原比较凭证、完整身份与当前引用后，删除 16 个对象、1,676,160,300 字节；S3 释放证书和完成证书均已回读。r04 仍不作完整速度门，未签收日期保留。[释放及 guard 证据](2026-10-27-szse-speed-gate-evidence/accepted-r04-p75-release-post-audit.json)。

本任务已记录 guard 活动墙钟累计 203.587 分钟，含失败计算；按类别如下。排队、编辑时间和未进入 guard 的启动错误不在加总内，不能把它写成完整自然时长。

| 类别 | 活动分钟 | guard 数 / 失败数 |
|---|---:|---:|
| 定向检查与回读 | 8.266 | 28 / 1 |
| 剖析与工具 | 18.942 | 11 / 2 |
| 测速准备 | 1.068 | 12 / 1 |
| 测速计算（含失败） | 112.330 | 14 / 8 |
| Z3 | 62.982 | 34 / 4 |

失败队列只留现场、不作已完成速度门：r01 窗口身份、r02 流式桶容量、r03 浮点求和合同、r04 发布引用、r05/r06/r07 的单元/准入/样本路径准备错误；r08 完整签收但真实共享为 0，促成生产注册修复。已通过的输入和结果用于最小验证，没有为排障增加新冷日期、四组合矩阵或 2024-12-30 整日。全日剖析的从工具启动到分析完成 45.97 分钟独立列账，不能与 guard 加总重复相加。[累计记录](2026-10-27-szse-speed-gate-evidence/own-progress-costs-final.json)。

## 全日函数剖析（PLAN 4.2）

2026-03-19 正式默认配置、`a04c1a264fc0f67befbcdccc821773cab394c1e9` 的完整剖析已签收：16 个 worker、2,878 次 run_stock_day、6 只无证据股票、31 份 profile 共 28,933,934 字节。业务墙钟 958.896 秒，guard 973.725 秒/CPU 12,002.684 秒/12.327 核，峰值 41,028,718,592 字节、swap 0。归属 CPU 11,952.021 秒，和 guard 差 0.42%；Python 6,507.774，numpy/pandas 4,977.976，Numba/原生边界 466.272 秒。

| 互斥阶段 | 剖析 CPU 秒 |
|---|---:|
| 共享构造 | 4113.653 |
| 评分 | 3323.179 |
| 聚合 | 1799.595 |
| 股票引擎其他 | 461.262 |
| 深度来源 | 608.595 |
| 撤单相位来源 | 270.139 |
| 持久订单审计回读 | 241.476 |
| 其他启动、输入、发布与签收 | 1134.124 |

嵌套热点：prestate 290.203、生命周期 263.419、冲击 235.817、精确身份 889.069；逐评分对齐入口 176.063，完整 `_reduce_outputs` 1,623.532；上下文 539.888、aggressive_burst 413.558、active_revision_cycle 346.193、liquidity_switching 303.023、用途 301.380 秒。先按这些入口实施矩阵、共享回放和 Python 列操作；响应模板相关生产者交引擎线。

供引擎线的完整配对流生产根：build_pairs 2,289.779 + F40 422.489 + response bank 103.865 = 2,816.133 秒，占归属 CPU 的 23.56%；不能只用候选流 1,325.029 秒代替全链。py-spy 0.4.2 独立环境未改锁文件，native/subprocess 采样段异常退出；采用全进程 cProfile process CPU 与 multiprocessing finalizer 留存。Python 3.13+ monitoring 覆盖线程，同进程原生线程共享 process CPU，归属是诊断近似；插桩开销不能用于无插桩速度外推。全过程 2,758.317 秒，其中工具、剖析和分析 guard 活动 1,104.532 秒。[函数证据](2026-10-27-szse-speed-gate-evidence/full-profile-p75-r03-summary.json)。

### self CPU 前 50 函数

| 排名 | 函数与位置 | 类别 | self CPU 秒 |
|---:|---|---|---:|
| 1 | `<built-in method builtins.isinstance>` (builtin) | Python | 501.209 |
| 2 | `<built-in method builtins.len>` (builtin) | Python | 279.755 |
| 3 | `_hashable_series` (formal_exactness.py:259) | Python | 220.722 |
| 4 | `<genexpr>` (formal_exactness.py:273) | Python | 207.762 |
| 5 | `__iter__` (datetimes.py:647) | numpy/pandas | 193.605 |
| 6 | `<lambda>` (object_array.py:439) | numpy/pandas | 159.843 |
| 7 | `<method 'get' of 'dict' objects>` (builtin) | Python | 159.443 |
| 8 | `from_tables` (szse.py:112) | Python | 144.048 |
| 9 | `_hashable_numeric_sequences` (formal_exactness.py:332) | Python | 129.473 |
| 10 | `_make` (__init__.py:453) | Python | 122.777 |
| 11 | `<built-in method builtins.getattr>` (builtin) | Python | 98.977 |
| 12 | `<method 'upper' of 'str' objects>` (builtin) | Python | 98.008 |
| 13 | `<built-in method math.isfinite>` (builtin) | Numba/原生 | 90.916 |
| 14 | `sanitize_array` (construction.py:517) | numpy/pandas | 90.440 |
| 15 | `deepcopy` (copy.py:110) | Python | 88.058 |
| 16 | `_instancecheck` (generic.py:42) | numpy/pandas | 85.270 |
| 17 | `__finalize__` (generic.py:6258) | numpy/pandas | 81.530 |
| 18 | `__init__` (series.py:392) | numpy/pandas | 79.676 |
| 19 | `_str_map` (object_array.py:46) | numpy/pandas | 78.520 |
| 20 | `_deepcopy_dict` (copy.py:198) | Python | 78.222 |
| 21 | `_check` (generic.py:37) | numpy/pandas | 78.141 |
| 22 | `<method 'append' of 'list' objects>` (builtin) | Python | 74.971 |
| 23 | `<built-in method numpy.asarray>` (builtin) | numpy/pandas | 73.063 |
| 24 | `_build_trigger_event_positions_by_order` (formal_response_engine.py:3556) | Python | 71.907 |
| 25 | `__setattr__` (generic.py:6323) | numpy/pandas | 70.824 |
| 26 | `_frontloaded_vectors` (formal_contexts.py:1013) | Python | 66.347 |
| 27 | `factorize_array` (algorithms.py:548) | numpy/pandas | 66.275 |
| 28 | `<method 'reduce' of 'numpy.ufunc' objects>` (builtin) | numpy/pandas | 64.660 |
| 29 | `_str_map_str_or_object` (string_.py:486) | numpy/pandas | 64.388 |
| 30 | `_take_nd_ndarray` (take.py:120) | numpy/pandas | 62.425 |
| 31 | `<built-in method numpy.fromiter>` (builtin) | numpy/pandas | 61.299 |
| 32 | `<method 'clear' of 'dict' objects>` (builtin) | Python | 59.885 |
| 33 | `_finite` (formal_primitives.py:617) | Python | 59.321 |
| 34 | `_build_event_axis` (formal_contexts.py:726) | Python | 57.278 |
| 35 | `<lambda>` (object_array.py:488) | numpy/pandas | 57.262 |
| 36 | `<method 'update' of '_hashlib.HASH' objects>` (builtin) | Numba/原生 | 56.694 |
| 37 | `<built-in method builtins.issubclass>` (builtin) | Python | 56.363 |
| 38 | `sat` (formal_primitives.py:123) | Python | 55.692 |
| 39 | `<method 'copy' of 'numpy.ndarray' objects>` (builtin) | numpy/pandas | 55.246 |
| 40 | `__subclasscheck__` (typing.py:1583) | Python | 54.777 |
| 41 | `_isna_string_dtype` (missing.py:305) | numpy/pandas | 54.451 |
| 42 | `clean_lifecycle` (formal_lifecycle_accel.py:111) | Python | 53.961 |
| 43 | `iget` (managers.py:1031) | numpy/pandas | 53.249 |
| 44 | `maybe_convert_platform` (cast.py:123) | numpy/pandas | 51.822 |
| 45 | `build_aggressive_clusters` (formal_chains.py:412) | Python | 50.630 |
| 46 | `_build_child_event_csr` (formal_pairing.py:1255) | Python | 50.607 |
| 47 | `analyze_scalar` (emitter.py:626) | Python | 50.488 |
| 48 | `<built-in method __new__ of type object at 0xa99760>` (builtin) | Numba/原生 | 50.167 |
| 49 | `_iter_candidate_pair_windows` (formal_pairing.py:1774) | Python | 50.068 |
| 50 | `<genexpr>` (formal_scorers.py:3635) | Python | 49.542 |


## 原 SZ1–SZ7 分发现场（修订前归档）

本轮业务版本的四项状态分别核对：

| 项目 | 状态 |
|---|---|
| 本机提交 | d67d7fcb 已在本机 main；仅暂存本线文件。 |
| GitHub 推送 | 已核对远端 main 包含 d67d7fcb。 |
| wangly 同步 | 三日运行时为清洁 main / d67d7fcb，已核对仓库和资源身份。 |
| 服务器运行 | r09 guard exit 0；三日签收、逐位比较、E1 面板复核和库存核对通过。 |

[运行与版本现场](2026-10-27-szse-speed-gate-evidence/intermediate-post-audit-r01.json)保存完整 guard、当前版本和基础设施核验；[核利用率摘要](2026-10-27-szse-speed-gate-evidence/intermediate-rollup.json)保存 10 秒观测窗口。后续报告与复算证据提交不冒充新的业务运行。服务器同步前继续检查在途引用，不改引擎 worktree、不改 wenjie。

此阶段归档时尚未提供 E5 集成放行；后续执行现已由第 11 节的 R1/R3 修订，原生保持关闭，市场线继续独立优化。在最终 SHA 重跑 Z3 B/C/D、绑定新 D 样本及资源，并完整测最终速度门。超过 32 小时继续处理最大项，全部必做与最终门均完成后才可报达标。Z4 和 Z5 仍需另行授权。

同版进程数与股票顺序的含重股小样本检查，将在 SZ8 集成后与引擎确定性合并执行一次，当前不写成已完成的最终确定性验收。矩阵成员及输入行序的组件检查、三日与参照的逐位核对已经完成。
## 2026-10-28：SZ8 接入与有界验收

E5 集成来源为 `f67d643dd642b95b9a077f2303c549a921d0bc27`。引擎线报告中的边界翻转尚未签收；修订前归档的三日外推为 **68.482215 h**（保守上界 **72.122560 h**），CPU/16 诊断值 **37.401564 h**，差距 **31.080652 h**。这些数值对应原 SZ1–SZ7 路径，不代表原生引擎的实测结果。

函数级复用决定：

- `native_factor_settings` 复用 `PairNativeExecution` 的构建、状态预算与开关契约；`NativeFactorCompute` 复用 `SharedCompute.try_submit` 的排队、失败传播与释放回调，只把父任务原生状态预留加到原有输入估算上。额外扫描线程继续复用公共 `ResourceLedger`，不另设线程池配额。
- `FormalPanelConsumer` 保存并在 worker 恢复 `PairNativeExecution`，沿用 F40、batch、shard 的既有跨进程传参方式。原生启用时拒绝同时启用旧分片或 batch 并行。默认关闭，沪市默认路径不变；共享消费者的改动同时执行沪市公共适配器最小检查。
- 业务身份和 raw-bank 恢复身份纳入原生源码 SHA、动态库 SHA、ABI、冻结编译参数及构建清单 SHA。构建验证复用引擎线 `NativePairLibrary`；不重新实现动态库加载或计算。
- `benchmark_szse_native_integration.py` 复用引擎线 `run_szse` 的单股取数、配对组件比较、边界证据与反事实重评分。只补正式矩阵评分、买卖撤单及深度来源，按冻结清单组装完整 344 列；四类审计同时走内存与落盘核对，逐表读回。输入按 `frame_input_identities` 的 multiset 核对；原始行不落盘。该脚本生成单股诊断，不生成整日签收。

候选资源文件 `szse_model328_resources_native_candidate_v1.json` 用于有界 P75 重股验收，未绑定 Z4 启动器。16 核、guard 100G、公共内存预算 80 GiB 保持不变；每股先预留原生父状态 14 GiB，再加原有输入行估算；根状态 4 GiB、首分区 1 GiB、收尾转移 8 GiB、两份工作区合计 1 GiB，额外分区每个再从同一账本借 1 GiB。此配置尚未覆盖极端长尾生产准入，不能作为最终生产配置。

本次先复用 E4 的完整长尾记录，只新增 `2026-03-19/300164` 的完整 344 列有界核对。已有准备和检查累计超过一小时，按 PLAN 第 9 节缩减检查：不重跑 E4 矩阵、300059 全参考、001391 完整 Python 参考及 2024-12-30 整日；最终三日速度门在结构差异完成验收后执行。

容量准入：账户当前 `277,440,977,400 B`；按既有保守底数 `438,388,839,695 B` 加本任务 20 GiB、其他新增 8 GB、保留 20 GB，峰值 `487,863,676,175 B < 500,000,000,000 B`。当前 CONTROL `36,081,785 B`、热目录 `168,596,725 B`，系统盘可用 `3,535,089,664 B`。本次构建和诊断使用独立热子目录，结果不写入 Z4 根；单股派生表保留到差异核对完毕，原始输入仅驻内存。

### SZ8 单股验收结果：边界清单待用户审阅

运行 commit 为 `a3bbe9a6de94899fd5624d4ccc93f56bd8b70099`，接入实现为 `1a1c8526f98d433872aff76c8263a8728ac25ef1`。`2026-03-19/300164` 输入 172,872 行：order 94,942、trade 55,959、cancel 21,971。两条路径使用同一内存输入，multiset 身份相同；不保留原始行。Python 完整 344 列与既有 Z3-D 的同一股票逐位一致，包括 dtype、缺失和浮点位；参照样本 SHA 为 `b95589a192e28eaec18331c1669e8ca82d50378c7f8e4b9fdfdfd9c6eef62982`，全日参照含 2884 股。[Z3-D 单股回验](2026-10-27-szse-speed-gate-evidence/sz8-z3-d-reference-comparison.json)。

本次实际逐值比较 **19 项候选科学计数**，全部精确相同；此前口头所用“16 项”是引擎线历史摘要的口径。买卖撤单和深度的 72 列及三份审计逐位一致。四类样本明细的行数分别为：raw_consensus_orders 407,345、f63_scale_comparison 81,469、response_template_winners 364,487、f40_matching_edges 25,345。两侧均完整执行内存检查并逐表回读，结论和各自摘要哈希相同；跨版本摘要因结构浮点和离散选择变化而不同，未当作逐位相同签收。两侧摘要 SHA 分别为 `b0233ccc5e8ef5e954296ef54d168a4a71d8b4be9bf649398a8d94876f499f01`、`c64b42d82fa31091bc3f66c799a6735821165cffe1d5756f5dfd376b37c7e7df`。

按 PLAN 第 2 节分开判定：

- 631 处响应选择翻转、698 行 BBO 边/来源变化均有两侧交叉评分或目标量的近并列证据；没有未归因缺陷或待补交叉评分。完整 344 列有 131 个值超出容差，最大相对误差 `0.005666310872200266`。这些变化保持未签收。
- 原生路径换回参照的配对选择后，344 列全部通过，最大相对误差 `3.0930377655511565e-16`。响应审计和 F40 审计通过；F63 明细的 263 个超限单元消失，最大相对误差 `2.553384718694862e-16`。
- 原共识明细有 1202 个离散掩码差异及 1204 个超限浮点单元。换回参照选择后，浮点全部通过，仍有 **788 条共识并列掩码翻转**；每条均保留订单/机制键、两侧 maximum、runner_up、掩码和边界差，全部满足第 2 节近并列条件，比较器返回 `review_required`，没有自动放行。
- 原生库和正式计算模块未变；一线程 r03 与十六线程 r02/r04 的原生输出 bit identity 相同，包括正式行和全部配对归约。r03/r04 之间只修改诊断入口的审计留存与读取，未修改计算模块。引擎线已有的进程数/股票倒序检查继续沿用。

逐例文件：[响应 631 条](2026-10-27-szse-speed-gate-evidence/review-sz8-300164-r04/response.csv)、[BBO 698 行](2026-10-27-szse-speed-gate-evidence/review-sz8-300164-r04/bbo.csv)、[131 个正式值及幅度](2026-10-27-szse-speed-gate-evidence/review-sz8-300164-r04/formal.csv)、[788 条共识并列](2026-10-27-szse-speed-gate-evidence/review-sz8-300164-r04/consensus.csv)、[派生表变化](2026-10-27-szse-speed-gate-evidence/review-sz8-300164-r04/derived.csv)、[逐例表来源与 SHA](2026-10-27-szse-speed-gate-evidence/review-sz8-300164-r04/manifest.json)。完整收据为 [压缩 JSON](2026-10-27-szse-speed-gate-evidence/sz8-single-300164-r04.json.gz)。

单股计时只用于选择下一步；不代替正式跨日速度门：

| 路径 | 完整 344 列 CPU / 墙钟（秒） | 配对 CPU / 墙钟（秒） | 配对有效核 |
|---|---:|---:|---:|
| Python，r04 | 30.110 / 30.097 | 11.769 / 11.770 | 1.000 |
| 原生一线程，r03 | 32.640 / 32.598 | 14.066 / 14.067 | 1.000 |
| 原生十六线程，r04 | 35.017 / 27.131 | 16.527 / 8.682 | 1.904 |

原生十六线程配对 CPU 增加约 40.4%，完整单股 CPU 增加约 16.3%；单股墙钟缩短不能直接抵消正式跨日队列的 CPU 成本。此候选父内存预留只作有界验收，不作为全期配置；后续须按实际工作量细化准入并按外推全期墙钟取舍。该阶段按修订前口径归档的全期外推为 **68.482215 h / 上界 72.122560 h**；嵌套分项仍为普通日流水线 61.622967 h、CPU/16 诊断值 37.401564 h、取数供给 9.846543 h（双 SQL 下限 4.923272 h）、串行回调与释放 4.621568 h；另计历史极端长尾 3.748355 h、其余长尾空等 2.739154 h、首次库存 0.281599 h、周期性核对 0.082373 h、全局库存 0.004261 h及启动收尾 12.623832 s。点估计离 CPU/16 诊断值仍为 **31.080652 h**。没有用单股耗时编造新的全期外推。

本机相关回归 141 项通过；服务器初次 141 项通过，补充 Arrow 读取后相关 142 项通过，最终诊断回归 4 项通过。另在 `82a4f1ca195cf7d45d867b69076205432eca3ac1` 上只重做已留存载荷的回读：四类、两条路径共 8 份实际文件的指纹和行数重新计算，全部与内存摘要一致，并覆盖两侧落盘出现共同损坏时拒绝签收的检查；未重取数或重算因子。[实际载荷摘要回算](2026-10-27-szse-speed-gate-evidence/sz8-summary-closeout.json)。共享消费者默认关闭原生开关，沪市公共适配器最小检查已通过；未修改引擎线或取数网关所属文件，未同步、运行 wenjie。十六线程 r04 guard 峰值 `7,552,184,320 B`、swap 0；公共账本峰值 16 槽、`35,138,512,896 B`，所有预约均已归还。

本阶段 11 个 guard 的活动墙钟合计 **412.459362 s（6.874 min）**，CPU **422.468048 s**，包含四次非零退出：两次检查未完整、两次因差异未签收。四次单股运行耗时和错误现场均保留；没有把未签收结果当成性能通过。与此前累计合计 **210.461497 min**，统计边界为 guard 内活动命令，包含失败，排队、本机编辑及轻量控制读取不在此数内。[初次阶段成本、回读及容量](2026-10-27-szse-speed-gate-evidence/sz8-stage-closeout.json)、[含摘要回算的完整阶段成本](2026-10-27-szse-speed-gate-evidence/sz8-summary-closeout.json)。

持久审阅根为 `/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/szse-z3-speed-20261027/sz8-integration-review-r01`：原生有界 LIST 完整核对 **64 个对象（44 个文件、20 个零字节目录标记），70,579,981 B**，全部上传完整回读；最终库存 SHA `428ccee572affb846ac9fc8d1bdc61279d1a13d9b57740e62a675ad9bdcc3cc2`。补充摘要回算材料位于同父目录的 `sz8-summary-readback-r01`，5 个对象、18,478 B，库存 SHA `9369726be1433a6f8f27b2a5eb3ea7b921675788a66c91ce479594de8ea4a5b9`；本次新增合计 **70,598,459 B**。保留完整参照/原生/反事实派生表、正式行、逐例差异、构建 `.so`/清单/许可和计时，到 Z4 执行配置确定。旧三轮与此参照逐位相同的 24 个重复审计文件，在逐项校验当前 inode、SHA、引用及持久替代后释放，逻辑 **132,339,408 B**、分配 **132,390,912 B**，复查全部缺失，参照仍在。未删除未归因或唯一的未签收结果。CONTROL `36,412,098 B`、热目录 `298,920,599 B`，系统盘可用 `3,519,217,664 B`，仍满足原容量公式和包络。

SZ8 的离散边界清单已交用户审阅，当前尚无签收回复。按 PLAN 2.4 保留未签收状态；默认执行配置仍关闭原生引擎，最终 Z3 B/C/D 重签、最终 Z3-D 样本与资源绑定、SZ9 三日速度门均待后续执行。原三条不变量的既有通过记录继续保留，不能替代最终 SHA 的重签。本阶段没有启动 Z4 或 Z5。

本阶段四项状态：本机源码提交截至 `82a4f1ca195cf7d45d867b69076205432eca3ac1`，均已进入 main；GitHub 推送已核对；wangly 的 main 已同步到该版本并保持清洁；服务器完整单股对照运行于 a3bbe9a6，因待审边界返回非零，摘要实际回算运行于 82a4f1ca 并成功退出。报告及逐例表随本次独立文档提交分发。没有把服务器同步或诊断完成称作最终科学签收或速度门达标。
