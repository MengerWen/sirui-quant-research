import numpy as np
import pandas as pd
import pytest
from types import SimpleNamespace
from pathlib import Path

from algobench.formal_state_version_evaluation import comparison_spectrum, evaluate_state_versions
from algobench.formal_raw_bank_startup import file_identity
from algobench.ml.artifacts import atomic_write_json


def test_state_spectrum_reuses_daily_equal_weights_and_excludes_missing_observations():
    values = np.array([-2., -1., 1., 2.])
    first = pd.DataFrame(dict(date="2024-01-02", a=values, b=values))
    second = first.assign(date="2024-01-03")
    frame = pd.concat([first, second, first.assign(a=np.nan)], ignore_index=True)
    actual = comparison_spectrum(frame, ["a", "b"])
    assert actual["complete_stock_days"] == 8 and actual["effective_date_count"] == 2
    assert actual["participation_ratio"] == pytest.approx(1.)
    assert actual["entropy_effective_rank"] == pytest.approx(1.)
    repeated = pd.concat([first]*7 + [second], ignore_index=True)
    np.testing.assert_allclose(comparison_spectrum(repeated, ["a", "b"])["eigenvalues"], actual["eigenvalues"])
    flat = comparison_spectrum(first.assign(a=0., b=0.), ["a", "b"])
    assert flat["participation_ratio"] is None


def test_state_comparison_checks_published_day_identity_before_using_values(tmp_path):
    day = "2024-01-02"
    path = tmp_path/"diagnostics"/day/"window_state_comparison.parquet"
    path.parent.mkdir(parents=True)
    pd.DataFrame(dict(date=[day], code=["000001"])).to_parquet(path, index=False)
    identity = file_identity(path)
    atomic_write_json(path.parent/"receipt.json", dict(files=[dict(name=path.name, sha256=identity["file_sha256"])]))
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        evaluate_state_versions(None, None, dict(dates=[day]), tmp_path, tmp_path,
            nw_lag=1, publish_outputs=None)


def test_complete_state_comparison_reuses_statistics_and_verified_receipts(tmp_path, monkeypatch):
    import json
    from algobench.formal_contexts import WINDOW_STATE_IDS
    from algobench.formal_window_states_v2 import WINDOW_STATE_IDS_V2
    from algobench.formal_style_evaluation import PREV_STYLE_COLUMNS
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]/"scripts"))
    from evaluate_open5m_raw_bank import publish_outputs
    tokens = {name.partition("_")[0] for name in WINDOW_STATE_IDS_V2}
    days = ["2024-01-02", "2024-01-03"]
    panel = []
    for day in days:
        rows = []
        for i in range(32):
            code = f"{i:06d}"
            panel.append(dict(date=day, code=code, return_y=(i-16)/1000,
                price_d1_0935_last_raw=100., window_order_messages=100+i,
                **dict.fromkeys(PREV_STYLE_COLUMNS, 1.)))
            for version, names in (("reference", WINDOW_STATE_IDS), ("current", WINDOW_STATE_IDS_V2)):
                for name in names:
                    token = name.partition("_")[0]
                    if token not in tokens:
                        continue
                    for projection, scale in (("raw", 1.), ("buy", .2), ("sell", .3)):
                        rows.append(dict(date=day, code=code, state_id=name, token=token,
                            version=version, projection=projection, observed=True,
                            value=scale*(i+1)/40))
        destination=tmp_path/"diagnostics"/day
        destination.mkdir(parents=True)
        source=destination/"window_state_comparison.parquet"
        pd.DataFrame(rows).to_parquet(source,index=False)
        atomic_write_json(destination/"receipt.json",dict(files=[dict(name=source.name,sha256=file_identity(source)["file_sha256"])]))
    registry=SimpleNamespace(return_column="return_y", label_family_id="label_family")
    accepted=dict(dates=days, complete_manifest={"fixture":"same inputs"})
    result=evaluate_state_versions(pd.DataFrame(panel),registry,accepted,tmp_path,tmp_path,
        nw_lag=1,publish_outputs=publish_outputs)
    assert result["passed"] and result["feature_count"] == 69
    comparison=json.loads(Path(result["comparison"]["path"]).read_text())
    assert comparison["stock_day_count"] == 64
    assert len(comparison["spectra"]) == 9
    assert all(row["participation_ratio"] == pytest.approx(1.) for row in comparison["spectra"])
    assert evaluate_state_versions(pd.DataFrame(panel),registry,accepted,tmp_path,tmp_path,
        nw_lag=1,publish_outputs=publish_outputs) == result
