from __future__ import annotations

from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import yaml

from .events import available_dates, normalize_code
from .paths import DEFAULT_DATASET_ROOT, DEFAULT_OUTPUT_ROOT, LOWLAT_ROOT, output_dir


CORE_OUTPUTS = [
    "timestamp_resolution_summary.parquet",
    "lifecycle_conservation.parquet",
    "periodicity.parquet",
    "runs.parquet",
    "run_stats_table.parquet",
    "runs_in_process.parquet",
    "case_events.parquet",
]

DEFAULT_EXPAND_UNIVERSE = LOWLAT_ROOT / "configs" / "expand_universe.yaml"


def discover_sz_candidates(
    date: str,
    *,
    dataset_root: str | Path = DEFAULT_DATASET_ROOT,
    max_codes: int = 50,
    min_order_events: int = 1,
    max_row_groups: int | None = 8,
) -> pd.DataFrame:
    """Rank SZSE 0/3-prefix codes by sampled order-event count for a day."""
    path = Path(dataset_root) / "data" / "parquet_by_day" / date / "order.parquet"
    if not path.exists():
        raise FileNotFoundError(path)
    parquet = pq.ParquetFile(path)
    if max_row_groups is None or int(max_row_groups) <= 0:
        row_groups = list(range(parquet.metadata.num_row_groups))
    else:
        row_groups = list(range(min(int(max_row_groups), parquet.metadata.num_row_groups)))
    table = parquet.read_row_groups(row_groups, columns=["code"])
    codes = pd.Series(_decode_codes(table.column("code").to_pylist()), name="code")
    counts = codes.value_counts().rename_axis("code").reset_index(name="order_events")
    counts["code"] = counts["code"].map(normalize_code)
    counts = counts[counts["code"].str.startswith(("0", "3"))]
    counts = counts[counts["order_events"] >= int(min_order_events)]
    counts = counts.sort_values(["order_events", "code"], ascending=[False, True], kind="mergesort").reset_index(drop=True)
    if max_codes > 0:
        counts = counts.head(int(max_codes)).copy()
    counts.insert(0, "rank", range(1, len(counts) + 1))
    counts["date"] = date
    counts["sampled_row_groups"] = len(row_groups)
    counts["total_row_groups"] = parquet.metadata.num_row_groups
    return counts


def make_batch_manifest(
    *,
    dates: list[str] | None = None,
    codes: list[str] | None = None,
    discover_date: str | None = None,
    dataset_root: str | Path = DEFAULT_DATASET_ROOT,
    output_root: str | Path = DEFAULT_OUTPUT_ROOT,
    max_codes: int = 50,
    min_order_events: int = 1,
    discovery_row_groups: int | None = 8,
    skip_existing: bool = True,
    universe_config: str | Path | None = None,
) -> pd.DataFrame:
    """Create a deterministic code-date evidence task manifest."""
    universe = load_expand_universe(universe_config) if universe_config is not None else None
    chosen_dates = _resolve_dates(dates, dataset_root=dataset_root, universe=universe)
    if universe is not None and not codes:
        stocks = universe["stocks"]
    else:
        chosen_codes = [normalize_code(c) for c in codes] if codes else _discover_codes(
            discover_date or chosen_dates[0],
            dataset_root=dataset_root,
            max_codes=max_codes,
            min_order_events=min_order_events,
            discovery_row_groups=discovery_row_groups,
        )
        stocks = [{"code": code, "tier": "B", "stratum": "", "board": code[:2], "anchor_order_events": 0} for code in chosen_codes]
    rows: list[dict[str, object]] = []
    for stock in stocks:
        code = normalize_code(str(stock["code"]))
        for date in chosen_dates:
            out = output_dir(code, date, output_root=output_root)
            complete = _is_complete(out)
            rows.append(
                {
                    "code": code,
                    "date": date,
                    "tier": str(stock.get("tier", "B")),
                    "stratum": str(stock.get("stratum", "")),
                    "board": str(stock.get("board", code[:2])),
                    "anchor_order_events": int(stock.get("anchor_order_events", 0) or 0),
                    "output_dir": str(out),
                    "already_complete": complete,
                    "run": not complete if skip_existing else True,
                    "elapsed_seconds": 0.0,
                    "status": "done" if complete and skip_existing else "planned",
                    "error": "",
                }
            )
    return pd.DataFrame(rows)


def write_batch_manifest(manifest: pd.DataFrame, output_root: str | Path, *, name: str = "batch_manifest.parquet") -> Path:
    path = Path(output_root) / "batch" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest.to_parquet(path, index=False)
    return path


def update_manifest_status(
    manifest: pd.DataFrame,
    *,
    code: str,
    date: str,
    status: str,
    error: str = "",
    elapsed_seconds: float | None = None,
) -> pd.DataFrame:
    out = manifest.copy()
    mask = (out["code"] == normalize_code(code)) & (out["date"].astype(str) == str(date))
    out.loc[mask, "status"] = status
    out.loc[mask, "error"] = error
    if elapsed_seconds is not None:
        out.loc[mask, "elapsed_seconds"] = float(elapsed_seconds)
    return out


def build_expand_universe(
    *,
    anchor_date: str = "2024-01-02",
    dataset_root: str | Path = DEFAULT_DATASET_ROOT,
    path: str | Path = DEFAULT_EXPAND_UNIVERSE,
    high_n: int = 5,
    mid_n: int = 5,
    low_n: int = 5,
    tier_a_n: int = 3,
    min_low_order_events: int = 20_000,
    discovery_row_groups: int | None = None,
) -> tuple[Path, dict[str, object]]:
    """Programmatically select and persist the 15-stock expand universe."""
    candidates = discover_sz_candidates(
        anchor_date,
        dataset_root=dataset_root,
        max_codes=0,
        min_order_events=1,
        max_row_groups=discovery_row_groups,
    )
    if candidates.empty:
        raise ValueError(f"No SZSE 0/3 candidates discovered for {anchor_date}")
    selected: list[dict[str, object]] = []
    used: set[str] = set()

    preferred_high = candidates[candidates["code"].isin(["000001", "000002"])]
    high_pool = pd.concat([preferred_high, candidates.head(20)], ignore_index=True)
    high_pool = high_pool.drop_duplicates("code", keep="first")
    high = _select_layer(high_pool, high_n, used=used, prefer_codes=["000001", "000002"], stratum="high")
    selected.extend(high)
    used.update(str(x["code"]) for x in high)

    ranks = candidates["rank"].astype(float)
    pct = ranks / float(len(candidates))
    mid_pool = candidates[(pct >= 0.40) & (pct <= 0.60)].copy()
    mid_pool["distance_to_mid"] = (pct.loc[mid_pool.index] - 0.50).abs()
    mid_pool = mid_pool.sort_values(["distance_to_mid", "rank"], kind="mergesort")
    mid = _select_layer(mid_pool, mid_n, used=used, stratum="medium")
    selected.extend(mid)
    used.update(str(x["code"]) for x in mid)

    low_pool = candidates[candidates["order_events"] >= int(min_low_order_events)].copy()
    low_pool = low_pool.sort_values(["order_events", "rank"], ascending=[True, False], kind="mergesort")
    low = _select_layer(low_pool, low_n, used=used, stratum="low")
    selected.extend(low)

    selected = _assign_tiers(selected, tier_a_n=tier_a_n)
    dates = _select_expand_dates(dataset_root=dataset_root)
    payload: dict[str, object] = {
        "anchor_date": anchor_date,
        "dates": dates,
        "selection_method": {
            "candidate_source": "batch.discover_sz_candidates",
            "anchor_sort": "order_events descending",
            "high": "000001/000002 are forced in when present to preserve already-run samples; remaining names come from the top 20 by anchor-day order events",
            "medium": "40%-60% rank quantile, nearest to median rank",
            "low": f"nearest above order_events >= {int(min_low_order_events)}",
            "board_constraint": "at least one 30-prefix code per stratum when available",
            "discovery_row_groups": discovery_row_groups or 0,
        },
        "stocks": selected,
    }
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return out, payload


def load_expand_universe(path: str | Path | None = None) -> dict[str, object]:
    config_path = Path(path) if path is not None else DEFAULT_EXPAND_UNIVERSE
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "stocks" not in data:
        raise ValueError(f"Invalid expand universe config: {config_path}")
    stocks = []
    for stock in data.get("stocks", []):
        if not isinstance(stock, dict) or "code" not in stock:
            continue
        item = dict(stock)
        item["code"] = normalize_code(str(item["code"]))
        item.setdefault("board", item["code"][:2])
        item.setdefault("tier", "B")
        item.setdefault("stratum", "")
        stocks.append(item)
    data["stocks"] = stocks
    return data


def _resolve_dates(
    dates: list[str] | None,
    *,
    dataset_root: str | Path,
    universe: dict[str, object] | None = None,
) -> list[str]:
    if dates:
        return [str(d) for d in dates]
    if universe is not None and universe.get("dates"):
        return [str(d) for d in universe["dates"]]
    found = available_dates(dataset_root=dataset_root)
    if not found:
        raise ValueError("No dates supplied and no dates.tsv found in dataset manifests")
    return [found[0]]


def _discover_codes(
    date: str,
    *,
    dataset_root: str | Path,
    max_codes: int,
    min_order_events: int,
    discovery_row_groups: int | None,
) -> list[str]:
    candidates = discover_sz_candidates(
        date,
        dataset_root=dataset_root,
        max_codes=max_codes,
        min_order_events=min_order_events,
        max_row_groups=discovery_row_groups,
    )
    return candidates["code"].tolist()


def _is_complete(day_dir: Path) -> bool:
    return all((day_dir / item).exists() for item in CORE_OUTPUTS)


def _select_layer(
    pool: pd.DataFrame,
    n: int,
    *,
    used: set[str],
    stratum: str,
    prefer_codes: list[str] | None = None,
) -> list[dict[str, object]]:
    available = pool.copy()
    available["code"] = available["code"].map(normalize_code)
    available = available[~available["code"].isin(used)]
    rows: list[pd.Series] = []
    for code in prefer_codes or []:
        hit = available[available["code"] == normalize_code(code)]
        if not hit.empty and len(rows) < n:
            rows.append(hit.iloc[0])
            available = available[available["code"] != normalize_code(code)]
    for _, row in available.iterrows():
        if len(rows) >= n:
            break
        rows.append(row)
    if rows and not any(str(row["code"]).startswith("30") for row in rows):
        thirty = available[available["code"].str.startswith("30")]
        if not thirty.empty:
            replacement = thirty.iloc[0]
            replace_idx = next((i for i in range(len(rows) - 1, -1, -1) if not str(rows[i]["code"]).startswith("30")), len(rows) - 1)
            rows[replace_idx] = replacement
    return [_stock_record(row, stratum=stratum) for row in rows[:n]]


def _stock_record(row: pd.Series, *, stratum: str) -> dict[str, object]:
    code = normalize_code(str(row["code"]))
    return {
        "code": code,
        "tier": "B",
        "stratum": stratum,
        "board": code[:2],
        "rank": int(row.get("rank", 0)),
        "anchor_order_events": int(row.get("order_events", 0)),
        "anchor_date": str(row.get("date", "")),
        "sampled_row_groups": int(row.get("sampled_row_groups", 0)),
        "total_row_groups": int(row.get("total_row_groups", 0)),
    }


def _assign_tiers(stocks: list[dict[str, object]], *, tier_a_n: int) -> list[dict[str, object]]:
    out = [dict(stock) for stock in stocks]
    high = [stock for stock in out if stock.get("stratum") == "high"]
    preferred = [stock for stock in high if str(stock.get("code")) in {"000001", "000002"}]
    rest = [stock for stock in high if str(stock.get("code")) not in {"000001", "000002"}]
    rest = sorted(rest, key=lambda x: (-int(x.get("anchor_order_events", 0)), str(x.get("code", ""))))
    tier_a = {str(stock["code"]) for stock in (preferred + rest)[: int(tier_a_n)]}
    for stock in out:
        stock["tier"] = "A" if str(stock["code"]) in tier_a else "B"
    return out


def _select_expand_dates(*, dataset_root: str | Path) -> list[str]:
    found = available_dates(dataset_root=dataset_root)
    keep = [d for d in ["2024-01-02", "2024-01-03", "2024-01-04"] if d in found]
    for target in ["2024-06-03", "2025-01-02"]:
        nearest = _nearest_date(found, target, excluded=set(keep))
        if nearest:
            keep.append(nearest)
    return keep[:5]


def _nearest_date(dates: list[str], target: str, *, excluded: set[str]) -> str | None:
    target_ts = pd.Timestamp(target)
    candidates = [d for d in dates if d not in excluded]
    if not candidates:
        return None
    return min(candidates, key=lambda d: abs((pd.Timestamp(d) - target_ts).days))


def _decode_codes(values: list[object]) -> list[str]:
    decoded: list[str] = []
    for value in values:
        if isinstance(value, bytes):
            decoded.append(value.decode("ascii"))
        else:
            decoded.append(str(value))
    return decoded
