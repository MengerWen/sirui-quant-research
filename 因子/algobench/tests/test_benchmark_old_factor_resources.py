import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from benchmark_old_factor_resources import trial
from test_formal_audit_retention import day
from algobench.formal_day_buckets import formal_day_bucket_root
from algobench.paths import formal_panel_telemetry_path


def test_complete_day_preparation_preserves_source_and_exact_tables(day):
    base, output, manifest = day
    telemetry = formal_panel_telemetry_path(output, manifest["date"],
                                            window_token=manifest["factor_window_token"])
    telemetry.parent.mkdir(parents=True, exist_ok=True)
    telemetry.write_text(json.dumps(manifest), encoding="utf-8")
    root = formal_day_bucket_root(output, manifest["date"], window_token=manifest["factor_window_token"])
    before = {str(path): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    results = []
    for workers in (1, 2):
        work = base / f"trial-{workers}"
        trial(dict(run_root=str(output), source_outbox=str(base / "unused"), work=str(work), kind="audit",
                   window_token=manifest["factor_window_token"], dates=[manifest["date"]],
                   workers=workers, native_threads=1))
        results.append(json.loads((work / "result.json").read_text()))
    assert results[0]["rows"][0]["retained_files"] == results[1]["rows"][0]["retained_files"]
    assert not results[1]["full_business_acceptance"]
    assert not results[1]["source_released"]
    assert before == {str(path): path.read_bytes() for path in root.rglob("*") if path.is_file()}
