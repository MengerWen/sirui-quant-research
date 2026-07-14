"""Shared matplotlib styling for notebook-first factor research.

Goals (per user feedback):
- every chart has a light grid,
- markers/lines are small and legible (no fat dots),
- consistent, calm color palette,
- no global backend forcing here (notebook keeps its inline backend).
"""
from __future__ import annotations

import matplotlib as mpl
from matplotlib import font_manager

# calm, color-blind friendly palette
PALETTE = ["#2f6f9f", "#d1495b", "#edae49", "#66a182", "#8d6a9f", "#5b5b5b"]
MID_COLOR = "#2f6f9f"
MICRO_COLOR = "#d1495b"
ZERO_LINE = {"color": "#444444", "lw": 0.8, "ls": "-"}

# Chinese labels need a CJK-capable font, else matplotlib renders tofu boxes.
_CJK_CANDIDATES = ["Microsoft YaHei", "SimHei", "Microsoft JhengHei", "SimSun", "DengXian"]


def _cjk_font_stack() -> list[str]:
    available = {f.name for f in font_manager.fontManager.ttflist}
    found = [name for name in _CJK_CANDIDATES if name in available]
    return found + ["DejaVu Sans"]


_STYLE = {
    "font.sans-serif": _cjk_font_stack(),
    "axes.unicode_minus": False,  # render minus sign with the CJK font
    "figure.dpi": 110,
    "savefig.dpi": 130,
    "figure.facecolor": "white",
    "axes.facecolor": "white",
    "axes.edgecolor": "#bbbbbb",
    "axes.linewidth": 0.8,
    "axes.grid": True,
    "axes.grid.which": "major",
    "grid.color": "#cfcfcf",
    "grid.linewidth": 0.6,
    "grid.alpha": 0.45,
    "axes.titlesize": 11,
    "axes.titleweight": "bold",
    "axes.labelsize": 9.5,
    "xtick.labelsize": 8.5,
    "ytick.labelsize": 8.5,
    "legend.fontsize": 8.5,
    "legend.frameon": False,
    "lines.linewidth": 1.2,
    "lines.markersize": 3.0,
    "axes.prop_cycle": mpl.cycler(color=PALETTE),
}


def apply_style() -> None:
    """Apply the shared style to the current matplotlib session (idempotent)."""
    mpl.rcParams.update(_STYLE)


def zero_line(ax) -> None:
    ax.axhline(0, **ZERO_LINE)
