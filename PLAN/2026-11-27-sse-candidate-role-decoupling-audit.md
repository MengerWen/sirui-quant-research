# 沪市候选因子角色解耦与 H01 扩样

## 已核对的对象与成绩

D24 登记的 44 个 computed 族有 165 个有效变体。本地从注册 YAML、替换优先级、五个早期排除变体和签收 manifest 重建了 165 项。每项的 variant ID、沪市或共享物理列名、作用域、原值变换、批次、所有者、清单路径与初始研究角色见明细。路径对应的原始 SHA 同列。Batch 4a 的 9 列直接由签收审计的逐对象路径和 SHA 绑定，独立原生 manifest 字段为空。个股 90 个连续列、6 个类别列，市场 67 个同值列，行业 2 列。实际物理列和入模列名分别使用 signed_sources 与 variant ID，按清单逐项映射。市场／行业共享列仍需核对来源的市场标志和 as-of join，横截面中同值的状态应由日级或行业层消费。旧验收报告记录 64 个对象的 683 日日历覆盖及个股缺失。此次复用研究的评估和读取窗口为 2024-07-01 至 2026-10-30。[165 列明细](../configs/p3a_sse_candidate_roles_v1.csv) · [库存与签收读取](../scripts/szse344_d24_inventory.py) · [沪市签收](../reports/2026-11/2026-11-16-sse-candidate-diagnostics.md)

SSE+ 使用 425 日 Development 输入，从沪市 165 列去掉 21 个后保留 144 个，与沪市 B0 340 列并入树模型。模型输入指纹为 c57333f059591cfe4230dd61c985b17daae77323854aaa5e269e4cbf6b117525。准确的 144 项、21 项对应关系与配对证据由已签收运行的 inputs.json 内 scheme.columns、scheme.dedup 保存。原生目录为 /home/wenjie/hdd-store/outputs/sirui/wenjie-sse-factor-extension-20261116。仓内凭证可复核数量、版本、输入指纹和原生地址。本地没有逐项沪市去重签收表，明细 CSV 仅断言 165 项原值身份。深市的 143 项，或 G2 的 34 项，均由独立开发截面产生，不能替代沪市 144 项。读到沪市冻结件后按 input_hash、实际 144/21 拆分和变体全集对验，再为 CSV 生成可追溯的保留标志。[SSE+ 组装与签收](../scripts/run_sse_factor_extension.py) · [结果凭证](../reports/2026-11/2026-11-16-factor-evaluation-and-strategy-comparison-evidence/sse-model-ledger.json) · [深市 G2 精确列清单](../reports/2026-11/2026-11-16-factor-expansion-evidence-audit.md#3-g2-的准确列清单与签收来源)

等权底仓、纯多前 5%、做 T 10%、分市场排序下，沪市 566 日收盘累计超额从 +0.1208% 降至 −0.0131%，上午从 +0.1959% 至 +0.2044%。合排时固定深市 B0，仅替换沪市分数便使深市上午、收盘累计超额分别少 0.2664、0.1748 个百分点，主要传导通道是改了深市入选名单。相同的分市场比较中，96 个配置的深市入选与成交计数逐日一致。合计的 16 个主配置按各段配对 HAC(5)/Holm 均为 0/16。此处按上午主窗、收盘主窗和各自账簿分母解读。全量拼树的回放作为负对照保留。[11-17 账簿](../reports/2026-11/2026-11-17-sse-factor-extension.md)

## 44 族的首轮分工

下表使用族 ID 去掉 FAM- 和末尾版本号后的名称。逐列初始路由以 CSV 为准。一个族的多种分母或窗口先作同机制候选，在 425 日早期拟合及 308 日折外中择代表，真实标签决定是否保留。主模型先每族只放一个代表，余下列保留用于稳定性或增量对照。以下是试验路由，暂无逐族末 82 日或 1–3 日净收益协同显著的结论。

| 角色／原始列数 | 族 | 条件与物理问题 |
| --- | --- | --- |
| 主模型／18 | AUCTION-IMBALANCE、AUCTION-REVISION、GAP-REJECTION、PREV-CLOSE | 竞价净未配量、撤单受限阶段价格修正、对隔夜重估的回吐、前日连续到集合收盘的价格偏移。先以相同 340/344 基线做单族与机制组合。 |
| 门控／第一组 | ACTIVITY-ATTENTION、ACTIVITY-CAPACITY、FLOAT-SUPPLY、TICK-DISCRETENESS、REGIME-REOPEN、REGIME-RULESET、VOL-STATE、VOL-LIMITROOM、AUCTION-INSTABILITY | 个股关注和容量、可流通供给、tick 与限幅、复牌和开盘波动。预测主模型入选之后的成本、有效成交及净胜率，类别不作有序强度。 |
| 门控／第二组 | CROWD-COMMONFLOW、CROWD-SYNC、CROWD-WITHDRAWAL、INDUSTRY-ALGOFLOW、BREADTH-CONSTRAINT、BREADTH-ONESIDED、BREADTH-SECTOR、LIQUIDITY-COMMON、LIQCOMMON-INDUSTRY、MARKET-GAP、MARKET-ABSORB、STYLE-ROTATION | 共同流、同步撤退、行业传导及宽度、市场流动性、开盘重估和风格轮换。按市场日或行业日训练状态门控，保留相同主模型分数与预算。 |
| 门控／第三组 | BASIS-IM、BASIS-LEAD、FUTLEAD-DOMINANCE、FUT-CURVESTATE、FUT-EXPIRYCLOCK、ETF-LEAD、ETF-PRESSURE、EVENT-CONGESTION | 期现和 ETF 领先、期限、公告拥挤。锁定当时可用合约和有效期，只检验头部条件增量。三组门控合计 103 列。 |
| 平仓／8 | CLOSE-CONCENTRATION、PREV-LIMIT | 前日收盘竞价成交集中与前日价格受限，先作库存释放／锁仓风险的平仓状态。在轴 5 上以实际可售旧股相对冻结被动退出比较。当前开盘列不能充当当天尾盘订单流衰竭即时观测。 |
| 跨周期／20 | CLOSEAUC-RESID、TPLUSONE-GAINMASS、EXEC-CROSSDAY、FUT-OIMIGRATION、EVENT-AGE | 前日收盘未配余额、昨日筹码获利待释放、算法方向持续、持仓迁移与公告年龄。先测 T+1/T+2/T+3 边际、相同资源下的错峰协同。 |
| 基础控制或冗余候选／16 | ACTIVITY-GRAIN、PREV-PATH、REGIME-LISTINGAGE、GAP-STATE | 历史交易颗粒度、价格趋势、上市龄、原始隔夜跳空。作为市值、近期收益、上市阶段、跳空的控制项。只在证明覆盖或经济机制有独立贡献后进入预测；恒定、复制、同机制强相关且无独有覆盖者退出新模型。 |

老 D24 的五个预注册排除项是 ACTIVITY-GRAIN-001-06、REGIME-LISTINGAGE-001-02、REGIME-RULESET-001-04、CLOSEAUC-RESID-002-04、CLOSEAUC-RESID-002-06，完整 ID 带 VAR-。它们不在 165 列内。SSE+ 的另外 21 项去重从冻结表恢复后原样记录。后续角色内去重需报告与 B0 或同族代表的共同覆盖、独有覆盖、绝对相关及重复窗口。沿用 D24 的分市场、同频比较、候选优先级和类别型例外，先核对系数再做增量与覆盖消融。完整原值库供复用。[D24 去重代码](../因子/algobench/src/algobench/ml/szse344_comparison.py) · [候选库](../research/factor-candidates/OVERVIEW.md)

## 末 82 日与 1–3 日的正交验证

- 已有阳性对照为深市 G2 整组。308 个研发折外日中，11:30 A5、收盘 L5、收盘 A5 分别增加 9.15、5.68、11.27 bp／日，并通过原联合校正。G2 账簿末 82 日仅 8/16 项改善，各段无配置通过校正。既有 G3 算法流组虽抬升 RankIC，四个主档均降低。个股前 5% 同侧报价下，深市末 82 日去市场、行业、市值之后的中间价残差仍为 +11.48／+12.05 bp，同时同侧报价净收益为 −24.17／−18.68 bp。验证时应将信号残差、价差损失和账户效应各自对账。[D24 与账簿复盘](../reports/2026-11/2026-11-19-factor-candidate-workflow-review.md) · [末 82 日归因](../reports/2026-11/2026-11-19-intraday-r05-attribution-followup.md)
- 逆风段优先验证门控的 CROWD-WITHDRAWAL、CROWD-SYNC、LIQUIDITY-COMMON、BREADTH-CONSTRAINT，以及主模型的 AUCTION-IMBALANCE/GAP-REJECTION。它们观察共同流、盘口成本或竞价剩余，与 B0 开盘配对类机制有物理上可区分的输入。每个历史片独立报日 RankIC、Top 1/2.5/5 的毛／净和下尾收益。以冻结 B0 的头部名单出发，按事前净胜率限缩，匹配有效周转、市场／行业／市值及可成交金额，并比较相同预算随机删减。末 82 日只作已看段稳健性诊断。
- 1–3 日优先测 CLOSEAUC-RESID、TPLUSONE-GAINMASS、EXEC-CROSSDAY，次测 EVENT-AGE/FUT-OIMIGRATION。逐日评价头部 PnL 与 B0 日内 PnL 的相关、共同亏损日比例、尾部条件相关和边际净贡献。在市值、行业、市场、现有 G2 和前日收益残差化后，以折外预测计算 PIC。重叠 1–3 日成熟标签在折边界 purge 后估计，末端缺成熟标签留 NA。使用日期块配对区间，报告 OOF、176、82 各段以及四个板块。共同日期对齐、费用相同、T+1 和库存共同约束。只有新增角色提升同账户净收益、回撤或相同收益下减少占用，才进六轴账簿下一步。
- 先用原对象与冻结分数做无 L2 重算对照，逐步增加主模型代表、二级门控、平仓和跨周期。沪深分别排序。相同资金账簿里加入一个新的跨日角色时，单因素及相关交互联合测试，报告新增占用、实际成交、退出失败、账面增量。采用可稀疏读取的签收对象和现有组装逻辑。

## H01 十档深档净流扩样

已签收试点在 24 日为 600000／600030 分别获得 2,399／2,400 张快照和各四个有效日的两列残差。688615 无快照。20 日前序深度均值与 20 日前序标准化流回归需要两层历史。代表日 72 个求并集后，本方案有 563 个所需日（491 个暖身或回归依赖日），取数始终限于约定区间。第一批日期缺左侧历史的残差仍可能缺失。时间收益和成本列 H01 跨档扫单成本另需已成熟主动成交腿的历史数量；本脚本只扩两列残差，单列未来成本输入。使用快照 09:30–09:35 前、9 秒最大可连接间隔，分股票报齐套深度、同钟冲突、覆盖秒数、比较帧及两列残差。已确认无快照与未取得日摘要分列。[试点凭证](../reports/2026-11/2026-11-17-sse-high-frequency-depth-pilot.md) · [归约逻辑](../因子/algobench/src/algobench/high_frequency_open_depth.py)

| 层级 | 工作量、证据及准入 |
| --- | --- |
| 函数复用 | probe.reduce_day 保留多档合法性及冲突中断。residual_flow 严格按自然交易日并保留断点。baseline_fill_inputs.query 复用 QueryPlan、Arrow 和账户 SQL gate。verify_context 保留已分发版本、资源、控制盘检查。 |
| 原快照冷取 | 旧三代码 48 单日查询／24 日、4 核、227.09 秒。按相同查询页模式外推 563 日约 1,126 次、88.8 分钟，含历史样本内读与归约、未计新缓存签收、长尾、排队和交易窗。仅计 72 日查询的 144 次／约 11.4 分钟无法恢复完整残差。全市场有证券数量及 query 页变化，此处不外推。 |
| 有界新查询 | 每轮最多 4 个不在缓存的日，限原三代码。正常约 8 条请求、38 秒旧线性基准，给 2–5 分钟含 guard 和回读。关闭当日试点后再看实际读行、字节、时钟和覆盖。4 日只证明取数和原子量，不能要求已有两个残差。 |
| 零数据库扩样 | 复用已验签的连续逐日快照窄导出，或本脚本签统一源身份的日日摘要。摘要仅 10 档流量和深度、覆盖诊断及查询计数，模型可重算。日摘要保留在本轮控制目录，正式签收移交时仅保存已验签摘要及汇总，不另存原快照。 |

待后续运行授权、Wangly 空闲和已分发检出满足条件，下面为可运行入口。H01_FIXTURES 是按日期分片、至少含 date/code/source_event_time 及 40 个价格数量字段的已签收输入，H01_SOURCE 为其总 manifest SHA；H01_OUT 指向快照导出的结果路径。真实三代码探针另用 H01_PROBE=/tmp/wangly-h01-representative-<标识>，H01_DORIS_SOURCE 绑定该查询版本和数据快照身份。REV 为该干净检出的已发布 SHA。历史源身份相同才可续跑。

~~~bash
python -B scripts/run_h01_representative_pilot.py --dry-run
python -B scripts/run_h01_representative_pilot.py \
  --fixture-root "$H01_FIXTURES" --source-id "$H01_SOURCE" \
  --cache "$H01_OUT/cache" --output "$H01_OUT/results.json"
python -B scripts/run_guarded.py --name h01-representative-probe --memory-max 100G \
  --cpu-quota 400% --manifest-out "$H01_PROBE/guard.json" -- \
  python -B scripts/run_h01_representative_pilot.py --day 2026-01-14 \
  --doris-budget-days 4 --revision "$REV" --control "$H01_PROBE" \
  --source-id "$H01_DORIS_SOURCE" --cache "$H01_PROBE/cache" --output "$H01_PROBE/probe.json"
~~~

最后一个命令只做有界冷取，第一轮缓存为空时从所选日最早的历史依赖开始。以 plan 和 missing_dates 找出时间覆盖，标记 incomplete 时不做整批验收。数据库正式准入、板块扩股和后续 563 日冷取本轮均未执行。
