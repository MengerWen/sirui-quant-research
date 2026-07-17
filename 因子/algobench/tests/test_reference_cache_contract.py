from __future__ import annotations

from pathlib import Path

import yaml

from algobench.paths import rqdata_raw_path


REPO_ROOT = Path(__file__).resolve().parents[3]
PREREGISTER_PATH = REPO_ROOT / "PLAN" / "factor_preregister.yaml"


def test_business_consumers_cannot_restore_the_legacy_rqdata_directory_literal():
    guarded = [
        REPO_ROOT / "因子" / "algobench" / "src",
        REPO_ROOT / "因子" / "algobench" / "configs",
        REPO_ROOT / "scripts",
    ]
    offenders = []
    for root in guarded:
        for path in root.rglob("*"):
            if path.suffix not in {".py", ".yaml", ".sh"}:
                continue
            if "anchors/raw/rqdata/" in path.read_text(encoding="utf-8"):
                offenders.append(path.relative_to(REPO_ROOT).as_posix())
    assert offenders == []


def test_reference_path_is_provider_neutral_and_provider_does_not_name_columns(
    tmp_path,
):
    assert rqdata_raw_path(tmp_path) == (
        tmp_path / "anchors" / "raw" / "reference"
    ).resolve()
    document = yaml.safe_load(PREREGISTER_PATH.read_text(encoding="utf-8"))
    before = [record["formal_column"] for record in document["records"]]
    document["reference_data_provenance"].update(
        {
            "primary_provider": "SyntheticReplacement",
            "fallback_provider": "SyntheticFallback",
            "cache_root": "provider-neutral/cache/",
        }
    )
    assert [record["formal_column"] for record in document["records"]] == before

