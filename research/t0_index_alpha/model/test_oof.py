import json
from hashlib import sha256

import pandas as pd
import pytest

from . import run_folds, shards


def setup_calendar(tmp_path, monkeypatch):
    from . import oof

    early = pd.bdate_range("2024-01-02", "2024-06-28").strftime("%Y-%m-%d").tolist()
    late = pd.bdate_range("2024-07-01", "2025-09-30").strftime("%Y-%m-%d").tolist()
    days = [early[0], *early[-116:], *late[:307], late[-1]]
    path = tmp_path / "collection.json"
    path.write_bytes(
        run_folds.encode(
            {
                "dates": days,
                "exchange": "XSHE",
                "unlock_clock_ns": shards.DECISION,
                "columns": [str(i) for i in range(344)],
                "day_to_rows": dict.fromkeys(days, 1),
            }
        )
    )
    monkeypatch.setattr(shards.track, "SZSE344_COLL_SHA", run_folds.sha256_file(path))
    monkeypatch.setattr(oof, "OOF_SHA", sha256(("\n".join(days[117:]) + "\n").encode()).hexdigest())
    return days, path


def test_calendar_zero_scores_and_restart(tmp_path, monkeypatch):
    from . import oof

    days, path = setup_calendar(tmp_path, monkeypatch)
    archive = tmp_path / "archive"
    archive.mkdir()
    monkeypatch.setattr(oof, "ROWS", 308)
    for name in oof.OLD.values():
        pd.DataFrame({"date": days[117:], "code": "000001", "score": [None] + [0.0] * 307}).to_parquet(
            archive / name, index=False
        )
        monkeypatch.setitem(oof.PINS, name, run_folds.sha256_file(archive / name))
    (archive / "validation.json").write_bytes(
        run_folds.encode([{"channel": "morning", "sha256": oof.PINS[oof.OLD["D"]]}])
    )
    monkeypatch.setitem(oof.PINS, "validation.json", run_folds.sha256_file(archive / "validation.json"))
    output = tmp_path / "out"
    args = ["--calendar", str(path), "--full", "--archive", str(archive), "--output", str(output)]
    write = oof.atomic_write_bytes

    def interrupted(dest, data):
        if dest.name == days[118] + ".json" and dest.parent == output:
            raise InterruptedError
        write(dest, data)

    monkeypatch.setattr(oof, "atomic_write_bytes", interrupted)
    with pytest.raises(InterruptedError):
        oof.main(args)
    first = output / (days[117] + ".json")
    stamp = first.stat().st_mtime_ns
    assert not (output / "summary.json").exists()
    monkeypatch.setattr(oof, "atomic_write_bytes", write)
    summary = oof.main(args)
    assert first.stat().st_mtime_ns == stamp
    assert len(summary["days"]) == 308 and summary["folds"] == 14
    assert json.loads(first.read_bytes())["legacy_scores"] == {"B": 0, "D": 0}
    assert json.loads((output / (days[118] + ".json")).read_bytes())["legacy_scores"] == {"B": 1, "D": 1}
    assert not summary["trading_eligible"] and not summary["has_new_predictions"]
    with monkeypatch.context() as mp:
        mp.setattr(oof, "read_frame", lambda *a, **k: pytest.fail("重入重读"))
        assert oof.main(args) == summary
    first.write_bytes(b"{}")
    with pytest.raises(ValueError):
        oof.main(args)


def test_physical_cutoff_before_body(tmp_path, monkeypatch):
    from . import oof

    path = tmp_path / "fold.parquet"
    pd.DataFrame({"date": ["2024-07-01", "2025-10-01"]}).to_parquet(path, index=False)
    monkeypatch.setattr(oof, "sha256_file", lambda *a: pytest.fail("跨期整读"))
    with pytest.raises(ValueError, match="越界"):
        oof.read_frame(path, "0" * 64, ["2024-07-01"])


def test_signed_folds_to_days(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import numpy as np

    from . import comparison, oof

    days, path = setup_calendar(tmp_path, monkeypatch)
    cache = tmp_path / "archive_days"
    cache.mkdir()
    files = {}
    for day in days[117:]:
        raw = run_folds.encode({"date": day, "values": {"B": {"000001": None}, "D": {"000001": 1.0}}})
        (cache / f"{day}.json").write_bytes(raw)
        files[day] = sha256(raw).hexdigest()
    manifest = cache / "manifest.json"
    sources = {a: oof.PINS[n] for a, n in oof.OLD.items()}
    manifest.write_bytes(
        run_folds.encode({"sources": sources, "validation": oof.PINS["validation.json"], "files": files})
    )
    features = ["x_" + str(i) for i in range(344)]
    windows = list(comparison.folds(days))

    def panel(i, stop):
        a, _b, _c, _d = windows[i]
        dates = days[a:stop]
        values = np.random.default_rng(i).normal(size=(len(dates), 344)).astype("float32")
        values[117] = np.nan
        return pd.DataFrame(values, columns=features).assign(
            date=dates,
            code="000001",
            board=2,
            exchange="XSHE",
            side="buy",
            event_id="open_093505",
            decision_ns=shards.DECISION,
            source_received_ns=pd.array([None] * len(dates), dtype="Int64"),
            feature_available_ns=pd.array([None] * len(dates), dtype="Int64"),
            mature_date=dates,
            mature_ns=pd.array([None] * len(dates), dtype="Int64"),
            label_start_ns=shards.DECISION - 5 * shards.NS,
            label_end_ns=39000 * shards.NS,
            sigma_bp=100.0,
            absolute_bp=values[:, 0],
            relative_bp=values[:, 1],
        )

    source = SimpleNamespace(
        reader=object(),
        windows=windows,
        panel=panel,
        days=days,
        features=features,
        pins={"features": shards.track.SZSE344_COLL_SHA, "quotes": shards.track.QUOTES_V3_COLL_SHA},
        diagnostic=True,
    )
    monkeypatch.setattr(shards.track, "WanglyNativeMinIO", lambda: None)
    monkeypatch.setattr(run_folds, "Source", lambda *args: source)
    root = tmp_path / "run" / "diagnostic"
    run_folds.main(["--output", str(root.parent), "--mode", "diagnostic", "--full"])
    args = [
        "--calendar",
        str(path),
        "--cache",
        str(cache),
        "--cache-sha256",
        run_folds.sha256_file(manifest),
        "--fold-root",
        str(root),
        "--summary-sha256",
        run_folds.sha256_file(root / "summary.json"),
    ]
    out = tmp_path / "days"
    full = args + ["--full", "--output", str(out)]
    summary = oof.main(full)
    assert summary["has_new_predictions"] and len(summary["days"]) == 308
    for i, (_, _, start, _) in enumerate(windows):
        doc = json.loads((out / f"{days[start]}.json").read_bytes())
        assert doc["fold"] == f"f{i}" and doc["event_rows"] == 6
        assert not sum(doc["new_scores"].values()) and doc["trade_count"] is None
        assert doc["source_received_rows"] == doc["prediction_completed_rows"] == 0
        scored = json.loads((out / f"{days[start + 1]}.json").read_bytes())
        assert sum(scored["new_scores"].values()) == 6
    assert oof.main(full) == summary
    gate = args + ["--gate-end", days[140], "--output", str(tmp_path / "gate")]
    assert list(oof.main(gate)["days"]) == days[137:141]
    with pytest.raises(ValueError, match="日片签收"):
        del files[days[117]]
        manifest.write_bytes(
            run_folds.encode(
                {"sources": sources, "validation": oof.PINS["validation.json"], "files": files}
            )
        )
        oof.main([*args[:5], run_folds.sha256_file(manifest), "--full", "--output", str(tmp_path / "bad")])
