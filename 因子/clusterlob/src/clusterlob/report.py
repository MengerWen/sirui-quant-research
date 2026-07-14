from __future__ import annotations

from pathlib import Path

import pandas as pd


def write_markdown_report(
    path: str | Path,
    *,
    title: str,
    quality: dict[str, object],
    ord_type_audit: dict[str, object] | None = None,
    centroid_hash: str | None = None,
    figures: list[str] | None = None,
    conclusion: list[str] | None = None,
) -> Path:
    lines = [f"# {title}", ""]
    lines.append("## Quality")
    for key, value in quality.items():
        lines.append(f"- `{key}`: {value}")
    if ord_type_audit:
        lines.extend(["", "## Order Type Audit"])
        for key, value in ord_type_audit.items():
            lines.append(f"- `{key}`: {value}")
    if centroid_hash:
        lines.extend(["", "## Reproducibility", f"- `centroid_hash`: {centroid_hash}"])
    if conclusion:
        lines.extend(["", "## Conclusion"])
        for item in conclusion:
            lines.append(f"- {item}")
    if figures:
        lines.extend(["", "## Figures"])
        for fig in _unique_existing_figures(figures):
            lines.append(f"- {fig}")
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def _unique_existing_figures(figures: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for fig in figures:
        path = Path(fig)
        if not path.exists():
            continue
        key = str(path.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(str(path))
    return out


def maybe_write_parquet(df: pd.DataFrame, path: str | Path, *, save: bool) -> Path | None:
    if not save:
        return None
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    return out
