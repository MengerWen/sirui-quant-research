from copy import deepcopy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_model328_manifest import load_feature_manifest, content_hash, source_columns
from algobench.formal_factor_run_schedule import SOURCES
from algobench.formal_factor_resources import SourceFailure
from algobench.ml.artifacts import sha256_file

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("model328_acceptance", ROOT / "scripts/build_szse_model328_factor_acceptance.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def complete_day():
    day, codes = "2026-04-22", ["000001", "000002"]
    manifest = load_feature_manifest(ROOT / "因子/algobench/configs/szse_model328_feature_manifest_v1.json")
    identity = dict(canonical_dates=[day], priority_dates=[], stock_keys_sha256={day:content_hash(codes)})
    sources = {}
    parts = []
    for source in SOURCES:
        names = list(source_columns(manifest, source))
        frame = pd.DataFrame(np.full((2,len(names)), np.nan), columns=names)
        frame.loc[0] = .25 if source == "old" else 2.5
        frame.insert(0, "code", codes);frame.insert(0, "date", day)
        sources[source] = frame
        mapping = {x["original_column"]:x["model_column"] for x in manifest["features"] if x["source"] == source}
        parts.append(frame[names].rename(columns=mapping))
    merged = pd.concat([sources["old"][["date","code"]], *parts], axis=1)
    merged = merged[["date","code", *[x["model_column"] for x in manifest["features"]]]]
    receipt = dict(date_class="ordinary", business_correctness_passed=True, resource_passed=True,
        complete_business_timing=True, performance_passed=True, business_wall_seconds=299.,
        source_receipts={name:name+"hash" for name in SOURCES})
    return day, manifest, identity, merged, sources, receipt


def test_complete_mapping_preserves_legal_missingness_and_source_specific_bounds(complete_day):
    summary = module.validate_day_frames(*complete_day)
    assert summary["columns"] == 328
    assert all(summary["missing"][name]["all_nan_rows"] == 1 for name in SOURCES)


@pytest.mark.parametrize("fault", ["order", "extra", "keys", "nan", "old_range", "infinity", "timeout", "partial_clock", "classification", "missing_source"])
def test_complete_day_rejects_mapping_value_and_timing_contract_changes(complete_day, fault):
    day, manifest, identity, merged, sources, receipt = complete_day
    if fault == "order": merged = merged[list(merged.columns[:2])+list(reversed(merged.columns[2:]))]
    elif fault == "extra": merged["extra_factor"] = 0.
    elif fault == "keys": merged.loc[1,"code"] = "000003"
    elif fault == "nan": merged.iloc[1,2] = 0.
    elif fault == "old_range":
        column = next(x["model_column"] for x in manifest["features"] if x["source"] == "old")
        original = next(x["original_column"] for x in manifest["features"] if x["model_column"] == column)
        merged.loc[0,column] = 1.1;sources["old"].loc[0,original] = 1.1
    elif fault == "infinity": merged.iloc[0,2] = np.inf
    elif fault == "timeout": receipt["business_wall_seconds"] = 300.01
    elif fault == "partial_clock": receipt["complete_business_timing"] = False
    elif fault == "classification": receipt["date_class"] = "pressure"
    else: sources.pop("depth")
    with pytest.raises((ValueError, AssertionError, SourceFailure)):
        module.validate_day_frames(day,manifest,identity,merged,sources,receipt)


def test_full_coverage_counts_no_fact_rows_independently_from_all_nan(complete_day):
    day, manifest, identity, merged, sources, receipt = complete_day
    summary = module.validate_day_frames(*complete_day)
    summary["no_l2_facts"] = 1
    proof = module.validate_full_coverage(identity,[summary],stock_days=2,date_count=1,no_l2_facts=1)
    assert proof["sources"]["old"]["stock_days"] == 2
    with pytest.raises(ValueError,match="coverage"):
        module.validate_full_coverage(identity,[],stock_days=2,date_count=1,no_l2_facts=1)
    with pytest.raises(ValueError,match="coverage"):
        module.validate_full_coverage(identity,[summary],stock_days=2,date_count=1,no_l2_facts=0)


def test_recorded_performance_acceptance_reports_slow_and_repaired_days(complete_day):
    day, manifest, identity, merged, sources, receipt = complete_day
    identity["performance_policy"] = "record_only"
    receipt.update(business_wall_seconds=471.17, performance_passed=False)
    summary = module.validate_day_frames(*complete_day)
    assert summary["business_wall_seconds"] == 471.17 and not summary["performance_passed"]
    receipt.update(complete_business_timing=False, business_wall_seconds=10.)
    assert not module.validate_day_frames(*complete_day)["complete_business_timing"]
    receipt["resource_passed"] = False
    with pytest.raises(ValueError): module.validate_day_frames(*complete_day)


@pytest.mark.parametrize("fault", [None, "unresolved", "guard_hash", "omitted_attempt", "wrong_parameter"])
def test_final_attempt_evidence_preserves_failures_and_requires_an_accepted_repair(tmp_path, monkeypatch, fault):
    root = tmp_path / "bank"
    day = "2026-04-22"
    for attempt, outcome in [("failed",dict(failures=[dict(date=day,source="old",attempt="failed")])),
                             ("repair",dict(failures=[],complete=True))]:
        path = root / "attempts" / attempt / "result.json"
        path.parent.mkdir(parents=True);path.write_text(json.dumps(outcome))
    from test_szse_model328_factor_performance import guard
    guards = []
    for attempt in ("failed","repair"):
        proof = guard();proof["end_ts"] = "complete";proof["git_revision"] = "science"
        proof["argv"] = ["python","run_szse_model328_factor_recompute.py","--attempt",attempt,"--output-root",str(root)]
        proof["business_command_timing"]["command"] = proof["argv"]
        if attempt == "failed":proof["exit_code"] = 1
        path = tmp_path / (attempt+"guard.json");path.write_text(json.dumps(proof))
        guards.append(dict(attempt=attempt,guard=dict(path=str(path),sha256=sha256_file(path)),repair_reason="accepted replacement source"))
    store = SimpleNamespace(root=root,identity=dict(revision="science"),
        load=lambda d,s:dict(attempt="failed" if fault=="unresolved" else "repair"),
        read_json=lambda path,**kw:(None if kw.get("optional") and not (root/path).exists()
            else json.loads((root/path).read_text())))
    if fault == "guard_hash":guards[0]["guard"]["sha256"] = "changed"
    if fault == "omitted_attempt":guards.pop(0)
    if fault == "wrong_parameter":store.identity["revision"] = "different"
    if fault:
        with pytest.raises(ValueError):module.validate_attempts(store,dict(attempts=guards))
    else:
        proof = module.validate_attempts(store,dict(attempts=guards))
        assert proof[0]["failures"] and proof[0]["unresolved_failures"] == []
