from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from select_szse344_d19 import best_checkpoint


def test_same_checkpoint_sharpe_and_earliest_tie():
    def point(iteration, mean, variance):
        return dict(subset='all', strategy='L', q=.05, iteration=iteration,
                    total=dict(n=20, sum=20*mean, sum_sq=19*variance+20*mean**2),
                    long=dict(n=0, sum=0., sum_sq=0.), short=dict(n=0, sum=0., sum_sq=0.),
                    expected_days=20, missing_days=0, missing_exit=0)

    points = [point(70, .003, .03**2), point(60, .002, .006**2),
              point(40, .002, .006**2), point(30, .001, .003**2)]
    assert best_checkpoint(points)['iteration'] == 40
    assert best_checkpoint(points[:1]) is None
