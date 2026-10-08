# 2026-09-22 沪市因子扩展：行情语义、回放改造与验收方案

本报告是实施前研究。已核对 `wenjie` 当前源码、数据库字段和四个股票日的截止前事件；未修改生产源码，未运行因子面板、定标或全历史回放。方案中的字段、模块和验收项均为建议，不能视为已经实现。

**判断：可以共享因子的数学计算，但必须先让输入具有相同含义。沪市的盘口可重建，不等于原始委托的数量、类型、提交时刻和提交前状态都可恢复。** 因此应建设“按行情版本解释事件的适配器 + 共用盘口状态机 + 分项可观察的生命周期”，再逐列确认三套因子是否满足复用条件。只改 `OrderBook` 或启用 `strict=False`，会产出看似完整、实际统计对象不同的因子。

## 1. 本次证据范围

### 1.1 源码与数据库

- 服务器：`/home/wenjie/src/sirui-quant-research/`。
- 实查 revision：`0cedf22d5d531d6ac3e88e87966d6afae1429c0b`；检查时服务器 `git status --short` 为空。
- 本地仓库 HEAD 相同。现有未提交修改主要属于机器学习研究，本次保留；列入哈希清单的九个核心文件均没有本地差异。
- 数据源：Doris `l2.order`、`l2.trade`、`l2.cancel`。`l2.tick` 是 A/T/D 规范化事件表，不能因其名为 tick 就把它当成未经裁剪的交易所合并行情。
- 实查 schema：`seq`、`order_id` 是不同列；存在 `received_time`；`trade.side` 的注释为主动方向；`order.ord_type` 是供应商类型编码。上述四表均未见沪市 A 记录的已成交数量字段，也未见完整的 S 产品状态事件。
- `l2.ingest_manifest` 中 `2026-06-30/sh` 的 A/T/D 分片均为 `loaded`，来源路径为 `mydisk2/rql2_tick_l2/date=2026-06-30/event={A,T,D}/tick_sh_20260630_{A,T,D}.parquet`。这只能定位现有分片，不能证明上游原始归档还保留了协议全部字段。

汇总诊断和复核脚本位于同目录的 [2026-09-22-sse-replay-evidence](2026-09-22-sse-replay-evidence/)。原始事件仅在服务器进程内存中使用，未保存逐笔原始行。抽查遵循现有 `QueryPlan` 和 Doris 网关，每个日期、每张表只作一次限定股票池和截止时间的查询。

### 1.2 真实事件抽查

全部查询包含当日盘前上下文，排除 `data_time >= 09:35:00`。因此下表不是严格只统计 09:30–09:35 的成交，也不能据此推断全天覆盖。

| 股票 / 日期 | A 记录数 | T 记录数 | 成交主动侧引用截至截止仍无 A 的条数¹ | T 先于对应 A 的条数² | 存在先前成交的 A 订单数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 600000 / 2024-01-02 | 2,983 | 1,027 | 884 | 28 | 8 |
| 600000 / 2026-06-30 | 4,814 | 1,655 | 1,381 | 156 | 24 |
| 688981 / 2026-06-30 | 26,276 | 17,140 | 15,193 | 964 | 298 |
| 000001 / 2026-06-30 | 11,302 | 3,240 | 0 | 0 | 0 |

¹ 按买卖引用分别统计后相加；本次沪市缺买引用均对应供应商 B，缺卖引用均对应供应商 S。它是截止前的引用诊断，不是“原始订单完全成交”的证明，也不是缺失订单数。

² 对应 A 在截止前存在，但成交 `seq` 小于 A 的 `seq`。同一订单可以贡献多条成交。

四个股票日均未发现重复事件键、重复 A 订单号、序号顺序下的时间倒退、撤单缺失引用或撤单时间早于其 A。三个沪市样本 `ord_type` 全为 L，深市有 L/M/U。四个样本时间值均落在 10ms 网格。这些结论只覆盖所查前缀，不能上升为全市场约束。

沪市三组样本分别有 1、3、15 条撤单指向“先成交后出现 A”的订单。这说明残量委托与撤单时延之间的语义问题确实会进入当前 cancel-phase 输入，不只是极端构造例子。

## 2. 必须分开的四件事

| 对象 | 回答的问题 | 不能自动推出的结论 |
| --- | --- | --- |
| 交易规则 | 什么申报可进入撮合、怎样成交和撤销 | 公共行情逐条披露了全部申报属性 |
| 交易所行情协议 | 什么消息、按什么顺序发布、字段什么意思 | 供应商已完整保留这些字段 |
| 当前数据库 | 实际可以读到哪些字段和事件 | 缺字段可用别的数值无损替代 |
| 因子数学合同 | 使用的是提交量、剩余量、提交前盘口还是成交前盘口 | 同一段公式接入任意一种量都还是同一个因子 |

项目历史快照材料已经记录过沪市样本对账。这是已有基础，可以复用其工具和样本线索。但 `snapshot/validate.py` 的一种模式只检验“同一累计成交量下，某个事件位置出现过相同五档”。同一累计成交量之间仍可发生多次挂撤单；这种匹配不能单独证明事件时刻、逐单前态、队列位置或生命周期正确。本次未重跑历史快照结果，不能把旧文档中的 100% 当作当前全部因子的验收结论。

## 3. 沪深行情差异如何影响回放

官方依据及版本细节见配套[官方协议证据](2026-09-22-sse-szse-official-evidence.md)。下表主要依据 [SSE 2.0.10 第20—22页](https://www.sseinfo.com/services/assortment/document/interface/c/10759998/files/f3ca62e905764efaa3983a7c20d9e1d9.pdf)和[深交所 STEP 1.16 第27—31页](https://www.szse.cn/marketServices/technicalservice/interface/P020240531618144293021.pdf)。具体字段按消息类型和有效版本解释。

| 方面 | 深市路径 | 沪市路径 | 本项目的要求 |
| --- | --- | --- | --- |
| 事件顺序 | 频道内委托和成交按 ApplSeqNum 编号，成交引用委托序号 | 合并流用 Channel/BizIndex；买卖订单号另列 | 保留事件键与订单键，不拿订单号排序，不以时间戳替代因果序列 |
| 连续竞价新增委托 | 现有数据能在成交前找到委托，qty 可支持原始提交账本 | 官方合并协议明确先发成交，再发成交后的剩余新增委托 | A 是入簿事件；不能默认也是原始提交事件 |
| 缺少主动侧委托 | 本次深市对照双侧均有先前 A | 本次沪市大量 T 的主动侧当时无 A | 将合法的未入簿主动腿和真正丢失的被动挂单分开 |
| 委托类型 | 逐笔委托类型编码可区分市价、限价、本方最优，但不能据此推导所有原申报细分方式 | A/D/T/S 是事件类别；合并消息不提供完整原始申报类型 | 沪市库里的 L 不足以证明投资者原本报的是限价单 |
| 成交方向 | 项目目前主要按提交次序、相邻事件、价格与前态推断 | 合并消息有买卖标志；供应商 trade.side 也存在 | 经来源核验后由市场适配器提供方向及依据；N 保留未知 |
| 撤单 | ExecType=4 包含主动或自动撤单执行报告 | D 表示删除委托；自动撤余如何转换还需供应商证据 | D 不能一律解释为投资者主动改变意愿 |
| 时间 | 字段的存储精度不等于实测分辨率 | 协议 TickTime 为百分之一秒，且不承诺就是原始申报接收时刻 | 保留原字段含义；量化时间误差和并列事件，不插值伪造更细时间 |
| 集合竞价/停牌 | 根据对应协议与状态重建 | 部分逐笔在阶段结束后批量发布 | 原事件时刻与信息何时可获得必须分列 |
| 通道完整性 | 频道级连续编号 | 同样要按完整消息流验证，包含 S 与重复/重传语义 | 单股事件序号本来会跳；投影 A/T/D 后跳号也不等同丢包 |

上海历史 `StockTick.csv` 自 2023-11-27 启用，旧 `Tick.csv` 和 `Entrust.csv` 自 2024-07-08 停供。因此 2024–2026 数据不能统一称为“沪市旧接口”，也不能直接套目前网站上的最新接口。需要 `exchange × provider × feed_version × effective_date` 的数据合同。现有分拆三表与合并协议相容，但仅凭列名和本次样本还不能认证其上游版本。[SSE历史数据规范1.1.3，第14—19页](https://www.sseinfo.com/services/assortment/document/interface/c/10759166/files/4f38cae1022a4cfa8410bbc2702e2b95.pdf)

主板、科创板、深市主板和创业板还要分别读取有效期内的申报规则、最小价格变动、数量约束、涨跌幅限制和市价保护规则。数量计算统一到股，价格统一到整数原始单位；原始价格放大 10,000 倍与一个报价 tick 不是一回事。科创板不能套“数量必须为 100 的整数倍”的校验，成交与部分撤单余量更不应使用新委托整手规则。[上交所科创板数量规则说明](https://edu.sse.com.cn/tib/qa/c/4761956.shtml) 行情历史文件与实时协议还可能采用不同数量单位，不能只看同名 Qty。

以2023版规则覆盖的研究时段为例，沪市市价方式包括五档即时成交剩余撤销、五档剩余转限价、本方最优和对手方最优；深市还需处理即时成交剩余撤销、全额成交或撤销等方式。沪市五档转限价会使“原来是市价申报”的残量以确定价格入簿，所以不能从残量L标签倒推出原申报方式。规则用于解释和校验，实际回放仍以已发布消息为准。[沪市2023交易规则第3.3.4—3.3.6条](https://www.sse.com.cn/lawandrules/sselawsrules2025/repeal/rules/c/10824490/files/dcbe58edb194451d93f19b1f7dd8fb4c.docx) 深市正式规则直链当前404，相关检索证据及限制已写在配套证据文件中。

## 4. 以沪市原生语义重建两套相连的状态

### 4.1 一套盘口状态，一套订单观察账本

盘口状态回答“现在挂着什么”；订单观察账本回答“目前已知道这笔订单发生过什么”。二者通过订单身份关联，不能把一条 A 同时解释成两套状态都从零开始。

建议规范化事件至少携带以下信息。标记为 unknown 的量保持缺失，不能用 0 或剩余量填满接口。

| 类别 | 建议字段 | 约束 |
| --- | --- | --- |
| 来源和身份 | exchange、trade_date、security_id、channel_id、feed_version、event_seq、source_event_type、order_key | 订单键至少含市场、日期、证券、频道及原始订单号；任何更细身份规则须有证据 |
| 数量 | event_qty、resting_add_qty、executed_before_rest_qty、original_qty | 各量分别定义单位和可观察性；A 已成交量不能按字段名误当金额 |
| 时间 | exchange_event_time、source_publish_time、received_time、first_seen_seq、rest_enter_seq、original_submit_time | 不把 A 的时间无条件命名为原始提交时间；接收时间不替代频道序列 |
| 价格 | execution_price、resting_price、original_limit_price、protection_price、raw_units_per_tick | 成交价、残量挂价、原限价、保护价互不代填 |
| 类型与方向 | book_order_type、original_order_type、aggressor_side、side_source、order_type_source | 入簿残量呈限价，不证明原始申报类型 |
| 可观察性 | book_known、rest_lifecycle_known、submission_known、original_qty_known、original_price_known、aggressor_known、episode_closed、quality_reason | 分项有效，避免一方缺原始委托使另一方所有信息同时无效 |

这些字段不用全部进入每一条高性能数组。先建立完整参考接口，再按实际因子依赖作投影；原始序号、时间和来源必须可追溯。Numba 路径用显式状态码，不能因整数数组不便表示未知而用 0 冒充。

### 4.2 SSE 连续竞价的事件处理

**收到 T：**

1. 根据经过核验的 B/S 标志或协议允许且已验证的证据判主动腿；集合竞价、N、方向冲突另走状态。
2. 对盘口中已存在的被动订单扣减成交量。对尚未入簿的主动订单，只累计执行观察，不创建会增加深度的虚拟挂单。
3. 保留成交发生前的盘口检查点，归集主动订单的执行片段。多档成交各自扣减一次；不会因为后续 A 补到就再扣一遍。
4. 如果本应存在的被动挂单找不到，或扣减超过当前剩余量，记录数据/状态错误。合法缺主动腿与此错误不能共用一个 `missing_refs` 总数后全部忽略。

**收到 A：**

1. 以残量 R 加入实际盘口。此前该订单已成交 C，不把 C 再加进盘口。
2. 在可证明对应同一个执行片段、量单位一致、片段完整且不存在未观察的自动撤余时，原始总量可以按 `Q = C + R` 恢复；协议保留的 A 已成交数量可作为独立校验来源。
3. 现在三表缺该校验量，可从截止前的成交关联累计 C，但必须验证引用身份、事件次序和片段完整性。仅“同号出现过”不足以保证是完整 C。
4. 未发生先前成交也不自动证明 A 是零延迟原始提交；需要供应商对时间字段和消息转换的说明。

**收到 D：**

1. 对已入簿订单按协议/供应商确定的删除量扣减。
2. 分别保留撤单发生时刻、入簿后存续时间及原始提交后存续时间。后者只有原始提交时间确知时才有效。
3. 无原始类型时，不能把 D 自行分成主动撤单和 IOC/FOK 自动撤余，也不能把不存在的自动撤余量补进总量守恒。

**收到 S、重传和无授权记录：**

按原协议维护证券阶段、完整性和数据可用性。重复记录只校验不重复应用，冲突重复应停止对应区段；S 不产生新订单或成交量。上游已删除 S 时，接入权威状态源并记录能力损失，不凭墙钟强行宣称已恢复所有状态。

例：原始买单 Q=1,000 股，先成交 600 股，剩余 A=400 股。沪市盘口只应在 A 时增加 400 股；观察账本可在证明完整后记录总量 1,000、已成交 600、剩余 400。现有程序若从 A 开始记“submit_qty=400”，会丢失主动成交阶段；若把 A 改成 1,000 又按之前成交重放，则可能使盘口或成交统计重复。

### 4.3 无 A 的主动执行片段

可以按确知订单身份累计执行量、次数、成交价格和方向。但截至 09:35 无 A，不能证明原始数量就是已成交量：可能还有截断的后续消息，也可能有未观察到的取消余量。`sum(trades)` 可作为已观察执行量；没有额外完整性证据时，原始提交量保留 unknown 或下界，不能标为 exact。

公开行情往往无法恢复原限价和原申报类型。即使一个订单最终全部成交，也不能以最后成交价替代原限价。研究若改用执行量或执行价格，需注册为明确的新观测口径。

### 4.4 初始前态与残量入簿前态

主动吃单第一笔 T 之前的盘口，与后续 A 之前的盘口一般不同。depth-match 所需的“提交前对手盘深度”不能直接拿 A 前的深度。

可以在第一笔主动 T 前保存一个执行片段起点的盘口；只有证明首笔 T 就是可观测完整片段的起点，并验证无未观测的同订单先行动作时，才能使用这个状态。它默认命名为“首次主动成交前盘口”，是否与原始提交前盘口等价须单独认证。初始总量直到片段结束才确定时，要保存其 `known_at_seq`，不能让在线先行状态在未来披露前使用它。

## 5. 时间边界、竞价与信息可用性

当前 Open5m 因子仍使用 `[09:30:00, 09:35:00)`，盘前只做上下文。扩展后至少要维护以下合同：

- SQL 和消费者都截断，不能为了补齐一个沪市订单读取 09:35 后的 A/D/T，再把结果倒填进因子。
- 09:35 时未完成、不可证明完整的执行片段标为右截断。撤单在窗口外不等于“观察到没有撤单”；观察窗未结束时用 unknown，不能补负例。
- 09:30 前已经入簿的订单用于恢复开盘状态，其窗口内成交/撤单按各因子既有事件资格处理，不自动把盘前订单纳入“窗口内新提交订单”的分母。
- 必须回放盘前订单、删除和真实竞价成交，才能进入 09:30。仅用一幅十档快照无法恢复全深度订单身份与队列。
- 已收到真实集合竞价成交时，不应再调用一个模拟撮合器去重复消耗订单。虚拟撮合价、匹配量和未匹配量属于竞价展示状态，应与连续竞价可执行盘口分开。
- 不用 `09:25–09:30` 的旧版沪深差异作硬编码。交易规则、信息发布规则和供应商时标要按研究日期分别核实。
- 同一毫秒/10ms内按权威序号排序；不添加人为微秒，不把跨频道序号拼成有经济含义的全局先后关系。
- 查询已筛到单股时，序号不连续通常只是其他股票事件被过滤。完整性检查应在原始频道层完成；若只读了 A/T/D，还要计入被省略的状态类消息。

需要区分两种“09:35 可用”：目前代码主要保证交易所事件时间小于截止；若要声称策略在实际墙钟 09:35 就能取得全部输入，还需额外验证源发布时间和接收延迟。`received_time` 可帮助评估链路延迟，但不能替代源端可用时间，更不能为了消除延迟悄悄改写现有研究窗口。新报告应分别披露“事件时间无越界”和“实时可获得性”。

## 6. 当前源码中必须改造的假设

下面每个路径都相对本报告审计 revision；服务器根目录为 `/home/wenjie/src/sirui-quant-research/`。附录给出完整绝对路径。

| 位置与已读行号 | 当前行为 | 沪市影响 | 实施要求 |
| --- | --- | --- | --- |
| `snapshot/events.py:7–57` | 统一 A/T/D，成交与撤单方向置空；输出固定列 | 丢失沪市可以用于解释消息的证据 | 按市场和来源版本适配，保留来源方向、时标和能力信息 |
| `lowlat/events.py:37–92, 183–219` | 类型截首字符；默认丢弃供应商方向；按频道、序号排序 | L 被当成原申报类型，方向无法进入正式回放 | 分开原始申报类型与残量订单类型；来源方向经过认证后进入明确的正式字段 |
| `snapshot/orderbook.py:39–74, 81–115` | A 设 initial_qty；T 双边都扣；non-strict 跳缺失和裁剪超减 | 盘口偶尔可对上，却掩盖生命周期错误；重复 A 覆盖订单但未先清旧档位 | 定义 SSE A/T/D 的盘口语义；对允许缺失的腿作显式分类；禁止用裁剪掩盖真超减 |
| `event_prestate.py:877–934, 1023起` | 一边缺引用，两条成交腿都 ref_complete=False；方向要求两边先有提交 | 合法主动缺引用拖累被动腿和方向状态 | 按腿判断本单可观察性，盘口健康与对手原始属性分离 |
| `formal_lifecycle.py:233–280` | 从每条 order 建 submit_ts、submit_qty、submit_seq | SSE A 成为错误的原始提交锚点 | 单独记录首次执行、残量入簿和确知原始提交；保留前序成交 |
| `formal_lifecycle.py:288–318, 920起, 995起` | 任一交易引用缺失使已知订单 ref_complete=False，observable受整体异常控制 | 可用的被动订单和撤单被排除 | 分项状态及分项守恒；按因子所需字段决定资格 |
| `event_prestate_accel.py:613–630` | 订单槽只由 A 建立，无 A 的引用为 -1 | 不能表达纯执行订单；后来的 A 槽不能代表此前已提交 | 区分订单观察槽和入簿槽；与参考实现逐项比对 |
| `formal_lifecycle_accel.py:97起` | 快路径证明要求全部子事件都在其 A 之后 | 沪市正常事件结构会退出快路径 | 单独证明 SSE 状态转换；不能把“回退到 Python”当正确性认证 |
| `cancel_phase_factors.py:117–160` | 分母要求 observable、conservation、ref_complete 等全满足 | 系统性丢失发生过合法主动缺引用成交的订单 | 对撤单所需字段设资格，明确提交时延与入簿时延；同步修订分母合同 |
| `depth_match_panel.py:26–122, 281` | 依赖完整双边提交；缺任一引用 complete=False，后续不恢复；Q取A.qty | 主动深度匹配与整个后续盘口可观察性都可能失真 | 重建执行片段，分别取得 Q、初始盘口、主动量和结束状态 |
| `formal_reference.py:127起；172起` | 股票池固定 XSHE 和 0/3 | 沪市不会进入三套生产输入 | 接受点时点 XSHG 普通A股；复用已有 sse_instruments 验证逻辑，不单凭6开头选股 |
| `run_open5m_depth_match_panel.py:125`；两套 panel 的 WINDOW | 明确深市检查或市场标识 | 改底层仍无法生产沪市 | 入口、配置、窗口hash、结果身份和验收一起参数化 |

这是已核实的改造位置，不是说已穷尽每个因子的内部假设。后续实施要从正式注册表生成逐列依赖表，不能只靠文件名推断支持范围。

## 7. 三套因子怎样复用

### 7.1 旧因子 raw-bank

`formal_scorers.py`、`formal_primitives.py` 等核函数、距离函数和归约公式可以作为共享计算层保留。能否发布每个因子由输入字段决定。

| 因子依赖 | 复用条件 | 沪市处理 |
| --- | --- | --- |
| BBO、深度、价差、微价格、盘口恢复 | 盘口前态和采样时点正确、质量可观察 | 优先接通；保持当前300秒网格、缺失与coverage合同；更换采样口径应单独版本化 |
| 成交量、成交价 | 成交去重、单位、阶段与截止明确 | 可直接使用逐笔成交，不依赖每条成交都有双边原始委托 |
| 主动买卖流、冲击、主动执行链 | 成交方向和片段边界有可靠依据 | 改用市场适配器的方向证据；未知不能按0方向混入中性样本 |
| 原始订单大小、提交价格距离、M/L/U机制 | 原始量、价、类型确知 | 可恢复量时使用确知量；缺原限价/类型则相关分数不可观察 |
| 撤单—重挂、配对、F40、F42、响应模板 | 同一订单身份、时间锚点、量义及候选序列距离一致 | 审查配对和路径输入，不只修最后的评分；残量重挂不能冒充新的完整原始订单 |
| 分母和代理订单占比 | 分子与分母对应同一研究对象 | 分清原始提交、入簿残量、已观察执行订单；不要无声明地合并 |

`formal_window_states_v2.py` 的 z10、f97、f135 及 `algorithm_purpose_factors.py` 中使用 z10/z11/z12 的 f129、f130 都要从同一可用状态生成；不能以用途因子表面未引用交易所字段为由跳过。`formal_contexts.py` 同时依赖类型、价格、方向和前态，必须进入回归。

每条正式列建议登记 `required_fields`、`required_quality`、`event_population`、`denominator_population`、`time_anchor`、`parameter_bundle_id`。输出至少标为“同义可计算”“部分可观察”“本数据源不支持”之一，并给出原因和数量覆盖率。不能用缺失填零来制造全列覆盖。

### 7.2 cancel-phase Buy/Sell

周期和相位的数学计算可以继续共享。要先回答它研究的是“原始提交后多久撤销”还是“实际入簿后多久撤销”。两者对先成交后 A 的沪市订单不必相等。

- 有原始提交时刻证据：计算原合同定义的撤单时延。
- 只有 A 时间：可计算“记录的入簿时刻至删除”的时延，需另立语义标识，不能静默写回原来的 submit_ts。
- 本单入簿/撤单链完整、但交易对手缺原始委托：不应仅因此否定本单可用的撤单时延。
- 分母必须声明是可观测原始提交订单还是可观测入簿订单。每个方向同时披露目标总体、可观察总体及缺失原因；不能只报告经过过滤后的漂亮覆盖率。
- 部分撤单可有多次，保留既有按事件与跨订单配对的区别，避免一笔订单被多次计作分母订单。

### 7.3 depth-match

这套最不能直接套用现有 `Q=A.qty`。初始对手深度 D1/D2、原始 Q、第一轮主动执行量、精确扫空一档的判断及后续撤余都在同一个执行片段中。

建议分两类登记：

1. **提交深度匹配**：只有原始 Q 和原始提交前盘口都可靠时，计算与深市同义的因子。
2. **执行片段深度匹配**：若只能确知首次主动成交前盘口与片段成交量，另算清楚命名的沪市观测版本；它不等于原始提交量匹配。

必须区分“至少吃掉一档”“正好以该档深度为初始量”“初轮执行恰好停在一档”“随后100ms内撤余”。已观察成交量等于 D1，只能直接支持其中部分命题。片段尚未闭合或截止不足以观察100ms时，不能判失败或判零。不能通过后续 A 的剩余量与当时已经变化的 D1 偶然相等来替代原始行为。

## 8. 冻结尺度和结果身份

当前冻结输入为 `/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json`。这次没有重算或修改它。

公式不变不代表尺度可直接迁移。数量分布、时间分辨率、有效订单总体、板块、主动/被动结构和可观察事件距离改变时，原定标支持可能已经不同。尤其 `theta_events` 如果度量的是频道序号差，两个交易所的通道划分及消息数量会改变距离意义。

按项目既有参数兼容合同逐项判定：纯单位/工程修复且数学支持相同的参数可以复用；依赖市场分布、入簿量或执行片段定义的参数需单独做沪市支持检查，必要时形成新的冻结参数版本。不得把深圳 metadata、liquidity bucket 或 fallback 值默认分配给沪市；也不得在正式评分过程中自动触发重新定标。

缓存、面板和验收身份至少加入交易所、板块规则版本、行情来源版本、事件合同版本、可观察总体、注册表版本与参数版本。深市历史结果、沪市同义列、沪市观测变体分别可追溯。

## 9. 实施顺序与交付物

| 阶段 | 具体工作 | 交付与通过条件 |
| --- | --- | --- |
| P0 数据合同 | 追踪供应商 Parquet→Doris 映射；核对seq、qty、side、时间及A已成交量/S的保留情况；检查历史接口切换 | 带有效日期的源字段映射和能力表；不支持的原始属性明确为未知 |
| P1 参考回放 | 增加沪深适配器、盘口/观察账本、执行片段和质量状态 | 确定性Python参考实现；逐步事件不变量与完整合成样例通过 |
| P2 统一消费 | prestate、lifecycle、方向、延迟深度、window states及三套panel接入同一合同 | 消除三套独立逻辑对同一字段的冲突；逐列支持表形成 |
| P3 加速与兼容 | Numba数组、clean路径、fused/shadow及直接执行扫描同步 | 与参考路径逐事件、逐字段一致；深市既有语义和结果回归通过 |
| P4 真实验证 | 主板/科创板/深市对照、日期分段、盘口与量守恒验证 | 小样本、分层股票日和全样本质量门逐级通过，不将小样本等同全历史认证 |
| P5 参数与生产合同 | 审核冻结支持；补点时点XSHG股票池、状态与交易规则；注册可发布列 | 先冻结支持范围与新版本，再进行获授权的定标和正式生产 |

建议保留一个共用因子库，以 `market_adapter` 和字段可观察性控制输入。不要复制出完整的 `formal_*_sh.py` 因子体系。参考回放先做正确；性能实现可以共享，但每一种优化路径都要证明与各市场参考合同一致。

## 10. 验收必须证明什么

### 10.1 合成事件与状态机

至少覆盖以下不同语义的案例：

1. 深市普通限价、本方最优、市价、部分成交、部分撤单、全撤。
2. 沪市完全被动 A→T/D；主动单无 A；T→A 残量；多档 T→A→T→D。
3. 原始限价未知而残量价已知；有/无 A 已成交量；成交方向 N 或冲突。
4. 缺主动引用但被动账本完整；缺被动引用；双方均未知；超减；同订单重复 A；同事件重复与冲突重传。
5. 单股序号跳号、跨频道同号、证券/日期切换；不能误判为丢包或串订单。
6. 竞价前订单、集合竞价真实成交、无成交竞价、停牌/复牌状态、午间和盘后消息隔离。
7. 09:34:59.99开始的执行片段，后续A/D在09:35或之后；截止前保留截断，不补未来字段。
8. 价格单位、数量单位、1股尾数、零量/非法量、10ms并列时标。

守恒分两层：盘口每档数量等于当前真实入簿订单剩余量之和；确知原始量的订单满足原始量=累计成交+累计删除/撤余+剩余。原始量未知时不冒称已验证完整订单守恒，仍可验证入簿后剩余量的守恒。成交量在市场统计只计一次，在订单账本分别记双方执行，不能混淆。

### 10.2 时间与反事实输入检查

- 对不同截止点 t，在相同来源合同下，只喂 `t` 之前的可用事件，结果应与全输入中明确按 t 截断的结果一致。
- 添加、删除、改变09:35及之后数据，09:35因子不变；改变未来残量A也不能改变前缀中“原始量未知”的状态。
- 所有前态在应用当前事件前采集。后续补充的原始量若用于09:35最终聚合，必须保留其披露位置；不能改变此前在线已输出状态。
- 相同字段在Python、Numba、fused、专用depth-match扫描和cancel-phase投影中一致。整数、订单身份和未知状态精确比较；浮点容差按公式预先规定。

### 10.3 真实盘口验证

使用权威快照，分别报告时标对齐情况、成交量/金额、档位价格与数量、匹配覆盖和不匹配原因；订单身份及全深度还需独立不变量。五档/十档对账只能认证其覆盖深度，不能证明全部队列。

累计成交量相等但多幅盘口都可能出现时，不能只从其中挑一幅命中就声称逐事件对齐完成。阶段末或权威快照明确切点可作锚；供应商快照延迟单独报告。缺失被动引用、负剩余和不明超减必须使受影响区段不可用；系统不得靠non-strict裁剪后继续把因子标为完全有效。

真实样本应按主板/科创板、价格/流动性、涨跌停、停牌复牌、上市初期、开盘成交密集度及接口版本日期分层。当前4个股票日只证明源语义差异存在，未完成这些验收。

### 10.4 因子发布验证

每列披露目标分母、可观察分母、缺失原因和日期/股票覆盖。先审查不可观察是否与主动性、流动性等系统性相关，再评价收益表现。缺失列保留缺失，不靠填零通过完整性检查。任何“入簿时延”“执行片段匹配”等变体都使用明确的新合同标识。

## 11. 当前仍需补的事实

1. 供应商三表的准确来源协议、切换日、转换代码与价量单位；A.qty与时间字段的逐项映射。
2. A 已成交量、S状态、发送时间等字段能否从原始合法归档补回；现有 Doris 四表没有它们，不能只改 SELECT 解决。
3. 沪市无A执行片段怎样证明完整；自动撤余、零剩余A及异常行情的供应商表达。
4. 全历史订单键作用域与重复情况。本次没有发现重复，不沿用旧笔记中“订单号可能复用”的猜测，也不凭小样本宣布永远唯一。
5. 事件时间截止与实际09:35可获得性之间的差距。
6. 每条正式列的支持分类和沪市冻结参数支持；本报告提供依赖分类，没有宣称全部旧因子已同义可算。

这些问题限制的是哪些因子可以被认证，不妨碍先实施能明确证明正确的盘口层与分项生命周期。对缺失的原始申报信息，应保留不可观察结果，或注册有清楚经济含义的观测变体。

## 附录：完整服务器代码导航

下面路径覆盖应检查的生产调用层及共享回放消费者。列入导航不表示每个文件都要改；纯数学层先保留，只有输入合同受影响时才调整。

### 入口、配置与股票池

```text
/home/wenjie/src/sirui-quant-research/scripts/run_open5m_raw_bank.py
/home/wenjie/src/sirui-quant-research/scripts/run_open5m_cancel_phase_directions.py
/home/wenjie/src/sirui-quant-research/scripts/run_open5m_cancel_phase_panel.py
/home/wenjie/src/sirui-quant-research/scripts/run_open5m_depth_match_panel.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_panel.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_engine.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_reference.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/anchors/sse_instruments.py
/home/wenjie/src/sirui-quant-research/因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml
/home/wenjie/src/sirui-quant-research/因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml
/home/wenjie/src/sirui-quant-research/因子/algobench/configs/open5m_cancel_phase_2024_2026q2_v1.yaml
/home/wenjie/src/sirui-quant-research/因子/algobench/configs/open5m_depth_match_2024_2026q2_v1.yaml
```

### 取数、规范化、回放与其它盘口消费者

```text
/home/wenjie/src/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/query_plan.py
/home/wenjie/src/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/io.py
/home/wenjie/src/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/events.py
/home/wenjie/src/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/orderbook.py
/home/wenjie/src/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/snapshot.py
/home/wenjie/src/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/auction.py
/home/wenjie/src/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/sessions.py
/home/wenjie/src/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/validate.py
/home/wenjie/src/sirui-quant-research/因子/lowlat/src/lowlat/events.py
/home/wenjie/src/sirui-quant-research/因子/lowlat/src/lowlat/book_replay.py
/home/wenjie/src/sirui-quant-research/因子/lowlat/src/lowlat/lifecycle.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/event_windows.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_evaluation_specs.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_event_replay.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_lifecycle.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_lifecycle_accel.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/event_prestate.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/event_prestate_accel.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/data.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/bars.py
```

### 状态、公式、注册与归约

```text
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_contexts.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_window_states_v2.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_open5m_observation.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/algorithm_purpose_factors.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_scorers.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_preregister_loader.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_proxy_bank.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_aggregation.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_consensus.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_recovery.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_primitives.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_cancel_primitives.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_chains.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_pairing.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_pair_execution.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_pair_stream.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_pair_reducers.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_response_engine.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_response_templates.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_f40_stages.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/cancel_phase_factors.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/cancel_phase_panel.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/cancel_phase_registry.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/depth_match_factors.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/depth_match_panel.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/depth_match_registry.py
/home/wenjie/src/sirui-quant-research/PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml
```

### 参数合同与定标入口

```text
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_structural_binding.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_structural_calibration.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/formal_parameter_contracts.py
/home/wenjie/src/sirui-quant-research/因子/algobench/src/algobench/historical_baselines.py
/home/wenjie/src/sirui-quant-research/scripts/build_open5m_runtime_parameters.py
/home/wenjie/src/sirui-quant-research/scripts/run_open5m_selected_date_calibration.py
/home/wenjie/src/sirui-quant-research/scripts/run_open5m_kernel_calibration_szse_history.py
/home/wenjie/src/sirui-quant-research/scripts/calibrate_open5m_f40_stages.py
```
