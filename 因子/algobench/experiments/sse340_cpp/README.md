# 沪市开盘五分钟 C++ 因子底座

独立入口接收一个沪市股票日和所属频道的 EQUITY_CLOCK。B1-1 提供 68 列辅助因子。B1-2d 加入 272 列主因子与四类逐单科学审计，输出沪市 v3 正式 340 列。实盘取数、全池调度和发布由后续阶段接入。

## 构建与调用

Linux 使用与已签沪深内核一致的 NumPy 2.4.6 PocketFFT、AVX-512 SVML 和 ILP64 OpenBLAS，构建时核对这些依赖的 SHA-256。F40 和 F42 小图使用冻结 SciPy 1.18.0 的 LSAP 源码。Arrow 使用 25.0.0 C++ 头文件和共享库，OpenSSL 负责冻结配置字节校验。把下列变量指向已冻结的依赖，再从本目录执行。

```bash
export ARROW_INCLUDE=/path/to/arrow/include
export ARROW_LIBRARY=/path/to/libarrow.so
export POCKETFFT_SOURCE=/path/to/pocketfft-33ae5dc
export SVML_SOURCE=/path/to/numpy-svml
export OPENBLAS_LIBRARY=/path/to/libscipy_openblas64_.so
export SCIPY_LSAP_SOURCE=/path/to/scipy-rectangular-lsap
bash build-linux.sh /path/to/build
env -i PATH=/nonexistent OPENBLAS_NUM_THREADS=1 LD_LIBRARY_PATH="$ARROW_LIBDIR:$OPENBLAS_LIBDIR" \
    /path/to/build/sse340_page_probe opening-auxiliary /path/to/runtime.json \
    < stock.shpages > stock.arrow
```

构建脚本对 `libsse340_page_core.so` 和 `sse340_page_probe` 分别运行 `ldd`。`ARROW_LIBDIR` 与 `OPENBLAS_LIBDIR` 分别指向 Arrow 和 OpenBLAS 共享库及其传递依赖所在目录。`opening-auxiliary` 和 `opening-audit` 要求正式 601 日 `runtime.json` 的原始字节 SHA-256 为 `36a3f59383eaabe00e088cc4eca9d50b7bc30ca1c1cbe1a29ff34d873b1dffb9`，并检查配置 schema 和 v3 范围。B1-1 的 68 列公式无需读取其拟合参数值。

Windows 本地合同构建使用 Arrow 24.0.0、同版本 PocketFFT、NumPy 2.4.6 的 Windows OpenBLAS 和 MSVC CRT 逐元素数学函数。该构建运行六种合同模式。编译与运行需要 AVX-512。

```powershell
cmake -S . -B D:/path/to/build -G 'Visual Studio 16 2019' -A x64 `
    -DSSE340_WINDOWS_CONTRACT_ONLY=ON -DSSE340_BUILD_CONTRACT_FIXTURE=ON `
    -DARROW_INCLUDE=D:/path/to/pyarrow/include -DARROW_LIBRARY=D:/path/to/pyarrow/arrow.lib `
    -DPOCKETFFT_SOURCE=D:/path/to/pocketfft-33ae5dc `
    -DSCIPY_LSAP_SOURCE=D:/path/to/scipy-rectangular-lsap `
    -DOPENBLAS_LIBRARY=D:/path/to/numpy.libs/libscipy_openblas64_-63c857e738469261263c764a36be9436.dll
cmake --build D:/path/to/build --config Release --parallel 4
```

`sse340_contract_fixture.exe EXISTING_DIR` 写出六个可重复生成的合成股票日。`sse340_page_probe.exe contract-audit` 从二进制 stdin 读一股，向 stdout 写 Arrow IPC。Windows 运行所需 PATH 目录为二进制、Arrow C++ DLL、Arrow 依赖 DLL、OpenBLAS DLL 和系统目录。

## SHPAGES1

- 头部依次是 8 字节 `SHPAGES1`、6 字节证券代码 和 int64 交易所裸时间午夜纳秒值。整数均为小端。随后是 order、trade、cancel 三段，各段包含 int64 字节长度和对应 Arrow IPC stream，允许多批次。
- 三表共同字段为 `seq:i64`、`channel_no:i32`、`code:utf8`、`qty:i64`、`data_time:timestamp[ns]`、`side:utf8`。order 另有 `order_id:i64`、`ord_type:utf8`、`price:f64`，trade 另有 `bid_id:i64`、`ask_id:i64`、`price:f64`，cancel 另有 `order_id:i64`。价格按 10,000 倍及最近偶数舍入。保留当日开盘前上下文，09:35 起只读取日期时间用于截窗。
- 第四段是同样长度前缀的频道时钟 IPC。全频道形式按原序号给出 `seq:i64`、`birth:bool`、`residual:bool`。股票切片形式在这三列后追加 `observed_rank:i64`、`births_through:i64`、`residuals_through:i64`，每条去重后的源消息一行。rank 从 1 开始，两个累计计数含本行与其他频道内股票的贡献。
- 时钟 schema metadata 要有 `clock=sse-reconstructed-seq-equity-v1`、`day_ns`、`cutoff_ns`、`channel_no`、`source_sha256` 和 `phase`。上游交付已核验的源身份及阶段准入（`missing`、`continuous` 或 `excluded`）。本入口校验股票、日期、频道、截止点、序号覆盖及出生和余单标记，回显源 SHA-256。仅合同模式可省略第四段，此时以本股为频道全部股票建钟。
- 每次调用最多接收 256 MiB，三表累计最多 200 万行，全频道时钟最多 1,600 万行。事件按原序号稳定归并，重复的规范源记录保留一条，冲突、逆序时间、账本或时钟错误终止当前股票。

输出为两列 Arrow stream，`section:utf8` 与 `ipc:large_binary`。其各行 payload 是可独立读取的 Arrow stream。`factors` 顺序按正式 v3 范围中的 68 个辅助因子，另有 `cancel_buy`、`cancel_sell`、`depth`、`audits`。审计模式还输出 `clock`、`orders`、`events`、`prestate`、`poststate`、`lifecycle`、`children`。因子未知值使用 IEEE NaN，状态数量未知值用 int64 最小值，缺失位置和序号用 `-1`，缺失报价档用 `0`。C ABI 的 `sse340_page_run` 借用输入到函数返回，结果由 `sse340_page_release` 释放。

## 本地验收与待签收样本

- Debian 12 WSL、GCC 12.2、Arrow 25.0.0 通过独立 Release 构建。`ldd` 检查共享库和 CLI 的传递依赖，未发现 `libpython` 或缺库。`PATH=/nonexistent` 下，6 个合同审计、12 个带正式参数包的全频道及紧凑时钟审计、6 个正式辅助因子调用均成功。正式入口拒绝参数包摘要不符与缺少频道时钟的请求。
- 同平台冻结参考对账使用 `stock_event_stream`、`reconstruct_eligible`、`build_public_input`、`score_public_depth` 和 `compute_phase_from_lifecycle`。Linux 六组夹具的 408 个 binary64 因子位置（含 NaN 和零的位型）逐位一致。每组还核对时钟映射、9 个公开事件字段、13 个订单事实字段、16 个生命周期字段及前后态各 39 个字段，涵盖两侧前五档和总量。Linux 全频道、紧凑时钟与合同入口的 17,004 个审计单元格一致。
- Windows MSVC 19.29 的合同构建也在移除 Python 的 PATH 下独立运行。`dumpbin /dependents` 检查 CLI、共享库及 Arrow 和 OpenBLAS 依赖，未发现 Python DLL。与 Windows 同平台参考的 408 个因子位置逐位一致。直接比较 Windows CRT 与 Linux 冻结 SVML 的输出时有 16 个因子位置位型不同，正式 Linux 验收使用同平台参考。
- 缺阶段码且余单跟在未耗尽成交之后时，Linux 与冻结参考均排除该股。显式标记为连续竞价时，仍拒绝这组无效输入。夹具生成器覆盖同刻及跨时刻余单、无余单、单侧无撤单、重复输入和 09:35 排除。
- 合成夹具每股 21–25 条源消息。Linux 单线程热进程中，计时从解码结束开始，连续调用回放、深度和撤单相位 1,010 次，每股平均 30–54 微秒。此读数不含启动、Arrow 和冻结配置读回。真实 2024-10-29 的 `600000`、`601318`、`601069`、`600580`、`600520`、`600839` 原始三表留在公司侧，仍待服务器按真实频道时钟逐股签收 68 列、公开订单事实、盘口前后态和生命周期，并测单股耗时。

## B1-2a 可复用入口

`decode_page` 返回 `StockPage`。调用方先检查 `phase_excluded`，再将 `source`、`clock`、`window`、`phase_present` 交给 `replay_opening`，并传入 `capture_states=true`。返回值 `OpeningReplay` 拥有连续数组，`excluded` 标记回放时识别到的排除条件。以 `events[event_pos]` 联结公开事件和逐腿前后态。公开成交主动方向保存在 `vendor_side`，成交价格和订单公开参考价分别在状态的 `action_price`、`reference_price`。盘口每侧保留前五档及总量，逻辑单首笔初始成交前有合成提交，原生余单从公开事件轴移除。最后一次初始成交的后态承接余单入簿后的盘口。生命周期 `child_begin:child_end` 直接索引连续子事件，包括每笔扣减前后余额和对应腿。调用方可用此接口继续实现市场冲击、窗口状态、撤单生命周期及激进簇。

函数级复用与边界

- 源序号排序和合同样本建钟直接调用 `sse_event_order`、`sse_clock_strict_sequence`、`sse_clock_support_v1`。阶段码语义沿用 `sse_phase_status.cpp`，已筛好的阶段状态经时钟 metadata 输入。
- 回放及队列复用 `sse_order_ledger_v3`、`sse_fifo_prestate`、`sse_public_level_before`。C++ 股票适配层按 `sse_public_adapter.py` 与 `sse_visible_input.py` 组装事实、盘口及生命周期。只有审计和后续需消费前后态的路径抓取五档快照。
- 深度复用原生 `sse_public_depth_rows` 及深市的 NumPy 数学归约，按沪市识别掩码重新实现 20 列归约。`opening_cancel_phase_reduce_v1` 直接编译已有深市实现，沪市仅组装订单年龄、连续 owner 轴及两侧登记表。
- 股票账本依赖消息因果顺序，单股核心串行。时钟切片避免每股再次扫描整条频道，后续全池入口可在账户预算内按股票并发。常规辅助入口略过审计明细序列化。
- 缺阶段码时，沿用参考路径的开盘后交叉盘口检查，并根据原生账本首次失败位置识别未耗尽成交紧接同单余单的停牌证据。

## B1-2a 合同复验

`contract-stage2a` 在 B1-1 结果后追加 `stage2a_factors`、`window_states` 和 `stage2a_counts`。`contract-stage2a-audit` 进一步输出固定秒网格和收益序列、逐单分数、成对冲击、BBO 变动、21 个模板的触发记录、28 个订单上下文和目的市场证据。两种入口均从二进制 stdin 读一个 SHPAGES1，向 stdout 写 Arrow IPC。

F02–F07 含 F04 的 1 秒和 3 秒两档。因子表按 `F02, F03, F04_1s, F04_3s, F05, F06, F07, F26, F27` 排序，每项先买后卖，分母为全窗口合格订单数。逐单分数和窗口状态用独立掩码表达观测性，未观测分数和状态写正零。路径保留原始浮点缺失位置。两个新合同模式采用可复现的合成参数，正式入口仍校验原有 601 日参数包的 SHA-256，正式逐股评分由调用方传入同一冻结包解析出的尺度。

构建时启用 `SSE340_BUILD_CONTRACT_FIXTURE` 后可运行以下回归。Windows 先按上文配置 DLL 搜索路径并运行 `where.exe python python3 py`，预期找不到三个可执行文件。Linux 追加上文的动态库目录。

```powershell
ctest --test-dir .local-build/msvc -C Release --output-on-failure
```

```bash
env -i PATH=/nonexistent LD_LIBRARY_PATH="$ARROW_LIBDIR:$OPENBLAS_LIBDIR" \
    /usr/bin/ctest --test-dir .local-build/linux --output-on-failure
```

回归生成六组原有夹具及两组高覆盖夹具，后两组覆盖密集盘口、买卖双侧激进簇、09:35 排除及严格的 3.11 秒观察期限。每个平台运行八组夹具的四种合同模式，并核对完整审计 IPC 的 SHA-256。两平台分别使用 MSVC CRT 和 Linux 冻结 SVML 的基准。

在 Windows MSVC x64 Release 与 Debian 12 WSL GCC x64 Release 上，分别使用各自平台的冻结 Python 实现从原始夹具重建公开输入。逐平台对比 470,422 个单元格，全部通过，包括 13,752 个 F02–F07/F26–F27 数值、掩码及计数单元，14,680 个窗口状态和网格单元，63,316 个冲击单元，8,974 个 BBO 单元，318,444 个模板单元，40,992 个上下文单元，10,248 个目的市场单元和 16 个激进簇计数单元。浮点按 binary64 位型比较。Windows 原有六组 `contract-audit` 输出与 B1-1 存档逐字节一致。Windows 导入表和 Linux 传递依赖未发现 Python 运行库，Linux 依赖全部解析。

## B1-2b 接口交接

1. `replay_opening(..., capture_states=true)` 每股运行一次。用 `prepare_opening_prestate(replay, window)` 构建借用回放的视图，保持回放存活且不再修改。 `opening_event_states` 按公开事件顺序返回每个事件的首腿，`opening_submit_states` 和 `opening_marketable_orders` 与 `replay.lifecycle` 同轴。跨模块传入同一个视图。
2. `visit_opening_impacts` 依次发出买侧和卖侧冲击，`OpeningImpact::values` 与审计列顺序一致。冲击用当前与下一公开事件的前态，窗口网格和撤单价格终点使用实际后态。冲击的成交触发 ID 保持买腿、卖腿顺序，模板按冻结字典顺序使用卖腿、买腿。
3. `visit_opening_template_events` 返回与 `RESPONSE_TEMPLATE_SPECS` 同序的 0 基槽位、响应方向、动作 profile 和触发证据。按时间及映射序号索引同一方向和槽位的事件后，可直接交给 `response_pruning::causal_window_v1`，并用严格序号边界排除自触发。 `opening_bbo_moves` 提供单侧变价及冻结 F42 强度。
4. `opening_cancel_lifecycle_factors` 与 `opening_aggressive_factors` 的 `OpeningOrderScoreSink` 都按公开生命周期提交顺序回调。撤单槽位为 F02 至 F07（F04 先 1 秒后 3 秒），激进槽位为 F26、F27。原生成交方向由 `vendor_side` 恢复用于盘口状态。激进簇沿用公开生命周期的主动腿判定，检查逻辑提交价格、对手 BBO 和订单相关事件相邻性，并使用公开提交量。簇末时间严格早于 09:35 减 3.11 秒才可观测。
5. `build_opening_order_contexts` 返回与 `ORDER_CONTEXT_IDS_V2` 同序的 28 个值及掩码。`build_opening_order_market` 还接受按生命周期顺序排列的 `(order_id, action_time)`，输出三个提交前流动性窗、撤出冲击、方向、撤单影响及恢复证据。`opening_window_states` 返回 11 个 `opening_window_state_ids` 对应的值和掩码，可选返回 300 个秒网格点与 299 个收益位置。

本地工作限于合成回放及合同对账。2024-10-29 的六股真实行情、正式 601 日参数下的真实逐股签收和耗时，仍需公司侧按真实频道时钟执行。构建、依赖和本地证据集中保存在当前工作树的 `.local-build/`，待合入后与工作树一并回收。

## B1-2b 合同与接口

`contract-stage2b` 在 Stage 2a 汇总合同后追加 `stage2b_factors` 和 `stage2b_counts`。`contract-stage2b-audit` 追加逐单分数和观测掩码、完整候选、重报和冲击 local-best 赢家、链前驱以及模板赢家。仍使用同一 SHPAGES1 输入和 Arrow IPC 输出。原有两种正式模式与四种合同模式沿用各自的输出顺序。用 `sse340_contract_fixture EXISTING_DIR --stage2b` 生成八组既有夹具及第九组合成行情。第九组覆盖多档报价脉冲、纯成交替代、双侧冲击、FIFO 改善、价格节约后成交、连续链及同分。

因子顺序由三个头文件中的槽位常量定义。重报为 F10 的三种顺序、F11–F15、F16 的四种分解及 F19。F17、F18 不在沪市冻结 340 列范围内。链为 F28–F38、F51，冲击响应为 F43–F47，其中 F45 窄化与展宽各一槽。模板按冻结注册表顺序输出 21 槽。汇总每槽先买后卖，分母取全窗合格订单数。审计的未观测逐单分数写正零，独立掩码记录可观测性。候选中的 NaN 表示该价格通道字段缺失，序号缺失用 `-1`。模板赢家包括动作、触发订单、映射序号、时间、profile、质量、强度和分数，回调也保留触发前后报价以及动作的分项强度。

合同夹具使用固定合成尺度。正式调用方应按因子绑定冻结 601 日运行包中相应的参数、视窗与作用模式。同一参数签名可共用候选准备、匹配结果及冲击索引。冻结包身份仍由原有生产入口校验。

### B1-2c 接口交接

- 每股调用一次 `replay_opening(..., capture_states=true)` 和 `prepare_opening_prestate`。保持回放和前态对象存活且不可变。`prepare_opening_candidate_stock` 以生命周期顺序保存订单的稠密 slot、公开订单事实、提交前态及撤退事件，借用同一回放。撤退的 owner 是订单 slot，sequence 是映射序号，remaining 是本次撤退前的数量。
- F40 可从 `OpeningReplay::orders` 识别公开初始成交与显示余量，从 `opening_event_states` 读取每条公开事件的前态，从 `OpeningReplay::children` 读取逐腿扣减。生命周期的 `submit_pos` 和各子事件位置指向完整公开事件轴，`opening_event_states` 只覆盖观察窗，遍历时用 `ActionState::event_pos` 联结。
- BBO F42 用 `opening_bbo_moves` 取得映射序号、时间、前态双边报价、变价侧和冻结强度，用 `visit_opening_candidates` 取得撤退/替代 slot、因果距离、价格通道和数量距离。候选按撤退分组流式回调，调用方可以按 BBO 的联合归属规则保留相应的边。经典 F43–F47 与 21 个模板的归属已在本阶段实现。
- 链调用先用 `match_opening_candidates` 产生每次撤退的局部赢家，再把它和 `prepare_opening_response_index` 的结果传给 `complete_opening_chain_links`，最后交给 `opening_chain_factors`。后续逐单审计直接消费 `OpeningOrderScoreSink`、`OpeningImpactEvidenceSink` 和 `TemplateEvidenceSink`，可按订单 ID 和映射序号联结公开轴。

### 函数级复用与本地验收边界

- 候选与链沿用 B1-1/B1-2a 的公开生命周期和前态。模板复用 `visit_opening_template_events`，冲击复用 `visit_opening_impacts`，均保留映射序号及触发订单。查窗直接调用公共 `causal_window_v1`。长的冲击窗按规则惰性构建公共 `ExclusionIndexV1`，以未触发事件的最大强度和窗末衰减作上界，保留精确评分和同分归约。
- 重报和经典冲击只保留当前撤退的各槽赢家，F16 四槽共享同一条先匹配的边。模板每次归约一个订单的动作，不建立订单与触发事件的笛卡尔表。链复用 `opening_math.hpp` 中的补偿求和、NumPy 配对求和与冻结 SVML，F51 直接链接 `factor_active_revision_ring`。单股合成合同用串行回放，真实股票间调度由上层消费方负责。
- MSVC 19.29 x64 Release 和 Debian 12 WSL GCC 12.2 x64 Release 均在无 Python 的 PATH 下通过两项 CTest。每个平台运行既有回归的 32 次调用，以及九组夹具的新合同和审计共 18 次调用。Windows PE 导入表和 Linux `ldd` 均未发现 Python 运行库，Linux 的传递依赖全部解析。
- 独立构建基线 `7fd0e1342`，逐平台对照四种既有合同模式的 36 个完整 IPC。Linux 另用冻结 601 日运行包和九组夹具的全频道及紧凑时钟，核对 `opening-auxiliary`、`opening-audit` 共 36 个完整 IPC。对照均逐字节一致。
- 九组夹具每个平台与同平台冻结 Python 参考对照 348,712 个单元格，差异为 0，浮点按 binary64 比较。覆盖 1,641 个准入候选、784 条链边、204 个连通分量、163 条有效路径和 623 条模板赢家。长窗口夹具含 1,118 个准入候选，52 个槽均有正分数，21 个模板均产生赢家。重报同分样例按映射序号选替代单，模板同分样例按旧订单 ID 选赢家。
- 公司侧仍需对真实 2024-10-29 六股的顺序、候选、模板赢家、正式参数结果和端到端耗时签收。本地构建、原始对账日志和夹具保留在 `.local-build/`，由总指挥官合入后随工作树回收。

## B1-2c 合同与 B1-2d 接口

每股共用 `OpeningReplay`、`OpeningPrestate` 和 `OpeningCandidateStock`。调用期间保持它们存活且不可变。两类匹配只从当前股票的公开事件、盘口前态和生命周期取输入。

- **F40**。先用 `opening_f40_episodes` 提取被动成交片段。沪市 v3 以 `PublicOrder::has_add()` 筛选显示订单，以公开总量计算补单比率，并用映射序号、逐腿相邻性和提交时对手报价判断主动腿。同一订单、价格的相邻被动成交按冻结墙钟及事件门限合并。`match_f40_opening` 返回买卖侧各自的合格和过罚边计数、组件统计及按 `episode_end_seq`、`replacement_submit_seq`、替代订单 ID 排列的入选边。`score_f40_opening` 将简单路径的分数及观测位赋回订单，返回 `f40_iceberg_c`。没有入选路径的订单用自身提交时间判定观测。
- **F42**。把 `opening_bbo_moves` 的结果和共享候选交给 `opening_bbo_matches`。槽 0 是 `f42_bq_own_c`，槽 1 是 `f42_bq_opp_c`。F42 按生产 collector 使用 `-expm1(-|Δquote|/spread)`，沿用 B1-2a 的报价方向、时刻及映射序号。配对使用剩余量筛选和无价格项分数。`OpeningBboOptions::active_pure` 控制纯成交替代的 `act` 追赶语义，默认 `false` 对应 `px`。每槽分别返回买卖侧保留边数、入选边、逐单回调及因子汇总。入选边先买后卖，每侧按报价时刻、映射序号、替代单时刻、替代单序号和匹配列序排列。
- **`opening_scored_orders`**。按冻结包填入 F40 片段与匹配门限、`lambda40`、`theta40_L`，以及各 F42 槽的配对、冲击尺度、`lambda42` 和作用模式。两者均用 `OpeningOrderScoreSink(order_id, slot, score, observed)`。未观测输出正零和独立观测位。方向分子按生命周期订单序归约，分母取合格订单数，分母为零时因子为 NaN。两类匹配应与 B1-2a、B1-2b 的输出一同进入冻结清单的 272 列。
- **`opening_attribution`**。从 `F40Matching::selected` 读取 `F40Match::episode`、`replacement` 和 `weight`。片段下标是 `episode_id`，`episodes[episode].order_slot` 对应 `source_order_id`，片段和替代单生命周期分别提供 `episode_end_seq`、`replacement_submit_seq`。用这些标识、原始 `W` 和上述顺序组装 `f40_matching_edges`。其余三类摘要使用 `raw_consensus_orders`、`f63_scale_comparison` 和 `response_template_winners`。四类摘要的列级规范化和 SHA-256 由 B1-2d 负责。F42 的 `OpeningBboMatch` 则可用 `move`、`retreat`、`replacement` 回查报价、旧单、新单及双端动作时序。

### 复用与资源

- F40 用公共 `pair_f40_finite_linear_features` 和冻结 SVML 批量处理候选，再用 `f40_assignment::CsrBuilderV1`、`Csr::select_unique_row_maxima` 和 `solve_v1`。每侧活跃行列均至多 256 时使用整侧稠密 LSAP，分量拆开后至多 128 的小图同样用冻结 LSAP。较大的分量沿用公共 CSR、倒序证书、并行定价补边和原顺序精确回退。
- F42 与 `visit_opening_candidates` 共用单个候选筛选实现。`linear_windows_v1` 建动作报价窗口，按旧单寿命和先于动作的映射序号裁剪。非单调序号逐项验证。`OpeningBboWindow` 在实际窗口上检查 `IncumbentTile` 和 `defeats_window_v1` 的严格上界，只有已占满且上界低于已保留分数的报价才可跳过，同分继续比较动作时间、动作序号及旧单 ID。匹配图复用 `component_csr_v1`、冻结小图 LSAP 和公共 packed 稀疏指派。
- `graph_budget_bytes` 给出单次调用的图预算。F40 两侧共用一份预算，覆盖分页构图、紧凑 CSR 和求解缓冲。F42 用替代订单分片，各分片持有不重叠的边，覆盖哈希槽、下界、汇总图和求解缓冲。预算不足抛 `std::length_error`。上层须在派发股票或重叠 F40/F42 时预留各自预算。传同一 `OpeningWorkerSlots` 即 `std::counting_semaphore<16>` 时，调用线程计入 16 核预算，其余工位由调度器提供。各计算段结束后归还相应工位。缺少空闲工位时沿用串行结果。

### 合同入口

`sse340_contract_fixture EXISTING_DIR --stage2c` 生成十组夹具。`contract-stage2c` 在旧汇总合同后追加 `stage2c_factors` 与 `stage2c_counts`。`contract-stage2c-audit` 另提供 `stage2c_order_scores`、`opening_f40_episodes`、`opening_f40_candidates`、`opening_f40_matching`、`opening_bbo_retained`、`opening_bbo_matching`。审计的候选边展示会产生额外内存开销。`contract-stage2c-audit-parallel` 用同一输入开启借核，输出结构和内容与串行审计相同。Linux 两种旧正式入口继续使用冻结包身份，只输出原有区段。

Windows MSVC x64 Release 通过 `sse340_stage2c_compile` 编译三个适配源，旧合同继续可运行。公共 `pair_engine.cpp` 依赖 GNU `__int128`，Stage 2c 的完整链接和合同运行使用 Debian 12 WSL GCC 12.2。

### 本地验收

- Linux 十组夹具与同平台冻结 Python 源码核对 **308,448 个字段，0 差异**，其中 36,711 个为 binary64 位型。覆盖 594 个 F40 片段、9,251 条过罚边、530 条入选边、17,364 条 `px` BBO 保留边、161 条入选边、8,691 条逐单分数及观测记录，以及 60 个方向因子结果。Python 参考运行在 NumPy 2.4.6、SciPy 1.17.1、Pandas 2.3.3 和 Arrow 25.0.0，C++ 小图链接冻结 SciPy 1.18.0 LSAP 源码。
- 压力测试覆盖同侧多分量稀疏图及 2,097,152 条边的双侧稠密输入。F40 单侧最多借到 7 个额外工位。新增 `600704` 夹具的两类 F42 共保留 16,956 条边，扫描最多使用 10 个工位。另验证本侧、对侧在等分时的旧单 ID 决胜，以及预算不足和正常完成时的工位归还。十组串行与借核审计的完整 IPC 逐字节一致。
- Linux `env -i PATH=/nonexistent` 下运行三项 CTest，`ldd` 无 `libpython` 或缺库。九组夹具的六种既有合同模式共 54 份 IPC，与独立编译的 `a8dbc8dcc` 逐字节相同。将九组夹具分别补入全频道与紧凑时钟，使用正式 601 日参数包调用 `opening-auxiliary`、`opening-audit`，共 36 份完整 IPC 与 B1-2b 签名相同。Windows 两项既有 CTest 在无 Python 的 PATH 下通过，`dumpbin /dependents` 未发现 Python DLL。
- 以上是 B1-2c 独立匹配合同的验收。正式 v3 范围使用公开订单 v5 定义，F40 片段与替代轴均包含合格的纯成交单，分别使用公开价格。B1-2d 的全量验收见下节。

## B1-2d 正式单股入口

```bash
SSE340_BUILD_CONTRACT_FIXTURE=ON bash build-linux.sh "$BUILD"
env -i PATH=/nonexistent OPENBLAS_NUM_THREADS=1 LD_LIBRARY_PATH="$ARROW_LIBDIR:$OPENBLAS_LIBDIR" \
  "$BUILD/sse340_page_probe" opening-full "$RUNTIME" < "$STOCK.shpages" > "$STOCK.arrow"
env -i PATH=/nonexistent LD_LIBRARY_PATH="$ARROW_LIBDIR:$OPENBLAS_LIBDIR" \
  /usr/bin/ctest --test-dir "$BUILD" --output-on-failure
```

- `opening-full` 输出 `old`、`cancel_buy`、`cancel_sell`、`depth` 和 `factors`。合并顺序为正式沪市 v3 清单，68 列辅助源位于第 256 个和第 257 个 `old` 字段之间。另有 `proxies`、`order_maxima`、`matching`、`audits`、`order_audit_fingerprints` 和 `order_audit_summary`。带 `-audit` 的入口输出四张逐单明细，`opening-full-audit-parallel` 为独立验证借核结果的入口。被排除的股票返回完整 340 列 NaN 和 `excluded` 状态。
- `OpeningRuntime::resolve` 按原始 SHA-256 校验 601 日包，读取六核、优先级、链门限、F40、F42、窗口波动率和恢复尺度。F85 先按证券代码和日期选生效元数据，再按冻结层级和样本支持取深度尺度。正式包未覆盖的证券代码会被拒绝。21 个模板共用该包核尺度及注册表的固定谓词。3.11 秒用于候选搜索与模板因果窗，`scale_mid` 的评分可观测期限由冻结墙钟尺度和 0.01 核下限决定。F26、F27 保持 3.11 秒的专用删失规则。
- `opening_scored_orders` 用一次回放的 `prepare_opening_prestate` 和 `prepare_opening_candidate_stock` 联结撤单、激进簇、重报、链、冲击及模板。链和目的因子的撤退证据共用局部赢家。F40、F42 复用现有图预算、精确指派和工位租借。方向归约与目的因子分别保留其冻结求和顺序。审计通过 `opening_mechanisms` 的 57 个沪市共识成员和同一逐单结果生成。
- `opening_attribution` 构建 `raw_consensus_orders`、`f63_scale_comparison`、`response_template_winners`、`f40_matching_edges`。保留列序、缺失和浮点位型，模板赢家以注册表和生命周期次序排列。用 OpenSSL 3 的 SHA-256 计算各表逻辑指纹、汇总证据及与 `verify_in_memory_order_audits` 对应的 `content_sha256`。

### 本地复验

`stage2d_expected.json` 固定同平台 `FormalFactorEngine` 的二进制列摘要、四张逐单表的行数和逻辑指纹、整份科学验签摘要以及配对、F40、F42 和激进簇的共同遥测。对照环境为 Debian 12 WSL、GCC 12.2 x64 Release、Arrow 25.0.0，参考环境使用 Python 3.13、NumPy 2.4.6、Pandas 3.0.3 和 SciPy 1.18.0。参考端从三表独立建钟、重放并评分。冻结包内两个原件恢复后分别按原始 SHA-256 校验，再交给参考端读取。

十组夹具中，原 `600701` 的同一批合成事件用冻包覆盖的 `600706` 标识进入正式路径。旧合同仍使用 `600701`。另有一条显式阶段排除测试，检查 340 个缺失位型和排除状态。

Linux 在 `env -i PATH=/nonexistent` 下通过 4 项 CTest。十组共核对 3,400 个合并因子、3,400 个源因子、1,420 个代理值、18,674 条审计记录、40 个表指纹、10 个 `content_sha256` 和 150 个共有遥测值，差异为 0。十组全频道、紧凑时钟及串行、借核输出逐字节相同。独立构建 `d0901e1b2` 后回放 90 份旧合同 IPC 与 40 份旧正式 IPC，全部逐字节相同。

Linux `ldd` 核心库与 CLI 的依赖全部解析，均无 `libpython`。MSVC 19.29 x64 Release 的既有两项合同在无 Python 的 PATH 下通过，`dumpbin /dependents` 未发现 Python DLL。Linux 完整评分入口使用带 GNU `__int128` 的共享 `pair_engine.cpp`。Windows 完整链接仍限于既有合同，B1-2c 适配器另作编译检查。

### B1-3-M1 交接

1. 在 `page_stock_stream` 中每个进程加载一次 `OpeningRuntime`，将其共享给各工位。调用 `opening_full_page(input, runtime, resources, detailed)`，其中 `input` 是带认证频道时钟的 SHPAGES1 Arrow 缓冲。此接口返回与单股 CLI 同构的 Arrow 封包，适合已有流式帧协议。四来源消费字段分别为 `old`、`cancel_buy`、`cancel_sell`、`depth`。
2. 默认 `OpeningScoreResources::graph_budget_bytes` 为 512 MiB。F40 与 F42 在同一股内依次归还构图内存。派发前还应单独计入单股输入、回放和前后态、逐单分数、Arrow 编码与审计等驻留量。SHPAGES1 单股输入上限为 256 MiB，三表累计上限为 200 万行。512 MiB 图预算由调用方按实际准入证据调配，超预算抛出 `std::length_error`。
3. 评分线程本身计入账户 16 核。将全局可用空闲工位传给 `OpeningScoreResources::idle_slots`，管理外层股票、内层 F40/F42 和其他原生线程的总预算。无空闲工位时同一路径按串行归约。生产准入仍以 16 核、100 GiB guard 和零 swap 为边界，重股按图规模计量。
4. 公司侧签收使用 2024-10-29 的 `600000 601318 601069 600580 600520 600839`，由正式研究网关与当天已签收的频道时钟为两端供给同一批输入。命令在合入版本、服务器同步及 guard 获准后执行。

```bash
PY=/usr/bin/python3.14
"$PY" scripts/run_guarded.py --name sse340-b1-3-m1-p75-six --cpu-quota 1600% \
  --memory-max 100G --memory-swap-max 0 --manifest-out "$P75_CONTROL/guard.json" -- \
  "$PY" scripts/run_sse_public340_factor_production.py stock --date 2024-10-29 \
  --code 600000 --code 601318 --code 601069 --code 600580 --code 600520 --code 600839 \
  --expected-revision "$(git rev-parse HEAD)" --attempt b1-3-m1-p75-six \
  --stock-mode compare --clock-root "$SIGNED_CLOCK_ROOT" \
  --control "$P75_CONTROL" --hot "$P75_HOT" --output "$P75_OUTPUT"

for code in 600000 601318 601069 600580 600520 600839; do
  env -i PATH=/nonexistent OPENBLAS_NUM_THREADS=1 LD_LIBRARY_PATH="$ARROW_LIBDIR:$OPENBLAS_LIBDIR" \
    "$BUILD/sse340_page_probe" opening-full-audit "$RUNTIME" \
    < "$P75_INPUT/$code.shpages" > "$P75_HOT/$code.arrow"
  "$BUILD/sse340_stage2d_contract_check" "$P75_HOT/$code.arrow" "$P75_EXPECTED_JSON" "$code" detailed
done
```

`B1-3-M1` 将同批读数封装为 `$P75_INPUT`，由冻结参考结果按 `stage2d_expected.json` 同结构生成 `$P75_EXPECTED_JSON`。因子摘要按列写入 UTF-8 列名、NUL 和小端 binary64。六股签收后再按 PLAN 执行 2,266 股冷读、四来源发布及回读，分别记录普通股核秒、全池核秒、真实峰值及墙钟。

本轮保留编译、10 组参考输出、库依赖及 CTest 日志在当前 worktree 的 `.local-build/`。源码和独立对照摘要随本分支提交。临时文件由总指挥官合入后随工作树回收，本轮释放 0 字节。真实行情的逐股与全池验收交由 B1-3-M1。
