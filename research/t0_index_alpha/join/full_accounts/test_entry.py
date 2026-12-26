"""Run through scripts/run_windows_pytest.py even if the checkout lacks the pinned modules."""

import subprocess
import sys
from pathlib import Path


def test_sealed_accounts(tmp_path):
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            str(Path(__file__).with_name("checks.py")),
            str(tmp_path),
        ],
        check=True,
    )
