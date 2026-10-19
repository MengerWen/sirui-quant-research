from __future__ import annotations

import argparse
import os
import time
from datetime import timedelta
from pathlib import Path

import pandas as pd

from .rqref import load_ref
from .snapshot import build_day_snapshots, build_snapshots_from_tables, write_snapshots, read_snapshot_for_resume
from .validate import compare_three_way, compare_to_ref, internal_checks, validate_against_ref_eventwise
from .events import build_event_stream
from .io import validate_explicit_dates
from .snapshot import read_snapshot_source_tables as read_day_code
from .paths import DEFAULT_OUTPUT_ROOT


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build and validate 100ms LV2 snapshots.")
    parser.add_argument("--output-root", default=str(DEFAULT_OUTPUT_ROOT))
    sub = parser.add_subparsers(dest="command")

    build = sub.add_parser("build-day", help="Build one code/date snapshot parquet.")
    build.add_argument("--code", default="000001")
    build.add_argument("--date", default="2024-01-02")
    build.add_argument("--prev-close", type=float, default=None)
    build.add_argument("--price-scale", type=int, default=10000)
    build.add_argument("--grid-ms", type=int, default=100)
    build.add_argument("--top-n", type=int, default=5)
    build.add_argument("--non-strict", action="store_true")
    build.add_argument("--skip-existing", action="store_true")

    build_universe = sub.add_parser(
        "build-day-universe",
        help="Build an explicit universe, or the full market, with one query per LV2 table.",
    )
    build_universe.add_argument("--date", required=True)
    build_universe.add_argument(
        "--codes",
        default=None,
        help="Optional comma-separated codes. Omit for the full market.",
    )
    build_universe.add_argument("--price-scale", type=int, default=10000)
    build_universe.add_argument("--grid-ms", type=int, default=100)
    build_universe.add_argument("--top-n", type=int, default=5)
    build_universe.add_argument("--non-strict", action="store_true")
    build_universe.add_argument("--skip-existing", action="store_true")

    ref = sub.add_parser("cache-ref", help="Fetch and cache Ricequant tick ground truth.")
    ref.add_argument("--code", default="000001")
    ref.add_argument("--date", default="2024-01-02")
    ref.add_argument("--refresh", action="store_true")

    compare = sub.add_parser("compare-ref", help="Compare a generated sample parquet to cached/fetched Ricequant ticks.")
    compare.add_argument("--code", default="000001")
    compare.add_argument("--date", default="2024-01-02")
    compare.add_argument("--snapshot-path", default=None)
    compare.add_argument("--grid-ms", type=int, default=100)
    compare.add_argument("--ref-offset-ms", type=int, default=0)
    compare.add_argument("--align-window-ms", type=int, default=1600)
    compare.add_argument("--top-n", type=int, default=5)
    compare.add_argument("--refresh-ref", action="store_true")

    compare3 = sub.add_parser("compare3", help="Create 100ms vs 3s vs Ricequant three-way validation outputs.")
    compare3.add_argument("--code", default="000001")
    compare3.add_argument("--date", default="2024-01-02")
    compare3.add_argument("--grid-ms-fine", type=int, default=100)
    compare3.add_argument("--grid-ms-coarse", type=int, default=3000)
    compare3.add_argument("--align-window-ms", type=int, default=1600)
    compare3.add_argument("--top-n", type=int, default=5)
    compare3.add_argument("--fine-path", default=None)
    compare3.add_argument("--coarse-path", default=None)
    compare3.add_argument("--refresh-ref", action="store_true")

    eventwise = sub.add_parser("eventwise-ref", help="Replay raw events and validate Ricequant ticks at event-level cuts.")
    eventwise.add_argument("--code", default="000001")
    eventwise.add_argument("--date", default="2024-01-02")
    eventwise.add_argument("--window-ms", type=int, default=1000)
    eventwise.add_argument("--lookback-ms", type=int, default=7000)
    eventwise.add_argument("--price-scale", type=int, default=10000)
    eventwise.add_argument("--top-n", type=int, default=5)
    eventwise.add_argument("--refresh-ref", action="store_true")
    eventwise.add_argument("--non-strict", action="store_true")

    build_range = sub.add_parser("build-range", help="Build one code for an explicit comma-separated date list.")
    build_range.add_argument("--code", default="000001")
    build_range.add_argument("--dates", required=True, help="Comma-separated exact YYYY-MM-DD dates; each date is queried separately.")
    build_range.add_argument("--prev-close", type=float, default=0.0)
    build_range.add_argument("--price-scale", type=int, default=10000)
    build_range.add_argument("--grid-ms", type=int, default=100)
    build_range.add_argument("--top-n", type=int, default=5)
    build_range.add_argument("--max-days", type=int, default=None)
    build_range.add_argument("--skip-existing", action="store_true")
    build_range.add_argument("--compare-ref", action="store_true")
    build_range.add_argument("--ref-offset-ms", type=int, default=0)
    build_range.add_argument("--align-window-ms", type=int, default=1600)
    build_range.add_argument("--non-strict", action="store_true")
    build_range.add_argument("--fail-fast", action="store_true")
    build_range.add_argument("--replace-summary", action="store_true")

    report = sub.add_parser("report-range", help="Create a Markdown validation report from a build-range summary CSV.")
    report.add_argument("--code", default="000001")
    report.add_argument("--summary-path", default=None)
    report.add_argument("--output-path", default=None)
    report.add_argument("--dates", default=None, help="Optional comma-separated expected dates; defaults to dates already in the summary.")

    render = sub.add_parser("render-sz-sh", help="Create mentor-facing SZ/SSE summary tables and representative plots.")
    render.add_argument("--codes", nargs="+", default=["600000", "000001"])
    render.add_argument("--dates", required=True, help="Comma-separated exact YYYY-MM-DD dates.")
    render.add_argument("--representative-date", default="2024-01-02")
    render.add_argument("--max-days", type=int, default=7)
    render.add_argument("--price-scale", type=int, default=10000)
    render.add_argument("--output-summary", default=None)
    render.add_argument("--output-png", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    if args.command == "build-day":
        output_root = Path(args.output_root)
        out = _sample_path(output_root, args.code, args.date, args.grid_ms)
        if args.skip_existing and out.exists():
            df = read_snapshot_for_resume(out, code=args.code, date=args.date, grid_ms=args.grid_ms,
                top_n=args.top_n, price_scale=args.price_scale,
                prev_close_i=None if args.prev_close is None else round(args.prev_close*args.price_scale))
            print(f"skipped existing {len(df):,} rows at {out}")
        else:
            prev_close_i = _resolve_prev_close_i(args.code, args.date, args.prev_close, output_root=output_root, price_scale=args.price_scale)
            df = build_day_snapshots(
                args.code,
                args.date,
                prev_close_i=prev_close_i,
                price_scale=args.price_scale,
                grid_ms=args.grid_ms,
                top_n=args.top_n,
                strict=not args.non_strict,
            )
            write_snapshots(df, out)
            print(f"wrote {len(df):,} rows to {out}")
        print(internal_checks(df))
        return 0
    if args.command == "build-day-universe":
        from .query_plan import append_query_telemetry
        from .snapshot import read_snapshot_source_day

        output_root = Path(args.output_root)
        codes = tuple(x.strip() for x in args.codes.split(",") if x.strip()) if args.codes else None
        if not codes:
            raise ValueError('native universe snapshots require an explicit accepted code universe')
        raw = read_snapshot_source_day(
            args.date, codes,
            telemetry_sink=lambda row: append_query_telemetry(row, output_root=output_root),
        )
        built = 0
        skipped = 0
        for code in raw.codes:
            out = (
                output_root
                / "snapshots"
                / f"code={code}"
                / f"grid={_grid_label(args.grid_ms)}"
                / f"date={args.date}"
                / "snapshots.parquet"
            )
            if args.skip_existing and out.exists():
                read_snapshot_for_resume(out, code=code, date=args.date, grid_ms=args.grid_ms,
                    top_n=args.top_n, price_scale=args.price_scale)
                skipped += 1
                continue
            order, trade, cancel = raw.for_code(code)
            prev_close_i = _resolve_prev_close_i(code,args.date,None,output_root=output_root,price_scale=args.price_scale)
            frame = build_snapshots_from_tables(
                order,
                trade,
                cancel,
                code=code,
                date=args.date,
                prev_close_i=prev_close_i,
                price_scale=args.price_scale,
                grid_ms=args.grid_ms,
                top_n=args.top_n,
                strict=not args.non_strict,
            )
            write_snapshots(frame, out)
            built += 1
        print(
            f"date={args.date} observed_codes={len(raw.codes):,} "
            f"built={built:,} skipped_existing={skipped:,}"
        )
        return 0
    if args.command == "cache-ref":
        df = load_ref(args.code, args.date, cache_root=Path(args.output_root) / "ref", refresh=args.refresh)
        print(f"cached {len(df):,} ref rows")
        return 0
    if args.command == "compare-ref":
        snap_path = Path(args.snapshot_path) if args.snapshot_path else _existing_sample_path(Path(args.output_root), args.code, args.date, args.grid_ms)
        snapshots = pd.read_parquet(snap_path)
        ref = load_ref(args.code, args.date, cache_root=Path(args.output_root) / "ref", refresh=args.refresh_ref)
        compared = compare_to_ref(snapshots, ref, top_n=args.top_n, ref_offset_ms=args.ref_offset_ms, align_window_ms=args.align_window_ms)
        diffs = compared[~compared["matched"]].copy()
        checks = internal_checks(snapshots)
        print(f"internal_checks={checks}")
        print(f"comparison_summary={compared.attrs.get('summary', {})}")
        print(f"diff_rows={len(diffs):,} ref_offset_ms={args.ref_offset_ms} align_window_ms={args.align_window_ms}")
        if len(diffs):
            print(diffs["field"].value_counts().to_string())
            print(diffs.head(20).to_string(index=False))
        return 0
    if args.command == "compare3":
        output_root = Path(args.output_root)
        fine_path = Path(args.fine_path) if args.fine_path else _existing_sample_path(output_root, args.code, args.date, args.grid_ms_fine)
        coarse_path = Path(args.coarse_path) if args.coarse_path else _sample_path(output_root, args.code, args.date, args.grid_ms_coarse)
        fine = pd.read_parquet(fine_path)
        coarse = pd.read_parquet(coarse_path)
        ref = load_ref(args.code, args.date, cache_root=output_root / "ref", refresh=args.refresh_ref)
        sidebyside, summary = compare_three_way(
            fine,
            coarse,
            ref,
            top_n=args.top_n,
            align_window_ms=args.align_window_ms,
        )
        eventwise = _load_eventwise_summary(output_root, args.code, args.date)
        flat_summary = {
            "code": args.code,
            "date": args.date,
            "fine_path": str(fine_path),
            "coarse_path": str(coarse_path),
            "ref_path": str(output_root / "ref" / f"{args.code}_{args.date}.parquet"),
            **_flatten_summary(summary),
            **{f"eventwise_{key}": value for key, value in eventwise.items()},
        }
        out_dir = output_root / "reports" / "threeway" / f"code={args.code}" / f"date={args.date}"
        out_dir.mkdir(parents=True, exist_ok=True)
        side_path = out_dir / "sidebyside.csv"
        summary_path = out_dir / "summary.csv"
        sidebyside.to_csv(side_path, index=False, encoding="utf-8")
        pd.DataFrame([flat_summary]).to_csv(summary_path, index=False, encoding="utf-8")
        print(f"threeway_summary={flat_summary}")
        print(f"wrote sidebyside to {side_path}")
        print(f"wrote summary to {summary_path}")
        return 0
    if args.command == "eventwise-ref":
        order, trade, cancel = read_day_code(args.date, args.code)
        events = build_event_stream(order, trade, cancel, price_scale=args.price_scale)
        ref = load_ref(args.code, args.date, cache_root=Path(args.output_root) / "ref", refresh=args.refresh_ref)
        prev_close_i = int(ref["prev_close_i"].iloc[0]) if "prev_close_i" in ref.columns and len(ref) else 0
        detail, summary = validate_against_ref_eventwise(
            events,
            ref,
            top_n=args.top_n,
            window_ms=args.window_ms,
            lookback_ms=args.lookback_ms,
            prev_close_i=prev_close_i,
            price_scale=args.price_scale,
            strict=not args.non_strict,
        )
        volume_detail, volume_summary = validate_against_ref_eventwise(
            events,
            ref,
            top_n=args.top_n,
            window_ms=args.window_ms,
            lookback_ms=args.lookback_ms,
            prev_close_i=prev_close_i,
            price_scale=args.price_scale,
            strict=not args.non_strict,
            cont_no_window=True,
        )
        out_dir = Path(args.output_root) / "reports" / "eventwise" / f"code={args.code}" / f"date={args.date}"
        out_dir.mkdir(parents=True, exist_ok=True)
        detail_path = out_dir / "detail.csv"
        volume_detail_path = out_dir / "volume_keyed_detail.csv"
        summary_path = out_dir / "summary.csv"
        detail.to_csv(detail_path, index=False, encoding="utf-8")
        volume_detail.to_csv(volume_detail_path, index=False, encoding="utf-8")
        summary_row = {
            "code": args.code,
            "date": args.date,
            "lookback_ms": args.lookback_ms,
            "window_ms": args.window_ms,
            **summary,
            **{f"volume_keyed_{key}": value for key, value in volume_summary.items()},
        }
        pd.DataFrame([summary_row]).to_csv(summary_path, index=False, encoding="utf-8")
        print(f"eventwise_summary={summary}")
        print(f"volume_keyed_eventwise_summary={volume_summary}")
        print(f"wrote detail to {detail_path}")
        print(f"wrote volume-keyed detail to {volume_detail_path}")
        print(f"wrote summary to {summary_path}")
        return 0
    if args.command == "build-range":
        dates = _parse_dates_arg(args.dates, max_days=args.max_days)
        if not dates:
            raise SystemExit("no dates selected")
        summary_rows = []
        report = Path(args.output_root) / "reports" / f"{args.code}_range_summary.csv"
        for date in dates:
            started = time.perf_counter()
            out = Path(args.output_root) / "snapshots" / f"code={args.code}" / f"grid={_grid_label(args.grid_ms)}" / f"date={date}" / "snapshots.parquet"
            ref = None
            row = {
                "code": args.code,
                "date": date,
                "status": "ok",
                "rows": None,
                "negative_sizes": None,
                "continuous_crossed_book": None,
                "diff_rows": None,
                "book_diff_rows": None,
                "stat_diff_rows": None,
                "comparison_rows": None,
                "comparison_match_rate": None,
                "duration_seconds": None,
                "output_path": str(out),
                "diff_path": None,
                "error": "",
            }
            try:
                prev_close_i = int(round(args.prev_close * args.price_scale))
                if args.compare_ref:
                    ref = load_ref(args.code, date, cache_root=Path(args.output_root) / "ref")
                    if "prev_close_i" in ref.columns and len(ref):
                        prev_close_i = int(ref["prev_close_i"].iloc[0])
                if args.skip_existing and out.exists():
                    df = read_snapshot_for_resume(out, code=args.code, date=date, grid_ms=args.grid_ms,
                        top_n=args.top_n, price_scale=args.price_scale, prev_close_i=prev_close_i)
                    row["status"] = "skipped_existing"
                else:
                    df = build_day_snapshots(
                        args.code,
                        date,
                        prev_close_i=prev_close_i,
                        price_scale=args.price_scale,
                        grid_ms=args.grid_ms,
                        top_n=args.top_n,
                        strict=not args.non_strict,
                    )
                    write_snapshots(df, out)
                checks = internal_checks(df)
                row.update({"rows": len(df), **checks})
                if args.compare_ref:
                    assert ref is not None
                    compared = compare_to_ref(df, ref, top_n=args.top_n, ref_offset_ms=args.ref_offset_ms, align_window_ms=args.align_window_ms)
                    diffs = compared[~compared["matched"]].copy()
                    book_mask = diffs["field"].str.match(r"[ab][1-5](_v)?$") if len(diffs) else pd.Series(dtype=bool)
                    row["diff_rows"] = len(diffs)
                    row["book_diff_rows"] = int(book_mask.sum()) if len(diffs) else 0
                    row["stat_diff_rows"] = int((~book_mask).sum()) if len(diffs) else 0
                    row["comparison_rows"] = compared.attrs.get("summary", {}).get("comparison_rows")
                    row["comparison_match_rate"] = compared.attrs.get("summary", {}).get("match_rate")
                    if len(diffs):
                        diff_path = Path(args.output_root) / "reports" / "diffs" / f"code={args.code}" / f"date={date}" / "diffs.csv"
                        diff_path.parent.mkdir(parents=True, exist_ok=True)
                        diffs.to_csv(diff_path, index=False, encoding="utf-8")
                        row["diff_path"] = str(diff_path)
            except Exception as exc:  # noqa: BLE001 - batch mode must record anomalous days.
                row["status"] = "error"
                row["error"] = f"{type(exc).__name__}: {exc}"
                if args.fail_fast:
                    raise
            finally:
                row["duration_seconds"] = round(time.perf_counter() - started, 3)
                summary_rows.append(row)
            print(row)
        report.parent.mkdir(parents=True, exist_ok=True)
        summary_df = pd.DataFrame(summary_rows)
        if report.exists() and not args.replace_summary:
            previous = pd.read_csv(report, dtype={"code": str, "date": str})
            summary_df = pd.concat([previous, summary_df], ignore_index=True)
            summary_df = summary_df.drop_duplicates(subset=["code", "date"], keep="last")
            summary_df = summary_df.sort_values(["code", "date"]).reset_index(drop=True)
        summary_df.to_csv(report, index=False, encoding="utf-8")
        print(f"wrote summary to {report}")
        return 0
    if args.command == "report-range":
        summary_path = Path(args.summary_path) if args.summary_path else Path(args.output_root) / "reports" / f"{args.code}_range_summary.csv"
        summary = pd.read_csv(summary_path, dtype={"code": str, "date": str})
        output_path = Path(args.output_path) if args.output_path else Path(args.output_root) / "reports" / f"{args.code}_validation_report.md"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_dates = (
            _parse_dates_arg(args.dates)
            if args.dates
            else validate_explicit_dates(summary["date"].dropna().astype(str).tolist())
        )
        output_path.write_text(_render_range_report(summary, code=args.code, summary_path=summary_path, manifest_dates=manifest_dates), encoding="utf-8")
        print(f"wrote report to {output_path}")
        return 0
    if args.command == "render-sz-sh":
        output_root = Path(args.output_root)
        dates = _parse_dates_arg(args.dates, max_days=args.max_days)
        summary_path = Path(args.output_summary) if args.output_summary else output_root / "reports" / "summary_sz_vs_sh.csv"
        png_path = Path(args.output_png) if args.output_png else output_root / "reports" / "summary_sz_vs_sh.png"
        summary = _build_sz_sh_summary(output_root, args.codes, dates, price_scale=args.price_scale)
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary.to_csv(summary_path, index=False, encoding="utf-8")
        _render_summary_png(summary, png_path)
        for code in args.codes:
            for date in dates:
                _render_threeway_artifacts(output_root, code, date, price_scale=args.price_scale)
        print(f"wrote SZ/SH summary to {summary_path}")
        print(f"wrote SZ/SH summary image to {png_path}")
        return 0
    parser.print_help()
    return 0


def _parse_dates_arg(value: str, *, max_days: int | None = None) -> list[str]:
    selected = validate_explicit_dates([item.strip() for item in value.split(",") if item.strip()])
    if max_days is not None:
        selected = selected[:max_days]
    return selected


def _grid_label(grid_ms: int) -> str:
    if grid_ms >= 1000 and grid_ms % 1000 == 0:
        return f"{grid_ms // 1000}s"
    return f"{grid_ms}ms"


def _sample_path(output_root: Path, code: str, date: str, grid_ms: int) -> Path:
    return output_root / "sample" / f"{code}_{date}_{_grid_label(grid_ms)}.parquet"


def _canonical_snapshot_path(output_root: Path, code: str, date: str, grid_ms: int) -> Path:
    return output_root / "snapshots" / f"code={code}" / f"grid={_grid_label(grid_ms)}" / f"date={date}" / "snapshots.parquet"


def _existing_sample_path(output_root: Path, code: str, date: str, grid_ms: int) -> Path:
    preferred = _sample_path(output_root, code, date, grid_ms)
    if preferred.exists():
        return preferred
    legacy = output_root / "sample" / f"{code}_{date}.parquet"
    if grid_ms == 100 and legacy.exists():
        return legacy
    canonical = _canonical_snapshot_path(output_root, code, date, grid_ms)
    if canonical.exists():
        return canonical
    return preferred


def _resolve_prev_close_i(code: str, date: str, prev_close: float | None, *, output_root: Path, price_scale: int) -> int:
    if prev_close is not None:
        return int(round(prev_close * price_scale))
    ref = load_ref(code, date, cache_root=output_root / "ref")
    if "prev_close_i" in ref.columns and len(ref):
        return int(ref["prev_close_i"].iloc[0])
    raise ValueError(f"prev_close was not provided and ref has no prev_close_i for {code} {date}")


def _build_sz_sh_summary(output_root: Path, codes: list[str], dates: list[str], *, price_scale: int) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for code in codes:
        for date in dates:
            threeway = _read_single_row(output_root / "reports" / "threeway" / f"code={code}" / f"date={date}" / "summary.csv")
            eventwise = _read_single_row(output_root / "reports" / "eventwise" / f"code={code}" / f"date={date}" / "summary.csv")
            fine_path = _existing_sample_path(output_root, code, date, 100)
            if not fine_path.exists():
                raise FileNotFoundError(f"missing 100ms snapshot for {code} {date}: {fine_path}")
            fine = pd.read_parquet(fine_path)
            checks = internal_checks(fine)
            auction_matched = _num(eventwise.get("open_call_matched")) + _num(eventwise.get("close_call_matched"))
            auction_total = _num(eventwise.get("open_call_total")) + _num(eventwise.get("close_call_total"))
            row = {
                "row_type": "daily",
                "exchange": _exchange_for_code(code),
                "code": code,
                "date": date,
                "c1_exact_rate": _num(threeway.get("c1_exact_rate")),
                "c1_mismatch_count": int(_num(threeway.get("c1_mismatch_count"))),
                "cont_volume_keyed_hit_rate": _num(eventwise.get("volume_keyed_cont_hit_rate")),
                "auction_hit_rate": auction_matched / auction_total if auction_total else 0.0,
                "trades": int(fine["n_trades"].max()) if "n_trades" in fine and len(fine) else 0,
                "crossed_book_count": checks["continuous_crossed_book"],
                "c2_wallclock_match_rate": _num(threeway.get("c2_wallclock_match_rate")),
                "threeway_summary": str(output_root / "reports" / "threeway" / f"code={code}" / f"date={date}" / "summary.csv"),
                "eventwise_summary": str(output_root / "reports" / "eventwise" / f"code={code}" / f"date={date}" / "summary.csv"),
            }
            row["status"] = "core_ok" if row["c1_mismatch_count"] == 0 and row["cont_volume_keyed_hit_rate"] == 1.0 else "check"
            row["auction_status"] = "ok" if row["auction_hit_rate"] == 1.0 else "boundary_miss"
            rows.append(row)

    summary = pd.DataFrame(rows)
    footer_rows = []
    for code, group in summary.groupby("code", sort=False):
        footer_rows.append(
            {
                "row_type": "7-day aggregate",
                "exchange": _exchange_for_code(code),
                "code": code,
                "date": "7-day total/mean",
                "c1_exact_rate": float(group["c1_exact_rate"].mean()),
                "c1_mismatch_count": int(group["c1_mismatch_count"].sum()),
                "cont_volume_keyed_hit_rate": float(group["cont_volume_keyed_hit_rate"].mean()),
                "auction_hit_rate": float(group["auction_hit_rate"].mean()),
                "trades": int(group["trades"].sum()),
                "crossed_book_count": int(group["crossed_book_count"].sum()),
                "c2_wallclock_match_rate": float(group["c2_wallclock_match_rate"].mean()),
                "threeway_summary": "",
                "eventwise_summary": "",
                "status": "core_ok" if (group["status"] == "core_ok").all() else "check",
                "auction_status": "ok" if (group["auction_status"] == "ok").all() else "boundary_miss",
            }
        )
    return pd.concat([summary, pd.DataFrame(footer_rows)], ignore_index=True)


def _render_summary_png(summary: pd.DataFrame, path: Path) -> None:
    import matplotlib.pyplot as plt
    from matplotlib.font_manager import FontProperties

    path.parent.mkdir(parents=True, exist_ok=True)
    cjk_font_value = os.environ.get("SIRUI_CJK_FONT")
    cjk_font_path = Path(cjk_font_value).expanduser() if cjk_font_value else None
    cjk_font = FontProperties(fname=str(cjk_font_path)) if cjk_font_path and cjk_font_path.exists() else None
    display_cols = [
        "exchange",
        "code",
        "date",
        "c1_exact_rate",
        "cont_volume_keyed_hit_rate",
        "auction_hit_rate",
        "trades",
        "crossed_book_count",
        "c2_wallclock_match_rate",
        "status",
        "auction_status",
    ]
    display = summary[display_cols].copy()
    for col in ["c1_exact_rate", "cont_volume_keyed_hit_rate", "auction_hit_rate", "c2_wallclock_match_rate"]:
        display[col] = display[col].map(lambda value: f"{float(value):.4f}")
    display = display.rename(
        columns={
            "c1_exact_rate": "c1_rate",
            "cont_volume_keyed_hit_rate": "cont_vol_key",
            "auction_hit_rate": "auction",
            "crossed_book_count": "crossed",
            "c2_wallclock_match_rate": "diag_c2",
            "auction_status": "auction_note",
        }
    )
    fig_height = max(4.0, 0.35 * (len(display) + 2))
    fig, ax = plt.subplots(figsize=(16, fig_height))
    ax.axis("off")
    table = ax.table(cellText=display.values, colLabels=display.columns, loc="center", cellLoc="center")
    table.auto_set_font_size(False)
    table.set_fontsize(8)
    table.scale(1, 1.25)
    for (row, _col), cell in table.get_celld().items():
        if row == 0:
            cell.set_facecolor("#d9e8f5")
            cell.set_text_props(weight="bold")
        elif display.iloc[row - 1]["status"] != "core_ok":
            cell.set_facecolor("#ffe9d6")
    ax.set_title("SZSE vs SSE seven-day validation summary", fontsize=12, fontweight="bold", pad=12)
    fig.text(
        0.02,
        0.02,
        "墙钟对齐为诊断用途，受米筐快照打标时刻与逐笔事件时间的差异影响；正确性以成交量对齐命中率列为准。",
        fontsize=9,
        ha="left",
        fontproperties=cjk_font,
    )
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    fig.savefig(path, dpi=180)
    plt.close(fig)


def _render_threeway_artifacts(output_root: Path, code: str, date: str, *, price_scale: int) -> None:
    import matplotlib.pyplot as plt

    report_dir = output_root / "reports" / "threeway" / f"code={code}" / f"date={date}"
    side_path = report_dir / "sidebyside.csv"
    if not side_path.exists():
        raise FileNotFoundError(f"missing three-way sidebyside CSV for {code} {date}: {side_path}")
    side = pd.read_csv(side_path)
    side["dt"] = pd.to_datetime(side["dt"])
    report_dir.mkdir(parents=True, exist_ok=True)

    fine = _read_price_frame(_existing_sample_path(output_root, code, date, 100), "last_px", "100ms", price_scale=price_scale)
    if fine.empty:
        fine = _side_price_frame(side, "fine_last_px", "100ms", price_scale=price_scale)
    coarse = _read_price_frame(_sample_path(output_root, code, date, 3000), "last_px", "3s", price_scale=price_scale)
    if coarse.empty:
        coarse = _side_price_frame(side, "coarse_last_px", "3s", price_scale=price_scale)
    rice = _read_price_frame(output_root / "ref" / f"{code}_{date}.parquet", "last_i", "Ricequant", price_scale=price_scale)
    if rice.empty:
        rice = _side_price_frame(side, "rice_last_px", "Ricequant", price_scale=price_scale)

    fig, axes = plt.subplots(3, 1, figsize=(13, 9), sharex=False, gridspec_kw={"height_ratios": [2.0, 1.25, 1]})
    _plot_threeway_price(axes[0], fine, coarse, rice, marker_step=5)
    axes[0].set_title(f"{code} {date} three-way last price overlay")
    axes[0].set_ylabel("price")
    zoom_start = pd.Timestamp(f"{date} 09:30:00")
    zoom_end = pd.Timestamp(f"{date} 09:45:00")
    _plot_threeway_price(
        axes[1],
        _filter_time(fine, zoom_start, zoom_end),
        _filter_time(coarse, zoom_start, zoom_end),
        _filter_time(rice, zoom_start, zoom_end),
        marker_step=1,
    )
    axes[1].set_title("09:30-09:45 zoom")
    axes[1].set_ylabel("price")
    _plot_threeway_diff(axes[2], coarse, rice, price_scale=price_scale)
    axes[2].set_title("mine(3s) - Ricequant(3s), should be ~0")
    axes[2].set_ylabel("ticks")
    axes[2].set_xlabel("time")
    for ax in axes:
        ax.grid(True, alpha=0.25)
        handles, _labels = ax.get_legend_handles_labels()
        if handles:
            ax.legend(loc="best")
    fig.tight_layout()
    fig.savefig(report_dir / "threeway_overlay.png", dpi=180)
    plt.close(fig)

    table_cols = [c for c in ["dt", "phase", "c1_equal", "c2_match", "fine_last_px", "coarse_last_px", "rice_last_px", "fine_cum_vol", "coarse_cum_vol", "rice_cum_vol"] if c in side.columns]
    table_df = side[table_cols].copy()
    if len(table_df) > 24:
        step = max(1, len(table_df) // 24)
        table_df = table_df.iloc[::step].head(24)
    for col in [c for c in table_df.columns if c.endswith("_px")]:
        table_df[col] = table_df[col].map(lambda value: "" if pd.isna(value) or value == "" else f"{float(value) / price_scale:.3f}")
    table_df["dt"] = pd.to_datetime(table_df["dt"]).dt.strftime("%H:%M:%S")
    fig, ax = plt.subplots(figsize=(14, max(4, 0.35 * (len(table_df) + 2))))
    ax.axis("off")
    table = ax.table(cellText=table_df.values, colLabels=table_df.columns, loc="center", cellLoc="center")
    table.auto_set_font_size(False)
    table.set_fontsize(8)
    table.scale(1, 1.25)
    for (row, _col), cell in table.get_celld().items():
        if row == 0:
            cell.set_facecolor("#d9e8f5")
            cell.set_text_props(weight="bold")
    ax.set_title(f"{code} {date} three-way side-by-side sample", fontsize=12, fontweight="bold", pad=12)
    fig.tight_layout()
    fig.savefig(report_dir / "threeway_table.png", dpi=180)
    plt.close(fig)


def _read_price_frame(path: Path, value_col: str, label: str, *, price_scale: int) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=["dt", "price", "label"])
    frame = pd.read_parquet(path, columns=["dt", value_col])
    frame["dt"] = pd.to_datetime(frame["dt"])
    frame["price"] = pd.to_numeric(frame[value_col], errors="coerce") / price_scale
    frame["label"] = label
    return frame[["dt", "price", "label"]].dropna(subset=["dt", "price"])


def _side_price_frame(side: pd.DataFrame, value_col: str, label: str, *, price_scale: int) -> pd.DataFrame:
    if value_col not in side:
        return pd.DataFrame(columns=["dt", "price", "label"])
    frame = side[["dt", value_col]].copy()
    frame["dt"] = pd.to_datetime(frame["dt"])
    frame["price"] = pd.to_numeric(frame[value_col], errors="coerce") / price_scale
    frame["label"] = label
    return frame[["dt", "price", "label"]].dropna(subset=["dt", "price"])


def _filter_time(frame: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    if frame.empty:
        return frame
    return frame[(frame["dt"] >= start) & (frame["dt"] <= end)].copy()


def _plot_threeway_price(ax, fine: pd.DataFrame, coarse: pd.DataFrame, rice: pd.DataFrame, *, marker_step: int) -> None:
    _plot_lunch_broken_step(ax, fine, color="#1f77b4", label="mine 100ms", linewidth=1.0, zorder=1)
    coarse_plot = _sample_markers(coarse, marker_step)
    rice_plot = _sample_markers(rice, marker_step)
    if not coarse_plot.empty:
        ax.plot(
            coarse_plot["dt"],
            coarse_plot["price"],
            linestyle="none",
            marker="o",
            markersize=3,
            color="#ff7f0e",
            alpha=0.9,
            label="mine 3s",
            zorder=2,
        )
    if not rice_plot.empty:
        ax.plot(
            rice_plot["dt"],
            rice_plot["price"],
            linestyle="none",
            marker="o",
            markersize=5,
            markerfacecolor="none",
            markeredgecolor="#2ca02c",
            alpha=0.9,
            label="Ricequant 3s",
            zorder=3,
        )


def _plot_lunch_broken_step(ax, frame: pd.DataFrame, *, color: str, label: str, linewidth: float, zorder: int) -> None:
    if frame.empty:
        return
    morning = frame[frame["dt"].dt.time <= pd.Timestamp("11:30:00").time()]
    afternoon = frame[frame["dt"].dt.time >= pd.Timestamp("13:00:00").time()]
    for idx, part in enumerate([morning, afternoon]):
        if part.empty:
            continue
        ax.step(
            part["dt"],
            part["price"],
            where="post",
            color=color,
            linewidth=linewidth,
            alpha=0.9,
            label=label if idx == 0 else "_nolegend_",
            zorder=zorder,
        )


def _sample_markers(frame: pd.DataFrame, marker_step: int) -> pd.DataFrame:
    if frame.empty or marker_step <= 1:
        return frame
    return frame.iloc[::marker_step].copy()


def _plot_threeway_diff(ax, coarse: pd.DataFrame, rice: pd.DataFrame, *, price_scale: int) -> None:
    if coarse.empty or rice.empty:
        return
    coarse_side = coarse[["dt", "price"]].rename(columns={"price": "mine_price"}).sort_values("dt")
    rice_side = rice[["dt", "price"]].rename(columns={"price": "rice_price"}).sort_values("dt")
    diff = pd.merge_asof(
        coarse_side,
        rice_side,
        on="dt",
        direction="nearest",
        tolerance=timedelta(milliseconds=1500),
    )
    diff["diff_ticks"] = (diff["mine_price"] - diff["rice_price"]) * price_scale
    diff = diff.dropna(subset=["diff_ticks"])
    if diff.empty:
        return
    ax.axhline(0, color="#444444", linewidth=0.8, alpha=0.6, label="zero")
    ax.plot(
        diff["dt"],
        diff["diff_ticks"],
        linestyle="none",
        marker=".",
        markersize=2,
        color="#9467bd",
        alpha=0.75,
        label="3s - Ricequant",
    )


def _read_single_row(path: Path) -> dict[str, object]:
    if not path.exists():
        raise FileNotFoundError(f"missing required summary: {path}")
    df = pd.read_csv(path, dtype={"code": str, "date": str})
    if df.empty:
        raise ValueError(f"summary is empty: {path}")
    return df.iloc[0].to_dict()


def _exchange_for_code(code: str) -> str:
    return "SZSE" if code.startswith(("0", "3")) else "SSE"


def _num(value: object) -> float:
    if value is None or value == "":
        return 0.0
    if pd.isna(value):
        return 0.0
    return float(value)


def _load_eventwise_summary(output_root: Path, code: str, date: str) -> dict[str, object]:
    path = output_root / "reports" / "eventwise" / f"code={code}" / f"date={date}" / "summary.csv"
    if not path.exists():
        return {}
    summary = pd.read_csv(path, dtype={"code": str, "date": str})
    if summary.empty:
        return {}
    return summary.iloc[0].to_dict()


def _flatten_summary(summary: dict[str, object]) -> dict[str, object]:
    flat: dict[str, object] = {}
    for key, value in summary.items():
        if isinstance(value, dict):
            for subkey, subvalue in value.items():
                flat[f"{key}_{subkey}"] = subvalue
        else:
            flat[key] = value
    return flat


def _render_range_report(summary, *, code: str, summary_path: Path, manifest_dates: list[str] | None = None) -> str:
    total = len(summary)
    manifest_count = len(manifest_dates or [])
    covered_dates = set(summary["date"].dropna().astype(str)) if "date" in summary else set()
    coverage = f"{len(covered_dates)}/{manifest_count}" if manifest_count else str(len(covered_dates))
    status_counts = summary["status"].value_counts(dropna=False).to_dict() if "status" in summary else {}
    ok_like = summary["status"].isin(["ok", "skipped_existing"]) if "status" in summary else []
    ok_count = int(ok_like.sum()) if len(summary) else 0
    negative = _sum_column(summary, "negative_sizes")
    crossed = _sum_column(summary, "continuous_crossed_book")
    book_diffs = _sum_column(summary, "book_diff_rows")
    stat_diffs = _sum_column(summary, "stat_diff_rows")
    eventwise = _load_eventwise_summaries(summary_path.parent, code)
    lines = [
        f"# {code} Validation Report",
        "",
        f"Summary source: `{summary_path}`",
        "",
        "## Overall",
        "",
        f"- Dates in summary: {total}",
        f"- Manifest coverage: {coverage}",
        f"- Successful or reused dates: {ok_count}",
        f"- Status counts: {status_counts}",
        f"- Negative-size checks: {negative}",
        f"- Continuous crossed-book checks: {crossed}",
        f"- Ricequant top-5 book diff rows after real field comparison: {book_diffs}",
        f"- Ricequant trade-stat diff rows after real field comparison: {stat_diffs}",
        "",
        "## Eventwise Evidence",
        "",
    ]
    if len(eventwise):
        display_cols = [
            c
            for c in [
                "date",
                "lookback_ms",
                "window_ms",
                "volume_keyed_cont_hit_rate",
                "volume_keyed_cont_matched",
                "volume_keyed_cont_total",
                "cont_hit_rate",
                "cont_matched",
                "cont_total",
                "open_call_hit_rate",
                "open_call_matched",
                "open_call_total",
                "close_call_hit_rate",
                "close_call_matched",
                "close_call_total",
            ]
            if c in eventwise.columns
        ]
        lines.extend(_markdown_table(eventwise[display_cols]))
    else:
        lines.append("No eventwise validation summary has been generated yet. Run `eventwise-ref` for the mentor proof day.")
    lines.extend(
        [
            "",
        "## Anomalies",
        "",
        ]
    )
    anomaly_cols = [c for c in ["date", "status", "negative_sizes", "continuous_crossed_book", "book_diff_rows", "stat_diff_rows", "error", "diff_path"] if c in summary.columns]
    anomalies = summary[
        _equals_column(summary, "status", "error")
        | _nonzero_column(summary, "negative_sizes")
        | _nonzero_column(summary, "continuous_crossed_book")
        | _nonzero_column(summary, "book_diff_rows")
    ]
    if len(anomalies):
        lines.extend(_markdown_table(anomalies[anomaly_cols]))
    else:
        lines.append("No error dates, negative sizes, continuous crossed books, or regenerated top-5 book diffs were found in the summary.")
    lines.extend(
        [
            "",
            "## Notes",
            "",
            "- Top-5 book diffs are now produced by explicit per-field comparison; an empty diff count means the fields were actually compared.",
            "- Trade-stat diffs are reported separately from top-5 book diffs because Ricequant tick labels can map to non-fixed millisecond trade-stat windows.",
            "- The continuous-session authority metric is `volume_keyed_cont_hit_rate`: same cumulative volume, same top-5 book signature, no wall-clock window.",
            "- Eventwise validation is the primary proof for reconstruction correctness; grid-sampled comparison is an auxiliary measurement with a bounded alignment window.",
            "- The eventwise window is empirical and reported in milliseconds as `[T-lookback_ms, T+window_ms]`.",
            "- Full-depth columns remain in the Parquet outputs; Ricequant only validates the first five levels.",
        ]
    )
    return "\n".join(lines) + "\n"


def _sum_column(df, column: str) -> int:
    if column not in df:
        return 0
    return int(df[column].fillna(0).sum())


def _nonzero_column(df, column: str):
    if column not in df:
        return False
    return df[column].fillna(0) != 0


def _equals_column(df, column: str, value: str):
    if column not in df:
        return False
    return df[column].fillna("") == value


def _load_eventwise_summaries(report_dir: Path, code: str):
    import pandas as pd

    base = report_dir / "eventwise" / f"code={code}"
    if not base.exists():
        return pd.DataFrame()
    frames = []
    for path in sorted(base.glob("date=*/summary.csv")):
        frames.append(pd.read_csv(path, dtype={"code": str, "date": str}))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _markdown_table(df) -> list[str]:
    if not len(df):
        return []
    columns = list(df.columns)
    lines = [
        "| " + " | ".join(columns) + " |",
        "| " + " | ".join(["---"] * len(columns)) + " |",
    ]
    for _, row in df.iterrows():
        values = [("" if pd.isna(row[col]) else str(row[col]).replace("|", "\\|")) for col in columns]
        lines.append("| " + " | ".join(values) + " |")
    return lines


if __name__ == "__main__":
    raise SystemExit(main())
