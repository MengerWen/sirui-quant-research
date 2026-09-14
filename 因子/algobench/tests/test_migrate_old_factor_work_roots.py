from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from migrate_old_factor_work_roots import source_roots


def test_migration_scope_excludes_tools_and_other_cleanup(tmp_path):
    for name in ("full-day", "python-runtime", "historical-factor-cleanup", "unrelated"):
        root = tmp_path / name
        root.mkdir()
        (root / "evidence").write_bytes(b"retained")
    assert source_roots(tmp_path, tmp_path.parent / "parameters.json") == [tmp_path / "full-day"]
    with pytest.raises(ValueError, match="active runtime input"):
        source_roots(tmp_path, tmp_path / "full-day/evidence")
