"""Input contracts for factors that consume original order submissions."""
from __future__ import annotations

import pandas as pd


class OriginalSubmissionUnavailable(ValueError):
    """The source exposes resting/execution observations, not submissions."""


def require_identified_sse_panel(diagnostics: pd.DataFrame) -> None:
    """Only identified SSE inputs may enter a formally completed factor panel."""
    selected = diagnostics.code.astype(str).str.split(".").str[0].str.startswith("6")
    if not selected.any():
        return
    identified = (diagnostics["all_columns_identified"].eq(True) if "all_columns_identified" in diagnostics
                  else pd.Series(False, index=diagnostics.index))
    failed = diagnostics.loc[selected & ~identified, ["date", "code"]]
    if not failed.empty:
        raise OriginalSubmissionUnavailable(f"SSE factor input contract unresolved: {failed.to_dict('records')}")


def require_original_submissions(*frames: pd.DataFrame) -> None:
    for frame in frames:
        if frame.empty:
            continue
        if any(str(code).split(".")[0].startswith("6") for code in pd.unique(frame["code"])):
            from .formal_evaluation_specs import default_factor_window_spec
            from .sse_reconstruction import reconstruct_sse_orders
            replay = reconstruct_sse_orders(pd.concat(frames, ignore_index=True),
                                             window_spec=default_factor_window_spec())
            missing = replay.missing(time=True, qty=True, price=True, order_type=True)
            # Raw-bank pair/response clocks additionally need a submission
            # boundary, which cannot be replaced by a residual's source seq.
            missing['submission_event_boundary'] = [o.order_id for o in replay.evidence_orders()
                                                       if o.initial_trades]
            missing = {name: ids for name, ids in missing.items() if ids}
            if not missing:
                return
            error = OriginalSubmissionUnavailable(
                "SSE raw-bank original submission contract: " + "; ".join(
                    f"{name} missing for {len(ids)} orders {ids[:5]}" for name, ids in missing.items()))
            error.missing_by_field = missing
            error.reconstruction_diagnostics = replay.diagnostics()
            raise error
