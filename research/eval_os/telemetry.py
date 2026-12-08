"""PIT eligibility and coverage diagnostics; outcome missingness is never an entry filter."""
from __future__ import annotations

import warnings
import numpy as np
import pandas as pd


def values(series):
    return series.to_numpy(dtype=float, na_value=np.nan)


def boolean_state(series):
    """Parse explicit booleans, NOT Python truthiness (notably bool('False'))."""
    if pd.api.types.is_bool_dtype(series.dtype) or pd.api.types.is_numeric_dtype(series.dtype):
        return series.eq(True).fillna(False).to_numpy(bool), series.isin([True, False]).to_numpy(bool)
    # Map distinct values, avoiding a large repeated string conversion on categorical data.
    normalized = series.astype('string').str.strip().str.lower()
    return (normalized.isin(['true', '1', '1.0', '+1', '+1.0']).to_numpy(bool),
            normalized.isin(['true', 'false', '1', '0', '1.0', '0.0', '-0.0', '-0', '+0', '+0.0', '+1', '+1.0']).to_numpy(bool))


def _clear(series):
    positive, known = boolean_state(series)
    return known & ~positive


def st_state(frame, *, required=False):
    """Resolve the two PIT ST aliases; overlapping known states must agree."""
    columns = [col for col in ('st', 'is_st') if col in frame]
    if not columns:
        if required:
            raise ValueError('exclude_st requires PIT ST column st or is_st')
        return None
    positive, known = boolean_state(frame[columns[0]])
    if len(columns) == 2:
        other, other_known = boolean_state(frame[columns[1]])
        conflict = known & other_known & (positive != other)
        if conflict.any():
            raise ValueError(f'st/is_st conflict on {int(conflict.sum())} rows')
        positive = positive | other
        known = known | other_known
    return positive, known


def tradability_steps(frame, *, date='date', exclude_st=False, min_listing_days=60, warn=True):
    """Return named independent entry screens. Missing columns are explicitly not applied."""
    result = {}
    for col in ('halted', 'limit_up', 'limit_down', 'open_limit_up', 'buy_blocked'):
        if col in frame:
            result[col] = _clear(frame[col])
    state = st_state(frame, required=exclude_st)
    if exclude_st:
        st, known = state
        result['st'] = known & ~st
    if 'listing_days' in frame:
        result['min_listing_days'] = frame['listing_days'].ge(min_listing_days).fillna(False).to_numpy(bool)
    if 'price_return' in frame:
        if 'limit_pct' in frame:
            limit = values(frame['limit_pct'])
        elif 'board' in frame:
            if warn:
                warnings.warn('board limits are approximate; prefer PIT limit_pct and explicit trading states',
                              UserWarning, stacklevel=2)
            limit = values(frame['board'].map({'main': .1, 'chinext': .2, 'star': .2, 'bse': .3}))
            if date in frame:
                before = pd.to_datetime(frame[date]) < pd.Timestamp('2020-08-24')
                limit = np.where(frame['board'].eq('chinext').fillna(False) & before, .1, limit)
            if state is not None:
                st, known = state
                limit = np.where((limit == .1) & st, .05, limit)
                limit = np.where(known, limit, np.nan)
        else:
            raise ValueError('price_return requires PIT board or limit_pct')
        result['price_limit'] = (limit > 0) & (np.abs(values(frame['price_return'])) < limit - 1e-10)
    return result


def _exchange(code):
    code = str(code).upper().strip()
    for name, suffixes in [('XSHG', ('.XSHG', '.SH', '.SSE')),
                           ('XSHE', ('.XSHE', '.SZ', '.SZSE')),
                           ('XBSE', ('.XBSE', '.BJ', '.BSE'))]:
        if code.endswith(suffixes):
            return name
    if len(code) == 6 and code.isdigit():
        if code.startswith(('60', '68')):
            return 'XSHG'
        if code.startswith(('00', '30')):
            return 'XSHE'
        if code.startswith(('4', '8', '92')):
            return 'XBSE'
    return 'unknown'


def _markets(frame, exchange, asset):
    if asset in frame:
        codes, unique = pd.factorize(frame[asset])
        names = np.asarray([_exchange(code) for code in unique] + ['unknown'], dtype=object)
        inferred = pd.Series(names[codes], index=frame.index, dtype='string')
    else:
        inferred = pd.Series('unknown', index=frame.index, dtype='string')
    if exchange not in frame:
        return inferred
    explicit = frame[exchange].astype('string').str.strip().str.upper()
    explicit = explicit.replace({'SH': 'XSHG', 'SSE': 'XSHG', 'SZ': 'XSHE', 'SZSE': 'XSHE',
                                 'BJ': 'XBSE', 'BSE': 'XBSE'})
    return explicit.mask(explicit.isin(['', 'UNKNOWN'])).fillna(inferred)


def _fraction(n, d):
    return float(n / d) if d else None


def data_funnel_report(frame, *, date='date', asset='asset', signal='signal', target='forward_return',
                       exchange='exchange', exclude_st=False, min_listing_days=60, warn=True):
    """Sequential and independent attrition; exchange/year health on RAW rows.

    Rates use known booleans as denominator; unknowns and all missing columns are
    reported separately. Majority loss/positivity is a diagnostic, never a gate.
    Final valid rows include target availability only for outcome coverage.
    """
    n = len(frame)
    masks = tradability_steps(frame, date=date, exclude_st=exclude_st,
                              min_listing_days=min_listing_days, warn=warn)
    state = st_state(frame, required=exclude_st)
    masks['signal_notna'] = np.isfinite(values(frame[signal]))
    masks['target_notna'] = np.isfinite(values(frame[target]))
    remaining = np.ones(n, bool)
    steps, anomalies = [], []
    for name in ('halted', 'limit_up', 'limit_down', 'open_limit_up', 'buy_blocked', 'st',
                 'min_listing_days', 'price_limit', 'signal_notna', 'target_notna'):
        if name not in masks:
            independent = int((~(state[1] & ~state[0])).sum()) if name == 'st' and state is not None else None
            steps.append(dict(step=name, applied=False, input_n=int(remaining.sum()),
                              removed_n=0, independent_removed_n=independent,
                              remaining_n=int(remaining.sum()),
                              retention_rate=_fraction(int(remaining.sum()), n)))
            continue
        before = int(remaining.sum())
        remaining &= masks[name]
        after = int(remaining.sum())
        steps.append(dict(step=name, applied=True, input_n=before, removed_n=before-after,
                          independent_removed_n=int((~masks[name]).sum()), remaining_n=after,
                          step_retention_rate=_fraction(after, before), retention_rate=_fraction(after, n)))
        if before and before-after > after:
            anomalies.append(dict(code='coverage_cliff', step=name, input_n=before, remaining_n=after))
    raw = dict(rows=n, valid_rows=int(remaining.sum()), retention_rate=_fraction(int(remaining.sum()), n))
    if n and raw['valid_rows'] < n - raw['valid_rows']:
        anomalies.append(dict(code='cumulative_coverage_cliff', **raw))
    states, state_summary = {}, {}
    for col in ('st', 'halted', 'limit_up', 'limit_down', 'open_limit_up', 'buy_blocked'):
        if col == 'st':
            if state is None:
                continue
            positive, known = state
        else:
            if col not in frame:
                continue
            positive, known = boolean_state(frame[col])
        states[col] = (positive, known)
        unknown_n = int((~known).sum())
        state_summary[col] = dict(known_n=int(known.sum()), positive_n=int(positive.sum()),
                                  positive_rate=_fraction(int(positive.sum()), int(known.sum())),
                                  unknown_rate=_fraction(unknown_n, n))
        if unknown_n:
            anomalies.append(dict(code='unknown_boolean_state', field=col, unknown_n=unknown_n))
    groups = []
    if date in frame and (exchange in frame or asset in frame):
        day = pd.to_datetime(frame[date]).dt.normalize()
        market = _markets(frame, exchange, asset)
        table = pd.DataFrame(dict(exchange=market, year=day.dt.year, day=day,
                                  valid=remaining), index=frame.index)
        if asset in frame:
            table['asset'] = frame[asset]
        year_days = day.groupby(day.dt.year).nunique()
        repeated_asset_day = asset in frame and (frame[date].nunique() != day.nunique()
                                                 or frame.duplicated([date, asset]).any())
        for col, (positive, known) in states.items():
            table[col + '_positive'] = positive
            table[col + '_known'] = known
        # Aggregate counts over raw groups, including days with zero valid rows.
        for (market, year), part in table.groupby(['exchange', 'year'], dropna=False, sort=True):
            days = part.day.nunique()
            observed_year_days = int(year_days.get(year, 0))
            valid_rows = int(part.valid.sum())
            effective = len(part.loc[part.valid, ['day', 'asset']].drop_duplicates()) if repeated_asset_day else valid_rows
            group = dict(exchange=str(market), year=int(year) if pd.notna(year) else None,
                         rows=len(part), days=int(days), calendar_days=observed_year_days,
                         valid_rows=valid_rows, retention_rate=_fraction(valid_rows, len(part)),
                         daily_mean_effective_assets=_fraction(effective, observed_year_days))
            for col in states:
                kp = int(part[col + '_known'].sum())
                pos = int(part[col + '_positive'].sum())
                group[col + '_positive_rate'] = _fraction(pos, kp)
                group[col + '_unknown_rate'] = _fraction(len(part)-kp, len(part))
                if col in ('st', 'halted') and kp and pos > kp - pos:
                    anomalies.append(dict(code='all_true' if pos == kp else 'majority_positive',
                                          field=col, exchange=str(market), year=group['year'],
                                          positive_rate=_fraction(pos, kp)))
            if len(part) and valid_rows < len(part) - valid_rows:
                anomalies.append(dict(code='exchange_year_coverage_cliff', exchange=str(market),
                                      year=group['year'], rows=len(part), valid_rows=valid_rows,
                                      retention_rate=group['retention_rate']))
            if len(part) and not group['valid_rows']:
                anomalies.append(dict(code='empty_exchange_year', exchange=str(market), year=group['year']))
            groups.append(group)
    if 'price_return' in frame and 'limit_pct' not in frame:
        anomalies.append(dict(code='approximate_board_limits', note='prefer PIT limit_pct; board fallback is approximate'))
    return dict(**raw, steps=steps, boolean_states=state_summary,
                st_source_columns=[col for col in ('st', 'is_st') if col in frame],
                exchange_year=groups, anomalies=anomalies)


def evaluate_execution_diagnostics(frame, *, touched='touched', filled='filled',
                                   target='forward_return', side=None):
    """Order-level post-decision diagnostics; target is signed profit or side times return.

    Rates on all orders and known states are separate; no simulated fills are inferred.
    Adverse selection is filled minus unfilled signed forward return (negative is worse).
    """
    touch, touch_known = boolean_state(frame[touched])
    fill, fill_known = boolean_state(frame[filled])
    r = values(frame[target])
    if side is not None:
        r = r * values(frame[side])
    valid = touch_known & fill_known & np.isfinite(r)
    inconsistent = touch_known & fill_known & fill & ~touch
    valid &= ~inconsistent
    def average(mask):
        a = r[mask & np.isfinite(r)]
        return float(a.mean()) if len(a) else None
    filled_return = average(valid & fill)
    unfilled_return = average(valid & ~fill)
    n = len(frame)
    return dict(order_n=n, touch_rate=_fraction(int(touch.sum()), n),
                fill_rate=_fraction(int(fill.sum()), n),
                touch_rate_known=_fraction(int(touch.sum()), int(touch_known.sum())),
                fill_rate_known=_fraction(int(fill.sum()), int(fill_known.sum())),
                fill_given_touch=_fraction(int((touch & fill & fill_known).sum()), int((touch & fill_known).sum())),
                unknown_state_rate=_fraction(int((~(touch_known & fill_known)).sum()), n),
                effective_coverage=_fraction(int(valid.sum()), n),
                inconsistent_state_n=int(inconsistent.sum()),
                filled_mean_return=filled_return, unfilled_mean_return=unfilled_return,
                adverse_selection=filled_return-unfilled_return if filled_return is not None and unfilled_return is not None else None)
