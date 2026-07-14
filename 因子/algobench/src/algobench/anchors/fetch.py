from __future__ import annotations

from dataclasses import dataclass
import subprocess
import sys
from pathlib import Path
from typing import Callable

import pandas as pd
import numpy as np

from ..config import BenchConfig
from ..paths import ALGOBENCH_ROOT, anchor_manifest_path, anchors_raw_path


def fetch_anchor_sources(cfg: BenchConfig, *, force: bool = False) -> Path:
    """Run the PLAN 00 raw-cache probe script as the network-facing fetch step."""
    script = ALGOBENCH_ROOT / "scripts" / "probe_anchor_sources.py"
    if not script.exists():
        raise FileNotFoundError(script)
    dates = sorted(str(day) for day in cfg.dates)
    if not dates:
        raise ValueError("config universe.dates is empty")
    cmd = [sys.executable, str(script), "--start", dates[0], "--end", dates[-1]]
    if force:
        cmd.append("--force")
    subprocess.run(cmd, cwd=ALGOBENCH_ROOT, check=True)
    if str(cfg.raw.get("universe", {}).get("source", "")).startswith("manifest"):
        fetch_wide_market_daily(cfg, force=force)
    return anchor_manifest_path(cfg.output_root)


@dataclass(frozen=True)
class MarketFetchResult:
    manifest_path: Path
    rows: int
    cached: int
    fetched: int
    failed: int
    warnings: tuple[str, ...]


HistFetcher = Callable[[str, str, str], pd.DataFrame]
CapFetcher = Callable[[], pd.DataFrame]


def fetch_wide_market_daily(
    cfg: BenchConfig,
    *,
    force: bool = False,
    codes: list[str] | None = None,
    hist_fetcher: HistFetcher | None = None,
    cap_fetcher: CapFetcher | None = None,
) -> MarketFetchResult:
    dates = sorted(str(day) for day in cfg.dates)
    if not dates:
        raise ValueError("config universe.dates is empty")
    start, end = dates[0], dates[-1]
    codes_to_fetch = [_norm_code(code) for code in (codes or [item["code"] for item in cfg.stocks])]
    codes_to_fetch = [code for code in dict.fromkeys(codes_to_fetch) if code]
    if not codes_to_fetch:
        raise ValueError("config universe.stocks is empty")
    hist_fetcher = hist_fetcher or _default_hist_fetcher
    cap_fetcher = cap_fetcher or _default_cap_fetcher
    cap_map, cap_warning = _market_cap_map(cap_fetcher)
    raw_root = anchors_raw_path(cfg.output_root)
    rows = 0
    cached = 0
    fetched = 0
    failed = 0
    errors: list[str] = []
    for code in codes_to_fetch:
        path = raw_root / "market_daily" / f"code={code}" / f"daily_{start.replace('-', '')}_{end.replace('-', '')}.parquet"
        if path.exists() and not force:
            cached += 1
            try:
                rows += len(pd.read_parquet(path))
            except Exception:
                pass
            continue
        try:
            frame = hist_fetcher(code, start, end)
            normalized = normalize_market_daily(frame, code=code, market_cap=cap_map.get(code, pd.NA))
            path.parent.mkdir(parents=True, exist_ok=True)
            normalized.to_parquet(path, index=False)
            rows += len(normalized)
            fetched += 1
        except Exception as exc:
            failed += 1
            errors.append(f"{code}: {type(exc).__name__}: {exc}")
    manifest = raw_root.parent / "market_fetch_manifest.md"
    warnings = [cap_warning] if cap_warning else []
    warnings.extend(errors[:50])
    _write_market_manifest(
        manifest,
        start=start,
        end=end,
        codes=len(codes_to_fetch),
        rows=rows,
        cached=cached,
        fetched=fetched,
        failed=failed,
        warnings=warnings,
    )
    return MarketFetchResult(manifest, rows, cached, fetched, failed, tuple(warnings))


def normalize_market_daily(frame: pd.DataFrame, *, code: str, market_cap: object = pd.NA) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["code", "date", "market_amount", "market_close", "market_turnover", "market_intraday_vol", "market_cap"])
    date_col = _first_col(frame, ["date", "日期"])
    close_col = _first_col(frame, ["close", "收盘", "收盘价"])
    high_col = _first_col(frame, ["high", "最高", "最高价"])
    low_col = _first_col(frame, ["low", "最低", "最低价"])
    amount_col = _first_col(frame, ["amount", "成交额", "market_amount"])
    turnover_col = _first_col(frame, ["turnover", "换手率", "market_turnover"], required=False)
    high = pd.to_numeric(frame[high_col], errors="coerce")
    low = pd.to_numeric(frame[low_col], errors="coerce")
    out = pd.DataFrame(
        {
            "code": _norm_code(code),
            "date": pd.to_datetime(frame[date_col], errors="coerce").dt.strftime("%Y-%m-%d"),
            "market_amount": pd.to_numeric(frame[amount_col], errors="coerce"),
            "market_close": pd.to_numeric(frame[close_col], errors="coerce"),
            "market_turnover": pd.to_numeric(frame[turnover_col], errors="coerce") if turnover_col else pd.NA,
            "market_intraday_vol": pd.Series(pd.NA, index=frame.index, dtype="Float64"),
            "market_cap": market_cap,
        }
    )
    out["market_intraday_vol"] = pd.Series((high / low).where(low.gt(0))).map(lambda value: pd.NA if pd.isna(value) else float(np.log(value)))
    return out.dropna(subset=["date"]).reset_index(drop=True)


def _default_hist_fetcher(code: str, start: str, end: str) -> pd.DataFrame:
    import akshare as ak

    return ak.stock_zh_a_hist(symbol=code, period="daily", start_date=start.replace("-", ""), end_date=end.replace("-", ""), adjust="")


def _default_cap_fetcher() -> pd.DataFrame:
    import akshare as ak

    return ak.stock_zh_a_spot_em()


def _market_cap_map(fetcher: CapFetcher) -> tuple[dict[str, object], str]:
    try:
        frame = fetcher()
    except Exception as exc:
        return {}, f"market_cap unavailable: {type(exc).__name__}: {exc}"
    if frame is None or frame.empty:
        return {}, "market_cap unavailable: empty snapshot"
    code_col = _first_col(frame, ["代码", "code", "股票代码"], required=False)
    cap_col = _first_col(frame, ["流通市值", "总市值", "market_cap"], required=False)
    if not code_col or not cap_col:
        return {}, "market_cap unavailable: snapshot missing code/cap columns"
    codes = frame[code_col].map(_norm_code)
    caps = pd.to_numeric(frame[cap_col], errors="coerce")
    return dict(zip(codes, caps)), ""


def _write_market_manifest(path: Path, *, start: str, end: str, codes: int, rows: int, cached: int, fetched: int, failed: int, warnings: list[str]) -> None:
    lines = [
        "# Wide Market Daily Fetch Manifest",
        "",
        f"- start: `{start}`",
        f"- end: `{end}`",
        f"- codes: `{codes}`",
        f"- rows: `{rows}`",
        f"- cached_files: `{cached}`",
        f"- fetched_files: `{fetched}`",
        f"- failed_codes: `{failed}`",
        "",
        "## Warnings",
        "",
    ]
    lines.extend(f"- {item}" for item in warnings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _first_col(frame: pd.DataFrame, names: list[str], *, required: bool = True) -> str:
    for name in names:
        if name in frame.columns:
            return name
    if required:
        raise KeyError(f"none of columns found: {names}")
    return ""


def _norm_code(value: object) -> str:
    text = "".join(ch for ch in str(value).strip() if ch.isdigit())
    return text.zfill(6) if text else ""
