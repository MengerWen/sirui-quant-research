# Open5m 单日采集 60 秒测试台账

本任务只执行阶段 A。相同最终业务 revision 的两次独立完整采集均不超过 60.000 秒，并通过业务、覆盖、依赖、产物与资源检查后，提交人工审核。200 日补算、跨日定标和正式参数发布等待明确批准；完整因子计算的 300 秒验收另行执行。

## 交接核验

本地原仓库、origin/main、服务器 checkout 初始 HEAD 均为 `ba447868cbaf53935d4d7e8cac6020b87b3bcd30`，本地分支 main。已有 `CONTEXT.md` 修改及其他任务未跟踪文件保留。服务器 GitHub 认证通过，checkout clean，未见相关业务/guard 进程。

R12 的 SHA256SUMS 中全部文件验证通过。2024-01-03、2024-01-08 两个封存日包经当前数学合同、参数依赖、日包内容和 F40 来源校验仍可复用，原 receipt 不修改。六通用核 SHA256 与用户指定值一致；深度源通过验收 bundle 哈希及数值 revision 验证。

服务器预检证据：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/selected-collection-60s-20260908-preflight`，包含 `fixed_contract.json`、`universe.json`、`sealed_daily_reuse_validation.json`。

## 固定口径

- 代表日 2026-04-22，是授权 200 日清单第 186 项。清单 SHA256 保持 `1ec2a1bfb58b51d02d8b3a707dad761ff56c505201bd85d9abec5f7a0b0cbf39`。
- 完整 universe 为 2,889 股票日，hash 为 `a5d59104dea6b1a72d62674bb39a6348f3d10b3ddf13f2240dd1bbf279e63960`。
- 证据窗口 `[09:30:00,09:35:00)`；查询保留当日开盘前上下文，三表时间上限均为 09:35:00，不增加下界。
- 预检计数：order 15,211,764；trade 8,008,649；cancel 2,631,192。源表投影和查询 hash 存于合同 JSON。数据库未提供不可变快照 token，不能将日期与行数指纹称为原始内容的密码学证明。
- 新采集 F16 两支持、F31、F40 原始 wall/event gap、F42、RV、p03 和 F40 必要事实。复用六通用核及 F85/Z12，读取与验证计入业务计时。
- CPU 配额 `1600000/100000`（16 核）；extract16、compute16、queue64、parser每流2、worker内部1、materialized_day_limit1。guard 为 memory-max100G、heavy_task、watchdog600秒/check30秒及 CPU progress。
- 每轮新业务进程、新 output/scratch、新空任务内 Numba 缓存，不预热；本轮编译计入。OS/数据库缓存不可控，预检已读取元数据和计数，不声称完全冷缓存。
- output/scratch 为正式根下独立目录，文件系统 fuse.s3fs；现有进度/F40 热文件位于 tmpfs，内存计入 guard。JIT 热目录逐轮记录。
- 独立单调时钟从业务 Popen 前计时，直到全部日级发布与校验完成、业务进程和存活计算子进程退出。guard 与外层总时间另外记录；worker 累计耗时不与重叠阶段相加。

## 正式入口与证据

`run_open5m_selected_date_calibration.py --collection-only-date` 在完整授权清单验证后限制执行日期，复用正式采集和日包发布代码，日级验证后停止。日 manifest 仍保留 200 日授权规模及实际 1 日完成记录。采集范围结果与正式冻结参数交付使用不同 schema。

`time_open5m_selected_collection.py` 在导入业务模块之前启动完整业务子进程，并等待同进程组存活子进程退出。`build_open5m_selected_collection_result.py` 单独检查采集范围、guard 与完整计时，业务正确但超时返回 2。正式 200 日结果构建器保持原要求。

各轮调度 manifest/progress 保存在 `daily_evidence/date=<date>`；日包、输入收据、F40 事实和校验保存在 `daily_supports/date=<date>`。

## 未覆盖阶段

F40 跨日 episode 门、搜索门、成本尺度、一次精确匹配、链长尺度、九参数最终汇总、runtime 发布和正式参数验收均未执行。当前没有 200 日运行批准记录。单日性能结果也不代表完整因子计算性能。

## 实测记录

固定合同逻辑 SHA256：`6ea4d7d4c0d3cb8562dd65f7979928c3a67146656d4347700de0e32e19207726`。

| 轮次 | 业务 revision | 完整业务秒数 | 业务 | 性能 |
|---|---|---:|---|---|
| r01 | d8ad6c1ffa83cdba7ef724e6177e873cb10d9c69 | 200.941299059 | 通过 | 未通过 |
| r02 | 2736dbe0f40e334960ed3ff84b9d49daff069f73 | 131.994688910 | 通过 | 未通过 |
| r03 | 4c1811a19619326e21bf3aae3a3fee5eb7258d90 | 122.808575274 | 通过 | 未通过 |
| r04 | 02025c19a1cdcdee02c3c842f3672028fdd8f19b | 125.564823983 | 通过 | 未通过 |
| r05 | 9714b120890bd0b68f82ac9a346933d30781925c | 120.952396510 | 通过 | 未通过 |
| r06 | 8a3a71d9b642aaffd15aec24a1afef0429ff0345 | 118.646941834 | 通过 | 未通过 |

r01 根目录：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/collect-2026-04-22-d8ad6c1-r01`。采集脚本内部为160.162123989秒，guard资源边界202.409060676秒，外层guard调用206.181459354秒；完整业务口径采用200.941299059秒。guard退出0，结果构建器因性能未通过退出2；无OOM，无残留进程，scratch无孤儿文件。guard峰值22,852,583,424字节，CPU累计1,561.718022秒，平均7.71565核；进程RSS不能替代该cgroup峰值。

2,883有证据股票日、6无证据股票日，三表行数与固定合同一致。低开销阶段证据在`evidence/profile_summary.json`：采集及调度114.359091418秒，日归并写入37.894777270秒，规范化/回放累计1,256.800901585 worker秒，支持采集254.669393074 worker秒。最慢股票002361累计65.884秒，其中pair评分46.654秒。首批worker各有约13秒prestate初始化开销。worker时间及重叠阶段不相加充当wall。

F42采集按旧单、方向、动作时间和序号归约响应幅度，保留相同暴露资格、浮点乘法顺序、逐事件最大值及候选计数。候选计数在有序幅度上按原乘法作二分，包含下溢与penalty相邻浮点边界。局部20,000配对×600事件诊断：逐组合1.694986秒、动作组归约0.024000秒，支持逐位相同，positive/rejected均6,000,000；该诊断不用于单日性能验收。

r02根目录末段为`collect-2026-04-22-2736dbe-r02`。业务diff存于其`evidence/business_difference.json`：17个Arrow batch、13,987,883行支持值和权重逐位一致，support descriptors相同，pack元数据仅business_revision不同。2,883份F40事实清单仅业务revision不同，归档SHA256同为`3f7bba64c84fa637e848518c2a4ab4400a7f9b8239068d0cb0b85aebc3520425`。guard退出0，无OOM/残留，峰值21,390,233,600字节，CPU1,482.466043秒。子采集116.226470556秒，调度100.814103201秒，归并写入12.321510521秒；不同轮次存储/缓存波动使wall差额不能全部归因于F42改动。

日包由采集子进程直接写到所属selected run的daily_supports目录，父进程完成输入receipt和最终日级校验；子目录仍保存临时运行摘要。F40校验按归档顺序读取逐文件内容，验证哈希、Arrow解码、身份和记录数，避免为校验构造pandas表及额外临时解包文件。该机制同时用于正式selected-date采集。

并行任务提交审阅：e5b18ae新增depth-match注册表/配置，未进入本次调用路径；eb7cf98为`build_event_prestate_with_depth_accelerated`新增默认值保持True的`include_future`选项，本次调用的是独立的`build_event_prestate_accelerated`；7e55702新增独立depth-match因子实现，未进入本次采集。保留这些提交，正式复测继续核对业务字段。

性能门槛尚未验收。

r03根目录末段为`collect-2026-04-22-4c1811a-r03`。17批13,987,883行支持值/权重与r01逐位一致，support descriptors相同，日包元数据及F40事实清单仅business_revision不同；证据见`evidence/business_difference.json`。guard退出0，峰值21,767,892,992字节，CPU累计1,467.096294秒，无OOM或残留进程。调度及事实归档98.029198815秒，归并写入10.223412532秒，子采集110.358220072秒，guard资源123.113382502秒，外层guard124.918909453秒。回放prestate累计311.620 worker秒、事件准备150.788秒、pair评分160.204秒；首批worker仍存在重复JIT开销。

回放内核在POSIX采集业务启动时编译输入只读的通用数组签名，fork worker继承。编译发生在完整业务计时内，每轮仍使用空缓存，阶段计时单列该耗时。时段分类使用本地时钟的整数微秒值进行区间比较，保留上午端点包含规则和亚微秒截断规则，并验证随机时刻、端点、缺失时间和时区与原字符串定义一致。

r04根目录末段为`collect-2026-04-22-02025c1-r04`。支持及F40事实与基线差分通过。guard退出0、峰值20,916,748,288字节、CPU1,258.887264秒，无OOM或残留。父进程内编译8.210322902秒，调度92.795397494秒，归并8.995670352秒；CPU下降未带来本轮端到端改善，002361仍用时43.878秒，未通过性能门槛。

F42生命周期的必要列按股票预先转换为数组，批次按同一订单索引取值。p03使用市场冲击的流动性投影：保留身份、事件顺序、重复腿、输入转换和强度范围校验，输出冲击位置、方向及原四分量逐行最大值；不构造未被定标消费的触发订单tuple和宽表。完整市场冲击接口默认行为保持原样。事件构造及市场冲击构造增加独立低开销worker计时。

上述投影相关51项本地回归在Pandas2.3.3通过，包含完整流与投影的逐位强度/恢复结果差分和异常输入。Pandas3.0.5下相同回归有一项既有全表dtype断言失败（字符串及datetime单位推断变化）；本地隔离安装服务器同版Pandas2.3.3后原断言通过，未放宽断言。服务器为Numba0.66.0，本地为0.67.0，真实日包差分另行执行。

r05根目录末段为`collect-2026-04-22-9714b12-r05`。guard退出0、峰值20,997,439,488字节、CPU1,197.210390秒，无OOM或残留；完整业务仍未达标。重票诊断入口`profile_open5m_calibration_stock.py`读取指定授权股票日的正式三表列及Open5m上界，调用同一个StructuralCalibrationConsumer，保存cProfile及诊断事实。它仍验证完整200日清单，但只诊断一个股票日，结果明确标记不具备性能验收资格，不产生正式日包或runtime。

## 恢复阶段A

用户在暂停清理后明确要求参考2026-09-08性能审阅继续优化。恢复时本地HEAD/origin/main为63948f2220f79f4397242a3928c9926feac88c57，main；服务器HEAD为ed5059296ed5536aecacd29af8fc2fac5d4b4cd0，认证通过、checkout clean、无现存重任务。保留CONTEXT.md和独立depth-match任务修改及未跟踪审阅文件。期间新增NumericOrderPrestate仅用于独立深度接口，未进入本次采集调用。

区间展开按每块首末区间定位后顺序repeat，保持原展开顺序和块容量；候选分组索引缓存只读时间/序号键；直接候选输入由artifact graph显式持有，不进入lifecycle.attrs。候选、F42、结构支持及边界回归共131项通过。未改变浮点表达式或业务参数。

r06根目录末段为`collect-2026-04-22-8a3a71d-r06`，相对r01的完整支持及F40清单差分通过。CPU累计1137.258500秒，峰值19,207,524,352字节，guard退出0且无存活进程。调度及归档85.082977801秒、归并写入7.541539679秒、计时内编译8.661409075秒；002361约36.681秒。

F42按实际bid/ask变化建立有序事件子轴，在区间展开前选取对应方向，映射回原事件ID；资格筛选、候选计数和浮点乘法/指数表达式保持原样。候选生成显式使用PAIR_REDUCER_STREAM_COLUMNS，门控及诊断计数仍由正式工厂执行。25项针对性测试覆盖bid/ask交替变化、双向响应、penalty、下溢、批次变换及支持对照。共享读取提交147ab55改为1MiB原生缓冲后交给Arrow，查询与解析规格不变，已检查源差异并通过34项Doris读取回归；本轮真实运行另行验证输入覆盖和业务结果。
