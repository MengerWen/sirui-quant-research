# N11-p1 首批新因子 · 午后跳价确认与尾盘浮亏成交

批次 `n11-p1-b01-r01`。两条线各交一个 C1 分钟级候选和一组可复算样例。13:05、14:50 是本批试算截点，正式评价接 N01、N07、N08 冻结的决策时钟。若更改截点，需按新时钟另立版本再核对。 [N11-p1 路线图](../../PLAN/2026-11-21-intraday-and-overnight-research-roadmap.html#N11-p1) · [已有因子目录](../../research/factor-candidates/OVERVIEW.md) · [历轮因子结果](2026-11-19-factor-candidate-workflow-review.md)

| 候选列 | 决策截点及目标 | 首批交接状态 |
|---|---|---|
| `midday_reopen_confirmation` | 日内 13:05。午后第一笔跳价获得随后成交确认时，检验同方向能否延续到实际退出 | 规格、构造样例、旧深市三个价点的实测量额覆盖界 |
| `preclose_loss_mass` | 隔日 14:50。量化当日成交落在当前价之上的成本和规模，检验次晨可卖后是否对退出形成压力 | 规格、构造样例、旧深市 229 个时点的量额单位和区间诊断 |

## 日内｜午后重开的跳价有没有后续成交确认

两只股票都在 13:05 较午前上涨 60 bp。一只午后第一笔只跳了 20 bp，后续成交继续推高。另一只第一笔跳了约 100 bp，之后回吐约 40 bp。研究假设是前一只在 13:05 后的可交易延续更强，后一只的初始跳价容易混入报价跳动或短时供需失衡。若两类股票的同方向净收益相当，或差异在控制成交量、价差及市场共同变化之后消失，确认机制缺少支持。

**计算。** 沪深 A 股按北京时间分钟结束标签，取同日三价 `P0 = close(11:30)`、`P1 = open(13:01)` 和 `P5 = close(13:05)`。令 `g = log(P1/P0)`、`f = log(P5/P1)`。主列为 `sign(g) × min(abs(g), abs(f))` 当 `g × f > 0`，否则为 0。保存 `g`、`f` 作为诊断，`g + f = log(P5/P0)`。输入需要 11:30 和 13:01 至 13:05 的六根唯一分钟线，三个锚点均须有正成交额、正成交量、有效价格。缺线、重复或锚点无成交记缺失。完整窗口中两段反向或有一段平价属于有效零。午休无连续竞价，13:00 恢复连续竞价，按沪两版 2.4.2、深两版 2.3.2。历史源目前只证明供应商分钟标签及板内成交锚点可复算，分钟归属与真实接收时刻需单独核对。 [交易规则与历史适用版本](../../docs/trading-rules.md) · [上交所 2026 版](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml) · [深交所 2026 版](https://www.szse.cn/lawrules/rule/trade/current/t20260424_620190.html)

**和旧列的关系。** `FAM-GAP-REJECTION-001` 已研究 09:25 竞价定价是否被早盘双边报价推翻，且已有回补比例的想法。这里用同日午间交易中断两侧的真实成交，问下午第一笔和随后交易是否同向。`FAM-PREV-PATH-001` 已描述前日各时段收益，`FAM-MARKET-ABSORB-001` 已描述早盘共同价格压力。本列补的是当日午间的逐股分段。若同窗模型已输入 `g,f`，本列只是它们的确定性变换。午间拆分与早盘缺口逻辑相近，先验证能否增加同窗信息和头部净收益，再决定是否独立保留。 [早盘 GAP](../../research/factor-candidates/families/FAM-GAP-REJECTION-001.yaml) · [历史收益路径](../../research/factor-candidates/families/FAM-PREV-PATH-001.yaml) · [市场共同价格压力](../../research/factor-candidates/families/FAM-MARKET-ABSORB-001.yaml)

**先做的对照。** 用相同时间的旧因子、上午收益、午后五分钟波动和成交量、`g+f` 净收益及同窗市场收益作基线。比较加 `g,f` 和加主列两组，报告是否只是更方便拟合已给出的两段收益。10:30、14:00 各用同样的五分钟计算并作安慰剂，例如 10:30 用 10:25 收盘、10:26 开盘、10:30 收盘。若同样效果到处出现，将研究结论收窄到一般分段动量。至少抽查低流动性股票的前缀、午前末笔与午后首笔、买卖价差，以及 13:05 后第一段可成交退出窗。日内账户卖腿用可卖旧股，净值计算沿用 N07 的现金与库存约束。

## 隔日｜尾盘仍有多少当日成交浮亏

当前价 10 元且同日成交均价同为 10 元时，一只股票主要在 10 元成交，另一只既在 9 元也在 11 元成交。后一只即使没有更大的均价偏离，仍有更多高位买入股份要到次日才具备卖出条件。假设其中一部分买家在次日愿意降低仓位，浮亏成交更集中时，次晨的可成交卖出表现更差。另一种可检验的结果是浮亏惜售，第一段实际卖价没有变差，或只有隔夜跳空有关。这里将预期负向与相反结果都留在交接里，先以回避较差隔日机会或降低留仓意愿检验。

**计算。** 取 T 日 09:32–11:30、13:01–14:50 的 229 个结束标签，避开可能含开盘集合竞价成交的首根分钟线。对每一根正量分钟，`v = volume`（股）、`a = total_turnover`（元），`p = a/v`。以有成交的 `close(14:50)` 为 `P`。主列为 `sum(max(a - P × v, 0)) / (P × sum(v))`，即按成交股数加权的正浮亏代理。完整网格、唯一键、正分母且 `P` 有效才出数。零量零额的合法分钟跳过；负数、未知、量额一边为零而另一边为正，以及尾盘锚点无成交均记缺失。按分钟均价计算会对跨越 `P` 的分钟平滑掉部分亏损，量额确实基于同一组成交时，分钟下界可由 `max(p-P,0)` 的凸性得到。行情字段不含账户身份，无法识别具体持有人、卖出意愿或真实库存。T+1 依据沪深两版 3.1.4–3.1.5。 [交易规则第 7、9 节](../../docs/trading-rules.md)

**和旧列的关系。** `FAM-TPLUSONE-GAINMASS-001` 已用 T−1 全日成本和 T 日 09:35 价格测前日买家的浮盈，处理两日价格基准。本列看的是 T 日决策前成交的浮亏规模和深度，两个价格来自同一天，检验的是 T+1 可卖时的风险。`FAM-CLOSE-CONCENTRATION-001` 和 `FAM-CLOSEAUC-RESID-002` 分别观察前日收盘集合竞价占比和未成交申报。本列在收盘集合竞价前构造。`FAM-PREV-PATH-001` 及日内更新的净跌幅、回撤、成交量、成交均价偏离都是近邻对照。若未来同窗面板同时含同分母的正浮盈量 `gain = sum(max(P × v - a, 0)) / (P × sum(v))` 和有符号均价距离 `avg = sum(a) / (P × sum(v)) - 1`，则 `loss = gain + avg`，可以复用两列的组合。 [旧持仓成本](../../research/factor-candidates/families/FAM-TPLUSONE-GAINMASS-001.yaml) · [收盘量占比](../../research/factor-candidates/families/FAM-CLOSE-CONCENTRATION-001.yaml) · [收盘竞价残量](../../research/factor-candidates/families/FAM-CLOSEAUC-RESID-002.yaml)

**先做的对照。** 同窗基线纳入价格跌幅、价格相对日内高点、成交量和有符号均价距离，再加入主列看次晨实际卖出表现。保留 `VWAP` 越出分钟高低价的股票日、分钟及成交量占比，按原单位诊断口径标记。主列不将异常分钟的成交价夹回高低区间，也不通过删除部分分钟改变分母。抽取高越界占比和正常股票日，用逐笔同窗成交检查分钟归属与浮亏分档，低越界股票日另做敏感性。若异常主导排序或无法核准量额与价格来自同窗，先停在数据诊断。跨日实证用 N08 的全池新开仓和已有头寸留仓两项对照，分开观察进场至收盘、隔夜跳空、开盘至实际卖出三段。次日停牌、跌停、公司行动和未卖头寸按账簿处理，退出未成交保留在机会分母。检验控制当日信息后的次晨段是否有差异，以区分机械性可卖变化与日内跌势延续。

## 来源、验证与下游交接

**分钟数据源。** `rq1m-full-20261031-r01`，覆盖 2024-01-02 至 2026-10-30，共 683 个交易日、5,328 只沪深 A 股，按日存续池包含后来退市的股票。wenjie 保留源为 `/home/wenjie/hdd-store/outputs/sirui/published/rqdata-1m/rq1m-full-20261031-r01/`，wangly 同名副本在 `/home/wangly/hdd-store/outputs/sirui/imported/wenjie/rqdata-1m/`。主业务清单 SHA-256 为 `213a273157b8a35dbc218afc474958fb69e532d6d80a2c1536a8faf8509902ed`，`coverage_index.json` 为 `3e5049016e780900f7b8650439a0835e2470126cc5fff96771640848639cf073`。按覆盖索引一次匹配 `date,rq_code`，包括深市旧 176 日 `rq1m-szse-signal-20261029-r01`，旧业务清单 SHA-256 为 `8db32c822a5b34dc7155fce94ed8ebda40eee6298bc83fe6b2d48debf8134d6f`。本批复用封存签收以及 Git 中的原始质量汇总。683 日是可申请计算的源范围，候选覆盖及实盘接收仍待核验。 [分钟源清单、合同与签收](../2026-10/2026-10-30-rqdata-minute-full-history.md#最终封存与传输结果)

**已核算的历史源诊断。** 读取深市 2025-10-09 至 2026-06-30 的旧 176 日 K1 汇总，每个标签有 506,212 条供应商分钟线记录。`11:30/13:01/13:05` 的正量正额数分别为 499,981、505,935、498,926。三个边际计数推出共同有成交的股票日位于 **492,418–498,926**；精确交集、价格有效性及策略合格池需读股票日。隔日窗 229 个标签合计 114,630,229 根有成交分钟，按旧 K1 容差有 2,097,802 根 VWAP 越界（**1.8301%**）。14:50 有 504,810 根正量正额线。这些是源诊断，沪市、本批股票日因子值和收益暂无样本。 [K1 原始分时统计](../2026-10/2026-10-29-signal-horizon-decay-evidence/k1-minute-clock.csv) · [原单位与越界口径](../2026-10/2026-10-29-signal-horizon-decay.md)

| 函数与签收证据 | 下游复用决定 |
|---|---|
| `SignedMinutes.frame` / `run_factor_candidates_batch2.minute_day` | 复用双根覆盖装配、对象验签、分钟分片及按股投影。原实现单对象暂存上限 64 MiB。该消费者分别聚合早五分钟和完整前日，须把已验签分钟输入接到本批截点，避免吞入决策后数据。 [验签读入](../../scripts/check_factor_candidates_round12.py) · [双根装配](../../scripts/run_factor_candidates_batch2.py) · [批 2 原验收及耗时](../../research/factor-candidates/reviews/2026-11-03-batch2-acceptance.md) |
| `signal_horizon.minute_frame` / `minute_price_diagnostics` | 复用北京时钟、分钟标签、重复键和越界口径；逐市场分日，只把截点前字段交给因子。新计算仅需一次列式归约。 [分钟处理](../../因子/algobench/src/algobench/signal_horizon.py) |
| `factor_candidates_tplusone.costs` | 复用有效量额、零量跳过等检查契约。原函数按 T−1 成本计算正浮盈并随除权跨日调整，本批同日正浮亏使用相对标记价的分母，旧列保持原身份作为对照。 [计算入口](../../scripts/factor_candidates_tplusone.py) · [旧 5 列验收及资源实测](../../research/factor-candidates/reviews/2026-11-05-batch2-tplusone-acceptance-r3.md) |

**交 N06-p3。** 用 `(date, exchange, code, decision_time)` 输出每个策略的主列、主列有效标记及缺失原因列，附输入对象 SHA 与计时。保留 `g,f`、有效股数与异常分钟计数等有界诊断。分别对沪深做事件时间前缀复算、未来扰动和价点新鲜度检查。样本包含普通、低成交、停复牌或涨跌停的股票日，发布前单列原始事件截止和实际到达证据。当前原件不足以证明 13:05、14:50 的逐股实时接收、修订及延迟，也没有尾盘买方账户级库存。数值面板、同窗旧列、逐时点原始事件核对和两个策略的价量标签待后续签收。优先读已有分钟文件，预计新增供应商下载量为 0；逐笔抽查及同窗价量范围按后续验收预算确定。本批没有服务器计算耗时可用于全期外推。

**交 N12。** 先按市场在同股票日、同截止、同标签上对照 B0 的实际列与同窗扩窗列，深市 G2、沪市 SSE+ 做已登记增强对照。结构查重已对照本批可读登记与近邻定义，实测相关性和外部候选附件的逐行重合待核对。对于共同样本绝对相关超过 0.95 的候选，按现有登记规则处理，并列独有覆盖。再在锁定窗口、股票池、成本和模型配置下比较各候选的分期折外结果、前 1%/5% 净边际与成交覆盖。最后只换评分，在同一亿元本金、同一被动底仓、同一现金、可卖库存和成交规则下跑两条账户线，按共同可估值日配对报告扣费收益、回撤、周转、未成交与挤出的机会。沿用真实历史样本身份，避免将已经参与研究的时期重新作为盲测。G3 曾出现 Rank IC 上升、四个主档收益均下降，账户判断以单独证据为准。 [冻结预测及源索引](2026-11-18-intraday-roadmap-r01-inputs-and-evaluation.md) · [G2 列和对照](2026-11-16-factor-expansion-evidence-audit.md) · [沪市增强](2026-11-17-sse-factor-extension.md) · [新因子账户评价路线](../../PLAN/2026-11-21-intraday-and-overnight-research-roadmap-draft.md)

## 可复算样例

以下是构造数据。日内两例使用相同午前价 10.00、13:05 价 10.06。午后第一笔为 10.02 时主列约为 +19.9800 bp，第一笔为 10.10 时主列为 0。隔日两例的标记价与整体成交均价均为 10.00 元、成交量均为 300 股。三笔分别为 9、11、10 元，各 100 股时，浮亏量为 333.3333 bp。三笔都为 10 元时为 0。代码在仓库根目录运行，只读已版本化 K1 表，并核验两列的算术、缺失、重复键和截点。验证以 Python 3.13 执行，无外部包。

```python
from csv import DictReader
from datetime import datetime, timedelta
from math import isclose, isfinite, log
from pathlib import Path


def labels(start, end):
    first, last = (datetime.strptime(clock, "%H:%M") for clock in (start, end))
    return [(first + timedelta(minutes=i)).strftime("%H:%M")
            for i in range((last - first).seconds // 60 + 1)]


lunch_grid = ["11:30", *labels("13:01", "13:05")]
cost_grid = labels("09:32", "11:30") + labels("13:01", "14:50")


def prefix(rows, grid):
    minutes = {stamp: values for stamp, *values in rows if stamp in grid}
    if len(minutes) != len(grid) or sum(stamp in grid for stamp, *_ in rows) != len(grid):
        return None
    return minutes


def midday(rows):
    minutes = prefix(rows, lunch_grid)
    if minutes is None:
        return None
    inputs = [minutes[t] for t in ("11:30", "13:01", "13:05")]
    if any(not all(isfinite(x) and x > 0 for x in row) for row in inputs):
        return None
    before, reopen, later = inputs[0][1], inputs[1][0], inputs[2][1]
    gap, follow = log(reopen / before), log(later / reopen)
    return min(gap, follow) if gap > 0 and follow > 0 else (
        max(gap, follow) if gap < 0 and follow < 0 else 0.0)


def loss_mass(rows):
    minutes = prefix(rows, cost_grid)
    if minutes is None:
        return None
    _, mark, last_volume, _ = minutes["14:50"]
    if not (isfinite(mark) and mark > 0 and last_volume > 0):
        return None
    loss, shares = 0.0, 0.0
    for _, _, volume, amount in minutes.values():
        if any(not isfinite(x) or x < 0 for x in (volume, amount)):
            return None
        if (volume == 0) != (amount == 0):
            return None
        shares += volume
        loss += max(amount - mark * volume, 0)
    return loss / (mark * shares)


def lunch(reopen, end):
    prices = {"11:30": 10.0, "13:01": reopen, "13:05": end}
    return [(stamp, price, price, 100, price * 100)
            for stamp, price in ((t, prices.get(t, reopen)) for t in lunch_grid)]


def costs(first, second):
    prices = {"09:32": first, "13:01": second, "14:50": 10.0}
    return [(t, prices.get(t, 10), prices.get(t, 10),
             100 if t in prices else 0, 100 * prices.get(t, 0)) for t in cost_grid]


up, down = lunch(10.02, 10.06), lunch(9.98, 9.94)
spread, flat = costs(9, 11), costs(10, 10)
checks = {
    "up": isclose(midday(up), log(1.002)),
    "down": isclose(midday(down), log(0.998)),
    "reversal": midday(lunch(10.10, 10.06)) == 0,
    "same_final_price": up[-1][2] == lunch(10.10, 10.06)[-1][2],
    "midday_missing": midday(up[1:]) is None,
    "midday_duplicate": midday(up + [up[0]]) is None,
    "midday_empty_anchor": midday(up[:-1] + [("13:05", 10, 10, 0, 0)]) is None,
    "midday_future": midday(up + [("13:06", 50, 50, 10, 500)]) == midday(up),
    "loss_mass": isclose(loss_mass(spread), 1 / 30),
    "no_loss": loss_mass(flat) == 0,
    "same_turnover": sum(row[4] for row in spread) == sum(row[4] for row in flat),
    "cost_missing": loss_mass(spread[1:]) is None,
    "cost_duplicate": loss_mass(spread + [spread[0]]) is None,
    "cost_inconsistent": loss_mass(spread[:-1] + [("14:50", 10, 10, 100, 0)]) is None,
    "cost_future": loss_mass(spread + [("14:51", 50, 50, 10, 500)]) == loss_mass(spread),
}

source = Path("reports/2026-10/2026-10-29-signal-horizon-decay-evidence/k1-minute-clock.csv")
with source.open(newline="", encoding="utf-8") as handle:
    audit = {row["clock"]: row for row in DictReader(handle)}
anchors = [audit[t] for t in ("11:30", "13:01", "13:05")]
n = int(anchors[0]["bars"])
counts = [int(row["traded_bars"]) for row in anchors]
joint_bounds = (sum(counts) - 2 * n, min(counts))
trade_count = sum(int(audit[t]["traded_bars"]) for t in cost_grid)
outside = sum(int(audit[t]["out_of_range_bars"]) for t in cost_grid)
checks["k1_lunch"] = (all(int(row["bars"]) == n for row in anchors)
                      and joint_bounds == (492418, 498926))
checks["k1_cost"] = (len(cost_grid), trade_count, outside) == (229, 114630229, 2097802)
assert all(checks.values()), [name for name, passed in checks.items() if not passed]
print(f"{len(checks)}/{len(checks)} passed")
print(f"midday {midday(up)*1e4:.4f} bp, loss mass {loss_mass(spread)*1e4:.4f} bp")
print(f"K1 midday joint bounds {joint_bounds}, cost VWAP outside {outside/trade_count:.4%}")
```

本批的唯一新增保留件为本报告，供 N06-p3、N12 按批次版本接续，预算 32 KiB。验收范围是两个规格、15 项构造核对、2 项历史源汇总回读与链接检查。未创建临时检出或数据副本，释放文件 0。候选真实面板、实时可得证明、一亿元账户扣费结果均待对应阶段交付。
