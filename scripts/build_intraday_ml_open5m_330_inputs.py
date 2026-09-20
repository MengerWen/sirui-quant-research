"""Audit the three sealed sources and localize the study panel into /tmp.

The command is read-only over the upstream results: it inventories every file,
resolves the frozen 330-column plan, and publishes one closed day at a time
into the hot cache behind a completion marker.
"""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "因子/algobench/src"))

from algobench.ml.contracts import canonical_json_bytes  # noqa: E402
from algobench.ml.open5m_330_contract import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
)
from algobench.ml.open5m_330_data import (  # noqa: E402
    materialize_day,
    read_source_day,
    source_paths_for_date,
    build_input_manifest,
)


def _read_trading_days(path: Path) -> list[date]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    days = payload["trading_days"] if isinstance(payload, dict) else payload
    return [date.fromisoformat(str(item)) for item in days]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument(
        "--trading-days", type=Path, required=True,
        help="JSON list (or {'trading_days': [...]}) of the study's trading days",
    )
    parser.add_argument("--out", type=Path, required=True, help="manifest output root")
    parser.add_argument("--hot-root", type=Path, default=None)
    parser.add_argument("--materialize", action="store_true")
    args = parser.parse_args(argv)

    contract = load_open5m_330_contract(args.config)
    trading_days = _read_trading_days(args.trading_days)
    expected = contract.dates.full_sample_trading_days
    if len(trading_days) != expected:
        raise SystemExit(
            f"trading-day list has {len(trading_days)} days, contract expects {expected}"
        )

    result = build_input_manifest(contract, trading_days)
    manifest = result["manifest"]
    plan = result["feature_plan"]

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "input_manifest.json").write_bytes(canonical_json_bytes(manifest))
    (args.out / "feature_mapping_330.json").write_bytes(
        canonical_json_bytes(plan.manifest())
    )
    result["daily_universe_counts"].to_parquet(
        args.out / "daily_universe_counts.parquet", index=False,
    )

    materialized = 0
    if args.materialize:
        if args.hot_root is None:
            raise SystemExit("--materialize requires --hot-root")
        for trade_date in trading_days:
            paths = source_paths_for_date(contract, trade_date)
            frames = {
                source_id: read_source_day(
                    path, key_columns=contract.features.key_columns
                )
                for source_id, path in paths.items()
            }
            materialize_day(
                plan, frames, trade_date=trade_date, hot_root=args.hot_root,
                input_hash=manifest["input_hash"],
                contract_hash=manifest["contract_hash"],
            )
            materialized += 1

    print(json.dumps({
        "contract_hash": manifest["contract_hash"],
        "input_hash": manifest["input_hash"],
        "feature_plan_hash": manifest["feature_plan_hash"],
        "trade_date_count": manifest["trade_date_count"],
        "trade_date_start": manifest["trade_date_start"],
        "trade_date_end": manifest["trade_date_end"],
        "feature_column_count": len(plan.columns),
        "materialized_days": materialized,
        "out": str(args.out),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
