# 2026-11-16 因子扩充证据审计

本次核对支持将 **G2（隔夜、集合竞价与持仓成本）作为优先复用的已计算候选**。它在原深市 Development OOF 比较的三个主档有经过多重比较校正的正向增量。当前中证2000底仓、F1–F9及扣费口径的复核已完成，见[同口径比较报告](2026-11-16-baseline-g2-comparison.md)：16项主配置均有小幅改善，但均未通过本轮Holm校正。没有本次可复用的沪市G2或深市测试段G2预测；计算签收、单因子IC、旧模型比较和当前底仓增量分别报告。

本报告只读本地源文件和原始 JSON，没有连接公司服务器、查询 Doris、训练模型或重算因子。服务器对象路径及哈希来自本地原始签收记录，**不代表本次已经确认服务器对象仍然存在且可读**。以下路径均相对本仓库，明确写出的 `/home/…` 为对应账户的历史签收位置。

## 1. 核对范围与统计口径

本次逐项读取了候选族 YAML、D24 冻结列及原始逐日结果、Round21 和第4a批签收 JSON、GAP 原始覆盖签收、D24 评价代码与测试，以及当前底仓回放接口。族文件现状为 44 个 `computed`、8 个 `reviewed`、8 个 `in_model`、2 个 `idea`、1 个 `rejected`、1 个 `parked`；八个 `reviewed` 族的变体清单均为空，不能当作已生产列。原 344/340 列对应的八个参考族已经在模型中，不应再次计为新增因子。[族文件目录](../../research/factor-candidates/families/)、[D24 输入解析](../../scripts/szse344_d24_inventory.py)

D24 使用 2024-07-01 至 2025-09-30 共 308 个 Development OOF 日；两周期分别是 11:30 和收盘。每侧使用固定五套树参数 × 五种子，15 折；只增加特征，不重搜参数和轮数。评价按日期等权，收益是对手价绝对收益。L5 为前5%多头；A5 沿 D23，为头尾各2.5%两腿各一半资金，不是各5%。每个方案、周期和 L5/A5 共28项检验，逐日配对 Newey–West 主 lag=5，双侧正态近似 p 值，统一 Holm 校正；lag=1、10为敏感性。风险差使用非循环移动块，长度10日、5,000次、种子20261109。[决定 D24](../../decisions/2026-11-09-szse344-factor-comparison.md)、[基准登记](2026-11-08-model-szse344-baseline-registration.md)、[统计实现](../../因子/algobench/src/algobench/ml/szse344_comparison_metrics.py)

原始 [D24 JSON](2026-11-10-model-szse344-factor-comparison.json) 的本次本地 SHA-256 为 `f08b5f8c9efca9f7ac957e1ddf3249d162d19b52d58834a8d8f1975848765d65`。本次直接从 `evaluation.comparisons.*.*.lanes.{L5,A5}.daily` 重算28项旧、新、差均值及 HAC lag=5、Holm：均值与逐日差最大绝对误差为 `1.78e-15`，Holm 最大绝对误差为 `1.53e-16`。这是对保存结果的有界算术复核，不是重训或重跑原评价。

Development 已参加基准选参；D24 是折外预测上的研发比较，不能称为新的独立盲测。G2 组有效也不证明九个族各自有效。当前没有可据此宣称的“单族样本外增量排名”。[D24 §8](../../decisions/2026-11-09-szse344-factor-comparison.md)、[原结果报告](2026-11-10-model-szse344-factor-comparison.md)

## 2. 已计算候选：哪些真的改善过 baseline

均值和差值单位均为 bp/日。表中点估计来自上述原始 JSON 的逐日数组；p 值来自同一 JSON 的 `evaluation.holm`，并已独立复核。

| 方案 | 11:30 L5 增量 | 11:30 A5 增量 | 收盘 L5 增量 | 收盘 A5 增量 | 证据判断 |
| --- | ---: | ---: | ---: | ---: | --- |
| G1 个股历史状态与交易约束 | +1.039 | +2.330 | +4.536 | +4.082 | 四项均为正，均未通过 Holm；可保留为研究对照 |
| G2 隔夜、竞价与持仓成本 | +1.327 | **+9.146** | **+5.680** | **+11.270** | 后三项通过 Holm；优先复用现成预测 |
| G3 算法流与同业传导 | −1.528 | −2.211 | −4.518 | −2.292 | Rank IC 提高但四个主档收益下降，不能据 IC 认定有效 |
| G4 期货与ETF信息 | **−6.283** | **−6.563** | −4.160 | −6.409 | 11:30 两项显著下降，不支持原样整组追加 |
| G5 市场与行业状态 | **−7.470** | −2.777 | −7.095 | −5.962 | 11:30 L5 显著下降，不支持原样整组追加 |
| G6 公告事件 | −1.350 | −1.865 | **−3.220** | −2.919 | 收盘 L5 显著下降 |
| 全六组联合 | −5.131 | +1.076 | −1.040 | +1.245 | 四项均未通过 Holm，G2 的改善没有在联合方案中保留 |

粗体表示 Holm p<0.05，包括负向结果。组结果不能一次否定组内每个族；参数冻结下未发现增量，也不等于完全没有信息。[原始结果](2026-11-10-model-szse344-factor-comparison.json)

| G2 主档 | 旧均值 → 新均值 | 增量 | Holm p |
| --- | ---: | ---: | ---: |
| 11:30 L5 | 38.247 → 39.574 | +1.327 | 1.0000 |
| 11:30 A5 | 9.047 → 18.193 | +9.146 | 3.1042e-7 |
| 收盘 L5 | 34.021 → 39.701 | +5.680 | 0.042702 |
| 收盘 A5 | 23.797 → 35.068 | +11.270 | 1.6188e-6 |

原结果中，G2 两个 A5 和收盘 L5 的五季度、五套树、五种子配对方向均为正；11:30 L5 只在两个季度为正。G2 11:30 A5 的 Sharpe 从2.72升至5.46，收盘 A5 从6.60升至9.06，但收盘 A5 最大回撤点估计由−2.91%变为−3.62%，回撤差的区间跨零。额外扣20 bp后，11:30 A5 新方案仍为−1.807 bp/日，收盘 A5 为+15.068 bp/日；这只是统一费用压力情景，不能代替当前实际成交和规模约束。[原始 JSON 的 `lanes`、`trees`、`seeds`、`extra_cost_A5`](2026-11-10-model-szse344-factor-comparison.json)

## 3. G2 的准确列清单与签收来源

G2 是原344列加34列，共378列。输入指纹为 `55e1018f523939f6838d537d520335d32e57bc9e636e5fa1997414248e6be93d`。下面的编号为族内变体后缀；完整 ID、列名、变换、缺失规则及每个对象 SHA 都在原始 JSON 的 `dedup.frozen.schemes.G2`。应按该冻结对象读取，不能重新把所有 `computed` 列直接拼入。[冻结列清单](2026-11-10-model-szse344-factor-comparison.json)

| 族 ID（省略 FAM-） | 保留后缀 | 新列数 | 来源编号 |
| --- | --- | ---: | --- |
| AUCTION-IMBALANCE-001 | 01、02、03、04、06、07 | 6 | S1 |
| AUCTION-INSTABILITY-001 | 01、02、03、04、05 | 5 | S2 |
| AUCTION-REVISION-001 | 01、03、04、05 | 4 | S1 |
| CLOSE-CONCENTRATION-001 | 01、03、04、05、06 | 5 | S3 |
| CLOSEAUC-RESID-002 | 01、02、03、05 | 4 | S1 |
| GAP-REJECTION-001 | 01 | 1 | S4 |
| GAP-STATE-001 | 01、03 | 2 | S5 |
| PREV-CLOSE-001 | 01、03 | 2 | S3 |
| TPLUSONE-GAINMASS-001 | 01、02、03、04、05 | 5 | S6 |

以下目录内的 `szse-2024.parquet`、`szse-2025.parquet` 为 D24 实际绑定对象；后续重新训练需另核所需日期及市场，不能据目录名推定全期覆盖。

| 来源 | 历史签收目录 |
| --- | --- |
| S1 | `/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch3a/fc-batch3a-20261105-r01/runs/full-r15-r02/values/` |
| S2 | `/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch4c/fc-batch4c-20261107-r02/instability/values/` |
| S3 | `/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch2/fc-batch2-20261103-r01/values-r02/` |
| S4 | `/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch4c/fc-batch4c-20261107-r03/values/` |
| S5 | `/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r02/values/` |
| S6 | `/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch2/fc-batch2-tplusone-20261104-r01/runs/round15-r01/values/` |

**Round21 的意义是修订后 GAP 数据可用，不是新增盈利证据。** 原始签收 `status=verified`，接受 GAP-01/03/05，683日、3,517,578个两市股票日，六个值对象。GAP 只允许事件时刻严格早于09:35，双边盘口鲜度≤15秒；接收时刻不作为缺失条件。原始状态有效3,432,236行，缺失85,342行；+1为339,685、−1为258,380、合法0为2,834,171。竞价确认、单边、陈旧等原因分别保存。测试直接覆盖09:35边界、恰好15秒、缺失原因、未来扰动和历史不含当日。它证明的是冻结合同内的因果边界，不证明历史实时接收延迟或实盘可得性。[Round21 原始签收](../../research/factor-candidates/reviews/2026-11-07-batch4c-round21-acceptance.json)、[实现与测试](../../scripts/tests/test_factor_candidates_batch4_round21_compute.py)

GAP 必须使用 r03；INSTABILITY 和 VOL 继续使用 r02。GAP r03 不能替代另外两族的源。GAP-STATE 来自另一条 batch1a r02：764日、3,928,502股票日的签收与覆盖核对，不是 GAP-REJECTION 的同义副本。[GAP batch1a 原始签收](../../research/factor-candidates/reviews/2026-11-02-batch1a-gap-acceptance.json)、[D24 版本解析](../../scripts/szse344_d24_inventory.py)

第4a批的 BASIS-IM、BASIS-LEAD、MARKET-ABSORB 共9个市场变体也已签收683日；原生 `values/market.parquet` 位于 `/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch4a/fc-batch4a-20261106-r01/`，SHA为 `222e8ecff67182518ad676ade4978c8f5433a00160cabc02ad283e270712976f`。前缀和未来扰动各90/90通过，但它们所属的 G4/G5 没有正向模型增量证据。不能因其高频来源或计算通过，就优先于 G2 接入。[4a 签收 JSON](../../research/factor-candidates/reviews/2026-11-06-batch4a-acceptance.json)

## 4. 现成结果能怎样接入当前 baseline

### 可立即复用的历史绘图数据

本地原始 D24 JSON 已含两个周期、七方案、L/A四档的旧、新、差逐日数组，日历在 `evaluation.days`；核心入口为 `evaluation.comparisons.{morning,close}.{G1,…,G6,joint}.lanes.{L1,L5,L10,L20,A1,A5,A10,A20}.daily.{old,new,delta}`。这些值可以直接画 **D24 原口径的深市研发 OOF 对照**，不需服务器、不需训练。但它们不是当前底仓日收益，不能直接拼到当前底仓曲线或把两个收益序列相加。[原始 JSON](2026-11-10-model-szse344-factor-comparison.json)

### 当前底仓回放所需的是逐股预测

G2 两周期共50个 OOF 成员的对象凭证在 `signed_oof_inventory.receipts`，筛选 `comparison.scheme == 'G2'`。每份有 horizon、tree_id、seed、iteration、input_hash、prediction.path、SHA-256、bytes、prediction_rows。它们位于 `/home/wangly/hdd-store/outputs/sirui/szse344-d24-p1-20261109/oof/`。例如：

`G2--close-t330-25e7bb54e67326f1-20260918.parquet`，876,565个股票日，4,106,657字节，SHA-256 `115def9122dc3da3a3651d7171a825429a63573f1522a878a88f9b6ede57ca86`。

顶层 `oof.json` 签收 SHA 为 `0c4e82d4731820d14b6a3843af6c01989a94d4542cc05a2f545fb74eb5f4d49d`，`frozen-dedup.json` 为 `6a9e80c01a54287337ad25ae09f58dea537f45873733b604fc5e431601da09bc`。先核这两个身份，再逐成员验签并核对日期/股票键；不能只凭同名文件读取分数。[预测凭证](2026-11-10-model-szse344-factor-comparison.json)

| 可复用函数 | 作用与接入边界 |
| --- | --- |
| `report_szse344_d19.read_oof`、`keys_for_blocks` | 读取签收分数，强制float32、有限值、行数及日期/股票顺序完全一致；可复用读取合同，不调用该文件的旧超额收益评价入口 |
| `evaluate_szse344_d24.load_ensemble_members` | 核对固定五树×五种子的完整成员、轮数及输入指纹 |
| `evaluate_szse344_d24.compare_member_sets` | 以float64平均成员分数；可复用集成及配对思想。它内部评价仍走D20/D23，不能当作当前底仓回放 |
| `baseline_base_sources.select_predictions`、`model_days` | 现有逐日逐市场分数接入及 `ExecutionDay` 构造位置。增加候选身份时应沿用原键和缺失语义 |
| `baseline_base_sources.window_rows`、`replay_month` | 复用原成交窗和顺延证据；候选改变入选股票后，需要重新核对原顺延切片覆盖，不能假定旧选股的顺延结果覆盖全部新选股 |
| `baseline_base_evaluation.select_market`、`evaluate`、`verify_rows` | 复用当前成员资格、库存、底仓及T增量账簿、合并/分市场排序和金额恒等式 |

已读取对应[OOF读取代码](../../scripts/report_szse344_d19.py)、[D24评价代码](../../scripts/evaluate_szse344_d24.py)、[成员网格测试](../../scripts/tests/test_evaluate_szse344_d24.py)、[当前底仓来源](../../scripts/baseline_base_sources.py)和[当前底仓评价](../../scripts/baseline_base_evaluation.py)。本次没有执行这些函数或重新运行测试。

当前 baseline 的评价期为566日，分为308日 OOF、176日已看、82日未看，研究价值按 `W_t=B_t+累计T增量` 计算，股票来自当期中证2000底仓。D24 只有深市308日的现成新分数，因此直接接入时有三条明确边界：[当前 baseline 实施](2026-11-16-csi2000-baseline-implementation.md)、[收益定义](2026-11-16-notional-base-position-baseline.md)

1. 可以先在同一308日、同一底仓和F1–F9口径下做配对回放；结果应称“当前口径的研发 OOF 比较”。即使收益变好，也不能提升为独立盲测结论。
2. 若沪市保持旧分数、只替换深市G2，必须注明“沪市旧模型＋深市G2”的混合身份。合并排序时沪深的相对分数和入选市场占比也会变化；分市场与合并排序分别评价，不能把混合模型结果称为两市G2验证。
3. 深市2025-10-09以后的G2分数、沪市G2分数及相应模型训练/推理尚未由本次原始签收证明。现成因子面板不等于现成预测。要扩到566日/两市，需要另行冻结训练和评价范围；此前看过的测试数据不能重新命名为未见数据。

## 5. 尚未生产的八个族：高频扩展的具体缺口

以下顺序按能否复用现成数据、是否真正增加机制信息安排，不代表预期收益排名。八族都没有已冻结的变体ID、签收数值或相对baseline增量结果。每行定义来自当前族文件，复用函数还需在实施前做对应数据样本和性能核对。

| 候选 | 具体新增信息 | 已有输入/可复用能力 | 不能直接运行的缺口 |
| --- | --- | --- | --- |
| [XDAY-RETENTION-002](../../research/factor-candidates/families/FAM-XDAY-RETENTION-002.yaml) | 历史买向、卖向算法流在11:29/收盘/次日开盘的价格留存先验 | 既有因子、日线、分钟源；`SignedMinutes.frame`、`history_z`，无需恢复逐单成交 | 要冻结方向/强度列、历史窗口、最少样本、近零分母和成熟日期；次日开盘未实现的历史样本不能提前进入 |
| [INDUSTRY-LEADLAG-001](../../research/factor-candidates/families/FAM-INDUSTRY-LEADLAG-001.yaml) | T−1选出的同业前三股固定篮子，历史市场beta及篮子载荷扣除后，早盘尚未吸收的价差 | 日线、PIT行业、股票/指数分钟；滞后行业映射、同步分钟读取和历史归约 | 固定宽基、复权、回归缺失/秩不足、ADV有效天数及同值排序尚需冻结；不能按当天涨幅选龙头 |
| [EXEC-LOAD-001](../../research/factor-candidates/families/FAM-EXEC-LOAD-001.yaml) | 每笔真实主动成交金额×正式union证据，买正卖负，再除过去20日ADV（至少15日） | `build_mechanism_evidence`、正式主动方判定、价格单位合同、容量归约 | 要签收逐笔到订单ID的一次性金额关联及09:35前成熟mask；344/340汇总列不能反推出金额，也不能用f54×总成交额 |
| [EXEC-PACE-001](../../research/factor-candidates/families/FAM-EXEC-PACE-001.yaml) | [09:33,09:35)识别加权主动金额占比减[09:30,09:32)占比 | 与LOAD共用成交归因；成员可观测mask和时间窗接口 | 两段识别成熟度必须可比；末段未成熟不能填零冒充减速，中间一分钟不进入主量 |
| [RESPONSE-SLOPE-001](../../research/factor-candidates/families/FAM-RESPONSE-SLOPE-001.yaml) | 30个10秒箱中，算法净金额/ADV与扣除同业的中价收益的描述性斜率 | LOAD金额归因、报价、PIT行业；已有union和成熟mask | 至少20有效报价箱、10个有算法成交箱、非零x方差；需同步同业10秒价量归约，现成分钟端点不足以代替 |
| [RESPONSE-RETENTION-001](../../research/factor-candidates/families/FAM-RESPONSE-RETENTION-001.yaml) | 算法冲击后30秒保留比，买卖向分开；事件标签在箱结束时冻结 | 正式识别和报价核心可复用 | 必须得到事件当时的前缀识别分数；不能用09:35整窗分数反定义早先事件。事件≤09:34:30、至少2个、位移≥1 tick |
| [RESPONSE-REFILL-001](../../research/factor-candidates/families/FAM-RESPONSE-REFILL-001.yaml) | 冻结对侧五档绝对价区间，后10秒全体新增被动量减撤单量，相对真实消耗量 | 生命周期、订单/成交/撤单、固定价格单位 | 需前缀标签、价区间追踪和数量守恒；不能只把f125窗口由1秒改10秒。事件≤09:34:50，方向有效事件≥2 |
| [AUCTION-WITHDRAWAL-001](../../research/factor-candidates/families/FAM-AUCTION-WITHDRAWAL-001.yaml) | 完整竞价撮合后原队列的真实撤回，区分成交退出 | `FormalLifecycleReplay.consume/finish`、沪市公开订单事实、竞价身份核对 | 需09:15起完整生命周期、可核订单键、撮合完成判定和原余额。09:30起输入或快照摘要无法恢复原队列 |

已有正式union使用订单轴和可观测状态，原始bank分支对可观测成员取最大值；实际分支要跟随当前正式模型合同，不能用校准概率式或别的市场分支替换。`formal_engine._scoring_horizon_mask` 处理的是成员的截止成熟性，不提供上述RETENTION/REFILL所要求的全历史事件前缀标签。[正式union实现](../../因子/algobench/src/algobench/formal_proxy_bank.py)、[正式引擎](../../因子/algobench/src/algobench/formal_engine.py)、[生命周期实现](../../因子/algobench/src/algobench/formal_lifecycle.py)

可复用分钟、日线和行业源的具体签收索引，以及上述函数为什么只能部分复用，已有[剩余族输入评核](../../research/factor-candidates/reviews/2026-11-05-round17-remaining-families.md)。该旧评核包含13族，其中5族已经进入后续签收；本报告按当前YAML只把8族列为未生产。不能照旧文再把已生产的 BASIS-IM、BASIS-LEAD、MARKET-ABSORB、GAP-REJECTION、VOL-LIMITROOM 计为新增工作。

实际扩展可分三段：先做无需逐单重建的XDAY与INDUSTRY；再围绕统一逐笔金额归因开发LOAD、PACE、SLOPE；最后处理需要事件前缀和原队列的RETENTION、REFILL、WITHDRAWAL。LOAD/PACE/SLOPE应共享输入，避免分别重扫同一批L2。每段都先冻结定义、版本、因果样本和评价范围，再生产与比较。此处只给研究优先级，没有把旧估算当作全期工期承诺。

## 6. 重复、否决及待数据候选

D24 是170个基础变体同ID替换，排除5个已登记不可入模项得到165个候选，再按Development值去重22个，最终143列。原344列全部保留。去重不依赖收益选代表，也不表示被删列没有任何独有信息。[输入解析的 `EXCLUDED` 与优先级](../../scripts/szse344_d24_inventory.py)、[原始去重记录](2026-11-10-model-szse344-factor-comparison.json)

G2中特别容易重复接入的是：

| 候选 → 保留代表 | Development Pearson r | 共同有效股票日 |
| --- | ---: | ---: |
| AUCTION-IMBALANCE-05 → 01 | 0.997897 | 1,200,197 |
| AUCTION-REVISION-02 → 01 | 0.996433 | 957,929 |
| CLOSE-CONCENTRATION-02 → 01 | 0.989368 | 1,204,284 |
| GAP-REJECTION-03 → 01 | 0.992266 | 1,186,839 |
| GAP-REJECTION-05 → 01 | 0.959996 | 1,033,981 |
| GAP-STATE-02 → 01 | 0.986385 | 1,207,519 |
| PREV-CLOSE-02 → 01 | 0.998931 | 1,204,284 |

INSTABILITY-02没有在最终Development去重中剔除；不能根据更早全期高相关表擅自删掉。COMMONFLOW-02/03/04/08由01代表，06保留；MARKET-ABSORB-02/03均由01代表。Round21全期两市GAP-01/03的r=0.984933，与D24深市Development的r=0.992266属于不同样本，不能互换。[完整22项 `dedup.frozen.removed`](2026-11-10-model-szse344-factor-comparison.json)、[Round21签收](../../research/factor-candidates/reviews/2026-11-07-batch4c-round21-acceptance.json)

以下候选不能计为“已有效且待接入”：

- [AUCCARRY-SILENT-001](../../research/factor-candidates/families/FAM-AUCCARRY-SILENT-001.yaml) 已按项目交易规则核对否决，拟观察的9:25–9:30交易所新增申报与该合同不符。不能改名后再次生产同一观测对象。
- [ETF-ARB-002](../../research/factor-candidates/families/FAM-ETF-ARB-002.yaml) 为 `parked`，已查Doris路径没有确认的IOPV字段，其他接口不在该结论范围内。它是数据未满足，不能称为回测失效。
- [STYLE-EXPOSURE-001](../../research/factor-candidates/families/FAM-STYLE-EXPOSURE-001.yaml) 和 [LIMIT-CAGE-003](../../research/factor-candidates/families/FAM-LIMIT-CAGE-003.yaml) 仍为 `idea`，没有签收列或模型增量；历史收益动量与PREV-PATH重复时不能包装为新的供应商风格暴露。
- G4/G5/G6的某些整组增量显著为负，结论只适用于D24冻结模型和比较口径。它们的原始因子仍有研究用途；任何逐族排除或组合修改，应另行冻结，不能事后挑出好看的组合再当预注册检验。

## 7. 交付与保留

本次新增且只新增本报告1个文件，预算64 KiB，消费者为因子扩充实施与baseline对照任务；唯一保留源为仓库报告目录。没有生成临时数据、模型、测试目录或服务器材料，释放文件数及释放字节均为0。已有工作区材料未改动。提交、推送和后续运行由主任务统一执行，本报告不宣称这些动作已经完成。

本次已核对G2的50份预测完整身份，并复用现有底仓与成交代码完成共同308日的配对重放。新旧结果和差额使用相同底仓、日历、资金和成交口径，具体范围与局限见[比较报告](2026-11-16-baseline-g2-comparison.md)。新增高频候选目前只整理定义与数据要求，不进行因子取数、计算或训练。

本次参考：research、shuorenhua。
