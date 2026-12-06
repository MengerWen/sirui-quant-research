from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_report_artifacts as guard


@pytest.mark.parametrize("name,size,blocked", [
    ("reports/2026-12/receipts.json", guard.MAX_SMALL_EVIDENCE, False),
    ("reports/2026-12/rows.json", guard.MAX_SMALL_EVIDENCE + 1, True),
    ("reports/2026-12/ROWS.CSV", guard.MAX_SMALL_EVIDENCE + 1, True),
    ("reports/2026-12/trace.jsonl", 5, True),
    ("reports/2026-12/output.log", 5, True),
    ("reports/2026-12/facts.md", 1024, False),
    ("scripts/results.json", 10**8, False),
])
def test_path_and_size_policy(name, size, blocked):
    assert bool(guard.violation(name, size)) == blocked


def test_staged_forced_dump_is_blocked_and_unstaged_is_not(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    (tmp_path / "reports").mkdir()
    candidate = tmp_path / "reports" / "machine-dump.json"
    candidate.write_bytes(b" " * (guard.MAX_SMALL_EVIDENCE + 1))
    small = tmp_path / "reports" / "reviewed.json"
    small.write_text("{}", encoding="utf-8")
    assert guard.check_staged() == []
    subprocess.run(["git", "add", "--force", "reports"], check=True)
    failures = guard.check_staged()
    assert len(failures) == 1
    assert failures[0][:2] == ("reports/machine-dump.json", guard.MAX_SMALL_EVIDENCE + 1)


def test_repository_ignore_blocks_default_add_of_new_report_dumps(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    (tmp_path / ".gitignore").write_bytes((root / ".gitignore").read_bytes())
    for filename in ("reports/rows.json", "reports/nested/rows.csv", "reports/nested/trace.log"):
        assert subprocess.run(["git", "check-ignore", "-q", filename]).returncode == 0
    assert subprocess.run(["git", "check-ignore", "-q", "reports/nested/report.md"]).returncode == 1
