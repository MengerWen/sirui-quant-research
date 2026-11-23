"""Build the SZSE preflight tables and figures from signed summaries and bounded count receipts."""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from statistics import mean, median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
import numpy as np

OUT = Path(__file__).resolve().parent
NOV = OUT.parent
OCT = NOV.parent / "2026-10"
ENDPOINTS = ("09:35", "10:00", "10:30", "11:30", "13:00", "14:00", "14:25", "14:57", "15:00")
TABLES = ("order", "trade", "cancel")
LIMITS = (3e6, 1e7, 3e7, 1e8, 3e8, float("inf"))
SOURCES = {
    "opening": NOV / "2026-11-21-szse344-n02-evidence/workload-shape.csv",
    "calendar": NOV / "2026-11-01-szse-incremental-completion-evidence/result-collection-final.json",
    "early_l1": OCT / "2026-10-08-market-layer-precheck-evidence/szse_market_daily.tsv",
    "late_l1": NOV / "2026-11-01-szse-incremental-production-evidence/workload-capacity-r01.json",
    "new": NOV / "2026-11-22-szse344-n02-p1-quote-sweep-evidence.json",
    "old": NOV / "2026-11-22-szse344-n02-p1-candidate-reduction-evidence.json",
    "structure_v8": OCT / "2026-10-26-factor-computation-evidence/z2-final-delivery-audit.json",
    "v8_overlap": OCT / "2026-10-26-factor-computation-evidence/z2-pipeline-benchmark-r01-result.json",
    "f40_finalize": OCT / "2026-10-24-f40-full-period-evidence/finalization-guard.json",
    "kernel_finish": OCT / "2026-10-22-kernel-601-v7-complete-evidence/formal-r01/business-complete.json",
    "receipts": OUT / "read-receipts.json",
    "manifest": OUT / "manifest-counts.csv",
}
TASK_NAMES = {
    "1": "逐笔取数与状态准备",
    "2": "冻结参数产因子",
    "3": "重新定参",
    "4": "定参与因子产出",
}


def read_json(source):
    return json.loads(SOURCES[source].read_text(encoding="utf-8-sig"))


def read_table(source, delimiter=","):
    with SOURCES[source].open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream, delimiter=delimiter))


def write_table(name, rows):
    with (OUT / name).open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def minute(label):
    hour, minute_value = map(int, label.split(":"))
    return hour * 60 + minute_value - 570


def bin_number(pairs):
    return next(i for i, limit in enumerate(LIMITS) if pairs < limit)


def cohort(date):
    return date[:4] if date < "2026" else ("2026H1" if date <= "2026-06-30" else "2026H2")


def population(receipts):
    calendar = read_json("calendar")["dates"]
    calibration = read_json("kernel_finish")["completed_dates"]
    assert len(calendar) == len(set(calendar)) == 683
    assert len(calibration) == 601 and calibration == calendar[:601]
    early = {r["date"]: r for r in read_table("early_l1", "\t")}
    late = {r["date"]: r for r in read_json("late_l1")["daily"]}
    counts = {r["date"]: r for r in read_table("manifest")}
    shots = {r["date"]: r for r in receipts["snapshot_read"]["dates"]}
    opening = read_table("opening")
    assert [r["date"] for r in opening] == calendar
    assert set(counts) == set(calendar)
    rows = []
    for row in opening:
        day = row["date"]
        count = counts[day]
        assert count["manifest_status"] == "loaded", count
        if day in late:
            l1 = int(late[day]["total_num_trades"])
            stocks = int(late[day]["observed_stock_days"])
            max_stock_trades = int(late[day]["max_stock_num_trades"])
        else:
            l1 = int(early[day]["trades"])
            stocks = int(early[day]["n_rows"])
            max_stock_trades = None
        if day in shots:
            shot = shots[day]
            assert shot["l1_trades"] == l1
            assert shot["l1_universe"] == stocks or (day in late and shot["l1_traded"] == stocks)
            assert {m["table"]: int(m["target_rows"]) for m in shot["manifests"]} == {
                table: int(count[f"{table}_manifest_rows"]) for table in TABLES}
        rows.append(dict(
            date=day, cohort=cohort(day), calibration=day in calibration,
            opening_rows=int(row["opening_input_rows"]), opening_candidates=int(row["total_pair_candidates"]),
            max_stock_pairs=int(row["max_stock_pairs"]), most_pairs_stock=row["most_pairs_stock"],
            opening_load_layer=bin_number(int(row["max_stock_pairs"])),
            l1_stock_count=stocks, l1_stock_count_basis="observed_stock_days" if day in late else "l1_rows",
            l1_full_trade_count=l1, l1_max_stock_trades=max_stock_trades,
            **{f"full_{t}_manifest_rows": int(count[f"{t}_manifest_rows"]) for t in TABLES},
            snapshot_sample=day in shots,
        ))
    for group in sorted({r["cohort"] for r in rows}):
        members = sorted((r for r in rows if r["cohort"] == group),
                         key=lambda r: (r["l1_full_trade_count"], r["date"]))
        median_open = median(r["opening_rows"] for r in members)
        for rank, row in enumerate(members):
            row["daily_trade_tercile"] = 1 + (3 * rank // len(members))
            row["ordinary_open_heavy_day"] = row["opening_rows"] <= median_open and row["daily_trade_tercile"] == 3
    write_table("daily-coverage.csv", rows)
    return rows


def trade_curve(pop, shots):
    """Expand sampled count fractions with observed day-level L1 trade totals."""
    rows = []
    for scope, target in (("683", pop), ("601", [r for r in pop if r["calibration"]])):
        by_date = {r["date"]: r for r in target}
        by_layer = {}
        for row in target:
            key = (row["cohort"], row["daily_trade_tercile"])
            by_layer.setdefault(key, []).append(row)
        total = {t: np.zeros(3) for t in ENDPOINTS}
        layers = []
        sample_ratios = {t: [] for t in ENDPOINTS}
        for key, members in sorted(by_layer.items()):
            local = [r for r in shots if r["date"] in by_date
                     and (by_date[r["date"]]["cohort"], by_date[r["date"]]["daily_trade_tercile"]) == key]
            same_cohort = [r for r in shots if r["date"] in by_date and cohort(r["date"]) == key[0]]
            used = local or same_cohort
            mass = sum(r["l1_full_trade_count"] for r in members)
            layer = dict(target_days=scope, cohort=key[0], daily_trade_tercile=key[1],
                         population_days=len(members), population_trade_count=mass,
                         own_dates="|".join(r["date"] for r in local),
                         donors="|".join(r["date"] for r in used),
                         weighting="own-tercile" if local else "same-cohort provisional substitution")
            for t in ENDPOINTS:
                e = [r["endpoints"]["11:30" if t == "13:00" else t] for r in used]
                denominator = sum(v["l1_common"] for v in e)
                lower = sum(v["before"] - v["auction"] for v in e) / denominator
                upper = sum(v["after"] - v["auction"] for v in e) / denominator
                point = lower if t in ("14:57", "15:00", "11:30", "13:00") else mean((lower, upper))
                total[t] += mass * np.array((point, lower, upper))
                if t == "14:57":
                    layer.update(end_fraction=point, endpoint_bracket_upper=upper)
            layers.append(layer)
        for shot in (r for r in shots if r["date"] in by_date):
            anchor = shot["endpoints"]["09:35"]
            base = mean((anchor["before"], anchor["after"])) - anchor["auction"]
            for t in ENDPOINTS:
                e = shot["endpoints"]["11:30" if t == "13:00" else t]
                v = (e["before"] if t in ("14:57", "15:00", "11:30", "13:00")
                     else mean((e["before"], e["after"]))) - e["auction"]
                sample_ratios[t].append(v / base)
        anchor, low, high = total["09:35"]
        for t, (point, lower, upper) in total.items():
            med, p10, p90 = np.quantile(sample_ratios[t], [.5, .1, .9])
            rows.append(dict(
                metric="trade_count", target_days=scope, time=t,
                point=point, lower=lower, upper=upper, unit="executions",
                opening_denominator=anchor, multiple=point/anchor,
                multiple_low=1 if t == "09:35" else lower/high,
                multiple_high=1 if t == "09:35" else upper/low,
                sample_median=med, sample_p10=p10, sample_p90=p90, sample_days=len(sample_ratios[t]),
                source="snapshot num_trades bracket x same-cohort L1 day totals",
            ))
        if scope == "683":
            write_table("trade-strata.csv", layers)
    return rows


def stock_curves(event_days):
    stocks = [stock for day in event_days for stock in day["stocks"]]
    assert all(s["status"] == "observed" for s in stocks)
    assert all(s["rows"][0]["end"] == "09:35" for s in stocks)
    results = {}
    rows = []
    for metric in (*TABLES, "cancel_submit_1s", "rows"):
        def amount(row):
            if metric == "cancel_submit_1s":
                return row[metric]
            if metric == "rows":
                return sum(row["counts"].values())
            return row["counts"][metric]
        base = [amount(stock["rows"][0]) for stock in stocks]
        results[metric] = {}
        for i, t in enumerate(ENDPOINTS):
            items = [amount(s["rows"][i]) for s in stocks]
            ratios = [n/d for n, d in zip(items, base, strict=True)]
            value = sum(items) / sum(base)
            results[metric][t] = (value, min(ratios), max(ratios))
            rows.append(dict(metric=metric, target_days="6-stock-days", time=t,
                             point=sum(items), lower=None, upper=None, unit="rows or opportunities",
                             opening_denominator=sum(base), multiple=value,
                             multiple_low=min(ratios), multiple_high=max(ratios),
                             sample_median=median(ratios), sample_p10=np.quantile(ratios,.1),
                             sample_p90=np.quantile(ratios,.9), sample_days=3,
                             source="two specified stocks x three days; sample only"))
    fractions = {}
    for key in TABLES:
        continuous_with_pre = sum(s["rows"][-2]["counts"][key] + s["phases"]["before_open"].get(key, 0)
                                  for s in stocks)
        all_rows = continuous_with_pre + sum(s["phases"][phase].get(key, 0) for s in stocks
                                            for phase in ("lunch", "closing"))
        fractions[key] = continuous_with_pre / all_rows
    return rows, results, fractions


def physical_curves(pop, trade, stock, fractions):
    """Use the exact all-day manifest and the opening ledger to anchor the read model."""
    result = {}
    extra = []
    for scope, target in (("683", pop), ("601", [r for r in pop if r["calibration"]])):
        all_rows = {k: sum(r[f"full_{k}_manifest_rows"] for r in target) for k in TABLES}
        exact = sum(all_rows.values())
        opening = sum(r["opening_rows"] for r in target)
        replay_endpoint = sum(all_rows[k]*fractions[k] for k in TABLES)
        t = {row["time"]: row["multiple"] for row in trade if row["target_days"] == scope}
        progress = {k: {end: ((t[end] - 1)/(t["14:57"]-1) if k == "trade" else
                              (stock[k][end][0]-1)/(stock[k]["14:57"][0]-1))
                         for end in ENDPOINTS[:-1]} for k in TABLES}
        result[scope] = {}
        for end in ENDPOINTS:
            if end == "15:00":
                result[scope][end] = (exact/opening, exact/opening, exact/opening)
            else:
                maturity = [progress[k][end] for k in TABLES]
                weighted = sum(progress[k][end] * all_rows[k] for k in TABLES) / exact
                result[scope][end] = (
                    1+(replay_endpoint/opening-1)*weighted,
                    1+(replay_endpoint/opening-1)*min(maturity),
                    1+(exact/opening-1)*max(maturity),
                )
            point, low, high = result[scope][end]
            extra.append(dict(metric="physical_rows",target_days=scope,time=end,
                              point=point*opening,lower=low*opening,upper=high*opening,unit="manifest-equivalent rows",
                              opening_denominator=opening,multiple=point,multiple_low=low,multiple_high=high,
                              sample_median=None,sample_p10=None,sample_p90=None,
                              sample_days=len(target) if end in ("09:35","15:00") else 0,
                              source="manifest exact for 15:00 (includes auctions); modeled 09:35-14:57"))
    return result, extra


def calibration_stages(receipts):
    v7 = receipts["structural_native_reads"][0]["fields"]["daily_wall_seconds"]
    v8 = read_json("structure_v8")["run_summary"]["daily_wall_seconds"]
    finalize = read_json("f40_finalize")["business_command_timing"]["active_wall_seconds"]
    v8_day_hours = v8["mean"]*v8["count"]/3600
    # The historical dual-day deployment started after day 370. The two-day
    # experiment supplies the conditional overlap credit for the later dates.
    v8_overlap_factor = (370 + 231*80.220344/95.380920)/601
    stages = {
        "kernel_observe": (598*61.046662+55.510016+79.678544+52.343910)/3600,
        "kernel_reduce": 253.718457/3600,
        "structure_v7": v7["mean"]*v7["count"]/3600,
        "structure_reduce": 1654.244/3600,
        "structure_v8_extra": v8_day_hours*v8_overlap_factor,
        "structural_delivery": 12.234/3600,
        "f40_episode": 601*2.06/3600, "f40_anchor": 601*14.72/3600,
        "f40_cost": 601*16.28/3600, "f40_match": (600*27.36+28.37)/3600,
        "f40_finalize": finalize/3600,
    }
    return stages, v8_day_hours-stages["structure_v8_extra"]


def factor_parameters(forecast):
    ordinary = forecast["ordinary_model"]
    assumptions = forecast["assumptions"]
    days = 683
    return dict(
        point=forecast["point_h"], conservative=forecast["conservative_h"],
        fixed=(ordinary["wall_seconds_intercept"]+ordinary["gap_median_seconds"]
               + assumptions["publication_same_version_median_s"])*days/3600,
        tail=sum(row["tail_point_seconds"] for row in forecast["tail_bins"].values())/3600,
        publish=assumptions["publication_same_version_median_s"]*days/3600,
    )


def factor_cost(parameters, rows, match, *, conservative=False):
    p = parameters
    base = p["conservative"] if conservative else p["point"]
    return p["fixed"] + (base-p["fixed"]-p["tail"])*(.6*rows+.4*match) + p["tail"]*match


def runtime_curves(physical, stock, forecasts, stages, opening_rows, v8_overlap_credit):
    runtime = []
    p = {k: factor_parameters(v) for k, v in forecasts.items()}
    base_io = opening_rows/14.22e6*6.357/3600
    slower_io = opening_rows/14.22e6*8.255/3600
    replay_proxy = (1.785928713+4.829720168)*opening_rows/24_219_485/9.4/3600
    recovery_delta = (14.746388889 - sum(v for k, v in stages.items() if k.startswith("f40")))
    for t in ENDPOINTS:
        r, r_low, r_high = physical["683"][t]
        k, k_low, k_high = physical["601"][t]
        m, m_low, m_observed_hi = stock["cancel_submit_1s"][t]
        m_high = max(m_observed_hi, 1+2*(r_high-1))
        phase = "conditional" if t not in ("09:35", "15:00") else ("O5" if t=="09:35" else "auction_not_estimated")
        io = (max(r*base_io,r*replay_proxy), r_low*base_io, r_high*(slower_io+replay_proxy))

        def fit(row_scale, match_scale):
            total = 0.0
            for key, value in stages.items():
                if key in ("structural_delivery",):
                    multiplier = 1.0
                elif key in ("kernel_observe",):
                    multiplier = .8*row_scale+.2*match_scale
                elif key in ("f40_anchor", "f40_cost", "f40_match"):
                    multiplier = match_scale
                else:
                    multiplier = row_scale
                total += value*multiplier
            return total
        cal = (fit(k,m), fit(k_low,m_low), fit(k_high,m_high)+v8_overlap_credit*k_high)
        for version, param in p.items():
            factors = (factor_cost(param,r,m), factor_cost(param,r_low,m_low),
                       factor_cost(param,r_high,m_high,conservative=True))
            for task, values, days, title, denominator, condition in (
                ("1",io,"683","37713a497+1e202ef4a",base_io,"nominal order-drain+known shared state preparation; replay-only total unidentified"),
                ("2",factors,"683",version,param["point"],"344 O5 signed anchor; equal-work extended 344 case, window/output not implemented"),
                ("3",cal,"601","kernel S1/v7 + structural v7/v8 + F40 6faf0f9b",sum(stages.values()),"historical sequential reconstruction recipe; longer-window support sizes unverified"),
                ("4",tuple(x+y for x,y in zip(cal,factors,strict=True)),"601+683",version+" + historical calibration",
                 sum(stages.values())+param["point"],"calibration freeze/readback before production; task 1 already inside applicable stages"),
            ):
                if task in ("1","3") and version != "1e202ef4a":
                    continue
                point, low, high = values if t != "15:00" else (None,None,None)
                runtime.append(dict(task=task,version=title,time=t,days=days,universe="signed XSHE production pool",
                                    mode="one cumulative checkpoint",basis=phase,unit="hours",
                                    point_h=point,low_case_h=low,high_case_h=high,
                                    o5_denominator_h=denominator,multiple=point/denominator if point else None,
                                    multiple_low=low/denominator if point else None,
                                    multiple_high=high/denominator if point else None,
                                    row_multiple_683=r,row_multiple_601=k,match_proxy_multiple=m,
                                    dense_match_stress_multiple=m_high,resource="16 cores / 100 GiB / 0 swap",
                                    same_residency_stress_gib=(26.87*m_high if task=="2" and version=="1e202ef4a"
                                                               else 68.77*m_high if task=="3" else None),
                                    output_sections=1,conditions=condition))
    return runtime, p, dict(io_point_h=base_io,io_slower_h=slower_io,shared_state_proxy_h=replay_proxy,
                           historical_f40_extra_clock_h=recovery_delta)


def compare_history(pop, old_case, new_case, old_forecast):
    """Anchor on full independent P75/extreme runs, then score the earlier ten-day receipt order."""
    old_trace = old_case["p75_trace"]
    new_trace = new_case["trace"]
    uniform = new_trace["resources"]["wall_seconds"]/old_trace["resources"]["wall_seconds"]
    regular = (new_trace["first_day_metrics"]["last_stock_ready"] /
               old_trace["last_stock_ready_seconds"])
    bbo = (new_case["extreme"]["heavy_stock"]["bbo_nanoseconds"] /
           old_case["extreme"]["observed_stock_stage_nanoseconds"]["bbo_parallel"])
    baselines = old_forecast["ordinary_model"]
    dates = {r["date"]: r for r in pop}
    predicted = []
    for row in old_case["cohort"]["days"]:
        number = row["opening_rows"]
        day = row["date"]
        observed_ready = row["last_stock_ready_seconds"]
        regular_budget = baselines["wall_seconds_intercept"]+baselines["wall_seconds_per_million_rows"]*number/1e6
        tail = max(0.0, observed_ready-regular_budget)
        by_stage = (observed_ready-tail)*regular+tail*bbo
        closeout = row["complete_seconds"]-observed_ready
        input_rows = dates[day]["opening_rows"]
        predicted.append(dict(date=day,case=row["case"],layer=dates[day]["opening_load_layer"],
                              comparable_publish=bool(row["publication"]),old_seconds=row["complete_seconds"],
                              old_rows=number,forecast_new_rows=input_rows,stage_ready_forecast_s=by_stage,
                              row_forecast_s=row["complete_seconds"]*input_rows/number,
                              uniform_forecast_s=row["complete_seconds"]*uniform,
                              stage_forecast_s=by_stage+closeout))
    forecasts_digest = hashlib.sha256(json.dumps(predicted,sort_keys=True).encode()).hexdigest()
    actual = {r["date"]:r for r in new_case["cohort"]["days"]}
    for row in predicted:
        current = actual[row["date"]]
        assert current["opening_rows"] == row["forecast_new_rows"] and current["accepted"]
        assert bool(current["publication"]) == row["comparable_publish"]
        row.update(new_seconds=current["complete_seconds"],new_ready_s=current["last_stock_ready_seconds"],
                   actual_change_s=current["complete_seconds"]-row["old_seconds"])
        for method in ("row", "uniform", "stage"):
            error = row[f"{method}_forecast_s"]-row["new_seconds"]
            row[f"{method}_signed_error_s"] = error
            row[f"{method}_absolute_error_s"] = abs(error)
            row[f"{method}_relative_error"] = error/row["new_seconds"]
            row[f"{method}_direction_correct"] = int(np.sign(row[f"{method}_forecast_s"]-row["old_seconds"])
                                                    == np.sign(row["actual_change_s"]))
    diagnostics = {}
    for method in ("row","uniform","stage"):
        valid = [r for r in predicted if not r["comparable_publish"]]
        weights = {i:sum(r["opening_load_layer"]==i for r in pop) for i in range(len(LIMITS))}
        weighted_seconds = 0.0
        absolute_seconds = 0.0
        represented = 0
        for layer, count in weights.items():
            records = [r for r in valid if r["layer"]==layer]
            if records:
                weighted_seconds += count*mean(r[f"{method}_signed_error_s"] for r in records)
                absolute_seconds += count*mean(r[f"{method}_absolute_error_s"] for r in records)
                represented += count
        diagnostics[method] = dict(
            represented_days=represented, conditional_signed_error_hours=weighted_seconds/3600,
            conditional_absolute_error_hours=absolute_seconds/3600,
            pooled_mae_seconds=mean(r[f"{method}_absolute_error_s"] for r in valid),
            pooled_mape=mean(abs(r[f"{method}_relative_error"]) for r in valid),
            predicted_guard_seconds=sum(r[f"{method}_forecast_s"] for r in predicted)
                    +old_case["cohort"]["resources"]["wall_seconds"]
                    -sum(r["old_seconds"] for r in predicted),
        )
    return predicted, dict(forecast_sha256=forecasts_digest, uniform_factor=uniform,
                           ordinary_ready_factor=regular, extreme_bbo_factor=bbo,
                           diagnostics=diagnostics)


def five_column_cases(runtime, io, parameters):
    rows = []
    for r in runtime:
        if r["task"]!="2" or r["version"]!="1e202ef4a" or not r["point_h"]:
            continue
        fixed_and_input = parameters["fixed"] + io["io_point_h"]*r["row_multiple_683"]
        base_remainder = max(0.0, parameters["point"]-parameters["fixed"]-io["io_point_h"])
        remainder = max(0.0, r["point_h"]-fixed_and_input)
        for retained_share in (.10,.25,.50):
            base = parameters["fixed"] + io["io_point_h"] + retained_share*base_remainder
            hours = fixed_and_input + retained_share*remainder
            rows.append(dict(time=r["time"],days=683,output_columns=5,version="1e202ef4a unit-work proxy",
                             retained_other_cost_share=retained_share,point_h=hours,o5_denominator_h=base,
                             multiple=hours/base,unit="hours",status="sensitivity; no full-pool five-column O5 measurement"))
    return rows


def frequency(physical, stock, param, publication):
    curve_times = [0] + [minute(t) for t in ENDPOINTS[:-1]]
    raw = [0] + [physical["683"][t][0] for t in ENDPOINTS[:-1]]
    match = [0] + [stock["cancel_submit_1s"][t][0] for t in ENDPOINTS[:-1]]
    panel_bytes = sum(a["bytes"] for a in publication["sections"]["model328"]["artifacts"]
                      if a["role"]=="panel")
    associated_bytes = sum(a["bytes"] for s in publication["sections"].values()
                           for a in s["artifacts"])
    result = []
    for step in (5,15,30,60):
        regular = [x for start,stop in ((0,120),(210,327)) for x in range(start+step,stop+1,step)]
        times = sorted(set(regular)|{120,327})
        cumulative_r = float(np.interp(times,curve_times,raw).sum())
        cumulative_m = float(np.interp(times,curve_times,match).sum())
        last_m = match[-1]
        recent_m = sum(float(np.interp(t,curve_times,match)-np.interp(t-5,curve_times,match)) for t in times)
        for mode, rows, candidates in (
            ("cumulative_independent",cumulative_r,cumulative_m),
            ("cumulative_shared_replay",raw[-1],cumulative_m),
            ("last5_independent_prefix",cumulative_r,recent_m),
            ("last5_shared_replay",raw[-1],recent_m),
            ("additive_state_and_checkpoints",raw[-1],last_m),
        ):
            work = factor_cost(param,rows,candidates) + (len(times)-1)*param["publish"]
            # The additive row only prices work passes and publication at the reference rates.
            result.append(dict(frequency_minutes=step,sections_per_day=len(times),mode=mode,
                               ready_rows_multiple=rows,score_work_multiple=candidates,
                               publish_h_683=param["publish"]*len(times),
                               merged_panel_reference_bytes_683=panel_bytes*len(times)*683,
                               audited_payload_reference_bytes_683=associated_bytes*len(times)*683,
                               equal_work_reference_h=work,unit="hours",o5_denominator_h=param["point"],
                               multiple=work/param["point"],scope="conditional 344-equivalent unit prices; no long-window implementation"))
    return result


def plots(work, runtime):
    font = Path("C:/Windows/Fonts/msyh.ttc")
    if font.exists():
        font_manager.fontManager.addfont(font)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=font).get_name()
    plt.rcParams.update({"axes.spines.top":False,"axes.spines.right":False,"font.size":10})
    xs = [minute(t) for t in ENDPOINTS]
    colors = ("#234C75","#178075","#A84826","#75639B")

    def setup(ax, all_labels=True):
        ax.set_xlim(0,330)
        ax.axvspan(120,210,color="#EBEEF1")
        ax.axvspan(327,330,color="#F9EED8")
        ax.grid(axis="y",linewidth=.6,color="#DEE4EA")
        ax.set_axisbelow(True)
        ticks = [5,60,120,210,270,295,327]
        labels = ["09:35","10:30","11:30","13:00","14:00","14:25","14:57"]
        ax.set_xticks(ticks,labels if all_labels else None)
        ax.text(165,.96,"午休",transform=ax.get_xaxis_transform(),ha="center",va="top",color="#4F5D75")

    fig, ax = plt.subplots(figsize=(10.6,5.2))
    setup(ax)
    specs = (("order","6-stock-days","委托｜6 股日样本"),
             ("cancel","6-stock-days","撤单｜6 股日样本"),
             ("trade_count","683","成交｜683 日加权推算"),
             ("cancel_submit_1s","6-stock-days","撤后 1 秒同侧新单机会｜6 股日样本"))
    for (metric,scope,label),color in zip(specs,colors,strict=True):
        group = [r for r in work if r["metric"]==metric and r["target_days"]==scope]
        vals = [r["multiple"] for r in group]
        lim = len(group)-1
        ax.plot(xs[:lim],vals[:lim],marker="o",ms=3,label=label,color=color,
                linestyle="-" if metric=="trade_count" else "--",linewidth=1.7)
        if metric=="trade_count":
            ax.fill_between(xs[:lim],[r["multiple_low"] for r in group][:lim],
                            [r["multiple_high"] for r in group][:lim],color=color,alpha=.13)
            ax.plot(xs[-1],vals[-1],marker="D",ms=4,color=color)
    ax.set(ylabel="累计倍数（09:35 = 1）",ylim=(0,None))
    ax.set_title("深市日内负载｜首小时增量集中，匹配形状需单独计数",loc="left",pad=12)
    ax.legend(loc="upper left",ncol=2,frameon=False,fontsize=9)
    fig.text(.10,.019,"成交线按同期日级成交权重外推，带状仅反映快照边界。虚线只连接样本截点，收盘撮合单列。",fontsize=9,color="#4F5D75")
    fig.tight_layout(rect=(0,.06,1,1))
    fig.savefig(OUT/"workload.png",dpi=180)
    plt.close(fig)

    fig, axes = plt.subplots(2,2,figsize=(11,7.15))
    for (task,name), ax, color in zip(TASK_NAMES.items(),axes.flat,colors,strict=True):
        selected = [r for r in runtime if r["task"]==task and r["point_h"] is not None
                    and (r["version"].startswith(("1e202ef4a","37713a497","kernel")))]
        setup(ax)
        t = [minute(r["time"]) for r in selected]
        ax.plot(t,[r["point_h"] for r in selected],color=color,linestyle="--",lw=1.7,marker="o",ms=3)
        ax.fill_between(t,[r["low_case_h"] for r in selected],
                        [r["high_case_h"] for r in selected],color=color,alpha=.15)
        ax.set_title(f"{task}  {name}",loc="left")
        ax.set(ylabel="整批小时",ylim=(0,max(r["high_case_h"] for r in selected)*1.14))
        first,last=selected[0],selected[-1]
        ax.annotate(f"{first['point_h']:.2f} h",(t[0],first["point_h"]),xytext=(7,5),textcoords="offset points",color=color)
        ax.annotate(f"{last['point_h']:.0f} h · {last['multiple']:.1f}×",
                    (t[-1],last["point_h"]),xytext=(-6,-16),ha="right",textcoords="offset points",color=color)
    fig.suptitle("单一累计截点的整批工期｜扩窗为条件情景",x=.068,ha="left",fontsize=15)
    fig.text(.085,.021,"①仅估可量化的取数与共享准备。②沿用 344 列等工作假设。③、④包含历史定参依赖。阴影为低、高情景。",fontsize=9,color="#4F5D75")
    fig.tight_layout(rect=(0,.06,1,.94))
    fig.savefig(OUT/"runtime.png",dpi=180)
    plt.close(fig)


def main():
    receipts = read_json("receipts")
    pop = population(receipts)
    trade = trade_curve(pop, receipts["snapshot_read"]["dates"])
    observed, stock, fractions = stock_curves(receipts["event_read"]["dates"])
    physical, physical_rows = physical_curves(pop, trade, stock, fractions)
    stages, v8_overlap_credit = calibration_stages(receipts)
    old, new = read_json("old"), read_json("new")
    forecasts = {"40ce5c029":old["forecasts"]["shared-prestate"],"1e202ef4a":new["same_version_forecast"]}
    opening = sum(r["opening_rows"] for r in pop)
    assert opening == new["workloads"]["opening_rows"]
    runtime, params, io = runtime_curves(physical, stock, forecasts, stages, opening, v8_overlap_credit)
    comparisons, predict = compare_history(pop,old["cases"]["shared-prestate"],
                                          new["cases"]["identity-prefix"],forecasts["40ce5c029"])
    work = trade+observed+physical_rows
    many = frequency(physical,stock,params["1e202ef4a"],receipts["publication_read"])
    write_table("workload-curve.csv",work)
    write_table("runtime-curve.csv",runtime)
    write_table("historical-comparison.csv",comparisons)
    write_table("output-frequency.csv",many)
    write_table("five-column-sensitivity.csv",five_column_cases(runtime,io,params["1e202ef4a"]))
    plots(work,runtime)
    sources = {k:dict(path=p.relative_to(NOV.parent.parent).as_posix(),
                      sha256=hashlib.sha256(p.read_bytes().replace(b"\r\n",b"\n")).hexdigest())
               for k,p in SOURCES.items()}
    (OUT/"calculation.json").write_text(json.dumps(dict(
        sources=sources, source_hash_line_endings="LF",
        calibration_stage_o5_hours=stages, timing_parameters=params,
        io_o5_parameters=io, prediction_parameters=predict, continuous_and_preopen_share=fractions,
        calibration_v8_o5_overlap_credit_hours=v8_overlap_credit,
    ),ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")


if __name__ == "__main__":
    main()
