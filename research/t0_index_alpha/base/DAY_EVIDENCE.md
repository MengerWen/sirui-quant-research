# 盘前名册与时钟证据 v1

## 冻结口径与函数级复用

本机单进程只验签脱敏 JSON。先生成 plan.json 固定派单、脚本、输入摘要、日期、前日与参数，再验证旧签收件。一次读取每份签收件，同时产出两市逐日证据和急涨段覆盖，不打开行情、分数或账户。轻量索引无需 C++ 内核。

- prior_roster.previous/read、capacity.projection.DAYS 和 gate.publish 负责开发期、父件验签和不可覆盖写入。保留原始证券码，capacity.usable_codes 检查 2025-02-17 换码边界。参考名册来自同一 W14 批次，保留各日来源版本与父件摘要，未签收日为 null。
- preopen_evidence.check_day 共用一次验签得到的上市、停牌、风险标记和前收波动率集合。行业仅限制需要行业的路径。停牌仍在上市池。日总量、成交、打分、未来停牌或下游申请不会进入盘前筛选。
- model@0a0c905ec frozen_rank.freeze、coverage、读取 NEW 的一致缺失掩码与 B/D 旧键。复用签收的分板计数和排名文件摘要，免重排。六路新分同掩码，要求 B、D 有限集合异或为零，以 new_finite 减 D_new_only 求八路共同数，交叉验 D_finite 减 D_old_only。深市 00/30 分开。沪市在此原件中未知。
- exec@d8077e5e 的三个深市日期仅是两标的前置条件探针。保留样本范围和未覆盖项，不能推断全日成交。复用 morning 的北京时间常量、来源校验与 leg 的时间条件。决策后帧只核时序，成交仍交原撮合器。

## 交付

在工作树根目录使用 PREOPEN_EVIDENCE.md 对应环境，设定任务目录环境变量后执行下列命令。只消费本单四份原件。plan、receipt 文件在 base/.pytest_cache/w16/daily-v1/，保留 plan 后可中断重入。变更代码用新目录。

```powershell
$task='E:/MG/_TaskRuntime/sirui/active/t0-index-alpha-20261226'
python -B -m research.t0_index_alpha.base.day_evidence plan $task
python -B -m research.t0_index_alpha.base.day_evidence build $task
```

## 下游接口

调用 day_evidence.consume(Path(receipt), 外部签收摘要)[日期][市场] 一次验签后按键读取。原日历 2024-07-01 至 2025-09-30，市场 XSHE、XSHG。日行中的 reference.whole_day 绑定两市整份父件，分市场计数只做对账。historical_pools 是历史分数覆盖，ranking_pin 是 frozen_rank.fingerprint 返回的日计划内容摘要。源日期有记录也不代表发生过申请。null 表示未知，proven_ready_count 只数已证明的行。

在持有明细的原机上，day_keys.project 接收 W15 五类独立签收包、当日有效父码及绑定，另传 supplements 和独立 expected，按种类映射原始 JSON 字节与 SHA256。必须由上游独立签收，不能用待验文件自签。见 test_day_evidence.packet 与 clock。每包绑定 schema、date、kind、markets、dated_sha256。证券键有序去重。markets 指明签收覆盖的市场，未覆盖市场保持未知。pools 传入八路各自有限键，requests 为去重申请键，签收 [] 才表示零申请。signals、frames 各自逐股记录，保留原池外的键，另取共同池。上市池保留停牌，core 只取有证据的未停牌、风险状态已知、前收波动率可用证券。该接口不修改 join.score_feed.verify 的签收要求，不能替代其持仓或成交凭证。

## 原机最小取证顺序

| 阶段 | 可恢复范围和仍需的原件 |
|---|---|
| 名册与停牌 | wenjie 已签七日按 W14 receipt_sha256、dated_file_sha256 回验。T−1 instrument_daily 的上市区间只有日精度。另需该日生效、09:30 前已发布、接收及可用的完整主档、停复牌与风险通知。日终成交量标记和事后退市状态均不能补实钟。前收波动率、行业月末快照另按 PREOPEN_EVIDENCE.md 逐包核。 |
| 五分钟输入 | wangly /tmp/wangly-t0ia-model-w20/full/plans/<日>.json 可核原池和共同池，先核 lock 与逐日 ranking_pin。上游 W19 archive/<日>.json、events/<日>.parquet、legacy/<日>.json 按签收、页脚日期、换码、空值核键。见 0a0c905ec frozen_rank.py。先查单日原特征签收与父件序列，只有值和 09:35:05 标签不能推出当时可得。 |
| 实收与完成 | 按 FLOW.md、CLOCKS.md 分市场查委托、成交、撤单、报价各自完整序列、事件上界、独立采集接收上界和时钟校准。事件严格早于 09:35，最迟接收不晚于特征完成，再核预处理完成和推理结束均不晚于 09:35:05。依赖摘要须覆盖所有额外输入、初始化和折版本。独立原始运行日志若从未保存，事后无法恢复当时完成时点，重跑只测回放。 |
| 决策后帧 | W18 是深市三日两股决策前探针。另需同场次已签十档原序列和独立水位，保留无帧与同序冲突。首个合格帧满足事件晚于决策且不晚于实收，实收位于 +3 至 +6 秒闭区间。成交数量、费用、回执延迟及库存仍独立验收。 |

时间统一为北京时间日内整数 ns。原字段精度须保留，不能从 Arrow 的 ns 容器反推采集分辨率。仅当原精度及同步误差下边界关系仍成立才签 precision_certified。接收端异日回填、序列不全、只有推演时钟均留空。定时证据只证明相应阶段，后帧缺失不反向改变盘前或决策键。本次仅消费本地脱敏件，不声称上述远端文件仍在线。
