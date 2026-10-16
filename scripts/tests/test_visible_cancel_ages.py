from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audit_visible_cancel_ages import age_summary
from test_szse_visible_tables import frames


def test_age_is_measured_from_entry_not_from_last_initial_execution():
    result = age_summary(*frames([
        (1,1,'S',100,10.,'L','09:29:00'),
        (2,2,'S',100,10.01,'L','09:29:00'),
        (3,10,'B',300,0.,'M','09:30:00')],
        [(4,10,1,100,10.,'N','09:30:00.001'),(5,10,2,100,10.01,'N','09:30:00.001')],
        [(6,10,'B',100,'09:30:00.001')]))
    assert result['R_a'] == result['positive_below_1s'] == 1
    assert result['zero_age'] == result['age_at_least_1s'] == 0
    assert result['minimum_ns'] == result['maximum_ns'] == 1_000_000
