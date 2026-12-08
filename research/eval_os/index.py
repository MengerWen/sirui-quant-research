"""Pure-standard-library read projection for immutable experiment and asset records."""
from __future__ import annotations

from hashlib import sha256
import json
import re
from pathlib import Path

# Only aggregated/metadata sequences belong in a header. All unnamed sequences
# are detail payloads; preserve their source card path rather than sampling them.
_METADATA_SEQUENCES = frozenset({
    'tags', 'conclusion_tags', 'labels', 'anomalies', 'warnings', 'steps',
    'exchange_year', 'artifact_paths', 'artifacts', 'paths', 'data_sources',
    'sources', 'sample_period', 'sample_range', 'cost_bps', 'fwl_winsor',
    'styles', 'consumers', 'references', 'evidence', 'st_source_columns',
})
_DETAIL_KEYS = frozenset({'daily', 'daily_returns', 'daily_metrics', 'decision_dates',
                         'dates', 'date_index', 'positions', 'weights', 'orders',
                         'trades', 'raw_rows', 'observations', 'per_date', 'per_asset'})
_STATS_FIELDS = frozenset({'n', 'mean', 'std', 'annualized_ir', 'annualized_volatility', 'hac_t', 'hac_se',
                          'hac_lag', 'hac_lag_requested',
                          'win_rate', 'total_return', 'annualized_return', 'max_drawdown',
                          'payoff_ratio', 'sharpe', 'sortino', 'turnover', 'turnover_basis', 'two_way_turnover',
                          'one_way_turnover', 'path_basis',
                          'break_even_bps', 'excess_break_even_bps', 'gross_break_even_bps'})


def _project(value):
    if isinstance(value, dict):
        if 'mean' in value and ('n' in value or 'hac_t' in value):
            return {key: _project(v) for key, v in value.items() if key in _STATS_FIELDS}
        result = {}
        for key, item in value.items():
            # Calendar-keyed dictionaries are per-observation detail, not summaries.
            if key in _DETAIL_KEYS or re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:[T ].*)?', key):
                continue
            if isinstance(item, list):
                if key in _METADATA_SEQUENCES:
                    result[key] = [_project(v) for v in item]
                continue
            result[key] = _project(item)
        return result
    if isinstance(value, list):
        return [_project(x) for x in value]
    return value


def _summary(card):
    metrics = card.get('metrics') or {}
    return metrics.get('summary', metrics) if isinstance(metrics, dict) else {}


def _legacy_flags(card):
    """Facts available from old summaries; missing telemetry is UNKNOWN, not healthy."""
    metrics = _summary(card)
    flags = []
    if not isinstance(card.get('data_funnel') or metrics.get('data_funnel'), dict):
        flags.append(dict(code='data_funnel_not_recorded'))
    if 'cost_ladder' not in metrics:
        flags.append(dict(code='standard_cost_ladder_not_recorded'))
    if not any(k in metrics for k in ('top_missing_exit_rate', 'event_missing_exit_rate', 'missing_exit_rate')):
        flags.append(dict(code='missing_exit_telemetry_not_recorded'))
    turnover_source = metrics if 'turnover' in metrics or 'turnover_basis' in metrics else metrics.get('return_', {})
    if (isinstance(turnover_source, dict) and 'one_way_turnover' not in metrics
            and 'one_way_turnover' not in turnover_source
            and ('turnover' in turnover_source or 'turnover_basis' in turnover_source)):
        flags.append(dict(code='legacy_turnover_basis', note=turnover_source.get('turnover_basis')))
    if 'break_even_bps' in metrics and 'excess_break_even_bps' not in metrics:
        flags.append(dict(code='legacy_public_break_even_gross_or_ambiguous'))
    if card.get('death_cause'):
        flags.append(dict(code=card['death_cause']))
    cover = card.get('coverage') or {}
    if isinstance(cover, dict):
        if cover.get('cutoff_tied_top_picks', 0):
            flags.append(dict(code='cutoff_ties', n=cover['cutoff_tied_top_picks'],
                              selected_n=cover.get('total_top_picks')))
        nonzero = cover.get('nonzero_fraction_among_signal')
        if isinstance(nonzero, (int, float)) and nonzero < .5:
            flags.append(dict(code='majority_zero_signal', nonzero_fraction=nonzero))
        signal_coverage = cover.get('signal_coverage')
        if isinstance(signal_coverage, (int, float)) and signal_coverage < .5:
            flags.append(dict(code='majority_signal_missing', coverage=signal_coverage))
    # Preserve observed price coverage separately from the absent funnel.
    nested = (card.get('metrics') or {}).get('coverage') or {}
    priced = cover.get('fixed_top_priced') or nested
    if isinstance(priced, dict):
        fractions = [(key, value.get('fraction')) for key, value in priced.items()
                     if isinstance(value, dict) and isinstance(value.get('fraction'), (int, float))]
        if fractions:
            label, fraction = min(fractions, key=lambda pair: pair[1])
            if fraction < 1:
                flags.append(dict(code='partially_priced_legacy_top', target=label, priced_fraction=fraction))
    counts = (card.get('tradability') or {}).get('priced_counts') or {}
    if isinstance(counts, dict):
        for leg in ('top', 'market'):
            slots = counts.get(f'{leg}_slots')
            if not isinstance(slots, (int, float)) or slots <= 0:
                continue
            fractions = [(key, value/slots, value) for key, value in counts.items()
                         if key.startswith(leg + '_') and key != f'{leg}_slots' and isinstance(value, (int, float))]
            if fractions:
                label, fraction, priced_n = min(fractions, key=lambda pair: pair[1])
                if fraction < 1:
                    flags.append(dict(code=f'partially_priced_legacy_{leg}', target=label,
                                      priced_fraction=fraction, priced_n=priced_n, slots=slots))
    costs = card.get('cost') or {}
    if isinstance(costs, dict) and any(isinstance(v, dict) and
            'daily turnover applied over holding horizon' in str(v.get('basis', '')) for v in costs.values()):
        flags.append(dict(code='legacy_holding_cost_proxy'))
    return flags


def index_header(card, *, card_sha256=None):
    """Build a lightweight, semantic projection without a byte or row cap."""
    header = _project(card)
    header.update(record_type='experiment', index_version=1,
                  card_path=f"cards/{card['card_id']}.json")
    if card_sha256:
        header['card_sha256'] = card_sha256
    for key in ('decision_dates', 'dates'):
        dates = card.get(key)
        if isinstance(dates, list) and dates:
            header['sample_dates'] = dict(start=min(dates), end=max(dates), n=len(dates))
            break
    returns = card.get('returns') or {}
    if isinstance(returns, dict) and 'date_start' in returns:
        header['sample_dates'] = dict(start=returns['date_start'], end=returns['date_end'], n=returns['n'])
    metrics = _summary(card)
    # Do not infer a missing mechanism from an experiment ID or an absent source.
    header['mechanism'] = card.get('mechanism') or metrics.get('mechanism')
    header['data_source'] = card.get('data_source') or card.get('source') or card.get('source_note') or card.get('data_sources')
    flags = _legacy_flags(card)
    for source in (card, metrics, card.get('data_funnel') or {}, metrics.get('data_funnel') or {}):
        if isinstance(source, dict):
            anomalies = source.get('anomalies') or []
            for item in anomalies:
                entry = item if isinstance(item, dict) else {'code': str(item)}
                if entry not in flags:
                    flags.append(entry)
    header['anomalies'] = flags
    return header


def asset_header(asset):
    header = dict(_project(asset), record_type='historical_asset', index_version=1)
    header['data_source'] = asset.get('data_source') or asset.get('source') or asset.get('data_sources')
    flags = list(header.get('anomalies') or [])
    funnel = asset.get('data_funnel') or {}
    for item in funnel.get('anomalies', []):
        if item not in flags:
            flags.append(item)
    header['anomalies'] = flags
    return header


def read_headers(root):
    """Read only committed cards and separately registered historical assets.

    The card pathname is the commit marker. An index orphan (crash before card
    publication) is not visible. Old cards fall back to a semantic projection;
    this reader never creates directories, locks, or backfill files.
    """
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(root)
    for path in sorted((root / 'cards').glob('*.json')):
        index = root / 'index' / path.name
        if index.is_file():
            result = json.loads(index.read_bytes())
            if result.get('card_id') != path.stem or result.get('record_type') != 'experiment':
                raise ValueError(f'invalid experiment index: {index}')
            payload = path.read_bytes()
            if result.get('card_sha256') != sha256(payload).hexdigest():
                raise ValueError(f'index card SHA-256 mismatch: {index}')
            # The hash binds the index to the original card bytes, not the
            # duplicated metadata itself. Check trial/state identity explicitly.
            original = json.loads(payload)
            for field in ('card_id', 'hypothesis_id', 'stage', 'status', 'diagnostic_only',
                          'trial_count', 'dev_cutoff'):
                if result.get(field) != original.get(field):
                    raise ValueError(f'index metadata mismatch ({field}): {index}')
        else:
            result = index_header(json.loads(path.read_bytes()))
        yield dict(result, ledger_root=str(root.resolve()))
    for path in sorted((root / 'assets').glob('*.json')):
        result = json.loads(path.read_bytes())
        if result.get('asset_id') != path.stem or result.get('record_type') != 'historical_asset':
            raise ValueError(f'invalid historical asset index: {path}')
        yield dict(result, ledger_root=str(root.resolve()))
