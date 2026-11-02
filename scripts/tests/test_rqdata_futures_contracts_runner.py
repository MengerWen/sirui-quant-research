from types import SimpleNamespace

import pandas as pd

import run_rqdata_futures_contracts as futures
from algobench.anchors.rqdata_minute_dataset import RQDataRequests


def test_discovery_uses_all_historical_instruments_and_frozen_cutoff(tmp_path):
    calls = []
    def all_instruments(**kwargs):
        calls.append(kwargs)
        return pd.DataFrame(dict(order_book_id=["IF2312", "IF2611", "IF8888", "IF99", "IH2506", "AG2401"]))
    def instruments(codes):
        assert codes == ["IF2312", "IF2611", "IH2506"]
        return [SimpleNamespace(order_book_id=code, exchange="CFFEX", underlying_symbol=code[:2],
            listed_date="2023-01-01", maturity_date=expiry, de_listed_date=expiry,
            contract_multiplier=300.) for code, expiry in
            [("IF2312", "2023-12-15"), ("IF2611", "2026-11-20"), ("IH2506", "2025-06-20")]]
    def dates(start, end):
        assert (start, end) == ("2023-12-01", "2026-10-30")
        return pd.to_datetime([start, end])
    client = SimpleNamespace(all_instruments=all_instruments, instruments=instruments,
        get_trading_dates=dates, user=SimpleNamespace(get_quota=lambda: dict(bytes_used=0, bytes_limit=10**9)))
    requests = RQDataRequests(tmp_path, client=client, revision="a"*40, window_check=lambda: None)
    result = futures.discover(tmp_path, requests)
    assert calls == [dict(type="Future")]
    assert set(result["information"]) == {"IF2312", "IF2611", "IH2506"}
    assert result["dates"] == ["2023-12-01", "2026-10-30"]
    assert futures.discover(tmp_path, requests) == result
    assert len(calls) == 1
