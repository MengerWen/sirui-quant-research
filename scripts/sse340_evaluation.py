"""D20/D23 evaluation through the signed evaluator's market policy."""
from types import FunctionType

import _bootstrap
from algobench.ml import szse344_evaluation as shared


def bind(function, **bindings):
    """Bind dependencies for one caller, without changing module globals."""
    result = FunctionType(function.__code__, {**function.__globals__, **bindings},
                          function.__name__, function.__defaults__, function.__closure__)
    result.__kwdefaults__ = function.__kwdefaults__
    return result


def portfolio_day(*args, **kwargs):
    row = shared.portfolio_day(*args, **kwargs)
    if 'A_L' in row:
        row['A'] = (row['A_L'] + row['A_S']) / 2
        row['A_pending'] = False
    return row


def search_specs(candidate, *, pair=False):
    lanes = shared.strategy_specs(candidate, pair=pair)
    return list(dict.fromkeys([*lanes, ('L', .05)]))


def l5_only(candidate, *, pair=False):
    return [('L', .05)]


_evaluate_search = bind(shared.evaluate_checkpoint, portfolio_day=portfolio_day,
                        strategy_specs=search_specs)
_evaluate_l5 = bind(shared.evaluate_checkpoint, portfolio_day=portfolio_day,
                    strategy_specs=l5_only)
_evaluate_report = bind(shared.evaluate_checkpoint, portfolio_day=portfolio_day)


def evaluate_report(*args, **kwargs):
    return _evaluate_report(*args, **kwargs)


def evaluate_search(candidate, day_scores, blocks, *, paired_scores=None, subsets=None):
    rows, daily = _evaluate_search(candidate, day_scores, blocks,
                                   paired_scores=paired_scores, subsets=subsets)
    if paired_scores is not None:
        other, _ = _evaluate_l5(dict(family='regression'), paired_scores, blocks)
        rows.extend(dict(r, subset='paired-short-head') for r in other)
    return rows, daily
