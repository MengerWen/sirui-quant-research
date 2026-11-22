"""深市开盘五分钟的 24 列深度因子，使用 N02 已签收的页面内核。"""
from functools import lru_cache
from pathlib import Path
import math
import os

import pandas as pd
import pyarrow as pa

from .depth_match_registry import depth_match_columns
from .replay_options import CUTOFF_REPLAY

REASONS = ("dependency_unknown", "book_unknown", "lag_state_unknown", "adjacent_order_unknown",
           "initial_execution_unknown", "remainder_cancel_unknown")
DEFAULT_BUILD = Path(__file__).resolve().parents[4] / ".local-output/native/szse344-page-core"


def depth_rows(columns, day, code, *, include_empty_fields):
    names = depth_match_columns()
    if columns("factor_index") != list(range(len(names))):
        raise ValueError("opening depth factor order differs")
    orders, side_orders, observed, numerators, entropy, values = (
        columns(name) for name in ("orders", "side_orders", "observable", "numerator", "entropy", "value"))
    reasons = {reason: columns(reason) for reason in REASONS}
    if len(set(orders)) != 1 or any(count != side_orders[i % 2] for i, count in enumerate(side_orders)):
        raise ValueError("opening depth factor population differs")
    total = orders[0]
    if total != side_orders[0] + side_orders[1]:
        raise ValueError("opening depth side counts differ from the stock population")
    audit = {"date": day, "code": code, "N": total}
    for i, name in enumerate(names):
        side = name.rsplit("_", 1)[-1]
        count, valid = side_orders[i], observed[i]
        if not 0 <= valid <= count or sum(reason[i] for reason in reasons.values()) != count - valid:
            raise ValueError("opening depth observable and missing counts differ")
        audit[side + "_orders"] = count
        audit[name + "__numerator"] = numerators[i]
        audit[name + "__observable"] = valid
        audit[name + "__unknown"] = count - valid
        audit[name + "__observable_rate"] = valid / count if count else math.nan
        if include_empty_fields or math.isfinite(entropy[i]):
            audit[name + "__entropy"] = entropy[i]
        for reason, counts in reasons.items():
            if include_empty_fields or counts[i]:
                audit[name + "__reason__" + reason] = counts[i]
    return {"date": day, "code": code, **dict(zip(names, values, strict=True))}, audit


@lru_cache(maxsize=2)
def checked_core(build):
    from probe_szse344_cpp_pages import NativePageCore, check_auxiliary_dependencies, page_build
    manifest, _, core, _ = page_build(build, allow_ancestor=True)
    check_auxiliary_dependencies(manifest)
    if "bundled_depth_notices" in manifest:
        from probe_szse344_cpp_pages import sha256
        arrow = manifest["arrow"]
        loaded_file = Path(pa.get_library_dirs()[0]) / Path(arrow["path"]).name
        if pa.__version__ != arrow["version"] or not loaded_file.is_file() or sha256(loaded_file) != arrow["sha256"]:
            raise ValueError("formal depth consumer requires the matching Arrow runtime")
    return NativePageCore(core)


def opening_depth(raw, events, options):
    if (options is None or options.version != CUTOFF_REPLAY or str(raw.code).startswith("6")
            or events.empty):
        return None
    configured = os.environ.get("SIRUI_SZSE_OPENING_BUILD")
    build = Path(configured) if configured else DEFAULT_BUILD
    if not configured and not (build / "BUILD.json").is_file():
        return None
    from snapshot.order_semantics import is_adapted_frame
    from probe_szse344_cpp_pages import TABLES, PageEnvelopeLimit, envelope
    if is_adapted_frame(events):
        return None
    start = pd.Timestamp(raw.date)
    times = events.ts
    if (isinstance(times.dtype, pd.DatetimeTZDtype) or times.isna().any()
            or not times.between(start, start + pd.Timedelta(days=1), inclusive="left").all()
            or not times.is_monotonic_increasing or events.channel_no.nunique() != 1 or not events.seq.is_unique):
        return None
    core = checked_core(build)
    try:
        payload, _, _ = envelope({kind: getattr(raw, kind) for kind in TABLES}, raw.date, raw.code,
                                 65536, compact=True, record_identities=False)
    except PageEnvelopeLimit:
        return None
    with pa.ipc.open_stream(core.run(payload, "opening-depth", ())) as stream:
        table = stream.read_all()
    panel, audit = depth_rows(lambda name: table[name].to_pylist(), raw.date, raw.code, include_empty_fields=False)
    if audit["N"] and not (audit["dm01_exact_buy__observable"] + audit["dm01_exact_sell__observable"]):
        raise ValueError(f"{raw.date}/{raw.code}: no legal observable submission book")
    return panel, audit
