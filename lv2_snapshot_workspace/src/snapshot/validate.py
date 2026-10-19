from __future__ import annotations

from collections import defaultdict
from math import isclose
from typing import Any

import pandas as pd

from .auction import indicative_auction
from .orderbook import BUY, SELL, OrderBook
from .sessions import phase_for_time
from .snapshot import TradeStats


def internal_checks(snapshots: pd.DataFrame) -> dict[str, int]:
    # 检查自己有没有明显错误
    issues = {
        "negative_sizes": 0, # 检查是否有负数数量
        "continuous_crossed_book": 0, # 检查连续竞价时，买一价有没有 >= 卖一价
    }
    size_columns = [c for c in snapshots.columns if c.endswith("_v")] + ["total_bid_sz", "total_ask_sz", "cum_vol", "n_trades"]
    for col in size_columns:
        if col in snapshots.columns:
            issues["negative_sizes"] += int((snapshots[col] < 0).sum())
    cont = snapshots[snapshots["phase"] == "cont"]
    if {"b1", "a1"}.issubset(cont.columns):
        crossed = (cont["b1"] > 0) & (cont["a1"] > 0) & (cont["b1"] >= cont["a1"])
        issues["continuous_crossed_book"] = int(crossed.sum())
    return issues


def compare_to_ref(
    snapshots: pd.DataFrame,
    ref: pd.DataFrame,
    *,
    top_n: int = 5,
    align_window_ms: int = 1600,
    ref_offset_ms: int = 0,
    turnover_tolerance: float = 1.0,
) -> pd.DataFrame:
    # 拿我们构建的快照和米筐逐字段对答案
    """Compare generated snapshots to Ricequant ticks with explicit columns.

    Returns one row per aligned reference point and compared field. Rows with
    ``matched == False`` are true diffs. The function prefixes both inputs
    internally and raises if the configured book fields are not actually being
    compared, preventing the old silent "no book comparison" failure mode.
    """
    if "dt" not in snapshots or "dt" not in ref:
        raise ValueError("both snapshots and ref must contain a dt column")

    field_specs = _comparison_specs(top_n, turnover_tolerance)
    _assert_book_fields_present(snapshots, ref, field_specs)

    ours = _prefix_frame(snapshots.sort_values("dt").copy(), "o")
    rice = _prefix_frame(ref.sort_values("dt").copy(), "r")
    ours_times = ours["dt"].to_numpy(dtype="datetime64[ns]")
    if ref_offset_ms:
        rice["dt"] = pd.to_datetime(rice["dt"]) + pd.Timedelta(milliseconds=ref_offset_ms)

    rows: list[dict[str, object]] = []
    for _, ref_row in rice.iterrows():
        phase = _safe_phase(ref_row["dt"])
        if phase is None:
            continue
        ours_row = _align_snapshot_row(ref_row, ours, ours_times=ours_times, phase=phase, top_n=top_n, align_window_ms=align_window_ms)
        if ours_row is None:
            rows.append(
                {
                    "ref_dt": ref_row["dt"],
                    "ours_dt": pd.NaT,
                    "phase": phase,
                    "field": "__alignment__",
                    "kind": "alignment",
                    "ref": "",
                    "ours": "",
                    "matched": False,
                    "reason": "no snapshot in alignment window",
                }
            )
            continue

        for spec in field_specs:
            if phase in {"open_call", "close_call"} and spec["kind"] == "stat" and spec["field"] not in {"last_px", "cum_vol", "n_trades"}:
                continue
            ref_value = ref_row[spec["ref_col"]]
            ours_value = ours_row[spec["ours_col"]]
            matched = _values_match(ref_value, ours_value, tolerance=float(spec.get("tolerance", 0.0)))
            rows.append(
                {
                    "ref_dt": ref_row["dt"],
                    "ours_dt": ours_row["dt"],
                    "lag_ms": round((pd.Timestamp(ours_row["dt"]) - pd.Timestamp(ref_row["dt"])).total_seconds() * 1000, 3),
                    "phase": phase,
                    "field": spec["field"],
                    "kind": spec["kind"],
                    "ref": _clean_scalar(ref_value),
                    "ours": _clean_scalar(ours_value),
                    "matched": bool(matched),
                    "reason": "" if matched else "value mismatch",
                }
            )

    result = pd.DataFrame(rows)
    if result.empty:
        result = pd.DataFrame(columns=["ref_dt", "ours_dt", "lag_ms", "phase", "field", "kind", "ref", "ours", "matched", "reason"])
    matched_count = int(result["matched"].sum()) if "matched" in result else 0
    result.attrs["summary"] = {
        "aligned_points": int(result["ref_dt"].nunique()) if "ref_dt" in result else 0,
        "comparison_rows": int(len(result)),
        "diff_rows": int((~result["matched"]).sum()) if "matched" in result else 0,
        "match_rate": matched_count / len(result) if len(result) else 0.0,
    }
    result.attrs["field_diff_counts"] = result.loc[~result["matched"], "field"].value_counts().to_dict() if len(result) else {}
    result.attrs["compared_book_fields"] = [spec["field"] for spec in field_specs if spec["kind"] == "book"]
    return result


def compare_three_way(
    fine: pd.DataFrame,
    coarse: pd.DataFrame,
    ref: pd.DataFrame,
    *,
    top_n: int = 5,
    align_window_ms: int = 1600,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    # 我们构建的100ms/3s快照与米筐3s对比
    """Compare 100ms snapshots, 3s snapshots, and Ricequant 3s ticks.

    C1 is an exact invariant: the coarse grid must equal the fine grid on the
    shared timestamps for every comparable reconstruction field. C2 delegates
    wall-clock Ricequant comparison to ``compare_to_ref`` and reports its
    residuals without applying any extra tolerance.
    """
    if "dt" not in fine or "dt" not in coarse or "dt" not in ref:
        raise ValueError("fine, coarse, and ref must all contain a dt column")

    fine = fine.copy()
    coarse = coarse.copy()
    ref = ref.copy()
    fine["dt"] = pd.to_datetime(fine["dt"])
    coarse["dt"] = pd.to_datetime(coarse["dt"])
    ref["dt"] = pd.to_datetime(ref["dt"])

    c1_fields = _c1_comparison_fields(fine, coarse, top_n=top_n)
    _assert_c1_book_fields(c1_fields, top_n=top_n)
    c1_joined = fine[["dt", *c1_fields]].merge(coarse[["dt", *c1_fields]], on="dt", how="inner", suffixes=("_fine", "_coarse"))
    c1_rows: list[dict[str, object]] = []
    c1_equal_by_dt: dict[pd.Timestamp, bool] = {}
    c1_field_diff_counts: dict[str, int] = {}

    for _, row in c1_joined.iterrows():
        row_equal = True
        dt = pd.Timestamp(row["dt"])
        for field in c1_fields:
            fine_value = row[f"{field}_fine"]
            coarse_value = row[f"{field}_coarse"]
            matched = _exact_match(fine_value, coarse_value)
            if not matched:
                row_equal = False
                c1_field_diff_counts[field] = c1_field_diff_counts.get(field, 0) + 1
                c1_rows.append(
                    {
                        "dt": dt,
                        "field": field,
                        "fine": _clean_scalar_or_sequence(fine_value),
                        "coarse": _clean_scalar_or_sequence(coarse_value),
                    }
                )
        c1_equal_by_dt[dt] = row_equal

    c2 = compare_to_ref(coarse, ref, top_n=top_n, align_window_ms=align_window_ms, ref_offset_ms=0)
    if len(c2):
        c2_match_by_dt = c2.groupby("ref_dt")["matched"].all().to_dict()
    else:
        c2_match_by_dt = {}

    side = _build_three_way_sidebyside(
        fine,
        coarse,
        ref,
        c1_equal_by_dt=c1_equal_by_dt,
        c2_match_by_dt=c2_match_by_dt,
        top_n=top_n,
    )
    c1_compared_points = int(len(c1_joined))
    c1_mismatch_count = int(len(c1_rows))
    c1_exact_points = int(sum(c1_equal_by_dt.values()))
    summary: dict[str, Any] = {
        "fine_rows": int(len(fine)),
        "coarse_rows": int(len(coarse)),
        "ref_rows": int(len(ref)),
        "c1_compared_points": c1_compared_points,
        "c1_exact_points": c1_exact_points,
        "c1_exact_rate": c1_exact_points / c1_compared_points if c1_compared_points else 0.0,
        "c1_mismatch_count": c1_mismatch_count,
        "c1_field_diff_counts": c1_field_diff_counts,
        "c2_aligned_points": c2.attrs.get("summary", {}).get("aligned_points", 0),
        "c2_comparison_rows": c2.attrs.get("summary", {}).get("comparison_rows", 0),
        "c2_diff_rows": c2.attrs.get("summary", {}).get("diff_rows", 0),
        "c2_wallclock_match_rate": c2.attrs.get("summary", {}).get("match_rate", 0.0),
        "c2_field_diff_counts": c2.attrs.get("field_diff_counts", {}),
        "sidebyside_rows": int(len(side)),
    }
    side.attrs["c1_mismatches"] = pd.DataFrame(c1_rows)
    side.attrs["c2_comparison"] = c2
    return side, summary


def validate_against_ref_eventwise(
    events: pd.DataFrame,
    ref: pd.DataFrame,
    *,
    top_n: int = 5,
    window_ms: int = 300,
    lookback_ms: int = 0,
    prev_close_i: int = 0,
    price_scale: int = 10000,
    strict: bool = True,
    cont_no_window: bool = False,
    replay_version: str = 'native-corrected-v1',
) -> tuple[pd.DataFrame, dict[str, Any]]:
    # 按事件回放证明（连续竞价时，它主要按“累计成交量”找对应位置）
    """Replay events once and prove Ricequant snapshots exist at event cuts.

    When ``cont_no_window`` is enabled, continuous-session rows are matched by
    cumulative volume and top-5 book signature only. That keeps the SSE proof
    independent of Ricequant wall-clock label lag.
    """
    events = events.sort_values(["channel_no", "seq"], kind="mergesort").reset_index(drop=True)
    ref_rows = _prepare_ref_rows(ref)
    if not len(ref_rows):
        detail = pd.DataFrame(columns=["ref_dt", "phase", "ref_volume", "matched", "match_ts", "lag_ms", "reason"])
        return detail, _eventwise_summary(detail)

    from .snapshot import _native_snapshot_book, _validate_snapshot_input, apply_native_snapshot_event
    if replay_version == 'native-corrected-v1':
        day = pd.Timestamp(events.ts.iloc[0]).date().isoformat() if len(events) else pd.Timestamp(ref_rows.dt.iloc[0]).date().isoformat()
        code = str(events.code.iloc[0]) if len(events) else ''
        _validate_snapshot_input(events, code=code, date=day, price_scale=price_scale, strict=strict)
        book, native = _native_snapshot_book(events, date=day)
        native_rows = list(native.itertuples(index=False)) if native is not None else None
    elif replay_version == 'original':
        book, native_rows = OrderBook(strict=strict), None
    else:
        raise ValueError('unknown reference replay contract')
    stats = TradeStats(prev_close_i=prev_close_i, last_px=prev_close_i, price_scale=price_scale)
    cont_ref_vols = {int(v) for v in ref_rows.loc[ref_rows["phase"] == "cont", "volume"].fillna(0)}
    cont_captures: dict[int, list[dict[str, Any]]] = defaultdict(list)
    call_captures: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for index, (_, event) in enumerate(events.iterrows()):
        evtype = event["evtype"]
        if native_rows is not None:
            apply_native_snapshot_event(book, native_rows[index])
        elif evtype == "order":
            book.apply_order(event["order_id"], event["side"], event["price_i"], event["qty"], event["ord_type"])
        elif evtype == "trade":
            book.apply_trade(event["bid_id"], event["ask_id"], event["qty"])
        elif evtype == "cancel":
            book.apply_cancel(event["order_id"], event["qty"])
        else:
            raise ValueError(f"unknown evtype={evtype!r}")
        if evtype == 'trade':
            stats.apply_trade(event['price_i'], event['qty'])

        ts = pd.Timestamp(event["ts"])
        phase = _safe_phase(ts)
        if phase in {'cont', 'break', 'closed'} and stats.cum_vol in cont_ref_vols:
            cont_captures[stats.cum_vol].append({"ts": ts, "sig": _book_signature(book, top_n=top_n)})
        elif phase in {"open_call", "close_call"}:
            market = 'XSHG' if str(event['code']).startswith('6') else 'XSHE'
            call_captures[phase].append({"ts": ts, "sig": _call_signature(book, stats=stats, top_n=top_n, market=market)})

    detail_rows: list[dict[str, object]] = []
    for _, ref_row in ref_rows.iterrows():
        phase = ref_row["phase"]
        ref_dt = pd.Timestamp(ref_row["dt"])
        ref_sig = _ref_book_signature(ref_row, top_n=top_n)
        if phase == "cont":
            captures = cont_captures.get(int(ref_row.get("volume", 0) or 0), [])
            if cont_no_window:
                match = _find_signature_match(captures, ref_sig)
                reason = "no event cut with matching top-5 signature at same cumulative volume"
            else:
                match = _find_eventwise_match(captures, ref_dt=ref_dt, ref_sig=ref_sig, window_ms=window_ms, lookback_ms=lookback_ms)
                reason = "no event cut with matching top-5 signature in window"
        else:
            captures = call_captures.get(phase, [])
            match = _find_eventwise_match(captures, ref_dt=ref_dt, ref_sig=ref_sig, window_ms=window_ms, lookback_ms=lookback_ms)
            reason = "no event cut with matching top-5 signature in window"
        detail_rows.append(
            {
                "ref_dt": ref_dt,
                "phase": phase,
                "ref_volume": int(ref_row.get("volume", 0) or 0),
                "matched": match is not None,
                "match_ts": match["ts"] if match else pd.NaT,
                "lag_ms": round((match["ts"] - ref_dt).total_seconds() * 1000, 3) if match else None,
                "reason": "" if match else reason,
            }
        )
    detail = pd.DataFrame(detail_rows)
    summary = _eventwise_summary(detail)
    summary.update(replay_contract=replay_version, proof_kind='reference-event-cut-compatibility')
    return detail, summary


def _comparison_specs(top_n: int, turnover_tolerance: float) -> list[dict[str, object]]:
    specs: list[dict[str, object]] = []
    for side in ("a", "b"):
        for i in range(1, top_n + 1):
            specs.append({"field": f"{side}{i}", "kind": "book", "ref_col": f"r_{side}{i}_i", "ours_col": f"o_{side}{i}"})
            specs.append({"field": f"{side}{i}_v", "kind": "book", "ref_col": f"r_{side}{i}_v", "ours_col": f"o_{side}{i}_v"})
    specs.extend(
        [
            {"field": "last_px", "kind": "stat", "ref_col": "r_last_i", "ours_col": "o_last_px"},
            {"field": "open_px", "kind": "stat", "ref_col": "r_open_i", "ours_col": "o_open_px"},
            {"field": "high_px", "kind": "stat", "ref_col": "r_high_i", "ours_col": "o_high_px"},
            {"field": "low_px", "kind": "stat", "ref_col": "r_low_i", "ours_col": "o_low_px"},
            {"field": "cum_vol", "kind": "stat", "ref_col": "r_volume", "ours_col": "o_cum_vol"},
            {"field": "n_trades", "kind": "stat", "ref_col": "r_num_trades", "ours_col": "o_n_trades"},
            {"field": "cum_amt", "kind": "stat", "ref_col": "r_total_turnover", "ours_col": "o_cum_amt", "tolerance": turnover_tolerance},
        ]
    )
    return specs


def _c1_comparison_fields(fine: pd.DataFrame, coarse: pd.DataFrame, *, top_n: int) -> list[str]:
    preferred = [
        "code",
        "phase",
        "bid_px",
        "bid_sz",
        "ask_px",
        "ask_sz",
        "total_bid_sz",
        "total_ask_sz",
        "indic_px",
        "indic_matched_vol",
        "indic_imbalance",
        "last_px",
        "open_px",
        "high_px",
        "low_px",
        "cum_vol",
        "cum_amt",
        "n_trades",
    ]
    for i in range(1, top_n + 1):
        preferred.extend([f"b{i}", f"b{i}_v", f"a{i}", f"a{i}_v"])
    return [field for field in preferred if field in fine.columns and field in coarse.columns]


def _assert_c1_book_fields(fields: list[str], *, top_n: int) -> None:
    book_fields = {field for field in fields if any(field == f"{side}{i}{suffix}" for side in ("a", "b") for i in range(1, top_n + 1) for suffix in ("", "_v"))}
    if len(book_fields) < 10:
        raise ValueError("C1 self-check failed: fewer than 10 book fields configured")


def _build_three_way_sidebyside(
    fine: pd.DataFrame,
    coarse: pd.DataFrame,
    ref: pd.DataFrame,
    *,
    c1_equal_by_dt: dict[pd.Timestamp, bool],
    c2_match_by_dt: dict[pd.Timestamp, bool],
    top_n: int,
) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    fine_by_dt = fine.drop_duplicates("dt").set_index("dt")
    coarse_by_dt = coarse.drop_duplicates("dt").set_index("dt")
    ref_rows = _prepare_ref_rows(ref).sort_values("dt").reset_index(drop=True)

    for _, ref_row in ref_rows.iterrows():
        dt = pd.Timestamp(ref_row["dt"])
        fine_row = fine_by_dt.loc[dt] if dt in fine_by_dt.index else None
        coarse_row = coarse_by_dt.loc[dt] if dt in coarse_by_dt.index else None
        row: dict[str, object] = {
            "dt": dt,
            "phase": _safe_phase(dt),
            "c1_equal": bool(c1_equal_by_dt.get(dt, False)),
            "c2_match": bool(c2_match_by_dt.get(dt, False)),
        }
        _append_snapshot_view(row, "fine", fine_row, top_n=top_n)
        _append_snapshot_view(row, "coarse", coarse_row, top_n=top_n)
        _append_ref_view(row, ref_row, top_n=top_n)
        rows.append(row)
    return pd.DataFrame(rows)


def _append_snapshot_view(out: dict[str, object], prefix: str, row: pd.Series | None, *, top_n: int) -> None:
    fields: list[str] = []
    for side in ("a", "b"):
        for i in range(1, top_n + 1):
            fields.extend([f"{side}{i}", f"{side}{i}_v"])
    fields.extend(["last_px", "cum_vol", "n_trades", "indic_px", "indic_matched_vol", "indic_imbalance"])
    for field in fields:
        out[f"{prefix}_{field}"] = "" if row is None else _clean_scalar_or_sequence(row.get(field, ""))


def _append_ref_view(out: dict[str, object], row: pd.Series, *, top_n: int) -> None:
    for side in ("a", "b"):
        for i in range(1, top_n + 1):
            out[f"rice_{side}{i}"] = _clean_scalar_or_sequence(row.get(f"{side}{i}_i", ""))
            out[f"rice_{side}{i}_v"] = _clean_scalar_or_sequence(row.get(f"{side}{i}_v", ""))
    out["rice_last_px"] = _clean_scalar_or_sequence(row.get("last_i", ""))
    out["rice_cum_vol"] = _clean_scalar_or_sequence(row.get("volume", ""))
    out["rice_n_trades"] = _clean_scalar_or_sequence(row.get("num_trades", ""))


def _exact_match(left: Any, right: Any) -> bool:
    if isinstance(left, (list, tuple)) or isinstance(right, (list, tuple)):
        return list(left or []) == list(right or [])
    if hasattr(left, "tolist") or hasattr(right, "tolist"):
        left_value = left.tolist() if hasattr(left, "tolist") else left
        right_value = right.tolist() if hasattr(right, "tolist") else right
        if isinstance(left_value, list) or isinstance(right_value, list):
            return list(left_value or []) == list(right_value or [])
        left = left_value
        right = right_value
    if pd.isna(left) and pd.isna(right):
        return True
    return left == right


def _clean_scalar_or_sequence(value: Any) -> int | float | str:
    if isinstance(value, (list, tuple)):
        return "|".join(str(_clean_scalar(v)) for v in value)
    if hasattr(value, "tolist"):
        listed = value.tolist()
        if isinstance(listed, list):
            return "|".join(str(_clean_scalar(v)) for v in listed)
        value = listed
    return _clean_scalar(value)


def _assert_book_fields_present(snapshots: pd.DataFrame, ref: pd.DataFrame, specs: list[dict[str, object]]) -> None:
    compared_book_fields = []
    for spec in specs:
        if spec["kind"] != "book":
            continue
        ref_col = str(spec["ref_col"])[2:]
        ours_col = str(spec["ours_col"])[2:]
        if ref_col not in ref.columns:
            raise ValueError(f"ref is missing required book comparison column {ref_col}")
        if ours_col not in snapshots.columns:
            raise ValueError(f"snapshots is missing required book comparison column {ours_col}")
        compared_book_fields.append(str(spec["field"]))
    if len(set(compared_book_fields)) < 10:
        raise ValueError("book comparison self-check failed: fewer than 10 book fields configured")


def _prefix_frame(df: pd.DataFrame, prefix: str) -> pd.DataFrame:
    rename = {col: f"{prefix}_{col}" for col in df.columns if col != "dt"}
    out = df.rename(columns=rename)
    out["dt"] = pd.to_datetime(out["dt"])
    return out


def _align_snapshot_row(ref_row: pd.Series, ours: pd.DataFrame, *, ours_times, phase: str, top_n: int, align_window_ms: int) -> pd.Series | None:
    # Ricequant SSE ticks can carry sub-second labels while our 3s grid is on
    # whole seconds, so align to the nearest grid row inside a symmetric window.
    ref_dt = pd.Timestamp(ref_row["dt"])
    tolerance = pd.Timedelta(int(align_window_ms), unit="ms")
    start = ref_dt - tolerance
    end = ref_dt + tolerance
    left = ours_times.searchsorted(start.to_datetime64(), side="left")
    right = ours_times.searchsorted(end.to_datetime64(), side="right")
    candidates = ours.iloc[left:right].copy()
    if "o_phase" in candidates.columns:
        candidates = candidates[candidates["o_phase"] == phase]
    if candidates.empty:
        return None
    candidates["_abs_lag_ms"] = (pd.to_datetime(candidates["dt"]) - ref_dt).abs().dt.total_seconds() * 1000

    if phase == "cont" and "r_volume" in ref_row.index and "o_cum_vol" in candidates.columns:
        volume_matches = candidates[candidates["o_cum_vol"].astype("int64") == int(ref_row["r_volume"])]
        sig = _ref_book_signature(_unprefix_ref_row(ref_row), top_n=top_n)
        exact = _nearest_matching_snapshot(volume_matches, sig, top_n=top_n)
        if exact is not None:
            return exact.drop(labels=["_abs_lag_ms"], errors="ignore")
        if not volume_matches.empty:
            return _nearest_snapshot_row(volume_matches).drop(labels=["_abs_lag_ms"], errors="ignore")
    elif phase in {"open_call", "close_call"}:
        sig = _ref_book_signature(_unprefix_ref_row(ref_row), top_n=top_n)
        exact = _nearest_matching_snapshot(candidates, sig, top_n=top_n)
        if exact is not None:
            return exact.drop(labels=["_abs_lag_ms"], errors="ignore")
    return _nearest_snapshot_row(candidates).drop(labels=["_abs_lag_ms"], errors="ignore")


def _first_matching_snapshot(candidates: pd.DataFrame, expected: tuple[int, ...], *, top_n: int) -> pd.Series | None:
    if candidates.empty:
        return None
    for _, row in candidates.iterrows():
        sig = []
        for side in ("a", "b"):
            for i in range(1, top_n + 1):
                sig.append(_to_int(row.get(f"o_{side}{i}", 0)))
                sig.append(_to_int(row.get(f"o_{side}{i}_v", 0)))
        if tuple(sig) == expected:
            return row
    return None


def _nearest_matching_snapshot(candidates: pd.DataFrame, expected: tuple[int, ...], *, top_n: int) -> pd.Series | None:
    matches = []
    for _, row in candidates.iterrows():
        sig = []
        for side in ("a", "b"):
            for i in range(1, top_n + 1):
                sig.append(_to_int(row.get(f"o_{side}{i}", 0)))
                sig.append(_to_int(row.get(f"o_{side}{i}_v", 0)))
        if tuple(sig) == expected:
            matches.append(row)
    if not matches:
        return None
    return _nearest_snapshot_row(pd.DataFrame(matches))


def _nearest_snapshot_row(candidates: pd.DataFrame) -> pd.Series:
    return candidates.sort_values(["_abs_lag_ms", "dt"], kind="mergesort").iloc[0]


def _prepare_ref_rows(ref: pd.DataFrame) -> pd.DataFrame:
    rows = ref.copy()
    rows["dt"] = pd.to_datetime(rows["dt"])
    rows["phase"] = rows["dt"].map(_safe_phase)
    return rows[rows["phase"].isin(["open_call", "cont", "close_call"])].reset_index(drop=True)


def _find_eventwise_match(
    captures: list[dict[str, Any]],
    *,
    ref_dt: pd.Timestamp,
    ref_sig: tuple[int, ...],
    window_ms: int,
    lookback_ms: int,
) -> dict[str, Any] | None:
    start = ref_dt - pd.Timedelta(int(lookback_ms), unit="ms")
    end = ref_dt + pd.Timedelta(int(window_ms), unit="ms")
    for capture in captures:
        if start <= capture["ts"] <= end and capture["sig"] == ref_sig:
            return capture
    return None


def _find_signature_match(captures: list[dict[str, Any]], ref_sig: tuple[int, ...]) -> dict[str, Any] | None:
    for capture in captures:
        if capture["sig"] == ref_sig:
            return capture
    return None


def _eventwise_summary(detail: pd.DataFrame) -> dict[str, Any]:
    summary: dict[str, Any] = {"total": int(len(detail)), "matched": int(detail["matched"].sum()) if len(detail) else 0}
    summary["hit_rate"] = summary["matched"] / summary["total"] if summary["total"] else 0.0
    for phase in ("open_call", "cont", "close_call"):
        part = detail[detail["phase"] == phase] if len(detail) else detail
        total = int(len(part))
        matched = int(part["matched"].sum()) if total else 0
        summary[f"{phase}_total"] = total
        summary[f"{phase}_matched"] = matched
        summary[f"{phase}_hit_rate"] = matched / total if total else 0.0
    return summary


def _book_signature(book: OrderBook, *, top_n: int) -> tuple[int, ...]:
    bid_px, bid_sz = book.depth(BUY, top_n=top_n)
    ask_px, ask_sz = book.depth(SELL, top_n=top_n)
    return _wide_signature(ask_px, ask_sz, bid_px, bid_sz, top_n=top_n)


def _call_signature(book: OrderBook, *, stats: TradeStats, top_n: int, market='XSHE') -> tuple[int, ...]:
    reference = stats.last_px or stats.prev_close_i
    indic = indicative_auction(book, reference_price_i=reference, market=market)
    values: dict[str, int] = {}
    for i in range(1, top_n + 1):
        values[f"a{i}"] = 0
        values[f"a{i}_v"] = 0
        values[f"b{i}"] = 0
        values[f"b{i}_v"] = 0
    if top_n >= 1:
        values["a1"] = indic.price_i
        values["b1"] = indic.price_i
        values["a1_v"] = indic.matched_vol
        values["b1_v"] = indic.matched_vol
    if top_n >= 2 and indic.imbalance > 0:
        values["b2_v"] = indic.imbalance
    elif top_n >= 2 and indic.imbalance < 0:
        values["a2_v"] = -indic.imbalance
    return tuple(values[f"{side}{i}{suffix}"] for side in ("a", "b") for i in range(1, top_n + 1) for suffix in ("", "_v"))


def _wide_signature(ask_px: list[int], ask_sz: list[int], bid_px: list[int], bid_sz: list[int], *, top_n: int) -> tuple[int, ...]:
    values: list[int] = []
    for px, sz in ((ask_px, ask_sz), (bid_px, bid_sz)):
        for i in range(top_n):
            values.append(int(px[i]) if i < len(px) else 0)
            values.append(int(sz[i]) if i < len(sz) else 0)
    return tuple(values)


def _ref_book_signature(ref_row: pd.Series, *, top_n: int) -> tuple[int, ...]:
    values: list[int] = []
    for side in ("a", "b"):
        for i in range(1, top_n + 1):
            values.append(_to_int(ref_row.get(f"{side}{i}_i", 0)))
            values.append(_to_int(ref_row.get(f"{side}{i}_v", 0)))
    return tuple(values)


def _unprefix_ref_row(row: pd.Series) -> pd.Series:
    return pd.Series({key[2:]: value for key, value in row.items() if isinstance(key, str) and key.startswith("r_")})


def _safe_phase(ts: Any) -> str | None:
    try:
        return phase_for_time(pd.Timestamp(ts))
    except ValueError:
        return None


def _values_match(ref_value: Any, ours_value: Any, *, tolerance: float) -> bool:
    if pd.isna(ref_value) and pd.isna(ours_value):
        return True
    if tolerance:
        return isclose(float(ref_value), float(ours_value), abs_tol=tolerance)
    return _to_int(ref_value) == _to_int(ours_value)


def _to_int(value: Any) -> int:
    if pd.isna(value):
        return 0
    return int(round(float(value)))


def _clean_scalar(value: Any) -> int | float | str:
    if pd.isna(value):
        return ""
    if isinstance(value, (int, float)):
        rounded = round(float(value))
        return int(rounded) if isclose(float(value), rounded, abs_tol=1e-9) else float(value)
    return value
