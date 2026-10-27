# 深市 Z3 与 Z4 全期速度门

本阶段正在 wangly 执行 Z3 和独立目录中的有界测速。按 [两市场提速计划](../../PLAN/2026-10-27-factor-speedup.md) 接续深市线：完成 SZ1–SZ7，再集成引擎线交付并做 SZ8、SZ9。32 小时达标不再是单独停止点；本线完成、引擎未交付时，先完成中间速度门并汇报，按计划第 8.3 条等待。Z4 全期、Z5 未启动，本任务没有同步或运行 wenjie。全期时钟包含取数、计算、发布、完整回读、周期性全量核对和收尾，扣除已确认交易冻结。

## 扩展计划接续与干净提交点

已读新计划第 0、2、3、6、8、9、10 节及共同第一步。调度、缓存、转换和身份仍逐位核对；仅 SZ6 矩阵化及 SZ8 引擎结构改写使用新计划第 2 节。引擎线的共用容差比较器已在 `dfb967fb` 进入 main，后续结构验收直接复用；E5 尚未交付。配对、BBO、响应模板模块归引擎线；取数网关归沪市线。本线后续不修改这些文件，跨线需求写在本报告中由用户转达。

接续时本线代码已全部独立提交并推送：`9932a984` 修复嵌套科学审计比较入口；`8380162c` 提供暖态诊断准备；`b0c451af` 保留可见投影后的列身份；`7bbddb1b` 简化单节点簇统计。Windows 67 项检查通过，其中投影测试逐次比较缓存与通用身份，单节点统计按 NumPy 定义逐位检查；正式判断继续以 wangly 指定提交的实测为准。wangly 的 `7bbddb1ba18b3ac81d9b607efd0188c7d65b2b5d` 已完成三日 `speed-cpu-r01`，全部逐位通过，作为 PLAN 4.1 的干净提交点。共享 main 的其他任务修改保持原状。

### 三日候选与全日剖析入口

`speed-cpu-r01` 三日 344 列、dtype、null/浮点位、四类派生审计及科学收据全部通过，输入按无行序多重集合核对。没有容差差异或边界翻转。本轮墙钟 1,261.482 秒、CPU 12,203.684 秒、9.674 有效核，峰值 51,467,919,360 字节；逐日比较另耗 60.559 / 92.639 / 116.374 秒，**这 269.571 秒及其 CPU 均包含在本轮计时中**。基线没有这项跨版本比较，不能把两轮总墙钟直接解释为业务速度变化，也不凭缺失的比较 CPU 分段扣除它。

按完整观测口径，本轮保守全期外推 **72.965 小时**、计算下限 **39.167 小时**、差距 **33.798 小时**。分项为普通日流水线 64.930 小时、极端历史日 3.748 小时、其余历史长尾空等 2.778 小时、首次盘点 1.433 小时、周期性完整复核 0.0717 小时、启动收尾 14.876 秒；取数供给 5.257 小时、双 SQL 下限 2.628 小时、串行签收回调 2.690 小时均为嵌套分项。首次盘点取独立探针 8.587 秒的保守值，三日实际盘点为 1.234 / 1.392 / 1.426 秒。周期性复核由 5.264 降至 0.0717 小时已有全对象身份核对证据，整体仍需继续减少 CPU 和改善调度。[本轮原始回读](2026-10-27-szse-speed-gate-evidence/speed-cpu-r01-readback.json)保存三日比较、完整 guard 与分段；[外推](2026-10-27-szse-speed-gate-evidence/speed-cpu-r01-projection.json)可用同一复算程序的 `--attempt speed-cpu-r01` 重建。

候选比较后已释放三日订单载荷，留存 68 个对象/日，共 546,370,547 字节（逐日已签名清单之和，非全任务扫描）。其他基线与 Z3 材料仍按原保留规则处理。

全日剖析使用正式 2026-03-19、默认资源。独立工具目录安装 py-spy 0.4.2，没有修改运行锁文件；`--native --subprocesses` 在业务初始化后以 SIGSEGV 退出，未获得完整函数样本。继续使用计划允许的全进程 cProfile 汇总：每个 forkserver 子进程创建独立 profile，multiprocessing finalizer 保存，Python 3.13+ monitoring 覆盖进程线程，时钟采用 `time.process_time`。同一进程内原生线程 CPU 共享计时，函数归属是诊断近似；另与 guard 总 CPU 核对。测试覆盖主线程/子线程工作均被记录，Linux 另验证两个 forkserver worker 各自留存。该入口只用于显式诊断，不参与速度门。

## 全日函数剖析（PLAN 4.2）

2026-03-19 正式默认配置的完整诊断已签收，业务版本为 `a04c1a264fc0f67befbcdccc821773cab394c1e9`。16 个股票 worker 的 2,878 次 `run_stock_day` 全部留存 profile，6 只无证据股票按现有合同处理。31 份进程 profile 共 28,933,934 字节；344 列与 Z3-D 逐位一致。业务墙钟 958.896 秒，guard 墙钟 973.725 秒、CPU 12,002.684 秒、平均 12.327 核、峰值 41,028,718,592 字节、无 swap。

profile 归属 CPU 11,952.021 秒，与 guard 差 50.663 秒（0.42%）。Python 层 6,507.774 秒，numpy/pandas 内部 4,977.976 秒，Numba/原生边界 466.272 秒。cProfile 增加了 Python 调用开销，不能将这些 CPU 直接用作无插桩运行的外推；同进程多线程使用共享进程 CPU 时钟，原生内部只定位到 Python 调用边界。

| 阶段 | 剖析 CPU 秒 |
|---|---:|
| 聚合 | 1799.595 |
| 撤单相位来源 | 270.139 |
| 深度来源 | 608.595 |
| 其他启动、输入、发布与签收 | 1134.124 |
| 持久订单审计回读 | 241.476 |
| 评分 | 3323.179 |
| 共享构造 | 4113.653 |
| 股票引擎其他 | 461.262 |

共享构造内，prestate 290.203 秒、生命周期 263.419 秒、冲击 235.817 秒、精确身份 889.069 秒；这些是嵌套分项。69 次逐评分对齐与归约的入口合计 176.063 秒，完整 `_reduce_outputs` 为 1,623.532 秒，不能只批量化对齐就称 SZ6 完成。

**供引擎线使用：** 配对候选枚举到全部 reducer 的 `build_pairs` 为 2,289.779 秒，F40 候选/评分/匹配为 422.489 秒，响应模板因子库为 103.865 秒，三个生产根合计 **2,816.133 秒，占已归属 CPU 的 23.56%**。完整配对生产根包含输入准备和 reducer 收尾；不能只用 `produce_pair_candidate_stream` 的 1,325.029 秒代表全链。

**SZ6 实施次序：** 先整合 `build_order_context_matrix`（539.888 秒）和完整聚合；评分先处理 `score_aggressive_burst`（413.558 秒）、`score_active_revision_cycle`（346.193 秒）、`score_liquidity_switching_cycle`（303.023 秒），再处理执行速度投影（两种配置合计约 194.470 秒）等。F40 和响应模板计算交引擎线，深市线只改自己拥有的装配与数组接口。`build_algorithm_purpose_factors` 为 301.380 秒，纳入同一矩阵的上下文/用途归约。完整调用链与嵌套关系见[剖析证据](2026-10-27-szse-speed-gate-evidence/full-profile-p75-r03-summary.json)。

从首次工具 guard 启动到最后分析完成为 **2,758.317 秒（45.97 分钟）**，其中剖析、安装和分析 guard 合计活动墙钟 1,104.532 秒；本次全部不计入速度门。准备与准入累计已超过 1 小时，继续执行总量复核：不做配置矩阵，不复算极端整日，进程数与顺序只补一次含重股的小样本，逐位改动复用三日输出，结构组件按 30 分钟上限做最小检查。[原始 guard 与容量](2026-10-27-szse-speed-gate-evidence/full-profile-p75-r03-meta.json)保留计时依据。当前本任务控制目录 22,330,653 字节，热目录 141,192,715 字节。

SZ2 的登记和清单 SHA 缓存已在 `62233876` 提交并推送。原展开与缓存输出、权威哈希、同大小同 mtime 更新、overlay 基础文件变化、历史 v6 拒绝、返回对象隔离、沪市 340/518 范围检查均通过；Windows 30 项、wangly 联合 SZ5 共 36 项通过。Windows 组件诊断中，v5/v7 每次登记读取约由 0.0833 CPU 秒降到 0.00313 秒，暖态范围校验约 0.00703 秒；这不是完整日收益。SZ2 的运行包复用及每日 worker 启动/回收统计仍在接入。

SZ5 的统一完整核对入口已在 `79953fee` 提交并推送，内存/持久路径的四类结论、计数和摘要哈希检查通过。生产摘要保存模式尚未启用，不把此组件验收称为 SZ5 完成。wangly 的清洁 main 已同步至 `dde1dc73158494d661426ea2b5d2dc1a2acc183a`，本机提交、GitHub 推送、该次 wangly 同步及上述有界运行均已分别核对；最终 Z3 B/C/D、SZ8/SZ9 仍未执行。

SZ6 的矩阵基础在 `a9110002` 进入 main：69 个成员包括 65 个正式评分项和 4 个上下文诊断项，共用同一有序订单轴。完整引擎接入保留 `stock_scoring_mode=reference/matrix`，默认参照；正式 CLI、分组配置、worker 缓存键和 model328 执行资源均传递该开关，启动身份登记实际模式。矩阵批量构造可用性、缺失和删失计数，机制、用途及最终投影共用贡献列。方法身份不包含执行开关，两条路径生成相同科学配置哈希。

合成股票的 v1、v3 完整引擎输出、逐因子计数、精确身份、全部代理遥测和四类逐订单审计指纹逐位一致；遥测测试固定性能计时钟，其余字段完整比较。Windows 联合回归 125 项通过、2 项 Linux 生命周期检查跳过；运行入口另检查非默认模式传递。这里只证明矩阵装配，热点评分与用途归约仍须继续整合，不标为 SZ6 完成，也不据组件计时更新全期外推。最新有效三日估计仍为上文的 72.965 小时（含跨版本比较成本）。

完整装配已在 `401873f0a76a5b6ad32f0ee9daacebf7bbfc3343` 提交、推送并同步到 wangly。沪市最小回归 5 项通过；非默认模式传递 14 项通过。wangly 的 Linux 回归首次因 heavy_task 已占用而未启动，保留该现场，等待现有锁后继续；没有更改锁或中断其他任务。后续矩阵归约把机制四个家族的拼装、最大值和赢家计数合并为一次成员矩阵操作；用途共用方向矩阵归约，保留一维 NumPy 加法顺序。随机覆盖、并列、删失、可用性覆盖以及 v1/v3 完整装配联合检查 31 项通过，科学输出仍逐位一致。未完成新的三日运行，外推值不变。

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

初始完整基线外推为 **64.909 小时**：计算下限 **37.996 小时**、普通日流水线 **51.227 小时**、极端历史日 **3.748 小时**、其余历史长尾空等 **3.837 小时**、首次日库存 **0.831 小时**、周期性完整复核 **5.264 小时**、启动收尾 **11.438 秒**。取数供给 **8.389 小时**、双 SQL 下限 **4.195 小时**、串行签收回调 **2.828 小时**，这些分项与流水线有重叠。完整墙钟离计算下限 **26.913 小时**。

对象身份清单的服务器检查已通过：D r03 共 67 个对象，初次盘点 8.587 秒、完整重查 0.0574 秒；旧路径初次 4.975 秒、重查 4.210 秒。按原复核频率估算净省约 4.6 小时，尚不作为新三日速度门结论。首轮候选低层日 2024-03-20 的 344 列、四类派生表及科学审计已全部逐位通过；比较器嵌套字典错误修复后直接验收既有输出，没有重算该日。候选订单载荷已释放，留存清单 68 个对象、174,518,292 字节。三日候选的完整观测口径见前节 72.965 小时。

暖态单股剖析共 2.225 秒：共享构造约 0.995、评分 0.639、归约 0.334 秒；仅用于定位，不能代替新计划要求的全日函数级剖析。下一步在 2026-03-19 的正式配置上采样全部 worker，输出 self time 前 50、Python / numpy-pandas / Numba-原生分类、阶段 CPU 和配对流占比。诊断与速度门分别登记，不从诊断耗时推断提速收益。

本线进度：SZ1 调度待全日剖析；SZ2 装配重复校验已定位、待改；SZ3 主来源与深度来源共用回放待改；SZ4 已有列身份复用进入三日验收；SZ5 内存审计待改，P75 与测速三日保留双路径核对；SZ6 必做矩阵化在全日剖析后开始；SZ7 单节点簇统计进入三日验收；SZ8 等待引擎交付；SZ9 未执行。尚无结构改写跨版本比较，边界翻转清单为空。

## 输入与执行

T1 运行包为 `/home/wangly/hdd-store/outputs/sirui/szse-t1-structural-20261026/structural-601-v8/runtime_parameters.json`，完整文件 SHA `5b608dd623287cce07666741b6d158230c8aa43b7323e48d77181dd6bc0c6aeb`。A 使用原 r08 已签收的 P75 结果，不重算。

当前计算检出为清洁 wangly/main `f4137cb14362687df8c5fa8636d736353269ea9f`。使用当前默认 16 核、100G、swap 0、4 解析线程、12→16 股票 worker、8 派生桶、16 发布、12 审计和 8 GiB 热暂存；分片、重股优先和跨日重叠仍关闭。全部重任务用 `heavy_task` 和交易窗口冻结。默认解释器为 `/tmp/wangly-sirui-server-environment/ca84a8498b019bf0/venv/bin/python`，锁文件 SHA `ca84a8498b019bf0d0553f536c9e98cd8f40ad626b9f48f7d52014e5bc3c1a44`。

同步前核对账户全部进程、父子关系、cmdline、cwd、exe、映射和 fd，以及 main、远端、工作区、ignored 材料、worktree 与子模块。未发现研究任务依赖检出。systemd 用户管理器、sd-pam 和 SSH 会话的部分 `/proc` 信息受保护；其身份及 scope 清单已另行核对。lsof 警告均为其他账户的挂载，目标检出位于本账户 ext4。没有停止其他任务或清理既有 ignored 文件。

## Z3 状态

76216bb7 上 B/C/D r03 完成单日生产签收，独立分解门全部通过：A→B 在 2,290 个零正 gap 股票日上覆盖 344 列，B→C、C→D 分别在全部 2,884 股票日上覆盖 198、188 个门控列，违规数均为零。[逐列及输入证据](2026-10-27-szse-speed-gate-evidence/z3-r03-comparison.json)保留完整结果。历史 r02 的失败记录保留为诊断证据，不作为参照。

三日基线入口沿用 `publish_source` 的父目录权限初始化次序：先创建本任务订单目录，再原生发布保留标记。f4137cb1 上 D r04 的生产签收及独立分解门再次通过。基线 r02 已签收 2024-03-20：活动墙钟 249.435 秒，scope 累计 CPU 2,681.263 秒；剩余两日仍在执行，暂不发布全期外推结论。

函数级复用评核：`formal_scorers.score_response_template` 已统一接入 `build_response_action_table`，后者的编码与参考实现均支持显式尺度；直接复用两个实现和既有 `test_formal_response_actions.inputs/same`，在评分调用边界检查完整动作数组及审计的浮点位，不新增响应算法。原生输入使用 `formal_response_templates` 登记的固定响应尺度和原生价格单位；公开订单行为输入使用绑定运行尺度和报价单位。三订单最小检查中，公开输入通过、原生输入逐位失败，已捕获到真实评分调用越过输入合同的单位传播。沪市公开输入的尺度与报价合同须保留，并运行对应测试。

历史 scope v1 的逐股遥测现独立记录配对器的特殊通道正 gap 计数，不依赖 f26 的相邻口径是否启用。比较器按冻结 logical_factor_id 对齐 344 列，严格检查 dtype、缺失及非缺失浮点位；没有把未知计数当零。空输入股票日的候选集合为空，计数明确为零。

输入合同隔离的最小回归，修复前为原生失败、公开通过；修复后 Windows 29 项通过（8.85 秒），wangly 同批 29 项通过（1.96 秒）。当前正在最终三配置回验。Windows 输入身份及比较器检查 118 项、Z3/速度入口定向检查 10 项通过；Linux 对应批次 128 项通过。正 gap 计数传播的 Windows 定向检查 38 项通过；实际 B/C/D 另行验收，不以单元测试代替。

## 工作量代理与测速日期

使用 r05 的 307 个新算签收日、冻结 601 日日包体积、P75 原始输入收据及 Z2 的同日输入记录。2024-12-30 单独作为历史长尾，不进入普通日单位成本拟合，也不重跑。其余 306 日，包体积与 CPU 秒的 Pearson 相关系数为 0.9454，输入行数与 CPU 为 0.9501；二者全期相关系数为 0.9917。

以 18、24 MiB 分三层，分别占全期 301、241、59 日。选择 2024-03-20、2026-03-19、2026-06-15，覆盖低、中、高层并包含 Z3-D 日期。三日输入量为 13,498,640、24,219,485、30,233,937 行；与 Z2 新采集收据一致。原始行只驻内存，测速仍实际经过 Doris，不复用原始日缓存。

在历史 306 日中，每层取一个样本，用单位代理 CPU 秒外推各层总 CPU，固定种子 17 重采样 5,000 次。体积代理三日的绝对总 CPU 误差 P50/P90/P95 为约 3.20%/7.72%/9.29%；输入行数代理为约 6.02%/11.32%/13.29%，因此选体积。五层各一日的体积误差 P95 约 6.04%，但本阶段按规约总量复核先采用三日最小队列。它们是历史回测误差，不是全期保证区间。累计准备超过一小时后已按规约总量复核：保留三日队列、复用同路径已有验证，后续只重测受影响配置，不运行矩阵和极端日。[工作量、来源 SHA 与回测](2026-10-27-szse-speed-gate-evidence/workload-selection-audit.json)保留完整依据。

## 已有实测分解

首轮 P75 诊断中，C 完整活动墙钟 334.789 秒、CPU 3,988.379 秒、11.909 有效核；D 为 359.923 秒、CPU 4,020.541 秒、11.168 核。D 的 scope 峰值约 40.25 GiB，无 swap。C、D 都是完整独立进程；这组数值不作为最终速度门，也不以单日 300 秒判放行。

D 的股票 worker 累计时间约 3,374.2 秒，其中共享构造 1,454.8、评分 999.8、汇总及审计 573.6 秒；细分包括回放 389.0、共享精确身份 200.3、冲击构造 197.8 秒。分段存在嵌套，不能相加当墙钟。评分最大的入口为 F40 约 180.0 秒、F42 模板首次构造约 165.7 秒、f26 相邻簇约 144.2 秒。CPU 总量和实际核利用率将与三日基线一起判断瓶颈。[原始分段和资源](2026-10-27-szse-speed-gate-evidence/initial-z3-resource-diagnostics.json)保留诊断边界。

基线 r02 三日完整签收，活动墙钟 980.652 秒、CPU 11,854.791 秒，平均 12.089 核；满在途样本区段 976.815 秒、12.135 核。输入合计 67,952,062 行，端到端约 69,292 输入行/秒，scope 峰值 51,624,960,000 字节（约 48.08 GiB），无 swap。P75 的 344 列及日期、代码与 D r04 逐位一致；D r04 样本 SHA 为 `b95589a192e28eaec18331c1669e8ca82d50378c7f8e4b9fdfdfd9c6eef62982`，该样本对应 f4137cb1 和默认资源，最终代码仍须重新签收。

初始全期点估计 **64.909 小时**，计算下限 **37.996 小时**，相差 **26.913 小时**。普通 600 日按三层总包体积/对应样本包体积加权，CPU 约 2,171,397.863 秒；另计 2024-12-30 历史 CPU 17,188.579 秒。普通日流水线取加权实测墙钟与总 CPU/满在途有效核数的较大值，为 51.227 小时。再加极端日历史全日 3.748 小时、其余历史重尾空等的分层外推 3.837 小时、首次日盘点 0.831 小时、周期性全量复核 5.264 小时和启动收尾 11.438 秒。

取数供给项约 8.389 小时，按账户两条 SQL 的理论下限为 4.195 小时。低、高层取本轮首次请求；P75 取首轮 B 与基线记录的较慢值，保留各表行数及原收据 SHA。发布/签收回调分量约 2.828 小时，非计算阶段的保守上界约 14.935 小时；阶段存在嵌套，不把它们另加到已观测普通日流水线墙钟。CPU 下限已经超过目标，库存与调度优化之后仍需减少 CPU 总量。

历史长尾来自 r05 的 307 个签收日。001391 / 2024-12-30 单股 13,358.197 秒、全日 13,494.078 秒；其他重尾空等按每个历史日 `max(最慢股票秒－全日CPU秒/实测有效核数, 0)` 分层汇总，再按各层包体积比例外推。极端日从普通日代理中排除，不重算，也不把历史耗时称为当前代码实测。代理 CPU 回测 P95 绝对误差约 9.29%，不构成全期保证区间。[完整外推与来源](2026-10-27-szse-speed-gate-evidence/speed-baseline-r02-projection.json)和[复算程序](2026-10-27-szse-speed-gate-evidence/project_baseline_wall_clock.py)可从仓库根目录复算。

完整库存复核在 D r04 实测初次 4.975 秒、重查 4.210 秒，按每 50 日和末日累计 4,501 个日期复核，得到上述 5.264 小时。新对象身份清单已完成 Windows 38 项检查，覆盖全部文件、可选缺失、同大小替换、属主/类型变化、新执行状态及历史 v1 路径；服务器实测和三日候选对照待执行。通用 HEAD 工具的默认输出保持不变，沪市调用继续使用原模式。

单股性能剖析使用既有 `--diagnostic-stock 000001` 入口，仅作瓶颈定位：首次引擎构造约 10.05 秒，主要为冻结范围、运行包的重复注册哈希和验证；单股 `run_stock_day` 约 2.04 秒，其中共享构造约 0.97、评分约 0.64 秒。剖析含首次加载和采样开销，不将其外推成全日成本；普通单股的参数准备约 0.012 秒，暂不优先优化。[调用统计](2026-10-27-szse-speed-gate-evidence/profile-000001-r03.json)保留函数级依据。

## 存储与逐位参照

测速结果位于独立根 `/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/szse-z3-speed-20261027`，不写入 Z4 正式结果根，正式运行仍重算这些日期。当前持久包络 14 GiB、控制 64 MiB、热暂存 8 GiB。P75 审计明细约 1.70 GB、32 个组件；基线保留完整表供后续比较，候选完成逐位比较并持久保存通过凭证后，沿用正式订单释放和库存入口处理可重建载荷。

容量采用 Z2 终态保守材料账 438,388,839,695 字节与新账户摘要的较高者，再加 14 GiB、8 GB 待验收峰值和 20 GB 故障余量，计划峰值 481,421,225,231 字节，低于 500 GB。摘要没有扫描水位，不以摘要差额认定释放。原 B 收尾异常载荷计入本轮包络；没有删除 r05、参数来源、原 A 或其他任务材料。

参照输出、必要收据与计时保留到 Z4 执行配置确定，最迟 2026-11-09 复查。本任务全前缀 LIST 遇到服务端超时，实际留存量待核，容量继续按 14 GiB 包络保守预留；当前控制材料 17,485,232 字节、热目录 83,132,729 字节。最终留存量、测速累计活动耗时、完整比较结论及四项分发状态在终态更新。
