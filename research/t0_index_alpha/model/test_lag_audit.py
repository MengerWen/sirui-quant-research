import json

import pytest

from . import cost_bridge as cb
from . import lag_audit as audit


def test_capture_after_frozen_equal_pair(tmp_path):
    lc = audit.host.lc
    plan, scores, _ = cb.synthetic("2024-12-17", "2024-12-16")
    cost = {c: (60 if c.endswith("01") else 8) for c in plan["cap"]}
    frozen = lc.freeze(plan, dict.fromkeys(lc.inv.f.NEW, scores["values"]), cost)
    quotes = {c: (12.0, 1.0, 2.0, 0.9, 5.9, 2.2) for c in cost}
    quotes.pop(next(iter(quotes)))
    path = tmp_path / "boards/2024-12-17.json"
    before = lc.price(frozen, quotes, set())
    with audit.board_observer(tmp_path):
        for _ in range(2):
            assert lc.price(frozen, quotes, set()) == before
    result = json.loads(path.read_bytes())
    assert len(result["rows"]) == 48
    for row in result["rows"].values():
        assert row["all"][-1] is None and row["00"][-1] is None
        assert row["30"][-1] is not None
        assert row["all"][10] == 1 and row["all"][12] > 0
    assert audit.dist([1.0, 5.0, None, -1.0])["drop_max"] == 0
    with pytest.raises(ValueError), audit.board_observer(tmp_path):
        lc.price(frozen, {}, set())
