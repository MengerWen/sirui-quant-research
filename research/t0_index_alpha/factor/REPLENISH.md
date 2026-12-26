# 压力衰减与十档补量

## 函数级复用与冻结假设

| 原件及函数 | 核对结论与采用方式 |
| --- | --- |
| t0_modular/track_a_factor_factory.py 的 f132，t0_eval_fixture/wave3_bridge_exporter.py 的 f3_wick | 前者是补单与撤退差，后者含分钟级冲击恢复。两者都不能证明本次两个等长窗口的金额方向和双侧股数。快照不识别撤单、排队或真实主动单。 |
| day_intents.inputs、_batches、_write，window_signal.verify、_parse、_derive | 沿用原表、实收序号、连续性、成交额量纲、四板名册、整时点切批及分片写入。_derive 只输出 15 秒总额，另按原权重分半，核对分段之和。 |
| sources.read_day、_lookup，adapter._concordance | 沿用 W1 book 三锚点丢量恢复率，以逐帧原始 E、R 精确接入，验证与旧核等价。取同号绝对值较小者，独立于近档与深档金额差。 |
| standalone._priority、decay.inner_days、decay.probe | 事前双侧、同市场同板块同刻排名。复用原 30 日内折成熟边界和四期限费用时钟。新增的锁板标签只在冻结后派生。 |
| accounting.fingerprint、day_intents.contracts | 原始两账为 20、471。W12 待核算 12 项，签收文件 factor-w12-registration.json 摘要 6e62d192995552bfa6f63a73f624dbe19826b3fdac9648391bac8bf7b32d0360。历史聚合账未保留每一项经济定义，不能据此声称从未尝试。 |

假设卖压减弱且买档股数相对恢复时，买先有方向信息。买压减弱且卖档相对恢复时，卖先有方向信息。固定沿用 15 秒窗，按实收时间平分，不寻优。对每段按上一帧买卖一档和区间量价推算带符号金额。先段净卖、后段净卖减少的部分除以全窗成交额，方向为正。先段净买的镜像方向为负。跨零只计原压力减至零。两段都有观测但全窗无成交，衰减为零。

三个时点为决定前 15 秒、7.5 秒及决定时。每侧恢复率为补回股数除以首段减少股数，截在零到一，未减少计零。买侧减卖侧的净恢复率与衰减同向才计分。板块和行业对照分别给出同时点同市场同板块剔除自身后的同伴均值和数量，行业再限定同一事前行业；同行缺失保留空值。对照不改申请。

完整开发期在各自市场板块、方向与时段检验。扣除双端成本后相对同步同伴不能提供独立增量，或卖先收益被未回补风险抵消，都能推翻该假设。缺证、未平不得从分母排除。小样本只验实现。

## 单日接口

使用 DAY_INTENTS.md 的 Python 路径和同一份 manifest.json、roster.json、两市事前表。允许全部开发日，逐日独立执行。原输入目录内另外签收 context.json，键为 day、manifest、book、industry、mapping_date。manifest 为原清单 SHA256，book 为同日 W1 book.parquet 的 SHA256。缺书面签收的深度必须将 book 设为 null，仍输出所有事件与 missing_depth 计数。industry 为原码到行业标识的映射，mapping_date 为决策日前已知的映射日期，无行业证据时给空对象和 null。调用方须独立核准来源、上一个已知行业快照和两份摘要。行业来源可缺。

book.parquet 按 sources.COLUMNS["book"] 排列。日期、市场、代码为字符串，三个时钟及买卖十档总股数为 int64，independent_r 和 covered 为布尔值。只需原窗口三个锚点对应的真实快照，重合者由来源端去重。每个锚点取逐帧路径中实收不晚于该时刻的最后一帧，核事件、接收、可用时钟及不超过半窗的鲜度，按原码、E、R 取股数。末帧两侧合计分别与逐档股数核对。与 W1 等价的条件是三个原始实收锚点也是该时刻最后可用帧。若原帧晚到、同 R 冲突或缺少半段，保留拒绝行，不退回更早帧。

```sh
python -B -m research.t0_index_alpha.factor.replenish \
  --input "$pre" --out "$separate_output" --day "$day" \
  --manifest-sha256 "$external_manifest_pin" --context-sha256 "$external_context_pin"
```

重复同一命令校验重入。使用独立输出根。identity.json 绑定输入、版本与批大小，receipt.json 最后发布，包含每片 SHA、拒绝计数与候选试验签名。中断后重新计算并与已存在分片核对。单线程整时点切批，一天内常驻十档股数索引。按 resident_linear 模型以日内深度行数和最大日核容量，实际尾盘密度、同参速度门与账户共享深度需独立验证。

- 新字段为 early_rmb、late_rmb、pressure_fade、recovery、score、amplitude_bp、depth_sha256。分数与个股事前波动率相乘还原幅度，缺波动率不补。board_sync_mean、industry_sync_mean 及各自的 _n 列仅供同步对照。
- window_complete_ns 只记录原窗口完成时刻。没有新组合独立完成回执，signal_completion_proven 为 false。研究申请由 rank 和 eligible 标明，不能直接授予交易资格。
- 冻结后用 replenish.requests(out, day, receipt_sha256) 取有序意图。给执行端的键是 date、exchange、code、decision_ns、event_id、side、rule、intent_id、evidence_sha256。read_post 由执行端独立验签，沿用 DAY_INTENTS.md 的合并时窗，另给当日原价 upper_cents、lower_cents。调用 replenish.labels(intent, post) 或按原折表调用 replenish.inner_labels(days, test_start, out, pins, read_post)。后者只消费外折之前的 30 个校准日。
- 卖先的 upper_no_repurchase 仅在退出扫单实际选中的十档帧上，买一为涨停价且卖侧空时为真。买先 lower_no_sale 对称。D_minus_cents 和 D_plus_cents 是该锁板时刻的余股毛尾损，分别按涨停回补所需金额减实际卖出金额、实际买入金额减跌停卖出金额计算，取非负部分。它们不代表实际平仓或整户结算。费用仍单列，避免重复扣款。缺价格、无新帧、无申请或已过时段不推断锁板，未平净额为空。
- 15、30、60、120 秒持有期各按买先和卖先登记，合计八项待核验签名。未做统计检验，主矩阵与 BH 试验增量均为零。

## 本机复现

按 DAY_INTENTS.md 运行 Windows 测试入口，将测试路径指定为 research/t0_index_alpha/factor/test_replenish.py。test_same_tick_across_batches_and_industry 的临时目录中，in 为完整合成来源，out 为独立冻结结果。test_replenish.source(root) 返回两份输入摘要。
