"""H13 policy at the shared quote-label builder's market boundary."""

import numpy as np

from algobench.ml.szse344_quotes import build_quote_labels


def build_h13_labels(windows, reference, codes, *, day, enforce_floor=True):
    h13 = (
        windows.both_missing_seconds.eq(windows.window_seconds)
        & windows.uncovered_seconds.eq(0)
        & windows.crossed_count.eq(0)
        & ~windows.missing_quote
        & ~windows.no_limit_price
        & np.isfinite(windows.bid_mean) & windows.bid_mean.gt(0)
        & np.isfinite(windows.ask_mean) & windows.ask_mean.gt(0)
        & windows.mid_mean.isna()
        & ~windows.code.isin(reference.loc[reference.halted, 'code'])
    )
    affected = windows.loc[h13, ['code', 'window']]
    validity_input = windows.copy()
    # The signed shared builder requires a finite mid at validation. The
    # execution price satisfies only that check; restore the missing mid
    # before exposing any labels or computing any statistics.
    validity_input.loc[h13, 'mid_mean'] = windows.loc[h13, 'bid_mean']
    labels = build_quote_labels(validity_input, reference, codes, day=day,
                                enforce_floor=enforce_floor)
    entry_codes = affected.loc[affected.window.eq('entry'), 'code']
    for horizon, frame in labels.items():
        entry = frame.code.isin(entry_codes)
        exit_ = frame.code.isin(affected.loc[affected.window.eq(horizon), 'code'])
        frame.loc[entry, 'entry_mid'] = np.nan
        frame.loc[exit_, 'exit_mid'] = np.nan
        frame.loc[entry | exit_, 'mid_return'] = np.nan
    return labels, affected.to_dict('records')
