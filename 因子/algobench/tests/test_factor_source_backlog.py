from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading

import pytest

from algobench.formal_factor_day_overlap import CanonicalFactorPipeline
from algobench.formal_model328_sources import resource_settings


def test_long_tail_has_a_bounded_durable_backlog_with_canonical_signing():
    release = threading.Event()
    ready = [threading.Event() for _ in range(70)]
    pipeline = CanonicalFactorPipeline(max_days=3, unsigned_backlog=64)
    def work(day, tail):
        tail()
        if day == 0:
            assert release.wait(5)
        ready[day].set()
        return day
    stream = pipeline.map(range(70), work)
    with ThreadPoolExecutor(max_workers=1) as consumer:
        first = consumer.submit(next, stream)
        try:
            assert ready[66].wait(5)
            assert not ready[67].wait(.05)
            assert pipeline.dispatched == list(range(67))
            assert pipeline.peak_unsigned_days == 67
            assert not first.done()
        finally:
            release.set()
        first_result = first.result(timeout=5)
        assert first_result.item == 0
        assert not ready[67].is_set()
        results = [first_result, *list(stream)]
    assert [row.item for row in results] == list(range(70))
    assert [row.value for row in results] == list(range(70))
    assert pipeline.delivered == list(range(70))
    assert not pipeline.unaccepted and pipeline.peak_days <= 3


def load_resources():
    return json.loads((Path(__file__).parents[1]/'configs/szse_model328_resources_speed_v7.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('field,value', [('source_unsigned_backlog_days', 65),
    ('source_unsigned_backlog_days', -1), ('source_unsigned_backlog_days', True),
    ('shared_compute_budget', False), ('order_audit_storage', 'full')])
def test_large_source_backlog_requires_bounded_shared_summary_resources(field, value):
    resources = load_resources()
    resources[field] = value
    with pytest.raises(ValueError):
        resource_settings(resources)


def test_candidate_source_backlog_keeps_shared_worker_and_memory_limits():
    resources = load_resources()
    settings = resource_settings(resources)
    assert resources['source_unsigned_backlog_days'] == 64
    assert settings.compute_workers == settings.streaming_compute_workers_after_extraction == 16
    assert settings.streaming_memory_budget_bytes == 80 * 1024**3
    assert resources['memory_gib'] == 100
