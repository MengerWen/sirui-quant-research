import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from algobench import signal_horizon_study as study
from algobench.signal_horizon import EXIT_TIMES


def test_complete_synthetic_study_includes_all_states_groups_and_independent_check(tmp_path, monkeypatch):
    root, output = tmp_path / "dataset", tmp_path / "analysis"
    root.mkdir()
    dates = ["2025-10-09", "2025-10-10", "2025-10-13"]
    codes = [f"{i:06}" for i in range(1, 11)] + [f"300{i:03}" for i in range(1, 11)]
    panel = pd.DataFrame([dict(date=day, code=code, score=float(i), rank_base=True, entry_valid=True,
                               no_long=False, no_short=False, raw_return=(i - 9.5) * .0001)
                           for day in dates for i, code in enumerate(codes)])
    monkeypatch.setattr(study, "read_signal", lambda path: panel.copy())

    def minute_bars(day, identities, market=False):
        ends = pd.date_range(day + " 09:31", periods=120, freq="min").append(pd.date_range(day + " 13:01", periods=120, freq="min"))
        pieces = []
        for i, code in enumerate(identities):
            price = 10 + i + (np.arange(240) - 5) * (i - 9.5) * .0001
            if market:
                price = np.full(240, 6000. + i * 100)
            pieces.append(pd.DataFrame(dict(rq_code=code, timestamp=ends, date=day,
                                            open=price, high=price + .01, low=price - .01, close=price,
                                            volume=100., total_turnover=price * 100)))
        return pd.concat(pieces, ignore_index=True)

    for day in dates:
        for group, identities in (("stocks", [c + ".XSHE" for c in codes]),
                                  ("indices", ["000905.XSHG", "000852.XSHG"]),
                                  ("futures", ["IC2510", "IM2510"])):
            (root / group).mkdir(exist_ok=True)
            frame = minute_bars(day, identities, group != "stocks")
            if group == "indices":
                frame["volume"] = 0.
                frame["total_turnover"] = 0.
            if group == "futures":
                for column in ("open", "high", "low", "close"):
                    frame[column] += 25
                frame["total_turnover"] = frame["close"] * frame["volume"]
            frame.to_parquet(root / group / f"{day}.parquet", index=False)
    (root / "codes.json").write_text(json.dumps([c + ".XSHE" for c in codes]))
    calendar = pd.bdate_range("2025-09-01", "2025-10-13").strftime("%Y-%m-%d").tolist()
    (root / "reference_calendar.json").write_text(json.dumps(calendar))
    reference = pd.DataFrame([dict(rq_code=code + ".XSHE", date=day, open=10. + i, close=10.01 + i,
                                   prev_close=10. + i, total_turnover=1e8 + i * 1e6 + n * 100)
                               for i, code in enumerate(codes) for n, day in enumerate(calendar)])
    cap = reference[["rq_code", "date"]].copy()
    cap["circulating_market_cap"] = np.arange(len(cap), dtype=float) + 1e9
    for name, frame in (("price_reference", reference), ("circulating_market_cap", cap)):
        folder = root / "reference" / name
        folder.mkdir(parents=True)
        frame.to_parquet(folder / "000.parquet", index=False)
    folder = root / "reference/suspension_reference"
    folder.mkdir()
    reference[["rq_code", "date"]].assign(is_suspended=False).to_parquet(folder / "000.parquet", index=False)
    pd.DataFrame(dict(date=calendar, rq_code="000852.XSHG", open=6000., close=np.arange(len(calendar)) + 6000.,
                       prev_close=6000., total_turnover=1e10)).to_parquet(root / "reference/index_daily.parquet", index=False)
    (root / "dominant_contracts.json").write_text(json.dumps({symbol: {d: symbol + "2510" for d in dates} for symbol in ("IC", "IM")}))
    (root / "contract_information.json").write_text(json.dumps({s + "2510": dict(last_trading_date="2025-10-17") for s in ("IC", "IM")}))
    inventory = [dict(path=p.relative_to(root).as_posix(), bytes=p.stat().st_size,
                       sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in root.rglob("*") if p.is_file()]
    (root / "manifest.json").write_text(json.dumps(dict(complete=True, files=inventory)))
    k1 = study.check_k1(signal=tmp_path / "signal", root=root, output=output)
    assert k1["passed"] and k1["rows"] == 3 * 20 * 240
    supplement = study.check_k1(signal=tmp_path / "signal", root=root, output=output, reuse=output)
    assert supplement["passed"]
    assert len(pd.read_csv(output / "k1-minute-clock.csv")) == 240
    assert json.loads((output / "k1-price-range.json").read_text())["out_of_price_range_bars"] == 0
    panel.loc[panel["date"].eq(dates[0]) & panel["code"].eq(codes[-1]), "raw_return"] = np.nan
    k2 = study.check_k2(signal=tmp_path / "signal", root=root, output=output, revision="a" * 40)
    assert set(x["alignment"] for x in k2["comparison"]) == {"end", "start"}
    assert k2["direct_level_reading"] == (abs(k2["q20_A_difference_bp"]) <= 1)
    assert all(x["paired_rows"] == 59 and x["omitted_rows"] == 1 for x in k2["comparison"])
    first = pd.read_csv(output / "k2-daily.csv").iloc[0]
    from algobench.signal_horizon import tail_metrics
    expected = tail_metrics(panel.loc[panel["date"].eq(dates[0]) & panel["raw_return"].notna()],
                            quantile=.2, return_column="raw_return")
    assert first.raw_A == pytest.approx(expected["A"])
    study.check_k3(signal=tmp_path / "signal", root=root, output=output, revision="a" * 40)
    result = study.analyze(signal=tmp_path / "signal", root=root, output=output, revision="a" * 40)
    assert result["K3_passed"] and result["days"] == 3
    summary = pd.read_csv(output / "summary.csv")
    assert set(summary.exit) == set(EXIT_TIMES)
    states = pd.read_csv(output / "market_states.csv")
    assert set(states.state) == {"M1", "M2", "M3_IC", "M3_IM", "M4", "M5", "M6", "M7"}
    values = pd.read_csv(output / "state_values.csv").set_index("date")
    assert values.loc[dates[0], "M3_IC"] == pytest.approx((6025 / 6000 - 1) * 365 / 8)
    assert values.loc[dates[0], "M3_IM"] == pytest.approx((6125 / 6100 - 1) * 365 / 8)
    assert values.loc[dates[0], "M5"] == 0
    groups = pd.read_csv(output / "stock_groups.csv")
    assert set(groups.grouping) == {"C1", "C2", "C3", "C4", "C5"}
    diagnostics = json.loads((output / "diagnostics.json").read_text())
    assert all(d["missing_groups"]["C5"] == 0 for d in diagnostics["days"])
    assert json.loads((output / "k3.json").read_text())["passed"]
    assert set(pd.read_csv(output / "k2-daily.csv").columns) >= {"alignment", "raw_A", "minute_A", "paired_rows"}
    assert len(list((output / "exit_prices").glob("*.parquet"))) == 3
    coverage = pd.read_csv(output / "price_coverage.csv")
    assert set(coverage.exit) == set(EXIT_TIMES)
    assert coverage.priced_stock_days.eq(60).all()
    assert coverage.fallback_count.eq(0).all()
    assert coverage.fallback_fraction.eq(0).all()
    overnight = tmp_path / "overnight"
    measured = study.analyze_overnight(signal=tmp_path / "signal", root=root, source=output,
        output=overnight, revision="b" * 40)
    assert measured["days"] == 2
    assert measured["K1"] and measured["K2"] and measured["K3"]
    assert measured["D4"] == "blocked_or_partial"
    assert len(list((overnight / "exit_prices").glob("*.parquet"))) == 2
    full = pd.read_parquet(overnight / "daily_metrics.parquet")
    assert set(full.date) == set(dates[:-1])
    assert len(full) == 2 * 6 * 7
    assert full.loc[full.date.eq(dates[1]), "nontrading_gap"].all()
    audit = study.audit_overnight_inputs(signal=tmp_path / "signal", root=root, source=output,
        output=tmp_path/"audit", revision="b"*40)
    assert audit["days"] == 2 and audit["blocked_stock_days"] == 0 and audit["K2_passed"]
    assert not json.loads((tmp_path/"audit/k3-samples.json").read_text())["full_175_day_check_complete"]
    control = pd.read_csv(tmp_path/"audit/control-175-summary.csv")
    assert control.days.eq(2).all() and "L_index_excess" in set(control.metric)
    turnovers = pd.read_csv(tmp_path/"audit/turnover-summary.csv")
    assert turnovers["count"].eq(1).all() and turnovers["mean"].eq(0).all()
    import shutil
    reuse=tmp_path/"accepted"
    (reuse/"audit-r02").mkdir(parents=True)
    shutil.copyfile(overnight/"k1.json",reuse/"k1.json")
    names=("input-audit.json","k2.json","control-175-daily.parquet","turnover.csv")
    for name in names:shutil.copyfile(tmp_path/"audit"/name,reuse/"audit-r02"/name)
    receipt=tmp_path/"accepted-receipt.json"
    files=[reuse/"k1.json",*[reuse/"audit-r02"/n for n in names]]
    receipt.write_text(json.dumps(dict(files={str(p):dict(source=str(p),bytes=p.stat().st_size,
        sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in files})))
    resolution=tmp_path/"resolution.json"
    resolution.write_text(json.dumps(dict(signal_sha256=study.SIGNAL_SHA,
        dataset_manifest_sha256=hashlib.sha256((root/"manifest.json").read_bytes()).hexdigest(),cases=[])))
    def forbidden(*args,**kwargs):raise AssertionError("accepted K1/K2 and unchanged close days must be reused")
    with monkeypatch.context() as m:
        m.setattr(study,"evaluate_day",forbidden)
        m.setattr(study,"_overnight_independent",forbidden)
        resumed=study.analyze_overnight(signal=tmp_path/"signal",root=root,source=output,
            output=tmp_path/"resumed",revision="c"*40,reuse=reuse,d12_resolution=resolution,receipts=[receipt])
    assert resumed["reuse"]["close_days_reused"]==2 and not resumed["reuse"]["close_days_updated"]
    accepted_daily=pd.read_parquet(reuse/"audit-r02/control-175-daily.parquet").sort_values(["date","q"])
    completed=pd.read_parquet(tmp_path/"resumed/daily_metrics.parquet")
    completed=completed.loc[completed.exit.eq("same_close")].sort_values(["date","q"])
    assert np.array_equal(accepted_daily.L.to_numpy(),completed.L.to_numpy())
    (root / "stocks" / (dates[0] + ".parquet")).write_bytes(b"bad")
    with pytest.raises(ValueError, match="content mismatch"):
        study.verify_dataset(root)


def test_signal_sha_mismatch_is_not_accepted(tmp_path):
    signal = tmp_path / "signal.parquet"
    signal.write_bytes(b"not the registered prediction")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        study.read_signal(signal)


def test_source_probe_preserves_supplier_range_anomaly_and_compares_all_fields(tmp_path, monkeypatch):
    from types import SimpleNamespace
    day = "2025-10-09"
    raw = pd.DataFrame(dict(open=[10.], high=[10.], low=[10.], close=[10.], volume=[100.], total_turnover=[1010.]),
                       index=pd.MultiIndex.from_tuples([("000001.XSHE", pd.Timestamp(day + " 11:19"))], names=["order_book_id", "datetime"]))
    normalized = study.normalize_price_bars(raw, frequency="1m")
    (tmp_path / "stocks").mkdir()
    normalized.to_parquet(tmp_path / "stocks" / f"{day}.parquet", index=False)
    monkeypatch.setattr(study, "read_signal", lambda _: pd.DataFrame(dict(date=[day], code=["000001"])))
    client = SimpleNamespace(user=SimpleNamespace(get_quota=lambda: dict(bytes_used=0, bytes_limit=10**9)),
                             get_price=lambda *args, **kwargs: raw.copy())
    monkeypatch.setattr(study, "_load_rqdata_client", lambda: client)
    result = study.probe_minute_source(signal=tmp_path / "signal", root=tmp_path, output=tmp_path,
                                       is_trading_day=lambda _: False)
    assert result["all_fields_equal"] and result["same_keys"]
    assert result["fresh_response_audit"]["out_of_price_range_bars"] == 1
    assert result["fresh_response_audit"]["passed_units"]
    assert result["sample"][0]["vwap"] == 10.1


def test_minute_download_uses_paced_client_and_records_network_control(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(study, "read_signal", lambda _: pd.DataFrame(dict(date=["2025-10-09"], code=["000001"])))

    def paced(budget):
        budget.record("send", 10)
        budget.record("recv", 20)
        return SimpleNamespace()

    class Dataset:
        def __init__(self, root, **kwargs):
            self.dates, self.window_check = ["2025-10-09"], kwargs["window_check"]
        def stock_day(self, day):
            self.window_check()
            return dict(date=day)
        def manifest(self, *, complete):
            return dict(complete=complete)

    monkeypatch.setattr(study, "load_paced_client", paced)
    monkeypatch.setattr(study, "MinuteDataset", Dataset)
    args = dict(signal=tmp_path / "signal", root=tmp_path, revision="a" * 40, phase="pilot",
                is_trading_day=lambda _: False)
    assert study.download(**args) == dict(complete=False)
    row = json.loads((tmp_path / "network_control.jsonl").read_text().splitlines()[0])
    assert row["phase"] == "pilot" and row["rate_limit_Bps"] == 625_000
    assert row["received_payload_bytes"] == 20 and row["throttled_received_bytes"] == 0
    monkeypatch.setattr(study, "load_paced_client", lambda budget: SimpleNamespace())
    with pytest.raises(RuntimeError, match="pacing was not exercised"):
        study.download(**args)


@pytest.mark.parametrize("field,bad", [("volume", np.nan), ("total_turnover", np.nan),
                                     ("volume", np.inf), ("total_turnover", np.inf)])
def test_independent_check_requires_finite_entry_quantity_and_notional(field, bad):
    from algobench.signal_horizon import build_exit_prices, evaluate_day
    codes = ["000001", "000002", "000003"]
    scores = pd.DataFrame(dict(code=codes, date="2025-10-09", score=[1., 2., 3.],
                               rank_base=True, entry_valid=True, no_long=False, no_short=False))
    frame = pd.DataFrame([dict(rq_code=code + ".XSHE", timestamp=pd.Timestamp("2025-10-09 " + clock),
                               volume=100., total_turnover=price * 100, open=price, high=price,
                               low=price, close=price)
                           for i, code in enumerate(codes) for clock, price in (("09:36", 10.), ("10:06", 10.1 + i * .01))])
    frame.loc[0, field] = bad
    prices = build_exit_prices(frame)
    vector, diagnostic, _ = evaluate_day(scores, prices, quantiles=(.2,), exits=("10:05",))
    independent = study._independent_check(scores, frame)
    assert diagnostic["missing_entry"] == 1
    for key in ("L", "S", "A"):
        assert independent[key] == pytest.approx(vector[key].iloc[0], rel=1e-12)


def test_unavailable_market_quotes_mark_dependent_states_missing(tmp_path):
    for name in ("indices", "futures"):
        (tmp_path / name).mkdir()
        pd.DataFrame(columns=["rq_code", "timestamp", "open", "close", "volume", "total_turnover"]).to_parquet(
            tmp_path / name / "2025-10-09.parquet", index=False)
    dominant = {symbol: {"2025-10-09": symbol + "2510"} for symbol in ("IC", "IM")}
    contracts = {symbol + "2510": dict(last_trading_date="2025-10-17") for symbol in ("IC", "IM")}
    result = study._market_state(tmp_path, "2025-10-09", dominant, contracts)
    assert set(result) == {"M3_IC", "M3_IM", "M5"}
    assert all(np.isnan(value) for value in result.values())
