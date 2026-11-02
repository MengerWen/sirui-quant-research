"""Apply approved round8 controls to signed inputs."""
import pandas as pd
RULESET='VAR-REGIME-RULESET-001-06'
AGE='VAR-REGIME-LISTINGAGE-001-01'
REOPEN=[f'VAR-REGIME-REOPEN-001-{i:02d}' for i in range(1,5)]
def corrected_limit_band(original, age):
    if not original.index.equals(age.index):raise ValueError('price-band and listing-age keys differ')
    result=original.copy()
    if isinstance(result.dtype,pd.CategoricalDtype) and '无涨跌幅限制' not in result.cat.categories:
        raise ValueError('frozen category contract lacks no-limit state')
    result.loc[age.between(1,5)]='无涨跌幅限制'
    return result
