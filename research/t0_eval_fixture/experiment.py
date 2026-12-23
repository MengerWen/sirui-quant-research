"""完整开发日历的因子和无幸存者筛选标签连接。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import numpy as np
import pandas as pd

from .execution import END, START, CLOSE_AM, CLOSE_PM, dev, arrival, f5
from .gates import Panel, run
from .inputs import calendar, check_dates, daily_bytes, parquet, read_bytes, verify
from .transform import Recipe

LABELS = ["date", "code", "eligible", "gross_buy_bp", "gross_sell_bp", "spread_buy_bp",
          "spread_sell_bp", "maturity", "lag_amount", "f5_buy", "f5_sell"]
WINDOW_ORDER = ("entry", "m10", "morning", "close")


def label_reference(quotes, day, t0, delay, exit_at, through, *, delisted=False):
    """单股参考。普通双边盘口取零点。锁死一侧用 F5，另一侧按真实对手价。"""
    quotes = tuple(quotes)
    first = arrival(quotes, day, t0, delay)
    if first is None or first.mid() is None or exit_at <= t0+delay:
        raise ValueError("未观察到合法入场零点或持有期错误")
    if dev(through) < day:
        raise ValueError("估值早于建仓")
    last = arrival(quotes, day, exit_at-int(exit_at in (CLOSE_AM, CLOSE_PM)), 0)
    entry = first.mid()
    result = {"entry_half_bp": 5e3*(first.ask-first.bid)/entry}
    for side, key in (("long", "buy"), ("short", "sell")):
        price = None if last is None else last.mid()
        if price is None and last is not None:
            price = last.touch(side == "short")[0]
        if price:
            gross = price/entry-1 if side == "long" else entry/price-1
            result[key] = dict(gross_bp=gross*1e4, delayed=False, position=None)
        else:
            pos = f5(quotes, side, entry, day, exit_at, through=through, delisted=delisted,
                     last_mark=last.last if last is not None else None)
            result[key] = dict(gross_bp=1e4*pos.planned_return(), delayed=True, position=pos)
    return result


def settle_quote_windows(days, codes, bid_px, ask_px, bid_ok, ask_ok, adj, econ_close, lag_amount,
                         *, horizon="morning"):
    """按日×股×四窗(entry,m10,morning,close)矩阵执行无幸存者筛选的到达中间价与 F5 顺延清算。"""
    if horizon not in ("m10", "morning", "close"):
        raise ValueError("不支持的出场窗口")
    days = tuple(dev(str(d)) for d in days)
    n_days, n_codes = len(days), len(codes)
    w_idx = WINDOW_ORDER.index(horizon)
    if any(a.shape != (n_days, n_codes, 4) for a in (bid_px, ask_px, bid_ok, ask_ok)):
        raise ValueError("四窗报价矩阵形状不一致")
    if any(a.shape != (n_days, n_codes) for a in (adj, econ_close, lag_amount)):
        raise ValueError("复权或流动性矩阵形状不一致")

    both_ok = bid_ok & ask_ok & (ask_px > bid_px)
    mid_raw = np.where(both_ok, 0.5*(bid_px + ask_px), np.nan)
    half_bp = np.where(both_ok, 5e3*(ask_px - bid_px)/mid_raw, 0.0)
    eligible = both_ok[:, :, 0] & np.isfinite(adj) & (adj > 0)

    # 构建从最终开发日逆序回推的最近可成交出口：(day_idx, price_adj, half_spread_bp)
    def backward_next(need_bid):
        side_ok = bid_ok if need_bid else ask_ok
        touch_px = bid_px if need_bid else ask_px
        # 在任意窗口，若双边皆可成交则取中间价+半价差，若仅需成交侧可成交则取真实对手价(半价差=0)
        win_px = np.where(both_ok, mid_raw, np.where(side_ok, touch_px, np.nan)) * adj[:, :, None]
        win_half = np.where(both_ok, half_bp, 0.0)
        next_day = np.full((n_days, n_codes), n_days, dtype=np.int32)
        next_px = np.full((n_days, n_codes), np.nan, dtype=np.float64)
        next_half = np.zeros((n_days, n_codes), dtype=np.float64)
        cur_day = np.full(n_codes, n_days, dtype=np.int32)
        cur_px = np.full(n_codes, np.nan, dtype=np.float64)
        cur_half = np.zeros(n_codes, dtype=np.float64)
        for t in range(n_days - 1, -1, -1):
            # 当日 horizon 之后的同日后续窗口（morning 可顺延至当日 close）
            day_d = cur_day.copy()
            day_p = cur_px.copy()
            day_h = cur_half.copy()
            for w in range(3, w_idx, -1):
                ok_w = side_ok[t, :, w] & np.isfinite(win_px[t, :, w]) & (win_px[t, :, w] > 0)
                day_d = np.where(ok_w, t, day_d)
                day_p = np.where(ok_w, win_px[t, :, w], day_p)
                day_h = np.where(ok_w, win_half[t, :, w], day_h)
            next_day[t] = day_d
            next_px[t] = day_p
            next_half[t] = day_h
            # 更新供更早交易日 (t-1) 使用的最早窗口 (entry -> m10 -> morning -> close)
            for w in range(3, -1, -1):
                ok_w = side_ok[t, :, w] & np.isfinite(win_px[t, :, w]) & (win_px[t, :, w] > 0)
                cur_day = np.where(ok_w, t, cur_day)
                cur_px = np.where(ok_w, win_px[t, :, w], cur_px)
                cur_half = np.where(ok_w, win_half[t, :, w], cur_half)
        return side_ok[:, :, w_idx], win_px[:, :, w_idx], win_half[:, :, w_idx], next_day, next_px, next_half

    entry_adj = mid_raw[:, :, 0] * adj
    entry_half = half_bp[:, :, 0]

    # 终端估值价格：截至开发期末最后一个正的复权收盘价（若全缺则回退建仓复权中间价）
    term_mark = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    running_mark = np.full(n_codes, np.nan, dtype=np.float64)
    for t in range(n_days - 1, -1, -1):
        ok_c = (~np.isfinite(running_mark)) & np.isfinite(econ_close[t]) & (econ_close[t] > 0)
        running_mark = np.where(ok_c, econ_close[t], running_mark)
        term_mark[t] = np.where(np.isfinite(running_mark), running_mark, entry_adj[t])

    results = {}
    for key, need_bid in (("buy", True), ("sell", False)):
        now_ok, now_px, now_half, nxt_d, nxt_p, nxt_h = backward_next(need_bid)
        immediate = eligible & now_ok & np.isfinite(now_px) & (now_px > 0)
        delayed = eligible & ~immediate
        has_later = nxt_d < n_days
        out_px = np.where(immediate, now_px, np.where(has_later, nxt_p, term_mark))
        out_half = np.where(immediate, now_half, np.where(has_later, nxt_h, 0.0))
        mat_idx = np.where(immediate, np.arange(n_days, dtype=np.int32)[:, None], nxt_d)
        if need_bid:
            gross = np.where(eligible, 1e4*(out_px/entry_adj - 1.0), 0.0)
        else:
            gross = np.where(eligible, 1e4*(entry_adj/out_px - 1.0), 0.0)
        spread = np.where(eligible, entry_half + out_half, 1.0)
        results[key] = (gross, spread, delayed, mat_idx)

    frames = {}
    code_arr = np.asarray(codes, dtype=object)
    clean_lag = np.where(np.isfinite(lag_amount) & (lag_amount >= 0), lag_amount, 0.0)
    for t, d in enumerate(days):
        el = eligible[t]
        gb, sb, fb, mb = (x[t] for x in results["buy"])
        gs, ss, fs, ms = (x[t] for x in results["sell"])
        m_max = np.maximum(mb, ms)
        mat = np.array([days[idx] if el[i] and idx < n_days else ("open" if el[i] else d)
                        for i, idx in enumerate(m_max)], dtype=object)
        frames[d] = pd.DataFrame({
            "date": d,
            "code": code_arr,
            "eligible": el,
            "gross_buy_bp": gb,
            "gross_sell_bp": gs,
            "spread_buy_bp": sb,
            "spread_sell_bp": ss,
            "maturity": mat,
            "lag_amount": clean_lag[t],
            "f5_buy": fb,
            "f5_sell": fs,
        })
    return frames


def _load_l1_reference(exchange, days, codes, quote_spec):
    n_days, n_codes = len(days), len(codes)
    day_to_i = {d: i for i, d in enumerate(days)}
    code_to_j = {c: j for j, c in enumerate(codes)}
    adj = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    econ_close = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    turnover_by_day = {}

    raw_close = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    raw_prev = np.full((n_days, n_codes), np.nan, dtype=np.float64)

    if exchange == "XSHE":
        from prepare_szse344_model_inputs import L1_MANIFEST_SHA, L1_ROOT
        l1 = json.loads(read_bytes(dict(path=str(L1_ROOT/"manifest.json"), sha256=L1_MANIFEST_SHA)))
        prior_day = l1["days"][l1["days"].index(START) - 1]
        wanted_months = {prior_day[:7], *(d[:7] for d in days)}
        for rec in l1["files"]:
            if rec["month"] not in wanted_months or rec["month"] > END[:7]:
                continue
            df = parquet(read_bytes(rec),
                         ["date", "code", "market", "prev_close", "close", "total_turnover"]).to_pandas()
            df = df.loc[df.market.eq("szse") & (df.date.astype(str) <= END)]
            for dt, grp in df.groupby(df.date.astype(str)):
                sub = grp.loc[grp.code.isin(code_to_j)]
                idx = [code_to_j[c] for c in sub.code]
                to_val = pd.to_numeric(sub.total_turnover, errors="coerce").to_numpy(float)
                arr_to = np.zeros(n_codes, dtype=np.float64)
                arr_to[idx] = np.where(np.isfinite(to_val) & (to_val >= 0), to_val, 0.0)
                turnover_by_day[dt] = arr_to
                if dt in day_to_i:
                    t = day_to_i[dt]
                    raw_close[t, idx] = pd.to_numeric(sub.close, errors="coerce").to_numpy(float)
                    raw_prev[t, idx] = pd.to_numeric(sub.prev_close, errors="coerce").to_numpy(float)
    else:
        from sse340_sources import BASE, BASE_SHA
        base = json.loads(read_bytes(dict(path=str(BASE/"manifest.json"), sha256=BASE_SHA)))
        prior_rec = quote_spec["prior_dec_stock"]
        prior_df = parquet(read_bytes(prior_rec), ["date", "code", "market", "total_turnover"]).to_pandas()
        prior_df["date_s"] = prior_df.date.astype(str).str[:10]
        prior_df = prior_df.loc[prior_df.market.eq("XSHG") & (prior_df.date_s < START)]
        prior_day = str(prior_df.date_s.max())
        sub0 = prior_df.loc[prior_df.date_s.eq(prior_day) & prior_df.code.astype(str).str.zfill(6).isin(code_to_j)]
        arr0 = np.zeros(n_codes, dtype=np.float64)
        for c, val in zip(sub0.code.astype(str).str.zfill(6), pd.to_numeric(sub0.total_turnover, errors="coerce")):
            arr0[code_to_j[c]] = float(val) if np.isfinite(val) and val >= 0 else 0.0
        turnover_by_day[prior_day] = arr0

        for month in sorted({d[:7] for d in days}):
            row, = [r for r in base["months"][month]["files"] if r["dataset"] == "universe"]
            rec = dict(row, path=str(BASE/row["path"]))
            df = parquet(read_bytes(rec), ["date", "code", "prev_close", "close", "total_turnover"]).to_pandas()
            df = df.loc[df.date.astype(str) <= END]
            for dt, grp in df.groupby(df.date.astype(str)):
                if dt not in day_to_i:
                    continue
                t = day_to_i[dt]
                sub = grp.loc[grp.code.isin(code_to_j)]
                idx = [code_to_j[c] for c in sub.code]
                c_val = pd.to_numeric(sub.close, errors="coerce").to_numpy(float)
                p_val = pd.to_numeric(sub.prev_close, errors="coerce").to_numpy(float)
                to_val = pd.to_numeric(sub.total_turnover, errors="coerce").to_numpy(float)
                raw_close[t, idx] = c_val
                raw_prev[t, idx] = p_val
                arr_to = np.zeros(n_codes, dtype=np.float64)
                arr_to[idx] = np.where(np.isfinite(to_val) & (to_val >= 0), to_val, 0.0)
                turnover_by_day[dt] = arr_to

    cur_adj = np.ones(n_codes, dtype=np.float64)
    last_close = np.full(n_codes, np.nan, dtype=np.float64)
    for t in range(n_days):
        obs = np.isfinite(raw_close[t]) & (raw_close[t] > 0)
        has_ratio = obs & np.isfinite(last_close) & (last_close > 0) & np.isfinite(raw_prev[t]) & (raw_prev[t] > 0)
        ratio = np.where(has_ratio, last_close / np.where(has_ratio, raw_prev[t], 1.0), 1.0)
        ratio = np.where(np.abs(ratio - 1.0) < 1e-6, 1.0, ratio)
        cur_adj = np.where(has_ratio, cur_adj * ratio, cur_adj)
        adj[t] = np.where(obs, cur_adj, np.nan)
        econ_close[t] = np.where(obs, raw_close[t] * cur_adj, np.nan)
        last_close = np.where(obs, raw_close[t], last_close)

    prev_days = [prior_day, *days[:-1]]
    lag_amount = np.vstack([turnover_by_day.get(p, np.zeros(n_codes, dtype=np.float64)) for p in prev_days])
    return adj, econ_close, lag_amount


def _build_signed_v3_labels(exchange, days, raw_by_day, quote_spec):
    horizon = quote_spec.get("horizon", "morning")
    q_doc = json.loads(read_bytes(dict(path=quote_spec["path"], sha256=quote_spec["sha256"])))
    if not q_doc.get("complete"):
        raise ValueError("报价标签集合未完整签收")
    day_records = {r["date"]: r for r in q_doc["days"] if START <= r["date"] <= END}
    if set(day_records) != set(days):
        raise ValueError("开发期报价标签日期覆盖不一致")

    all_codes = sorted({c for df in raw_by_day.values() for c in df.code.tolist()})
    n_days, n_codes = len(days), len(all_codes)
    code_to_j = {c: j for j, c in enumerate(all_codes)}
    bid_px = np.full((n_days, n_codes, 4), np.nan, dtype=np.float64)
    ask_px = np.full((n_days, n_codes, 4), np.nan, dtype=np.float64)
    bid_ok = np.zeros((n_days, n_codes, 4), dtype=bool)
    ask_ok = np.zeros((n_days, n_codes, 4), dtype=bool)

    w_cols = ["code", "window", "window_seconds", "uncovered_seconds", "both_missing_seconds",
              "crossed_count", "no_bid_seconds", "no_ask_seconds", "bid_qty_mean", "ask_qty_mean",
              "bid_mean", "ask_mean"]
    h_cols = ["code", "halted", "missing_reference"]

    def fetch_one(t_and_day):
        t, d = t_and_day
        dev(d)
        rec = day_records[d]
        h_df = parquet(read_bytes(rec["artifacts"][horizon]), h_cols).to_pandas()
        w_df = parquet(read_bytes(rec["artifacts"]["windows"]), w_cols).to_pandas()
        expected_codes = set(raw_by_day[d].code)
        if set(h_df.code) != expected_codes:
            raise ValueError(f"{d} 报价股票池与原始因子池不一致")
        active = ~(h_df.halted.fillna(True).to_numpy(bool) | h_df.missing_reference.fillna(True).to_numpy(bool))
        active_map = dict(zip(h_df.code, active))
        return t, w_df, active_map

    with ThreadPoolExecutor(max_workers=8) as pool:
        for t, w_df, active_map in pool.map(fetch_one, enumerate(days)):
            act = w_df.code.map(active_map).fillna(False).to_numpy(bool)
            idx = w_df.code.map(code_to_j).to_numpy(np.int32)
            win = w_df.window.map({w: k for k, w in enumerate(WINDOW_ORDER)}).to_numpy(np.int32)
            dur = w_df.window_seconds.to_numpy(float)
            base_ok = (act & (dur > 0) & (w_df.uncovered_seconds.to_numpy(float) == 0) &
                       (w_df.both_missing_seconds.to_numpy(float) == 0) &
                       (w_df.crossed_count.to_numpy(float) == 0))
            b_mean = w_df.bid_mean.to_numpy(float)
            a_mean = w_df.ask_mean.to_numpy(float)
            b_good = (base_ok & (w_df.no_bid_seconds.to_numpy(float) < dur) &
                      (w_df.bid_qty_mean.to_numpy(float) > 0) & np.isfinite(b_mean) & (b_mean > 0))
            a_good = (base_ok & (w_df.no_ask_seconds.to_numpy(float) < dur) &
                      (w_df.ask_qty_mean.to_numpy(float) > 0) & np.isfinite(a_mean) & (a_mean > 0))
            bid_px[t, idx, win] = b_mean
            ask_px[t, idx, win] = a_mean
            bid_ok[t, idx, win] = b_good
            ask_ok[t, idx, win] = a_good

    adj, econ_close, lag_amount = _load_l1_reference(exchange, days, all_codes, quote_spec)
    full_frames = settle_quote_windows(days, all_codes, bid_px, ask_px, bid_ok, ask_ok,
                                       adj, econ_close, lag_amount, horizon=horizon)
    return {d: full_frames[d].loc[full_frames[d].code.isin(set(raw_by_day[d].code))].reset_index(drop=True)
            for d in days}


def assemble(day, raw, labels, recipe):
    check_dates(raw, day)
    check_dates(labels, day)
    if (raw.code.duplicated().any() or labels.code.duplicated().any() or
            set(raw.code) != set(labels.code) or not labels.eligible.isin([True, False]).all()):
        raise ValueError("原始因子与全量标签未唯一对齐")
    ordered = labels.set_index("code").loc[raw.code]
    keep = ordered.eligible.to_numpy(bool)
    valid = ordered.loc[keep]
    if valid.empty or valid[LABELS[3:]].isna().any().any():
        raise ValueError("入选后不得删除未知或锁死收益")
    if len(raw) >= 100 and len(valid) < int(0.5 * len(raw)):
        raise ValueError(f"{day} 有效入选股票比例异常偏低: {len(valid)}/{len(raw)}")
    if not valid[["f5_buy", "f5_sell"]].isin([True, False]).all().all():
        raise ValueError("未知 F5 状态")
    if not valid.maturity.map(lambda m: m == "open" or day <= dev(m) <= END).all():
        raise ValueError("清算成熟日错误")
    return (raw.loc[keep, recipe.raw].to_numpy(float), valid.reset_index(drop=True),
            dict(rows=len(raw), eligible=len(valid), f5_buy=int(valid.f5_buy.sum()),
                 f5_sell=int(valid.f5_sell.sum())))


def _open_native_collection(exchange, hot_root):
    from algobench.artifact_io import ObjectPublication
    from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE, load_corrected344_manifest
    from algobench.formal_factor_collection import open_collection
    from algobench.formal_factor_run_schedule import ReceiptStore
    from algobench.formal_sse_production import production_manifest
    if exchange == "XSHE":
        from prepare_szse344_model_inputs import COLLECTION, COLLECTION_SHA
        manifest = load_corrected344_manifest(CURRENT_METHOD_SCOPE)
    else:
        from sse340_sources import COLLECTION, COLLECTION_SHA
        manifest = production_manifest()
    doc = json.loads(read_bytes(dict(path=str(COLLECTION), sha256=COLLECTION_SHA)))
    def loader(item):
        root = Path(item["root"])
        pub = (ObjectPublication(**item["object_publication"]) if item.get("object_publication")
               else ObjectPublication.for_path(root))
        if pub is None:
            raise ValueError("未登记的因子批次存储路径")
        identity = pub.read_json(root/"run_identity.json")
        return ReceiptStore(root, Path(hot_root)/item.get("identity_sha256", "new"),
                            identity, manifest, publisher=pub)
    return open_collection(doc, store_loader=loader)


def load_panel(recipe, request, scratch):
    # 只复用集合元数据与 read_day。严禁调用旧脚本的全期审计、补数或逐列缩放入口。
    factors = _open_native_collection(recipe.exchange, scratch/"raw")
    days = calendar(factors.dates)
    if factors.exchange != recipe.exchange or list(factors.columns) != recipe.raw:
        raise ValueError("因子清单与集合不一致")
    if request["label_contract"] != "arrival_mid_f5" or request["scope_sha256"] != recipe.scope:
        raise ValueError("缺少已签收的到达中间价及 F5 清算口径")
    for d in days:
        dev(d)
    with ThreadPoolExecutor(max_workers=8) as pool:
        raw_by_day = dict(zip(days, pool.map(factors.read_day, days)))
    if "quote_collection" in request:
        label_frames = _build_signed_v3_labels(recipe.exchange, days, raw_by_day, request["quote_collection"])
    else:
        if set(request["labels"]) != set(days):
            raise ValueError("必须具备完整开发期报价和 F5 回执")
        label_frames = {d: parquet(daily_bytes(d, request["labels"][d]), LABELS).to_pandas() for d in days}
    arrays, labels, audits = [], [], []
    for d in days:
        x, y, audit = assemble(d, raw_by_day[d], label_frames[d], recipe)
        arrays.append(x)
        labels.append(y)
        audits.append(audit)
    y = pd.concat(labels, ignore_index=True)
    return (Panel(y.date.to_numpy(str), y.maturity.to_numpy(str), np.vstack(arrays),
                  y[["gross_buy_bp", "gross_sell_bp"]].to_numpy(float),
                  y[["spread_buy_bp", "spread_sell_bp"]].to_numpy(float),
                  y.lag_amount.to_numpy(float)),
            {k:sum(a[k] for a in audits) for k in audits[0]})


def experiment(request, scratch):
    recipe = Recipe(request["exchange"])
    panel, diag = load_panel(recipe, request, scratch)
    result, mapping = run(panel, recipe, params=request["parameters"], rounds=request["rounds"])
    if result["days"] != 425 or result["oof_days"] != 308 or result["max_date"] != END:
        raise ValueError("实际训练日历不符")
    if not all(result["support"]):
        raise ValueError("有窗口状态在开发期完全不可辨识")
    return dict(**result, labels=diag), mapping
