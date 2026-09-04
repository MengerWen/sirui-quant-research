from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
SERVER_TASK = REPO_ROOT / "scripts/run_open5m_order_qty_distribution_server_task.sh"


def _source() -> str:
    return SERVER_TASK.read_text(encoding="utf-8")


def test_server_task_requires_exact_revision_and_clean_checkout() -> None:
    text = _source()

    assert "^[0-9a-f]{40}$" in text
    assert 'git rev-parse HEAD' in text
    assert 'git status --porcelain=v1' in text
    assert 'run_open5m_order_qty_distribution.py' in text
    assert '--expected-revision "$EXPECTED_REVISION"' in text


def test_server_task_accepts_only_wangly_output_and_scratch_roots() -> None:
    text = _source()

    assert "/home/wangly/hdd-store/outputs/sirui/published/open5m-order-qty-distribution/" in text
    assert "/home/wangly/hdd-store/scratch/sirui/open5m-order-qty-distribution/" in text
    assert '[[ "$OUTPUT_ROOT" != "$SCRATCH_ROOT" ]]' in text


def test_server_task_rejects_resume_identity_mismatch() -> None:
    text = _source()

    assert "run_manifest.json" in text
    assert "config_hash" in text
    assert "revision" in text
    assert "resume identity mismatch" in text


def test_server_task_does_not_install_dependencies_or_write_credentials() -> None:
    text = _source().casefold()

    for forbidden in ("pip install", "uv pip", ".mylogin.cnf", "password=", "git pull"):
        assert forbidden not in text


def test_server_task_has_no_wenjie_path() -> None:
    assert "/home/wenjie" not in _source()

