"""Fixed scope and guarded execution for the R06 rolling preflight."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import subprocess

import _bootstrap
from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE, load_corrected344_manifest
from algobench.formal_model328_manifest import content_hash
from algobench.formal_preregister_loader import load_preregister_document
from algobench.formal_sse_production import production_manifest
from factor_candidates_tplusone_round15 import COLUMNS as GAINMASS_COLUMNS


BASELINE = "db1b8bdb311f"
PLAN = "PLAN/2026-11-19-r06-rolling-factor-preflight.md"
GAINMASS_ACCEPTANCE = "research/factor-candidates/reviews/2026-11-05-batch2-tplusone-acceptance-r3.md"
GAINMASS_REGISTRY = "PLAN/factor_preregister_candidates_batch2_round14_v1.yaml"
CPH01 = ("cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms"
         "__kernel_heat_20ms__den_event_pairs__win_0930_0935")
CPH04 = ("cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms"
         "__kernel_heat_20ms__den_all_orders_squared__win_0930_0935")
DM_COLUMNS = ("dm01_exact_sell", "dm04_price_cap_sell", "dm07_fresh_match_sell", "dm11_recent_sell")
REFRESH_COLUMNS = (
    "f13_refresh_c__side_sell__den_all_orders__win_0930_0935",
    "f40_iceberg_c__side_sell__den_all_orders__win_0930_0935",
    "f99_maker_refresh__side_sell__den_all_orders__win_0930_0935",
)
MARKETS = {"600000": "XSHG", "603586": "XSHG", "000001": "XSHE", "300941": "XSHE",
           "600839": "XSHG", "000988": "XSHE"}
SUBSETS = ("ordinary", "heavy-sh", "heavy-sz")


@dataclass(frozen=True)
class StockDay:
    date: str
    code: str
    cutoffs: tuple[str, ...]
    subset: str

    @property
    def market(self):
        return MARKETS[self.code]

    def record(self):
        return {**asdict(self), "cutoffs": list(self.cutoffs), "market": self.market}


def stock_days(batch, subset=None):
    if batch == "A":
        if subset is not None:
            raise ValueError("A has a single fixed scope")
        first = datetime(2000, 1, 1, 9, 35)
        points = tuple((first + timedelta(minutes=i)).strftime("%H:%M") for i in range(56))
        return tuple(StockDay(day, code, points, "ordinary")
                     for day in ("2024-07-02", "2026-06-30")
                     for code in ("600000", "603586", "000001", "300941"))
    if batch != "B" or subset not in (None, *SUBSETS):
        raise ValueError("unknown R06 scope")
    regular = ("09:35", "09:36", "09:40", "10:00", "10:30")
    heavy = ("09:35", "09:36", "09:40")
    days = (
        StockDay("2024-07-02", "603586", regular, "ordinary"),
        StockDay("2024-07-02", "300941", regular, "ordinary"),
        StockDay("2024-10-23", "600839", heavy, "heavy-sh"),
        StockDay("2026-03-19", "000988", heavy, "heavy-sz"),
    )
    return tuple(day for day in days if subset is None or day.subset == subset)


def columns(batch, market, manifest):
    if batch == "B":
        requested = [(name, "sell", "old", "refresh") for name in REFRESH_COLUMNS]
    else:
        requested = [(CPH01, "sell", "cancel_sell", "cph"),
                     (CPH04, "sell", "cancel_sell", "cph"),
                     (CPH01, "buy", "cancel_buy", "cph")]
        if market == "XSHE":
            requested.extend((name, "sell", "depth", "dm") for name in DM_COLUMNS)
    selected = []
    for name, direction, source, group in requested:
        matches = [entry for entry in manifest["features"]
                   if (entry["original_column"], entry["direction"], entry["source"])
                   == (name, direction, source)]
        if len(matches) != 1:
            raise ValueError(f"{market} {name}/{direction}/{source} has {len(matches)} exact matches")
        selected.append(dict(formal_column=matches[0]["model_column"], original_column=name,
                             direction=direction, group=group, source=source,
                             source_sha256=manifest["content_sha256"]))
        if group == "cph":
            selected[-1]["denominator"] = "all_orders_squared" if name == CPH04 else "event_pairs"
    if batch == "A":
        preregister = _bootstrap.CHECKOUT_ROOT / GAINMASS_REGISTRY
        records = load_preregister_document(preregister)["records"]
        market_key = {"XSHG": "sse", "XSHE": "szse"}[market]
        for name in ("VAR-TPLUSONE-GAINMASS-001-01", "VAR-TPLUSONE-GAINMASS-001-04"):
            matches = [entry for entry in records if entry["variant_id"] == name]
            if GAINMASS_COLUMNS.count(name) != 1 or len(matches) != 1:
                raise ValueError(f"Round 15 registry does not identify {name}")
            selected.append(dict(formal_column=matches[0]["market_columns"][market_key],
                                 original_column=name, direction=None, group="gainmass",
                                 source=GAINMASS_ACCEPTANCE,
                                 source_sha256=sha256(preregister.read_bytes()).hexdigest()))
    if len({entry["formal_column"] for entry in selected}) != len(selected):
        raise ValueError(f"duplicate {market} columns")
    return selected


def scope(batch, subset=None):
    manifests = {
        "XSHG": production_manifest(),
        "XSHE": load_corrected344_manifest(CURRENT_METHOD_SCOPE),
    }
    expected_width = {"XSHG": 340, "XSHE": 344}
    for market, manifest in manifests.items():
        if len({row["model_column"] for row in manifest["features"]}) != expected_width[market]:
            raise ValueError(f"{market} production registry width differs")
    days = stock_days(batch, subset)
    selected = {market: columns(batch, market, manifests[market]) for market in sorted(
        {day.market for day in days})}
    keys = {(day.date, day.market, day.code, cutoff, column["formal_column"])
            for day in days for cutoff in day.cutoffs for column in selected[day.market]}
    counts = {market: sum(key[1] == market for key in keys) for market in selected}
    expected = {
        ("A", None): {"XSHG": 1120, "XSHE": 2016},
        ("B", None): {"XSHG": 24, "XSHE": 24},
        ("B", "ordinary"): {"XSHG": 15, "XSHE": 15},
        ("B", "heavy-sh"): {"XSHG": 9},
        ("B", "heavy-sz"): {"XSHE": 9},
    }[batch, subset]
    total = sum(len(day.cutoffs) * len(selected[day.market]) for day in days)
    if counts != expected or len(keys) != total:
        raise ValueError("R06 scope coverage or uniqueness differs")
    identity = dict(schema="r06-rolling-scope-v1", plan=PLAN, baseline=BASELINE,
                    timezone="Asia/Shanghai", batch=batch, subset=subset,
                    window_minutes=5, end_exclusive=True, market_cells=counts,
                    cells_per_basis=total, stock_days=[day.record() for day in days],
                    columns=selected, source_widths=expected_width)
    return {**identity, "content_sha256": content_hash(identity)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", choices=("A", "B"), required=True)
    parser.add_argument("--subset", choices=SUBSETS)
    parser.add_argument("--scope-only", action="store_true")
    parser.add_argument("--cost-only", action="store_true")
    parser.add_argument("--revision")
    parser.add_argument("--control", type=Path)
    parser.add_argument("--sources", type=Path)
    args = parser.parse_args()
    if args.batch == "A" and args.subset is not None:
        parser.error("--subset is only valid for B")
    registered = scope(args.batch, args.subset)
    if args.scope_only:
        print(json.dumps(registered, indent=2, allow_nan=False))
        return
    if not (args.revision and args.control and args.sources):
        parser.error("data mode requires --revision, --control and --sources")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=_bootstrap.CHECKOUT_ROOT, text=True).strip()
    if args.revision != head:
        parser.error("checkout revision differs")
    cgroup = Path("/proc/self/cgroup")
    if not cgroup.is_file() or "/guard-" not in cgroup.read_text():
        parser.error("data mode requires a server guard scope")
    if args.cost_only:
        from intraday_r06_rolling_cost import run_cost_only
        run_cost_only(registered, head, args.control, args.sources)
        return
    if args.batch == "A":
        from intraday_r06_rolling_run import run_a
        frame, receipts = run_a(registered, head, args.control, args.sources)
    else:
        if args.subset is None:
            parser.error("B data mode requires an explicit subset and a separate guard")
        from intraday_r06_refresh import run_b
        frame, receipts = run_b(registered, head, args.control, args.sources)
    print(frame.groupby(["market", "basis", "group", "status"]).size().to_string(), flush=True)
    print(json.dumps(dict(stage="readback_complete", rows=len(frame), stock_days=len(receipts))), flush=True)


if __name__ == "__main__":
    main()
