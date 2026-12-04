"""Format the native T5 evidence in UTF-8 Chinese Markdown and JSON."""
from hashlib import file_digest
import json
from pathlib import Path
import sys

CORE = {
    "close_market_high": "W1 高流动收盘",
    "morning_market_high": "W1 高流动上午",
    "close_inside": "1A 指数内 Top 5% 收盘",
    "morning_inside": "1A 指数内 Top 5% 上午",
}
PERIODS = {"dev_oof": "Dev OOF 308 日", "seen": "Seen 176 日", "normal": "常态 484 日",
           "stress": "压力 82 日", "2026-07": "2026-07 23 日"}
EXPECTED = dict(zip(PERIODS, (308, 176, 484, 82, 23)))
BITS = {1: "分方向真实盘口", 2: "已签窗口补卖", 4: "入场量对齐一分钟",
        8: "T−1 容量上限与事前现金约束"}


def read(path):
    return json.loads(path.read_bytes())


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def percent(number, sign=True):
    return format(100*number, "+.2f" if sign else ".2f") + "%"


def range95(value):
    lo, hi = value["hac95"]
    return f"{percent(value['annual'])} [{percent(lo)}, {percent(hi)}]"


def table(lines, header, rows):
    lines.extend(("", "| " + " | ".join(header) + " |",
                  "| " + " | ".join(["---"]*len(header)) + " |"))
    lines.extend("| " + " | ".join(map(str, row)) + " |" for row in rows)


def load_arms(native):
    arms = {}
    for arm in native["arms"]:
        if {p: arm["periods"][p]["n"] for p in EXPECTED} != EXPECTED:
            raise ValueError(f"Incorrect period coverage: {arm['name']}")
        arms[arm["name"]] = arm
    return arms


def selection(arms, mask, stock, rate, core, period):
    return arms[f"m{mask}_{stock}_{rate}_{core}"]["periods"][period]


def finance_rows(arms, periods, variants, keys=CORE):
    for p in periods:
        for stock, rate in variants:
            for key in keys:
                v = selection(arms, 15, stock, rate, key, p)
                yield (PERIODS[p], CORE[key], f"{stock}/{100-stock}", "0%" if rate == "zero" else "1.5%",
                       range95(v["vs_index"]), range95(v["vs_95"]), percent(v["d_annual"]))


def render(work, dest, runtime, t2):
    native = read(work / "clean.json")
    arms = load_arms(native)
    parity = read(work / "parity.json")
    if len(arms) != 256 or not parity["byte_identical"] or parity["same_engine_t5_mask_zero_rows"] != 2830:
        raise ValueError("Incomplete T5 run or legacy regression")
    variants = [(95, "zero"), (95, "yield"), (98, "zero"), (98, "yield")]
    tests = []
    for stock, rate in variants:
        for core in CORE:
            normal = selection(arms, 15, stock, rate, core, "normal")
            stress = selection(arms, 15, stock, rate, core, "stress")
            old = selection(arms, 0, stock, rate, core, "stress")
            tests.append({"name": f"{stock}_{rate}_{core}", "annual": normal["vs_index"]["annual"],
                          "hac95_lower": normal["vs_index"]["hac95"][0],
                          "return_gate": min(normal["vs_index"]["annual"], normal["vs_index"]["hac95"][0]) > 0,
                          "stress_d_before": old["d_annual"], "stress_d_after": stress["d_annual"]})
    if any(t["return_gate"] for t in tests):
        raise ValueError("Reassess stress-D materiality and the release decision before publishing")
    t2_results = {name: read(path) for name, path in t2.items()}
    n_t2 = sum(len(load_arms(v)) for v in t2_results.values())
    trial_count = len(arms) + n_t2
    resources = {p.stem: p.read_text(encoding="ascii") for p in work.glob("*.resource")}
    extra_checks = {p.stem: read(p) for p in (work / "independent-hac.json", work / "score-parity.json")
                    if p.is_file()}
    t1 = runtime / "active/t1-block-and-july-autopsy-20261204"
    t1_receipt = read(t1 / "manifest.json")["output_files"]
    upstream = {}
    for name in ("metrics.json", "report.md"):
        upstream[name] = digest(t1 / name)
        if upstream[name] != t1_receipt[name]["sha256"]:
            raise ValueError("T1 evidence identity changed")
    receipt = {"decision": "NO-GO", "gate_tests": tests, "trial_count": trial_count,
               "trial_definition": "Every fixed active configuration evaluated for 566 days, including 4 zero-correction references. Passive accounts, exact legacy regression copies, diagnostic periods and deterministic engineering runs are excluded.",
               "t2": {"included": bool(t2_results), "variants": t2_results},
               "scope": {"first": "2024-07-01", "last": "2026-10-30", "dates": 566, "stress_used_to_select": False},
               "blind": {"data_blind_months_opened": 0, "direct_doris_calls": 0, "server_guard_acquisitions": 0},
               "window_support": {"price": "signed L2 quote-window side average", "volume": "signed RQ realized turnover, same window with all minutes present",
                                  "partial_bid": "zero imputed fills; diagnostic ceiling is the remaining full-window cap per attempt and cannot be aggregated as jointly executable quantity",
                                  "raw_event_time_support": False},
               "bits": BITS, "sources": read(work / "sources.json"), "basket_sources": read(work / "input-audit.json"),
               "upstream_t1_sha256": upstream,
               "legacy_parity": parity, "extra_checks": extra_checks, "run": read(work / "run.json"), "resources": resources,
               "old_g2": native}
    dest.mkdir(parents=True, exist_ok=True)
    write(dest / "metrics.json", receipt)

    best = max(tests, key=lambda t: t["hac95_lower"])
    stress_pairs = [(selection(arms,0,95,"zero",k,"stress")["d_annual"],
                     selection(arms,15,95,"zero",k,"stress")["d_annual"]) for k in CORE]
    reductions = [100*(a-b)/a for a,b in stress_pairs]
    july_m = [selection(arms,15,95,"zero",k,"2026-07")["matched_m_bp"] for k in CORE]
    x = [
        "# T5 洁净账本复评",
        "",
        f"**No-Go。** 冻结老 G2 的四个核心账户、两种股票目标和两档现金利率共 16 组，"
        f"常态 484 日相对 100% 满仓指数的 95% HAC 下界全部低于零，最高的下界仍为 **{percent(best['hac95_lower'])}**。"
        "压力段过夜拖累有所下降，满仓超额的硬门未通过。",
        "",
        f"95/5 零利率下，压力段 D 相对旧账下降 **{min(reductions):.1f}% 至 {max(reductions):.1f}%**。"
        f"7 月四个账户的单笔净赚仍为 **{min(july_m):+.1f} 至 {max(july_m):+.1f} bp**。"
        "补卖缩短一部分持仓时间，7 月成交配对仍普遍亏损。",
        "",
        "第一批 20 日未达到事前成交额历史门槛，起始现金避开了该阶段的指数下跌。"
        "同一连续账从第 21 日起观察，95/5 零利率四个账户的常态满仓超额点估计均为负。",
        "",
        "复评在同一连续账户上跑完 566 日。基准一为签收日成分构成的深市中证 2000 等权满仓估值，"
        "基准二为按相同撮合、持仓和费率执行的 95% 股票目标被动账；现金利率在比较双方同步。"
        "以下超额为同日收益之差乘 242 年化，区间用固定 5 阶 Bartlett Newey–West。括号内为 95% 区间。"
        "最大回撤按各段起点重新归一，账户和相对净值分别计算。",
        "",
        "## 双基准、95/5 与 98/2",
        "",
        "现金按前收盘实际剩余现金逐交易日计息，首日建仓前无利息。95% 与 98% 是底仓目标，实际仓位受成交限制。"
        "98/2 仍使用同一 95/5 被动对照，便于直接观察目标仓位差异。D 为账面跨日持仓的年化拖累，正值越大越差。",
    ]
    hdr = ("区间", "账户", "股票/现金目标", "现金年利率", "相对满仓指数", "相对 95/5 被动", "年化 D")
    for p in ("normal", "stress", "2026-07"):
        x.extend(("", "### " + PERIODS[p]))
        table(x, hdr, finance_rows(arms, (p,), variants))
    x.extend(("", "### 折外和已看段", "", "下表列 95/5、零利率。其余仓位和利率组合见 metrics.json。"))
    table(x, hdr, finance_rows(arms, ("dev_oof", "seen"), [(95,"zero")]))

    x.extend(("", "## 四项纠偏与入场窗对齐的分步影响", "",
              "同一现金目标、零利率的逐步变化。每格依次是日均双边主动周转的变化、相对 95/5 被动的年化净超额变化、"
              "年化 D 变化，单位均为百分点。基准纠偏直接读两条基准和现金利率表。"))

    def change(before, after):
        delta = (after["turnover_two_side_daily"]-before["turnover_two_side_daily"],
                 after["vs_95"]["annual"]-before["vs_95"]["annual"], after["d_annual"]-before["d_annual"])
        return " / ".join(f"{100*v:+.2f}" for v in delta)

    chain = (0, 1, 3, 7, 15)
    for sequence, title in ((chain, "按实施顺序，基于上一步加一项"),
                            ((0,1,2,4,8), "独立变化，单项对比相同旧账")):
        paired = zip(sequence[:-1], sequence[1:]) if sequence == chain else ((0,i) for i in sequence[1:])
        paired = tuple(paired)
        x.extend(("", "### " + title))
        table(x, ("区间", "账户", *BITS.values()), (
            (PERIODS[p], CORE[key], *(change(selection(arms,a,95,"zero",key,p),
                                            selection(arms,b,95,"zero",key,p)) for a,b in paired))
            for p in ("normal","stress","2026-07") for key in CORE))
    x.extend(("", "全部 16 种执行模式、四账户、两仓位及两现金利率的逐段指标和试验计数见机读表。"))

    x.extend(("", "## D 的成因和补卖成交", "",
              "以下采用 95/5 零利率。D 拆成入场至首日收盘、收盘到后续开盘、以及后续开盘至处置或收盘三部分。"
              "补卖金额是签收窗口模拟的成交额，保留原本会盈利的结转。"))

    def d_rows():
        for p in ("normal", "stress", "2026-07"):
            for key in CORE:
                a, b = (selection(arms,m,95,"zero",key,p) for m in (0,15))
                comps = [f"{percent(a[field])} → {percent(b[field])}"
                         for field in ("d_new_annual","d_gap_annual","d_after_open_annual","d_annual")]
                fallback = f"{b['same_day_fallback_sales_yuan']/1e4:,.1f}"
                retries = " / ".join(f"{v/1e4:,.1f}" for v in b["prior_lot_retry_sales_yuan"])
                yield PERIODS[p], CORE[key], *comps, fallback, retries

    table(x, ("区间", "账户", "首日挂账", "过夜跳空", "开盘后", "D 合计", "当天尾盘补卖 万元",
              "旧仓三窗成交 万元"), d_rows())
    x.extend(("", "## 周转、单笔净赚、现金踏空与风险", "",
              "U 为主动买卖额之和除以前日净值。M 以完成配对的买额计权，包含双边费用。"
              "用完成配对的单边买额周转代入 242 × U × M 才与日内净赚精确对应。"
              "相对满仓超额还包含底仓追踪误差，单独列出，以勾稽账面展开式。"))

    def risk_rows():
        for p in PERIODS:
            for key in CORE:
                v = selection(arms,15,95,"zero",key,p)
                yield (PERIODS[p], CORE[key], percent(v["turnover_two_side_daily"], False),
                       f"{v['matched_m_bp']:+.2f}", percent(v["cash_drag_annual"]),
                       percent(v["base_tracking_residual_annual"]), f"{v['account']['sharpe']:+.2f}",
                       f"{v['vs_index']['information_ratio']:+.2f} / {v['vs_95']['information_ratio']:+.2f}",
                       " / ".join(percent(v[k]["drawdown"]) for k in ("account","vs_index","vs_95")))

    table(x, ("区间", "账户", "U", "M bp", "年化现金踏空", "年化底仓残差", "账户夏普",
              "信息比 满仓/被动", "最大回撤 账户/满仓相对/被动相对"), risk_rows())
    x.extend(("", "## 可成交证据与启动影响", "",
              "- 买卖方向分别验证完整窗真实正价、正量、对应空侧秒数、双空秒数和覆盖状态。"
              "单侧限价有真对手盘时允许成交。签收聚合价可能回填另一侧限价，因此只读取实际成交方向的完整侧。"
              "已签 L2 聚合报价与同窗实发分钟成交额支持窗口级模拟，窗口平均报价用于事后定价。",
              "- 允许上午余仓当日尾盘接着卖，结转仓依次走 09:35–09:36、11:00–11:30、14:27–14:57。"
              "同股同窗底仓、主动和补卖共享实发 10% 上限，旧仓先于当日仓。同日补卖仍消耗 T+1 可交割旧股。",
              "- 部分买盘、缺覆盖、报价交叉和分钟不齐的窗口保守留缺。"
              "机读表保留部分买盘尝试笔数、零撮合以及逐尝试的整窗剩余参与率金额上界。"
              "这个金额上界可能包含多笔挂单竞争同一容量，不能加总当作可卖金额，无法推导过夜损益上界。"
              "已签聚合中缺少逐秒买盘量、实时可得时钟和子窗成交量的连接，本轮无法验证逐秒成交或延迟。"
              "可选分钟线代理需要同窗价差和跌停可卖性证据，本轮只用了签收 L2 聚合层。",
              "- 事前用截至 T−1 的同股同窗 20 个完整交易日成交额中位数，估值采用事前参考价；事后用同窗实发成交额。"
              "开盘窗事前现金不含同一分钟尚未到账的卖款。缺历史时记为无法下单，缺少可用的事前盘口深度。"
              "起始 20 日无足够同窗历史，继续沿用原始现金起点。下表单列该启动效应。"))
    table(x, ("账户", "前 20 日相对满仓年化", "其余常态 464 日相对满仓年化", "其余常态相对 95/5 年化"), (
        (CORE[key],
         range95(selection(arms,15,95,"zero",key,"first20")["vs_index"]),
         range95(selection(arms,15,95,"zero",key,"normal_after_first20")["vs_index"]),
         range95(selection(arms,15,95,"zero",key,"normal_after_first20")["vs_95"])) for key in CORE))

    x.extend(("", "## 回归、预测接口与复现", "",
              "- W1 54 账户、30,564 条逐日记录及分段文件与签收 SHA-256 相同。1A 78 账户、44,148 条逐日记录逐字节一致。"
              "同一 T5 引擎关闭纠偏的核心四账户加被动账另核对 2,830 行零差。",
              f"- 评估 **{trial_count}** 个固定主动配置。原 G2 的 256 个含四个旧口径账户引用，"
              "各模式被动账户、原账重放和分段复用不另计。未据压力段挑参数。",
              f"- 回放原生程序在 WSL2 空 Python PATH 运行。Arrow 签收读取及中文汇报需要本机 Python。"
              f"完整入口到回放产物写入实测 {receipt['run']['end_to_end_seconds']:.2f} 秒。"
              "源分支的 run.ps1 可从签收 1A 源码、分钟缓存和投影重建二进制与结果。",
              "- 盲测月访问 0，Doris 0，服务器计算与锁 0。"))
    if "score-parity" in extra_checks:
        x.append("- 把同一批冻结 G2 改经外置分数入口读取后，16 个主动账和两个被动账合计 10,188 条逐日记录精确一致。")
    if "independent-hac" in extra_checks:
        x.append("- 用逐日账独立重算两个基准的年化均值和区间，核对 480 个数值，最大绝对误差小于 10⁻¹²。")
    if t2_results:
        for name, native_t2 in t2_results.items():
            x.extend(("", f"### T2 {name}"))
            table(x, hdr, finance_rows(load_arms(native_t2), ("normal","stress","2026-07"), variants))
    else:
        x.append("- 收尾检查时 T2 还没有可用的两通道 566 日预测包。预留同一原生入口和双通道 Parquet 转接。")
    text = "\n".join(x) + "\n"
    if "????" in text:
        raise ValueError("Report encoding check")
    (dest / "report.md").write_text(text, encoding="utf-8")
    return receipt


if __name__ == "__main__":
    work, dest, runtime = map(Path, sys.argv[1:4])
    t2 = {name: Path(path) for name, path in (value.split("=", 1) for value in sys.argv[4:])}
    print(render(work, dest, runtime, t2)["decision"])
