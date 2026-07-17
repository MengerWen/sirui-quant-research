from __future__ import annotations

from pathlib import Path

import yaml

from algobench.paths import rqdata_raw_path


REPO_ROOT = Path(__file__).resolve().parents[3]
PREREGISTER_PATH = REPO_ROOT / "PLAN" / "factor_preregister.yaml"
RUNBOOK_PATH = REPO_ROOT / "PLAN" / "RUNBOOK_服务器执行顺序.md"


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


def test_runbook_uses_scoped_reference_validator_and_real_timezone_tests():
    runbook = RUNBOOK_PATH.read_text(encoding="utf-8")

    assert "scripts/validate_reference_cache.py" in runbook
    assert "test_events.py" not in runbook
    assert (
        "test_event_stream_keeps_naive_beijing_timestamps_and_converts_aware"
        in runbook
    )
    assert "test_d1_close_accepts_naive_beijing_data_time" in runbook
    assert "--force --skip-availability" in runbook


def test_runbook_preflight_does_not_require_protected_local_scratch():
    runbook = RUNBOOK_PATH.read_text(encoding="utf-8")

    assert 'mkdir -p "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"' in runbook
    assert "exit 2" not in runbook
    assert "/cache-data" not in runbook
    assert "/fdb" not in runbook
    assert "第 1–5 步不以本地 scratch 挂载为前置条件" in runbook
