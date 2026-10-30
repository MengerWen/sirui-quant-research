"""用已验收汇总生成隔日研究正文；表格格式复用10-29报告。"""
from pathlib import Path
import importlib.util
import json
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("horizon_report_format", ROOT.parent/"2026-10-29-signal-horizon-decay-evidence/render_results.py")
formatting = importlib.util.module_from_spec(spec)
spec.loader.exec_module(formatting)
table, number = formatting.table, formatting.number
EXITS = ("same_close", "next_open", "next_09:35", "next_10:00", "next_11:29", "next_close")
LABELS = dict(zip(EXITS, ("当日收盘", "T+1开盘", "T+1 09:35", "T+1 10:00", "T+1 11:29", "T+1收盘")))
QS = (.2, .1, .05, .02, .01)


def closeout():
    load = lambda name:json.loads((ROOT/name).read_text(encoding="utf-8-sig"))
    analysis, metadata = load("d12-analysis.json"), load("d12-metadata.json")
    cleanup, storage = load("d12-cleanup-receipt.json"), load("d12-storage-final.json")
    local, bootstrap = load("d12-local-cleanup-receipt.json"), load("d12-bootstrap-cleanup-receipt.json")
    preflight, validation = load("d12-preflight.json"), load("d12-final-validation.json")
    lines = ["## 数据身份与复用证据", "",
        f"信号SHA-256：`{analysis['signal_sha256']}`；分钟数据RUN_ID：`{analysis['dataset_run_id']}`，manifest SHA-256：`{analysis['dataset_manifest_sha256']}`。股票价格不复权，收益按价格比计算。", "",
        "10-29价格来源为wenjie `signal-horizon-decay/rq1m-szse-signal-20261029-r01`，分析代码`fef0209a29c0545d99f414b227b40ec8a952620e`。原K1由`ecda2215`执行；三日K2与175天对照由`4e5e483e`验收。本轮退市信息及完整测量均使用已推送SHA `9674901c4b6559d95a202554e5a8eeea2548e6f6`。", "",
        f"原K1/K2、当日对照、换手先按已提交回读收据核对SHA；未变股票池的{validation['close_reused_rows']:,}行、{validation['close_reused_values']:,}个当日数值逐值一致，{validation['turnover_reused_rows']:,}行换手值（含首日缺失）也逐值一致。验证见d12-final-validation.json，原件未改写。", "",
        "函数级复用评核见reuse-review.json、d12-reuse-review.json：沿用eligible_panel、tail_metrics、build_exit_prices、summarize_daily/overnight和原子持久化；扩展D12处理和验收结果复用入口。默认日内行为保留，独立K2样本不受D12影响。", "",
        "本轮Windows回归54项通过，pytest 12.33秒、入口14.609秒，使用run_windows_pytest.py。覆盖D12①剔除前的池大小和基准、②估值与单独标记、逐笔查询失败回退、分段、换手及原日内/followup行为；复用测试显式阻止重跑K1/K2和未变日期当日指标。日志见d12-unit-r01.txt及回执。", "",
        "主会话原始turn_context两条均为`gpt-6.1-sol / xhigh`，见d12-model-usage.json；没有子代理、翻译或代码中的模型请求。", "", "## wenjie运行与资源", "",
        "下表日期均为2026-10-30，北京时间，保留各次实际退出状态。每阶段一个业务进程、nice 19、ionice c3、CPUQuota=100%，memory.max=8 GiB、memory.high=7 GiB、swap=0；默认早盘冻结保留，实际冻结为0。数学库与Arrow CPU/IO配额为1，现场总线程数为4。", ""]
    phases = [("limits-guard.json","跌停价参考"),("analysis-r01-guard.json","当日一致性及报价覆盖"),
              ("audit-r01-guard.json","覆盖及三日检查"),("audit-r02-guard.json","175天原池对照及换手"),
              ("d12-metadata-guard.json","D12逐笔核对"),("d12-analysis-guard.json","D12完整隔日测量")]
    rows = []
    for name,label in phases:
        d = load(name);u=d["resource_usage"]
        clock=lambda value:datetime.fromisoformat(value.replace("Z","+00:00")).astimezone(ZoneInfo("Asia/Shanghai")).strftime("%H:%M:%S")
        rows.append([label,clock(d["start_ts"])+"–"+clock(d["end_ts"]),d["exit_code"],f"{u['wall_seconds']:.3f}",
            f"{u['cpu_usage_seconds']:.3f}",f"{u['average_effective_cores']:.3f}",f"{d['scope_memory_peak_bytes']/1024**3:.3f}"])
    lines += [table(["阶段","起止时间","退出码","guard墙钟秒","CPU秒","平均核","峰值GiB"],rows), "",
        "原报价覆盖阶段退出1，对应已按D12处理的缺价边界；完整隔日阶段退出0。所有guard的OOM、max及high事件为0。解释器为`/tmp/wenjie-sirui-server-environment/ca84a8498b019bf0/venv/bin/python`；rqdatac 3.5.3.1。", ""]
    phase=analysis["phase_seconds"]
    rows=[[label,f"{phase[key]:.3f}"] for key,label in (("k1_reference_seconds","复用身份及参考数据"),("minute_read","分钟读取及SHA"),
        ("prices","配对、价格及标记"),("metrics","指标及K3"),("write","逐日价格持久化"))]
    rows.append(["汇总与收尾",f"{analysis['wall_seconds']-sum(phase.values()):.3f}"])
    wall=load("d12-analysis-guard.json")["resource_usage"]["wall_seconds"]
    lines += [table(["完整测量阶段","墙钟秒"],rows), "",
        f"完整业务墙钟{analysis['wall_seconds']:.3f}秒、CPU {analysis['cpu_seconds']:.3f}秒；含guard吞吐约{175/wall:.3f}交易日/秒、{validation['effective_stock_days']/wall:.1f}有效股票日/秒。按PLAN只记录耗时，没有速度门或多进程试验。", "",
        f"D12业务调用为4次instruments，每笔一次；四笔均查询成功。SDK取数前后额度差{metadata['after']['bytes_used']-metadata['before']['bytes_used']:,}字节，socket接收{metadata['network']['received_payload_bytes']:,}字节，包含SDK连接及元数据载荷；两种计量口径不同。完整测量没有新增供应商行情请求，也未查Doris。既有limit_down参考继续复用。", "", "## 容量、保留与清理", "",
        f"续跑准入重新读取账户摘要、S3硬配额和系统盘配额；沿用沪市已登记的签名基数与剩余包络，加米筐全期取数峰值24 GB、其他任务8 GiB及本任务256 MiB后，保守峰值{preflight['conservative_peak_bytes']:,}字节，低于硬配额{preflight['hard_quota_bytes']:,}字节。系统盘可用{preflight['system_available_bytes']:,}字节，高于要求{preflight['required_system_free_bytes']:,}字节。S3摘要无新鲜度水位，不当作实时余量。", "",
        f"结果根为`/home/wenjie/hdd-store/outputs/sirui/signal-overnight-hold/overnight-20261030-r01/`，期末{storage['result_files']}个文件、{storage['result_bytes']:,}字节，含原已验收对照和本轮175份出场价格表；guard原件另存公共guard目录。本轮规范结果在`complete-d12-r01/`，元数据在`d12-r01/`。", "",
        "原池当日对照和换手供复用证明；首轮两份小型日级价格原件仍被原清理收据引用，作为有界历史核验材料保留。本轮完整指标、价格和标记供用户复核及新信号复评，保留到信号周期研究结束，最迟2026-12-31复查。没有新增归档，也没有删除S3研究结果。", "",
        f"临时检出`/tmp/wenjie-overnight-hold-d12-20261030-01a18c6b`已普通删除并回查不存在，清理{cleanup['removed_files']:,}个文件、逻辑{cleanup['removed_logical_bytes']:,}字节、文件分配{cleanup['removed_allocated_bytes']:,}字节；另清理空启动目录{bootstrap['files']}个文件、逻辑{bootstrap['logical_bytes']:,}字节。均为tmpfs，不计作ext4或S3配额释放。", "",
        "删除前逐项核对属主、设备、无链接、Git状态、已发布SHA、进程命令/工作目录/映射/打开文件、scope和定时器；本轮两个scope均inactive，任务锁已移除。删除后对全部保留结果和guard完整回读并重验SHA，信号和原分钟manifest身份也一致，见d12-cleanup-receipt.json。", "",
        f"本机明确任务运行目录已清理，移除{local['removed_files']}份测试暂存、{local['removed_logical_bytes']:,}逻辑字节；54项测试的原始日志及回执保留，物理分配变化未单独测量。报告与证据总量约3.2 MB，低于5 MB；回读收据保留原始SHA，证据目录关闭Git文本换行转换。", "",
        "历史清理核验限制：首轮默认pytest共享根`C:/Users/19927/AppData/Local/Temp/pytest-of-19927`曾因目录读取被拒而未清点，记录保留在原local-cleanup-receipt.json。本轮测试全部使用明确的任务basetemp并已清理，未扩大清理到共享目录。", "", "## 提交与交付状态", "",
        "D12的PLAN修改先以`b2e48f2ce253bafbe905382c3f85efffc4a6297a`单文件提交推送；代码与54项测试随后以`9674901c4b6559d95a202554e5a8eeea2548e6f6`提交推送。服务器始终运行已发布SHA，K1/K2和不受D12影响的对照未重跑。", "",
        f"wenjie正式运行检出期末为`{cleanup['canonical_checkout_head']}`，本任务未同步或修改它；wangly未使用。深市生产、深市补算、沪市定参、米筐全期取数及因子候选表任务的检出、输出、scope和队列均未修改。本任务没有训练或因子计算。", "",
        "隔日主表、全期分段与K3、停牌/跌停/回退占比及条件收益、前后半段、月度和跨非交易日组结果均已完成。D12共4笔①、0笔②，无新增同类记录；没有待运行的科学测量或本轮临时检出。", ""]
    return "\n".join(lines)


def render():
    summary = pd.read_csv(ROOT/"d12-summary.csv", float_precision="round_trip")
    periods = pd.read_csv(ROOT/"d12-periods.csv", float_precision="round_trip")
    gaps = pd.read_csv(ROOT/"d12-gaps.csv", float_precision="round_trip")
    daily = pd.read_parquet(ROOT/"d12-daily_metrics.parquet")
    coverage = pd.read_csv(ROOT/"d12-coverage.csv")
    analysis = json.loads((ROOT/"d12-analysis.json").read_text(encoding="utf-8"))
    metadata = json.loads((ROOT/"d12-metadata.json").read_text(encoding="utf-8"))
    k3 = json.loads((ROOT/"d12-k3.json").read_text(encoding="utf-8"))
    def get(q, clock, metric):
        return summary.loc[summary.q.eq(q)&summary.exit.eq(clock)&summary.metric.eq(metric)].iloc[0]
    peaks = []
    for q in QS:
        best = summary.loc[summary.q.eq(q)&summary.metric.eq("L")].sort_values("mean", ascending=False).iloc[0]
        peaks.append(f"q={q:.0%}：{LABELS[best['exit']]}，L {best['mean']:.2f} bp（t={best['t']:.2f}）")
    next_peaks = [summary.loc[summary.q.eq(q)&summary.metric.eq("L")&summary.exit.ne("same_close")]
                  .sort_values("mean", ascending=False).iloc[0] for q in QS]
    next_text = "；".join(f"q={q:.0%}为{LABELS[v['exit']]}，L {v['mean']:.2f} bp（t={v['t']:.2f}）" for q,v in zip(QS,next_peaks))
    lines = ["# 旧深市信号隔日持有预检", "", "**隔日收益低于当日收盘对照，隔夜出现回吐。** 隔日出场的峰值："+next_text+"。主表五档q的所有T+1出场格子，L及两种超额均未超过30 bp。", "",
        "包含当日对照的最高点："+"；".join(peaks)+"。", "",
        "175个进场日，按天等权；全部为每笔毛收益，不计成本。测试期已被看过多次，结论只作观察性预检。D12核对的4笔均为①，从相关进场日的隔日股票池及当日对照池中剔除；全期没有新增同类股票日，②为0笔。", "",
        "## 多头收益与超额", "", "单位bp，括号内为普通逐日均值t值，未作序列相关修正。粗体表示未四舍五入均值超过30 bp。", ""]
    rows = []
    for q in QS:
        for clock in EXITS:
            values = [get(q, clock, m) for m in ("L", "L_excess", "L_index_excess")]
            rows.append([f"{q:.0%}", LABELS[clock], *[f"{number(v['mean'], highlight=True)}（{v['t']:.2f}）" for v in values]])
    lines += [table(["q", "出场", "L（t）", "L−股票池（t）", "L−中证1000（t）"], rows), ""]
    for metric, label in (("L", "L"), ("L_excess", "股票池超额"), ("L_index_excess", "中证1000超额")):
        above = summary.loc[summary.q.isin(QS)&summary.metric.eq(metric)&summary["mean"].gt(30)]
        cells = [f"{q:.0%}："+"、".join(LABELS[h] for h in EXITS if h in set(part.exit)) for q, part in above.groupby("q", sort=False)]
        lines.append(f"{label}超过30 bp的格子共{len(above)}个："+("；".join(cells) if cells else "无")+"。")
    lines += ["", "中证1000采用对应分钟结束时的指数收盘点位：进场09:36，分钟出场09:36、10:01、11:30；开盘与收盘用日线开盘和15:00点位。指数成交量、成交额为成分股合计，二者之比不是指数点位。相对指数超额近似对冲后的收益，不计期货贴水。", "",
        "## 多头分段", "", "三段在同一个多头集合上逐股计算、按天等权。各段平均值不能直接相加当作整段收益；连乘在逐股层面核对。当日收盘对照只含第一段。", ""]
    rows = []
    for q in QS:
        for clock in EXITS:
            rows.append([f"{q:.0%}", LABELS[clock], *[number(get(q, clock, m)["mean"]) for m in
                ("segment_day", "segment_overnight", "segment_next", "L")]])
    lines += [table(["q", "出场", "当日09:35→收盘", "隔夜", "T+1开盘→出场", "整段L"], rows), "",
        "## 前后半段与按月的多头L", "", "单位bp，按进场日归属时期；所有出场时点使用同一175天，剔除2026-06-30。", ""]
    rows = []
    part = periods.loc[periods.metric.eq("L")]
    for kind in ("half", "month"):
        for period in sorted(part.loc[part.period_type.eq(kind), "period"].unique()):
            for q in QS:
                block = part.loc[part.period_type.eq(kind)&part.period.eq(period)&part.q.eq(q)].set_index("exit")
                rows.append([period, f"{q:.0%}", int(block.days.iloc[0]), *[number(block.loc[h, "mean"]) for h in EXITS]])
    lines += [table(["时期", "q", "天数", *LABELS.values()], rows), "", "## 换手与跨周末、节假日", "",
        "单边换手为今天多头集合中不在昨天集合里的比例；连续入选继续持有。首日没有上一日集合，共174个换手观察。T+1 09:35组对应每天09:35换仓的收益。", ""]
    rows = []
    for q in (*QS, .3, .5):
        v = get(q, "next_09:35", "turnover")
        rows.append([f"{q:.0%}", f"{v['mean']:.2%}", int(v["days"])])
    lines += [table(["q", "平均单边换手", "观察天数"], rows), "",
        "T与T+1之间跨非交易日的进场日共37天，相邻自然日组138天。下面列跨非交易日组的L。", ""]
    rows = []
    part = gaps.loc[gaps.nontrading_gap.eq(True)&gaps.metric.eq("L")]
    for q in QS:
        block = part.loc[part.q.eq(q)].set_index("exit")
        rows.append([f"{q:.0%}", int(block.days.iloc[0]), *[number(block.loc[h, "mean"]) for h in EXITS]])
    lines += [table(["q", "天数", *LABELS.values()], rows), "", "## 停牌、跌停与回退", "",
        "先列整个有效股票池的股票日占比；停牌及D12②按T日收盘估值，分钟无成交时用同日该分钟之前最近有成交的收盘价。D4跌停仍按观测价计收益，另列标记比例与条件平均收益。", ""]
    rows = []
    for clock in EXITS[1:]:
        block = coverage.loc[coverage.exit.eq(clock)]
        n = int(block.N.sum())
        rows.append([LABELS[clock], f"{n:,}", *[f"{block[c].sum()/n:.4%}" for c in ("suspended", "stuck", "fallback", "no_t1_quote", "missing_limit")]])
    lines += [table(["出场", "有效股票日", "停牌", "跌停", "回退", "no_t1_quote", "非停牌跌停价缺失"], rows), "",
        "下面的比例以入选多头的总笔数为分母，条件L按该标记的股票笔数加权；没有对应股票时记缺失。", ""]
    rows = []
    for q in QS:
        for clock in EXITS[1:]:
            block = daily.loc[daily.q.eq(q)&daily.exit.eq(clock)]
            values = []
            for flag in ("suspended", "stuck", "fallback"):
                n = block[f"{flag}_count"].sum()
                mean = (block[f"{flag}_return"].fillna(0)*block[f"{flag}_count"]).sum()/n*1e4 if n else float("nan")
                values += [f"{n/block.long_trades.sum():.4%}", number(mean)]
            rows.append([f"{q:.0%}", LABELS[clock], *values])
    lines += [table(["q", "出场", "停牌比例", "停牌L bp", "跌停比例", "跌停L bp", "回退比例", "回退L bp"], rows), "",
        "## D12逐笔核对", "", "米筐instruments每笔调用一次，核对de_listed_date。4笔的T+1分钟分片均返回0行，停牌标记均为false；退市日期均等于T+1，因此按①剔除。", ""]
    rows = [[c["date"], c["next_date"], c["code"], c.get("symbol", ""), c["de_listed_date"], "①：剔除该股票日"] for c in metadata["cases"]]
    lines += [table(["进场日T", "T+1", "代码", "名称", "de_listed_date", "处理"], rows), "",
        "选股数量、方向剔除和股票池基准均在D12处理后的同一池上计算；主表当日收盘列使用同一个池。K1和10-29口径保留。D12②的回退实现已用合成数据覆盖，本次真实全期没有②股票日。", "",
        "## 正确性检查与复用", "",
        "K1复用176天验收：13,552个逐日数值单元及70行完整精度汇总与10-29结果逐格一致，最大差0，阈值1e-9 bp。K2复用2025-10-09、2026-02-11、2026-06-29三天的独立逐股核对，最大相对误差2.540e-16，阈值1e-12；D12没有改变这三个样本日。", "",
        f"K3全期通过：175天全部有效股票池、所有出场时点逐股核对三段连乘，最大绝对误差{k3['max_chain_error']:.3e}，阈值1e-12。D4状态为`{analysis['D4']}`。", "",
        f"当日对照{analysis['reuse']['close_days_reused']}天逐值复用，D12改变股票池的4天只更新必要行；换手复用其余日期，只更新受这些股票池变化影响的{len(analysis['reuse']['turnover_transition_days_updated'])}个日间过渡。原175天当日对照和换手原件保留，未重写。", "",
        "完整7档q的L、S、A、多空差、股票池超额、RankIC、截面标准差、标准差、t值、正收益天数占比见d12-summary.csv；逐日结果见d12-daily_metrics.parquet，分时期与跨非交易日结果见d12-periods.csv、d12-gaps.csv。", ""]
    return "\n".join(lines)+"\n"+closeout()


if __name__ == "__main__":
    destination = ROOT.parent/"2026-10-30-signal-overnight-hold.md"
    destination.write_text(render(), encoding="utf-8")
    print(destination.name)
