"""Hasbrouck-Saar low-latency trace detection tools.

The subpackage is intentionally detection-oriented: it reconstructs candidate
strategic runs and supporting evidence from Level-2 order-flow events. It does
not compute IC, RankIC, or alpha backtests.
"""
from __future__ import annotations

from .aggregate import collect_evidence_matrix, summarize_evidence_matrix
from .batch import discover_sz_candidates, make_batch_manifest
from .events import load_day_events, normalize_code
from .lifecycle import build_lifecycle, conservation_report
from .periodicity import clock_periodicity, timestamp_resolution_diagnostics
from .hazard import response_hazard
from .runs import build_runs
from .runs_metric import run_stats_table, runs_in_process

__all__ = [
    "build_lifecycle",
    "build_runs",
    "clock_periodicity",
    "collect_evidence_matrix",
    "conservation_report",
    "discover_sz_candidates",
    "load_day_events",
    "make_batch_manifest",
    "response_hazard",
    "normalize_code",
    "run_stats_table",
    "runs_in_process",
    "summarize_evidence_matrix",
    "timestamp_resolution_diagnostics",
]
