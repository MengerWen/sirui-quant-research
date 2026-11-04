from pathlib import Path
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fetch_factor_candidates_batch3b as fetch


class Requests:
    def __init__(self, fail_index=None):
        self.calls = []
        self.client = self
        self.fail_index = fail_index

    def request(self, method, function, **kwargs):
        self.calls.append(method)
        return function()

    def instruments(self, codes):
        return [SimpleNamespace(order_book_id=c) for c in codes]

    def index_weights(self, code, day):
        if code == self.fail_index:
            raise RuntimeError('synthetic index response failure')
        return pd.Series([.4, .6], index=['600000.XSHG', '000001.XSHE'])

    def get_announcement(self, codes, **kwargs):
        return pd.DataFrame({'title': ['合成公告']})


def test_probe_is_resumable_without_repeating_signed_requests(tmp_path):
    path = tmp_path/'probe.json'
    requests = Requests()
    ledger = fetch.ProbeLedger(path, 'synthetic-a')
    fetch.collect_probe(requests, ledger)
    assert len(requests.calls) == 16
    again = fetch.ProbeLedger(path, 'synthetic-b')
    fetch.collect_probe(requests, again)
    assert len(requests.calls) == 16
    assert again.value['execution_revisions'] == ['synthetic-a', 'synthetic-b']
    assert len(again.value['attempts']) == 16


def test_probe_identity_retains_authorized_execution_account(tmp_path):
    path = tmp_path/'probe.json'
    ledger = fetch.ProbeLedger(path, 'synthetic', 'wangly')
    assert ledger.value['identity']['account'] == 'wangly'
    with pytest.raises(ValueError, match='account'):
        fetch.ProbeLedger(path, 'synthetic', 'wenjie')


def test_one_unavailable_index_does_not_skip_announcement_samples(tmp_path):
    requests = Requests(fail_index=fetch.prior.INDICES[0])
    ledger = fetch.ProbeLedger(tmp_path/'probe.json', 'synthetic')
    fetch.collect_probe(requests, ledger)
    assert requests.calls.count('get_announcement') == 5
    assert len([r for r in ledger.value['results'] if r['status']=='request_failed']) == 1


def test_quota_wait_does_not_count_an_undispatched_business_call(tmp_path):
    class EmptyQuota(Requests):
        def request(self, *a, **kw):
            raise fetch.QuotaWait('synthetic daily allowance exhausted')
    ledger = fetch.ProbeLedger(tmp_path/'probe.json', 'synthetic')
    with pytest.raises(fetch.QuotaWait):
        fetch.collect_probe(EmptyQuota(), ledger)
    assert ledger.value['attempts'] == []
    assert ledger.value['status'] == 'waiting_quota'
    fetch.collect_probe(Requests(), fetch.ProbeLedger(tmp_path/'probe.json', 'synthetic'))


def test_probes_keep_source_fractional_weights_and_actual_missing_mapping_fields(tmp_path):
    ledger = fetch.ProbeLedger(tmp_path/'probe.json', 'synthetic')
    fetch.collect_probe(Requests(), ledger)
    instruments = ledger.value['results'][0]['instruments']
    assert 'underlying_order_book_id' not in instruments[0]
    assert ledger.value['results'][1]['weight_sum'] == 1
    assert ledger.value['results'][1]['payload']['600000.XSHG'] == .4


def test_invalid_weights_are_recorded_without_nonfinite_json_or_skipped_announcements(tmp_path):
    class InvalidWeights(Requests):
        def index_weights(self, code, day):
            return pd.Series([float('nan'), float('inf')], index=['600000.XSHG', '000001.XSHE'])
    ledger = fetch.ProbeLedger(tmp_path/'probe.json', 'synthetic')
    requests = InvalidWeights()
    fetch.collect_probe(requests, ledger)
    assert ledger.value['results'][1]['weight_sum'] is None
    assert ledger.value['results'][1]['valid_weights'] == 0
    assert requests.calls.count('get_announcement') == 5


def test_daily_quota_wait_returns_a_resumable_cli_status(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, 'argv', ['fetch', '--account', 'wangly', '--revision', 'synthetic', '--confirmed-at',
                                    '2026-11-04T11:31:00+08:00', '--root', str(tmp_path),
                                    '--server-clock-lead-seconds', '90'])
    def exhausted(args):
        raise fetch.QuotaWait('synthetic allowance')
    monkeypatch.setattr(fetch, 'run', exhausted)
    assert fetch.main() == 75


def test_announcement_evidence_retains_visible_identity_and_all_returned_fields(tmp_path):
    import json
    data = pd.DataFrame({'title': ['2026年第一季度报告'], 'classification': ['季度报告'],
        'create_tm': pd.to_datetime(['2026-04-30 08:00:00.123456']),
        'info_date': ['2026-04-30'], 'new_vendor_field': ['retained']},
        index=pd.Index(['600000.XSHG'], name='order_book_id'))
    row = fetch.save_announcement_sample(tmp_path, data, 0, '2026-04-30')['response_file']
    body = json.loads((tmp_path/row['path']).read_text(encoding='utf-8'))['response']
    assert body['frame_split']['index'] == ['600000.XSHG']
    assert body['frame_split']['columns'] == list(data)
    assert body['frame_split']['data'][0][2] == '2026-04-30T08:00:00.123456000'
    assert body['index_names'] == ['order_book_id']


def test_instrument_response_dictionary_preserves_fields_without_implicit_rpcs(tmp_path):
    class Instrument:
        def __init__(self, code):
            self.order_book_id = code
            self.vendor_tracking_field = '000300.XSHG'
        @property
        def benchmark(self):
            raise AssertionError('instrument property would issue an uncounted RPC')
        def __repr__(self):
            raise AssertionError('instrument representation would issue an uncounted RPC')
    class Client(Requests):
        def instruments(self, codes):
            return [Instrument(c) for c in codes]
    ledger = fetch.ProbeLedger(tmp_path/'probe.json', 'synthetic')
    requests = Client()
    fetch.collect_probe(requests, ledger)
    first = ledger.value['results'][0]['instruments'][0]
    assert first['returned_fields']['vendor_tracking_field'] == '000300.XSHG'
    assert len(requests.calls) == 16


def test_server_clock_lead_keeps_session_rate_until_reference_clock_reaches_1500(monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(fetch.prior, 'moment', lambda: datetime.fromisoformat('2026-11-04T15:01:10+08:00'))
    budget = fetch.download_budget(90)
    assert budget.throttle()
    monkeypatch.setattr(fetch.prior, 'moment', lambda: datetime.fromisoformat('2026-11-04T15:01:40+08:00'))
    assert not budget.throttle()


@pytest.mark.parametrize('server_at', ['2026-11-04T08:50:10+08:00', '2026-11-04T09:35:10+08:00'])
def test_clock_interval_preserves_both_protected_window_boundaries(monkeypatch, server_at):
    from datetime import datetime
    from algobench.anchors.rqdata_network import DownloadWindowClosed
    monkeypatch.setattr(fetch.prior, 'moment', lambda: datetime.fromisoformat(server_at))
    with pytest.raises(DownloadWindowClosed):
        fetch.download_budget(90).window()


def test_user_daily_limit_blocks_dispatch_even_if_provider_limit_is_larger(tmp_path):
    from types import SimpleNamespace
    client = SimpleNamespace(user=SimpleNamespace(get_quota=lambda:
        dict(bytes_limit=20 << 30, bytes_used=(10 << 30)-1)))
    bounded = fetch.AuthorizedQuotaClient(client)
    quota = bounded.user.get_quota()
    assert quota['provider_bytes_limit'] == 20 << 30
    assert quota['bytes_limit'] == 10 << 30
    calls = []
    requests = fetch.RQDataRequests(tmp_path, client=bounded, revision='synthetic', window_check=lambda: None)
    with pytest.raises(fetch.QuotaWait):
        requests.request('synthetic', lambda: calls.append('dispatched'), parameters={}, estimated_rows=1)
    assert calls == []
    client.user.get_quota = lambda: dict(bytes_limit=1 << 30, bytes_used=0)
    assert bounded.user.get_quota()['bytes_limit'] == 1 << 30


def test_resource_change_keeps_an_undispatched_probe_available_for_resume(tmp_path):
    class Counted(Requests):
        def __init__(self):
            super().__init__()
            self.instrument_invocations = 0
        def instruments(self, codes):
            self.instrument_invocations += 1
            return super().instruments(codes)
    requests = Counted()
    path = tmp_path/'probe.json'
    ledger = fetch.ProbeLedger(path, 'synthetic')
    def busy():
        raise ValueError('synthetic peer acquired all 16 cores')
    with pytest.raises(fetch.AdmissionWait):
        fetch.collect_probe(requests, ledger, admit=busy)
    assert ledger.value['status'] == 'waiting_admission'
    assert ledger.value['attempts'] == [] and ledger.value['results'] == []
    assert requests.instrument_invocations == 0
    again = fetch.ProbeLedger(path, 'synthetic')
    fetch.collect_probe(requests, again)
    assert requests.instrument_invocations == 1
    assert len(again.value['attempts']) == 16


@pytest.mark.parametrize('marker', ['TRANSFER_MANIFEST.json', '_SUCCESS', '_IMPORT_VERIFIED'])
def test_published_and_imported_input_roots_remain_immutable(tmp_path, marker):
    fetch.require_mutable_root(tmp_path)
    (tmp_path/marker).write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError, match='immutable'):
        fetch.require_mutable_root(tmp_path)
