import pytest

from probe_intraday_r06_rolling_factors import CPH01, columns, scope


@pytest.mark.parametrize(("batch", "subset", "cells", "points"), [
    ("A", None, 3136, 448),
    ("B", None, 48, 16),
    ("B", "ordinary", 30, 10),
    ("B", "heavy-sh", 9, 3),
    ("B", "heavy-sz", 9, 3),
])
def test_registered_scope(batch, subset, cells, points):
    registered = scope(batch, subset)
    assert registered["cells_per_basis"] == cells
    assert sum(len(day["cutoffs"]) for day in registered["stock_days"]) == points
    for day in registered["stock_days"]:
        assert day["cutoffs"][0] == "09:35"
        assert sorted(set(day["cutoffs"])) == list(day["cutoffs"])


def test_formal_ids_include_market_specific_storage_prefixes():
    registered = scope("A")["columns"]
    assert registered["XSHG"][0]["formal_column"] == CPH01 + "__side_sell"
    assert registered["XSHE"][0]["formal_column"] == "cancel_sell__" + CPH01
    assert {col["original_column"] for col in registered["XSHE"] if col["group"] == "dm"} == {
        "dm01_exact_sell", "dm04_price_cap_sell", "dm07_fresh_match_sell", "dm11_recent_sell",
    }
    assert {col["group"] for col in registered["XSHG"]} == {"cph", "gainmass"}


def test_wrong_direction_fails_exact_registry_lookup():
    with pytest.raises(ValueError, match="0 exact matches"):
        columns("A", "XSHG", {"features": [
            dict(original_column=CPH01, direction="buy", source="cancel_sell"),
        ]})
