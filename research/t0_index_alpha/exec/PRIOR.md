# 前日名册与独立上午退出诊断

## 函数级评核

沿用 assumed.universe 的证券代码形态与四板覆盖。真实盘前入口继续核盘前双时钟。prior_session_reference 只核独立锁定的五字段文件，不创建收包或就绪记录。读取端使用 t0_stage0/reader.hpp 的 parse、read_snapshot、load_with_intervals 和 physics.hpp 的 timestamp。Tape 在证券内按 R 归批，signal 仍以 D 前一秒截断，candidate 按 D 后 3 至 6 秒选入场帧。分板聚合原时钟与盘口质量，缺股保留。

复用主动十档扫单内核及 Leg 的金额和费用，保留原 Account.execute 的凭证准入。前日诊断只调用独立盘口扫单，不把假设喂入真实时钟。固定退出复用 closing_size 和已确认开仓回报、11:20 原有缓存，不重取第二份行情。沿用 assumed.table、sign、recover 的分表回读和重入，加上退出子单逐笔复算、按键联验与匿名汇总。单日原生缓存按证券数增长，Python 验签逐行读取，单路快照、四解析线程。

## 接入与下游

实验 receipt_flow_assumed_1s_exit1120_v1 仅为研究模拟，research_only=true、trading_eligible=false、preopen_verified=false。名册假设 previous_session_known。原有 assumed.py 独立盘前双时钟入口仍拒绝这类名单。名单没有历史实收或可用刻，不以零、交易日零点、文件提取时间或决策刻代填。

| 当日文件 | prior_date |
|---|---|
| 2024-09-25.json | 2024-09-24 |
| 2024-09-26.json | 2024-09-25 |
| 2024-09-27.json | 2024-09-26 |
| 2024-09-30.json | 2024-09-27 |

输入为同机已独立签收的 base 名册。传入独立核定的 roster.json 中 days[DAY].sha256，锁定 universe/DAY.json 完整字节。该文件严格只有 date、prior_date、source_sha256、scope、codes。scope 为 prior_session_reference。source_sha256 是前日源件的摘要，执行器检查格式并由名单摘要绑定，源件完整性由 base 核验。codes 取四板升序唯一六位代码，范围与 base.reference 一致。前日名单可能漏掉当日新上市股，也可能保留当日已退出者。无盘口的证券保留整组空结果。

在 OUT/prior_session_reference/receipt_flow_assumed_1s_exit1120_v1/{snapshot 或 synthetic}/DAY 下按顺序读三张 gzip CSV。仅消费 summary.json 完整签收的日片。关联键为 date、exchange、code、decision_ns、side。时刻均为北京时间日内纳秒，数量为股，价格和成交金额为分，费用单位为千万分之一元。可售库存、资金和交易资格均未证明，禁止按证券或方向加总为账户收益与容量。

1. signals 保存旧实验 receipt_flow_assumed_1s_v1 的 19 个 D 和双向完整截面。C=D−1 秒，依赖窗口为 (C−15 秒,C] 及其前序。读法见 ASSUMED.md。
2. probes 是同一旧实验下各自独立的主动入场。pending_rule 只描述该入场表。两方向无共享耗量，普通股各 100 股，科创板各 200 股。入场决策 09:35:05 的行再与第三表一对一联验，不能从后续成交反筛信号或申请。
3. exit1120 的 experiment 为新 ID，decision_ns 和 side 仍指入场。固定 exit_decision_ns=40800000000000，exit_side 反向。唯一退出决策取自独立假设，不是旧策略复现。复用 11:20 候选帧，D+3 至 D+6 秒收包，须 D<E<R。确认后才按 closing_size 计算可提交量，未开仓、迟回报、零股余量分别记 no_entry、ack_pending、odd_lot。整手不足保留未平。逐次成交串 entry_fills、exit_fills 以竖线结束，冒号分隔股数、价分、费用。买卖按各端成交金额分别乘 0.9、5.9 bp，回报延迟 50 毫秒。status=closed 仅指有开仓且全部平掉。partial 等原因对应 pending，未开仓记 not_opened。

匿名统计按板块、入场方向、锚点或其余网格分组。clock_by_board 中 rows 是查询投影经单日、代码和 E 区间限制后交给 Tape 的原始行数。missing_r、zero_r、outside、nonpositive、causal 互斥，bundled 按同股同 R 批数计。books、two_sided、no_depth 是筛选后的盘口统计。原生 timestamp 以无偏移文本的本地时分秒解析，不给 UTC 源自行加八小时。异日 R 保留日差，零时刻 R 与空值分列，零时刻 E 不在盘中读取范围。合成测试只验证解析语义，真实源时区待原机逐日核证。质量汇总只给工程计数和成本，不计算收益与排名。

## 复现

Linux 在独立工作树根运行以下本地合成测试。

```bash
export TMPDIR="$PWD/.exec-test"
src=research/t0_index_alpha/exec
bash "$src/build_assumed.sh" "$TMPDIR"
python3 -B "$src/test_assumed.py"
python3 -B "$src/test_prior.py"
python3 -B "$src/test_prior.py" --capacity
```

原机另获准后，按 ASSUMED.md 的单锁 guard 和同版构建规约执行。每个命令分别在守护范围内运行。第二条只读已签收的同日分片，用首条返回并独立核对的 summary_sha256，不重取行情。

```bash
args=(--day "$DAY" --roster "$ROSTER" --roster-sha256 "$PIN" --out "$WORK")
python -B "$src/prior_session_reference.py" "${args[@]}" --binary "$WORK/assumed"
python -B "$src/prior_session_reference.py" "${args[@]}" --stats-summary-sha256 "$SUMMARY_SHA"
```

每张表核完整有序键、字节与摘要，信号签收后才算入场，入场签收后才算退出。重入查验三张表、各自清单和总签收。未完整签收的中断批按同版同输入重建，只在已有表的摘要吻合时接续。单日上限 8192 股，共 311296 行信号、311296 行入场、16384 行退出。既有 19 帧缓存外每股仅保留两个锚点开仓回执。原机读取耗时、各日落盘及含 tmpfs 峰值需独立准入。
