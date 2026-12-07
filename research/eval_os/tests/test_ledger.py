from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import json
import multiprocessing as mp

import numpy as np
import pytest

from research.eval_os.ledger import BASE_PRIOR_DEV_TRIALS, DEATH_CAUSES, Ledger


def _card(key, **fields):
    return dict(card_id=key, hypothesis_id='h1', stage='stage1_dev', status='active',
                dev_cutoff='2025-09-30', diagnostic_only=False, trial_count=1, metrics={'ic': .1}) | fields


def _write(root, key):
    ledger = Ledger(root)
    try:
        ledger.append(_card(key), daily_returns=[.01, -.01, np.nan])
        return True
    except FileExistsError:
        return False


def test_concurrent_process_thread_publish_no_loss_and_duplicate_refused(tmp_path):
    # No pre-initialization: contend on baseline as well as immutable card publication.
    with ProcessPoolExecutor(max_workers=4, mp_context=mp.get_context('spawn')) as pool:
        keys = [f'p{i}' for i in range(32)] + ['same'] * 8
        results = list(pool.map(_write, [tmp_path] * len(keys), keys))
    assert sum(results) == 33
    with ThreadPoolExecutor(max_workers=8) as pool:
        keys = [f't{i}' for i in range(32)] + ['same-t'] * 8
        assert sum(pool.map(_write, [tmp_path] * len(keys), keys)) == 33
    ledger = Ledger(tmp_path)
    assert len(ledger.cards()) == 66
    assert len(list((tmp_path / 'returns').glob('*.npy'))) == 66
    assert len(list((tmp_path / 'cards').glob('*.json'))) == 66
    assert json.loads((tmp_path / 'baseline.json').read_text()) == {'base_prior_dev_trials': 1385}
    assert ledger.totals() == dict(base_prior_dev_trials=1385, new_dev_trials=66, cumulative_dev_trials=1451, cards=66)
    for card in ledger.cards():
        np.testing.assert_equal(ledger.read_returns(card['card_id']), [.01, -.01, np.nan])
    previous = (tmp_path / 'cards/same.json').read_bytes()
    with pytest.raises(FileExistsError):
        ledger.append(_card('same', metrics={'different': True}))
    assert (tmp_path / 'cards/same.json').read_bytes() == previous


def test_failed_causes_diagnostic_and_historical_trial_accounting(tmp_path):
    ledger = Ledger(tmp_path)
    assert BASE_PRIOR_DEV_TRIALS == 1385
    assert ledger.totals()['cumulative_dev_trials'] == 1385
    for i, cause in enumerate(sorted(DEATH_CAUSES)):
        ledger.append(_card(f'failure{i}', stage='ci_failed', status='failed', death_cause=cause))
    ledger.append(_card('probe', stage='stage0_probe', trial_count=3))
    ledger.append(_card('note', stage='diagnostic', status=None, trial_count=0, diagnostic_only=True, note='read-only'))
    ledger.append(_card('preflight_fail', stage='ci_failed', status='failed', trial_count=0, diagnostic_only=True, death_cause='causal_leak'))
    cards = Ledger(tmp_path).cards()
    assert {c['death_cause'] for c in cards if c['stage'] == 'ci_failed'} == DEATH_CAUSES
    assert ledger.totals() == dict(base_prior_dev_trials=1385, new_dev_trials=8, cumulative_dev_trials=1393, cards=8)


def test_eliminated_terminal_state_and_readonly_diagnostics(tmp_path):
    ledger = Ledger(tmp_path)
    ledger.append(_card('elimination', status='eliminated'))
    for status in ('candidate', 'active', 'promoted'):
        with pytest.raises(ValueError, match='cannot be revived'):
            ledger.append(_card(status, stage='diagnostic', diagnostic_only=True, trial_count=0, note='bad', status=status))
        with pytest.raises(ValueError, match='cannot be revived'):
            ledger.append(_card(status, status=status))
    ledger.append(_card('readonly', stage='diagnostic', diagnostic_only=True, trial_count=0, note='why it failed', status=None))
    assert len(ledger.cards()) == 2 and ledger.totals()['new_dev_trials'] == 1


@pytest.mark.parametrize('fields,match', [
    ({'dev_cutoff': '2025-10-01'}, 'boundary'),
    ({'max_date': '2025-10-01'}, 'boundary'),
    ({'date': '2025-10-01'}, 'boundary'),
    ({'stage': 'ci_failed', 'status': 'failed'}, 'death_cause'),
    ({'stage': 'ci_failed', 'status': 'failed', 'death_cause': 'not_a_cause'}, 'death_cause'),
    ({'stage': 'diagnostic'}, 'diagnostic'),
    ({'metrics': None}, 'metrics'),
    ({'trial_count': -1}, 'trial_count'),
    ({'card_id': '../escape'}, 'card_id'),
])
def test_stage_validation_fail_closed(tmp_path, fields, match):
    ledger = Ledger(tmp_path)
    with pytest.raises(ValueError, match=match):
        ledger.append(_card('bad', **fields))
    assert not ledger.cards()


def test_external_returns_sha_tampering_and_orphan_retry(tmp_path):
    ledger = Ledger(tmp_path)
    values = np.array([.1, -.05, np.nan])
    # Simulate a crash between return publication and card publication.
    orphan = tmp_path / 'returns/orphan.npy'
    np.save(orphan, values, allow_pickle=False)
    with pytest.raises(FileExistsError, match='orphan'):
        ledger.append(_card('orphan'), [-1., 1.])
    assert not ledger.cards()
    card = ledger.append(_card('orphan'), values)
    assert card['returns']['path'] == 'returns/orphan.npy'
    np.testing.assert_equal(ledger.read_returns('orphan'), values)
    payload = orphan.read_bytes()
    orphan.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
    with pytest.raises(ValueError, match='SHA-256'):
        ledger.read_returns('orphan')


def test_evaluator_summary_can_directly_be_written_to_ledger(tmp_path):
    import pandas as pd
    from research.eval_os.evaluate import evaluate_time_series
    frame = pd.DataFrame({'date': ['2024-01-01', '2024-01-02'], 'signal': [1., 1.], 'forward_return': [.01, .01]})
    result = evaluate_time_series(frame)
    ledger = Ledger(tmp_path)
    card = ledger.append(_card('evaluation', metrics=result['summary']), result['daily']['return_'])
    assert card['metrics']['return_']['hac_t'] is None
    np.testing.assert_equal(ledger.read_returns('evaluation'), [.01, .01])
