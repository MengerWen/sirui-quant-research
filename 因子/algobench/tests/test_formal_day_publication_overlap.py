import threading

import pytest

from algobench.formal.panel import _complete_day_publication


@pytest.mark.parametrize("failed", [None, "buckets", "outputs"])
def test_publication_waits_for_both_independent_transactions(failed):
    ready = threading.Barrier(2)
    finished = set()

    def publish(name):
        ready.wait(timeout=5)
        finished.add(name)
        if failed == name:
            raise RuntimeError(name)
        return name

    if failed:
        with pytest.raises(RuntimeError, match=failed):
            _complete_day_publication(lambda: publish("buckets"),
                lambda: publish("outputs"), concurrent=True)
    else:
        assert _complete_day_publication(lambda: publish("buckets"),
            lambda: publish("outputs"), concurrent=True) == ("buckets", "outputs")
    assert finished == {"buckets", "outputs"}


def test_serial_publication_propagates_failure_before_later_outputs():
    calls = []

    def fail():
        calls.append("buckets")
        raise RuntimeError("buckets")

    with pytest.raises(RuntimeError, match="buckets"):
        _complete_day_publication(fail, lambda: calls.append("outputs"), concurrent=False)
    assert calls == ["buckets"]
