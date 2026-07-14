from __future__ import annotations

from pathlib import Path

import pandas as pd


BOOK_COLS = [
    "b1",
    "b1_v",
    "a1",
    "a1_v",
    "b2",
    "b2_v",
    "a2",
    "a2_v",
    "b3",
    "b3_v",
    "a3",
    "a3_v",
    "b4",
    "b4_v",
    "a4",
    "a4_v",
    "b5",
    "b5_v",
    "a5",
    "a5_v",
]


def discover_dates(snapshot_root: Path, code: str) -> list[str]:
    code_dir = snapshot_root / f"code={code}"
    if not code_dir.exists():
        return []
    dates: set[str] = set()
    for path in code_dir.glob("**/date=*/snapshots.parquet"):
        for part in path.parts:
            if part.startswith("date="):
                dates.add(part.split("=", 1)[1])
    return sorted(dates)


def find_snapshot_path(snapshot_root: Path, code: str, date: str) -> Path | None:
    code_dir = snapshot_root / f"code={code}"
    if not code_dir.exists():
        return None
    matches = sorted(code_dir.glob(f"**/date={date}/snapshots.parquet"))
    return matches[0] if matches else None


def load_snapshots(
    snapshot_root: Path,
    universe: list[str],
    dates: list[str],
    *,
    price_scale: int,
    session: dict[str, list[str]],
) -> tuple[pd.DataFrame, list[dict[str, str]]]:
    frames: list[pd.DataFrame] = []
    issues: list[dict[str, str]] = []
    for code in universe:
        code_dates = dates or discover_dates(snapshot_root, code)
        for day in code_dates:
            path = find_snapshot_path(snapshot_root, code, day)
            if path is None:
                issues.append({"code": code, "date": day, "issue": "missing_snapshot"})
                continue
            df = pd.read_parquet(path)
            df = normalize_snapshot(df, code=code, date=day, price_scale=price_scale, session=session)
            if df.empty:
                issues.append({"code": code, "date": day, "issue": "no_valid_cont_rows"})
                continue
            frames.append(df)
    if not frames:
        raise FileNotFoundError("no usable snapshot parquet files found")
    out = pd.concat(frames, ignore_index=True)
    out = out.sort_values(["code", "dt"], kind="mergesort").reset_index(drop=True)
    return out, issues


def normalize_snapshot(
    df: pd.DataFrame,
    *,
    code: str,
    date: str,
    price_scale: int,
    session: dict[str, list[str]],
) -> pd.DataFrame:
    required = {"code", "dt", "phase", "b1", "b1_v", "a1", "a1_v"}
    missing = required.difference(df.columns)
    if missing:
        raise ValueError(f"snapshot {code} {date} missing columns: {sorted(missing)}")
    out = df.copy()
    out["code"] = out["code"].astype(str).str.zfill(6)
    out["dt"] = pd.to_datetime(out["dt"])
    out["date"] = out["dt"].dt.strftime("%Y-%m-%d")
    out = out[out["code"].eq(code)]
    out = out[out["phase"].eq("cont")]
    out = _filter_session(out, session)
    out = out[(out["b1"] > 0) & (out["a1"] > 0) & (out["b1_v"] > 0) & (out["a1_v"] > 0)]
    for col in BOOK_COLS:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    out["mid_price"] = (out["b1"].astype(float) + out["a1"].astype(float)) / 2.0 / price_scale
    out["micro_price"] = (
        out["a1"].astype(float) * out["b1_v"].astype(float)
        + out["b1"].astype(float) * out["a1_v"].astype(float)
    ) / (out["b1_v"].astype(float) + out["a1_v"].astype(float)) / price_scale
    out = out[out["mid_price"].gt(0) & out["micro_price"].gt(0)]
    return out.sort_values(["code", "dt"], kind="mergesort").reset_index(drop=True)


def _filter_session(df: pd.DataFrame, session: dict[str, list[str]]) -> pd.DataFrame:
    t = df["dt"].dt.strftime("%H:%M")
    am_start, am_end = session.get("am", ["09:30", "11:30"])
    pm_start, pm_end = session.get("pm", ["13:00", "14:57"])
    keep = ((t >= am_start) & (t <= am_end)) | ((t >= pm_start) & (t < pm_end))
    return df[keep].copy()
