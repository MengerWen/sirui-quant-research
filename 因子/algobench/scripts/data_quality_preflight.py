"""Generate a read-only data-quality report from existing local samples."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from algobench.data_quality import (  # noqa: E402
    REQUIRED_EVENT_COLUMNS,
    analyze_stock_day_events,
    render_markdown_report,
)


DEFAULT_REPORT = ROOT / "reports" / "DATA_QUALITY_PREFLIGHT_LOCAL_2026-07-16.md"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Read existing code=*/date=*/events_full.parquet samples and write "
            "aggregate Markdown diagnostics only. No Doris access is performed."
        )
    )
    parser.add_argument("--sample-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    summaries, millisecond_histogram, sample_files = analyze_existing_samples(
        args.sample_root
    )
    report = render_markdown_report(
        summaries,
        millisecond_histogram,
        sample_root=args.sample_root.resolve(),
    )
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report, encoding="utf-8")
    print(
        f"wrote {output.name} from "
        f"{len(sample_files)} read-only stock-day sample(s)"
    )
    return 0


def analyze_existing_samples(
    sample_root: str | Path,
) -> tuple[pd.DataFrame, pd.DataFrame, tuple[Path, ...]]:
    """Discover pre-existing legacy samples without adding a production cache path."""

    root = Path(sample_root)
    if not root.is_dir():
        raise FileNotFoundError(f"sample root does not exist: {root}")
    files = tuple(sorted(root.glob("code=*/date=*/events_full.parquet")))
    if not files:
        raise FileNotFoundError(f"no legacy stock-day event samples under {root}")

    summaries: list[dict[str, object]] = []
    histograms: list[pd.DataFrame] = []
    keys: set[tuple[str, str]] = set()
    for path in files:
        code = _partition_value(path.parent.parent.name, "code")
        date = _partition_value(path.parent.name, "date")
        key = (code, date)
        if key in keys:
            raise ValueError(f"duplicate stock-day sample key: {key}")
        keys.add(key)
        events = pd.read_parquet(path)
        missing = sorted(set(REQUIRED_EVENT_COLUMNS) - set(events.columns))
        if missing:
            raise ValueError(f"{path} is missing required event columns: {missing}")
        formal_lifecycle = _build_side_diagnostic_lifecycle(events)
        result = analyze_stock_day_events(
            events,
            code=code,
            date=date,
            formal_lifecycle=formal_lifecycle,
        )
        summaries.append(result.summary)
        histograms.append(result.millisecond_histogram)

    summary_frame = pd.DataFrame(summaries).sort_values(
        ["code", "date"], kind="mergesort"
    ).reset_index(drop=True)
    histogram_frame = pd.concat(histograms, ignore_index=True).sort_values(
        ["code", "date", "millisecond"], kind="mergesort"
    ).reset_index(drop=True)
    return summary_frame, histogram_frame, files


def _build_side_diagnostic_lifecycle(events: pd.DataFrame) -> pd.DataFrame | None:
    """Reuse formal inference only when an opt-in event sample carries vendor side."""

    if "vendor_aggressor_side_raw" not in events.columns:
        return None
    from algobench.event_windows import split_event_windows
    from algobench.formal_lifecycle import build_formal_lifecycle

    return build_formal_lifecycle(split_event_windows(events))


def _partition_value(name: str, key: str) -> str:
    prefix = f"{key}="
    if not name.startswith(prefix) or not name[len(prefix) :]:
        raise ValueError(f"invalid sample partition {name!r}; expected {prefix}<value>")
    return name[len(prefix) :]


if __name__ == "__main__":
    raise SystemExit(main())
