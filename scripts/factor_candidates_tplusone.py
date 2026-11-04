"""Price-scale audit and causal minute-cost statistics for TPLUSONE."""
from decimal import Decimal, ROUND_HALF_UP
import math

import numpy as np
import pandas as pd


def cents(value):
    return int((Decimal(str(value)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP))*100)


def factor_reference_cents(close, previous_factor, factor):
    value = Decimal(str(close))*Decimal(str(previous_factor))/Decimal(str(factor))
    return int(value.quantize(Decimal('.01'),rounding=ROUND_HALF_UP)*100)


def audit_stock(frame):
    """Use signed historical as-of anchors; never invent an unobserved factor."""
    f = frame.sort_values('date',kind='stable').copy()
    for c in ('close','prev_close','ex_cum_factor','circulation_a'):
        f[c] = pd.to_numeric(f[c],errors='coerce').astype(float)
    f['previous_close'] = f.close.shift(1)
    f['factor'] = f.ex_cum_factor.where(f.ex_cum_factor.gt(0)).ffill()
    f['previous_factor'] = f.factor.shift(1)
    price_known = f.prev_close.gt(0)&f.previous_close.gt(0)&np.isfinite(f.prev_close)&np.isfinite(f.previous_close)
    factor_known = f.factor.gt(0)&f.previous_factor.gt(0)&np.isfinite(f.factor)&np.isfinite(f.previous_factor)
    f['k'] = (f.prev_close/f.previous_close).where(price_known)
    f['factor_changed'] = (f.factor != f.previous_factor)&factor_known
    f['factor_stable'] = (f.factor == f.previous_factor)&factor_known
    f['normal_price_equal'] = (f.prev_close == f.previous_close)&price_known
    # Either signed source can identify a potential action; disagreements remain
    # in the audit population rather than disappearing through classification.
    f['action_candidate'] = f.factor_changed | (price_known & f.k.ne(1))
    f['audit_known'] = price_known&factor_known
    f['action_mismatch'] = False
    for i in f.index[f.action_candidate & f.audit_known]:
        expected = factor_reference_cents(f.at[i,'previous_close'],f.at[i,'previous_factor'],f.at[i,'factor'])
        f.at[i,'action_mismatch'] = expected != cents(f.at[i,'prev_close'])
    return f


def costs(previous, price, k):
    """Return two ratios and winning shares; weights stay on T−1's share scale."""
    if not all(math.isfinite(float(x)) and x > 0 for x in (price,k)):
        return (math.nan,math.nan,math.nan)
    v = pd.to_numeric(previous.volume,errors='raise').to_numpy(float)
    a = pd.to_numeric(previous.total_turnover,errors='raise').to_numpy(float)
    if not np.isfinite(v).all() or not np.isfinite(a).all() or (v < 0).any() or (a < 0).any():
        raise ValueError('minute cost source has unknown or negative volume/turnover')
    positive = v > 0
    if not positive.any(): return (math.nan,math.nan,math.nan)
    if (a[positive] <= 0).any(): return (math.nan,math.nan,math.nan)
    v, a = v[positive], a[positive]
    cost = (a/v)*k
    denominator = v.sum()
    winning = float(v[cost < price].sum())
    mass = float(np.sum(np.maximum(price/cost-1,0)*v)/denominator)
    return mass,winning/denominator,winning
