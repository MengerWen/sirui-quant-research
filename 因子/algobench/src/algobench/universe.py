from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import pandas as pd
import yaml

from .paths import (
    anchor_stock_static_path,
    anchors_raw_path,
    calendar_wide_path,
    event_calendar_path,
    resolve_path,
    universe_wide_path,
)


@dataclass(frozen=True)
class WideManifestResult:
    universe: pd.DataFrame
    calendar: pd.DataFrame
    universe_path: Path
    calendar_path: Path
    manifest_path: Path
    warnings: tuple[str, ...]


ATTENTION_UNIVERSE_COLUMNS = [
    "code",
    "date",
    "exchange",
    "board_type",
    "listed_date",
    "de_listed_date",
    "listing_age_days",
    "is_st",
    "is_new_listing_60d",
    "has_l2",
]


def build_attention_universe(
    *,
    instruments: pd.DataFrame,
    l2_availability: pd.DataFrame,
    st_status: pd.DataFrame,
) -> pd.DataFrame:
    """Return one PIT row per eligible SZSE common-share code/date."""
    instrument_columns = {
        "code",
        "exchange",
        "security_type",
        "board_type",
        "listed_date",
        "de_listed_date",
    }
    l2_columns = {"code", "date"}
    missing_instruments = sorted(instrument_columns.difference(instruments.columns))
    missing_l2 = sorted(l2_columns.difference(l2_availability.columns))
    if missing_instruments:
        raise ValueError(f"instruments missing columns: {missing_instruments}")
    if missing_l2:
        raise ValueError(f"l2_availability missing columns: {missing_l2}")

    inst = instruments[list(instrument_columns)].copy()
    inst["code"] = inst["code"].map(_norm_code)
    inst["listed_date"] = inst["listed_date"].map(_norm_date)
    inst["de_listed_date"] = inst["de_listed_date"].map(_norm_date)
    inst = inst[
        inst["exchange"].astype(str).eq("XSHE")
        & inst["security_type"].astype(str).eq("CS")
        & inst["code"].str.match(r"^(0|3)\d{5}$", na=False)
    ].copy()
    inst = inst.sort_values(["code", "listed_date", "de_listed_date"]).drop_duplicates("code", keep="last")

    keys = l2_availability[["code", "date"]].copy()
    keys["code"] = keys["code"].map(_norm_code)
    keys["date"] = keys["date"].map(_norm_date)
    keys = keys[keys["code"].ne("") & keys["date"].ne("")].drop_duplicates(["code", "date"])
    out = keys.merge(inst, on="code", how="inner", validate="many_to_one")

    signal_dates = pd.to_datetime(out["date"], errors="coerce")
    listed_dates = pd.to_datetime(out["listed_date"], errors="coerce")
    delisted_dates = pd.to_datetime(out["de_listed_date"], errors="coerce")
    listed_valid = listed_dates.notna() & signal_dates.ge(listed_dates)
    delisted_valid = delisted_dates.isna() | signal_dates.le(delisted_dates)
    out = out[listed_valid & delisted_valid].copy()
    signal_dates = pd.to_datetime(out["date"], errors="coerce")
    listed_dates = pd.to_datetime(out["listed_date"], errors="coerce")
    out["listing_age_days"] = (signal_dates - listed_dates).dt.days.astype("Int64")

    if st_status is not None and not st_status.empty:
        st_columns = {"code", "date", "is_st"}
        missing_st = sorted(st_columns.difference(st_status.columns))
        if missing_st:
            raise ValueError(f"st_status missing columns: {missing_st}")
        st = st_status[["code", "date", "is_st"]].copy()
        st["code"] = st["code"].map(_norm_code)
        st["date"] = st["date"].map(_norm_date)
        st["is_st"] = st["is_st"].astype("boolean")
        st = st.drop_duplicates(["code", "date"], keep="last")
        out = out.merge(st, on=["code", "date"], how="left", validate="one_to_one")
    else:
        out["is_st"] = pd.Series(pd.NA, index=out.index, dtype="boolean")

    out["is_st"] = out["is_st"].astype("boolean")
    out["is_new_listing_60d"] = out["listing_age_days"].lt(60).astype("boolean")
    out["has_l2"] = True
    return out[ATTENTION_UNIVERSE_COLUMNS].sort_values(["date", "code"]).reset_index(drop=True)


def load_universe_file(path: str | Path, *, base: str | Path) -> list[dict[str, str]]:
    csv_path = _require_csv(path, base=base, column="code")
    frame = pd.read_csv(csv_path, dtype={"code": str})
    codes = [_norm_code(value) for value in frame["code"]]
    codes = [code for code in codes if code]
    if not codes:
        raise ValueError(f"universe file has no usable code values: {csv_path}")
    return [{"code": code} for code in dict.fromkeys(codes)]


def load_calendar_file(path: str | Path, *, base: str | Path) -> list[str]:
    csv_path = _require_csv(path, base=base, column="date")
    frame = pd.read_csv(csv_path, dtype={"date": str})
    dates = [_norm_date(value) for value in frame["date"]]
    dates = [day for day in dates if day]
    if not dates:
        raise ValueError(f"calendar file has no usable date values: {csv_path}")
    return sorted(dict.fromkeys(dates))


def build_wide_manifests(
    *,
    output_root: str | Path,
    universe_file: str | Path | None = None,
    calendar_file: str | Path | None = None,
    static: pd.DataFrame | None = None,
    event_calendar: Path | None = None,
    min_listing_age_days: int = 60,
    event_window_days: int = 10,
    baseline_days_per_month: int = 5,
) -> WideManifestResult:
    output_root = Path(output_root)
    raw_root = anchors_raw_path(output_root)
    universe_path = Path(universe_file) if universe_file else universe_wide_path(output_root)
    calendar_path = Path(calendar_file) if calendar_file else calendar_wide_path(output_root)
    if not universe_path.is_absolute():
        universe_path = resolve_path(universe_path)
    if not calendar_path.is_absolute():
        calendar_path = resolve_path(calendar_path)
    warnings: list[str] = []

    static_frame = static.copy() if static is not None else _load_static(output_root)
    trading_dates = discover_trading_dates(raw_root)
    if not trading_dates:
        trading_dates = _dates_from_existing_static(static_frame)
        warnings.append("trading calendar fell back to existing anchor static effective dates.")
    if not trading_dates:
        raise ValueError("cannot build calendar_wide: no cached trading dates found")

    events_path = event_calendar or event_calendar_path(output_root)
    events = _load_event_specs(events_path)
    trading_dates, expanded = _ensure_event_date_coverage(trading_dates, events)
    if expanded:
        warnings.append("trading calendar extended with business-day fallback to cover enabled event windows.")
    max_date = max(trading_dates)
    universe = build_universe_from_static(static_frame, as_of=max_date, min_listing_age_days=min_listing_age_days)
    calendar = build_calendar_from_events(
        trading_dates,
        events,
        event_window_days=event_window_days,
        baseline_days_per_month=baseline_days_per_month,
    )

    universe_path.parent.mkdir(parents=True, exist_ok=True)
    calendar_path.parent.mkdir(parents=True, exist_ok=True)
    universe.to_csv(universe_path, index=False)
    calendar.to_csv(calendar_path, index=False)
    manifest_path = calendar_path.parent / "wide_manifest.md"
    _write_manifest(
        manifest_path,
        universe=universe,
        calendar=calendar,
        events_path=events_path,
        trading_dates=trading_dates,
        warnings=warnings,
    )
    return WideManifestResult(universe, calendar, universe_path, calendar_path, manifest_path, tuple(warnings))


def build_universe_from_static(static: pd.DataFrame, *, as_of: str, min_listing_age_days: int = 60) -> pd.DataFrame:
    if static is None or static.empty:
        raise ValueError("cannot build universe_wide: stock static table is empty")
    frame = static.copy()
    if "code" not in frame:
        raise ValueError("cannot build universe_wide: stock static table missing code")
    frame["code"] = frame["code"].map(_norm_code)
    frame = frame[frame["code"].str.startswith(("0", "3"), na=False)].copy()
    if "is_st" in frame:
        frame = frame[pd.to_numeric(frame["is_st"], errors="coerce").fillna(0).eq(0)]
    if "list_date" in frame:
        as_of_ts = pd.Timestamp(as_of)
        listed = pd.to_datetime(frame["list_date"], errors="coerce")
        age = (as_of_ts - listed).dt.days
        frame = frame[listed.isna() | age.ge(int(min_listing_age_days))].copy()
    codes = sorted(dict.fromkeys(code for code in frame["code"] if code))
    if not codes:
        raise ValueError("cannot build universe_wide: filters removed all stocks")
    return pd.DataFrame({"code": codes})


def build_calendar_from_events(
    trading_dates: Iterable[str],
    events: Iterable[dict[str, object]],
    *,
    event_window_days: int = 10,
    baseline_days_per_month: int = 5,
) -> pd.DataFrame:
    dates = sorted(dict.fromkeys(_norm_date(day) for day in trading_dates if _norm_date(day)))
    if not dates:
        raise ValueError("cannot build calendar_wide: trading_dates is empty")
    selected: set[str] = set()
    per_month = max(1, int(baseline_days_per_month))
    month_groups: dict[str, list[str]] = {}
    for day in dates:
        month_groups.setdefault(day[:7], []).append(day)
    for days in month_groups.values():
        if len(days) <= per_month:
            selected.update(days)
        else:
            positions = pd.Series(range(len(days))).quantile([i / max(per_month - 1, 1) for i in range(per_month)]).round().astype(int)
            selected.update(days[int(pos)] for pos in positions)
    for event in events:
        if not bool(event.get("enabled", True)) or bool(event.get("needs_manual", False)):
            continue
        event_date = _norm_date(event.get("date") or event.get("window_start"))
        if not event_date:
            continue
        selected.update(trading_window(dates, event_date, int(event.get("window_days", event_window_days) or event_window_days)))
    if not selected:
        raise ValueError("cannot build calendar_wide: no baseline or event dates selected")
    return pd.DataFrame({"date": sorted(selected)})


def trading_window(trading_dates: Iterable[str], event_date: str, window_days: int) -> list[str]:
    dates = sorted(dict.fromkeys(_norm_date(day) for day in trading_dates if _norm_date(day)))
    event_ts = pd.Timestamp(event_date)
    if not dates:
        return []
    ts = pd.to_datetime(pd.Series(dates), errors="coerce")
    after = ts[ts.ge(event_ts)]
    if after.empty:
        center = len(dates) - 1
    else:
        center = int(after.index[0])
    left = max(0, center - int(window_days))
    right = min(len(dates), center + int(window_days) + 1)
    return dates[left:right]


def discover_trading_dates(raw_root: str | Path) -> list[str]:
    raw = Path(raw_root)
    values: set[str] = set()
    for path in (raw / "market_daily").glob("code=*/*.parquet"):
        frame = pd.read_parquet(path)
        date_col = _first_existing(frame, ["date", "日期"])
        if date_col:
            values.update(_norm_date(value) for value in frame[date_col])
    for path in (raw / "margin").glob("*/*.parquet"):
        day = ""
        if path.stem.startswith("date="):
            day = _norm_date(path.stem.split("=", 1)[1])
        if day:
            values.add(day)
    return sorted(day for day in values if day)


def _ensure_event_date_coverage(trading_dates: list[str], events: list[dict[str, object]]) -> tuple[list[str], bool]:
    event_dates = []
    max_window = 0
    for event in events:
        if not bool(event.get("enabled", True)) or bool(event.get("needs_manual", False)):
            continue
        day = _norm_date(event.get("date") or event.get("window_start"))
        if day:
            event_dates.append(day)
            max_window = max(max_window, int(event.get("window_days", 10) or 10))
    if not event_dates:
        return trading_dates, False
    current = sorted(dict.fromkeys(trading_dates))
    min_needed = (pd.Timestamp(min(event_dates)) - pd.offsets.BDay(max_window + 5)).strftime("%Y-%m-%d")
    max_needed = (pd.Timestamp(max(event_dates)) + pd.offsets.BDay(max_window + 5)).strftime("%Y-%m-%d")
    has_coverage = current and min(current) <= min_needed and max(current) >= max_needed
    if has_coverage:
        return current, False
    fallback = pd.bdate_range(min_needed, max_needed).strftime("%Y-%m-%d").tolist()
    return sorted(dict.fromkeys([*current, *fallback])), True


def _require_csv(path: str | Path, *, base: str | Path, column: str) -> Path:
    resolved = resolve_path(path, base=base)
    if not resolved.exists():
        raise FileNotFoundError(f"required manifest file is missing: {resolved}")
    frame = pd.read_csv(resolved, nrows=1)
    if column not in frame.columns:
        raise ValueError(f"manifest {resolved} must contain column {column!r}")
    return resolved


def _load_static(output_root: Path) -> pd.DataFrame:
    path = anchor_stock_static_path(output_root)
    return pd.read_parquet(path) if path.exists() else pd.DataFrame()


def _dates_from_existing_static(static: pd.DataFrame) -> list[str]:
    values: set[str] = set()
    for col in ["effective_start", "effective_end"]:
        if col in static:
            values.update(_norm_date(value) for value in static[col])
    return sorted(day for day in values if day)


def _load_event_specs(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    events = payload.get("events", []) if isinstance(payload, dict) else []
    return [dict(item) for item in events if isinstance(item, dict)]


def _write_manifest(
    path: Path,
    *,
    universe: pd.DataFrame,
    calendar: pd.DataFrame,
    events_path: Path,
    trading_dates: list[str],
    warnings: list[str],
) -> None:
    lines = [
        "# Wide Universe Manifest",
        "",
        f"- generated_at: `{pd.Timestamp.now().isoformat(timespec='seconds')}`",
        f"- universe_rows: `{len(universe)}`",
        f"- calendar_rows: `{len(calendar)}`",
        f"- calendar_min: `{calendar['date'].min() if not calendar.empty else ''}`",
        f"- calendar_max: `{calendar['date'].max() if not calendar.empty else ''}`",
        f"- trading_date_source: `cached market_daily/margin ({len(trading_dates)} dates)`",
        f"- event_calendar: `{events_path}`",
        "",
        "## Warnings",
        "",
    ]
    lines.extend(f"- {item}" for item in warnings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _first_existing(frame: pd.DataFrame, names: list[str]) -> str:
    for name in names:
        if name in frame.columns:
            return name
    return ""


def _norm_code(value: object) -> str:
    if value is None or pd.isna(value):
        return ""
    text = str(value).strip()
    for prefix in ("sh", "sz", "bj", "SH", "SZ", "BJ"):
        if text.startswith(prefix):
            text = text[2:]
    text = "".join(ch for ch in text if ch.isdigit())
    return text.zfill(6) if text else ""


def _norm_date(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        parsed = pd.to_datetime(str(value).replace("-", ""), format="%Y%m%d", errors="coerce")
    return "" if pd.isna(parsed) else parsed.strftime("%Y-%m-%d")
