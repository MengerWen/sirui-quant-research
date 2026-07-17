from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pandas as pd

from algobench.anchors.rqdata_fetch import SCHEMAS


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "scripts" / "validate_reference_cache.py"


def _load_validator_module():
    spec = importlib.util.spec_from_file_location("validate_reference_cache", SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {SCRIPT_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


validator = _load_validator_module()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _frame(dataset: str, fetched_at: str, *, provider: str = "DorisL1") -> pd.DataFrame:
    values = {column: None for column in SCHEMAS[dataset].columns}
    values.update(
        {
            "code": "000001",
            "rq_code": "000001.XSHE",
            "date": "2026-07-01",
            "provider": provider,
            "fetched_at": fetched_at,
            "schema_version": (
                "attention-price-v1" if dataset == "daily_price_adjusted" else "l1-v1"
            ),
        }
    )
    return pd.DataFrame([values], columns=SCHEMAS[dataset].columns)


def _record(dataset: str, path: Path, fetched_at: str, *, provider: str) -> dict:
    return {
        "abnormal_values": 0,
        "batch_key": f"{dataset}__synthetic",
        "content_sha256": _sha256(path),
        "dataset": dataset,
        "date_max": "2026-07-01",
        "date_min": "2026-07-01",
        "duplicate_primary_keys": 0,
        "error": "",
        "fetched_at": fetched_at,
        "path": str(path),
        "provider": provider,
        "rows": 1,
        "schema_version": (
            "attention-price-v1" if dataset == "daily_price_adjusted" else "l1-v1"
        ),
        "status": "fetched",
    }


def _write_cache(output_root: Path, *, adjusted_timestamp: str) -> None:
    reference = output_root / "anchors" / "raw" / "reference"
    adjusted_root = output_root / "attention" / "prices" / "adjusted_daily"
    raw_records = []
    fetched_at = "2026-07-17T01:00:00+00:00"
    for dataset in validator.FORMAL_RAW_DATASETS:
        path = reference / dataset / "part.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        _frame(dataset, fetched_at).to_parquet(path, index=False)
        raw_records.append(_record(dataset, path, fetched_at, provider="DorisL1"))

    availability = reference / "doris_l2_availability" / "part.parquet"
    availability.parent.mkdir(parents=True, exist_ok=True)
    _frame(
        "doris_l2_availability", fetched_at, provider="Apache Doris"
    ).to_parquet(availability, index=False)
    raw_records.append(
        _record(
            "doris_l2_availability",
            availability,
            fetched_at,
            provider="Apache Doris",
        )
    )
    (reference / "batch_manifest.jsonl").write_text(
        "\n".join(json.dumps(record) for record in raw_records) + "\n",
        encoding="utf-8",
    )

    adjusted = adjusted_root / "part.parquet"
    adjusted.parent.mkdir(parents=True, exist_ok=True)
    _frame("daily_price_adjusted", adjusted_timestamp).to_parquet(adjusted, index=False)
    adjusted_record = _record(
        "daily_price_adjusted",
        adjusted,
        adjusted_timestamp,
        provider="DorisL1",
    )
    adjusted_manifest = output_root / "attention" / "prices" / "adjusted_price_manifest.jsonl"
    adjusted_manifest.write_text(json.dumps(adjusted_record) + "\n", encoding="utf-8")


def test_validator_scopes_provider_to_five_formal_datasets(tmp_path: Path) -> None:
    output_root = tmp_path / "algobench"
    timestamp = "2026-07-17T01:00:00+00:00"
    _write_cache(output_root, adjusted_timestamp=timestamp)

    report = validator.validate_reference_cache(output_root)

    assert report["passed"] is True
    assert report["formal_batches"] == 5
    assert report["providers"] == ["DorisL1"]
    assert report["generation_count"] == 1
    assert report["issues"] == []


def test_validator_rejects_same_day_distinct_exact_generations(tmp_path: Path) -> None:
    output_root = tmp_path / "algobench"
    _write_cache(
        output_root,
        adjusted_timestamp="2026-07-17T01:00:01+00:00",
    )

    report = validator.validate_reference_cache(output_root)

    assert report["passed"] is False
    assert report["generation_count"] == 2
    assert any("exact fetched_at generations" in issue for issue in report["issues"])
