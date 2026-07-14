from __future__ import annotations

import pandas as pd

from algobench.universe import build_attention_universe


def test_attention_universe_is_pit_l2_backed_and_keeps_st_and_new_listings():
    instruments = pd.DataFrame(
        [
            _instrument("000001", listed="2020-01-01"),
            _instrument("000002", listed="2020-01-01"),
            _instrument("300001", listed="2024-01-10", board="GEM"),
            _instrument("300002", listed="2024-02-02", board="GEM"),
            _instrument("000003", listed="2020-01-01", delisted="2024-01-31"),
            _instrument("000004", listed="2020-01-01"),
            _instrument("600001", listed="2020-01-01", exchange="XSHG"),
            _instrument("159001", listed="2020-01-01", security_type="ETF"),
            _instrument("200001", listed="2020-01-01"),
        ]
    )
    l2_availability = pd.DataFrame(
        {
            "code": [
                "000001",
                "000001",
                "000002",
                "300001",
                "300002",
                "000003",
                "600001",
                "159001",
                "200001",
            ],
            "date": ["2024-02-01"] * 9,
        }
    )
    st_status = pd.DataFrame(
        {
            "code": ["000001", "000002", "300001"],
            "date": ["2024-02-01"] * 3,
            "is_st": [False, True, False],
        }
    )

    result = build_attention_universe(
        instruments=instruments,
        l2_availability=l2_availability,
        st_status=st_status,
    )

    assert result[["code", "date"]].values.tolist() == [
        ["000001", "2024-02-01"],
        ["000002", "2024-02-01"],
        ["300001", "2024-02-01"],
    ]
    assert not result.duplicated(["code", "date"]).any()
    assert set(
        [
            "code",
            "date",
            "exchange",
            "board_type",
            "listed_date",
            "de_listed_date",
            "listing_age_days",
            "is_st",
            "is_new_listing_60d",
            "has_l2",
        ]
    ).issubset(result.columns)

    by_code = result.set_index("code")
    assert bool(by_code.loc["000002", "is_st"]) is True
    assert bool(by_code.loc["300001", "is_new_listing_60d"]) is True
    assert int(by_code.loc["300001", "listing_age_days"]) == 22
    assert by_code["has_l2"].astype(bool).all()


def _instrument(
    code: str,
    *,
    listed: str,
    delisted: str = "",
    exchange: str = "XSHE",
    security_type: str = "CS",
    board: str = "MainBoard",
) -> dict[str, object]:
    return {
        "code": code,
        "exchange": exchange,
        "security_type": security_type,
        "board_type": board,
        "listed_date": listed,
        "de_listed_date": delisted,
    }
