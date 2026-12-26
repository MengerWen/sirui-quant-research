# 名册和历史预测的可得性核对

## 复用评核

| 既有函数或签收件 | 本次用途和边界 |
| --- | --- |
| prior_roster.previous、projection.DAYS、read_day | 沿用 308 个交易日和首日前日 2024-06-28。原机可由 read_day 核父件和来源后给出原码。本机只验 w14 匿名签收，不传名单。 |
| prior_roster.read、capacity.day_source._unique、usable_codes、codes_digest | 复核外部摘要、唯一键、日期有效原码和有序数组。错期别名在新证据中直接报错，原件不重写。 |
| morning.evidence、OPEN、factor.day_intents.inputs | 复用独立实收和来源摘要要求，以北京时间 09:30 前为严格盘前测试。因子入口接受恰好 09:30，此处按 morning.clocks 单列更严格的子集。既有因子入口不验证跨日发布时间、停牌和行业版本。 |
| gate.publish | 在独立目录原子签收匿名结果。按日仅保存计数和摘要，重入要求内容相同。单线程，内存为小型控制件与一日键集。 |

测量对象是已有证据覆盖。已知未提供和真实业务状态未知分开记录。时间不以文件时间、提取时间、标签时点或重跑耗时推算。

## 现有证据

本机只读授权的匿名签收及源码。外部摘要固定在 preopen_evidence.PINS。没有打开跨期母件、预测正文或行情页。记录的是可复核的证据下限。

| 对象 | 原件能证明 | 缺口及限制 |
| --- | --- | --- |
| w14 名册 | base-w14-verified.json 指向 w14_batch.json。7 日原码 35,767 条，去 6 条错期原码，留 35,761 条。按前交易日上市区间筛选，退市日仍保留。 | 301 日无该项签收。前日截面不能补出当晨新上市、临时停复牌、ST 或盘前发布时间。七日两市无一行带独立可用时钟和 sigma。 |
| w13 历史预测 | base-w13-verified.json 绑定历史汇总日期和归档摘要。D4b/B0 各早盘、收盘共四份，日期轴均为 308 日。发布清单见 wangly 的 outputs/sirui/published/d4b-344-b0-predictions-20261207/。 | 仅有汇总日历和容器身份。w9 的 344 列严格时钟未证，w10 的 2024-09-30 实物核对也没有当时推理完成时间。现有日期、代码、分数和原始分数不能还原它。 |
| 前收参考 | model-close-sources-verified.json 与 model-w8-receipt.json 对应 0bdf59a34 的 model/marked.py:37,131–172。仅 XSHE 的代码、日期、收盘价。9 月 25、26、27、30 日分别是 9 月 26、27、30 和 10 月 8 日的前日。 | 只能定位日片，未证当时发布时间、两市覆盖、连续历史及公司行动口径。不能用当日盘后 close 给当日上午定标。 |
| L1 字典 | 因子/algobench/src/algobench/anchors/l1_io.py:44–57,158–186 给出 instrument_daily、daily_bar、st_status、share_structure、adjustment_factor 的字段和单日网关。 | 允许投影中没有历史发布或订阅接收时刻。instrument_daily.status 不代表停牌通知。scripts/t0_stage0_inputs.py:266–288 的当日 daily_bar 与 ST 联表为工程原料，不证明盘前可见。 |

## 预测池为什么会漏掉盘前证券

D4b 生产提交 f771e1bd8c48f949fbfd6b4d8225c84e64fc696b 的因子/algobench/experiments/stage1c/ 下，d4b_buy.cpp:164–171,216,247–251 同时重建 B0，B0 两份摘要与 1886a1e5b 的原输入一致。inputs.hpp:373–376 绑定 quotes-v3 collection.json 的摘要 75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5，与历史报告 2026-11-04-model-szse344-labels-v2b-v3.md:97 一致。

- scripts/prepare_szse344_model_inputs.py:258–266,280–300 取当日 L1 日线。algobench/anchors/l1_fetch.py:188–241 的停牌代理为成交量填零后不大于零。scripts/measure_szse344_quotes.py:218–233、prepare_szse344_labels.py:49–54、produce_szse344_quotes.py:262–277 把核对过的标记送入标签。inputs.hpp:491–498 读取标签。
- dev_physical.hpp:120–144,165–177 用停牌已知、未停牌且 entry 起点有报价决定输出键。algobench/ml/szse344_quotes.py:18,136–158 按源事件时刻找起点，允许回溯到 09:25。该键不证明 09:35:05 前真实接收或全链计算完成。
- 反例为两只在早盘观察完全相同的合成证券，午后一个始终无成交，一个成交 100 股。调用原函数得到不同日终标记，其他输入相同时该条件能改变筛选。此反例只否定从这一列反推事前状态，不能推断实际受影响证券数、收益大小或所有历史分数均迟到。独立盘前通知或决策前有实收的相应逐股证明可以重开核验。

## 可恢复范围与逐日验收

1. 前日收盘后可从已签收的交易日历确定 T−1，按当时已发布的版本计算历史截面、前收及流通股本。当前签收可复核名册代码与父件身份，不能直接证明当时已发布。先固定独立当晨全集，再核与前日集合的新增、缺失、上市和退市差异。状态未知、停牌和缺报价保留在母集。
2. 波动率口径分开。base/morning.py:235–261 要求 prior_closes 截至前交易日、有效观测、正值和盘前实收。模型 49c6cc492 的 model/shards.py:249–264 诊断分支以早盘相对标签调用 research/t0_modular/track_a_factor_factory.py:95–159，取严格过去 20 日同槽 RMS 并向板块收缩，有缺省先验。后者有数值不能证明前者可用。需要签收实际方法、窗口、价格及调整版本、有效观测、最后输入和计算完成时刻。
3. 行业使用历史申万一级月末快照。scripts/fetch_factor_candidates_references.py:143–200 记录米筐 sws、一级、历史模式，不用 latest 补缺。stage1c/io.hpp:43、inputs.hpp:99–100 绑定 fc-batch1a-rq-20261102-r01，清单 SHA256 为 1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db。生产选择以 n2_features.hpp:239–242 和 inputs.hpp:155–182 为准，使用不晚于上个交易日的最近快照。它和抓取脚本说明中的自然日严格小于规则不同。例如 8 月 1 日允许选 7 月 31 日，前提为该快照存在。快照日期不证明历史发布，需独立版本目录和接收记录。缺证仅限制依赖行业的路径。
4. 从 projection.DAYS 逐日驱动，首日前日 2024-06-28。原机先验物理单日分区和外部签收，再用 prior_roster.read_day 得到代码及绑定摘要。check_day 只接内存单日包和独立签收的摘要。binding 对应 w14 日回执的 parent_sha256、codes_sha256、dated_sha256。按来源核对日期、北京时间、覆盖、原码、发布时间、独立实收和可用时刻。来源不可用只影响对应计数。缺日仍保留，实际就绪未知记 null。新包格式见 test_preopen_evidence.packet，时钟为日期和日内整数纳秒。每份包的时钟应为整份内容最后水位，须由独立签收方核对原生记录与最新可用目录，程序不自行授信。
5. 该检查的 core 是未停牌、ST 状态已知及前收波动率可证的交集，with_industry 再叠加行业。两个计数均不授予交易资格。现有证据没有独立当晨全集，真实覆盖率无分母。历史收发、修订前版本和推理完成时钟如果从未记录，单靠日终数据和重跑无法恢复，只能另做带时钟的新实验。

## 本机复验

仓根、因子/algobench/src、lv2_snapshot_workspace/src、scripts 和 capacity@55b8ce2739 的 research/t0_index_alpha 加入 PYTHONPATH。传入原任务目录以及独立检出内已存在的忽略目录。命令固定验签本轮五个控制文件，日历结果不扫描业务数据。完整 base 联测另按 PRIOR_ROSTER.md 加入因子及原模型、执行依赖。

```powershell
$b = 'research/t0_index_alpha/base'
$s = 'E:/MG/_TaskRuntime/sirui/active/t0-index-alpha-20261226'
python -B -X utf8 -m research.t0_index_alpha.base.preopen_evidence $s "$b/.pytest_cache/w15_coverage.json"
python -B -X utf8 scripts/run_windows_pytest.py --log $log --timeout 145 -- "$b/test_preopen_evidence.py" -p no:cacheprovider -q --tb=short --basetemp $tmp
```
