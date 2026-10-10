"""核验固定两日测速使用的完整日包，不改写已封存的输入。"""
from __future__ import annotations

import json
from pathlib import Path

from build_open5m_selected_date_calibration_result import validate_daily_manifest
from algobench.formal_calibration_scope import FULL_DATES_SHA256

DATES = ("2025-04-02", "2024-12-30")


def validated_canary_rows(roots, revision):
    if len(roots) != 2:
        raise ValueError("canary requires the two complete fixed-date inputs")
    validated, selected = {}, {}
    for day, root in zip(DATES, roots, strict=True):
        root = Path(root).resolve()
        if root not in validated:
            correctness = json.loads((root / "business_correctness.json").read_text())
            summary = json.loads((root / "run_summary.json").read_text())
            manifest = json.loads((root / "daily_supports/manifest.json").read_text())
            dates = tuple(manifest.get("dates", ()))
            accepted_dates = tuple(correctness.get("dates", ())) or (correctness.get("date"),)
            if (correctness.get("passed") is not True or summary.get("business_revision") != revision
                    or not dates or len(set(dates)) != len(dates) or not set(dates).issubset(DATES)
                    or accepted_dates != dates):
                raise ValueError("canary collection date, revision or acceptance differs")
            _, rows = validate_daily_manifest(root, expected_dates=dates,
                expected_revision=revision, expected_dates_sha256=FULL_DATES_SHA256)
            validated[root] = {row["date"]: row for row in rows}
        if day not in validated[root]:
            raise ValueError("canary input is missing its required date")
        selected[day] = validated[root][day]
    return [selected[day] for day in sorted(DATES)]
