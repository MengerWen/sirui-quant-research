"""Read-only preflight of accepted inputs; never opens the L2 gateway."""
import hashlib
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .config import load_config
from .formal_grouped_kernel_parameters import table_from_reference
from .formal_model328_manifest import content_hash, load_feature_manifest
from .formal_raw_bank_startup import file_identity, python_runtime_identity
from .formal_reference import load_formal_dates, load_formal_universe
from .formal_quote_tick_cache import load_cached_quote_tick_validations, validate_szse_quote_reference_inputs
from .formal_runtime_v2 import validate_runtime_parameters_v2, current_replay_parameter_binding
from .grouped_calibration_precheck import KERNELS
from .paths import rqdata_batch_manifest_path

FIXED_HASHES = {
    "dates": "1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1",
    "runtime": "b9571e893fe92a514731dcfbd73c2ac9a976391122b62a63777d59959fcd5461",
    "runtime_content": "aad67bc31b68cc580408913526bbdb9209bc08138263c0b372b9e29bcd11db29",
    "table_manifest": "ee9d01e99e606e946c00f28e7bceef98a4efcee300ccfd3367310017b512d6f7",
    "parameter_pack": "34a71f477c1087471dab61c972866c359a3139c138033178f32e1f75b91ffcf5",
}


def verify_input_days(table, universe, dates, quote_root, *, workers=4):
    """Verify complete date shards concurrently, preserving canonical receipt order."""
    groups = {str(day): frame for day, frame in universe.groupby(universe.date.astype(str), sort=False)}
    if sorted(groups) != list(dates):
        raise ValueError("accepted L1 date coverage differs")
    def verify(day):
        selected = groups[day]
        codes = sorted(selected.code.astype(str).tolist())
        receipt = table.files[day]
        path = (table.root / receipt["path"]).resolve()
        if path.parent != table.root or file_identity(path)["file_sha256"] != receipt["sha256"]:
            raise ValueError(f"parameter shard path/hash differs: {day}")
        frame = pd.read_parquet(path, columns=["date", "code", *KERNELS])
        values = frame[list(KERNELS)].to_numpy(float)
        if (len(frame) != receipt["rows"] or frame.code.duplicated().any() or
                sorted(frame.code.astype(str).tolist()) != codes or not frame.date.astype(str).eq(day).all()
                or not np.isfinite(values).all() or (values <= 0).any()):
            raise ValueError(f"parameter shard stock-day keys/scales differ: {day}")
        validation = load_cached_quote_tick_validations(selected, [day], root=quote_root, window_token="win_0930_0935")[day]
        return ({"date": day, "stock_days": len(codes), "codes_sha256": content_hash(codes),
                 "parameter_shard_sha256": receipt["sha256"]},
                {"date": day, "validation_hash": validation["validation_hash"], "source_evidence": validation["source_evidence"]})
    with ThreadPoolExecutor(max_workers=workers) as pool:
        receipts = list(pool.map(verify, dates))
    return [row[0] for row in receipts], [row[1] for row in receipts]


def build_input_preflight(*, config, feature_manifest, dates_file, runtime_parameters,
                          quote_tick_validation_root, revision, python_runtime_manifest=None,
                          runtime_cache_manifest=None, dependency_lock=None, object_publication=None):
    cfg = load_config(config)
    manifest = load_feature_manifest(feature_manifest)
    identities = {"dates": file_identity(dates_file), "runtime": file_identity(runtime_parameters)}
    for key, item in identities.items():
        if item["file_sha256"] != FIXED_HASHES[key]:
            raise ValueError(f"fixed input hash differs: {key}")
    dates = Path(dates_file).read_text(encoding="utf-8").splitlines()
    runtime = json.loads(Path(runtime_parameters).read_text(encoding="utf-8"))
    replay_binding = current_replay_parameter_binding(runtime)
    if runtime.get("bundle_content_sha256") != FIXED_HASHES["runtime_content"] or runtime.get("binding_regression_only"):
        raise ValueError("formal runtime content identity differs")
    validate_runtime_parameters_v2(runtime)
    reference = runtime["kernel_parameter_table"]
    if (reference["manifest_sha256"] != FIXED_HASHES["table_manifest"] or
            reference["parameter_pack_sha256"] != FIXED_HASHES["parameter_pack"]):
        raise ValueError("fixed kernel parameter table identity differs")
    table = table_from_reference(reference)
    if (dates != table.manifest["dates"] or len(dates) != 601 or
            dates != load_formal_dates(cfg, start_date=dates[0], end_date=dates[-1])):
        raise ValueError("601-date canonical input coverage differs")
    if table.manifest["stock_days"] != 1719612:
        raise ValueError("full parameter table stock-day coverage differs")
    quote_input_identity = validate_szse_quote_reference_inputs(quote_tick_validation_root, canonical_dates=dates,
        **({"object_publication": object_publication} if object_publication is not None else {}))
    full_universe = load_formal_universe(cfg, dates)
    if len(full_universe) != 1719612 or full_universe.duplicated(["date", "code"]).any():
        raise ValueError("complete accepted L1 stock-day coverage differs")
    coverage, quote_sources = verify_input_days(table, full_universe, dates, quote_tick_validation_root)
    if sum(x["stock_days"] for x in coverage) != 1719612:
        raise ValueError("accepted L1 stock-day coverage differs")
    if runtime_cache_manifest:
        from .formal_model328_runtime import model_runtime_identity
        python_runtime = model_runtime_identity(runtime_cache_manifest, dependency_lock)
    else:
        python_runtime = python_runtime_identity(python_runtime_manifest)
    result = dict(schema_version="szse-model328-input-preflight-v1", status="accepted",
        l2_sql_calls=0, scoring_calls=0, revision=revision,
        feature_manifest_sha256=manifest["content_sha256"], source_counts=manifest["source_counts"],
        registry_hashes=manifest["registry_hashes"], config=file_identity(config),
        fixed_inputs=identities, runtime_content_sha256=runtime["bundle_content_sha256"],
        replay_parameter_binding=replay_binding,
        kernel_parameter_table=reference, l1_manifest=file_identity(rqdata_batch_manifest_path(cfg.output_root)),
        dates=dates, stock_days=1719612, daily_coverage=coverage, quote_sources=quote_sources,
        quote_tick_validation_root=str(Path(quote_tick_validation_root).resolve()),
        quote_input_identity=quote_input_identity,
        python_runtime=python_runtime,
        research_query_policy="single-day-code-range-v1", account_sql_lock="/tmp/sirui-doris-sql-<uid>.lock")
    result["content_sha256"] = content_hash(result)
    return result
