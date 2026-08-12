from __future__ import annotations

import argparse
import importlib.metadata
import json
import platform
import sys
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
RAW_ROOT = ROOT / "outputs" / "anchors" / "raw"
MANIFEST_MD = ROOT / "outputs" / "anchors" / "data_manifest.md"
DEFAULT_MARKET_CODES = ("000001", "000002", "000858", "300750", "600519")
INDEX_SYMBOLS = {
    "hs300": "000300",
    "zz500": "000905",
    "zz1000": "000852",
}


@dataclass
class ProbeResult:
    name: str
    priority: str
    status: str
    interface: str
    source: str
    cache_files: list[str] = field(default_factory=list)
    rows: int = 0
    fields: list[str] = field(default_factory=list)
    date_range: str = ""
    cached: bool = False
    errors: list[str] = field(default_factory=list)
    notes: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "priority": self.priority,
            "status": self.status,
            "interface": self.interface,
            "source": self.source,
            "cache_files": self.cache_files,
            "rows": self.rows,
            "fields": self.fields,
            "date_range": self.date_range,
            "cached": self.cached,
            "errors": self.errors,
            "notes": self.notes,
        }


def main() -> int:
    _configure_console_encoding()
    parser = argparse.ArgumentParser(description="Probe public anchor-data sources and cache raw outputs.")
    parser.add_argument("--start", help="Start date, e.g. 2024-07-01. Defaults to calendar_wide min date when available.")
    parser.add_argument("--end", help="End date, e.g. 2024-07-15. Defaults to calendar_wide max date when available.")
    parser.add_argument("--calendar-file", default=str(ROOT / "outputs" / "anchors" / "calendar_wide.csv"), help="Wide trading-day manifest used to infer --start/--end.")
    parser.add_argument("--force", action="store_true", help="Overwrite existing cached files.")
    parser.add_argument(
        "--market-codes",
        default=",".join(DEFAULT_MARKET_CODES),
        help="Comma-separated stock codes used for daily-market-data availability probes.",
    )
    parser.add_argument(
        "--max-margin-dates",
        type=int,
        default=0,
        help="Maximum weekday dates to probe for each margin-detail endpoint; 0 means all weekdays.",
    )
    args = parser.parse_args()

    start_text, end_text = _resolve_date_args(args.start, args.end, Path(args.calendar_file))
    start = _parse_date(start_text)
    end = _parse_date(end_text)
    if end < start:
        raise SystemExit("--end must be on or after --start")

    RAW_ROOT.mkdir(parents=True, exist_ok=True)
    _ensure_raw_subdirs()

    try:
        import akshare as ak
    except Exception as exc:  # pragma: no cover - only exercised when env is broken.
        result = ProbeResult(
            name="akshare_import",
            priority="P0",
            status="failed",
            interface="import akshare",
            source="local Python environment",
            errors=[_short_error(exc)],
            notes="Install through: bash scripts/install-server-environment.sh",
        )
        _write_manifest([result], start=start, end=end)
        return 1

    context = {
        "ak": ak,
        "start": start,
        "end": end,
        "force": bool(args.force),
        "market_codes": _parse_codes(args.market_codes),
        "max_margin_dates": int(args.max_margin_dates),
    }

    probes: list[Callable[[dict[str, object]], ProbeResult | list[ProbeResult]]] = [
        probe_lhb_detail,
        probe_lhb_stock_detail,
        probe_margin_detail,
        probe_repurchase,
        probe_index_constituents,
        probe_stock_basic,
        probe_margin_targets,
        probe_st_status,
        probe_new_stock_status,
        probe_market_daily,
        mark_manual_sources,
    ]

    results: list[ProbeResult] = []
    for probe in probes:
        try:
            output = probe(context)
            if isinstance(output, list):
                results.extend(output)
            else:
                results.append(output)
        except Exception as exc:
            results.append(
                ProbeResult(
                    name=probe.__name__.replace("probe_", ""),
                    priority="unknown",
                    status="failed",
                    interface=probe.__name__,
                    source="probe wrapper",
                    errors=[_short_error(exc), traceback.format_exc(limit=3).strip()],
                    notes="Unexpected wrapper failure; fix the probe script before relying on this source.",
                )
            )

    _write_manifest(results, start=start, end=end)
    print(f"Wrote {MANIFEST_MD}")
    for result in results:
        print(f"{result.status:12s} {result.name:32s} rows={result.rows}")
    return 0


def probe_lhb_detail(ctx: dict[str, object]) -> ProbeResult:
    ak = ctx["ak"]
    start = ctx["start"]
    end = ctx["end"]
    path = RAW_ROOT / "lhb_detail" / f"lhb_detail_{_compact(start)}_{_compact(end)}.parquet"

    return _probe_dataframe(
        name="lhb_detail",
        priority="P0",
        interface="akshare.stock_lhb_detail_em(start_date, end_date)",
        source="Eastmoney / AKShare",
        path=path,
        force=bool(ctx["force"]),
        fetch=lambda: ak.stock_lhb_detail_em(start_date=_compact(start), end_date=_compact(end)),
        date_range=f"{start.isoformat()} to {end.isoformat()}",
        notes="Main Longhu Bang stock-day summary used for lhb_any and seat follow-up probes.",
    )


def probe_lhb_stock_detail(ctx: dict[str, object]) -> ProbeResult:
    ak = ctx["ak"]
    force = bool(ctx["force"])
    lhb = _load_latest_lhb_detail(ctx)
    if lhb.empty:
        return ProbeResult(
            name="lhb_stock_detail",
            priority="P0",
            status="failed",
            interface="akshare.stock_lhb_stock_detail_em(symbol, date, flag)",
            source="Eastmoney / AKShare",
            errors=["No lhb_detail rows are available to derive a stock/date sample."],
            notes="Run the lhb_detail probe first or use --force after connectivity recovers.",
        )

    sample = lhb.head(3).copy()
    files: list[str] = []
    frames: list[pd.DataFrame] = []
    errors: list[str] = []
    for row in sample.to_dict(orient="records"):
        code = str(row.get("代码", row.get("code", ""))).zfill(6)
        day = _normalize_date_value(row.get("上榜日", row.get("date", "")))
        if not code or not day:
            continue
        for flag in ("买入", "卖出"):
            path = RAW_ROOT / "lhb_stock_detail" / f"code={code}" / f"date={day}" / f"{flag}.parquet"
            try:
                frame, cached = _cached_or_fetch(path, force=force, fetch=lambda code=code, day=day, flag=flag: ak.stock_lhb_stock_detail_em(symbol=code, date=day.replace("-", ""), flag=flag))
                files.append(_rel(path))
                if not frame.empty:
                    frames.append(frame)
            except Exception as exc:
                errors.append(f"{code} {day} {flag}: {_short_error(exc)}")

    return _combine_result(
        name="lhb_stock_detail",
        priority="P0",
        interface="akshare.stock_lhb_stock_detail_em(symbol, date, flag)",
        source="Eastmoney / AKShare",
        files=files,
        frames=frames,
        errors=errors,
        date_range="sampled from lhb_detail head(3)",
        notes="Seat-level Longhu Bang detail probe; failures are per stock/date/side.",
    )


def probe_margin_detail(ctx: dict[str, object]) -> ProbeResult:
    ak = ctx["ak"]
    force = bool(ctx["force"])
    dates = _weekdays(ctx["start"], ctx["end"])
    max_dates = int(ctx["max_margin_dates"])
    if max_dates > 0:
        dates = dates[:max_dates]
    files: list[str] = []
    frames: list[pd.DataFrame] = []
    errors: list[str] = []
    for day in dates:
        ymd = _compact(day)
        for market, func_name in (("szse", "stock_margin_detail_szse"), ("sse", "stock_margin_detail_sse")):
            func = getattr(ak, func_name, None)
            if func is None:
                errors.append(f"{market} {ymd}: {func_name} missing in AKShare")
                continue
            path = RAW_ROOT / "margin" / market / f"date={day.isoformat()}.parquet"
            try:
                frame, _cached = _cached_or_fetch(path, force=force, fetch=lambda func=func, ymd=ymd: func(date=ymd))
                files.append(_rel(path))
                if not frame.empty:
                    tmp = frame.copy()
                    tmp["_probe_market"] = market
                    tmp["_probe_date"] = day.isoformat()
                    frames.append(tmp)
            except Exception as exc:
                errors.append(f"{market} {ymd}: {_short_error(exc)}")
    return _combine_result(
        name="margin_detail",
        priority="P0",
        interface="akshare.stock_margin_detail_szse/date + stock_margin_detail_sse/date",
        source="SZSE/SSE margin detail via AKShare",
        files=files,
        frames=frames,
        errors=errors,
        date_range=f"{dates[0].isoformat()} to {dates[-1].isoformat()}" if dates else "",
        notes="Per-day margin detail probe; pass --max-margin-dates N to cap long availability checks.",
    )


def probe_repurchase(ctx: dict[str, object]) -> ProbeResult:
    ak = ctx["ak"]
    path = RAW_ROOT / "repurchase" / "stock_repurchase_em.parquet"
    return _probe_dataframe(
        name="repurchase",
        priority="P0",
        interface="akshare.stock_repurchase_em()",
        source="Eastmoney repurchase data via AKShare",
        path=path,
        force=bool(ctx["force"]),
        fetch=lambda: ak.stock_repurchase_em(),
        date_range="current full table",
        notes="Raw repurchase progress table; later phases parse implementation windows.",
    )


def probe_index_constituents(ctx: dict[str, object]) -> ProbeResult:
    ak = ctx["ak"]
    force = bool(ctx["force"])
    files: list[str] = []
    frames: list[pd.DataFrame] = []
    errors: list[str] = []
    for label, symbol in INDEX_SYMBOLS.items():
        path = RAW_ROOT / "index_constituents" / f"{label}_{symbol}.parquet"
        try:
            frame, _cached = _cached_or_fetch(path, force=force, fetch=lambda symbol=symbol: ak.index_stock_cons_csindex(symbol=symbol))
            files.append(_rel(path))
            if not frame.empty:
                tmp = frame.copy()
                tmp["_probe_index"] = label
                frames.append(tmp)
        except Exception as exc:
            errors.append(f"{label} {symbol}: {_short_error(exc)}")
    return _combine_result(
        name="index_constituents_current",
        priority="P0",
        interface="akshare.index_stock_cons_csindex(symbol)",
        source="CSI Index constituent snapshots via AKShare",
        files=files,
        frames=frames,
        errors=errors,
        date_range="current constituents",
        notes="Caches current HS300/CSI500/CSI1000 constituents. Historical rebalances are marked needs_manual separately.",
    )


def probe_stock_basic(ctx: dict[str, object]) -> ProbeResult:
    ak = ctx["ak"]
    force = bool(ctx["force"])
    specs = [
        ("a_code_name", "stock_info_a_code_name", {}, RAW_ROOT / "stock_basic" / "stock_info_a_code_name.parquet"),
        ("sz_a_list", "stock_info_sz_name_code", {"symbol": "A股列表"}, RAW_ROOT / "stock_basic" / "stock_info_sz_name_code_a.parquet"),
        ("sh_main", "stock_info_sh_name_code", {"symbol": "主板A股"}, RAW_ROOT / "stock_basic" / "stock_info_sh_name_code_main.parquet"),
        ("sh_star", "stock_info_sh_name_code", {"symbol": "科创板"}, RAW_ROOT / "stock_basic" / "stock_info_sh_name_code_star.parquet"),
    ]
    files: list[str] = []
    frames: list[pd.DataFrame] = []
    errors: list[str] = []
    for label, func_name, kwargs, path in specs:
        func = getattr(ak, func_name, None)
        if func is None:
            errors.append(f"{label}: {func_name} missing in AKShare")
            continue
        try:
            frame, _cached = _cached_or_fetch(path, force=force, fetch=lambda func=func, kwargs=kwargs: func(**kwargs))
            files.append(_rel(path))
            if not frame.empty:
                tmp = frame.copy()
                tmp["_probe_table"] = label
                frames.append(tmp)
        except Exception as exc:
            errors.append(f"{label}: {_short_error(exc)}")
    return _combine_result(
        name="stock_basic",
        priority="P0",
        interface="akshare stock_info_* code/name/list tables",
        source="Exchange basic stock lists via AKShare",
        files=files,
        frames=frames,
        errors=errors,
        date_range="current lists",
        notes="Basic code/name/list snapshots. Listing-date coverage depends on upstream columns and is recorded in fields.",
    )


def probe_margin_targets(ctx: dict[str, object]) -> ProbeResult:
    ak = ctx["ak"]
    day = _last_weekday(ctx["end"])
    func = getattr(ak, "stock_margin_underlying_info_szse", None)
    if func is None:
        return ProbeResult(
            name="margin_targets",
            priority="P0",
            status="failed",
            interface="akshare.stock_margin_underlying_info_szse(date)",
            source="SZSE margin target list via AKShare",
            errors=["stock_margin_underlying_info_szse missing in AKShare"],
            notes="SSE equivalent was not available in the inspected AKShare namespace.",
        )
    path = RAW_ROOT / "stock_basic" / f"margin_underlying_szse_{day.isoformat()}.parquet"
    return _probe_dataframe(
        name="margin_targets",
        priority="P0",
        interface="akshare.stock_margin_underlying_info_szse(date)",
        source="SZSE margin target list via AKShare",
        path=path,
        force=bool(ctx["force"]),
        fetch=lambda: func(date=_compact(day)),
        date_range=day.isoformat(),
        notes="SZSE margin-eligible stock snapshot. SSE target list may need a separate public source.",
    )


def probe_st_status(ctx: dict[str, object]) -> ProbeResult:
    ak = ctx["ak"]
    path = RAW_ROOT / "stock_basic" / "stock_zh_a_st_em.parquet"
    return _probe_dataframe(
        name="st_status",
        priority="P0",
        interface="akshare.stock_zh_a_st_em()",
        source="Eastmoney ST/Risk-warning board via AKShare",
        path=path,
        force=bool(ctx["force"]),
        fetch=lambda: ak.stock_zh_a_st_em(),
        date_range="current list",
        notes="May fail under Eastmoney proxy/connectivity issues; failure is retained in manifest.",
    )


def probe_new_stock_status(ctx: dict[str, object]) -> ProbeResult:
    ak = ctx["ak"]
    force = bool(ctx["force"])
    specs = [
        ("stock_zh_a_new", getattr(ak, "stock_zh_a_new", None), RAW_ROOT / "stock_basic" / "stock_zh_a_new.parquet"),
        ("stock_zh_a_new_em", getattr(ak, "stock_zh_a_new_em", None), RAW_ROOT / "stock_basic" / "stock_zh_a_new_em.parquet"),
    ]
    files: list[str] = []
    frames: list[pd.DataFrame] = []
    errors: list[str] = []
    for label, func, path in specs:
        if func is None:
            errors.append(f"{label}: missing in AKShare")
            continue
        try:
            frame, _cached = _cached_or_fetch(path, force=force, fetch=func)
            files.append(_rel(path))
            if not frame.empty:
                tmp = frame.copy()
                tmp["_probe_table"] = label
                frames.append(tmp)
        except Exception as exc:
            errors.append(f"{label}: {_short_error(exc)}")
    return _combine_result(
        name="new_stock_status",
        priority="P0",
        interface="akshare.stock_zh_a_new() / stock_zh_a_new_em()",
        source="New-stock snapshots via AKShare",
        files=files,
        frames=frames,
        errors=errors,
        date_range="current list",
        notes="Used as a proxy for recent listings when full listing-date history is unavailable.",
    )


def probe_market_daily(ctx: dict[str, object]) -> ProbeResult:
    ak = ctx["ak"]
    start = ctx["start"]
    end = ctx["end"]
    force = bool(ctx["force"])
    files: list[str] = []
    frames: list[pd.DataFrame] = []
    errors: list[str] = []
    for code in ctx["market_codes"]:
        path = RAW_ROOT / "market_daily" / f"code={code}" / f"daily_{_compact(start)}_{_compact(end)}.parquet"
        try:
            frame, _cached = _cached_or_fetch(
                path,
                force=force,
                fetch=lambda code=code: _fetch_market_daily(ak, code, start, end),
            )
            files.append(_rel(path))
            if not frame.empty:
                tmp = frame.copy()
                tmp["_probe_code"] = code
                frames.append(tmp)
        except Exception as exc:
            errors.append(f"{code}: {_short_error(exc)}")
    return _combine_result(
        name="market_daily_sample",
        priority="P0",
        interface="akshare.stock_zh_a_hist, fallback stock_zh_a_hist_tx, fallback stock_zh_a_daily",
        source="Eastmoney/Tencent/Sina historical A-share daily bars via AKShare",
        files=files,
        frames=frames,
        errors=errors,
        date_range=f"{start.isoformat()} to {end.isoformat()}",
        notes="Availability probe over --market-codes; not a full-universe download.",
    )


def _fetch_market_daily(ak: object, code: str, start: date, end: date) -> pd.DataFrame:
    errors: list[str] = []
    compact_start = _compact(start)
    compact_end = _compact(end)
    prefixed = _exchange_prefixed_code(code)
    try:
        frame = ak.stock_zh_a_hist(
            symbol=code,
            period="daily",
            start_date=compact_start,
            end_date=compact_end,
            adjust="",
        )
        frame = frame.copy()
        frame["_probe_provider"] = "eastmoney_stock_zh_a_hist"
        return frame
    except Exception as exc:
        errors.append(f"eastmoney: {_short_error(exc)}")
    try:
        frame = ak.stock_zh_a_hist_tx(symbol=prefixed, start_date=compact_start, end_date=compact_end, adjust="")
        frame = frame.copy()
        frame["_probe_provider"] = "tencent_stock_zh_a_hist_tx"
        return frame
    except Exception as exc:
        errors.append(f"tencent: {_short_error(exc)}")
    try:
        frame = ak.stock_zh_a_daily(symbol=prefixed, start_date=compact_start, end_date=compact_end, adjust="")
        frame = frame.copy()
        frame["_probe_provider"] = "sina_stock_zh_a_daily"
        return frame
    except Exception as exc:
        errors.append(f"sina: {_short_error(exc)}")
    raise RuntimeError("; ".join(errors))


def mark_manual_sources(ctx: dict[str, object]) -> list[ProbeResult]:
    start = ctx["start"]
    end = ctx["end"]
    return [
        ProbeResult(
            name="index_rebalance_history",
            priority="P0",
            status="needs_manual",
            interface="CSI historical constituent-change files / manual calendar",
            source="CSI official historical rebalance notices",
            date_range=f"{start.isoformat()} to {end.isoformat()}",
            notes="Current constituents are cached; historical add/delete effective-date windows need a dedicated official-file workflow.",
        ),
        ProbeResult(
            name="holder_reduction_windows",
            priority="P1",
            status="needs_manual",
            interface="Cninfo/shareholder reduction announcements",
            source="Public announcements",
            date_range=f"{start.isoformat()} to {end.isoformat()}",
            notes="Structured plan/implementation/result-window extraction is intentionally deferred from PLAN 00.",
        ),
        ProbeResult(
            name="quant_fund_holdings",
            priority="P1",
            status="phase_later",
            interface="Fund semiannual/annual full holdings",
            source="Fund reports / AKShare fund holding interfaces",
            date_range=f"{start.isoformat()} to {end.isoformat()}",
            notes="Slow semiannual passive anchor; full-position extraction is deferred to a later phase.",
        ),
        ProbeResult(
            name="public_quant_seat_list",
            priority="P0",
            status="needs_manual",
            interface="Manual YAML public quant-seat list",
            source="Public research reports / media lists",
            notes="PLAN 00 caches LHB detail for behavioral screening; curated seat names need versioned manual maintenance.",
        ),
    ]


def _probe_dataframe(
    *,
    name: str,
    priority: str,
    interface: str,
    source: str,
    path: Path,
    force: bool,
    fetch: Callable[[], pd.DataFrame],
    date_range: str,
    notes: str,
) -> ProbeResult:
    try:
        frame, cached = _cached_or_fetch(path, force=force, fetch=fetch)
    except Exception as exc:
        return ProbeResult(
            name=name,
            priority=priority,
            status="failed",
            interface=interface,
            source=source,
            errors=[_short_error(exc)],
            date_range=date_range,
            notes=notes,
        )
    status = "available" if not frame.empty else "failed"
    errors = [] if not frame.empty else ["Returned an empty DataFrame."]
    return ProbeResult(
        name=name,
        priority=priority,
        status=status,
        interface=interface,
        source=source,
        cache_files=[_rel(path)],
        rows=int(len(frame)),
        fields=list(map(str, frame.columns)),
        date_range=_infer_date_range(frame) or date_range,
        cached=cached,
        errors=errors,
        notes=notes,
    )


def _combine_result(
    *,
    name: str,
    priority: str,
    interface: str,
    source: str,
    files: list[str],
    frames: list[pd.DataFrame],
    errors: list[str],
    date_range: str,
    notes: str,
) -> ProbeResult:
    rows = int(sum(len(frame) for frame in frames))
    fields: list[str] = []
    for frame in frames:
        for col in frame.columns:
            text = str(col)
            if text not in fields:
                fields.append(text)
    if rows > 0 and errors:
        status = "available"
        notes = f"{notes} Partial failures: {len(errors)}."
    elif rows > 0:
        status = "available"
    else:
        status = "failed"
    return ProbeResult(
        name=name,
        priority=priority,
        status=status,
        interface=interface,
        source=source,
        cache_files=files,
        rows=rows,
        fields=fields,
        date_range=date_range,
        errors=errors,
        notes=notes,
    )


def _cached_or_fetch(path: Path, *, force: bool, fetch: Callable[[], pd.DataFrame]) -> tuple[pd.DataFrame, bool]:
    _assert_inside_raw(path)
    if path.exists() and not force:
        return _read_frame(path), True
    frame = fetch()
    if not isinstance(frame, pd.DataFrame):
        raise TypeError(f"Expected DataFrame, got {type(frame)!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        frame.to_parquet(path, index=False)
    except Exception:
        csv_path = path.with_suffix(".csv")
        _assert_inside_raw(csv_path)
        frame.to_csv(csv_path, index=False, encoding="utf-8-sig")
        path = csv_path
    return frame, False


def _read_frame(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".parquet":
        return pd.read_parquet(path)
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path)
    raise ValueError(f"Unsupported cache suffix: {path}")


def _load_latest_lhb_detail(ctx: dict[str, object]) -> pd.DataFrame:
    start = ctx["start"]
    end = ctx["end"]
    path = RAW_ROOT / "lhb_detail" / f"lhb_detail_{_compact(start)}_{_compact(end)}.parquet"
    if path.exists():
        return _read_frame(path)
    return pd.DataFrame()


def _write_manifest(results: list[ProbeResult], *, start: date, end: date) -> None:
    MANIFEST_MD.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "python": sys.version.replace("\n", " "),
        "platform": platform.platform(),
        "akshare": _package_version("akshare"),
        "pandas": _package_version("pandas"),
        "pyarrow": _package_version("pyarrow"),
        "date_window": {"start": start.isoformat(), "end": end.isoformat()},
        "results": [result.as_dict() for result in results],
    }
    json_path = MANIFEST_MD.with_suffix(".json")
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# Anchor Data Source Manifest",
        "",
        f"- generated_at: `{payload['generated_at']}`",
        f"- date_window: `{start.isoformat()}` to `{end.isoformat()}`",
        f"- Python: `{payload['python']}`",
        f"- platform: `{payload['platform']}`",
        f"- AKShare: `{payload['akshare']}`",
        f"- pandas: `{payload['pandas']}`",
        f"- pyarrow: `{payload['pyarrow']}`",
        f"- machine_json: `{_rel(json_path)}`",
        "",
        "## Usage Limits",
        "",
        "AKShare and public web data are treated as research-use inputs only. Later evaluation runs must reproduce from cached raw files rather than from live requests.",
        "",
        "## Status Summary",
        "",
        _status_summary_table(results),
        "",
        "## Data Sources",
        "",
    ]
    for result in results:
        lines.extend(_source_section(result))
    MANIFEST_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _status_summary_table(results: list[ProbeResult]) -> str:
    counts: dict[str, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    rows = ["| status | count |", "|---|---:|"]
    for status in ("available", "failed", "needs_manual", "phase_later"):
        rows.append(f"| {status} | {counts.get(status, 0)} |")
    return "\n".join(rows)


def _source_section(result: ProbeResult) -> list[str]:
    lines = [
        f"### {result.name}",
        "",
        f"- status: `{result.status}`",
        f"- priority: `{result.priority}`",
        f"- interface: `{result.interface}`",
        f"- source: `{result.source}`",
        f"- date_range: `{result.date_range or 'n/a'}`",
        f"- rows: `{result.rows}`",
        f"- cached_files: `{len(result.cache_files)}`",
    ]
    if result.cache_files:
        for path in result.cache_files[:20]:
            lines.append(f"  - `{path}`")
        if len(result.cache_files) > 20:
            lines.append(f"  - ... {len(result.cache_files) - 20} more")
    if result.fields:
        preview = ", ".join(f"`{field}`" for field in result.fields[:40])
        if len(result.fields) > 40:
            preview += f", ... {len(result.fields) - 40} more"
        lines.append(f"- fields: {preview}")
    if result.errors:
        lines.append("- errors:")
        for error in result.errors[:10]:
            lines.append(f"  - `{error}`")
        if len(result.errors) > 10:
            lines.append(f"  - ... {len(result.errors) - 10} more")
    if result.notes:
        lines.append(f"- notes: {result.notes}")
    lines.append("")
    return lines


def _ensure_raw_subdirs() -> None:
    for name in (
        "lhb_detail",
        "lhb_stock_detail",
        "margin",
        "repurchase",
        "index_constituents",
        "stock_basic",
        "market_daily",
        "announcements",
    ):
        (RAW_ROOT / name).mkdir(parents=True, exist_ok=True)


def _assert_inside_raw(path: Path) -> None:
    resolved = path.resolve()
    raw = RAW_ROOT.resolve()
    if not (resolved == raw or raw in resolved.parents):
        raise ValueError(f"Refusing to write outside raw root: {resolved}")


def _parse_date(text: str) -> date:
    return datetime.strptime(text.replace("-", ""), "%Y%m%d").date()


def _resolve_date_args(start: str | None, end: str | None, calendar_file: Path) -> tuple[str, str]:
    if start and end:
        return start, end
    if not calendar_file.exists():
        raise SystemExit("--start and --end are required when --calendar-file is missing")
    frame = pd.read_csv(calendar_file, dtype={"date": str})
    if "date" not in frame:
        raise SystemExit(f"calendar file must contain a date column: {calendar_file}")
    dates = pd.to_datetime(frame["date"], errors="coerce").dropna()
    if dates.empty:
        raise SystemExit(f"calendar file has no usable dates: {calendar_file}")
    return start or dates.min().strftime("%Y-%m-%d"), end or dates.max().strftime("%Y-%m-%d")


def _compact(value: date) -> str:
    return value.strftime("%Y%m%d")


def _weekdays(start: date, end: date) -> list[date]:
    out: list[date] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def _last_weekday(value: date) -> date:
    cur = value
    while cur.weekday() >= 5:
        cur -= timedelta(days=1)
    return cur


def _parse_codes(text: str) -> list[str]:
    return [item.strip().zfill(6) for item in text.split(",") if item.strip()]


def _exchange_prefixed_code(code: str) -> str:
    code = code.zfill(6)
    prefix = "sh" if code.startswith(("5", "6", "9")) else "sz"
    return f"{prefix}{code}"


def _normalize_date_value(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return ""
    return parsed.strftime("%Y-%m-%d")


def _infer_date_range(frame: pd.DataFrame) -> str:
    candidates = [col for col in frame.columns if any(token in str(col).lower() for token in ("date", "日期", "时间"))]
    for col in candidates:
        values = pd.to_datetime(frame[col], errors="coerce").dropna()
        if not values.empty:
            return f"{values.min().date().isoformat()} to {values.max().date().isoformat()}"
    return ""


def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT.resolve())).replace("\\", "/")
    except ValueError:
        return str(path.resolve())


def _short_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text[:1000]


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "not installed"


def _configure_console_encoding() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")


if __name__ == "__main__":
    raise SystemExit(main())
