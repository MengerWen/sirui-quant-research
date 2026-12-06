"""D5b summary of already independently verified daily attribution (stdlib)."""
import csv
import gzip
import json
import math
from pathlib import Path
import runpy
import statistics
import sys

hac = runpy.run_path(str(Path(__file__).with_name("verify.py")))["hac"]


PERIODS = {"dev_308": 0, "dev_ex20": 20}


def arm(model, stock, im, width, channel):
    suffix = "am" if channel == "morning" else "pm"
    if model == "joint_E0" and stock == 95 and im and width == 2:
        return f"joint_E0_{suffix}"
    return f"{model}_{stock}_{100-stock}_{'IM' if im else 'noIM'}_top{width}_{suffix}"


def series_stats(values):
    result = hac(values)
    sd = statistics.stdev(values)
    result["ir"] = statistics.fmean(values) / sd * math.sqrt(242) if sd else None
    return result


def paired(a, b):
    assert [x["date"] for x in a] == [x["date"] for x in b]
    def diff(field, scale=242):
        return scale * statistics.fmean(x[field] - y[field] for x, y in zip(a, b))
    return dict(net=series_stats([x["net"] - y["net"] for x, y in zip(a, b)]),
                ex_basis=diff("net") - diff("IM_basis"), CashDrag=diff("CashDrag"), D_buy=diff("D_buy"),
                IM_net=diff("IM_net"), bottom_alpha=diff("bottom_alpha"), buy_direct=diff("buy_direct"), U_buy=diff("U_buy", 1))


def attribution(path, only=None):
    daily = {}
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            key = (r.pop("arm"), int(r.pop("capital")))
            if only is not None and key not in only:
                continue
            assert "2024-07-01" <= r["date"] <= "2025-09-30"
            assert all(float(r[c]) == 0 for c in ("sell_direct", "D_sell", "U_sell", "reverse_released", "selected_bottom", "traded_bottom")), key
            daily.setdefault(key, []).append({c: v if c == "date" else float(v) if v else None for c, v in r.items()})
    return daily


def compare_models(candidate, baseline, dest):
    """Future approved D4b score substitution: same account IDs/dates and HAC."""
    a, b = attribution(candidate), attribution(baseline)
    assert a.keys() == b.keys() and len(a) == 96
    rows = []
    for key in a:
        days = [x["date"] for x in a[key]]
        assert days == sorted(set(days)) and len(days) == 308 and days[-1] == "2025-09-30"
        for period, offset in PERIODS.items():
            rows.append(dict(arm=key[0], capital=key[1], period=period, **paired(a[key][offset:], b[key][offset:])))
    with dest.open("x", encoding="utf-8") as f:
        json.dump(dict(max_trade_date="2025-09-30", accounts=96, rows=rows), f, indent=2, allow_nan=False)


def summarize(work, prior, out):
    design = json.loads((work / "d5b-design.json").read_bytes())
    calendar = (work / "calendar.txt").read_text().split()
    daily, profiles, audits, rows, ledger = {}, {}, {}, [], {}
    max_hac_readback = 0.0
    for group in ("A", "B"):
        root = work / group
        receipt = json.loads((root / "d5a-metrics.json").read_bytes())
        check = receipt["audit"]
        assert check["accounts"] == 96 and check["daily_rows"] == 96 * 308 and check["max_trade_date"] == calendar[-1]
        audits[group] = check
        profiles.update(receipt["profiles"])
        data = attribution(root / "daily-attribution.csv.gz")
        assert not daily.keys() & data.keys()
        daily.update(data)
        with (root / "daily.csv").open(encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                key = (r["arm"], int(float(r["capital"])))
                ledger.setdefault(key, []).append({c: r[c] if c == "date" else float(r[c]) for c in
                    ("date", "opening_cash", "nav", "margin", "future_contracts")})
    assert len(daily) == design["actual_accounts"] == 192
    assert all([x["date"] for x in d] == calendar for d in daily.values())
    # A's eight original controls must be identical to the accepted Dev-only
    # D5a receipt (whose W5 daily and sales parity was independently signed).
    old = json.loads((prior / "d5a-metrics.json").read_bytes())
    assert old["audit"]["W5_parity"]["all_exact"]
    baseline_keys = [k for k in profiles if k.startswith(("joint_E0_am_", "joint_E0_pm_"))]
    assert len(baseline_keys) == 8
    for k in baseline_keys:
        assert all(all(profiles[k][period][field] == value for field, value in profile.items())
                   for period, profile in old["profiles"][k].items()), (k, "D5a comparator profile differs")
    base = {k: v for k, v in daily.items() if k[0] in ("joint_E0_am", "joint_E0_pm")}
    old_daily = attribution(prior / "daily-attribution.csv.gz", only=base)
    assert base.keys() == old_daily.keys()
    assert all(len(base[k]) == len(old_daily[k]) and all(
        all(new[field] == value for field, value in old.items())
        for new, old in zip(base[k], old_daily[k])) for k in base), "D5a baseline daily attribution differs"
    for config in design["configs"]:
        model, stock, im, width = (config[k] for k in ("model", "stock", "im", "width"))
        for channel in ("morning", "close"):
            name = arm(model, stock, im, width, channel)
            for cap in (20_000_000, 30_000_000, 50_000_000, 100_000_000):
                d = daily[name, cap]
                account = ledger[name, cap]
                assert [x["date"] for x in account] == calendar
                daily_context = [dict(contracts=r["future_contracts"], opening_cash_ratio=r["opening_cash"] / prev,
                    margin_ratio=r["margin"] / r["nav"]) for r, prev in zip(account, [cap] + [x["nav"] for x in account[:-1]])]
                if not im:
                    assert all(x["IM_net"] == x["IM_basis"] == 0 for x in d)
                    assert all(x["contracts"] == 0 for x in daily_context)
                for period, offset in PERIODS.items():
                    part = d[offset:]
                    card = profiles[f"{name}_{cap//1_000_000}m"][period]
                    risk = series_stats([x["net"] for x in part])
                    error = max(abs(a-b) for a, b in zip([risk["annual"], *risk["hac95"]], [card["net"], *card["net_hac"]["hac95"]]))
                    max_hac_readback = max(max_hac_readback, error)
                    assert error < 1e-12, (name, cap, period, error)
                    row = dict(**config, arm=name, channel=channel, capital=cap, period=period, days=len(part),
                               **{k: card[k] for k in ("net", "bottom_alpha", "buy_direct", "sell_direct", "D_buy", "D_sell", "CashDrag", "IM_net", "IM_basis", "ex_basis", "U_buy", "M_buy", "fund_utilization", "old_cap_funding_limited", "mean_selected_top", "mean_traded_top")},
                               ir=risk["ir"], hac95_low=card["net_hac"]["hac95"][0], hac95_high=card["net_hac"]["hac95"][1],
                               im_active_day_fraction=statistics.fmean(x["contracts"] != 0 for x in daily_context[offset:]),
                               mean_im_contracts=statistics.fmean(x["contracts"] for x in daily_context[offset:]),
                               mean_opening_cash_fraction=statistics.fmean(x["opening_cash_ratio"] for x in daily_context[offset:]),
                               mean_im_margin_fraction=statistics.fmean(x["margin_ratio"] for x in daily_context[offset:]),
                               funding_limited_day_fraction=sum((x["old_cap_funding_limited"] or 0) > 1e-10 for x in part) / len(part))
                    for key, ref in (("vs_95IM_same_width", arm(model, 95, 1, width, channel)),
                                     ("vs_95IM_top2", arm(model, 95, 1, 2, channel)),
                                     ("vs_same_pad_IM", arm(model, stock, 1, width, channel)),
                                     ("vs_joint_E0_95IM_top2", arm("joint_E0", 95, 1, 2, channel))):
                        comp = paired(part, daily[ref, cap][offset:])
                        row[key] = comp
                    rows.append(row)
    assert len(rows) == 384
    scalar_rows = []
    for row in rows:
        flat = {k: v for k, v in row.items() if not isinstance(v, dict)}
        for k in ("vs_95IM_same_width", "vs_95IM_top2", "vs_same_pad_IM", "vs_joint_E0_95IM_top2"):
            pair = row[k]
            flat.update({f"{k}_{f}": v for f, v in pair.items() if f != "net"})
            flat.update({f"{k}_net": pair["net"]["annual"], f"{k}_hac95_low": pair["net"]["hac95"][0],
                         f"{k}_hac95_high": pair["net"]["hac95"][1], f"{k}_ir": pair["net"]["ir"]})
        scalar_rows.append(flat)
    with (out / "d5b-waterfall.csv").open("x", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(scalar_rows[0])); writer.writeheader(); writer.writerows(scalar_rows)
    (out / "d5b-metrics.json").write_text(json.dumps(dict(schema="sirui-d5b-v1", trial_count=24, actual_accounts=192,
        max_trade_date=calendar[-1], dev_only_verified=True, seen_stress_blind_touched=False, data_blind_months_opened=0,
        audits=audits, d5a_baseline_profile_parity=dict(accounts=8, daily_rows=8*308, all_exact=True),
        max_absolute_hac_readback_error=max_hac_readback, rows=rows), indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1] == "pair":
        compare_models(*map(Path, sys.argv[2:5]))
    else:
        summarize(*map(Path, sys.argv[1:4]))
