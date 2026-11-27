"""Fixed-bin daily summaries and strictly prior-session board reductions."""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from math import isfinite


BOARD_NAMES = ('sse_main_60', 'sse_star_688', 'szse_main_00', 'szse_chinext_30')
BUCKET_NAMES = ('all_market', *BOARD_NAMES)
_BOARD_PREFIXES = ('60', '688', '00', '30')
_BOARD_EXCHANGES = (('SH', 'XSHG'), ('SH', 'XSHG'), ('SZ', 'XSHE'), ('SZ', 'XSHE'))
_EXCHANGE_TIME = timezone(timedelta(hours=8))


def classify_board(code: str) -> str | None:
    """Map a certified stock symbol, retaining leading zeroes and checking its suffix."""
    if not isinstance(code, str):
        return None
    ticker, dot, suffix = code.strip().upper().partition('.')
    if len(ticker) != 6 or not ticker.isascii() or not ticker.isdecimal():
        return None
    for prefix, exchanges, board in zip(_BOARD_PREFIXES, _BOARD_EXCHANGES, BOARD_NAMES):
        if ticker.startswith(prefix) and (not dot or suffix in exchanges):
            return board
    return None


@dataclass(frozen=True)
class HistogramBin:
    count: int = 0
    weight: float = 0.0
    weighted_sum: float = 0.0
    weighted_square_sum: float = 0.0


@dataclass(frozen=True)
class BoardBuckets:
    edges: tuple[float, ...]
    histograms: tuple[tuple[HistogramBin, ...], ...]

    def __getitem__(self, bucket: str) -> tuple[HistogramBin, ...]:
        return self.histograms[BUCKET_NAMES.index(bucket)]


@dataclass(frozen=True)
class DailyBoardSketch:
    trading_day: date
    available_at: datetime
    buckets: BoardBuckets


def _validate_timestamp(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('a timezone-aware availability or decision timestamp is required')


def _empty(edges):
    edges = tuple(edges)
    if any(not isfinite(edge) for edge in edges) or any(a >= b for a, b in zip(edges, edges[1:])):
        raise ValueError('histogram edges must be finite and strictly increasing')
    return BoardBuckets(edges, ((HistogramBin(),) * (len(edges) + 1),) * len(BUCKET_NAMES))


def summarize_board_day(trading_day, available_at, observations, *, edges):
    """Consume (certified stock code, finite value, positive weight) once."""
    _validate_timestamp(available_at)
    if type(trading_day) is not date or available_at.astimezone(_EXCHANGE_TIME).date() < trading_day:
        raise ValueError('daily sketch availability precedes its trading day')
    buckets = _empty(edges)
    histograms = [list(histogram) for histogram in buckets.histograms]
    for code, value, weight in observations:
        if not isfinite(value) or not isfinite(weight) or weight <= 0:
            raise ValueError('observations require finite values and positive finite weights')
        position = bisect_right(buckets.edges, value)
        board = classify_board(code)
        destinations = (0,) if board is None else (0, BUCKET_NAMES.index(board))
        weighted_value = weight * value
        for destination in destinations:
            previous = histograms[destination][position]
            totals = (previous.weight + weight, previous.weighted_sum + weighted_value,
                      previous.weighted_square_sum + weighted_value * value)
            if not all(isfinite(total) for total in totals):
                raise OverflowError('daily histogram moment overflow')
            histograms[destination][position] = HistogramBin(previous.count + 1, *totals)
    return DailyBoardSketch(trading_day, available_at,
                            BoardBuckets(buckets.edges, tuple(map(tuple, histograms))))


def merge_board_buckets(left, right, *, left_weight=1.0, right_weight=1.0):
    """Merge compatible summaries. Decay changes weighted moments, not raw counts."""
    if left.edges != right.edges:
        raise ValueError('histogram edges differ')
    if any(not isfinite(weight) or weight < 0 for weight in (left_weight, right_weight)):
        raise ValueError('merge weights must be finite and nonnegative')

    def merge(a, b):
        totals = (
            a.weight * left_weight + b.weight * right_weight,
            a.weighted_sum * left_weight + b.weighted_sum * right_weight,
            a.weighted_square_sum * left_weight + b.weighted_square_sum * right_weight,
        )
        if not all(isfinite(total) for total in totals):
            raise OverflowError('merged histogram moment overflow')
        return HistogramBin(a.count + b.count, *totals)

    return BoardBuckets(left.edges,
        tuple(tuple(map(merge, x, y)) for x, y in zip(left.histograms, right.histograms)))


def reduce_board_sketches(sketches, *, decision_at, trading_calendar, edges, half_life_sessions=None):
    """Reference as-of reduction with strictly earlier, available sketches.

    EWMA weights are 1 for the immediately preceding trading session and
    halve every half_life_sessions. Missing sessions still advance decay.
    """
    _validate_timestamp(decision_at)
    days = tuple(trading_calendar)
    if not days or any(type(day) is not date for day in days) or any(
            a >= b for a, b in zip(days, days[1:])):
        raise ValueError('trading calendar must be strictly increasing dates')
    positions = {day: position for position, day in enumerate(days)}
    decision_day = decision_at.astimezone(_EXCHANGE_TIME).date()
    if decision_day not in positions:
        raise ValueError('decision day is outside the trading calendar')
    if half_life_sessions is not None and (
            not isfinite(half_life_sessions) or half_life_sessions <= 0):
        raise ValueError('half life must be positive and finite')

    result = _empty(edges)
    eligible = (sketch for sketch in sketches
                if sketch.trading_day < decision_day and sketch.available_at < decision_at)
    previous = None
    for sketch in sorted(eligible, key=lambda item: item.trading_day):
        day = sketch.trading_day
        if day == previous or day not in positions:
            raise ValueError('duplicate or off-calendar eligible daily sketch')
        previous = day
        age = positions[decision_day] - positions[day] - 1
        weight = 1.0 if half_life_sessions is None else 2 ** (-age / half_life_sessions)
        result = merge_board_buckets(result, sketch.buckets, right_weight=weight)
    return result
